"""Read the reviewed inventory artifacts."""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config
from .util import parent_rel, strip_prefix

ARCHIVE_EXTS = {
    ".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst",
}
LIVE_DUPLICATES_NAME = "duplicates_live.json"


@dataclass(frozen=True)
class Archive:
    rel: str
    inventory_path: str
    file_id: str
    size: int | None
    category: str
    reason: str
    entries: int | None
    media_entries: int | None


@dataclass
class DuplicateGroup:
    rel_path: str
    parent: str
    name: str
    ids: list[str] = field(default_factory=list)


def _int(value: str | None) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except ValueError:
        return None


def load_archives(cfg: Config) -> list[Archive]:
    if not cfg.archives_csv.exists():
        return []
    out: list[Archive] = []
    with cfg.archives_csv.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            rel = strip_prefix(row["path"], cfg.inventory_root_name)
            out.append(
                Archive(
                    rel=rel,
                    inventory_path=row["path"],
                    file_id=row.get("id", ""),
                    size=_int(row.get("size_bytes")),
                    category=row.get("category", "keep"),
                    reason=row.get("reason", ""),
                    entries=_int(row.get("entries")),
                    media_entries=_int(row.get("media_entries")),
                )
            )
    seen: dict[str, Archive] = {}
    for archive in out:
        if archive.rel in seen:
            raise ValueError(f"duplicate archive path in archives.csv: {archive.rel}")
        seen[archive.rel] = archive
    return out


def extract_archives(cfg: Config) -> list[Archive]:
    return [a for a in load_archives(cfg) if a.category == "extract"]


def load_duplicates(cfg: Config) -> list[DuplicateGroup]:
    if not cfg.duplicates_csv.exists():
        return []
    groups: dict[str, DuplicateGroup] = {}
    with cfg.duplicates_csv.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            rel = strip_prefix(row["path"], cfg.inventory_root_name)
            key = rel
            group = groups.get(key)
            if group is None:
                group = DuplicateGroup(
                    rel_path=rel,
                    parent=parent_rel(rel),
                    name=row["name"],
                )
                groups[key] = group
            group.ids.append(row["id"])
    return list(groups.values())


def live_duplicates_path(cfg: Config) -> Path:
    return cfg.work_dir / LIVE_DUPLICATES_NAME


def save_live_duplicates(cfg: Config, groups: list[DuplicateGroup]) -> Path:
    path = live_duplicates_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    payload = [
        {
            "rel_path": g.rel_path,
            "parent": g.parent,
            "name": g.name,
            "ids": list(g.ids),
        }
        for g in groups
    ]
    tmp.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    tmp.replace(path)
    return path


def load_live_duplicates(cfg: Config) -> list[DuplicateGroup]:
    path = live_duplicates_path(cfg)
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    out: list[DuplicateGroup] = []
    for row in data:
        out.append(
            DuplicateGroup(
                rel_path=row["rel_path"],
                parent=row.get("parent", ""),
                name=row.get("name", ""),
                ids=list(row.get("ids", [])),
            )
        )
    return out


def load_stats(cfg: Config) -> dict:
    path: Path = cfg.inventory_dir / "stats.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))
