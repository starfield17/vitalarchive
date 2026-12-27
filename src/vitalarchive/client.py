"""Resilient wrapper around the official Garmin Connect Personal API SDK."""

from __future__ import annotations

import time
from datetime import date
from typing import Any, Callable

import requests
from garmin_personal_api import (
    GarminPersonalApiClient,
    HttpError,
    PersonalApiAuthenticator,
    resolve_api_key,
)

from vitalarchive.config import GarminConfig


class GarminAuthError(RuntimeError):
    """Raised when the Garmin Personal API key is missing, invalid, or forbidden."""


class GarminClient:
    """Handles token caching, 401 refresh, and retry/backoff on transient errors."""

    def __init__(
        self,
        config: GarminConfig,
        *,
        max_retries: int = 4,
        base_backoff: float = 1.5,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._config = config
        self._max_retries = max_retries
        self._base_backoff = base_backoff
        self._sleep = sleep_fn
        self._api_key: str | None = None
        self._auth: PersonalApiAuthenticator | None = None
        self._client: GarminPersonalApiClient | None = None

    def _ensure_client(self) -> GarminPersonalApiClient:
        if self._client is not None:
            return self._client
        try:
            self._api_key = resolve_api_key(key_file=self._config.api_key_file)
        except Exception as exc:
            raise GarminAuthError(
                "Garmin Personal API key not found. Configure garmin.api_key_file "
                "or set GARMIN_PERSONAL_API_KEY."
            ) from exc

        auth_kwargs: dict[str, Any] = {"timeout": self._config.timeout_seconds}
        if self._config.bearer_token_cache_file is not None:
            auth_kwargs["bearer_token_cache_file"] = self._config.bearer_token_cache_file
        self._auth = PersonalApiAuthenticator(**auth_kwargs)
        token = self._auth.obtain_token(self._api_key, force_refresh=False)
        self._client = GarminPersonalApiClient(
            token.access_token,
            timeout=self._config.timeout_seconds,
        )
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
        if self._auth is not None:
            self._auth.close()
            self._auth = None

    def __enter__(self) -> GarminClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _refresh_token(self) -> None:
        if self._auth is None or self._api_key is None or self._client is None:
            self._ensure_client()
            return
        token = self._auth.obtain_token(self._api_key, force_refresh=True)
        self._client.update_bearer_token(token.access_token)

    def _call(self, fn: Callable[[GarminPersonalApiClient], Any]) -> Any:
        client = self._ensure_client()
        refreshed_auth = False
        attempt = 0

        while True:
            attempt += 1
            try:
                return fn(client)
            except HttpError as err:
                status = err.status_code
                if status in (204, 404):
                    return None
                if status == 401 and not refreshed_auth:
                    refreshed_auth = True
                    self._refresh_token()
                    continue
                if status in (401, 403):
                    raise GarminAuthError(
                        f"Garmin API authentication/permission failure (HTTP {status}). "
                        "Verify or regenerate your Personal API key."
                    ) from err
                if status == 429 and attempt <= self._max_retries:
                    delay = self._base_backoff * (2 ** attempt)
                    self._sleep(delay)
                    continue
                if 500 <= status < 600 and attempt <= self._max_retries:
                    delay = self._base_backoff * (2 ** (attempt - 1))
                    self._sleep(delay)
                    continue
                raise
            except requests.exceptions.RequestException:
                if attempt <= self._max_retries:
                    delay = self._base_backoff * (2 ** (attempt - 1))
                    self._sleep(delay)
                    continue
                raise

    def fetch_range(self, endpoint: str, start_date: date, end_date: date) -> Any:
        s, e = start_date.isoformat(), end_date.isoformat()
        dispatch: dict[str, Callable[[GarminPersonalApiClient], Any]] = {
            "daily_summaries": lambda c: c.get_daily_summaries(s, e),
            "sleep": lambda c: c.get_daily_sleep_summaries(s, e),
            "hrv_summaries": lambda c: c.get_daily_hrv_summaries(s, e),
            "stress": lambda c: c.get_daily_stress(s, e),
            "body_battery": lambda c: c.get_daily_body_battery(s, e),
            "steps": lambda c: c.get_daily_steps(s, e),
            "vo2_max": lambda c: c.get_daily_vo2_max(s, e),
            "wellness_activities": lambda c: c.get_wellness_activity_summaries(s, e),
            "weight_measurements": lambda c: c.get_weight_measurements(s, e),
            "weight_goals": lambda c: c.get_effective_weight_goals(s, e),
            "hydration": lambda c: c.get_daily_hydration(s, e),
        }
        if endpoint not in dispatch:
            raise ValueError(f"Unsupported range endpoint: {endpoint}")
        return self._call(dispatch[endpoint])

    def fetch_daily(self, endpoint: str, calendar_date: date) -> Any:
        d = calendar_date.isoformat()
        dispatch: dict[str, Callable[[GarminPersonalApiClient], Any]] = {
            "heart_rate": lambda c: c.get_daily_heart_rate(d),
            "hrv": lambda c: c.get_daily_hrv(d),
            "spo2": lambda c: c.get_daily_spo2(d),
            "food_logs": lambda c: c.get_daily_food_logs(d),
        }
        if endpoint not in dispatch:
            raise ValueError(f"Unsupported daily endpoint: {endpoint}")
        return self._call(dispatch[endpoint])

    def fetch_snapshot(self, endpoint: str, calendar_date: date) -> Any:
        d = calendar_date.isoformat()
        dispatch: dict[str, Callable[[GarminPersonalApiClient], Any]] = {
            "fitness_age": lambda c: c.get_fitness_age(d),
            "heart_rate_zones": lambda c: c.get_heart_rate_zones(),
        }
        if endpoint not in dispatch:
            raise ValueError(f"Unsupported snapshot endpoint: {endpoint}")
        return self._call(dispatch[endpoint])

    def fetch_activities(
        self,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        page_size: int = 50,
    ) -> list[dict[str, Any]]:
        """Paginate through Garmin activity summaries within [start_date, end_date]."""
        results: list[dict[str, Any]] = []
        offset = 0
        s = start_date.isoformat() if start_date else None
        e = end_date.isoformat() if end_date else None
        while True:
            page = self._call(
                lambda c, off=offset: c.search_activities(
                    start=off,
                    limit=page_size,
                    start_date=s,
                    end_date=e,
                )
            )
            if not isinstance(page, list) or not page:
                break
            results.extend(item for item in page if isinstance(item, dict))
            if len(page) < page_size:
                break
            offset += len(page)
        return results

    def download_activity_file(self, activity_id: int | str) -> bytes | None:
        raw = self._call(lambda c: c.download_activity(activity_id))
        return raw if isinstance(raw, (bytes, bytearray)) and len(raw) > 0 else None
