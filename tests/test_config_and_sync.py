"""Tests for configuration precedence and end-to-end sync orchestration."""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from vitalarchive.config import RemoteConfig, load_config
from vitalarchive.remote import RcloneRemote
from vitalarchive.sync import run_sync
from vitalarchive.vault import MonthlyVault


class FakeFetcher:
    def __init__(self) -> None:
        self.range_calls: list[tuple[str, date, date]] = []
        self.daily_calls: list[tuple[str, date]] = []
        self.snapshot_calls: list[tuple[str, date]] = []
        self.activity_downloads: list[str] = []

    def fetch_range(self, endpoint: str, start_date: date, end_date: date) -> Any:
        self.range_calls.append((endpoint, start_date, end_date))
        if endpoint == "steps":
            return [{"calendarDate": start_date.isoformat(), "totalSteps": 5100}]
        return []

    def fetch_daily(self, endpoint: str, calendar_date: date) -> Any:
        self.daily_calls.append((endpoint, calendar_date))
        if endpoint == "heart_rate":
            return {
                "calendarDate": calendar_date.isoformat(),
                "restingHeartRate": 57,
                "heartRateValues": [[1746115200000, 62]],
            }
        return None

    def fetch_snapshot(self, endpoint: str, calendar_date: date) -> Any:
        self.snapshot_calls.append((endpoint, calendar_date))
        if endpoint == "fitness_age":
            return {"fitnessAge": 21.5, "achievableFitnessAge": 19.0}
        return []

    def fetch_activities(
        self,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        page_size: int = 50,
    ) -> list[dict[str, Any]]:
        return [
            {
                "activityId": 777,
                "startTimeLocal": "2025-06-04 08:00:00",
                "startTimeGMT": "2025-06-04 00:00:00",
                "activityType": {"typeKey": "running"},
                "duration": 1200.0,
                "distance": 3000.0,
                "isManualActivity": False,
            }
        ]

    def download_activity_file(self, activity_id: int | str) -> bytes | None:
        self.activity_downloads.append(str(activity_id))
        return b"PK\x03\x04fakezippayload"


def test_config_xdg_and_env_precedence(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "xdg_cfg"
    data_dir = tmp_path / "xdg_data"
    cfg_file = cfg_dir / "vitalarchive" / "config.toml"
    cfg_file.parent.mkdir(parents=True)
    cfg_file.write_text(
        '[sync]\ndisplay_timezone = "America/New_York"\n[remote]\nvault_remote = "r1:"\n',
        encoding="utf-8",
    )

    env = {
        "XDG_CONFIG_HOME": str(cfg_dir),
        "XDG_DATA_HOME": str(data_dir),
        "VITALARCHIVE_TIMEZONE": "UTC",
    }
    cfg = load_config(env=env)
    assert cfg.config_path == cfg_file
    assert cfg.storage.data_dir == data_dir / "vitalarchive"
    assert cfg.sync.display_timezone == "UTC"
    assert cfg.remote.vault_remote == "r1:"


def test_run_sync_skips_cached_old_days_and_refreshes_recent(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        f'[storage]\ndata_dir = "{(tmp_path / "data").as_posix()}"\n'
        '[sync]\ndefault_lookback_days = 5\nrefresh_recent_days = 2\n'
        'endpoints = ["steps", "heart_rate"]\n'
        '[remote]\nenabled = false\n',
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    fetcher = FakeFetcher()

    # First run fetches all 5 days (2025-06-01 .. 2025-06-05).
    r1 = run_sync(cfg, fetcher=fetcher, today_override=date(2025, 6, 5))
    assert len(fetcher.daily_calls) == 5
    assert r1.export is not None
    assert r1.export.daily_rows == 5

    # Second run only re-fetches recent 2 days (2025-06-04, 2025-06-05) for heart_rate.
    fetcher.daily_calls.clear()
    run_sync(cfg, fetcher=fetcher, today_override=date(2025, 6, 5))
    assert [d for _, d in fetcher.daily_calls] == [date(2025, 6, 4), date(2025, 6, 5)]

    vault = MonthlyVault(cfg.storage.vault_dir)
    assert len(vault.existing_days_by_endpoint()["heart_rate"]) == 5


def test_detail_days_limits_daily_endpoints_during_backfill(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        f'[storage]\ndata_dir = "{(tmp_path / "data").as_posix()}"\n'
        '[sync]\nrefresh_recent_days = 1\n'
        'endpoints = ["steps", "hrv_summaries", "heart_rate"]\n'
        '[remote]\nenabled = false\n',
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    fetcher = FakeFetcher()
    run_sync(
        cfg,
        start_date=date(2025, 1, 1),
        end_date=date(2025, 6, 5),
        detail_days=3,
        fetcher=fetcher,
        today_override=date(2025, 6, 5),
    )
    # Daily intraday endpoint only fetches the last 3 days, while range endpoints span full history.
    assert [d for _, d in fetcher.daily_calls] == [
        date(2025, 6, 3),
        date(2025, 6, 4),
        date(2025, 6, 5),
    ]
    assert any(ep == "hrv_summaries" and s == date(2025, 1, 1) for ep, s, _ in fetcher.range_calls)


def test_activity_binary_download_is_idempotent_and_vault_only(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        f'[storage]\ndata_dir = "{(tmp_path / "data").as_posix()}"\n'
        "download_activity_files = true\n"
        '[sync]\ndefault_lookback_days = 5\n'
        'endpoints = ["activities", "fitness_age"]\n'
        "[remote]\nenabled = false\n",
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    fetcher = FakeFetcher()

    r1 = run_sync(cfg, fetcher=fetcher, today_override=date(2025, 6, 5))
    assert r1.downloaded_activity_files == 1
    saved = cfg.storage.activity_files_dir / "777.zip"
    assert saved.is_file()
    # Original binaries must never appear in plaintext analysis directory.
    assert not any(p.suffix in {".zip", ".fit"} for p in cfg.storage.analysis_dir.rglob("*"))

    # Second run skips already-archived activity binary.
    fetcher.activity_downloads.clear()
    r2 = run_sync(cfg, fetcher=fetcher, today_override=date(2025, 6, 5))
    assert r2.downloaded_activity_files == 0
    assert fetcher.activity_downloads == []


def test_rclone_push_vault_archives_overwritten_shard_to_backup_dir(tmp_path: Path) -> None:
    if not shutil.which("rclone"):
        pytest.skip("rclone not installed")

    local_vault = tmp_path / "local_vault"
    remote_current = tmp_path / "remote" / "current"
    remote_revisions = tmp_path / "remote" / "revisions"
    local_vault.mkdir()
    remote_current.mkdir(parents=True)

    shard = local_vault / "2025-09.jsonl.gz"
    shard.write_bytes(b"version-1-bytes")

    rc = RcloneRemote(
        RemoteConfig(
            enabled=True,
            vault_remote=str(remote_current),
            vault_backup_remote=str(remote_revisions),
        )
    )
    assert rc.push_vault(local_vault) is True
    assert (remote_current / "2025-09.jsonl.gz").read_bytes() == b"version-1-bytes"
    assert not remote_revisions.exists()

    # Updating the shard moves the previous version into a UTC-timestamped revision folder.
    shard.write_bytes(b"version-2-updated-bytes")
    assert rc.push_vault(local_vault) is True
    assert (remote_current / "2025-09.jsonl.gz").read_bytes() == b"version-2-updated-bytes"
    archived = list(remote_revisions.rglob("2025-09.jsonl.gz"))
    assert len(archived) == 1
    assert archived[0].read_bytes() == b"version-1-bytes"

