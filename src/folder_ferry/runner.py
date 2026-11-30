"""Fault-tolerant executor for copy, extract and duplicate phases."""
from __future__ import annotations

import datetime as dt
import json
import logging
import sqlite3
import time
from pathlib import Path

from .config import Config
from .errors import (
    DailyCapReached,
    FolderFerryError,
    RcloneError,
    StopRequested,
    WindowExpired,
)
from .inventory import (
    DuplicateGroup,
    live_duplicates_path,
    load_duplicates,
    load_live_duplicates,
)
from .markers import (
    make_marker,
    marker_matches,
    marker_path,
    read_marker,
    write_marker,
)
from .rclone import Rclone
from .state import State
from .util import human_bytes, join_remote, now_iso

log = logging.getLogger("folder_ferry")

CAP_PAUSE_HOURS = 8


class Runner:
    def __init__(
        self,
        cfg: Config,
        rc: Rclone,
        db: State,
        *,
        scope: str = "full",
        run_minutes: int | None = None,
        dry_run: bool = False,
        include_duplicates: bool = True,
    ):
        self.cfg = cfg
        self.rc = rc
        self.db = db
        self.scope = scope
        self.dry_run = dry_run
        if dry_run:
            self.rc.dry_run = True
        self.include_duplicates = include_duplicates
        self.run_minutes = run_minutes if run_minutes is not None else cfg.max_run_minutes
        self.unlimited = self.run_minutes == 0
        self.deadline = (
            float("inf") if self.unlimited else time.monotonic() + self.run_minutes * 60
        )
        self.stop_file = cfg.state_db.parent / "STOP"
        self._stop = False
        self.server_side = cfg.server_side and db.meta_get("server_side_ok", "unknown") != "false"

    # ------------------------------------------------------------------ window
    def request_stop(self) -> None:
        self._stop = True

    def remaining_minutes(self) -> float:
        if self.unlimited:
            return 1_000_000.0
        return max(0.0, (self.deadline - time.monotonic()) / 60.0)

    def check_window(self) -> None:
        if self._stop or self.stop_file.exists():
            raise StopRequested("stop requested")
        if not self.unlimited and self.remaining_minutes() <= 1:
            raise WindowExpired("run window ended")

    # ------------------------------------------------------------------- driver
    def run(self, phase: str = "all", max_items: int | None = None) -> dict:
        if phase not in {"all", "copy", "extract", "dirs", "duplicates"}:
            raise FolderFerryError(f"unknown phase: {phase}")
        self.db.recover_running()
        paused = self.db.meta_get("cap_paused_until")
        if paused and paused > now_iso():
            raise DailyCapReached(f"paused until {paused}")

        phases = (
            ["copy", "extract", "dirs", "duplicates"] if phase == "all" else [phase]
        )
        processed = 0
        attempted: list[dict] = []
        started = now_iso()
        stop_reason = ""
        try:
            for ph in phases:
                rows = self.db.items(phase=ph, status="pending")
                if ph == "extract":
                    rows.sort(key=lambda r: (r["bytes_total"] or 0, r["id"]))
                for row in rows:
                    if max_items is not None and processed >= max_items:
                        raise StopRequested("max-items reached")
                    self.check_window()
                    self._check_daily_budget(row)
                    log.info(
                        "[%s] %s (%s, attempt %s)",
                        row["phase"],
                        row["key"],
                        human_bytes(row["bytes_total"]),
                        row["attempts"],
                    )
                    try:
                        self.execute(row)
                        if not self.dry_run:
                            self._add_daily_bytes(int(row["bytes_total"] or 0))
                        processed += 1
                        attempted.append({"key": row["key"], "status": "done"})
                    except DailyCapReached:
                        raise
                    except (WindowExpired, StopRequested):
                        raise
                    except RcloneError as exc:
                        if exc.category == "upload_limit":
                            until = self._pause_for_cap()
                            raise DailyCapReached(f"daily cap reached; paused until {until}") from exc
                        if exc.category == "window":
                            raise WindowExpired("rclone stopped at the run window") from exc
                        if exc.category == "stop":
                            raise StopRequested("rclone was interrupted") from exc
                        if exc.category == "auth":
                            self.db.set_status(row["id"], "blocked", error=str(exc), log_path=exc.log_path)
                            raise FolderFerryError(
                                "authentication failed; fix the rclone remote before retrying"
                            ) from exc
                        if exc.category == "quota":
                            self.db.set_status(row["id"], "blocked", error=str(exc), log_path=exc.log_path)
                            raise FolderFerryError(
                                "Google storage quota is full; free space on the destination first"
                            ) from exc
                        attempts = int(row["attempts"]) + 1
                        permanent = exc.category in {"permission", "not_found"}
                        if permanent or attempts >= self.cfg.max_attempts:
                            status = "blocked" if permanent else "failed"
                            self.db.set_status(
                                row["id"],
                                status,
                                error=str(exc),
                                log_path=exc.log_path,
                                bump_attempt=True,
                            )
                            attempted.append({"key": row["key"], "status": status, "error": str(exc)})
                            log.error("[%s] %s -> %s: %s", row["phase"], row["key"], status, exc)
                        else:
                            self.db.set_status(
                                row["id"],
                                "pending",
                                error=str(exc),
                                log_path=exc.log_path,
                                bump_attempt=True,
                            )
                            log.warning(
                                "[%s] %s retry %s/%s: %s",
                                row["phase"],
                                row["key"],
                                attempts,
                                self.cfg.max_attempts,
                                exc,
                            )
                            attempted.append({"key": row["key"], "status": "retry", "error": str(exc)})
        except WindowExpired as exc:
            stop_reason = f"window: {exc}"
        except StopRequested as exc:
            stop_reason = f"stop: {exc}"
        except DailyCapReached as exc:
            stop_reason = f"cap: {exc}"
        finally:
            finished = now_iso()
            if not self.dry_run:
                self.db.backup()
            report = {
                "started": started,
                "finished": finished,
                "phase": phase,
                "processed": processed,
                "stop_reason": stop_reason,
                "attempted": attempted,
                "summary": self.db.summary(),
                "counts": self.db.counts(),
            }
            self._write_report(report)
            self._print_summary(report)
        return report

    # ------------------------------------------------------------------ execute
    def execute(self, row: sqlite3.Row) -> None:
        if not self.dry_run:
            self.db.set_status(row["id"], "running")
        try:
            if row["phase"] == "copy":
                self.execute_copy(row)
            elif row["phase"] == "extract":
                self.execute_extract(row)
            elif row["phase"] == "dirs":
                self.execute_dirs(row)
            elif row["phase"] == "duplicates":
                self.execute_duplicates(row)
            else:
                raise FolderFerryError(f"unknown phase {row['phase']}")
        except Exception:
            if not self.dry_run:
                current = self.db.by_id(row["id"])
                if current and current["status"] == "running":
                    self.db.set_status(row["id"], "pending")
            raise

    # --------------------------------------------------------------------- copy
    def execute_copy(self, row: sqlite3.Row) -> None:
        detail = json.loads(row["detail_json"] or "{}")
        list_path = Path(detail.get("list", ""))
        if not list_path.exists():
            raise RcloneError(
                f"copy list missing: {list_path}; run 'ferry plan --refresh'",
                category="permission",
            )
        if list_path.stat().st_size == 0:
            if not self.dry_run:
                self.db.set_status(row["id"], "done")
            return
        remaining = self.remaining_minutes()
        if not self.unlimited and remaining < 1:
            raise WindowExpired("not enough time to start a copy item")
        duration = None if self.unlimited else int(remaining)
        log.info(
            "copy %s -> %s (%s files, server_side=%s)",
            row["src"] or "<root>",
            row["dst"] or "<root>",
            detail.get("files"),
            self.server_side,
        )
        self.rc.copy(
            self.cfg.source,
            self.cfg.dest,
            list_path,
            server_side=self.server_side,
            bwlimit=None if self.server_side else self.cfg.bwlimit,
            max_duration_min=duration,
            log_name=f"copy-{row['key'].replace(':', '_')}",
        )
        if not self.dry_run:
            self.db.set_status(row["id"], "done")
            self.db.event("INFO", "copy", row["key"], "copy completed")

    # ------------------------------------------------------------------ extract
    def execute_extract(self, row: sqlite3.Row) -> None:
        src: str = row["src"]
        dest_dir: str = row["dst"] or ""
        size: int | None = row["bytes_total"]

        existing = read_marker(self.rc, marker_path(self.cfg, src))
        if existing and marker_matches(existing, src, size):
            log.info("extract %s: marker ok, skipping", src)
            if not self.dry_run:
                self.db.set_status(row["id"], "done")
            return

        remaining = self.remaining_minutes()
        if not self.unlimited and remaining < self.cfg.min_zip_minutes:
            raise WindowExpired(
                f"only {remaining:.0f} min left; need {self.cfg.min_zip_minutes} min for a zip"
            )

        archive_base = ":archive:" + join_remote(self.cfg.source, src)
        raw_entries = self.rc.lsjson_files(archive_base)
        entries = [
            {
                "path": self._clean_entry(e["Path"]),
                "size": int(e.get("Size") or 0),
            }
            for e in raw_entries
            if not e.get("IsDir") and self._clean_entry(e["Path"])
        ]
        if not entries:
            log.warning("extract %s: archive has no file entries", src)
            if not self.dry_run:
                marker = make_marker(
                    source=src,
                    source_size=size,
                    dest_dir=dest_dir,
                    entries=[],
                    rclone_version=self.rc.version(),
                )
                write_marker(self.rc, self.cfg, marker)
                self.db.set_status(row["id"], "done")
            return
        unique = {e["path"]: e["size"] for e in entries}
        entry_count = len(entries)

        estimate = self._estimate_extract_minutes(size, entry_count)
        if (
            not self.unlimited
            and estimate > remaining
            and estimate <= self.cfg.max_run_minutes
        ):
            raise WindowExpired(
                f"extract {src} needs ~{estimate:.0f} min, only {remaining:.0f} min left"
            )
        if estimate > self.cfg.max_run_minutes:
            log.warning(
                "extract %s estimated ~%.0f min exceeds max_run_minutes=%s; "
                "increase max_run_minutes to avoid restarts",
                src,
                estimate,
                self.cfg.max_run_minutes,
            )

        dest_base = join_remote(self.cfg.dest, dest_dir)
        try:
            before = {
                e["Path"]: int(e.get("Size") or 0)
                for e in self.rc.lsjson_files(dest_base)
            }
        except RcloneError:
            before = {}
        collisions = [
            p for p, s in unique.items() if p in before and before[p] != s
        ]
        if collisions:
            log.warning(
                "extract %s: %s destination files will be overwritten by archive content",
                src,
                len(collisions),
            )

        duration = (
            None
            if self.unlimited
            else max(1, min(int(remaining), self.cfg.max_run_minutes))
        )
        log.info(
            "extract %s -> %s/ (%s entries, %s)",
            src,
            dest_dir,
            entry_count,
            human_bytes(size),
        )
        self.rc.archive_extract(
            join_remote(self.cfg.source, src),
            dest_base,
            bwlimit=self.cfg.bwlimit,
            max_duration_min=duration,
            log_name=f"extract-{row['key'].split(':')[-1][:12]}",
        )
        if self.dry_run:
            return

        after = {e["Path"]: int(e.get("Size") or 0) for e in self.rc.lsjson_files(dest_base)}
        problems: list[str] = []
        for path, expected in unique.items():
            actual = after.get(path)
            if actual is None:
                problems.append(f"missing: {path}")
            elif actual != expected:
                problems.append(f"size {actual} != {expected}: {path}")
            if len(problems) >= 20:
                break
        if problems:
            raise RcloneError(
                "extraction verification failed:\n" + "\n".join(problems),
                category="unknown",
            )

        marker = make_marker(
            source=src,
            source_size=size,
            dest_dir=dest_dir,
            entries=entries,
            rclone_version=self.rc.version(),
        )
        write_marker(self.rc, self.cfg, marker)
        if not self.dry_run:
            self.db.set_status(row["id"], "done")
            self.db.event(
                "INFO",
                "extract",
                row["key"],
                f"extracted {entry_count} entries ({len(collisions)} collisions)",
            )

    @staticmethod
    def _clean_entry(path: str) -> str:
        path = (path or "").replace("\\", "/")
        while path.startswith("./"):
            path = path[2:]
        return path.lstrip("/")

    def _estimate_extract_minutes(self, size: int | None, entries: int) -> float:
        if not size or self.cfg.upload_mbps <= 0:
            return 0.0
        bytes_per_s = self.cfg.upload_mbps * 1_000_000 / 8
        seconds = (size * 2) / bytes_per_s + entries / 2 + 60
        return seconds / 60.0

    # --------------------------------------------------------------------- dirs
    def execute_dirs(self, row: sqlite3.Row) -> None:
        detail = json.loads(row["detail_json"] or "{}")
        skeleton = Path(detail.get("skeleton", ""))
        count = int(detail.get("count", 0))
        if count == 0:
            if not self.dry_run:
                self.db.set_status(row["id"], "done")
            return
        if not skeleton.exists():
            raise RcloneError(
                f"empty-dir skeleton missing: {skeleton}; run 'ferry plan --refresh'",
                category="permission",
            )
        remaining = self.remaining_minutes()
        if not self.unlimited and remaining < 1:
            raise WindowExpired("not enough time to start the empty-dir pass")
        duration = None if self.unlimited else int(remaining)
        log.info("empty dirs: %s folders from %s", count, skeleton)
        self.rc.copy_empty_dirs(
            skeleton,
            self.cfg.dest,
            max_duration_min=duration,
        )
        if not self.dry_run:
            self.db.set_status(row["id"], "done")
            self.db.event("INFO", "dirs", row["key"], f"created {count} empty folders")

    # --------------------------------------------------------------- duplicates
    def execute_duplicates(self, row: sqlite3.Row) -> None:
        detail = json.loads(row["detail_json"] or "{}")
        if live_duplicates_path(self.cfg).exists():
            source_groups = load_live_duplicates(self.cfg)
        else:
            source_groups = load_duplicates(self.cfg)
        groups = [
            g
            for g in source_groups
            if self.scope == "full"
            or g.rel_path.split("/", 1)[0] in set(self.cfg.memory_top_levels)
        ]
        start = int(detail.get("current", 0))
        log.info("duplicates: %s groups, resuming at %s", len(groups), start)
        if self.dry_run:
            for group in groups:
                log.info("DRY-RUN duplicate candidate: %s", group.rel_path)
            return
        for idx in range(start, len(groups)):
            self.check_window()
            group = groups[idx]
            try:
                self._process_duplicate_group(group)
            except RcloneError as exc:
                if exc.category in {"upload_limit", "window", "auth", "quota"}:
                    raise
                log.warning("duplicate group failed (%s): %s", group.rel_path, exc)
            detail["current"] = idx + 1
            self.db.upsert_item("duplicates", row["key"], detail=detail)
            self.db.conn.execute(
                "UPDATE work_items SET status='running', updated_at=? WHERE id=?",
                (now_iso(), row["id"]),
            )
            self.db.conn.commit()
        if not self.dry_run:
            self.db.set_status(row["id"], "done")
            self.db.event("INFO", "duplicates", row["key"], f"processed {len(groups)} groups")

    def _process_duplicate_group(self, group: DuplicateGroup) -> None:
        src_base = join_remote(self.cfg.source, group.parent)
        dst_base = join_remote(self.cfg.dest, group.parent)
        src_by_name: dict[str, list[dict]] = {}
        for e in self.rc.lsjson_files(src_base, recursive=False):
            if e.get("IsDir"):
                continue
            src_by_name.setdefault(e["Name"], []).append(e)
        src_files = src_by_name.get(group.name, [])
        if not src_files:
            return
        try:
            self.rc.mkdir(dst_base)
        except RcloneError:
            pass
        dst_by_name: dict[str, list[dict]] = {}
        for e in self.rc.lsjson_files(dst_base, recursive=False):
            if e.get("IsDir"):
                continue
            dst_by_name.setdefault(e["Name"], []).append(e)
        dst_files = dst_by_name.get(group.name, [])
        need = len(src_files) - len(dst_files)
        if need <= 0:
            return

        dst_sizes = {int(e.get("Size") or 0) for e in dst_files}
        ordered = sorted(
            src_files,
            key=lambda e: (int(e.get("Size") or 0) in dst_sizes, -int(e.get("Size") or 0)),
        )
        for i, entry in enumerate(ordered[:need], 1):
            if self.dry_run:
                log.info("DRY-RUN duplicate %s/%s id=%s", group.parent, group.name, entry["ID"])
                continue
            exact = group.rel_path
            before = len(dst_files)
            try:
                self.rc.backend_copyid(self.cfg.dest, entry["ID"], exact)
                after = self.rc.lsjson_files(dst_base, recursive=False)
                count = sum(1 for e in after if e["Name"] == group.name)
                if count > before:
                    continue
            except RcloneError:
                pass
            stem, dot, ext = group.name.rpartition(".")
            suffix_name = (
                f"{stem} (duplicate {i}){dot}{ext}"
                if dot
                else f"{group.name} (duplicate {i})"
            )
            suffix_rel = f"{group.parent}/{suffix_name}" if group.parent else suffix_name
            try:
                self.rc.backend_copyid(self.cfg.dest, entry["ID"], suffix_rel)
            except RcloneError:
                self.rc.copyto(
                    join_remote(self.cfg.source, group.rel_path),
                    join_remote(self.cfg.dest, suffix_rel),
                    bwlimit=self.cfg.bwlimit,
                )
            self.db.event(
                "WARN",
                "duplicates",
                group.rel_path,
                f"exact duplicate name could not be preserved; stored as {suffix_name}",
            )

    # -------------------------------------------------------------------- misc
    def _daily_key(self) -> str:
        return "daily_bytes_" + dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")

    def _daily_used(self) -> int:
        try:
            return int(self.db.meta_get(self._daily_key(), "0") or 0)
        except ValueError:
            return 0

    def _add_daily_bytes(self, count: int) -> None:
        if count <= 0 or self.cfg.daily_write_cap_gb <= 0:
            return
        self.db.meta_set(self._daily_key(), str(self._daily_used() + count))

    def _check_daily_budget(self, row: sqlite3.Row | None = None) -> None:
        if self.cfg.daily_write_cap_gb <= 0:
            return
        cap = int(self.cfg.daily_write_cap_gb * 1_000_000_000)
        used = self._daily_used()
        need = int(row["bytes_total"] or 0) if row is not None else 0
        if used >= cap or (need and used + need > cap):
            until = self._pause_for_cap()
            raise DailyCapReached(
                f"daily configured write budget reached; paused until {until}"
            )

    def _pause_for_cap(self) -> str:
        import datetime as dt

        until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=CAP_PAUSE_HOURS)).replace(
            microsecond=0
        )
        iso = until.isoformat()
        self.db.meta_set("cap_paused_until", iso)
        return iso

    def _write_report(self, report: dict) -> None:
        if self.dry_run:
            return
        self.cfg.reports_dir.mkdir(parents=True, exist_ok=True)
        stamp = report["finished"].replace(":", "").replace("-", "")
        path = self.cfg.reports_dir / f"run-{stamp}.json"
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def _print_summary(self, report: dict) -> None:
        counts = report["counts"]
        print(
            f"processed={report['processed']} done={counts['done']} "
            f"pending={counts['pending']} failed={counts['failed']} blocked={counts['blocked']}"
        )
        if report["stop_reason"]:
            print(f"stopped: {report['stop_reason']}")
