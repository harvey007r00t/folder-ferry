# Setup

Folder Ferry is deliberately simple to run, but Google OAuth still needs a few
one-time clicks. This page is the exact, corrected sequence.

![OAuth setup flow](images/oauth-flow.svg)

![Setup checkpoints](images/setup-flow.svg)

Printable checklist: [CHECKLIST.md](CHECKLIST.md).  
Annotated click maps: [VISUAL-GUIDE.md](VISUAL-GUIDE.md).

> **Why this page exists:** earlier internal versions required hand-editing TOML,
> hard-coded a source folder ID, and assumed the right Google account would open.
> That was messy. This version has one installer, one setup command, and a clean
> two-profile procedure. The Google login itself is still browser-based because
> Google requires it.

---

## Where the tokens go

This is the part people ask about most:

| Value | Where it goes |
|---|---|
| Google Cloud **Client ID** | pasted into rclone's `gd1` and `gd2` prompts |
| Google Cloud **Client secret** | pasted into rclone's `gd1` and `gd2` prompts |
| Google browser approval | browser only; the token returns to rclone automatically |
| Access/refresh token | `~/.config/rclone/rclone.conf` (mode 600) |
| Source folder ID | `ferry setup` prompt |
| Destination folder name | `ferry setup` prompt |

Nothing is pasted into this repository. Folder Ferry reads rclone's stored
credentials; it never writes a token to `config.toml`, `state/`, or the project.

The installer includes rclone at
`~/.local/share/folder-ferry/bin/rclone`. Add that directory to `PATH`, or use the
full path in the examples below if `rclone: command not found`.

Check the path with:

```bash
rclone config file
```

## 1. Before you start

You need:

- Linux (x86_64 or arm64 for the automatic installer)
- Python 3.11+
- two Google accounts: **source** and **destination**
- the source folder shared with you (or owned by the source account)
- enough free destination space for the whole source plus a margin; check with
  `rclone about gd2:` after setup
- the source folder's ID (from its Drive URL)

Example source URL:

```text
https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz
                                      └──────── folder ID ────────┘
```

---

## 2. One Google Cloud project (once)

![Google Cloud click map](images/google-cloud-click-map.svg)

Sign in to <https://console.cloud.google.com> with either account. The project
owner does not have to be the Drive owner; one client can authorize both accounts.

### 2.1 Create the project

1. **Create project**.
2. Name it something private, e.g. `folder-ferry`.
3. Open it.

### 2.2 Enable the API

1. **APIs & Services → Library**.
2. Search **Google Drive API**.
3. **Enable**.

Wait a few minutes after enabling.

### 2.3 OAuth consent screen

The current console calls parts of this **Google Auth Platform**. Older screens
call it **OAuth consent screen**; the concepts are the same.

1. Open **Google Auth Platform → Branding** (or **OAuth consent screen**).
2. User type: **External**.
3. App name: `Folder Ferry` (or anything private).
4. Support email and developer contact: your email.
5. Save.

Then:

1. **Data access → Add or remove scopes**.
2. Add the full scope:

   ```text
   https://www.googleapis.com/auth/drive
   ```

3. Save.
4. **Audience → Test users**: add **both** Google accounts.
5. **Audience → Publish app** → confirm.

### 2.4 Why publish?

While the app is in **Testing**, Google expires refresh tokens after **7 days**.
A real migration can take weeks. Publishing removes that 7-day rule. An
unverified personal app shows an “unverified app” warning; that is expected and
fine for your own two accounts. The 100-user cap still applies, but you only need
two.

If Google asks for verification, you can continue with the unverified warning
for personal use. Do not use someone else's client ID.

### 2.5 Create the Desktop OAuth client

1. **Google Auth Platform → Clients** (or **Credentials**).
2. **Create client** / **Create credentials → OAuth client ID**.
3. Application type: **Desktop app**.
4. Name: `Folder Ferry desktop`.
5. Create.
6. Copy the **Client ID** and **Client secret**.

Keep the secret private. Folder Ferry never asks you to paste it into this
repository; rclone stores it in `~/.config/rclone/rclone.conf`.

---

## 3. Install Folder Ferry

```bash
git clone https://github.com/harvey007r00t/folder-ferry.git
cd folder-ferry
./install.sh
```

If needed:

```bash
export PATH="$HOME/.local/bin:$HOME/.local/share/folder-ferry/bin:$PATH"
```

Check:

```bash
ferry version
```

---

## 4. Run the guided setup

```bash
ferry setup
```

The wizard creates `~/.local/share/folder-ferry/config.toml`, opens rclone's
official login, checks the remotes, asks for the source folder URL/ID (and sets
`root_folder_id` for you), the destination name, upload speed, expected size, and
then asks whether the source is shared before offering preflight. The source
folder URL/ID is required unless `gd1` already has a `root_folder_id`; this
prevents an accidental whole-Drive scope.

### 4.1 Create both remotes

In the rclone screen, create two remotes. Use the **same OAuth client** for both.

#### gd1 — source

![rclone click map](images/rclone-click-map.svg)

| Prompt | Answer |
|---|---|
| name | `gd1` |
| storage | `drive` |
| client_id | your Client ID |
| client_secret | your Client secret |
| scope | `1` (full Drive) |
| service_account_file | blank |
| advanced config | `n` — setup applies `root_folder_id` after you paste the folder URL/ID |
| web browser | `y` (or the headless method below) |
| sign in as | **source account** |
| shared drive | `n` unless you really use one |
| keep remote | `y` |

Setting `root_folder_id` means `gd1:` **is** the selected folder. It prevents the
whole parent Drive from being considered. `ferry setup` asks for the folder URL
or ID and applies this automatically. If you prefer to set it inside rclone
instead, answer `y` to **Edit advanced config?** and enter the source folder ID
at the `root_folder_id` prompt; do not answer `n` and then expect that prompt.

#### gd2 — destination

At the rclone menu, choose `n` again:

| Prompt | Answer |
|---|---|
| name | `gd2` |
| storage | `drive` |
| client_id / secret | same client |
| scope | `1` |
| root_folder_id | **blank** |
| advanced config | `n` |
| web browser | `y` |
| sign in as | **destination account** |
| shared drive | `n` unless you really use one |
| keep remote | `y` |

Then `q`.

### 4.2 Two Chrome profiles

rclone is not tied to a Chrome profile. Whichever profile approves the Google
URL is the account that gets the token.

- approve **gd1** in the source profile
- approve **gd2** in the destination profile

If rclone opens the wrong profile, **do not click Allow there**. Copy the
`http://127.0.0.1:...` URL from the terminal into the correct profile and approve
there. The loopback callback works from any browser profile.

### 4.3 Headless / deterministic alternative

If browser auto-open keeps grabbing the wrong account:

At the rclone prompt **Use web browser...**, choose `n`. It waits at
`config_token>`. In a second terminal:

```bash
rclone authorize "drive" "<CLIENT_ID>" "<CLIENT_SECRET>" --auth-no-open-browser
```

Open the printed URL in the **correct** profile, approve, then paste the JSON
token back into the first terminal. Repeat for `gd2` with the destination
profile.

---

## 5. Share the source folder with the destination

![Google Drive share click map](images/drive-share-click-map.svg)

In the **source account's Drive**:

1. Right-click the source folder.
2. **Share**.
3. Add the **destination account**.
4. Role: **Viewer**.
5. Send.

This enables Google's server-side copy. Without it, the tool records a warning
and falls back to a normal download/upload for that data.

![Folder scope](images/folder-scope.svg)

---

## 6. Verify the remotes

```bash
rclone lsf gd1: --dirs-only
rclone about gd2:
```

What you want:

- `gd1:` lists the **contents of the selected folder**, not your whole My Drive
- the source tree looks right
- `gd2:` shows enough free space

`rclone config userinfo` is not supported by every Drive root; if it errors, use
`lsf`/`about` as above. Folder Ferry's preflight does the same checks.

---

## 7. Preflight

If setup skipped preflight because you had not shared the folder yet, share it
first (section 5), then run:

```bash
ferry preflight --yes
```

Preflight checks:

- rclone version and access
- source scope
- local disk and memory
- destination free space
- upload probe
- server-side copy
- archive extraction (if a reviewed archive exists)
- cleanup

It writes only a temporary folder on the destination and removes it.

Set `expected_gb` in `config.toml` (or answer the setup prompt) so preflight can
refuse an undersized destination. `0` skips the minimum and produces a warning.

---

## 8. First run

```bash
ferry start
```

`ferry start` builds the plan, asks for confirmation, and runs the phases.

For an unattended window:

```bash
ferry start --yes --minutes 240
```

Stop and resume any time. Rerunning `ferry start` is safe; completed work is
skipped.

When the copy, extract, dirs and duplicate work phases are done, run the separate
verification command:

```bash
ferry verify --what all --checksum
```

---

## 9. If something goes wrong

| Symptom | Meaning | Fix |
|---|---|---|
| `Access blocked: app not verified` | Personal app is unpublished or account not a test user | Add both accounts as test users, publish, then use Advanced → unsafe |
| Token works for 7 days then dies | App is in Testing | Publish the app |
| Wrong email in `lsf`/Drive | Wrong Chrome profile approved | Re-run `rclone config reconnect gd1:` and use the right profile |
| `403 Drive API has not been used` | API not enabled | Enable Google Drive API, wait a few minutes |
| `403 insufficientPermissions` on copy | Destination cannot read source | Share the source folder to the destination as Viewer |
| `403 userRateLimitExceeded` | Too many API calls | Lower `tpslimit`, wait, resume |
| `403 storageQuotaExceeded` | Destination full | Free space or change destination |
| Server-side copy warns | Cross-account access missing | Share the folder, or accept normal fallback |
| `verify_rc=1` with `size ... != ...` | Usually two archives with the same file names were extracted into one parent | Read the report; keep the original ZIPs and extract one archive separately. Google-blocked or deleted files can also cause `verify_rc=1`. |
| Google says malware/spam | Google blocked download | Folder Ferry does not bypass it; the source remains untouched |

---

## 10. Security checklist

- [ ] OAuth client secret is not committed, screenshotted, or shared
- [ ] `config.toml` is mode 600
- [ ] `rclone.conf` is mode 600
- [ ] source folder is the exact folder, not its parent
- [ ] destination has enough free space
- [ ] a small pilot is verified before the full tree
- [ ] the source is backed up independently if it is irreplaceable

## 11. If setup stops halfway

Nothing about the Google account or rclone remotes is random: rerunning setup is
safe.

```bash
ferry doctor
ferry setup
```

`ferry doctor` is read-only. It reports:

- Python and rclone health
- rclone config location
- `gd1`/`gd2` presence
- source access and scope
- destination free space
- expected size
- the next action

Then `ferry setup` resumes at the missing pieces: existing remotes are reused,
the source folder ID can be re-applied, and preflight can be rerun.

## 12. Advanced and headless setups

The guided setup is the same engine as the advanced path.

- Headless browser approval is described in section 4.3.
- Manual remote creation is the table in section 4.1.
- For a custom rclone config, set `[rclone] config` in `config.toml`.
- For a custom rclone binary, set `[rclone] binary`.
- For a custom home, set `FERRY_HOME` before installing.

`ferry doctor` does not write to Drive. `ferry preflight --yes` performs the
write/delete probe.

## 13. Google Workspace and Shared Drives

A Workspace administrator can block third-party OAuth apps. If that happens:

- use a personal Google Cloud project and personal accounts if policy allows, or
- ask the admin to allow the OAuth client, or
- authorize from an account that is permitted.

If the source is a **Shared Drive**, configure the rclone Drive remote with the
appropriate Shared Drive/team-drive option and test with a small folder first.
`ferry doctor` and `ferry preflight` will show whether the source is reachable.
Folder Ferry's scope guard still applies, but the exact rclone remote options
depend on your Workspace policy.

## 14. Low-tech path

If you do not want to read the whole page:

1. Follow [CHECKLIST.md](CHECKLIST.md).
2. Run `ferry setup` and answer the prompts.
3. Run `ferry doctor`.
4. Run `ferry start`.
5. Run `ferry watch`.

If a step is confusing, stop at `ferry doctor`; it names the missing piece
instead of silently writing.

Back to [README](../README.md).
