from __future__ import annotations

import json
from pathlib import Path

import pytest

from folder_ferry.markers import marker_path, read_marker
from folder_ferry.planner import build_plan
from folder_ferry.preflight import run_preflight
from folder_ferry.runner import Runner
from folder_ferry.state import State
from folder_ferry.verify import verify_copy, verify_dirs, verify_extract


def test_plan_excludes_extract_zip(env):
    result = build_plan(env.cfg, env.rc, env.db, scope="full")
    assert result.live_files == 8
    assert result.copy_files == 7
    assert result.copy_items == 3  # Personal, Work, __root__
    assert result.extract_items == 1
    assert result.extract_bytes > 0
    assert result.empty_dirs == 2

    personal = (env.cfg.work_dir / "copy" / "Personal.txt").read_text().splitlines()
    assert "Personal/2026/Trip/event.zip" not in personal
    assert "Personal/2025/keep.zip" in personal
    assert "Personal/2026/Trip/c.png" in personal


def test_copy_extract_verify_and_repair(env):
    build_plan(env.cfg, env.rc, env.db, scope="full")
    report = Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="copy")
    assert report["processed"] >= 3
    assert (env.dst / "Personal/2026/Trip/c.png").read_bytes() == b"png-c"
    assert (env.dst / "Personal/2025/keep.zip").exists()
    assert (env.dst / "Work/project.zip").exists()
    assert (env.dst / "root.html").exists()
    assert not (env.dst / "Personal/2026/Trip/event.zip").exists()

    check = verify_copy(env.cfg, env.rc, env.db, checksum=True)
    assert check.ok, [c.__dict__ for c in check.checks]

    report = Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="extract")
    assert report["processed"] == 1
    assert (env.dst / "Personal/2026/Trip/photos/p1.jpg").read_bytes() == b"zip-photo-1"
    assert (env.dst / "Personal/2026/Trip/photos/p2.mp4").read_bytes() == b"zip-video-2"
    assert (env.dst / "Personal/2026/Trip/notes.txt").read_bytes() == b"event notes"
    marker_file = Path(marker_path(env.cfg, "Personal/2026/Trip/event.zip"))
    assert marker_file.exists()
    assert read_marker(env.rc, str(marker_file)) is not None

    check = verify_extract(env.cfg, env.rc, env.db)
    assert check.ok, [c.__dict__ for c in check.checks]

    before = marker_file.read_bytes()
    Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="extract")
    assert marker_file.read_bytes() == before

    (env.dst / "Personal/2026/Trip/photos/p1.jpg").unlink()
    check = verify_extract(env.cfg, env.rc, env.db)
    assert not check.ok

    marker_file.unlink()
    row = env.db.get("extract", "extract:" + __import__("hashlib").sha1(
        b"Personal/2026/Trip/event.zip").hexdigest())
    env.db.set_status(row["id"], "pending")
    Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="extract")
    assert (env.dst / "Personal/2026/Trip/photos/p1.jpg").read_bytes() == b"zip-photo-1"
    check = verify_extract(env.cfg, env.rc, env.db)
    assert check.ok, [c.__dict__ for c in check.checks]


def test_scope_memories_excludes_work_and_root(env):
    result = build_plan(env.cfg, env.rc, env.db, scope="memories")
    assert result.empty_dirs == 1  # Work/EmptyRepo is out of scope
    keys = {row["key"] for row in env.db.items(phase="copy")}
    assert "copy:Personal" in keys
    assert "copy:Work" not in keys
    assert "copy:__root__" not in keys


def test_empty_dirs_preserved(env):
    result = build_plan(env.cfg, env.rc, env.db, scope="full")
    assert result.empty_dirs == 2
    Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="dirs")
    assert (env.dst / "Personal/2026/Empty Day").is_dir()
    assert (env.dst / "Work/EmptyRepo").is_dir()
    check = verify_dirs(env.cfg, env.rc, env.db)
    assert check.ok, [c.__dict__ for c in check.checks]
    (env.dst / "Personal/2026/Empty Day").rmdir()
    check = verify_dirs(env.cfg, env.rc, env.db)
    assert not check.ok


def test_unlimited_window(env):
    runner = Runner(env.cfg, env.rc, env.db, run_minutes=0)
    assert runner.unlimited
    assert runner.remaining_minutes() > 1000


def test_dry_run_does_not_write(env):
    build_plan(env.cfg, env.rc, env.db, scope="full")
    report = Runner(
        env.cfg, env.rc, env.db, run_minutes=30, dry_run=True
    ).run(phase="copy")
    assert report["processed"] >= 1
    assert not (env.dst / "Personal/2026/a.jpg").exists()


def test_preflight_local(env):
    report = run_preflight(env.cfg, env.rc, env.db)
    assert report["ok"], report
    statuses = {c["name"]: c["status"] for c in report["checks"]}
    assert statuses["rclone version"] == "ok"
    assert statuses["source access"] == "ok"
    assert statuses["upload probe"] == "ok"
    assert statuses["archive extract"] == "ok"
    assert not (env.dst / "_folder_ferry" / "preflight").exists()


def test_corrupt_marker_is_ignored(env):
    build_plan(env.cfg, env.rc, env.db, scope="full")
    Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="copy")
    Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="extract")
    marker_file = Path(marker_path(env.cfg, "Personal/2026/Trip/event.zip"))
    marker_file.write_text("{not json", encoding="utf-8")
    assert read_marker(env.rc, str(marker_file)) is None
    row = env.db.get("extract", "extract:" + __import__("hashlib").sha1(
        b"Personal/2026/Trip/event.zip").hexdigest())
    env.db.set_status(row["id"], "pending")
    report = Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="extract")
    assert report["processed"] == 1
    data = json.loads(marker_file.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert data["entry_count"] == 3


def test_cli_end_to_end(env, capsys):
    from folder_ferry.cli import main

    cfg_path = str(env.cfg.config_path)
    assert main(["--config", cfg_path, "plan", "--scope", "full"]) == 0
    assert main(["--config", cfg_path, "run", "--yes", "--phase", "copy", "--minutes", "30"]) == 0
    assert main(["--config", cfg_path, "run", "--yes", "--phase", "extract", "--minutes", "30"]) == 0
    assert main(["--config", cfg_path, "run", "--yes", "--phase", "dirs", "--minutes", "30"]) == 0
    assert main(["--config", cfg_path, "verify", "--what", "all"]) == 0
    assert (env.dst / "Personal/2026/Empty Day").is_dir()
    assert (env.dst / "Personal/2026/Trip/photos/p1.jpg").read_bytes() == b"zip-photo-1"
    assert (env.dst / "Personal/2025/keep.zip").exists()
    assert not (env.dst / "Personal/2026/Trip/event.zip").exists()
    assert list((env.cfg.reports_dir).glob("verify-*.md"))


def test_refresh_picks_up_new_file_in_done_folder(env):
    build_plan(env.cfg, env.rc, env.db, scope="full")
    Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="copy")
    assert env.db.get("copy", "copy:Personal")["status"] == "done"

    (env.src / "Personal/2026/new.jpg").write_bytes(b"new-photo")
    result = build_plan(env.cfg, env.rc, env.db, scope="full", refresh=True)
    assert result.live_files == 9
    assert env.db.get("copy", "copy:Personal")["status"] == "pending"

    Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="copy")
    assert (env.dst / "Personal/2026/new.jpg").read_bytes() == b"new-photo"
    assert env.db.get("copy", "copy:Personal")["status"] == "done"


def test_refresh_without_changes_keeps_done_items(env):
    build_plan(env.cfg, env.rc, env.db, scope="full")
    Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="copy")
    Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="dirs")
    build_plan(env.cfg, env.rc, env.db, scope="full", refresh=True)
    assert env.db.get("copy", "copy:Personal")["status"] == "done"
    assert env.db.get("dirs", "dirs:empty")["status"] == "done"


def test_refresh_modified_file_reopens_done_copy(env):
    build_plan(env.cfg, env.rc, env.db, scope="full")
    Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="copy")
    assert env.db.get("copy", "copy:Personal")["status"] == "done"

    (env.src / "Personal/2026/a.jpg").write_bytes(b"jpeg-a-modified-longer")
    build_plan(env.cfg, env.rc, env.db, scope="full", refresh=True)
    assert env.db.get("copy", "copy:Personal")["status"] == "pending"

    Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="copy")
    assert (env.dst / "Personal/2026/a.jpg").read_bytes() == b"jpeg-a-modified-longer"


def test_refresh_new_empty_dir_after_dirs_done(env):
    build_plan(env.cfg, env.rc, env.db, scope="full")
    Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="dirs")
    assert env.db.get("dirs", "dirs:empty")["status"] == "done"

    (env.src / "Personal/2026/Empty Later").mkdir()
    result = build_plan(env.cfg, env.rc, env.db, scope="full", refresh=True)
    assert result.empty_dirs == 3
    assert env.db.get("dirs", "dirs:empty")["status"] == "pending"

    Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="dirs")
    assert (env.dst / "Personal/2026/Empty Later").is_dir()


def test_new_archive_is_copied_as_file_with_warning(env):
    from tests.conftest import make_zip

    make_zip(
        env.src / "Personal/2026/newmem.zip",
        {"p.jpg": b"new-photo", "v.mp4": b"new-video"},
    )
    result = build_plan(env.cfg, env.rc, env.db, scope="full")
    assert any("new archive" in w for w in result.warnings)
    personal = (env.cfg.work_dir / "copy" / "Personal.txt").read_text().splitlines()
    assert "Personal/2026/newmem.zip" in personal

    Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="copy")
    assert (env.dst / "Personal/2026/newmem.zip").exists()
    assert not (env.dst / "Personal/2026/p.jpg").exists()


def test_source_scope_guard_rejects_parent_listing(env):
    from folder_ferry.errors import FolderFerryError

    parent = env.tmp / "parent"
    (parent / "Source Folder").mkdir(parents=True)
    (parent / "Source Folder" / "a.txt").write_text("a", encoding="utf-8")
    (parent / "Other").mkdir()
    (parent / "Other" / "b.txt").write_text("b", encoding="utf-8")

    env.cfg.source = str(parent)
    env.cfg.inventory_root_name = "Source Folder"
    with pytest.raises(FolderFerryError, match="parent"):
        build_plan(env.cfg, env.rc, env.db, scope="full")


def test_cli_start_one_command(env):
    from folder_ferry.cli import main

    assert main(["--config", str(env.cfg.config_path), "start", "--yes", "--minutes", "30"]) == 0
    assert (env.dst / "Personal/2026/Trip/photos/p1.jpg").read_bytes() == b"zip-photo-1"
    assert (env.dst / "Personal/2026/Empty Day").is_dir()
    assert (env.dst / "Personal/2026/a.jpg").exists()
    summary = env.db.summary()
    assert summary["copy"]["done"] >= 1
    assert summary["extract"]["done"] == 1


def test_cli_archives_generates_review_csv(env):
    from folder_ferry.cli import main

    assert main(["--config", str(env.cfg.config_path), "archives", "--force"]) == 0
    text = env.cfg.archives_csv.read_text(encoding="utf-8")
    assert "Personal/2026/Trip/event.zip" in text
    assert "keep" in text
    assert "unreviewed" in text


def test_cli_status_folders(env, capsys):
    from folder_ferry.cli import main

    build_plan(env.cfg, env.rc, env.db, scope="full")
    Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="copy")
    assert main(["--config", str(env.cfg.config_path), "status", "--folders"]) == 0
    out = capsys.readouterr().out
    assert "Folder-wise copy progress" in out
    assert "Personal" in out
    assert "done" in out


def test_daily_budget_blocks_before_over_cap(env):
    build_plan(env.cfg, env.rc, env.db, scope="full")
    env.cfg.daily_write_cap_gb = 1e-9  # one byte
    report = Runner(env.cfg, env.rc, env.db, run_minutes=30).run(phase="copy")
    assert report["stop_reason"].startswith("cap")
    assert not (env.dst / "Personal/2026/a.jpg").exists()


def test_cli_doctor(env, capsys):
    from folder_ferry.cli import main

    assert main(["--config", str(env.cfg.config_path), "doctor"]) == 0
    out = capsys.readouterr().out
    assert "Folder Ferry doctor" in out
    assert "source access" in out
    assert "tokens are stored by rclone" in out
