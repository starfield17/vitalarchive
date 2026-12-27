"""Tests for monthly-sharded vault, empty-skeleton protection (F2), and multi-device merge (F3)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from vitalarchive.endpoints import is_empty_payload, normalize_response
from vitalarchive.vault import MonthlyVault, VaultIntegrityError, VaultRecord


def test_empty_skeleton_rejected_and_never_overwrites(tmp_path: Path) -> None:
    vault = MonthlyVault(tmp_path / "vault")
    valid = VaultRecord(
        endpoint="sleep",
        record_key="2025-03-10:1001",
        day="2025-03-10",
        fetched_at="2025-03-11T01:00:00Z",
        payload={
            "id": 1001,
            "calendarDate": "2025-03-10",
            "sleepTimeSeconds": 27000,
            "deepSleepSeconds": 5400,
        },
    )
    changed, dirty = vault.upsert_records([valid])
    assert changed == 1
    assert dirty == {"2025-03"}

    # Simulated HTTP 200 all-null skeleton returned by Garmin on empty dates.
    skeleton = {
        "id": None,
        "calendarDate": None,
        "sleepTimeSeconds": None,
        "deepSleepSeconds": None,
        "lightSleepSeconds": None,
        "remSleepSeconds": None,
    }
    assert is_empty_payload("sleep", skeleton) is True
    assert normalize_response("sleep", skeleton, requested_day="2025-03-10") == []

    # Even if forced directly as a VaultRecord with a newer timestamp, merge refuses it.
    bad_rec = VaultRecord(
        endpoint="sleep",
        record_key="2025-03-10:1001",
        day="2025-03-10",
        fetched_at="2025-03-12T01:00:00Z",
        payload=skeleton,
    )
    changed2, dirty2 = vault.upsert_records([bad_rec])
    assert changed2 == 0
    assert dirty2 == set()

    loaded = vault.load_month("2025-03")
    assert loaded[("sleep", "2025-03-10:1001")].payload["sleepTimeSeconds"] == 27000


def test_hrv_summaries_normalization_and_empty_filter() -> None:
    raw = {
        "hrvSummaries": [
            {"calendarDate": "2025-04-15", "lastNightAvg": 55, "status": "BALANCED"},
            {"calendarDate": "2025-04-16", "lastNightAvg": None, "weeklyAvg": None, "lastNight5MinHigh": None},
        ]
    }
    recs = normalize_response("hrv_summaries", raw)
    assert len(recs) == 1
    assert recs[0][0] == "2025-04-15"
    assert recs[0][1] == "2025-04-15"
    assert recs[0][2]["lastNightAvg"] == 55


def test_optional_wellness_endpoints_empty_guards_and_normalization() -> None:
    assert normalize_response("weight_measurements", {"dailyWeightSummaries": []}) == []
    assert normalize_response("weight_goals", {"userGoals": []}) == []
    assert normalize_response("hydration", []) == []
    assert (
        normalize_response(
            "food_logs",
            {"mealDate": "2025-07-01", "mealDetails": [], "loggedFoodsWithServingSizes": []},
            requested_day="2025-07-01",
        )
        == []
    )

    w = normalize_response(
        "weight_measurements",
        {"dailyWeightSummaries": [{"summaryDate": "2025-07-01", "latestWeight": {"weight": 70000}}]},
    )
    assert len(w) == 1 and w[0][0] == "2025-07-01"

    h = normalize_response(
        "hydration",
        [{"calendarDate": "2025-07-01", "valueInML": 1800.0}],
    )
    assert len(h) == 1 and h[0][0] == "2025-07-01"

    f = normalize_response(
        "food_logs",
        {"mealDate": "2025-07-01", "mealDetails": [{"meal": "lunch"}], "loggedFoodsWithServingSizes": []},
    )
    assert len(f) == 1 and f[0][0] == "2025-07-01"


def test_vault_monotonicity_guard_refuses_dropping_records(tmp_path: Path) -> None:
    vault = MonthlyVault(tmp_path / "vault")
    rec_a = VaultRecord(
        endpoint="steps",
        record_key="2025-08-01",
        day="2025-08-01",
        fetched_at="2025-08-02T00:00:00Z",
        payload={"calendarDate": "2025-08-01", "totalSteps": 5000},
    )
    rec_b = VaultRecord(
        endpoint="steps",
        record_key="2025-08-02",
        day="2025-08-02",
        fetched_at="2025-08-03T00:00:00Z",
        payload={"calendarDate": "2025-08-02", "totalSteps": 6000},
    )
    vault.upsert_records([rec_a, rec_b])

    # Attempting to overwrite the month shard with rec_b missing must fail loudly.
    with pytest.raises(VaultIntegrityError):
        vault.save_month("2025-08", {rec_a.identity: rec_a})

    # Original shard on disk must remain completely intact.
    assert len(vault.load_month("2025-08")) == 2


def test_multi_device_merge_converges_without_history_loss(tmp_path: Path) -> None:
    device_a = MonthlyVault(tmp_path / "machine_a" / "vault")
    device_b = MonthlyVault(tmp_path / "machine_b" / "vault")

    # Machine A holds historical month 2025-01 and an earlier snapshot of 2025-02-01.
    device_a.upsert_records(
        [
            VaultRecord(
                endpoint="steps",
                record_key="2025-01-15",
                day="2025-01-15",
                fetched_at="2025-01-16T00:00:00Z",
                payload={"calendarDate": "2025-01-15", "totalSteps": 8200},
            ),
            VaultRecord(
                endpoint="steps",
                record_key="2025-02-01",
                day="2025-02-01",
                fetched_at="2025-02-01T12:00:00Z",
                payload={"calendarDate": "2025-02-01", "totalSteps": 3100},
            ),
        ]
    )

    # Machine B has no 2025-01 history, a newer 2025-02-01, and a brand-new 2025-02-02.
    device_b.upsert_records(
        [
            VaultRecord(
                endpoint="steps",
                record_key="2025-02-01",
                day="2025-02-01",
                fetched_at="2025-02-02T01:00:00Z",
                payload={"calendarDate": "2025-02-01", "totalSteps": 9400},
            ),
            VaultRecord(
                endpoint="steps",
                record_key="2025-02-02",
                day="2025-02-02",
                fetched_at="2025-02-02T10:00:00Z",
                payload={"calendarDate": "2025-02-02", "totalSteps": 6100},
            ),
        ]
    )

    # Device B pulls Device A's shards and merges before publishing.
    device_b.merge_from_dir(device_a.vault_dir)

    assert device_b.list_months() == ["2025-01", "2025-02"]
    jan = device_b.load_month("2025-01")
    feb = device_b.load_month("2025-02")
    assert jan[("steps", "2025-01-15")].payload["totalSteps"] == 8200
    assert feb[("steps", "2025-02-01")].payload["totalSteps"] == 9400
    assert feb[("steps", "2025-02-02")].payload["totalSteps"] == 6100


def test_deterministic_gzip_and_sqlite_rebuild(tmp_path: Path) -> None:
    v1 = MonthlyVault(tmp_path / "v1")
    v2 = MonthlyVault(tmp_path / "v2")
    recs = [
        VaultRecord(
            endpoint="stress",
            record_key="2025-04-02",
            day="2025-04-02",
            fetched_at="2025-04-03T00:00:00Z",
            payload={"calendarDate": "2025-04-02", "values": {"overallStressLevel": 29}},
        ),
        VaultRecord(
            endpoint="stress",
            record_key="2025-04-01",
            day="2025-04-01",
            fetched_at="2025-04-02T00:00:00Z",
            payload={"calendarDate": "2025-04-01", "values": {"overallStressLevel": 34}},
        ),
    ]
    v1.upsert_records(recs)
    v2.upsert_records(list(reversed(recs)))

    assert v1.shard_path("2025-04").read_bytes() == v2.shard_path("2025-04").read_bytes()

    db_path = tmp_path / "local.sqlite"
    count = v1.rebuild_sqlite(db_path)
    assert count == 2
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM raw_records").fetchone()[0] == 2
    finally:
        conn.close()
