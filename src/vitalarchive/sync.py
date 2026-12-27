"""End-to-end sync orchestrator: Pull -> Fetch & Merge -> Rebuild -> Push."""

from __future__ import annotations

import os
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator, Protocol

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX platforms
    fcntl = None  # type: ignore[assignment]

from vitalarchive.client import GarminClient
from vitalarchive.config import AppConfig
from vitalarchive.endpoints import (
    ENDPOINT_SPECS,
    iter_date_chunks,
    iter_dates,
    normalize_response,
)
from vitalarchive.exporter import ExportResult, export_analysis
from vitalarchive.remote import RcloneRemote
from vitalarchive.vault import MonthlyVault, VaultRecord, utc_now_iso


class FetcherProtocol(Protocol):
    def fetch_range(self, endpoint: str, start_date: date, end_date: date) -> Any: ...
    def fetch_daily(self, endpoint: str, calendar_date: date) -> Any: ...
    def fetch_snapshot(self, endpoint: str, calendar_date: date) -> Any: ...
    def fetch_activities(
        self,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        page_size: int = 50,
    ) -> list[dict[str, Any]]: ...
    def download_activity_file(self, activity_id: int | str) -> bytes | None: ...


@dataclass
class SyncReport:
    start_date: date
    end_date: date
    pulled_records: int = 0
    fetched_records: int = 0
    downloaded_activity_files: int = 0
    dirty_months: set[str] = field(default_factory=set)
    sqlite_records: int = 0
    export: ExportResult | None = None
    pushed_vault: bool = False
    pushed_analysis: bool = False
    errors: list[str] = field(default_factory=list)


class SyncLockError(RuntimeError):
    """Raised when another vitalarchive sync process already holds the local lock."""


@contextmanager
def _sync_lock(data_dir: Path) -> Iterator[None]:
    data_dir.mkdir(parents=True, exist_ok=True)
    lock_path = data_dir / ".sync.lock"
    fh = lock_path.open("a+", encoding="utf-8")
    try:
        if fcntl is not None:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise SyncLockError(
                    f"Another vitalarchive sync is already running ({lock_path})."
                ) from exc
        yield
    finally:
        if fcntl is not None:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        fh.close()


def _select_days_to_fetch(
    requested_days: list[date],
    existing_days: set[str],
    refresh_cutoff: date,
) -> list[date]:
    return [
        d
        for d in requested_days
        if d >= refresh_cutoff or d.isoformat() not in existing_days
    ]


def _detect_activity_ext(blob: bytes) -> str:
    if blob[:2] == b"PK":
        return ".zip"
    if len(blob) >= 12 and blob[8:12] == b".FIT":
        return ".fit"
    return ".bin"


def _has_activity_file(act_dir: Path, activity_id: str) -> bool:
    return any((act_dir / f"{activity_id}{ext}").is_file() for ext in (".zip", ".fit", ".bin"))


def _save_activity_file_atomic(act_dir: Path, activity_id: str, blob: bytes) -> Path:
    act_dir.mkdir(parents=True, exist_ok=True)
    ext = _detect_activity_ext(blob)
    target = act_dir / f"{activity_id}{ext}"
    tmp = act_dir / f".{activity_id}{ext}.tmp.{os.getpid()}"
    try:
        tmp.write_bytes(blob)
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return target


def run_sync(
    config: AppConfig,
    *,
    days: int | None = None,
    detail_days: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    no_pull: bool = False,
    no_push: bool = False,
    download_activity_files: bool | None = None,
    verification_tag: str | None = None,
    fetcher: FetcherProtocol | None = None,
    remote: RcloneRemote | None = None,
    today_override: date | None = None,
) -> SyncReport:
    """Run Pull -> Fetch & Merge -> Offline Rebuild -> Push."""
    tz = config.sync.zoneinfo()
    today = today_override or datetime.now(tz).date()
    resolved_end = end_date or today
    lookback = days if days is not None else config.sync.default_lookback_days
    resolved_start = start_date or (resolved_end - timedelta(days=max(lookback - 1, 0)))

    report = SyncReport(start_date=resolved_start, end_date=resolved_end)
    vault = MonthlyVault(config.storage.vault_dir)
    remote_client = remote or RcloneRemote(config.remote)
    want_act_files = (
        config.storage.download_activity_files
        if download_activity_files is None
        else download_activity_files
    )

    with _sync_lock(config.storage.data_dir):
        return _run_sync_locked(
            config,
            report=report,
            vault=vault,
            remote_client=remote_client,
            today=today,
            resolved_start=resolved_start,
            resolved_end=resolved_end,
            detail_days=detail_days,
            no_pull=no_pull,
            no_push=no_push,
            want_act_files=want_act_files,
            verification_tag=verification_tag,
            fetcher=fetcher,
        )


def _run_sync_locked(
    config: AppConfig,
    *,
    report: SyncReport,
    vault: MonthlyVault,
    remote_client: RcloneRemote,
    today: date,
    resolved_start: date,
    resolved_end: date,
    detail_days: int | None,
    no_pull: bool,
    no_push: bool,
    want_act_files: bool,
    verification_tag: str | None,
    fetcher: FetcherProtocol | None,
) -> SyncReport:
    # 1. Pull & deterministic merge from encrypted remote vault (F3).
    if config.remote.enabled and not no_pull and config.remote.vault_remote:
        staging = config.storage.staging_pull_dir
        if remote_client.pull_vault(staging):
            pulled, pulled_months = vault.merge_from_dir(staging)
            report.pulled_records = pulled
            report.dirty_months.update(pulled_months)
        if want_act_files:
            remote_client.pull_activity_files(config.storage.activity_files_dir)

    # 2. Fetch missing dates + recent refresh window from Garmin Personal API.
    existing_by_ep = vault.existing_days_by_endpoint()
    refresh_cutoff = today - timedelta(days=max(config.sync.refresh_recent_days - 1, 0))
    all_days = iter_dates(resolved_start, resolved_end)
    detail_start = (
        max(resolved_start, resolved_end - timedelta(days=max(detail_days - 1, 0)))
        if detail_days is not None
        else resolved_start
    )
    detail_days_list = iter_dates(detail_start, resolved_end)

    owns_client = fetcher is None
    active_fetcher: FetcherProtocol = (
        fetcher if fetcher is not None else GarminClient(config.garmin)
    )
    fetched_at = utc_now_iso()

    try:
        for ep_name in config.sync.endpoints:
            spec = ENDPOINT_SPECS.get(ep_name)
            if spec is None:
                report.errors.append(f"Unknown endpoint in config: {ep_name}")
                continue

            batch_records: list[VaultRecord] = []

            if spec.kind == "activities":
                try:
                    raw_acts = active_fetcher.fetch_activities(
                        start_date=resolved_start,
                        end_date=resolved_end,
                    )
                except Exception as exc:
                    report.errors.append(f"activities [{resolved_start}..{resolved_end}]: {exc}")
                    continue
                for day_s, rkey, payload in normalize_response(ep_name, raw_acts):
                    batch_records.append(
                        VaultRecord(
                            endpoint=ep_name,
                            record_key=rkey,
                            day=day_s,
                            fetched_at=fetched_at,
                            payload=payload,
                        )
                    )
            elif spec.kind == "snapshot":
                snap_day = resolved_end.isoformat()
                try:
                    raw = active_fetcher.fetch_snapshot(ep_name, resolved_end)
                except Exception as exc:
                    report.errors.append(f"{ep_name} [{snap_day}]: {exc}")
                    continue
                for norm_day, rkey, payload in normalize_response(
                    ep_name, raw, requested_day=snap_day
                ):
                    batch_records.append(
                        VaultRecord(
                            endpoint=ep_name,
                            record_key=rkey,
                            day=norm_day,
                            fetched_at=fetched_at,
                            payload=payload,
                        )
                    )
            elif spec.kind == "range":
                existing = existing_by_ep.get(ep_name, set())
                needed_days = _select_days_to_fetch(all_days, existing, refresh_cutoff)
                if not needed_days:
                    continue
                for c_start, c_end in iter_date_chunks(needed_days[0], needed_days[-1], spec.max_days):
                    try:
                        raw = active_fetcher.fetch_range(ep_name, c_start, c_end)
                    except Exception as exc:
                        report.errors.append(f"{ep_name} [{c_start}..{c_end}]: {exc}")
                        continue
                    for day_s, rkey, payload in normalize_response(ep_name, raw):
                        batch_records.append(
                            VaultRecord(
                                endpoint=ep_name,
                                record_key=rkey,
                                day=day_s,
                                fetched_at=fetched_at,
                                payload=payload,
                            )
                        )
            else:
                existing = existing_by_ep.get(ep_name, set())
                needed_days = _select_days_to_fetch(detail_days_list, existing, refresh_cutoff)
                if not needed_days:
                    continue
                for day_obj in needed_days:
                    day_s = day_obj.isoformat()
                    try:
                        raw = active_fetcher.fetch_daily(ep_name, day_obj)
                    except Exception as exc:
                        report.errors.append(f"{ep_name} [{day_s}]: {exc}")
                        continue
                    for norm_day, rkey, payload in normalize_response(
                        ep_name, raw, requested_day=day_s
                    ):
                        batch_records.append(
                            VaultRecord(
                                endpoint=ep_name,
                                record_key=rkey,
                                day=norm_day,
                                fetched_at=fetched_at,
                                payload=payload,
                            )
                        )
                    if len(batch_records) >= 14:
                        changed, dirty = vault.upsert_records(batch_records)
                        report.fetched_records += changed
                        report.dirty_months.update(dirty)
                        batch_records.clear()

            if batch_records:
                changed, dirty = vault.upsert_records(batch_records)
                report.fetched_records += changed
                report.dirty_months.update(dirty)

        # 2b. Optionally archive original activity FIT/ZIP binaries strictly inside encrypted vault.
        if want_act_files:
            act_dir = config.storage.activity_files_dir
            all_act_ids = sorted(
                {
                    rec.record_key
                    for rec in vault.iter_all_records()
                    if rec.endpoint == "activities" and not rec.payload.get("isManualActivity")
                }
            )
            for aid in all_act_ids:
                if _has_activity_file(act_dir, aid):
                    continue
                try:
                    blob = active_fetcher.download_activity_file(aid)
                except Exception as exc:
                    report.errors.append(f"activity_file [{aid}]: {exc}")
                    continue
                if blob:
                    _save_activity_file_atomic(act_dir, aid, blob)
                    report.downloaded_activity_files += 1
    finally:
        if owns_client and isinstance(active_fetcher, GarminClient):
            active_fetcher.close()

    # 3. Rebuild local SQLite (optional) and sanitized plaintext analysis exports offline.
    if config.storage.build_local_sqlite:
        report.sqlite_records = vault.rebuild_sqlite(config.storage.sqlite_path)

    report.export = export_analysis(
        vault,
        config.storage.analysis_dir,
        display_timezone=config.sync.display_timezone,
        reference_today=today,
        verification_tag=verification_tag,
        activity_files_dir=config.storage.activity_files_dir,
    )

    # 4. Push encrypted vault shards (+ encrypted activity files) and sanitized analysis exports.
    if config.remote.enabled and not no_push:
        if config.remote.vault_remote:
            report.pushed_vault = remote_client.push_vault(config.storage.vault_dir)
        if config.remote.analysis_remote:
            report.pushed_analysis = remote_client.push_analysis(config.storage.analysis_dir)

    return report
