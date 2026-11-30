# Setup checklist

Print this page or keep it open. It is designed for a non-technical user and
works without an AI assistant.

Visual click maps: [VISUAL-GUIDE.md](VISUAL-GUIDE.md).  
Full guide: [SETUP.md](SETUP.md).

## Before you touch a terminal

- [ ] I know the **source Google account** (the account that can see the folder).
- [ ] I know the **destination Google account** (the account that will receive it).
- [ ] I have the **source folder URL** (or its ID).
- [ ] The destination account has enough free space.
- [ ] I trust the source data; this tool never deletes the source.

## One-time Google Cloud

Open these in the browser, signed in as either account:

1. [Create a project](https://console.cloud.google.com/projectcreate) — name it
   `folder-ferry`.
2. [Enable Google Drive API](https://console.cloud.google.com/apis/library/drive.googleapis.com).
3. [Google Auth Platform](https://console.cloud.google.com/auth/overview):
   - User type: **External**
   - App name: `Folder Ferry`
   - Support/developer email: your email
4. Data access: add
   `https://www.googleapis.com/auth/drive`
5. Audience:
   - add **both** Google accounts as test users
   - **Publish app** (otherwise the login expires after 7 days)
6. [Create an OAuth client](https://console.cloud.google.com/auth/clients):
   - Application type: **Desktop app**
   - Copy the **Client ID** and **Client Secret**

## Install

```bash
git clone https://github.com/harvey007r00t/folder-ferry.git
cd folder-ferry
./install.sh
export PATH="$HOME/.local/bin:$HOME/.local/share/folder-ferry/bin:$PATH"
```

No git? Download the ZIP, unzip it, and run `./install.sh` inside.

## Run setup

```bash
ferry setup
```

Checkpoints:

- [ ] Google Cloud / OAuth client is ready
- [ ] `gd1` = source account
- [ ] `gd2` = destination account
- [ ] source folder URL/ID entered so `gd1:` is scoped
- [ ] destination name entered
- [ ] upload speed and expected size entered
- [ ] source folder shared to destination as **Viewer**
- [ ] preflight passed (if you had not shared yet, run `ferry preflight --yes` after sharing)

## What gets pasted where

| Value | Goes into |
|---|---|
| OAuth **Client ID** | rclone config (setup screen) |
| OAuth **Client secret** | rclone config (setup screen) |
| Google login | browser only |
| Source folder URL/ID | `ferry setup` prompt |
| Destination name | `ferry setup` prompt |
| Access/refresh tokens | `~/.config/rclone/rclone.conf` — never this repo |

## Verify

```bash
ferry doctor
```

Read-only checks:

- [ ] rclone and config present
- [ ] `gd1` and `gd2` remotes
- [ ] source access and scope
- [ ] destination space
- [ ] expected size

## Start

```bash
ferry start
```

Then watch progress:

```bash
ferry status --folders
ferry watch
```

When the work phases finish:

```bash
ferry verify --what all --checksum
```

## If something fails

| Problem | What to do |
|---|---|
| `Access blocked: app not verified` | Add both test users, publish, use Advanced → unsafe |
| Login dies after 7 days | Publish the OAuth app |
| Wrong Google account | Re-run `rclone config reconnect gd1:` in the correct browser profile |
| `gd1` lists the whole Drive | Set `root_folder_id` to the source folder |
| Server-side warning | Share the source folder to destination as Viewer |
| `storageQuotaExceeded` | Free destination space |
| `verify_rc=1` | Read the report; colliding archives are preserved as ZIPs, but Google-blocked/missing files can also cause it |
| Google malware/spam block | Leave it; Folder Ferry will not bypass |

Full guide: [SETUP.md](SETUP.md).  
Troubleshooting: [TROUBLESHOOTING.md](TROUBLESHOOTING.md).
