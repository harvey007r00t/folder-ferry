<p align="center"><img src="docs/images/logo.svg" width="112" alt="Folder Ferry logo"></p>

<h1 align="center">Folder Ferry</h1>

<p align="center"><strong>Ferry a folder between Google Drive accounts — resumably, safely, verifiably.</strong></p>

<p align="center">
  <a href="https://github.com/harvey007r00t/folder-ferry/actions/workflows/ci.yml"><img src="https://github.com/harvey007r00t/folder-ferry/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/harvey007r00t/folder-ferry"><img src="https://img.shields.io/badge/python-3.11%20%7C%203.12-3776AB" alt="Python 3.11 / 3.12"></a>
  <a href="https://github.com/harvey007r00t/folder-ferry/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-2ea44f" alt="MIT license"></a>
  <a href="https://github.com/harvey007r00t/folder-ferry"><img src="https://img.shields.io/badge/platform-Linux-0b2239" alt="Linux"></a>
</p>

Folder Ferry is a focused orchestration layer around [rclone], designed for the job rclone
does not do by itself: moving **one large folder tree** between two Google Drive accounts
without losing duplicates, empty folders, interrupted progress, or your sanity.

It is **not** an rclone fork, and it is not a replacement for rclone. rclone does the
transfer engine work; Folder Ferry owns the plan, policy, safety checks, state, and
verification.

![Folder Ferry architecture](docs/images/architecture.svg)

---

## Why this exists

rclone is excellent at copying bytes. A real cross-account Drive migration also needs:

- a strict **one-folder scope** (never accidentally copy the whole Drive)
- a **resumable plan** after network drops, power cuts, or nightly windows
- **server-side copy first** so Google moves the data inside its network
- **duplicate-name preservation**, because Drive allows two files with the same name
- **empty-folder preservation**
- an optional **archive policy** (extract only the archives you reviewed)
- live source changes between runs
- preflight checks and a final verification report
- hard refusal of `sync`, `move`, `delete`, and `purge`
- a setup flow that works for humans, not only for people with an AI in the loop

Folder Ferry bundles those behaviours into a small, documented, test-covered CLI.

| Need | rclone alone | Folder Ferry |
|---|---|---|
| One-folder scope | You build paths/flags | Scope guard refuses a parent listing |
| Resume after interruption | You rerun and re-check manually | SQLite plan + destination markers |
| Nightly windows | You wrap it in cron/systemd | `--minutes` and a resumable plan |
| Empty folders | `--create-empty-src-dirs` | Dedicated skeleton phase + verify |
| Duplicate names | Name-based copy semantics | Drive-ID preservation + rename fallback |
| Archive policy | You choose each command | Optional reviewed `archives.csv` |
| Verification | `rclone check` | Copy + extract + dirs reports |
| Setup | Manual remotes and docs | One `ferry setup`, one `ferry start` |
| Destructive commands | Available | Explicitly refused |

## What it does not do

- It does not delete or move source files.
- It does not use `sync`, `purge`, or destructive commands.
- It does not store Drive bytes locally. Server-side copy is preferred; a normal
  download→upload is a fallback for files Google cannot copy server-side.
- It does not bypass Google malware/spam blocks. If Google refuses a file, the source
  remains untouched and the file is reported.
- It is not affiliated with Google or the rclone project.

---

## Quick start

Requirements: **Linux**, **Python 3.11+**, and an internet connection for the initial
rclone download. No Python packages are required by the core.

```bash
git clone https://github.com/harvey007r00t/folder-ferry.git
cd folder-ferry
./install.sh
```

No git? Download the ZIP from GitHub, unzip it, and run `./install.sh` inside.

Add both the Folder Ferry launchers and its bundled rclone to `PATH`:

```bash
export PATH="$HOME/.local/bin:$HOME/.local/share/folder-ferry/bin:$PATH"
```

Then:

```bash
ferry setup      # guided OAuth + source folder + destination
ferry doctor     # read-only check of the completed setup
ferry start      # build the plan and run the four work phases
ferry status     # progress
```

If setup asks whether you shared the source folder, answer **Yes** only after
sharing it to the destination as **Viewer**. If you skip that, run
`ferry preflight --yes` after sharing, before a large run.

After all work phases finish:

```bash
ferry verify --what all --checksum
```

That is the whole normal workflow. The same commands work as `porter` if you prefer
the DrivePorter name.

> `ferry start` asks for confirmation before the first write. Use `--yes` for an
> unattended first run, and `--minutes 240` to stop after a time window.

---

## Pictures: scope and setup

Only the selected folder — never its parent — crosses the ferry:

![Folder scope](docs/images/folder-scope.svg)

One OAuth client authorizes both accounts; the browser profile chooses which Drive
receives the token:

![OAuth setup flow](docs/images/oauth-flow.svg)

The full, corrected setup walkthrough is in **[docs/SETUP.md](docs/SETUP.md)**.
A printable non-technical checklist is in **[docs/CHECKLIST.md](docs/CHECKLIST.md)**.
Annotated click maps are in **[docs/VISUAL-GUIDE.md](docs/VISUAL-GUIDE.md)**.

---

## Install

The installer is intentionally boring:

- checks Python 3.11+
- downloads the pinned official **rclone v1.76.0** binary
- verifies its SHA-256 against the checksum published by the rclone project
- places rclone at `~/.local/share/folder-ferry/bin/rclone`
- copies the Python application into `~/.local/share/folder-ferry/app`
- creates `ferry` and `porter` launchers in `~/.local/bin`
- creates a private config at `~/.local/share/folder-ferry/config.toml`
- never needs root and never installs Python packages

Override locations if you want:

```bash
FERRY_HOME="$HOME/tools/ferry" FERRY_BIN_DIR="$HOME/bin" ./install.sh
```

Already have rclone? Use `FERRY_SKIP_RCLONE=1 ./install.sh`, then set
`[rclone] binary` in the config.

### Manual install (optional)

Folder Ferry is also a normal Python package:

```bash
python3 -m pip install .
# or
pipx install .
```

For a manual install, put rclone on `PATH` or point `[rclone] binary` at it.

---

## Setup, redesigned

Earlier internal versions of this project had a messy setup: hand-edited TOML,
hard-coded folder IDs, unclear two-account OAuth steps, and trial-and-error with
browser profiles. This public version removes that mess:

- **one installer**
- **one `ferry setup` command**
- **no personal IDs in the source**
- **explicit two-profile guidance**
- **a preflight/doctor path before the first large run**
- **a separate detailed walkthrough with diagrams** in [docs/SETUP.md](docs/SETUP.md)

### The 60-second version

1. Create one **Google Cloud project**.
2. Enable the **Google Drive API**.
3. Configure an **External** OAuth consent screen, add both Google accounts as test
   users, add the `.../auth/drive` scope, and **publish** the app so tokens last.
4. Create an **OAuth client ID → Desktop app**.
5. Run `ferry setup`.
6. In the rclone screen, create:
   - `gd1` = source account; `ferry setup` sets `root_folder_id` after you paste
     the source folder URL/ID (or set it in rclone's advanced config)
   - `gd2` = destination account, with `root_folder_id` blank
7. Share the source folder with the destination account as **Viewer**.
8. If setup asked whether you shared and you answered No, run
   `ferry preflight --yes` after step 7. Otherwise setup already ran it.

Google Cloud UI labels change; the linked walkthrough gives the exact sequence,
the two-Chrome-profile routing trick, publishing advice for long-lived refresh
tokens, and what to do when the wrong account opens.

### Two accounts, one browser

The browser decides which Google account authorizes rclone. If you keep two
Chrome profiles open:

- approve **gd1** in the source profile
- approve **gd2** in the destination profile

If the wrong profile opens, close that tab without approving and paste the rclone
loopback URL into the correct profile. rclone's callback is local; any browser
profile can answer it.

---

## Where tokens are stored

rclone stores access/refresh tokens in `~/.config/rclone/rclone.conf` (mode 600).
The OAuth Client ID and secret are pasted into rclone, not this repository.
Folder Ferry only reads those remotes.

The installer includes rclone at `~/.local/share/folder-ferry/bin/rclone`; add that
directory to `PATH` if `rclone` is not found. Check with:

```bash
rclone config file
ferry doctor
```

## Everyday commands

| Command | What it does |
|---|---|
| `ferry setup` | Guided login, destination, scope name, optional preflight |
| `ferry start` | **Recommended:** plan + copy, extract, dirs and duplicates |
| `ferry status` | Show progress, plan counts, failures |
| `ferry status --folders` | Folder-wise copy progress bars |
| `ferry watch` | Live loading-screen view of folder progress |
| `ferry stop` | Ask the current run to stop after the current item |
| `ferry preflight` | Access, scope, space, server-side, archive probe |
| `ferry doctor` | Read-only diagnosis of install, remotes, scope and space |
| `ferry plan` | Rebuild the plan from the live source |
| `ferry archives` | Create a reviewable `inventory/archives.csv` starter |
| `ferry run` | Advanced: choose phase/window |
| `ferry verify` | Copy, extract, and empty-folder verification |
| `ferry reset` | Reopen a specific work item |
| `ferry version` | Print the version |

Aliases: `ferry` and `porter`.

Live folder-wise progress:

![Folder-wise progress screen](docs/images/progress.svg)

Useful options:

```bash
ferry start --minutes 240      # stop after four hours; rerun resumes
ferry start --minutes 0        # until stopped
ferry start --yes              # no confirmation (unattended)
ferry run --phase copy         # only the copy phase
ferry run --phase extract      # only approved archive extraction
ferry run --no-server-side     # force normal upload/download
ferry verify --what all --checksum
```

You do not need to run `plan` before `start`; `start` builds it. You do not need
to remember work-item IDs; `status` shows them if you ever need `reset`.

---

## How it works

The run engine handles four work phases in order and records every item in SQLite:

1. **copy** — copy the tree, skipping archives marked for extraction
2. **extract** — extract only reviewed `extract` archives into their parent folders
3. **dirs** — recreate empty folders
4. **duplicates** — preserve extra files with the same name using Drive IDs

**Verification is a separate command:** `ferry verify --what all` compares copied
files, extracted manifests, and empty folders after the work phases. `ferry start`
does not silently run verification.

### Live refresh

By default, every run re-lists the source with Drive IDs and metadata. New files,
changed files, new empty folders, and new duplicate names are picked up. A file
that disappears simply disappears from the new plan; nothing is deleted on either
side.

### State and markers

- `state/state.db` holds resumable work items and run history.
- `_folder_ferry/` markers on the destination record completed extractions.
- A configurable time window makes it safe to stop every night.

The plan and state live in `FERRY_HOME`, not in the source or destination tree.

### Server-side first

When the destination account can see the source, rclone copies inside Google's
network. That means very little local bandwidth is used. If server-side copy is
not permitted, Folder Ferry records that and falls back to the normal transfer
path.

### Archives are opt-in

If `inventory/archives.csv` exists, only rows with `category = "extract"` are
extracted. Everything else — and every archive when the file is missing — is
copied as a normal file. New ZIPs that are not in the reviewed list are copied
as files and warned about. Nothing is auto-extracted blindly.

Create a starter review file from the live source:

```bash
ferry archives
```

Review `inventory/archives.csv` and change `category` from `keep` to `extract`
only for the archives you want unpacked, then run `ferry plan` or `ferry start`.

### Duplicates and empty folders

Duplicates are preserved using the source file IDs and a rename fallback
(`name (duplicate N).ext`) when Drive refuses a second identical name. Empty
folders are copied as a separate resumable phase and verified.

### Verification

`ferry verify --what all` produces human-readable reports:

- copy check
- extraction manifest check
- empty-folder check

`--checksum` additionally compares hashes when you want the extra assurance.

---

## Safety model

Folder Ferry is deliberately narrow:

- only `copy`, `copyto`, `mkdir`, `lsjson`, `lsf`, `stat`, `about`, `archive extract`,
  `backend copyid`, and guarded preflight cleanup are allowed
- `sync`, `move`, `delete`, and `purge` are refused by the wrapper
- the source is read-only to this tool
- the source scope guard can refuse a parent listing before any write
- a SQLite lock prevents two runs at once
- confirmation is on by default
- tokens stay in `~/.config/rclone/rclone.conf`, mode 600; the repo contains no
  credentials
- preflight, when run, writes and removes a temporary folder on the destination
  before a real run; `ferry start` does not silently run preflight for you
- Google malware/spam blocks are reported, never bypassed

Read [SECURITY.md](SECURITY.md) before running a migration.

---

## Configuration

The guided setup writes `~/.local/share/folder-ferry/config.toml`. The annotated
example is [config.example.toml](config.example.toml).

Most people only touch:

```toml
[remotes]
source = "gd1:"
dest = "gd2:Archive/My Folder"
inventory_root_name = "My Folder"  # optional safety guard

[transfer]
upload_mbps = 10
max_run_minutes = 240
```

Key ideas:

- `source` can be `gd1:` when the remote's `root_folder_id` is the folder.
- `inventory_root_name` is optional. When set, a parent listing is rejected.
- `dest` is the destination **root**; the source folder's contents go inside it.
- `archives_csv` is optional. Without it, archives are copied as files.
- `expected_gb = 0` disables the destination-space minimum; preflight will warn.
- `daily_write_cap_gb` enforces a configured daily byte budget (default 700 GiB).

Never commit `config.toml`, `rclone.conf`, inventory, state, logs, or reports.

---

## Typical migration

```bash
./install.sh
export PATH="$HOME/.local/bin:$HOME/.local/share/folder-ferry/bin:$PATH"
ferry setup
ferry start --minutes 240
```

When the window ends, run the same `ferry start` again. It resumes.

For a large migration, check `ferry status` each morning:

```text
copy         done=15
dirs         done=1
duplicates   done=1
extract      done=38
```

When all work phases are done:

```bash
ferry verify --what all --checksum
```

If you want a scheduled overnight window, see [docs/RUNBOOK.md](docs/RUNBOOK.md).

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `config not found` | Run `ferry setup` |
| `rclone was not found` | Add `~/.local/share/folder-ferry/bin` to `PATH`, or set `[rclone] binary` |
| Wrong Google account | Re-run `rclone config reconnect gd1:` in the correct browser profile |
| Login dies after 7 days | Publish the OAuth app; Testing-mode refresh tokens expire |
| `403 userRateLimitExceeded` | Lower `tpslimit`, wait, then resume |
| `403 storageQuotaExceeded` | Free destination space or use another destination |
| Server-side copy warns | Share the source folder to the destination as Viewer; normal fallback still works |
| `verify_rc=1` | Read the generated report; a missing/blocked source file is not a copy failure |
| Google says malware/spam | Leave the file in the source; Folder Ferry will not bypass it |

More: [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

---

## FAQ

**Is this a fork of rclone?**  
No. It is a Python layer that invokes a pinned, checksum-verified official rclone
binary. There is no patched rclone backend.

**Is it official?**  
No. It is independent and unaffiliated with Google or rclone.

**Does it delete the source?**  
Never. It has no source-delete path.

**Can two people use it on one machine?**  
Use separate `FERRY_HOME` directories and separate rclone configs.

**Does it need AI?**  
No. Every action is a documented CLI command.

**What about Google Docs, Sheets, and Slides?**  
rclone's Drive backend handles Google-native exports. Test a small folder first if
your tree contains many Google-native documents.

**Can I use it with Shared Drives?**  
rclone supports Shared Drives. Folder Ferry's scope and verification still apply,
but rclone configuration differs; read rclone's Drive docs and test with
`ferry preflight`.

**Why not just `rclone copy`?**  
You can. Folder Ferry adds the plan, scope guard, resumability, duplicate/empty
preservation, archive policy, server-side handling, and verification around it.

---

## Development

```bash
python3 -m pip install -e ".[test]"
python3 -m pytest
python3 -m compileall -q src
```

The suite has **33 tests** covering planning, state recovery, live refresh,
scope guards, duplicates, archive policy, local end-to-end copy/extract/verify,
and the CLI. CI runs on Python 3.11 and 3.12.

Project layout:

```text
src/folder_ferry/     planner, state, runner, rclone wrapper, verify, CLI
tests/                33 unit + local integration tests
docs/                 setup, visual guide, architecture, security, operations
docs/images/          diagrams, logo and annotated click maps
install.sh            standalone installer (downloads and verifies rclone)
config.example.toml   annotated configuration
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and
[docs/RUNBOOK.md](docs/RUNBOOK.md).

---

## License and disclaimer

Folder Ferry is MIT licensed. rclone is a separate MIT-licensed project. Google
Drive is a trademark of Google LLC. This project is not affiliated with Google or
rclone. Use it only with accounts and data you are authorized to access.

[rclone]: https://rclone.org/
