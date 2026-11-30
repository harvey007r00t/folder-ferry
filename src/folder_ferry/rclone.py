"""Thin, guarded wrapper around the pinned rclone binary.

The wrapper never calls sync/move/delete. Mutating commands are limited to
copy, archive extract, backend copyid, rcat and mkdir. Destructive commands
exist only in the guarded preflight helpers, which refuse any path outside
<dest>/<marker_prefix>/preflight/.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .errors import RcloneError
from .util import join_remote, now_iso

MUTATING = {
    "copy",
    "copyto",
    "rcat",
    "mkdir",
    "backend",  # only copyid is allowed, checked below
    "archive",  # only extract is allowed, checked below
}

DAILY_CAP_RE = re.compile(
    r"upload limit error|dailyLimitExceeded|User rate limit exceeded\.|quotaExceeded",
    re.I,
)
WINDOW_RE = re.compile(
    r"max(imum)? (transfer )?duration|cutoff.?mode|duration limit|context deadline exceeded",
    re.I,
)
AUTH_RE = re.compile(
    r"invalid_grant|unauthorized_client|token (has )?expired|oauth2: cannot fetch token|401 Unauthorized",
    re.I,
)
RATE_RE = re.compile(r"rateLimitExceeded|userRateLimitExceeded|429|too many requests", re.I)
PERM_RE = re.compile(
    r"insufficientFilePermissions|does not have sufficient permissions|File not found|notFound|403",
    re.I,
)
NOTFOUND_RE = re.compile(r"object not found|directory not found|404", re.I)
NETWORK_RE = re.compile(
    r"connection reset|connection refused|timeout|timed out|no such host|TLS handshake|"
    r"broken pipe|unexpected EOF|i/o timeout|temporary failure",
    re.I,
)
STORAGE_RE = re.compile(r"storage quota|storageQuotaExceeded", re.I)
STOP_RE = re.compile(
    r"signal: interrupt|context canceled|killed by signal|process killed", re.I
)


@dataclass
class RcloneResult:
    argv: list[str]
    returncode: int
    stdout: str
    stderr: str
    duration_s: float
    log_path: str | None = None

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def classify_error(text: str) -> str:
    if STOP_RE.search(text):
        return "stop"
    if DAILY_CAP_RE.search(text):
        if STORAGE_RE.search(text):
            return "quota"
        return "upload_limit"
    if WINDOW_RE.search(text):
        return "window"
    if AUTH_RE.search(text):
        return "auth"
    if RATE_RE.search(text):
        return "rate_limit"
    if NOTFOUND_RE.search(text):
        return "not_found"
    if PERM_RE.search(text):
        return "permission"
    if NETWORK_RE.search(text):
        return "network"
    return "unknown"


class Rclone:
    def __init__(self, cfg: Config, dry_run: bool = False):
        self.cfg = cfg
        self.dry_run = dry_run
        self.log_dir = cfg.logs_dir / "rclone"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._version: str | None = None

    # ------------------------------------------------------------------ core
    def _common(self, *, log_path: Path | None, stats: bool) -> list[str]:
        args: list[str] = []
        if self.cfg.rclone_config:
            args += ["--config", self.cfg.rclone_config]
        if log_path:
            args += ["--log-file", str(log_path), "--log-level", "INFO"]
        else:
            args += ["--log-level", "ERROR"]
        if stats:
            args += ["--stats", "60s", "--stats-one-line", "--stats-log-level", "INFO"]
        args += ["--contimeout", "60s", "--timeout", "5m"]
        args += ["--retries", "10", "--low-level-retries", "20"]
        return args

    def _run(
        self,
        args: list[str],
        *,
        input_data: bytes | None = None,
        mutating: bool = False,
        stats: bool = False,
        log_name: str | None = None,
        timeout: int | None = None,
        allow_destructive: bool = False,
    ) -> RcloneResult:
        if mutating and not allow_destructive:
            command = args[0] if args else ""
            if command not in MUTATING:
                raise RcloneError(f"refusing mutating rclone command: {args!r}")
            if command == "archive" and (len(args) < 2 or args[1] != "extract"):
                raise RcloneError("only 'archive extract' is allowed")
            if command == "backend" and (len(args) < 2 or args[1] != "copyid"):
                raise RcloneError("only 'backend copyid' is allowed")
        if args and args[0] in {"sync", "move", "moveto", "delete", "deletefile", "purge", "rmdir"}:
            if not allow_destructive:
                raise RcloneError(f"destructive rclone command refused: {args[0]}")

        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        log_path: Path | None = None
        if mutating and not self.dry_run:
            name = log_name or (args[0] if args else "rclone")
            log_path = self.log_dir / f"{stamp}-{name.replace('/', '_')}.log"

        argv = [str(self.cfg.rclone_binary)] + self._common(log_path=log_path, stats=stats) + args
        started = time.time()
        if self.dry_run and mutating:
            print("DRY-RUN:", " ".join(argv))
            return RcloneResult(argv, 0, "", "", 0.0, str(log_path) if log_path else None)

        try:
            proc = subprocess.run(
                argv,
                input=input_data,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise RcloneError(
                f"rclone timed out after {timeout}s: {args[:2]}",
                category="network",
                argv=argv,
            ) from exc
        except KeyboardInterrupt:
            raise
        except OSError as exc:
            raise RcloneError(f"could not start rclone: {exc}", category="unknown", argv=argv) from exc

        duration = time.time() - started
        stdout = proc.stdout.decode("utf-8", "replace")
        stderr = proc.stderr.decode("utf-8", "replace")
        result = RcloneResult(
            argv=argv,
            returncode=proc.returncode,
            stdout=stdout,
            stderr=stderr,
            duration_s=duration,
            log_path=str(log_path) if log_path else None,
        )
        if proc.returncode != 0:
            text = stderr
            if log_path and log_path.exists():
                text += "\n" + self._tail(log_path)
            category = "stop" if proc.returncode in (130, -2) else classify_error(text)
            raise RcloneError(
                f"rclone {' '.join(args[:2])} failed (rc={proc.returncode}, {category})",
                category=category,
                returncode=proc.returncode,
                argv=argv,
                stderr=stderr,
                log_path=result.log_path,
            )
        return result

    @staticmethod
    def _tail(path: Path, lines: int = 120) -> str:
        try:
            data = path.read_text(encoding="utf-8", errors="replace").splitlines()
            return "\n".join(data[-lines:])
        except OSError:
            return ""

    # -------------------------------------------------------------- read-only
    def version(self) -> str:
        if self._version is None:
            res = self._run(["version"])
            first = res.stdout.splitlines()[0] if res.stdout else ""
            self._version = first.strip()
        return self._version

    def version_tuple(self) -> tuple[int, ...]:
        m = re.search(r"v(\d+)\.(\d+)\.(\d+)", self.version())
        if not m:
            raise RcloneError(f"cannot parse rclone version: {self.version()!r}")
        return tuple(int(x) for x in m.groups())

    def lsf_files(self, base: str) -> list[str]:
        res = self._run(["lsf", base, "-R", "--files-only", "--format", "p"])
        return [line.strip("/") for line in res.stdout.splitlines() if line.strip()]

    def lsf_top(self, base: str) -> list[str]:
        res = self._run(["lsf", base, "--max-depth", "1", "--format", "p"])
        return [line.rstrip("/") for line in res.stdout.splitlines() if line.strip()]

    def lsf_dirs(self, base: str) -> list[str]:
        res = self._run(["lsf", base, "-R", "--dirs-only", "--format", "p"])
        return [line.rstrip("/") for line in res.stdout.splitlines() if line.strip("/")]

    def lsjson_files(self, base: str, *, recursive: bool = True) -> list[dict]:
        args = ["lsjson", base]
        if recursive:
            args.append("-R")
        args += ["--files-only", "--no-mimetype"]
        res = self._run(args)
        text = res.stdout.strip()
        if not text:
            return []
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RcloneError(f"invalid JSON from rclone lsjson {base}: {exc}") from exc
        if not isinstance(data, list):
            raise RcloneError(f"unexpected lsjson payload for {base}")
        return data

    def cat(self, path: str) -> bytes:
        res = self._run(["cat", path])
        return res.stdout.encode("utf-8")

    def stat(self, path: str) -> dict | None:
        """Return lsjson metadata for a single file, or None if absent."""
        try:
            data = self.lsjson_files(path, recursive=False)
        except RcloneError:
            return None
        for item in data:
            if not item.get("IsDir"):
                return item
        return None

    def about(self, path: str) -> dict | None:
        try:
            res = self._run(["about", path, "--json"])
            return json.loads(res.stdout or "{}")
        except RcloneError:
            return None

    def size(self, path: str) -> dict | None:
        try:
            res = self._run(["size", path, "--json"])
            return json.loads(res.stdout or "{}")
        except RcloneError:
            return None

    # --------------------------------------------------------------- mutating
    def rcat(self, path: str, data: bytes) -> None:
        self._run(["rcat", path], input_data=data, mutating=True, log_name="marker")

    def mkdir(self, path: str) -> None:
        self._run(["mkdir", path], mutating=True, log_name="mkdir")

    def copy(
        self,
        source: str,
        dest: str,
        files_list: Path,
        *,
        server_side: bool,
        bwlimit: str | None,
        max_duration_min: int | None,
        log_name: str,
    ) -> RcloneResult:
        args = [
            "copy",
            source,
            dest,
            "--files-from-raw",
            str(files_list),
            "--drive-stop-on-upload-limit",
            "--transfers",
            str(self.cfg.transfers),
            "--checkers",
            str(self.cfg.checkers),
            "--tpslimit",
            str(self.cfg.tpslimit),
            "--tpslimit-burst",
            str(self.cfg.tpslimit),
            "--drive-chunk-size",
            self.cfg.drive_chunk_size,
        ]
        if server_side:
            args.append("--server-side-across-configs")
        elif bwlimit:
            args += ["--bwlimit", bwlimit]
        if max_duration_min:
            args += ["--max-duration", f"{max_duration_min}m", "--cutoff-mode", "SOFT"]
        args += self.cfg.extra_args
        return self._run(
            args,
            mutating=True,
            stats=True,
            log_name=log_name,
            timeout=max_duration_min * 60 + 900 if max_duration_min else None,
        )

    def copy_empty_dirs(
        self,
        skeleton: Path,
        dest: str,
        *,
        max_duration_min: int | None,
    ) -> RcloneResult:
        args = [
            "copy",
            str(skeleton),
            dest,
            "--create-empty-src-dirs",
            "--drive-stop-on-upload-limit",
            "--transfers",
            str(self.cfg.transfers),
            "--checkers",
            str(self.cfg.checkers),
            "--tpslimit",
            str(self.cfg.tpslimit),
        ]
        if max_duration_min:
            args += ["--max-duration", f"{max_duration_min}m", "--cutoff-mode", "SOFT"]
        return self._run(
            args,
            mutating=True,
            stats=True,
            log_name="empty-dirs",
            timeout=max_duration_min * 60 + 900 if max_duration_min else None,
        )

    def archive_extract(
        self,
        source: str,
        dest: str,
        *,
        bwlimit: str | None,
        max_duration_min: int | None,
        log_name: str,
    ) -> RcloneResult:
        args = [
            "archive",
            "extract",
            source,
            dest,
            "--drive-stop-on-upload-limit",
            "--transfers",
            str(self.cfg.transfers),
            "--checkers",
            str(self.cfg.checkers),
            "--tpslimit",
            str(self.cfg.tpslimit),
            "--drive-chunk-size",
            self.cfg.drive_chunk_size,
        ]
        if bwlimit:
            args += ["--bwlimit", bwlimit]
        if max_duration_min:
            args += ["--max-duration", f"{max_duration_min}m", "--cutoff-mode", "SOFT"]
        args += self.cfg.extra_args
        return self._run(
            args,
            mutating=True,
            stats=True,
            log_name=log_name,
            timeout=max_duration_min * 60 + 900 if max_duration_min else None,
        )

    def backend_copyid(self, dest_remote: str, file_id: str, dest_path: str) -> None:
        self._run(
            ["backend", "copyid", dest_remote, file_id, dest_path],
            mutating=True,
            log_name="copyid",
        )

    def copyto(
        self,
        source: str,
        dest: str,
        *,
        bwlimit: str | None = None,
        server_side: bool = False,
    ) -> None:
        args = ["copyto", source, dest, "--drive-stop-on-upload-limit"]
        if server_side:
            args.append("--server-side-across-configs")
        if bwlimit:
            args += ["--bwlimit", bwlimit]
        self._run(args, mutating=True, log_name="copyto")

    def check_files(
        self, source: str, dest: str, files_list: Path, *, checksum: bool = False
    ) -> RcloneResult:
        args = [
            "check",
            source,
            dest,
            "--files-from-raw",
            str(files_list),
            "--one-way",
            "--checkers",
            str(self.cfg.checkers),
        ]
        args.append("--checksum" if checksum else "--size-only")
        return self._run(args)

    # ------------------------------------------------------ guarded preflight
    def _assert_preflight(self, path: str) -> None:
        prefix = join_remote(self.cfg.dest, f"{self.cfg.marker_prefix}/preflight")
        if not (path == prefix or path.startswith(prefix + "/")):
            raise RcloneError(f"refusing destructive operation outside preflight: {path}")

    def deletefile_preflight(self, path: str) -> None:
        self._assert_preflight(path)
        self._run(["deletefile", path], mutating=True, allow_destructive=True, log_name="preflight-clean")

    def purge_preflight(self) -> None:
        path = join_remote(self.cfg.dest, f"{self.cfg.marker_prefix}/preflight")
        self._assert_preflight(path)
        self._run(["purge", path], mutating=True, allow_destructive=True, log_name="preflight-clean")
