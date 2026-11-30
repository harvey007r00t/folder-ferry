"""Command line interface for Folder Ferry."""
from __future__ import annotations

import argparse
import csv
import fcntl
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import DEFAULT_CONFIG, PACKAGE_ROOT, Config, load_config
from .errors import (
    ConfigError,
    DailyCapReached,
    FolderFerryError,
    StopRequested,
    WindowExpired,
)
from .inventory import ARCHIVE_EXTS
from .markers import read_marker, marker_path
from .planner import build_plan
from .preflight import run_preflight
from .rclone import Rclone
from .runner import Runner
from .state import State
from .util import VERSION, human_bytes, now_iso
from .verify import verify_copy, verify_dirs, verify_extract, write_report

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_STOP = 130
EXIT_CAP = 75

log = logging.getLogger("folder_ferry")


def _setup_logging(cfg: Config) -> None:
    cfg.logs_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    fh = RotatingFileHandler(
        cfg.logs_dir / "ferry.log", maxBytes=5_000_000, backupCount=5
    )
    fh.setFormatter(fmt)
    root.addHandler(fh)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(sh)


@contextmanager
def _lock(cfg: Config):
    path = cfg.state_db.parent / "lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = path.open("w")
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise FolderFerryError(f"another ferry run is active ({path})") from exc
        yield
    finally:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()


def _confirm(cfg: Config, action: str, details: dict, assume_yes: bool) -> None:
    print(f"\n=== {action} ===")
    print(f"source: {cfg.source}")
    print(f"dest:   {cfg.dest}")
    for key, value in details.items():
        print(f"{key}: {value}")
    if assume_yes or not cfg.require_confirmation:
        return
    if not sys.stdin.isatty():
        raise FolderFerryError(
            "confirmation required but stdin is not a terminal; pass --yes"
        )
    answer = input("\nType YES to continue: ").strip()
    if answer != "YES":
        raise StopRequested("not confirmed")


def _print_plan(result) -> None:
    print(
        f"source files: {result.live_files:,} | copy: {result.copy_files:,} "
        f"in {result.copy_items} groups | extract: {result.extract_items} zips "
        f"({human_bytes(result.extract_bytes)}) | empty dirs: {result.empty_dirs} "
        f"| duplicate groups: {result.duplicate_groups}"
    )
    for warning in result.warnings:
        print(f"WARNING: {warning}")


def cmd_preflight(cfg: Config, args) -> int:
    rc = Rclone(cfg, dry_run=args.dry_run)
    db = State(cfg.state_db)
    with _lock(cfg):
        if not args.dry_run:
            _confirm(cfg, "preflight (writes and removes a temp folder on dest)", {}, args.yes)
        report = run_preflight(cfg, rc, db, dry_run=args.dry_run)
    for check in report["checks"]:
        print(f"[{check['status'].upper():7s}] {check['name']}: {check['detail']}")
    return EXIT_OK if report["ok"] else EXIT_FAIL


def cmd_plan(cfg: Config, args) -> int:
    rc = Rclone(cfg, dry_run=args.dry_run)
    db = State(cfg.state_db)
    with _lock(cfg):
        result = build_plan(
            cfg,
            rc,
            db,
            scope=args.scope,
            refresh=args.refresh,
            include_duplicates=not args.no_duplicates,
            include_empty_dirs=not args.no_empty_dirs,
        )
    _print_plan(result)
    return EXIT_OK


def cmd_archives(cfg: Config, args) -> int:
    with _lock(cfg):
        return _cmd_archives_locked(cfg, args)


def _cmd_archives_locked(cfg: Config, args) -> int:
    if cfg.archives_csv.exists() and not args.force:
        print(f"already exists: {cfg.archives_csv}")
        print("Use --force to regenerate the review CSV.")
        return EXIT_FAIL
    rc = Rclone(cfg, dry_run=args.dry_run)
    entries = rc.lsjson_files(cfg.source, recursive=True)
    rows = []
    for entry in entries:
        rel = str(entry.get("Path") or entry.get("Name") or "").strip("/")
        if not rel:
            continue
        ext = os.path.splitext(rel)[1].lower()
        if ext not in ARCHIVE_EXTS:
            continue
        rows.append(
            {
                "path": rel,
                "id": entry.get("ID", ""),
                "format": ext.lstrip("."),
                "size_bytes": entry.get("Size", ""),
                "category": "keep",
                "reason": "unreviewed: change to extract to unpack",
                "entries": "",
                "media_entries": "",
                "media_fraction": "",
                "top_extensions": "",
                "scan_error": "",
            }
        )
    if args.dry_run:
        print(f"DRY-RUN: {len(rows)} archive(s) found")
        return EXIT_OK
    cfg.archives_csv.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "path", "id", "format", "size_bytes", "category", "reason",
        "entries", "media_entries", "media_fraction", "top_extensions", "scan_error",
    ]
    tmp = cfg.archives_csv.with_suffix(cfg.archives_csv.suffix + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    tmp.chmod(0o600)
    tmp.replace(cfg.archives_csv)
    print(f"wrote {len(rows)} archive(s) to {cfg.archives_csv}")
    print("Set category = extract for archives you want unpacked; keep = copy as ZIP.")
    print("Then run: ferry plan")
    return EXIT_OK


def cmd_run(cfg: Config, args) -> int:
    rc = Rclone(cfg, dry_run=args.dry_run)
    db = State(cfg.state_db)
    stop_file = cfg.state_db.parent / "STOP"
    with _lock(cfg):
        if args.clear_pause or args.ignore_pause:
            db.meta_set("cap_paused_until", "")
        paused = db.meta_get("cap_paused_until")
        if paused and paused <= now_iso():
            db.meta_set("cap_paused_until", "")
            paused = ""
        if paused and paused > now_iso() and not args.ignore_pause:
            print(f"paused until {paused} after Google's daily write cap; use --ignore-pause")
            return EXIT_CAP
        if stop_file.exists():
            stop_file.unlink()
        if args.no_refresh:
            if not db.items():
                raise FolderFerryError("no plan exists; run 'ferry plan' first")
            result = None
        else:
            result = build_plan(
                cfg,
                rc,
                db,
                scope=args.scope,
                refresh=True,
                include_duplicates=not args.no_duplicates,
                include_empty_dirs=not args.no_empty_dirs,
            )
            _print_plan(result)
        if not args.dry_run:
            counts = db.counts()
            window = (
                "until stopped"
                if args.minutes == 0
                else f"max {args.minutes or cfg.max_run_minutes} min"
            )
            _confirm(
                cfg,
                f"run ({args.phase}, {window})",
                {
                    "pending copy items": f"{len(db.items(phase='copy', status='pending'))}",
                    "pending extract zips": f"{len(db.items(phase='extract', status='pending'))}",
                    "pending duplicate items": f"{len(db.items(phase='duplicates', status='pending'))}",
                },
                args.yes,
            )
        runner = Runner(
            cfg,
            rc,
            db,
            scope=args.scope,
            run_minutes=args.minutes,
            dry_run=args.dry_run,
            include_duplicates=not args.no_duplicates,
        )
        if args.no_server_side:
            runner.server_side = False
            log.warning(
                "server-side copy disabled for this run; data will use the local upload line"
            )
        try:
            report = runner.run(phase=args.phase, max_items=args.max_items)
        except DailyCapReached as exc:
            print(f"DAILY CAP: {exc}")
            return EXIT_CAP
        except WindowExpired as exc:
            print(f"WINDOW: {exc}")
            return EXIT_OK
        except StopRequested as exc:
            print(f"STOPPED: {exc}")
            return EXIT_STOP
    counts = report["counts"]
    if report["stop_reason"].startswith("cap"):
        return EXIT_CAP
    if report["stop_reason"].startswith("stop"):
        return EXIT_STOP
    if counts["failed"] or counts["blocked"]:
        return EXIT_FAIL
    return EXIT_OK


def _dir_size(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                pass
    return total


def _folder_rows(db: State):
    return db.items(phase="copy")


def _folder_stats(rows):
    total_files = 0
    done_files = 0
    total_bytes = 0
    done_bytes = 0
    done_groups = 0
    for row in rows:
        detail = json.loads(row["detail_json"] or "{}")
        files = int(detail.get("files") or 0)
        size = int(row["bytes_total"] or detail.get("bytes") or 0)
        total_files += files
        total_bytes += size
        if row["status"] == "done":
            done_groups += 1
            done_files += files
            done_bytes += size
    return total_files, done_files, total_bytes, done_bytes, done_groups


def _bar(done: int, total: int, width: int = 18) -> str:
    if total <= 0:
        return "[" + "." * width + "]"
    filled = min(width, max(0, round(width * done / total)))
    return "[" + "#" * filled + "." * (width - filled) + "]"


def _print_folder_status(cfg: Config, db: State, frame: int = 0) -> None:
    rows = sorted(_folder_rows(db), key=lambda r: (r["src"] or "", r["id"]))
    total_files, done_files, total_bytes, done_bytes, done_groups = _folder_stats(rows)
    print("Folder-wise copy progress")
    print(f"source: {cfg.source}")
    print(f"dest:   {cfg.dest}")
    print(
        f"overall: {done_groups}/{len(rows)} groups | "
        f"{done_files:,}/{total_files:,} files | "
        f"{human_bytes(done_bytes)}/{human_bytes(total_bytes)}"
    )
    print()
    if not rows:
        print("No plan yet. Run: ferry plan")
        return
    print(f"{'folder':34s} {'status':9s} {'files':>9s} {'size':>10s}  progress")
    print("-" * 82)
    spinner = "|/-\\"
    for row in rows:
        detail = json.loads(row["detail_json"] or "{}")
        name = row["src"] or "(root files)"
        files = int(detail.get("files") or 0)
        size = int(row["bytes_total"] or detail.get("bytes") or 0)
        status = row["status"]
        if status == "done":
            mark = _bar(files, files) + " 100%"
        elif status == "running":
            mark = f"[>>>>>>>>>>..........] {spinner[frame % len(spinner)]} running"
        elif status in {"blocked", "failed"}:
            mark = "[!!!!!!!!!!!!!!!!!!]  !"
        else:
            mark = _bar(0, files) + "   0%"
        print(f"{name[:34]:34s} {status:9s} {files:9,d} {human_bytes(size):>10s}  {mark}")
    print()
    print("Phases:")
    for phase in ("extract", "dirs", "duplicates"):
        counts = db.summary().get(phase, {})
        if counts:
            print(f"  {phase:10s} " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))


def cmd_watch(cfg: Config, args) -> int:
    db = State(cfg.state_db)
    frame = 0
    try:
        while True:
            if sys.stdout.isatty():
                sys.stdout.write("\033[2J\033[H")
                sys.stdout.flush()
            _print_folder_status(cfg, db, frame)
            print("\nRefreshing every %ss; Ctrl-C to exit" % args.interval)
            time.sleep(max(1, args.interval))
            frame += 1
    except KeyboardInterrupt:
        print()
        return EXIT_OK


def cmd_status(cfg: Config, args) -> int:
    db = State(cfg.state_db)
    try:
        free = shutil.disk_usage(cfg.project_root).free
    except OSError:
        free = 0
    runtime = sum(_dir_size(p) for p in (cfg.state_db.parent, cfg.work_dir, cfg.logs_dir, cfg.reports_dir))
    from .util import available_memory_bytes

    mem = available_memory_bytes()
    mem_text = human_bytes(mem) if mem is not None else "unknown"
    print(
        f"local disk: {human_bytes(free)} free | runtime footprint {human_bytes(runtime)} "
        f"| RAM available: {mem_text}"
    )
    print(f"source: {cfg.source}")
    print(f"dest:   {cfg.dest}")
    print(f"rclone: {cfg.rclone_binary}")
    print(f"bwlimit: {cfg.bwlimit or 'off'}")
    print()
    summary = db.summary()
    if not summary:
        print("no work items; run 'ferry plan'")
    for phase, statuses in summary.items():
        parts = ", ".join(f"{k}={v}" for k, v in sorted(statuses.items()))
        print(f"{phase:12s} {parts}")
    print()
    paused = db.meta_get("cap_paused_until")
    if paused:
        print(f"cap paused until: {paused}")
    server_side = db.meta_get("server_side_ok", "unknown")
    print(f"server-side copy: {server_side}")
    plan_path = cfg.work_dir / "plan.json"
    if plan_path.exists():
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        print(
            f"plan: files={plan.get('copy_files'):,} extract={plan.get('extract_items')} "
            f"scope={plan.get('scope')} generated={plan.get('generated_at')}"
        )
    rows = db.items(status="failed") + db.items(status="blocked")
    for row in rows[:20]:
        print(f"  {row['status']:7s} {row['phase']:9s} {row['key']}: {(row['last_error'] or '')[:160]}")
    if getattr(args, "folders", False):
        print()
        _print_folder_status(cfg, db)
    return EXIT_OK


def cmd_verify(cfg: Config, args) -> int:
    rc = Rclone(cfg)
    db = State(cfg.state_db)
    reports = []
    if args.what in {"copy", "all"}:
        print("verifying copy (size-only, one-way)...")
        report = verify_copy(
            cfg,
            rc,
            db,
            limit=args.limit,
            include_pending=args.include_pending,
            checksum=args.checksum,
        )
        reports.append(report)
    if args.what in {"extract", "all"}:
        print("verifying extracts...")
        report = verify_extract(
            cfg, rc, db, limit=args.limit, check_source=args.check_source
        )
        reports.append(report)
    if args.what in {"dirs", "all"}:
        print("verifying empty folders...")
        reports.append(verify_dirs(cfg, rc, db))
    ok = True
    for report in reports:
        path = write_report(cfg, report)
        print(f"{report.kind}: {'PASS' if report.ok else 'FAIL'} ({path})")
        for check in report.checks:
            if not check.ok:
                print(f"  FAIL {check.name}: {check.detail[:300]}")
        ok = ok and report.ok
    return EXIT_OK if ok else EXIT_FAIL


def cmd_doctor(cfg: Config, args) -> int:
    print("Folder Ferry doctor")
    print(f"  config: {cfg.config_path}")
    try:
        mode = oct(cfg.config_path.stat().st_mode & 0o777)
        print(f"  config mode: {mode}")
    except OSError:
        pass
    print(f"  rclone binary: {cfg.rclone_binary}")
    cmd = [str(cfg.rclone_binary)]
    if cfg.rclone_config:
        cmd += ["--config", cfg.rclone_config]
    try:
        res = subprocess.run(
            cmd + ["config", "file"], capture_output=True, text=True, timeout=30
        )
        if res.returncode == 0:
            print("  rclone config:", (res.stdout or res.stderr).strip().splitlines()[-1])
    except (OSError, subprocess.TimeoutExpired):
        print("  rclone config: unavailable")
    print("  tokens are stored by rclone, never in this repository")
    print()
    args.dry_run = True
    return cmd_preflight(cfg, args)


def cmd_reset(cfg: Config, args) -> int:
    db = State(cfg.state_db)
    phases = ["copy", "extract", "duplicates"] if args.phase == "all" else [args.phase]
    total = 0
    for phase in phases:
        total += db.reset_phase(phase, args.key)
    print(f"reset {total} item(s) to pending")
    return EXIT_OK


def cmd_stop(cfg: Config, args) -> int:
    path = cfg.state_db.parent / "STOP"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(now_iso() + "\n", encoding="utf-8")
    print(f"stop flag written: {path}")
    return EXIT_OK


def _toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def _set_toml_value(text: str, section: str, key: str, value) -> str:
    """Replace a key inside a TOML section, preserving the rest of the file."""
    lines = text.splitlines()
    current = None
    insert_at = None
    replaced = False
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if current == section and insert_at is None:
                insert_at = i
            current = stripped[1:-1].strip()
            continue
        if current == section and re.match(rf"^{re.escape(key)}\s*=", stripped):
            lines[i] = f"{key} = {_toml_value(value)}"
            replaced = True
            break
    if not replaced:
        if insert_at is not None:
            lines.insert(insert_at, f"{key} = {_toml_value(value)}")
        else:
            lines.append(f"{key} = {_toml_value(value)}")
    return "\n".join(lines) + "\n"


def _list_remotes(rclone: str, rclone_config: str = "") -> set[str]:
    cmd = [rclone]
    if rclone_config:
        cmd += ["--config", rclone_config]
    cmd += ["listremotes"]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return {
        line.strip().rstrip(":")
        for line in res.stdout.splitlines()
        if line.strip().endswith(":")
    }


def _gd1_is_scoped(rclone: str, rclone_config: str = "") -> bool:
    cmd = [rclone]
    if rclone_config:
        cmd += ["--config", rclone_config]
    cmd += ["config", "show", "gd1"]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if result.returncode != 0:
        return False
    for line in (result.stdout or "").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == "root_folder_id":
            return bool(value.strip())
    return False


def _folder_id(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    m = re.search(r"/folders/([A-Za-z0-9_-]+)", value)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{10,}", value):
        return value
    return ""


def cmd_setup(args) -> int:
    config_path = Path(args.config) if getattr(args, "config", None) else DEFAULT_CONFIG
    if not config_path.exists():
        template = PACKAGE_ROOT / "config.example.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
        config_path.chmod(0o600)
        print(f"created {config_path}")
    cfg = load_config(config_path)
    rclone = str(cfg.rclone_binary)
    if not cfg.rclone_binary.exists():
        found = shutil.which("rclone")
        if found:
            rclone = found
        else:
            print("rclone was not found. Run ./install.sh first, or set [rclone] binary.")
            return EXIT_FAIL

    print("\nFolder Ferry — guided setup\n")
    print("This creates the two rclone remotes and writes your config.")
    print("Detailed Google Cloud + OAuth steps: docs/SETUP.md\n")

    remotes = _list_remotes(rclone, cfg.rclone_config)
    if not {"gd1", "gd2"}.issubset(remotes):
        print("[1/5] Google Cloud + OAuth client")
        print("  Project:   https://console.cloud.google.com/projectcreate")
        print("  Drive API: https://console.cloud.google.com/apis/library/drive.googleapis.com")
        print("  Auth:      https://console.cloud.google.com/auth/overview")
        print("  Clients:   https://console.cloud.google.com/auth/clients")
        print("\n  One External consent screen + one Desktop OAuth client is enough.")
        print("  Add both Google accounts as test users and publish the app.\n")
        if sys.stdin.isatty():
            answer = input("Open these Google Cloud pages in your browser? [y/N]: ").strip().lower()
            if answer in {"y", "yes"}:
                import webbrowser
                for url in (
                    "https://console.cloud.google.com/projectcreate",
                    "https://console.cloud.google.com/apis/library/drive.googleapis.com",
                    "https://console.cloud.google.com/auth/overview",
                    "https://console.cloud.google.com/auth/clients",
                ):
                    webbrowser.open(url)
        print("[2/5] rclone remotes")
        print("Create TWO rclone remotes in the next screen:\n")
        print("  gd1 = SOURCE Google Drive")
        print("        set root_folder_id now, or setup applies it after the folder prompt")
        print("  gd2 = DESTINATION Google Drive")
        print("        leave root_folder_id blank\n")
        print("Use the same own OAuth client_id/secret for both.")
        print("Paste the Client ID and Client Secret into rclone; they never go into this repo.")
        print("If the browser opens the wrong Google account, use a private window.")
        print("Google Cloud Console -> enable Drive API -> OAuth consent screen")
        print("(External) -> add both accounts as test users -> create a Desktop")
        print("OAuth client. Publish the app to avoid 7-day testing-token expiry.\n")
        if not sys.stdin.isatty():
            print("stdin is not a terminal; run this command in your terminal.")
            return EXIT_FAIL
        input("Press Enter to open rclone config; press q when both remotes exist... ")
        cmd = [rclone]
        if cfg.rclone_config:
            cmd += ["--config", cfg.rclone_config]
        cmd += ["config"]
        try:
            subprocess.call(cmd)
        except OSError as exc:
            print(f"could not start rclone: {exc}", file=sys.stderr)
            return EXIT_FAIL
        remotes = _list_remotes(rclone, cfg.rclone_config)
        if not {"gd1", "gd2"}.issubset(remotes):
            print("\ngd1 and gd2 are both required. Create the missing remote(s) and rerun setup.")
            return EXIT_FAIL
    else:
        print("[1/5] Google Cloud + OAuth client: already configured")
        print("[2/5] rclone remotes: already present")
    token_cmd = [rclone]
    if cfg.rclone_config:
        token_cmd += ["--config", cfg.rclone_config]
    token_cmd += ["config", "file"]
    try:
        token_out = subprocess.run(token_cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        token_out = None
    if token_out is not None and token_out.returncode == 0:
        token_path = (token_out.stdout or token_out.stderr).strip().splitlines()[-1]
        print(f"Tokens are stored by rclone at: {token_path}")

    print("\n[3/5] Source folder")
    scoped = _gd1_is_scoped(rclone, cfg.rclone_config)
    source_for_config = cfg.source
    if sys.stdin.isatty():
        folder_input = input(
            "\nSource folder URL or ID"
            + ("" if not scoped else " (blank: gd1 already points at the folder)")
            + ": "
        ).strip()
        if folder_input:
            folder_id = _folder_id(folder_input)
            if not folder_id:
                print("That does not look like a Drive folder URL or ID.", file=sys.stderr)
                return EXIT_FAIL
            update = [rclone]
            if cfg.rclone_config:
                update += ["--config", cfg.rclone_config]
            update += ["config", "update", "gd1", "root_folder_id", folder_id]
            try:
                result = subprocess.run(update, capture_output=True, text=True, timeout=60)
            except (OSError, subprocess.TimeoutExpired) as exc:
                result = None
                print("  could not set root_folder_id automatically:", exc)
            if result is not None and result.returncode == 0:
                print("  scoped gd1 to the source folder ID")
                source_for_config = "gd1:"
            else:
                if result is not None:
                    print("  could not set root_folder_id automatically:", (result.stderr or result.stdout).strip()[:300])
                print("  Set it manually, then rerun setup:")
                print("    rclone config update gd1 root_folder_id THE_FOLDER_ID")
                return EXIT_FAIL
        elif not scoped:
            print("A source folder URL/ID is required so gd1 cannot start at the whole Drive.", file=sys.stderr)
            return EXIT_FAIL
    print("\nRemote check:")
    try:
        about = subprocess.run(
            [rclone] + (["--config", cfg.rclone_config] if cfg.rclone_config else [])
            + ["about", "gd2:"],
            capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print("  gd2: check failed:", exc)
        about = None
    if about is not None and about.returncode == 0:
        about_lines = (about.stdout or "").strip().splitlines()
        print("  gd2:", about_lines[0] if about_lines else "OK")
    elif about is not None:
        print("  gd2: check failed:", (about.stderr or about.stdout).strip()[:300])
    try:
        top = subprocess.run(
            [rclone] + (["--config", cfg.rclone_config] if cfg.rclone_config else [])
            + ["lsf", "gd1:", "--dirs-only"],
            capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print("  gd1: check failed:", exc)
        top = None
    if top is not None and top.returncode == 0:
        names = [x for x in (top.stdout or "").splitlines() if x.strip()]
        print(f"  gd1: source listing OK ({len(names)} top-level folders)")
        for name in names[:8]:
            print(f"      {name}")
        if len(names) > 8:
            print("      ...")
    elif top is not None:
        print("  gd1: check failed:", (top.stderr or top.stdout).strip()[:300])

    if not sys.stdin.isatty():
        print("stdin is not a terminal; rerun setup in your terminal.")
        return EXIT_FAIL

    print("[4/5] Destination + limits")
    default_name = cfg.inventory_root_name
    if not default_name and ":" in cfg.source:
        path_part = cfg.source.split(":", 1)[1].strip().strip("/")
        if path_part:
            default_name = path_part.rsplit("/", 1)[-1]
    source_name = input(
        f"\nSource folder name for the safety guard (optional) [{default_name}]: "
    ).strip() or default_name
    if "/" in source_name:
        print("The scope guard takes a folder name, not a path.", file=sys.stderr)
        return EXIT_FAIL
    dest = input(f"Destination root on gd2 [{cfg.dest}]: ").strip() or cfg.dest
    if not dest.startswith("gd2:"):
        dest = "gd2:" + dest
    raw_mbps = input(f"Upload Mbps [{cfg.upload_mbps}]: ").strip()
    try:
        mbps = float(raw_mbps) if raw_mbps else cfg.upload_mbps
    except ValueError:
        print("upload speed must be a number", file=sys.stderr)
        return EXIT_FAIL
    if mbps < 0:
        print("upload speed must be >= 0", file=sys.stderr)
        return EXIT_FAIL
    raw_expected = input(
        f"Expected source size in GB for the space check (0 = skip) [{cfg.expected_bytes / 1_000_000_000:.1f}]: "
    ).strip()
    try:
        expected_gb = float(raw_expected) if raw_expected else cfg.expected_bytes / 1_000_000_000
    except ValueError:
        print("expected size must be a number", file=sys.stderr)
        return EXIT_FAIL
    if expected_gb < 0:
        print("expected size must be >= 0", file=sys.stderr)
        return EXIT_FAIL

    text = config_path.read_text(encoding="utf-8")
    text = _set_toml_value(text, "rclone", "binary", rclone)
    text = _set_toml_value(text, "remotes", "source", source_for_config)
    text = _set_toml_value(text, "remotes", "inventory_root_name", source_name)
    text = _set_toml_value(text, "remotes", "dest", dest)
    text = _set_toml_value(text, "transfer", "upload_mbps", mbps)
    text = _set_toml_value(text, "transfer", "expected_gb", expected_gb)
    tmp = config_path.with_suffix(config_path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(config_path)
    print(f"\nwrote {config_path}")
    print(f"  source: {cfg2.source}")
    print(f"  dest:   {dest}")
    print(f"  scope guard: {source_name or 'off'}")

    cfg2 = load_config(config_path)
    print("\nShare the source folder with the destination account as Viewer.")
    print("This enables server-side copy and avoids downloading everything locally.")
    shared = input("Have you shared it yet? [y/N]: ").strip().lower()
    preflight_ok = False
    if shared in {"y", "yes"}:
        print("\n[5/5] Preflight")
        answer = input("Run preflight now? It writes and removes a temp folder on gd2. [Y/n]: ").strip().lower()
        if answer not in {"n", "no"}:
            rc = Rclone(cfg2)
            db = State(cfg2.state_db)
            report = run_preflight(cfg2, rc, db)
            for check in report["checks"]:
                print(f"[{check['status'].upper():7s}] {check['name']}: {check['detail']}")
            if not report["ok"]:
                print("\nPreflight found a problem. Fix it, then run:")
                print("  ferry doctor")
                print("  ferry preflight --yes")
                return EXIT_FAIL
            preflight_ok = True
    else:
        print("\nSkipping preflight. Share the folder, then run:")
        print("  ferry preflight --yes")
    print("\nSetup complete. Next:")
    if shared in {"y", "yes"} and not preflight_ok:
        print("  (preflight was skipped; run it when ready: ferry preflight --yes)")
    print("  ferry start             # plan + run; safest one-command start")
    print("  ferry doctor")
    print("  ferry status --folders")
    print("  ferry watch")
    print("  ferry stop")
    return EXIT_OK

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ferry")
    parser.add_argument("--config", help="path to config.toml")
    parser.add_argument("--dry-run", action="store_true", help="print mutating commands only")
    parser.add_argument("--yes", action="store_true", help="skip confirmation")
    sub = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS)
    common.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
    common.add_argument("--yes", action="store_true", default=argparse.SUPPRESS, help="skip confirmation")

    p = sub.add_parser("setup", parents=[common], help="guided first-time login, destination and preflight")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("preflight", parents=[common], help="test source/dest/permissions/archive support")
    p.set_defaults(func=cmd_preflight)

    p = sub.add_parser("plan", parents=[common], help="build the resumable work plan")
    p.add_argument("--scope", choices=["full", "memories"], default="full")
    p.add_argument("--refresh", action="store_true", default=True)
    p.add_argument("--no-duplicates", action="store_true")
    p.add_argument("--no-empty-dirs", action="store_true")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("archives", parents=[common], help="create a reviewable inventory/archives.csv")
    p.add_argument("--force", action="store_true", help="overwrite an existing archives.csv")
    p.set_defaults(func=cmd_archives)

    p = sub.add_parser("run", parents=[common], help="run copy/extract/duplicate phases")
    p.add_argument(
        "--phase",
        choices=["all", "copy", "extract", "dirs", "duplicates"],
        default="all",
    )
    p.add_argument(
        "--minutes",
        type=int,
        default=None,
        help="run window in minutes; 0 = until stopped",
    )
    p.add_argument("--max-items", type=int, default=None, help="stop after N work items")
    p.add_argument("--scope", choices=["full", "memories"], default="full")
    p.add_argument("--no-refresh", action="store_true", help="use the existing plan")
    p.add_argument("--no-duplicates", action="store_true")
    p.add_argument("--no-empty-dirs", action="store_true")
    p.add_argument("--ignore-pause", action="store_true")
    p.add_argument("--clear-pause", action="store_true")
    p.add_argument(
        "--no-server-side",
        action="store_true",
        help="force normal upload/download for this run (mixed ownership fallback)",
    )
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("start", parents=[common], help="one command: build plan and run all phases")
    p.add_argument(
        "--minutes",
        type=int,
        default=None,
        help="run window in minutes; 0 = until stopped",
    )
    p.add_argument("--max-items", type=int, default=None, help="stop after N work items")
    p.add_argument("--scope", choices=["full", "memories"], default="full")
    p.add_argument("--no-refresh", action="store_true", help="use the existing plan")
    p.add_argument("--no-duplicates", action="store_true")
    p.add_argument("--no-empty-dirs", action="store_true")
    p.add_argument("--ignore-pause", action="store_true")
    p.add_argument("--clear-pause", action="store_true")
    p.add_argument(
        "--no-server-side",
        action="store_true",
        help="force normal upload/download for this run (mixed ownership fallback)",
    )
    p.set_defaults(func=cmd_run, phase="all")

    p = sub.add_parser("status", parents=[common], help="show plan and work state")
    p.add_argument("--folders", action="store_true", help="show per-top-level-folder progress")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("watch", parents=[common], help="live folder-wise progress screen")
    p.add_argument("--interval", type=int, default=2, help="refresh seconds (default 2)")
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("verify", parents=[common], help="verify copied and extracted content")
    p.add_argument("--what", choices=["copy", "extract", "dirs", "all"], default="all")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--include-pending", action="store_true")
    p.add_argument("--checksum", action="store_true", help="compare MD5 hashes, not just sizes")
    p.add_argument("--check-source", action="store_true", help="re-hash source archive manifests")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("doctor", parents=[common], help="diagnose setup without writing to Drive")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("reset", parents=[common], help="mark work items pending again")
    p.add_argument("--phase", choices=["copy", "extract", "duplicates", "all"], default="all")
    p.add_argument("--key", default=None, help="specific item key, e.g. extract:<sha1>")
    p.set_defaults(func=cmd_reset)

    p = sub.add_parser("stop", parents=[common], help="request a graceful stop")
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("version", parents=[common], help="print tool version")
    p.set_defaults(func=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "version":
        print(f"ferry {VERSION}")
        return EXIT_OK

    if args.command == "setup":
        try:
            return int(cmd_setup(args))
        except (ConfigError, FolderFerryError, OSError, ValueError) as exc:
            print(f"setup error: {exc}", file=sys.stderr)
            return EXIT_FAIL

    cfg: Config | None = None
    try:
        cfg = load_config(args.config)
        cfg.create_dirs()
        _setup_logging(cfg)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return EXIT_FAIL

    try:
        return int(args.func(cfg, args))
    except StopRequested as exc:
        print(f"stopped: {exc}", file=sys.stderr)
        return EXIT_STOP
    except KeyboardInterrupt:
        print("interrupted; rerun to resume", file=sys.stderr)
        return EXIT_STOP
    except FolderFerryError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
