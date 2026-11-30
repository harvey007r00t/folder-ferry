"""Typed errors used by the orchestrator."""
from __future__ import annotations


class FolderFerryError(Exception):
    """Base error."""


class ConfigError(FolderFerryError):
    """Invalid configuration."""


class PreflightFailed(FolderFerryError):
    """A required preflight check failed."""


class RcloneError(FolderFerryError):
    """An rclone invocation failed.

    category is one of: auth, permission, upload_limit, quota, rate_limit,
    not_found, network, window, unknown.
    """

    def __init__(
        self,
        message: str,
        *,
        category: str = "unknown",
        returncode: int | None = None,
        argv: list[str] | None = None,
        stderr: str = "",
        log_path: str | None = None,
    ):
        super().__init__(message)
        self.category = category
        self.returncode = returncode
        self.argv = argv or []
        self.stderr = stderr
        self.log_path = log_path

    @property
    def transient(self) -> bool:
        return self.category in {"rate_limit", "network", "unknown"}


class WindowExpired(FolderFerryError):
    """The configured run window has ended."""


class DailyCapReached(FolderFerryError):
    """Google's daily write cap was reached; resume later."""


class StopRequested(FolderFerryError):
    """A graceful stop was requested."""
