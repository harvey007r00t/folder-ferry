# Contributing

Thank you for improving Folder Ferry.

## Development setup

```bash
git clone https://github.com/harvey007r00t/folder-ferry.git
cd folder-ferry
python3 -m pip install -e ".[test]"
./install.sh              # installs the pinned rclone into FERRY_HOME
python3 -m pytest
python3 -m compileall -q src
```

If you already have a test rclone binary:

```bash
FERRY_TEST_RCLONE=/path/to/rclone python3 -m pytest
```

## Rules

- Do not add destructive rclone commands (`sync`, `move`, `delete`, `purge`).
- Do not add a source-delete path.
- Do not bypass Google malware/spam controls.
- Keep the core dependency-free (standard library only).
- Do not commit personal data, Drive IDs, account emails, inventory, state, logs,
  reports, tokens, or screenshots of real data.
- Add or update tests for behaviour changes.
- Keep the CLI understandable without an AI assistant.

## Style

- Python 3.11+, type hints where useful.
- `subprocess` argument lists, never shell strings built from user input.
- Paths via `pathlib`.
- Human-readable errors; no secrets in error messages.
- Small, focused pull requests.

## Tests

The suite covers planning, state recovery, live refresh, scope guards, duplicate
preservation, archive policy, local copy/extract/verify, and the CLI. Run it before
opening a PR:

```bash
python3 -m pytest
```

## Reporting bugs

Include:

- Folder Ferry version (`ferry version`)
- operating system and Python version
- rclone version
- the command you ran (redact paths/emails)
- the relevant final lines of `logs/ferry.log` (redact secrets)
