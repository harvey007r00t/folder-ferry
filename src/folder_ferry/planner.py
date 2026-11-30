"""Build the resumable work plan from the live source listing + reviewed archive list."""
from __future__ import annotations

import fnmatch
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .errors import FolderFerryError, RcloneError
from .inventory import (
    ARCHIVE_EXTS,
    Archive,
    DuplicateGroup,
    extract_archives,
    load_archives,
    load_duplicates,
    save_live_duplicates,
)
from .rclone import Rclone
from .state import State
from .util import (
    join_remote,
    now_iso,
    parent_rel,
    safe_key,
    sha1_text,
    strip_prefix,
)

ROOT_KEY = "__root__"


@dataclass
class PlanResult:
    live_files: int
    copy_files: int
    copy_items: int
    extract_items: int
    extract_bytes: int
    missing_archives: list[str]
    duplicate_groups: int
    warnings: list[str]
    empty_dirs: int = 0

    def as_dict(self) -> dict:
        return {
            "live_files": self.live_files,
            "copy_files": self.copy_files,
            "copy_items": self.copy_items,
            "extract_items": self.extract_items,
            "extract_bytes": self.extract_bytes,
            "missing_archives": self.missing_archives,
            "duplicate_groups": self.duplicate_groups,
            "empty_dirs": self.empty_dirs,
            "warnings": self.warnings,
        }


def normalize_live(paths: list[str], root_name: str) -> list[str]:
    clean = [p.strip("/") for p in paths if p.strip("/")]
    prefix = root_name.strip("/")
    if prefix and clean and all(p == prefix or p.startswith(prefix + "/") for p in clean):
        clean = [strip_prefix(p, prefix) for p in clean]
    return clean


def _in_scope(rel: str, scope: str, memory_top_levels: list[str]) -> bool:
    if scope == "full":
        return True
    top = rel.split("/", 1)[0]
    return top in set(memory_top_levels)


def _excluded(rel: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(rel, pattern) for pattern in patterns)


def _live_duplicate_groups(by_path: dict[str, list[dict]]) -> list[DuplicateGroup]:
    """Live same-path duplicates, using Drive IDs. Empty when IDs are unavailable."""
    groups: list[DuplicateGroup] = []
    for rel, entries in by_path.items():
        ids = [str(e.get("ID")) for e in entries if e.get("ID")]
        if len(ids) < 2:
            continue
        name = str(entries[0].get("Name") or rel.rsplit("/", 1)[-1])
        groups.append(
            DuplicateGroup(
                rel_path=rel,
                parent=parent_rel(rel),
                name=name,
                ids=ids,
            )
        )
    groups.sort(key=lambda g: g.rel_path)
    return groups


def _fingerprint(rows: list[str], by_path: dict[str, list[dict]]) -> str:
    """Content fingerprint: path + size + mtime + ID for every live entry.

    A new file, a deleted file, a modified file or an added duplicate changes
    this fingerprint, which reopens a completed copy item.
    """
    parts: list[str] = []
    for rel in sorted(rows):
        entries = by_path.get(rel, [])
        if not entries:
            parts.append(f"{rel}\0")
            continue
        for e in sorted(entries, key=lambda x: str(x.get("ID") or x.get("ModTime") or "")):
            parts.append(
                f"{rel}\0{e.get('Size', '')}\0{e.get('ModTime', '')}\0{e.get('ID', '')}"
            )
    return sha1_text("\n".join(parts))


def _write_list(path: Path, rows: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(row + "\n")
    os.replace(tmp, path)


def copy_list_path(cfg: Config, key: str) -> Path:
    return cfg.work_dir / "copy" / f"{safe_key(key)}.txt"


def build_plan(
    cfg: Config,
    rc: Rclone,
    db: State,
    *,
    scope: str = "full",
    refresh: bool = False,
    include_duplicates: bool = True,
    include_empty_dirs: bool = True,
) -> PlanResult:
    if scope not in {"full", "memories"}:
        raise FolderFerryError(f"unknown scope: {scope}")

    warnings: list[str] = []
    by_path: dict[str, list[dict]] = {}
    raw_entries: list[dict] = []
    root_name = cfg.inventory_root_name.strip("/")
    try:
        raw_entries = rc.lsjson_files(cfg.source, recursive=True)
    except RcloneError as exc:
        warnings.append(f"metadata listing failed ({exc}); falling back to names only")
    if raw_entries:
        for entry in raw_entries:
            if entry.get("IsDir"):
                continue
            rel = strip_prefix(
                str(entry.get("Path") or entry.get("Name") or "").strip("/"),
                cfg.inventory_root_name,
            )
            if rel:
                by_path.setdefault(rel, []).append(entry)
        live = sorted(by_path)
        total_live = sum(len(v) for v in by_path.values())
    else:
        live = sorted(set(normalize_live(rc.lsf_files(cfg.source), cfg.inventory_root_name)))
        by_path = {rel: [] for rel in live}
        total_live = len(live)
    if not live:
        raise FolderFerryError(
            f"source listing is empty: {cfg.source}\n"
            "Check the remote, root_folder_id, and that the shared folder is visible."
        )
    if root_name:
        raw_paths = [
            str(e.get("Path") or e.get("Name") or "").strip("/")
            for e in raw_entries
        ]
        if not raw_entries:
            raw_paths = [
                p.strip("/")
                for p in rc.lsf_files(cfg.source)
                if p.strip("/")
            ]
        if any(p == root_name or p.startswith(root_name + "/") for p in raw_paths):
            raise FolderFerryError(
                f"source points at the parent of '{root_name}', not the folder itself.\n"
                "This would copy other top-level folders too. Fix one of these:\n"
                "  1. Set gd1 root_folder_id to the source folder ID\n"
                f"  2. Or set source = \"gd1:{root_name}\" in config.toml"
            )

    has_live_ids = any(e.get("ID") for e in raw_entries)
    live_duplicates = _live_duplicate_groups(by_path)
    archives = extract_archives(cfg)
    all_archives = load_archives(cfg)
    known_archive_paths = {a.rel for a in all_archives}
    extract_map: dict[str, Archive] = {a.rel: a for a in archives}
    live_set = set(live)
    missing = sorted(rel for rel in extract_map if rel not in live_set)
    if missing:
        warnings.append(f"{len(missing)} extract archives are not visible on the source")

    new_archives = sorted(
        rel
        for rel in live
        if os.path.splitext(rel)[1].lower() in ARCHIVE_EXTS
        and rel not in known_archive_paths
    )
    if new_archives:
        preview = ", ".join(new_archives[:5])
        if len(new_archives) > 5:
            preview += f", ... (+{len(new_archives) - 5})"
        warnings.append(
            f"{len(new_archives)} new archive(s) not in the reviewed list "
            f"will be copied as files: {preview}"
        )

    groups: dict[str, list[str]] = {}
    copy_files = 0
    for rel in live:
        if not _in_scope(rel, scope, cfg.memory_top_levels):
            continue
        if rel in extract_map:
            continue
        if _excluded(rel, cfg.exclude_patterns):
            continue
        key = rel.split("/", 1)[0] if "/" in rel else ROOT_KEY
        groups.setdefault(key, []).append(rel)
        copy_files += 1

    keys: set[str] = set()
    for key, rows in sorted(groups.items()):
        rows.sort()
        path = copy_list_path(cfg, key)
        _write_list(path, rows)
        item_key = f"copy:{key}"
        keys.add(item_key)
        group_bytes = 0
        for rel in rows:
            entries = by_path.get(rel) or []
            if isinstance(entries, dict):
                entries = [entries]
            sizes = [int(e.get("Size") or 0) for e in entries]
            if sizes:
                group_bytes += max(sizes)
        fingerprint = _fingerprint(rows, by_path)
        old = db.get("copy", item_key)
        if refresh and old is not None:
            old_detail = json.loads(old["detail_json"] or "{}")
            same = old_detail.get("fingerprint") == fingerprint
            if old["status"] == "stale" or (not same and old["status"] != "pending"):
                db.reset_item(old["id"])
        db.upsert_item(
            "copy",
            item_key,
            src="" if key == ROOT_KEY else key,
            dst="" if key == ROOT_KEY else key,
            bytes_total=group_bytes,
            detail={
                "files": len(rows),
                "bytes": group_bytes,
                "list": str(path),
                "scope": scope,
                "fingerprint": fingerprint,
                "built_at": now_iso(),
            },
        )
    if refresh:
        db.mark_pending_except("copy", keys)

    extract_keys: set[str] = set()
    extract_bytes = 0
    for rel, archive in sorted(extract_map.items()):
        if not _in_scope(rel, scope, cfg.memory_top_levels):
            continue
        if rel not in live_set:
            continue
        info = rc.stat(join_remote(cfg.source, rel))
        live_size = int(info.get("Size") or 0) if info else None
        if live_size and archive.size and live_size != archive.size:
            warnings.append(
                f"size changed for {rel}: inventory {archive.size} -> live {live_size}"
            )
        size = live_size or archive.size
        parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
        item_key = f"extract:{sha1_text(rel)}"
        extract_keys.add(item_key)
        extract_bytes += size or 0
        db.upsert_item(
            "extract",
            item_key,
            src=rel,
            dst=parent,
            bytes_total=size,
            detail={
                "archive_id": archive.file_id,
                "size": size,
                "inventory_size": archive.size,
                "reason": archive.reason,
                "entries": archive.entries,
                "media_entries": archive.media_entries,
                "built_at": now_iso(),
            },
        )
    if refresh:
        db.mark_pending_except("extract", extract_keys)

    empty_count = 0
    if include_empty_dirs and cfg.copy_empty_dirs:
        try:
            dirs = normalize_live(rc.lsf_dirs(cfg.source), cfg.inventory_root_name)
        except RcloneError as exc:
            warnings.append(f"could not list directories for empty-dir pass: {exc}")
            dirs = []
        with_files: set[str] = set()
        for rel in live:
            parts = rel.split("/")
            for i in range(1, len(parts)):
                with_files.add("/".join(parts[:i]))
        empty = sorted(
            d
            for d in dirs
            if d not in with_files and _in_scope(d, scope, cfg.memory_top_levels)
        )
        skeleton = cfg.work_dir / "skeleton"
        shutil.rmtree(skeleton, ignore_errors=True)
        skeleton_root = skeleton.resolve()
        for d in empty:
            target = (skeleton / d).resolve()
            if skeleton_root != target and skeleton_root not in target.parents:
                continue
            target.mkdir(parents=True, exist_ok=True)
        _write_list(cfg.work_dir / "empty_dirs.txt", empty)
        empty_count = len(empty)
        dirs_fingerprint = sha1_text("\n".join(empty))
        old_dirs = db.get("dirs", "dirs:empty")
        if refresh and old_dirs is not None:
            old_detail = json.loads(old_dirs["detail_json"] or "{}")
            same = old_detail.get("fingerprint") == dirs_fingerprint
            if old_dirs["status"] == "stale" or (not same and old_dirs["status"] != "pending"):
                db.reset_item(old_dirs["id"])
        if empty:
            db.upsert_item(
                "dirs",
                "dirs:empty",
                detail={
                    "count": empty_count,
                    "skeleton": str(skeleton),
                    "fingerprint": dirs_fingerprint,
                    "built_at": now_iso(),
                },
            )
        if refresh:
            db.mark_pending_except("dirs", {"dirs:empty"} if empty else set())
    else:
        if refresh:
            db.mark_pending_except("dirs", set())
        for row in db.items(phase="dirs", status="pending"):
            db.set_status(row["id"], "skipped")

    dup_groups: list[DuplicateGroup] = []
    if include_duplicates:
        if has_live_ids:
            save_live_duplicates(cfg, live_duplicates)
            source_groups = live_duplicates
        else:
            source_groups = load_duplicates(cfg)
        dup_groups = [
            g
            for g in source_groups
            if _in_scope(g.rel_path, scope, cfg.memory_top_levels)
        ]
        groups_fingerprint = sha1_text(
            "\n".join(f"{g.rel_path}\0{','.join(g.ids)}" for g in dup_groups)
        )
        old_dup = db.get("duplicates", "duplicates:all")
        current = 0
        changed = True
        if old_dup is not None:
            old_detail = json.loads(old_dup["detail_json"] or "{}")
            changed = old_detail.get("fingerprint") != groups_fingerprint
            current = 0 if changed else int(old_detail.get("current", 0))
            if old_dup["status"] == "stale" or (changed and old_dup["status"] != "pending"):
                db.reset_item(old_dup["id"])
        if dup_groups:
            db.upsert_item(
                "duplicates",
                "duplicates:all",
                detail={
                    "groups": len(dup_groups),
                    "current": current,
                    "fingerprint": groups_fingerprint,
                    "built_at": now_iso(),
                },
            )
        if refresh:
            db.mark_pending_except(
                "duplicates", {"duplicates:all"} if dup_groups else set()
            )
    if not include_duplicates:
        if has_live_ids:
            save_live_duplicates(cfg, [])
        for row in db.items(phase="duplicates", status="pending"):
            db.set_status(row["id"], "skipped")

    result = PlanResult(
        live_files=total_live,
        copy_files=copy_files,
        copy_items=len(groups),
        extract_items=len(extract_keys),
        extract_bytes=extract_bytes,
        missing_archives=missing,
        duplicate_groups=len(dup_groups),
        warnings=warnings,
        empty_dirs=empty_count,
    )
    (cfg.work_dir / "plan.json").write_text(
        json.dumps(
            {"generated_at": now_iso(), "scope": scope, **result.as_dict()},
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return result
