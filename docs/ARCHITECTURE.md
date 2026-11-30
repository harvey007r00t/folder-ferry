# Architecture

Folder Ferry is a policy and state layer on top of rclone. It does not modify
rclone and does not contain a Drive engine.

![architecture](images/architecture.svg)

## Components

| Component | File | Responsibility |
|---|---|---|
| CLI | `src/folder_ferry/cli.py` | commands, setup, locking, confirmations |
| Config | `src/folder_ferry/config.py` | TOML loading, paths, defaults, validation |
| Planner | `src/folder_ferry/planner.py` | live source listing, copy groups, extract list, dirs, duplicates |
| Runner | `src/folder_ferry/runner.py` | executes phases, retries, windows, stop handling |
| rclone wrapper | `src/folder_ferry/rclone.py` | allowlisted rclone invocation, error classification |
| State | `src/folder_ferry/state.py` | SQLite work items, runs, crash recovery |
| Markers | `src/folder_ferry/markers.py` | destination-side extraction manifests |
| Inventory | `src/folder_ferry/inventory.py` | optional archive and duplicate catalogues |
| Preflight | `src/folder_ferry/preflight.py` | access, scope, space, upload, server-side, archive probe |
| Verify | `src/folder_ferry/verify.py` | copy, extract, empty-folder checks |

## Phases

```text
copy  ──►  extract  ──►  dirs  ──►  duplicates  ──►  verify (manual/command)
```

- **copy** copies files by grouping them under their first path component. Files
  in the reviewed `extract` list are excluded.
- **extract** runs `rclone archive extract` for approved archives and writes a
  marker only after success.
- **dirs** copies a local skeleton of empty folders, preserving structure.
- **duplicates** uses live Drive IDs to preserve extra same-name files.
- **verify** re-reads source/destination metadata and extraction manifests.

The planner orders work; the runner consumes one work item at a time, so a stop
or crash cannot leave a multi-gigabyte item half-marked as complete.

## State and resumability

`state/state.db` (SQLite WAL) holds:

- one row per work item (`phase`, `key`, `status`, `detail_json`, `last_error`)
- run history
- small metadata such as `server_side_ok` and cap pause time

On startup, `running` items are recovered to `pending`. Destination markers are
the second line of defence if the database is lost. Re-running is always safe.

## Scope guard

The source remote can be scoped in either of two ways:

- `gd1` has `root_folder_id` = the selected folder; `source = "gd1:"`
- `source = "gd1:My Folder"` and the remote root is the parent

When `inventory_root_name` is set, the planner refuses a live listing that
contains that name as a top-level entry, because that means it is looking at the
parent, not the folder. Preflight performs the same check.

## Live refresh

Each run (unless `--no-refresh`) lists the source with:

```text
rclone lsjson <source> -R --files-only --no-mimetype
```

The resulting path, size, modification time and Drive ID fingerprint is compared
with the completed work item. New, changed or deleted source files reopen the
affected group. Nothing on the destination is deleted when a source file
disappears.

## Server-side copy

The primary path is rclone copy with:

```text
--server-side-across-configs
```

If the destination can see the source (the source folder is shared to it), Google
moves the data internally. This is why the tool uses very little local bandwidth.
If Google refuses, the runner records that and falls back to the normal path.

## Archives

Archives are opt-in:

- no `archives.csv` → every archive is copied as a file
- row `category = "keep"` → copied as a file
- row `category = "extract"` → extracted; the ZIP itself is not copied by the
  copy phase
- a new ZIP not in the reviewed list → copied as a file and warned

This prevents automatic extraction of unknown application/backup archives.

## Duplicates

Google Drive permits multiple files with the same name in a folder. A name-based
copy cannot represent that. Folder Ferry reads all IDs per path from the live
listing, copies the primary, then uses `rclone backend copyid` for the extras.
If Drive refuses a second identical name, the extra is stored as
`name (duplicate N).ext`.

## Empty folders

A skeleton of empty directories is written under `work/skeleton` and copied with
`--create-empty-src-dirs`. Verification checks the expected count.

## Failure classes

`rclone.py` classifies errors into quota, upload limit, auth, permission,
not-found, network, window and stop. The runner uses those classes to decide
whether to pause, retry, or mark a work item blocked. A blocked item is not
deleted; `ferry status` shows it, and `ferry reset` reopens it.

## Verification

`verify_copy` compares destination metadata (and optionally checksums) with the
plan. `verify_extract` compares the destination against the ZIP central directory
manifest. `verify_dirs` checks empty folders. Reports are Markdown + JSON under
`reports/`.
