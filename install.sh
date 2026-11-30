#!/usr/bin/env bash
set -euo pipefail

RCLONE_VERSION="1.76.0"
ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
FERRY_HOME="${FERRY_HOME:-$HOME/.local/share/folder-ferry}"
BIN_DIR="${FERRY_BIN_DIR:-$HOME/.local/bin}"
PYTHON="${PYTHON:-python3}"

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "error: python3 was not found. Install Python 3.11+ first." >&2
  exit 1
fi
if ! "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
  echo "error: Python 3.11+ is required (found $("$PYTHON" --version 2>&1))." >&2
  exit 1
fi

# SHA-256 values for the official rclone v1.76.0 Linux archives.
# Source: https://downloads.rclone.org/v1.76.0/SHA256SUMS
case "$(uname -m)" in
  x86_64|amd64) RCLONE_ARCH="amd64"; RCLONE_SHA="b00f00b3266c3764413afe599d3ec316f6f43b3e0ea8a0bc1d186d2133e46df7" ;;
  aarch64|arm64) RCLONE_ARCH="arm64"; RCLONE_SHA="ee169016675e23a69d77240565133ff7dbc9b33d16fa8f7053d4af39f1eaeb78" ;;
  armv7l|armv7) RCLONE_ARCH="arm-v7"; RCLONE_SHA="090e1e2ce0f2a27c6c5ad5b2a2f7bbf7570933f3523e8bf83cb25ee50115f885" ;;
  armv6l|armv6) RCLONE_ARCH="arm-v6"; RCLONE_SHA="bcca617da41b3be618cc6af89680574d73d746a65a896975bc75e0622683c275" ;;
  i386|i686) RCLONE_ARCH="386"; RCLONE_SHA="ac5a696aff30c2806475d7c9ae6bbb4eeda47067e5add32448bf33db54552a09" ;;
  *)
    echo "error: unsupported architecture: $(uname -m)" >&2
    echo "Install rclone manually and set [rclone] binary in config.toml." >&2
    exit 1
    ;;
esac

mkdir -p "$FERRY_HOME/bin" "$FERRY_HOME/app/src" "$BIN_DIR"
chmod 700 "$FERRY_HOME" "$FERRY_HOME/bin" "$FERRY_HOME/app" 2>/dev/null || true

if [ "${FERRY_SKIP_RCLONE:-0}" != "1" ]; then
  "$PYTHON" - "$RCLONE_VERSION" "$RCLONE_ARCH" "$RCLONE_SHA" "$FERRY_HOME/bin/rclone" <<'PY'
import hashlib
import io
import pathlib
import sys
import urllib.request
import zipfile

version, arch, expected, destination = sys.argv[1:5]
base = f"https://downloads.rclone.org/v{version}"
zip_name = f"rclone-v{version}-linux-{arch}.zip"
zip_url = f"{base}/{zip_name}"
print(f"Downloading {zip_url}")
request = urllib.request.Request(
    zip_url, headers={"User-Agent": "folder-ferry/1.0"}
)
data = urllib.request.urlopen(request, timeout=180).read()
actual = hashlib.sha256(data).hexdigest()
if actual != expected:
    raise SystemExit(f"Checksum mismatch for {zip_name}")
with zipfile.ZipFile(io.BytesIO(data)) as archive:
    members = [n for n in archive.namelist() if n.endswith("/rclone")]
    if not members:
        raise SystemExit("rclone binary not found in archive")
    payload = archive.read(members[0])
out = pathlib.Path(destination)
out.write_bytes(payload)
out.chmod(0o755)
print(f"Verified and installed rclone {version} -> {out}")
PY
fi

rm -rf "$FERRY_HOME/app/src/folder_ferry"
cp -a "$ROOT_DIR/src/folder_ferry" "$FERRY_HOME/app/src/folder_ferry"
find "$FERRY_HOME/app/src" -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
cp "$ROOT_DIR/config.example.toml" "$FERRY_HOME/app/config.example.toml"

write_wrapper() {
  local name="$1"
  cat > "$BIN_DIR/$name" <<EOF
#!/usr/bin/env bash
export FERRY_HOME="$FERRY_HOME"
export PYTHONPATH="$FERRY_HOME/app/src\${PYTHONPATH:+:\$PYTHONPATH}"
exec "$PYTHON" -m folder_ferry "\$@"
EOF
  chmod 755 "$BIN_DIR/$name"
}

write_wrapper ferry
write_wrapper porter

if [ ! -f "$FERRY_HOME/config.toml" ]; then
  cp "$ROOT_DIR/config.example.toml" "$FERRY_HOME/config.toml"
  chmod 600 "$FERRY_HOME/config.toml"
  echo "Created $FERRY_HOME/config.toml"
fi

echo
echo "Folder Ferry installed."
echo "  home: $FERRY_HOME"
echo "  commands: $BIN_DIR/ferry and $BIN_DIR/porter"
echo "  rclone:   $FERRY_HOME/bin/rclone"
if [[ ":$PATH:" != *":$BIN_DIR:"* || ":$PATH:" != *":$FERRY_HOME/bin:"* ]]; then
  echo "  Add this to your shell profile:"
  echo "    export PATH=\"$BIN_DIR:$FERRY_HOME/bin:\$PATH\""
fi
echo
echo "Next: ferry setup"
