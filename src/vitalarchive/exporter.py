"""Pure offline allowlist exporter enforcing F4 (timezone) and F5 (privacy)."""

from __future__ import annotations

import csv
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from vitalarchive.vault import MonthlyVault, VaultRecord, utc_now_iso

EXPORT_SCHEMA_VERSION = 1

DAILY_COLUMNS: tuple[str, ...] = (
    "date",
    "sleep_start_utc",
    "sleep_end_utc",
    "sleep_duration_s",
    "awake_s",
    "deep_sleep_s",
    "light_sleep_s",
    "rem_sleep_s",
    "sleep_score",
    "sleep_avg_hr",
    "resting_hr",
    "hrv_avg_ms",
    "hrv_high_5min_ms",
    "hrv_status",
    "spo2_avg_pct",
    "spo2_sleep_avg_pct",
    "spo2_hourly_coverage",
    "respiration_avg",
    "stress_avg",
    "body_battery_max",
    "body_battery_min",
    "body_battery_charged",
    "body_battery_drained",
    "steps",
    "active_calories",
    "vo2_max",
    "weight_kg",
    "hydration_ml",
    "hr_intraday_points",
    "hrv_intraday_points",
    "is_partial",
)

SLEEP_COLUMNS: tuple[str, ...] = (
    "date",
    "session_id",
    "is_nap",
    "sleep_start_utc",
    "sleep_end_utc",
    "sleep_duration_s",
    "awake_s",
    "awake_count",
    "deep_sleep_s",
    "light_sleep_s",
    "rem_sleep_s",
    "unmeasurable_s",
    "sleep_score",
    "sleep_score_qualifier",
    "sleep_score_feedback",
    "sleep_avg_hr",
    "sleep_avg_stress",
    "respiration_avg",
    "spo2_avg_pct",
    "sleep_need_min",
    "next_sleep_need_min",
)

ACTIVITY_COLUMNS: tuple[str, ...] = (
    "date",
    "activity_id",
    "activity_type",
    "start_time_utc",
    "duration_s",
    "moving_duration_s",
    "distance_m",
    "avg_speed_mps",
    "max_speed_mps",
    "avg_hr",
    "max_hr",
    "calories",
    "avg_cadence_spm",
    "elevation_gain_m",
    "elevation_loss_m",
    "aerobic_te",
    "anaerobic_te",
    "training_load",
    "vo2_max",
    "steps",
    "is_manual",
)


@dataclass(frozen=True)
class ExportResult:
    analysis_dir: Path
    daily_rows: int
    sleep_rows: int
    activity_rows: int
    date_min: str | None
    date_max: str | None
    manifest_path: Path


def epoch_ms_to_utc_iso(value: Any) -> str:
    """Convert GMT epoch milliseconds strictly to UTC ISO-8601 (never localtime)."""
    if value is None or isinstance(value, bool):
        return ""
    try:
        ms = int(value)
    except (TypeError, ValueError):
        return ""
    if ms <= 0:
        return ""
    dt = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def gmt_string_to_utc_iso(value: Any) -> str:
    """Normalize a Garmin GMT timestamp string like '2026-12-03 10:10:17' to ISO-8601 UTC."""
    if not isinstance(value, str) or not value.strip():
        return ""
    text = value.strip().replace(" ", "T")
    if text.endswith(".0"):
        text = text[:-2]
    if not text.endswith("Z"):
        text = text + "Z"
    return text


def _fmt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return str(value)


def _round_opt(value: Any, digits: int = 3) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


def _get_nested(obj: Any, *keys: str) -> Any:
    cur = obj
    for key in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
    return cur


def _extract_steps(daily_summary: dict[str, Any] | None, steps_rec: dict[str, Any] | None) -> Any:
    if isinstance(steps_rec, dict):
        for k in ("totalSteps", "steps"):
            if steps_rec.get(k) is not None:
                return steps_rec[k]
    if isinstance(daily_summary, dict):
        mv_steps = _get_nested(daily_summary, "movement", "steps")
        if isinstance(mv_steps, dict):
            for k in ("total", "value", "count"):
                if mv_steps.get(k) is not None:
                    return mv_steps[k]
        elif isinstance(mv_steps, (int, float)):
            return mv_steps
    return None


def _extract_vo2_max(vo2_rec: dict[str, Any] | None) -> float | None:
    if not isinstance(vo2_rec, dict):
        return None
    for branch in ("generic", "cycling"):
        sub = vo2_rec.get(branch)
        if isinstance(sub, dict):
            val = sub.get("vo2MaxPreciseValue")
            if val is None:
                val = sub.get("vo2MaxValue")
            if val is not None:
                return _round_opt(val, 2)
    return None


def _extract_weight_kg(weight_rec: dict[str, Any] | None) -> float | None:
    if not isinstance(weight_rec, dict):
        return None
    raw_g = _get_nested(weight_rec, "latestWeight", "weight")
    if raw_g is None:
        raw_g = weight_rec.get("weight")
    if raw_g is None:
        return None
    try:
        val = float(raw_g)
    except (TypeError, ValueError):
        return None
    # Garmin weight measurements are returned in grams (e.g. 72500 -> 72.5 kg).
    return round(val / 1000.0, 2) if val > 500 else round(val, 2)


def _extract_hydration_ml(hyd_rec: dict[str, Any] | None) -> float | None:
    if not isinstance(hyd_rec, dict):
        return None
    val = hyd_rec.get("valueInML")
    return _round_opt(val, 1)


def _extract_body_battery_minmax(
    daily_summary: dict[str, Any] | None,
    bb_rec: dict[str, Any] | None,
) -> tuple[Any, Any, Any, Any]:
    bb_max = _get_nested(daily_summary, "bodyBattery", "maxValue")
    bb_min = _get_nested(daily_summary, "bodyBattery", "minValue")
    charged = _get_nested(daily_summary, "bodyBattery", "chargedValue")
    drained = _get_nested(daily_summary, "bodyBattery", "drainedValue")

    if isinstance(bb_rec, dict):
        if charged is None:
            charged = bb_rec.get("charged")
        if drained is None:
            drained = bb_rec.get("drained")
        arr = bb_rec.get("bodyBatteryValuesArray")
        if isinstance(arr, list):
            vals = [
                pt[1]
                for pt in arr
                if isinstance(pt, list) and len(pt) >= 2 and pt[1] is not None
            ]
            if vals:
                if bb_max is None:
                    bb_max = max(vals)
                if bb_min is None:
                    bb_min = min(vals)

    return bb_max, bb_min, charged, drained


def _spo2_hourly_coverage(spo2_rec: dict[str, Any] | None) -> float | None:
    if not isinstance(spo2_rec, dict):
        return None
    hourly = spo2_rec.get("spO2HourlyAverages")
    if not isinstance(hourly, list) or not hourly:
        return None
    valid = sum(
        1 for pt in hourly if isinstance(pt, list) and len(pt) >= 2 and pt[1] is not None
    )
    return round(valid / len(hourly), 4)


def _count_hr_points(hr_rec: dict[str, Any] | None) -> int | None:
    if not isinstance(hr_rec, dict):
        return None
    vals = hr_rec.get("heartRateValues")
    if not isinstance(vals, list):
        return None
    return sum(1 for pt in vals if isinstance(pt, list) and len(pt) >= 2 and pt[1] is not None)


def _count_hrv_points(hrv_rec: dict[str, Any] | None) -> int | None:
    if not isinstance(hrv_rec, dict):
        return None
    readings = hrv_rec.get("hrvReadings")
    if not isinstance(readings, list):
        return None
    return sum(1 for r in readings if isinstance(r, dict) and r.get("hrvValue") is not None)


def _select_primary_sleep(sessions: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not sessions:
        return None

    def score(s: dict[str, Any]) -> tuple[int, int]:
        is_nap = bool(s.get("napTimeSeconds")) and not bool(s.get("sleepTimeSeconds"))
        dur = int(s.get("sleepTimeSeconds") or 0)
        return (0 if is_nap else 1, dur)

    return max(sessions, key=score)


def _sleep_row(day: str, payload: dict[str, Any]) -> dict[str, str]:
    sid = payload.get("id")
    session_id = str(sid) if sid is not None else f"{day}-primary"
    nap_sec = payload.get("napTimeSeconds") or 0
    sleep_sec = payload.get("sleepTimeSeconds")
    is_nap = bool(nap_sec) and (sleep_sec is None or sleep_sec == 0)

    return {
        "date": day,
        "session_id": session_id,
        "is_nap": _fmt(is_nap),
        "sleep_start_utc": epoch_ms_to_utc_iso(payload.get("sleepStartTimestampGMT")),
        "sleep_end_utc": epoch_ms_to_utc_iso(payload.get("sleepEndTimestampGMT")),
        "sleep_duration_s": _fmt(sleep_sec),
        "awake_s": _fmt(payload.get("awakeSleepSeconds")),
        "awake_count": _fmt(payload.get("awakeCount")),
        "deep_sleep_s": _fmt(payload.get("deepSleepSeconds")),
        "light_sleep_s": _fmt(payload.get("lightSleepSeconds")),
        "rem_sleep_s": _fmt(payload.get("remSleepSeconds")),
        "unmeasurable_s": _fmt(payload.get("unmeasurableSleepSeconds")),
        "sleep_score": _fmt(_get_nested(payload, "sleepScores", "overall", "value")),
        "sleep_score_qualifier": _fmt(_get_nested(payload, "sleepScores", "overall", "qualifierKey")),
        "sleep_score_feedback": _fmt(payload.get("sleepScoreFeedback")),
        "sleep_avg_hr": _fmt(payload.get("avgHeartRate")),
        "sleep_avg_stress": _fmt(payload.get("avgSleepStress")),
        "respiration_avg": _fmt(payload.get("averageRespirationValue")),
        "spo2_avg_pct": _fmt(payload.get("averageSpO2Value")),
        "sleep_need_min": _fmt(_get_nested(payload, "sleepNeed", "actual")),
        "next_sleep_need_min": _fmt(_get_nested(payload, "nextSleepNeed", "actual")),
    }


def _activity_row(day: str, payload: dict[str, Any]) -> dict[str, str]:
    """Allowlisted activity row — strictly strips GPS, location/activity names, and owner PII."""
    start_utc = epoch_ms_to_utc_iso(payload.get("beginTimestamp"))
    if not start_utc:
        start_utc = gmt_string_to_utc_iso(payload.get("startTimeGMT"))
    return {
        "date": day,
        "activity_id": _fmt(payload.get("activityId")),
        "activity_type": _fmt(_get_nested(payload, "activityType", "typeKey")),
        "start_time_utc": start_utc,
        "duration_s": _fmt(_round_opt(payload.get("duration"), 2)),
        "moving_duration_s": _fmt(_round_opt(payload.get("movingDuration"), 2)),
        "distance_m": _fmt(_round_opt(payload.get("distance"), 2)),
        "avg_speed_mps": _fmt(_round_opt(payload.get("averageSpeed"), 4)),
        "max_speed_mps": _fmt(_round_opt(payload.get("maxSpeed"), 4)),
        "avg_hr": _fmt(_round_opt(payload.get("averageHR"), 1)),
        "max_hr": _fmt(_round_opt(payload.get("maxHR"), 1)),
        "calories": _fmt(_round_opt(payload.get("calories"), 1)),
        "avg_cadence_spm": _fmt(_round_opt(payload.get("averageRunningCadenceInStepsPerMinute"), 2)),
        "elevation_gain_m": _fmt(_round_opt(payload.get("elevationGain"), 2)),
        "elevation_loss_m": _fmt(_round_opt(payload.get("elevationLoss"), 2)),
        "aerobic_te": _fmt(_round_opt(payload.get("aerobicTrainingEffect"), 2)),
        "anaerobic_te": _fmt(_round_opt(payload.get("anaerobicTrainingEffect"), 2)),
        "training_load": _fmt(_round_opt(payload.get("activityTrainingLoad"), 2)),
        "vo2_max": _fmt(_round_opt(payload.get("vO2MaxValue"), 2)),
        "steps": _fmt(payload.get("steps")),
        "is_manual": _fmt(bool(payload.get("isManualActivity", False))),
    }


def _allowlist_hr_zones(rec: VaultRecord | None) -> dict[str, Any] | None:
    if rec is None:
        return None
    p = rec.payload
    return {
        "as_of_date": rec.day,
        "sport": p.get("sport"),
        "training_method": p.get("trainingMethod"),
        "max_hr": p.get("maxHeartRateUsed"),
        "resting_hr": p.get("restingHeartRateUsed"),
        "lactate_threshold_hr": p.get("lactateThresholdHeartRateUsed"),
        "zone_floors": [
            p.get("zone1Floor"),
            p.get("zone2Floor"),
            p.get("zone3Floor"),
            p.get("zone4Floor"),
            p.get("zone5Floor"),
        ],
    }


def _allowlist_fitness_age(rec: VaultRecord | None) -> dict[str, Any] | None:
    if rec is None:
        return None
    p = rec.payload
    comps = p.get("components") if isinstance(p.get("components"), dict) else {}
    return {
        "as_of_date": rec.day,
        "fitness_age": _round_opt(p.get("fitnessAge"), 2),
        "achievable_fitness_age": _round_opt(p.get("achievableFitnessAge"), 2),
        "previous_fitness_age": _round_opt(p.get("previousFitnessAge"), 2),
        "rhr": _get_nested(comps, "rhr", "value"),
        "bmi": _round_opt(_get_nested(comps, "bmi", "value"), 2),
        "vigorous_minutes_avg": _round_opt(_get_nested(comps, "vigorousMinutesAvg", "value"), 1),
        "vigorous_days_avg": _round_opt(_get_nested(comps, "vigorousDaysAvg", "value"), 2),
    }


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}"
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _atomic_write_csv(path: Path, columns: tuple[str, ...], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}"
    try:
        with tmp.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(columns), extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({c: row.get(c, "") for c in columns})
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _render_analysis_readme(display_timezone: str) -> str:
    return (
        "# Garmin Personal Health Analysis Export\n\n"
        "Generated offline by `vitalarchive` from an encrypted raw vault using a strict column allowlist.\n"
        "Account IDs, owner names/avatars, device IDs, GPS coordinates, location/activity names, credentials, and raw API payloads are excluded.\n\n"
        "## Files\n\n"
        "- `daily.csv`: One row per calendar day (UTF-8). Blank cells mean missing/unavailable (never filled with `0`).\n"
        "- `sleep.csv`: One row per sleep session (`session_id` separates primary sleep and naps).\n"
        "- `activities.csv`: One row per workout/activity (allowlisted physiological/performance metrics only; zero GPS or location/activity names).\n"
        "- `latest.json`: Latest available date, `is_partial` indicator, allowlisted recent summary, heart-rate zones, and fitness age using native JSON types (numbers, booleans, `null`).\n"
        "- `manifest.json`: Schema version, generation timestamp, coverage stats, and SHA-256 checksums.\n\n"
        "## Timezone & Metric Conventions\n\n"
        f"- Calendar day boundaries (`date`) follow Garmin `calendarDate`; `is_partial` is evaluated against `{display_timezone}`.\n"
        "- All `*_utc` timestamps are converted strictly from Garmin GMT timestamps (`UTC`, `Z` suffix).\n"
        "- `resting_hr` is full-day resting heart rate (never substituted with `sleep_avg_hr`).\n"
        "- `hr_intraday_points` counts non-null samples from Garmin Connect Personal API `dailyHeartRate`, whose native sampling step is `120s` (2-minute buckets, ~720 slots per full day; distinct from 15s third-party partner API exports).\n"
        "- `respiration_avg` in `daily.csv` is full-day average respiration in `brpm` from `daily_summaries` only (never mixed with sleep-only respiration, which lives in `sleep.csv`).\n"
        "- `spo2_hourly_coverage` is `non_null_hourly_slots / total_hourly_slots` from `spO2HourlyAverages` (denominator is typically `24` on completed days and elapsed hours on partial days); blank when hourly data is unavailable.\n"
        "- `spo2_sleep_avg_pct` is sleep SpO2 average (`%`), preferring `spo2.avgSleepSpO2` and falling back to `sleep.averageSpO2Value`.\n"
        "- `vo2_max` is Garmin VO2 Max (mL/kg/min); `weight_kg` is body weight in kg; `hydration_ml` is logged intake in mL.\n"
        "- `sleep_duration_s`, `awake_s`, `deep_sleep_s`, `light_sleep_s`, `rem_sleep_s` are in seconds; `hrv_avg_ms` / `hrv_high_5min_ms` are in milliseconds.\n"
    )


def export_analysis(
    vault: MonthlyVault,
    analysis_dir: Path,
    *,
    display_timezone: str = "UTC",
    reference_today: date | None = None,
    verification_tag: str | None = None,
    activity_files_dir: Path | None = None,
) -> ExportResult:
    """Rebuild all sanitized plaintext analysis files deterministically from the raw vault."""
    records = vault.iter_all_records()
    today_local = reference_today or datetime.now(ZoneInfo(display_timezone)).date()
    today_str = today_local.isoformat()
    generated_at = utc_now_iso()

    by_day: dict[str, dict[str, list[VaultRecord]]] = {}
    endpoint_days: dict[str, set[str]] = {}
    activity_records: list[VaultRecord] = []
    hr_zone_records: list[VaultRecord] = []
    fitness_age_records: list[VaultRecord] = []

    for rec in records:
        endpoint_days.setdefault(rec.endpoint, set()).add(rec.day)
        if rec.endpoint == "activities":
            activity_records.append(rec)
        elif rec.endpoint == "heart_rate_zones":
            hr_zone_records.append(rec)
        elif rec.endpoint == "fitness_age":
            fitness_age_records.append(rec)
        else:
            by_day.setdefault(rec.day, {}).setdefault(rec.endpoint, []).append(rec)

    daily_typed_rows: list[dict[str, Any]] = []
    daily_rows: list[dict[str, str]] = []
    sleep_rows: list[dict[str, str]] = []

    for day in sorted(by_day.keys()):
        ep_map = by_day[day]
        ds = ep_map["daily_summaries"][-1].payload if "daily_summaries" in ep_map else None
        sleep_payloads = [r.payload for r in ep_map.get("sleep", [])]
        primary_sleep = _select_primary_sleep(sleep_payloads)
        hr = ep_map["heart_rate"][-1].payload if "heart_rate" in ep_map else None
        hrv = ep_map["hrv"][-1].payload if "hrv" in ep_map else None
        hrv_sum_rec = ep_map["hrv_summaries"][-1].payload if "hrv_summaries" in ep_map else None
        spo2 = ep_map["spo2"][-1].payload if "spo2" in ep_map else None
        stress = ep_map["stress"][-1].payload if "stress" in ep_map else None
        bb = ep_map["body_battery"][-1].payload if "body_battery" in ep_map else None
        steps_rec = ep_map["steps"][-1].payload if "steps" in ep_map else None
        vo2_rec = ep_map["vo2_max"][-1].payload if "vo2_max" in ep_map else None
        weight_rec = ep_map["weight_measurements"][-1].payload if "weight_measurements" in ep_map else None
        hyd_rec = ep_map["hydration"][-1].payload if "hydration" in ep_map else None

        for sp in sleep_payloads:
            sleep_rows.append(_sleep_row(day, sp))

        resting_hr = _get_nested(hr, "restingHeartRate")
        if resting_hr is None:
            resting_hr = _get_nested(ds, "heartRate", "restingValue")

        hrv_summary = hrv.get("hrvSummary") if isinstance(hrv, dict) else None
        if not isinstance(hrv_summary, dict) and isinstance(hrv_sum_rec, dict):
            hrv_summary = hrv_sum_rec
        spo2_avg = spo2.get("averageSpO2") if isinstance(spo2, dict) else None
        if spo2_avg is None:
            spo2_avg = _get_nested(ds, "pulseOx", "avgValue")
        spo2_sleep_avg = spo2.get("avgSleepSpO2") if isinstance(spo2, dict) else None
        if spo2_sleep_avg is None and isinstance(primary_sleep, dict):
            spo2_sleep_avg = primary_sleep.get("averageSpO2Value")

        # Strictly keep full-day respiration in daily.csv (sleep-only respiration stays in sleep.csv).
        resp_avg = _get_nested(ds, "respiration", "avgValue")

        stress_avg = _get_nested(stress, "values", "overallStressLevel")
        if stress_avg is None:
            stress_avg = _get_nested(ds, "stress", "avgLevel")

        bb_max, bb_min, bb_charged, bb_drained = _extract_body_battery_minmax(ds, bb)
        steps_val = _extract_steps(ds, steps_rec)
        active_cal = _get_nested(ds, "calories", "burnedActive")

        sleep_start_utc = epoch_ms_to_utc_iso(
            primary_sleep.get("sleepStartTimestampGMT") if primary_sleep else None
        )
        sleep_end_utc = epoch_ms_to_utc_iso(
            primary_sleep.get("sleepEndTimestampGMT") if primary_sleep else None
        )

        typed_row: dict[str, Any] = {
            "date": day,
            "sleep_start_utc": sleep_start_utc or None,
            "sleep_end_utc": sleep_end_utc or None,
            "sleep_duration_s": primary_sleep.get("sleepTimeSeconds") if primary_sleep else None,
            "awake_s": primary_sleep.get("awakeSleepSeconds") if primary_sleep else None,
            "deep_sleep_s": primary_sleep.get("deepSleepSeconds") if primary_sleep else None,
            "light_sleep_s": primary_sleep.get("lightSleepSeconds") if primary_sleep else None,
            "rem_sleep_s": primary_sleep.get("remSleepSeconds") if primary_sleep else None,
            "sleep_score": _get_nested(primary_sleep, "sleepScores", "overall", "value"),
            "sleep_avg_hr": primary_sleep.get("avgHeartRate") if primary_sleep else None,
            "resting_hr": resting_hr,
            "hrv_avg_ms": _get_nested(hrv_summary, "lastNightAvg"),
            "hrv_high_5min_ms": _get_nested(hrv_summary, "lastNight5MinHigh"),
            "hrv_status": _get_nested(hrv_summary, "status"),
            "spo2_avg_pct": spo2_avg,
            "spo2_sleep_avg_pct": spo2_sleep_avg,
            "spo2_hourly_coverage": _spo2_hourly_coverage(spo2),
            "respiration_avg": resp_avg,
            "stress_avg": stress_avg,
            "body_battery_max": bb_max,
            "body_battery_min": bb_min,
            "body_battery_charged": bb_charged,
            "body_battery_drained": bb_drained,
            "steps": steps_val,
            "active_calories": active_cal,
            "vo2_max": _extract_vo2_max(vo2_rec),
            "weight_kg": _extract_weight_kg(weight_rec),
            "hydration_ml": _extract_hydration_ml(hyd_rec),
            "hr_intraday_points": _count_hr_points(hr),
            "hrv_intraday_points": _count_hrv_points(hrv),
            "is_partial": day >= today_str,
        }
        daily_typed_rows.append(typed_row)
        daily_rows.append({k: _fmt(v) for k, v in typed_row.items()})

    activity_rows = [
        _activity_row(rec.day, rec.payload)
        for rec in sorted(
            activity_records,
            key=lambda r: (
                r.day,
                epoch_ms_to_utc_iso(r.payload.get("beginTimestamp"))
                or gmt_string_to_utc_iso(r.payload.get("startTimeGMT")),
                r.record_key,
            ),
        )
    ]

    analysis_dir.mkdir(parents=True, exist_ok=True)
    readme_path = analysis_dir / "README.md"
    daily_path = analysis_dir / "daily.csv"
    sleep_path = analysis_dir / "sleep.csv"
    activities_path = analysis_dir / "activities.csv"
    latest_path = analysis_dir / "latest.json"
    manifest_path = analysis_dir / "manifest.json"

    _atomic_write_text(readme_path, _render_analysis_readme(display_timezone))
    _atomic_write_csv(daily_path, DAILY_COLUMNS, daily_rows)
    _atomic_write_csv(sleep_path, SLEEP_COLUMNS, sleep_rows)
    _atomic_write_csv(activities_path, ACTIVITY_COLUMNS, activity_rows)

    latest_typed = daily_typed_rows[-1] if daily_typed_rows else None
    latest_hr_zone = sorted(hr_zone_records, key=lambda r: (r.day, r.fetched_at))[-1] if hr_zone_records else None
    latest_fa = sorted(fitness_age_records, key=lambda r: (r.day, r.fetched_at))[-1] if fitness_age_records else None

    latest_doc: dict[str, Any] = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "synced_at_utc": generated_at,
        "display_timezone": display_timezone,
        "latest_date": latest_typed["date"] if latest_typed else None,
        "is_partial": bool(latest_typed["is_partial"]) if latest_typed else None,
        "activities_total": len(activity_rows),
        "heart_rate_zones": _allowlist_hr_zones(latest_hr_zone),
        "fitness_age": _allowlist_fitness_age(latest_fa),
        "summary": latest_typed,
    }
    if verification_tag:
        latest_doc["verification_tag"] = verification_tag
    _atomic_write_text(
        latest_path,
        json.dumps(latest_doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )

    date_min = daily_rows[0]["date"] if daily_rows else None
    date_max = daily_rows[-1]["date"] if daily_rows else None

    endpoint_coverage = {
        ep: {
            "days": len(days),
            "min_date": min(days),
            "max_date": max(days),
        }
        for ep, days in sorted(endpoint_days.items())
        if days
    }

    encrypted_act_files = 0
    if activity_files_dir and activity_files_dir.is_dir():
        encrypted_act_files = sum(
            1 for p in activity_files_dir.iterdir() if p.is_file() and not p.name.startswith(".")
        )

    data_files = [readme_path, daily_path, sleep_path, activities_path, latest_path]
    manifest_doc: dict[str, Any] = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "generated_at_utc": generated_at,
        "display_timezone": display_timezone,
        "date_range": {"min": date_min, "max": date_max},
        "row_counts": {
            "daily": len(daily_rows),
            "sleep": len(sleep_rows),
            "activities": len(activity_rows),
        },
        "encrypted_vault": {
            "monthly_shards": len(vault.list_months()),
            "activity_binary_files": encrypted_act_files,
        },
        "endpoint_coverage": endpoint_coverage,
        "files": {
            p.name: {"bytes": p.stat().st_size, "sha256": _sha256_file(p)}
            for p in data_files
        },
    }
    if verification_tag:
        manifest_doc["verification_tag"] = verification_tag
    _atomic_write_text(
        manifest_path,
        json.dumps(manifest_doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )

    return ExportResult(
        analysis_dir=analysis_dir,
        daily_rows=len(daily_rows),
        sleep_rows=len(sleep_rows),
        activity_rows=len(activity_rows),
        date_min=date_min,
        date_max=date_max,
        manifest_path=manifest_path,
    )
