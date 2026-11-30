# Runbook

This is the operator path: install, one-time setup, nightly windows, verification,
and recovery.

## First install

```bash
git clone https://github.com/harvey007r00t/folder-ferry.git
cd folder-ferry
./install.sh
export PATH="$HOME/.local/bin:$HOME/.local/share/folder-ferry/bin:$PATH"
ferry setup
```

`./install.sh` creates `bin/rclone` and the app; `ferry setup` creates the rest:

```text
~/.local/share/folder-ferry/
├── bin/rclone
├── app/src/folder_ferry/
├── config.toml
├── state/state.db
├── work/
├── logs/
└── reports/
```

Complete the Google Cloud/OAuth steps in [SETUP.md](SETUP.md) before `ferry setup`.

Back up `state/state.db` if you care about resumability. Never commit it.

## Confirm the plan

Share the source folder with the destination as Viewer first, then:

```bash
ferry preflight --yes
ferry plan
```

`plan` prints source file count, copy groups, extraction count, empty folders and
duplicate groups, plus warnings about new or missing archives.

## Optional archive review

If you want memory/event ZIPs unpacked instead of copied as ZIPs:

```bash
ferry archives
```

Edit `inventory/archives.csv`: set `category = "extract"` only for reviewed
archives, leave the rest `keep`. Then `ferry plan` or `ferry start`.

## First window

Use a time limit so you can inspect the first run:

```bash
ferry start --minutes 30
```

Then check:

```bash
ferry status
```

If it looks right, run longer windows:

```bash
ferry start --minutes 240
```

Repeat whenever you have time. Completed items are skipped.

## Unattended schedule

A generic user service and timer are included under `systemd/`. Adjust paths if
you used a custom `FERRY_HOME`.

```bash
mkdir -p ~/.config/systemd/user
cp systemd/folder-ferry.service systemd/folder-ferry.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now folder-ferry.timer
```

Check:

```bash
systemctl --user list-timers | grep folder-ferry
```

The sample timer runs at 22:00 and starts a 240-minute window. `Persistent=true`
catches a missed start after a reboot.

## Stop

```bash
ferry stop
```

The current work item is allowed to finish; the run then exits cleanly. Rerun to
resume.

## Doctor

```bash
ferry doctor
```

Read-only diagnosis: rclone, config path, remotes, source scope, destination
space and expected size. Run it after setup and whenever something feels off.

## Status

```bash
ferry status
ferry status --folders
ferry watch
```

`status --folders` shows each top-level copy group with files, size, status and
a progress bar. `ferry watch` is the live loading-screen view; it refreshes every
two seconds and exits with Ctrl-C.

Look for `blocked` or `failed` lines. A blocked item is safe: its detail and last
error are preserved.

## Verify

After all work phases:

```bash
ferry verify --what all
ferry verify --what all --checksum   # slower, stronger
```

Reports:

```text
reports/verify-copy-*.md
reports/verify-extract-*.md
reports/verify-dirs-*.md
```

## Recovery

| Event | Action |
|---|---|
| Power cut / killed process | `ferry start`; state recovers `running` to `pending` |
| Lost database | Markers on the destination still prevent duplicate extraction; rerun `plan` |
| Daily cap pause | Wait; rerun with `--clear-pause` after the reset |
| Rate limit | Lower `tpslimit`, wait, resume |
| Source file deleted | It disappears from the next plan; destination is not deleted |
| Destination full | Free space or change `dest` before continuing |
| Wrong source scope | Fix `root_folder_id`/`source`; preflight refuses the parent |
| Wrong account | Reconnect the remote in the correct browser profile |

## Resetting one item

`ferry status` shows the item key, for example:

```text
blocked copy copy:Work: ...
```

Reopen it:

```bash
ferry reset --phase copy --key copy:Work
```

Do not reset completed phases unless the destination data was intentionally
changed.

## Google limits

- Server-side copy is API/rate limited, not local-bandwidth limited.
- Normal uploads use your line; `upload_mbps` controls `--bwlimit`.
- Google's daily write ceiling is commonly 750 GiB; the default safety margin is
  700 GiB. The runner enforces `daily_write_cap_gb` and also pauses when rclone
  reports an upload cap.
- A `403 userRateLimitExceeded` is usually temporary. Wait and resume; lowering
  `tpslimit` helps.

## What not to do

- Do not run two instances.
- Do not use `rclone sync` against the destination.
- Do not delete `_folder_ferry/` until verification passes.
- Do not bypass Google malware/spam blocks.
- Do not put `config.toml`, `rclone.conf`, inventory, state, or reports in git.
