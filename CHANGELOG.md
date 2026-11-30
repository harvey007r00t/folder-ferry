# Changelog

## 1.0.1 — 2026-11-30

Correctness pass for the public README and setup flow.

- README now separates the four run phases from the separate `ferry verify` step.
- Preflight is documented as recommended/optional, not implied to run before every start.
- Fixed the setup/share/preflight wording: setup asks about sharing before offering preflight.
- Added the bundled rclone path and `PATH` export instructions everywhere rclone is invoked.
- The installer now prints both the launcher directory and the bundled rclone directory.
- Added verification and `ferry doctor` to the quick-start and checklist flows.

## 1.0.0 — 2026-11-30

Initial public release.

- One-command installer with checksum-verified rclone v1.76.0
- Guided setup for two Google Drive accounts
- `ferry start` one-command plan + run
- Strict single-folder scope with optional guard
- Resumable SQLite state and destination markers
- Server-side copy first, with normal fallback
- Live source refresh
- Optional reviewed archive extraction
- Duplicate-name preservation by Drive ID
- Empty-folder preservation
- Copy/extract/dirs verification
- Refusal of sync, move, delete and purge
- 33 automated tests
- `ferry doctor` read-only setup diagnosis
- Folder-wise `ferry status --folders` and live `ferry watch` loading screen
- Enforced configured daily write budget
- `ferry archives` starter review CSV for optional archive extraction
- CI on Python 3.11 and 3.12
- Project logo and annotated visual setup guide: Google Cloud, rclone, and Drive sharing click maps
