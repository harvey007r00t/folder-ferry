"""Small helpers shared by Folder Ferry."""
from __future__ import annotations

import datetime as dt
import hashlib
import re
from pathlib import Path

VERSION = "1.0.0"


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def sha1_text(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def human_bytes(n: float | int | None) -> str:
    if not n:
        return "0 B"
    n = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TiB"


def safe_key(text: str, max_len: int = 80) -> str:
    key = re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("._-")
    return (key or "root")[:max_len]


def join_remote(base: str, rel: str) -> str:
    """Join an rclone remote/path or a local path with a relative path."""
    base = base.rstrip("/")
    rel = rel.strip("/")
    if not rel or rel == ".":
        return base
    if base.endswith(":"):
        return base + rel
    return base + "/" + rel


def parent_rel(rel: str) -> str:
    rel = rel.strip("/")
    if "/" not in rel:
        return ""
    return rel.rsplit("/", 1)[0]


def strip_prefix(path: str, prefix: str) -> str:
    prefix = prefix.strip("/")
    path = path.strip("/")
    if prefix and (path == prefix or path.startswith(prefix + "/")):
        return path[len(prefix):].lstrip("/")
    return path


def bwlimit_for_mbps(upload_mbps: float) -> str | None:
    """Convert decimal Mbps to rclone's MiB/s bandwidth string."""
    if upload_mbps <= 0:
        return None
    mib_per_s = (upload_mbps * 1_000_000 / 8) / (1024 * 1024)
    return f"{mib_per_s:.3f}M"


def parse_clock(value: str) -> dt.time:
    hh, mm = value.split(":")
    return dt.time(int(hh), int(mm))


def available_memory_bytes() -> int | None:
    """MemAvailable on Linux, None elsewhere."""
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False
