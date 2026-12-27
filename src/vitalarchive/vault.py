"""Monthly-sharded lossless raw vault (F1, F3) and offline local SQLite rebuild."""

from __future__ import annotations

import gzip
import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from vitalarchive.endpoints import is_empty_payload

SCHEMA_VERSION = 1


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class VaultRecord:
    endpoint: str
    record_key: str
    day: str
    fetched_at: str
    payload: dict[str, Any]
    schema_version: int = SCHEMA_VERSION

    @property
    def month(self) -> str:
        return self.day[:7]

    @property
    def identity(self) -> tuple[str, str]:
        return (self.endpoint, self.record_key)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "endpoint": self.endpoint,
            "record_key": self.record_key,
            "day": self.day,
            "fetched_at": self.fetched_at,
            "payload": self.payload,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VaultRecord:
        return cls(
            endpoint=str(data["endpoint"]),
            record_key=str(data["record_key"]),
            day=str(data["day"])[:10],
            fetched_at=str(data["fetched_at"]),
            payload=dict(data["payload"]),
            schema_version=int(data.get("schema_version", SCHEMA_VERSION)),
        )


def _merge_record(existing: VaultRecord | None, incoming: VaultRecord) -> VaultRecord | None:
    """Deterministic CRDT-like merge: never overwrite valid data with empty skeleton."""
    if is_empty_payload(incoming.endpoint, incoming.payload):
        return existing
    if existing is None:
        return incoming
    if incoming.fetched_at > existing.fetched_at:
        return incoming
    if incoming.fetched_at < existing.fetched_at:
        return existing
    # Tie-breaker: keep payload with canonical JSON comparison for determinism.
    inc_s = json.dumps(incoming.payload, sort_keys=True, ensure_ascii=False)
    ext_s = json.dumps(existing.payload, sort_keys=True, ensure_ascii=False)
    return incoming if inc_s >= ext_s else existing


class VaultIntegrityError(RuntimeError):
    """Raised when a write would silently drop existing archived records."""


class MonthlyVault:
    """Stores complete raw API responses in deterministic monthly YYYY-MM.jsonl.gz shards."""

    def __init__(self, vault_dir: Path) -> None:
        self.vault_dir = vault_dir

    def shard_path(self, month: str) -> Path:
        return self.vault_dir / f"{month}.jsonl.gz"

    def list_months(self) -> list[str]:
        if not self.vault_dir.is_dir():
            return []
        months = []
        for path in sorted(self.vault_dir.glob("*.jsonl.gz")):
            stem = path.name.removesuffix(".jsonl.gz")
            if len(stem) == 7 and stem[4] == "-":
                months.append(stem)
        return months

    def load_month(self, month: str) -> dict[tuple[str, str], VaultRecord]:
        return load_shard_file(self.shard_path(month))

    def save_month(
        self,
        month: str,
        records: dict[tuple[str, str], VaultRecord],
        *,
        allow_shrink: bool = False,
    ) -> Path:
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        target = self.shard_path(month)
        if target.is_file() and not allow_shrink:
            existing = load_shard_file(target)
            missing = set(existing.keys()) - set(records.keys())
            if missing:
                sample = sorted(missing)[:3]
                raise VaultIntegrityError(
                    f"Refusing to shrink shard {month}: {len(missing)} existing record(s) "
                    f"would be dropped (sample: {sample})"
                )
        tmp = self.vault_dir / f".{month}.jsonl.gz.tmp.{os.getpid()}"
        ordered = sorted(
            records.values(),
            key=lambda r: (r.day, r.endpoint, r.record_key),
        )
        try:
            with tmp.open("wb") as raw_fh:
                # mtime=0 ensures identical records produce byte-identical gzip output.
                with gzip.GzipFile(filename="", mode="wb", fileobj=raw_fh, mtime=0) as gz:
                    for rec in ordered:
                        line = (
                            json.dumps(
                                rec.to_dict(),
                                ensure_ascii=False,
                                sort_keys=True,
                                separators=(",", ":"),
                            )
                            + "\n"
                        )
                        gz.write(line.encode("utf-8"))
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
        return target

    def upsert_records(self, incoming: Iterable[VaultRecord]) -> tuple[int, set[str]]:
        """Merge incoming records into monthly shards. Returns (changed_count, dirty_months)."""
        by_month: dict[str, list[VaultRecord]] = {}
        for rec in incoming:
            if is_empty_payload(rec.endpoint, rec.payload):
                continue
            by_month.setdefault(rec.month, []).append(rec)

        changed_total = 0
        dirty_months: set[str] = set()

        for month, batch in sorted(by_month.items()):
            current = self.load_month(month)
            month_changed = False
            for rec in batch:
                prev = current.get(rec.identity)
                merged = _merge_record(prev, rec)
                if merged is not None and merged != prev:
                    current[rec.identity] = merged
                    month_changed = True
                    changed_total += 1
            if month_changed:
                self.save_month(month, current)
                dirty_months.add(month)

        return changed_total, dirty_months

    def merge_from_dir(self, source_dir: Path) -> tuple[int, set[str]]:
        """Merge all monthly shards from a staging directory into this vault."""
        if not source_dir.is_dir():
            return 0, set()
        incoming: list[VaultRecord] = []
        for path in sorted(source_dir.glob("*.jsonl.gz")):
            incoming.extend(load_shard_file(path).values())
        return self.upsert_records(incoming)

    def iter_all_records(self) -> list[VaultRecord]:
        out: list[VaultRecord] = []
        for month in self.list_months():
            records = self.load_month(month)
            out.extend(
                sorted(records.values(), key=lambda r: (r.day, r.endpoint, r.record_key))
            )
        return out

    def existing_days_by_endpoint(self) -> dict[str, set[str]]:
        coverage: dict[str, set[str]] = {}
        for rec in self.iter_all_records():
            coverage.setdefault(rec.endpoint, set()).add(rec.day)
        return coverage

    def rebuild_sqlite(self, sqlite_path: Path) -> int:
        """Atomically rebuild a local SQLite query database from raw vault shards."""
        sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = sqlite_path.parent / f".{sqlite_path.name}.tmp.{os.getpid()}"
        records = self.iter_all_records()
        try:
            conn = sqlite3.connect(tmp)
            try:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute(
                    """
                    CREATE TABLE raw_records (
                        endpoint TEXT NOT NULL,
                        record_key TEXT NOT NULL,
                        day TEXT NOT NULL,
                        fetched_at TEXT NOT NULL,
                        schema_version INTEGER NOT NULL,
                        payload_json TEXT NOT NULL,
                        PRIMARY KEY (endpoint, record_key)
                    )
                    """
                )
                conn.execute("CREATE INDEX idx_raw_records_day ON raw_records(day)")
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO raw_records
                    (endpoint, record_key, day, fetched_at, schema_version, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            r.endpoint,
                            r.record_key,
                            r.day,
                            r.fetched_at,
                            r.schema_version,
                            json.dumps(r.payload, ensure_ascii=False, sort_keys=True),
                        )
                        for r in records
                    ],
                )
                conn.commit()
                # Switch back to DELETE journal before atomic swap so no orphan -wal/-shm remain.
                conn.execute("PRAGMA journal_mode=DELETE;")
            finally:
                conn.close()
            os.replace(tmp, sqlite_path)
            for suffix in ("-wal", "-shm"):
                stale = Path(f"{sqlite_path}{suffix}")
                if stale.exists():
                    stale.unlink(missing_ok=True)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
        return len(records)


def load_shard_file(path: Path) -> dict[tuple[str, str], VaultRecord]:
    if not path.is_file():
        return {}
    records: dict[tuple[str, str], VaultRecord] = {}
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            rec = VaultRecord.from_dict(json.loads(line))
            merged = _merge_record(records.get(rec.identity), rec)
            if merged is not None:
                records[rec.identity] = merged
    return records
