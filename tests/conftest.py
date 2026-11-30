from __future__ import annotations

import csv
import os
import shutil
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from folder_ferry.config import load_config
from folder_ferry.rclone import Rclone
from folder_ferry.state import State

PROJECT = Path(__file__).resolve().parents[1]
RCLONE = (
    Path(os.environ["FERRY_TEST_RCLONE"])
    if os.environ.get("FERRY_TEST_RCLONE")
    else (PROJECT / "bin" / "rclone")
)
if not RCLONE.exists():
    found = shutil.which("rclone")
    if found:
        RCLONE = Path(found)


def make_zip(path: Path, files: dict[str, bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)


def write_csv(path: Path, header: list[str], rows: list[list]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


@pytest.fixture
def env(tmp_path: Path) -> SimpleNamespace:
    if not RCLONE.exists():
        pytest.skip("rclone not installed; run ./install.sh or set FERRY_TEST_RCLONE")
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    (src / "Personal/2026/Trip").mkdir(parents=True)
    (src / "Personal/2026/Empty Day").mkdir(parents=True)
    (src / "Personal/2025").mkdir(parents=True)
    (src / "Work/EmptyRepo").mkdir(parents=True)

    (src / "Personal/2026/a.jpg").write_bytes(b"jpeg-a")
    (src / "Personal/2026/b.mp4").write_bytes(b"video-b")
    (src / "Personal/2026/Trip/c.png").write_bytes(b"png-c")
    (src / "Personal/2025/loose.txt").write_bytes(b"loose")
    (src / "root.html").write_bytes(b"<html>root</html>")

    make_zip(
        src / "Personal/2026/Trip/event.zip",
        {
            "photos/p1.jpg": b"zip-photo-1",
            "photos/p2.mp4": b"zip-video-2",
            "notes.txt": b"event notes",
        },
    )
    make_zip(
        src / "Personal/2025/keep.zip",
        {"app/app.py": b"print('keep')", "app/config.json": b"{}"},
    )
    make_zip(src / "Work/project.zip", {"project.py": b"print('work')"})

    inv = tmp_path / "inventory"
    inv.mkdir()
    event_zip = src / "Personal/2026/Trip/event.zip"
    write_csv(
        inv / "archives.csv",
        [
            "path",
            "id",
            "format",
            "size_bytes",
            "category",
            "reason",
            "entries",
            "media_entries",
            "media_fraction",
            "top_extensions",
            "scan_error",
        ],
        [
            [
                "Personal/2026/Trip/event.zip",
                "id-event",
                "zip",
                str(event_zip.stat().st_size),
                "extract",
                "media content",
                "3",
                "2",
                "0.66",
                '[".jpg", 1]',
                "",
            ],
            [
                "Personal/2025/keep.zip",
                "id-keep",
                "zip",
                "120",
                "keep",
                "application archive",
                "2",
                "0",
                "0",
                "[]",
                "",
            ],
            [
                "Work/project.zip",
                "id-project",
                "zip",
                "140",
                "keep",
                "application archive",
                "1",
                "0",
                "0",
                "[]",
                "",
            ],
        ],
    )
    write_csv(inv / "duplicates.csv", ["path", "name", "copy_index", "copies", "id", "modified"], [])

    config = tmp_path / "config.toml"
    config.write_text(
        f"""
[remotes]
source = "{src}"
dest = "{dst}"
inventory_root_name = ""
server_side = false

[rclone]
binary = "{RCLONE}"
config = ""
transfers = 4
checkers = 4
tpslimit = 4
drive_chunk_size = "8M"

[transfer]
upload_mbps = 0
bwlimit = ""
max_run_minutes = 30
min_zip_minutes = 0
max_attempts = 3
daily_write_cap_gb = 700
expected_gb = 0

[paths]
inventory = "{inv}"
archives_csv = "{inv / 'archives.csv'}"
duplicates_csv = "{inv / 'duplicates.csv'}"
state_db = "{tmp_path / 'state/state.db'}"
logs = "{tmp_path / 'logs'}"
work = "{tmp_path / 'work'}"
reports = "{tmp_path / 'reports'}"

[safety]
require_confirmation = false
marker_prefix = "_folder_ferry"
exclude_patterns = []
memory_top_levels = ["Personal"]
""",
        encoding="utf-8",
    )
    cfg = load_config(config)
    cfg.create_dirs()
    rc = Rclone(cfg)
    db = State(cfg.state_db)
    return SimpleNamespace(
        tmp=tmp_path,
        src=src,
        dst=dst,
        inv=inv,
        cfg=cfg,
        rc=rc,
        db=db,
        project=PROJECT,
    )
