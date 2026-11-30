<p align="center"><img src="images/logo.svg" width="112" alt="Folder Ferry logo"></p>

# Visual setup guide

These are **annotated click maps**, not screenshots. Google and rclone can
rename buttons, but the numbered steps and exact page names stay the same.
If an image does not match your screen, use the text in
[SETUP.md](SETUP.md) and [CHECKLIST.md](CHECKLIST.md).

The safe rule: **client ID and secret go to rclone; tokens stay in
`~/.config/rclone/rclone.conf`; nothing secret goes into this repository.**

The installer keeps rclone at `~/.local/share/folder-ferry/bin/rclone`. Add that
directory to `PATH` (or use the full path) if `rclone` is not found.

## 1. Google Cloud — steps 1 to 6

![Google Cloud click map](images/google-cloud-click-map.svg)

1. Create a project named `folder-ferry`.
2. Enable **Google Drive API**.
3. Start **Google Auth Platform → Branding**: user type **External**, app name
   `Folder Ferry`, support email.
4. **Data access → Add or remove scopes**: add
   `https://www.googleapis.com/auth/drive`.
5. **Audience**: add both Google accounts as test users, then **Publish app**.
6. **Clients → Create client → Desktop app**: copy the **Client ID** and
   **Client secret**.

If a page is missing, open
[console.cloud.google.com](https://console.cloud.google.com) and search the page
name. A Workspace admin can block the OAuth app even when these clicks are
correct.

## 2. rclone — the two remotes

![rclone setup click map](images/rclone-click-map.svg)

`ferry setup` opens rclone. Create **gd1** for the source account and **gd2** for
the destination account with the same client ID/secret.

- scope: `1` (full Drive)
- advanced config: `n` so setup applies `root_folder_id`; choose `y` only if you
  deliberately want to set it yourself
- approve **gd1** in the source Chrome profile
- approve **gd2** in the destination Chrome profile
- keep both remotes, then `q` back to setup

When setup asks for the source folder URL/ID, paste the folder URL. When it asks
for the destination, type the destination path. When it asks about sharing,
answer **No** until you have done section 3.

## 3. Share the source folder — Viewer only

![Google Drive share click map](images/drive-share-click-map.svg)

1. Open the **source folder** (not its parent) in the source account.
2. Click **Share**.
3. Add the **destination** Google account.
4. Choose **Viewer**.
5. Click **Send**.

Then answer **Yes** in setup, or run:

```bash
ferry preflight --yes
```

Viewer is enough for server-side copy. Editor is unnecessary. Do not share the
whole My Drive.

## 4. Setup and first run

![Setup checkpoints](images/setup-flow.svg)

```bash
ferry setup
ferry doctor
ferry start
```

Watch progress:

```bash
ferry status --folders
ferry watch
```

When the work phases finish:

```bash
ferry verify --what all --checksum
```

## 5. Where every value goes

| Value | Destination |
|---|---|
| Google Cloud Client ID | rclone prompt for gd1 and gd2 |
| Google Cloud Client secret | rclone prompt for gd1 and gd2 |
| Google browser approval | browser only |
| Access/refresh token | `~/.config/rclone/rclone.conf` (mode 600) |
| Source folder URL/ID | `ferry setup` prompt |
| Destination name | `ferry setup` prompt |

## If something goes wrong

| Symptom | Fix |
|---|---|
| `Access blocked: app not verified` | Add both accounts as test users; publish; use Advanced → unsafe |
| Login expires after 7 days | Publish the OAuth app |
| Wrong Google account in rclone | Re-run `rclone config reconnect gd1:` in the correct profile |
| `gd1` lists the whole Drive | Set `root_folder_id`; setup requires it unless already scoped |
| Server-side copy warns | Share the source folder as Viewer; rerun preflight |
| Google malware/spam block | Not bypassed; source remains untouched |
| `rclone: command not found` | Add `~/.local/share/folder-ferry/bin` to `PATH` |
| `verify_rc=1` | Read the report; colliding archives or blocked/missing files |

Full sequence: [SETUP.md](SETUP.md).  
Printable checklist: [CHECKLIST.md](CHECKLIST.md).
