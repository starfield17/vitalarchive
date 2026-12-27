"""Endpoint metadata, chunking, response normalization, and empty-skeleton guards (F2)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any


@dataclass(frozen=True)
class EndpointSpec:
    name: str
    kind: str  # "range" or "daily"
    max_days: int = 28


ENDPOINT_SPECS: dict[str, EndpointSpec] = {
    "daily_summaries": EndpointSpec("daily_summaries", kind="range", max_days=28),
    "sleep": EndpointSpec("sleep", kind="range", max_days=28),
    "hrv_summaries": EndpointSpec("hrv_summaries", kind="range", max_days=28),
    "stress": EndpointSpec("stress", kind="range", max_days=28),
    "body_battery": EndpointSpec("body_battery", kind="range", max_days=28),
    "steps": EndpointSpec("steps", kind="range", max_days=28),
    "heart_rate": EndpointSpec("heart_rate", kind="daily", max_days=1),
    "hrv": EndpointSpec("hrv", kind="daily", max_days=1),
    "spo2": EndpointSpec("spo2", kind="daily", max_days=1),
}


def iter_date_chunks(start_date: date, end_date: date, max_days: int) -> list[tuple[date, date]]:
    if start_date > end_date:
        return []
    chunks: list[tuple[date, date]] = []
    cur = start_date
    while cur <= end_date:
        chunk_end = min(cur + timedelta(days=max_days - 1), end_date)
        chunks.append((cur, chunk_end))
        cur = chunk_end + timedelta(days=1)
    return chunks


def iter_dates(start_date: date, end_date: date) -> list[date]:
    if start_date > end_date:
        return []
    out: list[date] = []
    cur = start_date
    while cur <= end_date:
        out.append(cur)
        cur += timedelta(days=1)
    return out


def is_empty_payload(endpoint: str, payload: Any) -> bool:
    """Return True if payload is None or an HTTP 200 empty skeleton (F2)."""
    if not isinstance(payload, dict) or not payload:
        return True

    if endpoint == "sleep":
        markers = (
            payload.get("id"),
            payload.get("calendarDate"),
            payload.get("sleepTimeSeconds"),
            payload.get("deepSleepSeconds"),
            payload.get("lightSleepSeconds"),
            payload.get("remSleepSeconds"),
        )
        return all(v is None for v in markers)

    if endpoint == "heart_rate":
        values = payload.get("heartRateValues")
        has_series = isinstance(values, list) and any(
            isinstance(pt, list) and len(pt) >= 2 and pt[1] is not None for pt in values
        )
        has_summary = any(
            payload.get(k) is not None
            for k in ("restingHeartRate", "minHeartRate", "maxHeartRate")
        )
        return not (has_series or has_summary)

    if endpoint == "hrv_summaries":
        return not any(
            payload.get(k) is not None for k in ("lastNightAvg", "weeklyAvg", "lastNight5MinHigh")
        )

    if endpoint == "hrv":
        readings = payload.get("hrvReadings")
        summary = payload.get("hrvSummary")
        has_readings = isinstance(readings, list) and len(readings) > 0
        has_summary = isinstance(summary, dict) and any(
            summary.get(k) is not None for k in ("lastNightAvg", "weeklyAvg", "lastNight5MinHigh")
        )
        return not (has_readings or has_summary)

    if endpoint == "spo2":
        hourly = payload.get("spO2HourlyAverages")
        has_hourly = isinstance(hourly, list) and any(
            isinstance(pt, list) and len(pt) >= 2 and pt[1] is not None for pt in hourly
        )
        has_summary = any(
            payload.get(k) is not None
            for k in ("averageSpO2", "avgSleepSpO2", "lowestSpO2", "latestSpO2")
        )
        return not (has_hourly or has_summary)

    if endpoint == "daily_summaries":
        if not payload.get("calendarDate"):
            return True
        if payload.get("includesWellnessData") or payload.get("includesActivityData"):
            return False
        return not any(payload.get(k) for k in ("heartRate", "calories", "movement", "stress"))

    if endpoint == "stress":
        vals = payload.get("values")
        if not isinstance(vals, dict):
            return True
        return all(v is None for v in vals.values())

    if endpoint == "body_battery":
        arr = payload.get("bodyBatteryValuesArray")
        has_arr = isinstance(arr, list) and len(arr) > 0
        has_summary = any(payload.get(k) is not None for k in ("charged", "drained"))
        return not (has_arr or has_summary)

    if endpoint == "steps":
        return all(
            payload.get(k) is None for k in ("totalSteps", "steps", "totalDistance", "stepGoal")
        )

    return False


def normalize_response(
    endpoint: str,
    raw_response: Any,
    *,
    requested_day: str | None = None,
) -> list[tuple[str, str, dict[str, Any]]]:
    """Normalize a raw endpoint response into [(day, record_key, payload), ...].

    Empty skeletons are silently dropped so they never overwrite valid data.
    """
    if raw_response is None:
        return []

    items: list[dict[str, Any]] = []
    if endpoint == "daily_summaries":
        if isinstance(raw_response, dict) and isinstance(raw_response.get("data"), list):
            items = [x for x in raw_response["data"] if isinstance(x, dict)]
        elif isinstance(raw_response, list):
            items = [x for x in raw_response if isinstance(x, dict)]
    elif endpoint == "hrv_summaries":
        if isinstance(raw_response, dict) and isinstance(raw_response.get("hrvSummaries"), list):
            items = [x for x in raw_response["hrvSummaries"] if isinstance(x, dict)]
        elif isinstance(raw_response, list):
            items = [x for x in raw_response if isinstance(x, dict)]
    elif isinstance(raw_response, list):
        items = [x for x in raw_response if isinstance(x, dict)]
    elif isinstance(raw_response, dict):
        items = [raw_response]

    normalized: list[tuple[str, str, dict[str, Any]]] = []
    for item in items:
        if is_empty_payload(endpoint, item):
            continue
        day = _extract_day(endpoint, item, requested_day)
        if not day:
            continue
        record_key = _extract_record_key(endpoint, item, day)
        normalized.append((day, record_key, item))
    return normalized


def _extract_day(endpoint: str, item: dict[str, Any], requested_day: str | None) -> str | None:
    if endpoint == "hrv":
        summary = item.get("hrvSummary")
        if isinstance(summary, dict) and summary.get("calendarDate"):
            return str(summary["calendarDate"])[:10]
    for key in ("calendarDate", "date"):
        val = item.get(key)
        if isinstance(val, str) and len(val) >= 10:
            return val[:10]
    return requested_day


def _extract_record_key(endpoint: str, item: dict[str, Any], day: str) -> str:
    if endpoint == "sleep":
        sid = item.get("id")
        return f"{day}:{sid}" if sid is not None else f"{day}:primary"
    return day
