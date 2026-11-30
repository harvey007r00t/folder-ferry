# Troubleshooting

> **rclone command not found?** The installer keeps rclone at
> `~/.local/share/folder-ferry/bin/rclone`. Add that directory to `PATH`, or replace
> `rclone` in the commands below with the full path.

## Setup and OAuth

### “Access blocked: Folder Ferry has not completed verification”

Expected for a personal unverified app. Add both accounts as test users, publish
the app, then use **Advanced → Go to Folder Ferry (unsafe)**. Do not use someone
else's client.

### Login works, then dies after 7 days

The OAuth app is still in **Testing**. Publish it in Google Auth Platform →
Audience.

### rclone opens the wrong Google account

rclone has no profile concept. The browser session chooses the account.

- copy the `http://127.0.0.1:...` URL into the correct Chrome profile
- do not approve the wrong tab
- or use `rclone authorize "drive" ... --auth-no-open-browser` and paste the URL
  into the right profile

### `rclone config userinfo` errors

Not every Drive root implements it. Use:

```bash
rclone lsf gd1: --dirs-only
rclone about gd2:
```

### `403 Drive API has not been used in project …`

Enable Google Drive API in the project that owns the OAuth client. Wait a few
minutes.

### `invalid_grant`

The token was revoked, expired, or belongs to a different client. Run:

```bash
rclone config reconnect gd1:
```

Use the correct browser profile.

## Planning and scope

### “source points at the parent …”

The source remote is the parent, not the selected folder. Either:

- set `gd1` `root_folder_id` to the source folder ID, or
- set `source = "gd1:My Folder"` and leave the guard name set

Preflight and plan refuse to write when this is detected.

### No files found

Check `source`, `root_folder_id`, and that the folder is visible in the source
account. A shared folder that was removed from “Shared with me” will disappear.

## Transfer

### Server-side copy warns

The destination cannot read the source. Share the source folder with the
destination account as **Viewer**. Until then, rclone falls back to normal
download/upload, which uses local bandwidth.

### `403 userRateLimitExceeded` / `userRateLimitExceeded`

Temporary. Wait, lower `tpslimit` in `config.toml` (for example from 8 to 4), then
rerun. Do not launch parallel runs.

### `403 storageQuotaExceeded`

The destination account is out of space. Free space or change `dest`; the tool
will not delete anything to make room.

### `403 cannotDownloadAbusiveFile`

Google has flagged the file as malware/spam. Folder Ferry will **not** bypass this.
The source remains untouched. The file is reported; retrieve it another way only
if you are authorized and trust it.

### Duplicates were renamed

Drive refused two identical names. The extra copy is stored as
`name (duplicate N).ext`; both files are present.

## Verification

### `verify_rc=1` after all work phases

Read the generated report. Common causes:

- two archives extracted into the same parent with colliding filenames
- a source file was deleted or blocked after the plan
- an empty folder with an unusual path (tab/emoji/trailing space)

Colliding archives are not lost: the original ZIPs should be kept. Extract them
into separate folders if you need both rendered versions.

### Copy check fails on size only

`ferry verify --what copy` compares metadata. If you need byte-level assurance:

```bash
ferry verify --what copy --checksum
```

## Operations

### “another ferry run is active”

Only one run is allowed. Check `ferry status`; wait or stop the other process.

### Window ends early

That is normal. A soft window stops after the current item. Rerun `ferry start`.

### Daily cap pause

The runner writes a pause timestamp. Wait for the reset or, after confirming the
quota window has passed, run with `--clear-pause`.

### Machine restarts

Rerun `ferry start`. SQLite recovers running items; destination markers protect
completed extraction.

### Need to inspect logs

```bash
ls logs/
tail -100 logs/ferry.log
tail -100 logs/rclone/*.log
```

## Security

### Rotate OAuth credentials

Create a new OAuth client, update both remotes (`rclone config reconnect` or edit
the remotes), revoke the old client in Google Cloud.

### Someone got the config

`~/.config/rclone/rclone.conf` contains refresh tokens. Treat it like a password.
Revoke access at <https://myaccount.google.com/permissions> and recreate the
remotes.
