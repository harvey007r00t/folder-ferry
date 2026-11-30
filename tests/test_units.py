from __future__ import annotations

import csv
from pathlib import Path

import pytest

from folder_ferry.config import load_config
from folder_ferry.inventory import load_duplicates
from folder_ferry.markers import manifest_digest
from folder_ferry.planner import normalize_live
from folder_ferry.rclone import classify_error
from folder_ferry.state import State
from folder_ferry.util import bwlimit_for_mbps, join_remote

PROJECT = Path(__file__).resolve().parents[1]


def test_classify_upload_limit():
    assert (
        classify_error(
            "ERROR: Received upload limit error: googleapi: Error 403: "
            "User rate limit exceeded., userRateLimitExceeded"
        )
        == "upload_limit"
    )


def test_classify_storage_quota():
    assert (
        classify_error(
            "googleapi: Error 403: The user's Drive storage quota has been exceeded., "
            "storageQuotaExceeded"
        )
        == "quota"
    )


def test_classify_permission_network_window():
    assert classify_error("googleapi: Error 403: The user does not have sufficient permissions") == "permission"
    assert classify_error("read tcp: connection reset by peer") == "network"
    assert classify_error("max duration reached: cutoff") == "window"
    assert (
        classify_error("max transfer duration reached as set by --max-duration")
        == "window"
    )
    assert classify_error("invalid_grant: token expired") == "auth"
    assert classify_error("signal: interrupt") == "stop"


def test_join_remote():
    assert join_remote("gd1:", "a/b") == "gd1:a/b"
    assert join_remote("gd2:Source Folder", "a") == "gd2:Source Folder/a"
    assert join_remote("/tmp/x/", "a") == "/tmp/x/a"
    assert join_remote("gd1:", "") == "gd1:"


def test_bwlimit_for_mbps():
    value = bwlimit_for_mbps(7.0)
    assert value is not None
    assert value.endswith("M")
    assert 0.8 < float(value[:-1]) < 0.9
    assert bwlimit_for_mbps(0) is None


def test_normalize_live():
    assert normalize_live(
        ["Source Folder/a", "Source Folder/b"], "Source Folder"
    ) == ["a", "b"]
    assert normalize_live(["a", "Source Folder/b"], "Source Folder") == [
        "a",
        "Source Folder/b",
    ]
    assert normalize_live(["a/b"], "") == ["a/b"]


def test_manifest_digest_order_independent():
    a = [{"path": "b", "size": 2}, {"path": "a", "size": 1}]
    b = [{"path": "a", "size": 1}, {"path": "b", "size": 2}]
    assert manifest_digest(a) == manifest_digest(b)
    assert manifest_digest(a) != manifest_digest([{"path": "a", "size": 2}])


def test_state_recovery_and_summary(tmp_path):
    db = State(tmp_path / "state.db")
    db.upsert_item("copy", "copy:a", detail={"files": 1})
    row = db.get("copy", "copy:a")
    db.set_status(row["id"], "running")
    assert db.recover_running() == 1
    assert db.get("copy", "copy:a")["status"] == "pending"
    assert db.summary()["copy"]["pending"] == 1
    backup = db.backup()
    assert backup.exists()
    db.close()


def test_duplicates_loading(env):
    path = env.inv / "duplicates.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["path", "name", "copy_index", "copies", "id", "modified"])
        writer.writerow(["Personal/x/IMG.jpg", "IMG.jpg", 1, 2, "id1", "Jan 1"])
        writer.writerow(["Personal/x/IMG.jpg", "IMG.jpg", 2, 2, "id2", "Jan 1"])
        writer.writerow(["Personal/x/clip.mp4", "clip.mp4", 1, 3, "id3", "Jan 2"])
        writer.writerow(["Personal/x/clip.mp4", "clip.mp4", 2, 3, "id4", "Jan 2"])
        writer.writerow(["Personal/x/clip.mp4", "clip.mp4", 3, 3, "id5", "Jan 2"])
    groups = load_duplicates(env.cfg)
    assert len(groups) == 2
    assert [g.ids for g in groups] == [["id1", "id2"], ["id3", "id4", "id5"]]


def test_example_config_loads():
    cfg = load_config(PROJECT / "config.example.toml")
    assert cfg.source == "gd1:"
    assert cfg.dest.startswith("gd2:")
    assert cfg.marker_prefix == "_folder_ferry"


def test_live_duplicate_grouping_uses_ids():
    from folder_ferry.planner import _live_duplicate_groups

    groups = _live_duplicate_groups(
        {
            "a/x.jpg": [
                {"ID": "id1", "Name": "x.jpg"},
                {"ID": "id2", "Name": "x.jpg"},
            ],
            "a/y.jpg": [{"ID": "id3", "Name": "y.jpg"}],
        }
    )
    assert len(groups) == 1
    assert groups[0].rel_path == "a/x.jpg"
    assert groups[0].ids == ["id1", "id2"]
    assert _live_duplicate_groups({"a/z.jpg": [{"Name": "z.jpg"}, {"Name": "z.jpg"}]}) == []


def test_live_duplicates_roundtrip(env):
    from folder_ferry.inventory import (
        DuplicateGroup,
        load_live_duplicates,
        save_live_duplicates,
    )

    groups = [
        DuplicateGroup("Personal/x/IMG.jpg", "Personal/x", "IMG.jpg", ["id1", "id2"])
    ]
    save_live_duplicates(env.cfg, groups)
    loaded = load_live_duplicates(env.cfg)
    assert len(loaded) == 1
    assert loaded[0].ids == ["id1", "id2"]
    save_live_duplicates(env.cfg, [])
    assert load_live_duplicates(env.cfg) == []


def test_set_toml_value_updates_only_target_section():
    from folder_ferry.cli import _folder_id, _set_toml_value

    assert _folder_id("https://drive.google.com/drive/folders/AbCdEf123456789") == "AbCdEf123456789"
    assert _folder_id("AbCdEf123456789") == "AbCdEf123456789"
    assert _folder_id("not a folder") == ""

    text = (
        "[remotes]\n"
        'source = "gd1:"\n'
        'dest = "gd2:old"\n'
        "\n"
        "[transfer]\n"
        "upload_mbps = 7.0\n"
    )
    out = _set_toml_value(text, "remotes", "dest", "gd2:new")
    assert 'dest = "gd2:new"' in out
    assert "upload_mbps = 7.0" in out
    out = _set_toml_value(out, "transfer", "upload_mbps", 5.5)
    assert "upload_mbps = 5.5" in out
