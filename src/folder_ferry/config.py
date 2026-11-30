"""Configuration loading and validation."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .errors import ConfigError
from .util import bwlimit_for_mbps

DEFAULT_HOME = Path(
    os.environ.get("FERRY_HOME", Path.home() / ".local" / "share" / "folder-ferry")
).expanduser()
DEFAULT_CONFIG = DEFAULT_HOME / "config.toml"
PACKAGE_ROOT = Path(__file__).resolve().parent


@dataclass
class Config:
    project_root: Path
    config_path: Path

    source: str
    dest: str
    inventory_root_name: str
    server_side: bool

    rclone_binary: Path
    rclone_config: str
    transfers: int
    checkers: int
    tpslimit: int
    drive_chunk_size: str

    upload_mbps: float
    bwlimit: str | None
    max_run_minutes: int
    min_zip_minutes: int
    max_attempts: int
    daily_write_cap_gb: int
    expected_bytes: int
    local_min_free_gb: float
    copy_empty_dirs: bool

    inventory_dir: Path
    archives_csv: Path
    duplicates_csv: Path
    state_db: Path
    logs_dir: Path
    work_dir: Path
    reports_dir: Path

    require_confirmation: bool
    exclude_patterns: list[str] = field(default_factory=list)
    memory_top_levels: list[str] = field(default_factory=list)
    marker_prefix: str = "_folder_ferry"
    extra_args: list[str] = field(default_factory=list)

    @property
    def workspace(self) -> Path:
        return self.project_root

    def resolve(self, value: str) -> Path:
        p = Path(value).expanduser()
        return p if p.is_absolute() else (self.project_root / p)

    def create_dirs(self) -> None:
        for path in (
            self.state_db.parent,
            self.logs_dir,
            self.work_dir,
            self.reports_dir,
            self.inventory_dir,
            self.archives_csv.parent,
        ):
            path.mkdir(parents=True, exist_ok=True)
            try:
                path.chmod(0o700)
            except OSError:
                pass


def _get(table: dict, section: str, key: str, default):
    value = table.get(section, {}).get(key, default)
    return default if value is None else value


def load_config(path: str | Path | None = None) -> Config:
    config_path = Path(path).expanduser() if path else DEFAULT_CONFIG
    if not config_path.exists():
        raise ConfigError(
            f"config not found: {config_path}\n"
            "Run 'ferry setup' to create one, or copy config.example.toml."
        )
    config_path = config_path.resolve()
    try:
        with config_path.open("rb") as fh:
            raw = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {config_path}: {exc}") from exc

    root = config_path.parent
    cfg = Config(
        project_root=root,
        config_path=config_path,
        source=str(_get(raw, "remotes", "source", "gd1:")).strip(),
        dest=str(_get(raw, "remotes", "dest", "gd2:Destination Folder")).strip(),
        inventory_root_name=str(
            _get(raw, "remotes", "inventory_root_name", "")
        ).strip().strip("/"),
        server_side=bool(_get(raw, "remotes", "server_side", True)),
        rclone_binary=root / str(_get(raw, "rclone", "binary", "bin/rclone")),
        rclone_config=str(_get(raw, "rclone", "config", "")).strip(),
        transfers=int(_get(raw, "rclone", "transfers", 8)),
        checkers=int(_get(raw, "rclone", "checkers", 16)),
        tpslimit=int(_get(raw, "rclone", "tpslimit", 8)),
        drive_chunk_size=str(_get(raw, "rclone", "drive_chunk_size", "32M")),
        upload_mbps=float(_get(raw, "transfer", "upload_mbps", 10.0)),
        bwlimit=None,
        max_run_minutes=int(_get(raw, "transfer", "max_run_minutes", 240)),
        min_zip_minutes=int(_get(raw, "transfer", "min_zip_minutes", 45)),
        max_attempts=int(_get(raw, "transfer", "max_attempts", 5)),
        daily_write_cap_gb=int(_get(raw, "transfer", "daily_write_cap_gb", 700)),
        expected_bytes=int(
            float(_get(raw, "transfer", "expected_gb", 0)) * 1_000_000_000
        ),
        local_min_free_gb=float(_get(raw, "transfer", "local_min_free_gb", 2)),
        copy_empty_dirs=bool(_get(raw, "transfer", "copy_empty_dirs", True)),
        inventory_dir=root / str(_get(raw, "paths", "inventory", "inventory")),
        archives_csv=root / str(_get(raw, "paths", "archives_csv", "inventory/archives.csv")),
        duplicates_csv=root / str(_get(raw, "paths", "duplicates_csv", "inventory/duplicates.csv")),
        state_db=root / str(_get(raw, "paths", "state_db", "state/state.db")),
        logs_dir=root / str(_get(raw, "paths", "logs", "logs")),
        work_dir=root / str(_get(raw, "paths", "work", "work")),
        reports_dir=root / str(_get(raw, "paths", "reports", "reports")),
        require_confirmation=bool(_get(raw, "safety", "require_confirmation", True)),
        exclude_patterns=list(_get(raw, "safety", "exclude_patterns", [])),
        memory_top_levels=list(_get(raw, "safety", "memory_top_levels", [])),
        marker_prefix=str(_get(raw, "safety", "marker_prefix", "_folder_ferry")).strip("/"),
        extra_args=list(_get(raw, "advanced", "extra_args", [])),
    )

    configured_bw = str(_get(raw, "transfer", "bwlimit", "")).strip()
    cfg.bwlimit = configured_bw or bwlimit_for_mbps(cfg.upload_mbps)

    _validate(cfg)
    return cfg


def _validate(cfg: Config) -> None:
    if not cfg.source or not cfg.dest:
        raise ConfigError("[remotes] source and dest are required")
    if cfg.source == cfg.dest or cfg.source.rstrip("/") == cfg.dest.rstrip("/"):
        raise ConfigError("source and dest must be different")
    if cfg.transfers < 1 or cfg.checkers < 1:
        raise ConfigError("transfers and checkers must be >= 1")
    if cfg.max_run_minutes < 1:
        raise ConfigError("max_run_minutes must be >= 1")
    if cfg.upload_mbps < 0:
        raise ConfigError("upload_mbps must be >= 0")
    if cfg.max_attempts < 1:
        raise ConfigError("max_attempts must be >= 1")
    if cfg.local_min_free_gb < 0:
        raise ConfigError("local_min_free_gb must be >= 0")
    if cfg.daily_write_cap_gb < 0:
        raise ConfigError("daily_write_cap_gb must be >= 0")
    if "/" in cfg.inventory_root_name:
        raise ConfigError("inventory_root_name must be a folder name, not a path")
    if not cfg.marker_prefix or "/" in cfg.marker_prefix:
        raise ConfigError("marker_prefix must be a single path component")
