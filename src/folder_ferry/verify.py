"""Independent verification of copied files and extracted archives."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config
from .errors import RcloneError
from .markers import read_marker
from .rclone import Rclone
from .state import State
from .util import join_remote, now_iso


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    log_path: str | None = None


@dataclass
class VerifyReport:
    kind: str
    started: str
    finished: str = ""
    checks: list[Check] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "started": self.started,
            "finished": self.finished,
            "ok": self.ok,
            "checks": [c.__dict__ for c in self.checks],
        }


def verify_copy(
    cfg: Config,
    rc: Rclone,
    db: State,
    *,
    limit: int | None = None,
    include_pending: bool = False,
    checksum: bool = False,
) -> VerifyReport:
    report = VerifyReport("copy", now_iso())
    rows = db.items(phase="copy")
    selected = [
        r for r in rows if include_pending or r["status"] == "done"
    ][: limit or None]
    for row in selected:
        detail = json.loads(row["detail_json"] or "{}")
        list_path = Path(detail.get("list", ""))
        if not list_path.exists():
            report.checks.append(
                Check(row["key"], False, f"copy list missing: {list_path}")
            )
            continue
        if list_path.stat().st_size == 0:
            report.checks.append(Check(row["key"], True, "empty list"))
            continue
        try:
            rc.check_files(cfg.source, cfg.dest, list_path, checksum=checksum)
            report.checks.append(Check(row["key"], True, "all files match"))
        except RcloneError as exc:
            report.checks.append(
                Check(row["key"], False, (exc.stderr or str(exc))[-3000:], exc.log_path)
            )
    report.finished = now_iso()
    return report


def verify_extract(
    cfg: Config,
    rc: Rclone,
    db: State,
    *,
    limit: int | None = None,
    check_source: bool = False,
) -> VerifyReport:
    report = VerifyReport("extract", now_iso())
    rows = [r for r in db.items(phase="extract") if r["status"] == "done"]
    cache: dict[str, dict[str, int]] = {}
    for row in rows[: limit or None]:
        src = row["src"]
        dest_dir = row["dst"] or ""
        marker = read_marker(rc, _marker_path(cfg, src))
        if marker is None:
            report.checks.append(Check(row["key"], False, "marker missing or corrupt"))
            continue
        dest_base = join_remote(cfg.dest, dest_dir)
        if dest_base not in cache:
            try:
                cache[dest_base] = {
                    e["Path"]: int(e.get("Size") or 0)
                    for e in rc.lsjson_files(dest_base)
                    if not e.get("IsDir")
                }
            except RcloneError as exc:
                cache[dest_base] = {}
                report.checks.append(
                    Check(row["key"], False, f"cannot list destination: {exc}", exc.log_path)
                )
                continue
        dest = cache[dest_base]
        problems = []
        seen = set()
        for entry in marker["entries"]:
            path, expected = entry["path"], int(entry["size"])
            if path in seen:
                continue
            seen.add(path)
            actual = dest.get(path)
            if actual is None:
                problems.append(f"missing {path}")
            elif actual != expected:
                problems.append(f"size {actual} != {expected} {path}")
            if len(problems) >= 20:
                break
        if problems:
            report.checks.append(Check(row["key"], False, "; ".join(problems)))
        else:
            report.checks.append(
                Check(row["key"], True, f"{marker['entry_count']} entries verified")
            )

        if check_source:
            try:
                archive_base = ":archive:" + join_remote(cfg.source, src)
                live = [
                    {"path": e["Path"], "size": int(e.get("Size") or 0)}
                    for e in rc.lsjson_files(archive_base)
                    if not e.get("IsDir")
                ]
                from .markers import manifest_digest

                if manifest_digest(live) != marker.get("manifest_sha256"):
                    report.checks.append(
                        Check(row["key"] + ":source", False, "source archive manifest changed")
                    )
            except RcloneError as exc:
                report.checks.append(
                    Check(row["key"] + ":source", False, f"cannot read source: {exc}", exc.log_path)
                )
    report.finished = now_iso()
    return report


def verify_dirs(cfg: Config, rc: Rclone, db: State) -> VerifyReport:
    report = VerifyReport("dirs", now_iso())
    list_path = cfg.work_dir / "empty_dirs.txt"
    if not list_path.exists():
        report.checks.append(Check("empty-dirs", True, "no empty-dir list"))
        report.finished = now_iso()
        return report
    expected = [line.strip() for line in list_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not expected:
        report.checks.append(Check("empty-dirs", True, "none planned"))
        report.finished = now_iso()
        return report
    try:
        dest_dirs = set(rc.lsf_dirs(cfg.dest))
    except RcloneError as exc:
        report.checks.append(Check("empty-dirs", False, str(exc), exc.log_path))
        report.finished = now_iso()
        return report
    missing = [d for d in expected if d not in dest_dirs]
    report.checks.append(
        Check(
            "empty-dirs",
            not missing,
            f"{len(expected) - len(missing)}/{len(expected)} present"
            + (f"; missing e.g. {missing[:5]}" if missing else ""),
        )
    )
    report.finished = now_iso()
    return report


def _marker_path(cfg: Config, rel: str) -> str:
    from .markers import marker_path

    return marker_path(cfg, rel)


def write_report(cfg: Config, report: VerifyReport) -> Path:
    cfg.reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = report.finished.replace(":", "").replace("-", "")
    json_path = cfg.reports_dir / f"verify-{report.kind}-{stamp}.json"
    json_path.write_text(
        json.dumps(report.as_dict(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    md_path = cfg.reports_dir / f"verify-{report.kind}-{stamp}.md"
    lines = [
        f"# Verification: {report.kind}",
        "",
        f"- started: {report.started}",
        f"- finished: {report.finished}",
        f"- result: {'PASS' if report.ok else 'FAIL'}",
        "",
        "| check | result | detail |",
        "|---|---|---|",
    ]
    for check in report.checks:
        detail = check.detail.replace("|", "\\|").replace("\n", " ")[:300]
        lines.append(f"| {check.name} | {'PASS' if check.ok else 'FAIL'} | {detail} |")
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return md_path
