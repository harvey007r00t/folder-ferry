# Security

Folder Ferry moves potentially irreplaceable data. Treat it like a backup tool,
not a toy.

## Reporting a vulnerability

Open a private security advisory on GitHub if available, or contact the
maintainer through the repository's security contact. Do not open a public issue
containing credentials, tokens, or personal Drive paths.

## Secrets

Never commit or share:

- `config.toml`
- `~/.config/rclone/rclone.conf`
- OAuth client secrets
- inventory, state, logs, reports
- screenshots containing folder names, account emails, or tokens

The repository `.gitignore` excludes these, but ignore rules are not a substitute
for care.

If a refresh token leaks, revoke it at <https://myaccount.google.com/permissions>
and recreate the remotes. If an OAuth client secret leaks, delete the client in
Google Cloud and create a new one.

## OAuth scope

Folder Ferry requires the Drive scope so rclone can read the source and write the
destination. It does not ask for Gmail, contacts, or other Google services.
Use your own OAuth client and authorize only accounts you are allowed to access.

The tool never receives your Google password. Authentication happens in the
browser through Google's OAuth flow.

## rclone supply chain

`install.sh` downloads the official rclone v1.76.0 archive and verifies the ZIP
SHA-256 against the checksum published by the rclone project before extracting
anything. Nothing is executed during extraction. rclone is installed under
`FERRY_HOME/bin`.

For manual installs, verify your rclone binary yourself.

## Command allowlist

The wrapper permits only non-destructive rclone commands used for migration:

- `copy`, `copyto`, `mkdir`
- `lsjson`, `lsf`, `stat`, `about`
- `archive extract`
- `backend copyid`
- guarded preflight cleanup

`sync`, `move`, `delete`, and `purge` are refused. Folder Ferry has no source
delete path.

## Source safety

- The source is read-only to Folder Ferry.
- The optional scope guard refuses a parent Drive listing.
- A SQLite lock prevents concurrent runs.
- Confirmation is on by default.
- Preflight writes only a temporary destination folder and removes it.
- Failed, blocked, and missing source files are reported; they are not silently
  treated as copied.

## Google malware/spam blocks

Google may block a file with `403 cannotDownloadAbusiveFile`. Folder Ferry does
not use `--drive-acknowledge-abuse` or any other bypass. Blocked files remain in
the source and are listed in reports.

## No telemetry

Folder Ferry has no analytics, no phone-home service, and no remote state. It
invokes rclone and Google APIs only.

## Supported versions

Security fixes target the current `main` branch and the latest release. Keep
Python, rclone and your operating system updated.
