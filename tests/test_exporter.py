"""Tests for offline allowlist exporter: timezone math (F4) and privacy boundary (F5)."""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

from vitalarchive.exporter import export_analysis
from vitalarchive.vault import MonthlyVault, VaultRecord


def test_exporter_enforces_allowlist_timezone_and_missing_values(tmp_path: Path) -> None:
    vault = MonthlyVault(tmp_path / "vault")

    # Synthetic payloads intentionally loaded with sensitive sentinel identifiers.
    secret_sentinels = [
        "SECRET_PROFILE_999999",
        "SECRET_DEVICE_888888",
        "SECRET_UUID_777777",
        "35.6895",
        "139.6917",
    ]

    # 2025-05-01T15:30:00Z = 1746113400000 ms; +8h = 2025-05-01T23:30:00Z = 1746142200000 ms
    vault.upsert_records(
        [
            VaultRecord(
                endpoint="sleep",
                record_key="2025-05-02:5001",
                day="2025-05-02",
                fetched_at="2025-05-02T08:00:00Z",
                payload={
                    "id": 5001,
                    "calendarDate": "2025-05-02",
                    "userProfilePK": "SECRET_PROFILE_999999",
                    "deviceId": "SECRET_DEVICE_888888",
                    "sleepStartTimestampGMT": 1746113400000,
                    "sleepEndTimestampGMT": 1746142200000,
                    # Intentionally shifted local timestamp that must NEVER be read as UTC.
                    "sleepStartTimestampLocal": 1746142200000,
                    "sleepEndTimestampLocal": 1746171000000,
                    "sleepTimeSeconds": 28200,
                    "awakeSleepSeconds": 600,
                    "awakeCount": 1,
                    "deepSleepSeconds": 5400,
                    "lightSleepSeconds": 16800,
                    "remSleepSeconds": 6000,
                    "unmeasurableSleepSeconds": 0,
                    "avgHeartRate": 58.0,
                    "avgSleepStress": 14.0,
                    "averageRespirationValue": 14.5,
                    "averageSpO2Value": 95.0,
                    "sleepScores": {"overall": {"value": 86, "qualifierKey": "GOOD"}},
                    "sleepScoreFeedback": "POSITIVE_LONG_AND_DEEP",
                    "sleepNeed": {"actual": 480, "deviceId": "SECRET_DEVICE_888888"},
                    "nextSleepNeed": {"actual": 470},
                },
            ),
            VaultRecord(
                endpoint="sleep",
                record_key="2025-05-02:5002",
                day="2025-05-02",
                fetched_at="2025-05-02T12:00:00Z",
                payload={
                    "id": 5002,
                    "calendarDate": "2025-05-02",
                    "sleepTimeSeconds": 0,
                    "napTimeSeconds": 1800,
                },
            ),
            VaultRecord(
                endpoint="heart_rate",
                record_key="2025-05-02",
                day="2025-05-02",
                fetched_at="2025-05-02T16:00:00Z",
                payload={
                    "calendarDate": "2025-05-02",
                    "userProfilePK": "SECRET_PROFILE_999999",
                    "restingHeartRate": 54,
                    "minHeartRate": 50,
                    "maxHeartRate": 122,
                    "heartRateValues": [[1746115200000, 56], [1746115320000, None], [1746115440000, 60]],
                },
            ),
            VaultRecord(
                endpoint="hrv",
                record_key="2025-05-02",
                day="2025-05-02",
                fetched_at="2025-05-02T16:00:00Z",
                payload={
                    "userProfilePk": "SECRET_PROFILE_999999",
                    "hrvSummary": {
                        "calendarDate": "2025-05-02",
                        "lastNightAvg": 61,
                        "lastNight5MinHigh": 84,
                        "status": "BALANCED",
                    },
                    "hrvReadings": [
                        {"hrvValue": 60, "readingTimeGMT": "2025-05-01T16:00:00.0"},
                        {"hrvValue": 62, "readingTimeGMT": "2025-05-01T16:05:00.0"},
                    ],
                },
            ),
            VaultRecord(
                endpoint="spo2",
                record_key="2025-05-02",
                day="2025-05-02",
                fetched_at="2025-05-02T16:00:00Z",
                payload={
                    "calendarDate": "2025-05-02",
                    "averageSpO2": 95.0,
                    "avgSleepSpO2": 94.0,
                    "spO2HourlyAverages": [
                        [1, 95],
                        [2, None],
                        [3, 94],
                        [4, None],
                    ],
                },
            ),
            VaultRecord(
                endpoint="daily_summaries",
                record_key="2025-05-02",
                day="2025-05-02",
                fetched_at="2025-05-02T16:00:00Z",
                payload={
                    "calendarDate": "2025-05-02",
                    "uuid": "SECRET_UUID_777777",
                    "gpsLat": "35.6895",
                    "gpsLon": "139.6917",
                    "includesWellnessData": True,
                    "calories": {"burnedActive": 320},
                    "bodyBattery": {"maxValue": 91, "minValue": 24, "chargedValue": 67, "drainedValue": 58},
                    "stress": {"avgLevel": 26},
                    "respiration": {"avgValue": 14},
                },
            ),
            # Second day with minimal fields to ensure missing values stay blank, not "0".
            VaultRecord(
                endpoint="steps",
                record_key="2025-05-03",
                day="2025-05-03",
                fetched_at="2025-05-03T06:00:00Z",
                payload={"calendarDate": "2025-05-03", "totalSteps": 4200},
            ),
        ]
    )

    out_dir = tmp_path / "analysis"
    res = export_analysis(
        vault,
        out_dir,
        display_timezone="Asia/Shanghai",
        reference_today=date(2025, 5, 3),
        verification_tag="smoke-test-01",
    )

    assert res.daily_rows == 2
    assert res.sleep_rows == 2

    with (out_dir / "daily.csv").open("r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 2

    day1, day2 = rows[0], rows[1]
    assert day1["date"] == "2025-05-02"
    assert day1["sleep_start_utc"] == "2025-05-01T15:30:00Z"
    assert day1["sleep_end_utc"] == "2025-05-01T23:30:00Z"
    assert day1["resting_hr"] == "54"
    assert day1["sleep_avg_hr"] == "58"
    assert day1["spo2_hourly_coverage"] == "0.5"
    assert day1["hr_intraday_points"] == "2"
    assert day1["hrv_intraday_points"] == "2"
    assert day1["is_partial"] == "false"

    assert day2["date"] == "2025-05-03"
    assert day2["steps"] == "4200"
    assert day2["sleep_score"] == ""
    assert day2["resting_hr"] == ""
    assert day2["spo2_hourly_coverage"] == ""
    assert day2["is_partial"] == "true"

    with (out_dir / "sleep.csv").open("r", encoding="utf-8") as fh:
        srows = list(csv.DictReader(fh))
    assert {r["is_nap"] for r in srows} == {"false", "true"}

    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["verification_tag"] == "smoke-test-01"
    assert set(manifest["files"].keys()) == {
        "README.md",
        "daily.csv",
        "sleep.csv",
        "activities.csv",
        "latest.json",
    }

    # Native JSON types in latest.json (no CSV stringification).
    latest = json.loads((out_dir / "latest.json").read_text(encoding="utf-8"))
    assert latest["summary"]["steps"] == 4200
    assert latest["summary"]["is_partial"] is True
    assert latest["summary"]["resting_hr"] is None
    assert "120s" in (out_dir / "README.md").read_text(encoding="utf-8")

    # Privacy boundary check (F5): zero sentinel leaks anywhere in analysis output.
    for exported_file in out_dir.iterdir():
        content = exported_file.read_text(encoding="utf-8")
        for sentinel in secret_sentinels:
            assert sentinel not in content, f"Leaked sentinel {sentinel} in {exported_file.name}"


def test_activities_vo2_weight_hydration_zones_and_privacy_boundary(tmp_path: Path) -> None:
    vault = MonthlyVault(tmp_path / "vault")
    pii_sentinels = [
        "SECRET_CITY_PARK",
        "My Secret Home Run",
        "John Doe Secret",
        "https://example.invalid/avatar.jpg",
        "31.2304",
        "121.4737",
        "OWNER_ID_424242",
    ]
    vault.upsert_records(
        [
            VaultRecord(
                endpoint="activities",
                record_key="9001",
                day="2025-07-10",
                fetched_at="2025-07-10T10:00:00Z",
                payload={
                    "activityId": 9001,
                    "activityName": "My Secret Home Run",
                    "locationName": "SECRET_CITY_PARK",
                    "startLatitude": 31.2304,
                    "startLongitude": 121.4737,
                    "endLatitude": 31.2304,
                    "endLongitude": 121.4737,
                    "ownerId": "OWNER_ID_424242",
                    "ownerFullName": "John Doe Secret",
                    "ownerProfileImageUrlLarge": "https://example.invalid/avatar.jpg",
                    "startTimeLocal": "2025-07-10 07:30:00",
                    "startTimeGMT": "2025-07-09 23:30:00",
                    "beginTimestamp": 1752103800000,
                    "activityType": {"typeKey": "running"},
                    "duration": 1800.5,
                    "movingDuration": 1790.0,
                    "distance": 5000.0,
                    "averageSpeed": 2.777,
                    "maxSpeed": 3.4,
                    "averageHR": 152.0,
                    "maxHR": 174.0,
                    "calories": 380.0,
                    "averageRunningCadenceInStepsPerMinute": 172.0,
                    "elevationGain": 25.0,
                    "elevationLoss": 24.0,
                    "aerobicTrainingEffect": 3.2,
                    "anaerobicTrainingEffect": 0.4,
                    "activityTrainingLoad": 68.5,
                    "vO2MaxValue": 48.0,
                    "steps": 5120,
                    "isManualActivity": False,
                },
            ),
            VaultRecord(
                endpoint="vo2_max",
                record_key="2025-07-10",
                day="2025-07-10",
                fetched_at="2025-07-10T10:00:00Z",
                payload={"generic": {"calendarDate": "2025-07-10", "vo2MaxPreciseValue": 48.3}, "cycling": None},
            ),
            VaultRecord(
                endpoint="weight_measurements",
                record_key="2025-07-10",
                day="2025-07-10",
                fetched_at="2025-07-10T10:00:00Z",
                payload={"summaryDate": "2025-07-10", "latestWeight": {"weight": 71200}},
            ),
            VaultRecord(
                endpoint="hydration",
                record_key="2025-07-10",
                day="2025-07-10",
                fetched_at="2025-07-10T10:00:00Z",
                payload={"calendarDate": "2025-07-10", "valueInML": 2100.0},
            ),
            VaultRecord(
                endpoint="heart_rate_zones",
                record_key="2025-07-10:DEFAULT",
                day="2025-07-10",
                fetched_at="2025-07-10T10:00:00Z",
                payload={
                    "sport": "DEFAULT",
                    "trainingMethod": "HR_MAX",
                    "maxHeartRateUsed": 198,
                    "lactateThresholdHeartRateUsed": 175,
                    "zone1Floor": 100,
                    "zone2Floor": 120,
                    "zone3Floor": 140,
                    "zone4Floor": 160,
                    "zone5Floor": 180,
                },
            ),
            VaultRecord(
                endpoint="fitness_age",
                record_key="2025-07-10",
                day="2025-07-10",
                fetched_at="2025-07-10T10:00:00Z",
                payload={
                    "chronologicalAge": 29,
                    "fitnessAge": 24.5,
                    "achievableFitnessAge": 22.0,
                    "previousFitnessAge": 25.0,
                    "components": {"rhr": {"value": 55}, "bmi": {"value": 22.4}},
                },
            ),
        ]
    )

    out_dir = tmp_path / "analysis"
    res = export_analysis(vault, out_dir, reference_today=date(2025, 7, 11))
    assert res.activity_rows == 1

    with (out_dir / "activities.csv").open("r", encoding="utf-8") as fh:
        arows = list(csv.DictReader(fh))
    assert len(arows) == 1
    assert arows[0]["activity_id"] == "9001"
    assert arows[0]["activity_type"] == "running"
    assert arows[0]["start_time_utc"] == "2025-07-09T23:30:00Z"
    assert arows[0]["distance_m"] == "5000"

    with (out_dir / "daily.csv").open("r", encoding="utf-8") as fh:
        drows = list(csv.DictReader(fh))
    assert drows[0]["vo2_max"] == "48.3"
    assert drows[0]["weight_kg"] == "71.2"
    assert drows[0]["hydration_ml"] == "2100"

    latest = json.loads((out_dir / "latest.json").read_text(encoding="utf-8"))
    assert latest["activities_total"] == 1
    assert latest["heart_rate_zones"]["max_hr"] == 198
    assert latest["fitness_age"]["fitness_age"] == 24.5
    assert "chronological_age" not in latest["fitness_age"]

    for exported_file in out_dir.iterdir():
        text = exported_file.read_text(encoding="utf-8")
        for sentinel in pii_sentinels:
            assert sentinel not in text, f"Leaked {sentinel} in {exported_file.name}"
