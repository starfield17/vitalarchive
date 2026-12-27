"""Configuration resolution with OS-native defaults and zero hardcoded user paths."""

from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

APP_NAME = "vitalarchive"

DEFAULT_ENDPOINTS: tuple[str, ...] = (
    "daily_summaries",
    "sleep",
    "hrv_summaries",
    "stress",
    "body_battery",
    "steps",
    "vo2_max",
    "wellness_activities",
    "weight_measurements",
    "hydration",
    "activities",
    "heart_rate",
    "hrv",
    "spo2",
    "fitness_age",
    "heart_rate_zones",
)


def default_config_dir(env: dict[str, str] | None = None) -> Path:
    """Return the OS-appropriate user configuration directory."""
    e = env if env is not None else os.environ
    xdg = e.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser() / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path.home() / ".config" / APP_NAME


def default_data_dir(env: dict[str, str] | None = None) -> Path:
    """Return the OS-appropriate user data directory."""
    e = env if env is not None else os.environ
    xdg = e.get("XDG_DATA_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser() / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path.home() / ".local" / "share" / APP_NAME


def default_config_path(env: dict[str, str] | None = None) -> Path:
    e = env if env is not None else os.environ
    override = e.get("VITALARCHIVE_CONFIG", "").strip()
    if override:
        return expand_path(override)
    return default_config_dir(e) / "config.toml"


def expand_path(raw: str | Path) -> Path:
    return Path(os.path.expandvars(str(raw))).expanduser()


@dataclass(frozen=True)
class GarminConfig:
    api_key_file: Path | None = None
    bearer_token_cache_file: Path | None = None
    timeout_seconds: float = 30.0


@dataclass(frozen=True)
class StorageConfig:
    data_dir: Path = field(default_factory=default_data_dir)
    build_local_sqlite: bool = True
    download_activity_files: bool = False

    @property
    def vault_dir(self) -> Path:
        return self.data_dir / "vault"

    @property
    def activity_files_dir(self) -> Path:
        return self.vault_dir / "activity_files"

    @property
    def analysis_dir(self) -> Path:
        return self.data_dir / "analysis"

    @property
    def staging_pull_dir(self) -> Path:
        return self.data_dir / "remote_pull"

    @property
    def sqlite_path(self) -> Path:
        return self.data_dir / "vitalarchive.sqlite"

    @property
    def state_path(self) -> Path:
        return self.data_dir / "sync_state.json"


@dataclass(frozen=True)
class SyncConfig:
    default_lookback_days: int = 7
    refresh_recent_days: int = 3
    display_timezone: str = "UTC"
    endpoints: tuple[str, ...] = DEFAULT_ENDPOINTS

    def zoneinfo(self) -> ZoneInfo:
        return ZoneInfo(self.display_timezone)


@dataclass(frozen=True)
class RemoteConfig:
    enabled: bool = True
    vault_remote: str = ""
    vault_backup_remote: str = ""
    analysis_remote: str = ""
    rclone_bin: str = "rclone"


@dataclass(frozen=True)
class AppConfig:
    config_path: Path
    garmin: GarminConfig = field(default_factory=GarminConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    sync: SyncConfig = field(default_factory=SyncConfig)
    remote: RemoteConfig = field(default_factory=RemoteConfig)


def _opt_path(value: Any) -> Path | None:
    if value is None:
        return None
    text = str(value).strip()
    return expand_path(text) if text else None


def load_config(
    config_path: Path | str | None = None,
    *,
    env: dict[str, str] | None = None,
) -> AppConfig:
    """Load configuration with precedence: env vars > config.toml > OS defaults."""
    e = env if env is not None else dict(os.environ)
    resolved_path = expand_path(config_path) if config_path else default_config_path(e)

    raw: dict[str, Any] = {}
    if resolved_path.is_file():
        with resolved_path.open("rb") as fh:
            raw = tomllib.load(fh)

    g_raw = raw.get("garmin", {}) or {}
    s_raw = raw.get("storage", {}) or {}
    y_raw = raw.get("sync", {}) or {}
    r_raw = raw.get("remote", {}) or {}

    api_key_file = _opt_path(e.get("VITALARCHIVE_API_KEY_FILE") or g_raw.get("api_key_file"))
    bearer_cache = _opt_path(
        e.get("VITALARCHIVE_BEARER_TOKEN_CACHE_FILE") or g_raw.get("bearer_token_cache_file")
    )
    timeout = float(g_raw.get("timeout_seconds", 30.0))

    data_dir_override = e.get("VITALARCHIVE_DATA_DIR") or s_raw.get("data_dir")
    data_dir = expand_path(data_dir_override) if data_dir_override else default_data_dir(e)
    build_local_sqlite = bool(s_raw.get("build_local_sqlite", True))
    download_activity_files = bool(s_raw.get("download_activity_files", False))
    if "VITALARCHIVE_DOWNLOAD_ACTIVITY_FILES" in e:
        download_activity_files = e["VITALARCHIVE_DOWNLOAD_ACTIVITY_FILES"].strip().lower() in (
            "1",
            "true",
            "yes",
        )

    display_tz = str(e.get("VITALARCHIVE_TIMEZONE") or y_raw.get("display_timezone") or "UTC")
    # Validate IANA timezone early.
    ZoneInfo(display_tz)

    endpoints_raw = y_raw.get("endpoints", DEFAULT_ENDPOINTS)
    endpoints = tuple(str(ep) for ep in endpoints_raw)

    vault_remote = str(e.get("VITALARCHIVE_VAULT_REMOTE") or r_raw.get("vault_remote") or "").strip()
    vault_backup_remote = str(
        e.get("VITALARCHIVE_VAULT_BACKUP_REMOTE") or r_raw.get("vault_backup_remote") or ""
    ).strip()
    analysis_remote = str(
        e.get("VITALARCHIVE_ANALYSIS_REMOTE") or r_raw.get("analysis_remote") or ""
    ).strip()
    rclone_bin = str(e.get("VITALARCHIVE_RCLONE_BIN") or r_raw.get("rclone_bin") or "rclone").strip()
    remote_enabled = bool(r_raw.get("enabled", bool(vault_remote or analysis_remote)))
    if "VITALARCHIVE_REMOTE_ENABLED" in e:
        remote_enabled = e["VITALARCHIVE_REMOTE_ENABLED"].strip().lower() in ("1", "true", "yes")

    return AppConfig(
        config_path=resolved_path,
        garmin=GarminConfig(
            api_key_file=api_key_file,
            bearer_token_cache_file=bearer_cache,
            timeout_seconds=timeout,
        ),
        storage=StorageConfig(
            data_dir=data_dir,
            build_local_sqlite=build_local_sqlite,
            download_activity_files=download_activity_files,
        ),
        sync=SyncConfig(
            default_lookback_days=int(y_raw.get("default_lookback_days", 7)),
            refresh_recent_days=int(y_raw.get("refresh_recent_days", 3)),
            display_timezone=display_tz,
            endpoints=endpoints,
        ),
        remote=RemoteConfig(
            enabled=remote_enabled,
            vault_remote=vault_remote,
            vault_backup_remote=vault_backup_remote,
            analysis_remote=analysis_remote,
            rclone_bin=rclone_bin,
        ),
    )


def render_default_config_toml() -> str:
    """Return a clean template config file with zero hardcoded personal paths."""
    return (
        "# Local vitalarchive configuration (keep outside git repositories).\n\n"
        "[garmin]\n"
        'api_key_file = ""\n'
        'bearer_token_cache_file = ""\n'
        "timeout_seconds = 30.0\n\n"
        "[storage]\n"
        'data_dir = ""\n'
        "build_local_sqlite = true\n"
        "download_activity_files = false\n\n"
        "[sync]\n"
        "default_lookback_days = 7\n"
        "refresh_recent_days = 3\n"
        'display_timezone = "UTC"\n'
        "endpoints = [\n"
        '    "daily_summaries",\n'
        '    "sleep",\n'
        '    "hrv_summaries",\n'
        '    "stress",\n'
        '    "body_battery",\n'
        '    "steps",\n'
        '    "vo2_max",\n'
        '    "wellness_activities",\n'
        '    "weight_measurements",\n'
        '    "hydration",\n'
        '    "activities",\n'
        '    "heart_rate",\n'
        '    "hrv",\n'
        '    "spo2",\n'
        '    "fitness_age",\n'
        '    "heart_rate_zones",\n'
        "]\n\n"
        "[remote]\n"
        "enabled = true\n"
        'vault_remote = "gdrive-vault:current"\n'
        'vault_backup_remote = "gdrive-vault:revisions"\n'
        'analysis_remote = "gdrive:Garmin/analysis"\n'
        'rclone_bin = "rclone"\n'
    )
