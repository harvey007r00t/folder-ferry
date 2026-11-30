"""Preflight: prove access, permissions, storage and archive support before a real run."""
from __future__ import annotations

import json
import shutil
from dataclasses import dataclass

from .config import Config
from .errors import RcloneError
from .inventory import extract_archives
from .rclone import Rclone
from .state import State
from .util import available_memory_bytes, human_bytes, join_remote, now_iso


@dataclass
class Check:
    name: str
    status: str  # ok | warn | fail | skipped
    detail: str = ""


def _report(cfg: Config, checks: list[Check], started: str) -> dict:
    payload = {
        "started": started,
        "finished": now_iso(),
        "ok": not any(c.status == "fail" for c in checks),
        "checks": [c.__dict__ for c in checks],
    }
    cfg.reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = payload["finished"].replace(":", "").replace("-", "")
    (cfg.reports_dir / f"preflight-{stamp}.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return payload


def run_preflight(
    cfg: Config, rc: Rclone, db: State, *, dry_run: bool = False
) -> dict:
    started = now_iso()
    checks: list[Check] = []

    try:
        version = rc.version_tuple()
        if version >= (1, 72):
            checks.append(Check("rclone version", "ok", rc.version()))
        else:
            checks.append(Check("rclone version", "fail", f"{rc.version()} < v1.72"))
    except RcloneError as exc:
        checks.append(Check("rclone version", "fail", str(exc)))
        return _report(cfg, checks, started)

    try:
        top = rc.lsf_top(cfg.source)
        checks.append(Check("source access", "ok", f"{len(top)} top-level entries"))
    except RcloneError as exc:
        checks.append(Check("source access", "fail", str(exc)))
        return _report(cfg, checks, started)

    root_name = cfg.inventory_root_name.strip("/")
    top_names = {t.rstrip("/").split("/", 1)[0] for t in top}
    if root_name and root_name in top_names:
        checks.append(
            Check(
                "source scope",
                "fail",
                f"source is the parent of '{root_name}', not the folder. "
                "Set gd1 root_folder_id to the source folder ID "
                f"or source = \"gd1:{root_name}\".",
            )
        )
    else:
        scope_label = f"inside '{root_name}'" if root_name else "source"
        checks.append(
            Check("source scope", "ok", f"{scope_label}: {len(top)} top-level entries")
        )

    try:
        free_local = shutil.disk_usage(cfg.project_root).free
        need = int(cfg.local_min_free_gb * 1_000_000_000)
        if free_local >= need:
            checks.append(
                Check(
                    "local disk",
                    "ok",
                    f"{human_bytes(free_local)} free; no local staging is used",
                )
            )
        elif free_local >= 200_000_000:
            checks.append(
                Check(
                    "local disk",
                    "warn",
                    f"{human_bytes(free_local)} free; runtime needs only metadata/logs",
                )
            )
        else:
            checks.append(
                Check(
                    "local disk",
                    "fail",
                    f"{human_bytes(free_local)} free; free at least 200 MB for state/logs",
                )
            )
    except OSError as exc:
        checks.append(Check("local disk", "warn", str(exc)))

    mem = available_memory_bytes()
    if mem is None:
        checks.append(Check("system memory", "skipped", "not reported on this platform"))
    elif mem >= 512 * 1024 * 1024:
        checks.append(
            Check("system memory", "ok", f"{human_bytes(mem)} available; rclone buffers are bounded")
        )
    elif mem >= 200 * 1024 * 1024:
        checks.append(
            Check(
                "system memory",
                "warn",
                f"{human_bytes(mem)} available; reduce --transfers/chunk size if needed",
            )
        )
    else:
        checks.append(
            Check("system memory", "fail", f"{human_bytes(mem)} available; need at least 200 MB")
        )

    about = rc.about(cfg.dest)
    if about:
        free = about.get("free")
        if free is None and about.get("total") is not None and about.get("used") is not None:
            free = max(0, int(about["total"]) - int(about["used"]))
        if free is not None:
            if cfg.expected_bytes <= 0:
                checks.append(
                    Check(
                        "destination space",
                        "warn",
                        f"free {human_bytes(free)}; set expected_gb to enable the minimum check",
                    )
                )
            elif int(free) >= cfg.expected_bytes:
                checks.append(
                    Check(
                        "destination space",
                        "ok",
                        f"free {human_bytes(free)} >= expected {human_bytes(cfg.expected_bytes)}",
                    )
                )
            else:
                checks.append(
                    Check(
                        "destination space",
                        "fail",
                        f"free {human_bytes(free)} < expected {human_bytes(cfg.expected_bytes)}",
                    )
                )
        else:
            checks.append(Check("destination space", "warn", "free space not reported"))
    else:
        checks.append(Check("destination space", "warn", "rclone about not supported for this remote"))

    try:
        top_items = rc.lsjson_files(cfg.source, recursive=False)
    except RcloneError as exc:
        checks.append(Check("small-file probe", "fail", str(exc)))
        top_items = []

    small = None
    for item in top_items:
        if item.get("IsDir"):
            continue
        size = int(item.get("Size") or 0)
        if 0 < size <= 20_000_000 and (small is None or size < int(small.get("Size") or 0)):
            small = item
    if small is None:
        for directory in [t for t in top if "." not in t.split("/")[-1]][:5]:
            try:
                for item in rc.lsjson_files(join_remote(cfg.source, directory), recursive=False):
                    if item.get("IsDir"):
                        continue
                    size = int(item.get("Size") or 0)
                    if 0 < size <= 20_000_000 and (
                        small is None or size < int(small.get("Size") or 0)
                    ):
                        small = item
            except RcloneError:
                continue

    preflight = join_remote(cfg.dest, f"{cfg.marker_prefix}/preflight")
    server_side_ok = False

    if not small:
        checks.append(Check("upload probe", "skipped", "no small top-level file found"))
        checks.append(Check("server-side copy", "skipped", "no probe file"))
    elif dry_run:
        checks.append(Check("upload probe", "skipped", "dry run"))
        checks.append(Check("server-side copy", "skipped", "dry run"))
    else:
        src_probe = join_remote(cfg.source, small["Path"])
        dst_upload = f"{preflight}/upload.bin"
        try:
            rc.copyto(src_probe, dst_upload)
            checks.append(Check("upload probe", "ok", f"wrote {human_bytes(small.get('Size'))}"))
        except RcloneError as exc:
            checks.append(Check("upload probe", "fail", str(exc)))

        if cfg.server_side:
            try:
                rc.copyto(src_probe, f"{preflight}/server-side.bin", server_side=True)
                server_side_ok = True
                checks.append(Check("server-side copy", "ok", "cross-account copy works"))
            except RcloneError as exc:
                server_side_ok = False
                if exc.category in {"auth", "quota"}:
                    checks.append(Check("server-side copy", "fail", str(exc)))
                else:
                    checks.append(
                        Check(
                            "server-side copy",
                            "warn",
                            "blocked; normal download/upload will be used "
                            f"({exc.category})",
                        )
                    )
        else:
            checks.append(Check("server-side copy", "warn", "disabled in config"))
        db.meta_set("server_side_ok", "true" if server_side_ok else "false")

        if server_side_ok:
            for check in checks:
                if check.name == "upload probe" and check.status == "fail":
                    check.status = "warn"
                    check.detail += " (server-side copy works; upload not required)"

        archives = sorted(
            [a for a in extract_archives(cfg) if a.size],
            key=lambda a: a.size or 0,
        )
        if not archives:
            checks.append(Check("archive extract", "skipped", "no approved extract archive"))
        else:
            probe = archives[0]
            try:
                if (probe.size or 0) > 100_000_000:
                    checks.append(
                        Check(
                            "archive extract",
                            "warn",
                            f"smallest approved zip is {human_bytes(probe.size)}; probe is large",
                        )
                    )
                rc.archive_extract(
                    join_remote(cfg.source, probe.rel),
                    f"{preflight}/extract",
                    bwlimit=cfg.bwlimit,
                    max_duration_min=15,
                    log_name="preflight-extract",
                )
                extracted = rc.lsjson_files(f"{preflight}/extract")
                checks.append(
                    Check(
                        "archive extract",
                        "ok" if extracted else "fail",
                        f"{len(extracted)} files from {probe.rel}",
                    )
                )
            except RcloneError as exc:
                checks.append(Check("archive extract", "fail", str(exc)))

        try:
            rc.purge_preflight()
            checks.append(Check("preflight cleanup", "ok", "temp files removed"))
        except RcloneError as exc:
            checks.append(Check("preflight cleanup", "warn", f"cleanup failed: {exc}"))

    return _report(cfg, checks, started)
