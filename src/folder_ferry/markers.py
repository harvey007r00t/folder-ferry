"""Self-contained extraction markers stored on the destination.

A marker is the source of truth that one archive was fully extracted and
verified. It contains the archive entry manifest so verification does not
need to re-read the source archive.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from .config import Config
from .errors import RcloneError
from .rclone import Rclone
from .util import VERSION, join_remote, now_iso, sha1_text, sha256_bytes

MARKER_VERSION = 1


@dataclass
class Marker:
    source: str
    source_size: int | None
    dest_dir: str
    entry_count: int
    total_bytes: int
    entries: list[dict]
    extracted_at: str
    tool_version: str
    rclone_version: str

    def as_dict(self) -> dict:
        payload = {
            "version": MARKER_VERSION,
            "source": self.source,
            "source_size": self.source_size,
            "dest_dir": self.dest_dir,
            "entry_count": self.entry_count,
            "total_bytes": self.total_bytes,
            "entries": self.entries,
            "manifest_sha256": manifest_digest(self.entries),
            "extracted_at": self.extracted_at,
            "tool_version": self.tool_version,
            "rclone_version": self.rclone_version,
        }
        return payload


def manifest_digest(entries: list[dict]) -> str:
    canonical = "\n".join(
        f"{e['path']}\0{e['size']}" for e in sorted(entries, key=lambda x: x["path"])
    )
    return sha256_bytes(canonical.encode("utf-8"))


def marker_key(rel: str) -> str:
    return sha1_text(rel)


def marker_path(cfg: Config, rel: str) -> str:
    return join_remote(
        cfg.dest, f"{cfg.marker_prefix}/state/extract/{marker_key(rel)}.json"
    )


def read_marker(rc: Rclone, path: str) -> dict | None:
    try:
        raw = rc.cat(path)
    except RcloneError:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("version") != MARKER_VERSION:
        return None
    if not all(k in data for k in ("source", "entries", "manifest_sha256")):
        return None
    if manifest_digest(data["entries"]) != data["manifest_sha256"]:
        return None
    return data


def marker_matches(data: dict, rel: str, size: int | None) -> bool:
    if data.get("source") != rel:
        return False
    if size is not None and data.get("source_size") not in (None, size):
        return False
    return True


def write_marker(rc: Rclone, cfg: Config, marker: Marker) -> dict:
    payload = marker.as_dict()
    path = marker_path(cfg, marker.source)
    rc.rcat(path, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    readback = read_marker(rc, path)
    if readback is None or readback.get("manifest_sha256") != payload["manifest_sha256"]:
        raise RcloneError(f"marker write verification failed: {path}")
    return readback


def make_marker(
    *,
    source: str,
    source_size: int | None,
    dest_dir: str,
    entries: list[dict],
    rclone_version: str,
) -> Marker:
    total = sum(int(e.get("size") or 0) for e in entries)
    return Marker(
        source=source,
        source_size=source_size,
        dest_dir=dest_dir,
        entry_count=len(entries),
        total_bytes=total,
        entries=entries,
        extracted_at=now_iso(),
        tool_version=VERSION,
        rclone_version=rclone_version,
    )
