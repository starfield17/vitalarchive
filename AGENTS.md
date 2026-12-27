# Repository Guide (`vitalarchive`)

## Module Map

- `src/vitalarchive/config.py`: Resolves configuration (`CLI > env > local config.toml > OS user dirs`). Zero hardcoded user paths.
- `src/vitalarchive/endpoints.py`: Declares supported Garmin Personal API endpoints, chunk sizes, per-day normalization, and empty-skeleton detection (`F2`).
- `src/vitalarchive/client.py`: Thin resilient wrapper around `garmin_personal_api` with retry/backoff (TLS EOF, 429 `Retry-After`, 5xx) and automatic 401 token refresh.
- `src/vitalarchive/vault.py`: Monthly-sharded `YYYY-MM.jsonl.gz` raw vault, deterministic record-level merge (`F1`, `F3`), and optional offline local SQLite rebuild.
- `src/vitalarchive/exporter.py`: Pure offline allowlist exporter (`daily.csv`, `sleep.csv`, `latest.json`, `manifest.json`, `README.md`) enforcing `F4` and `F5`.
- `src/vitalarchive/remote.py`: `rclone` boundary for staging pull and remote push (`vault_remote` and `analysis_remote`).
- `src/vitalarchive/sync.py`: End-to-end orchestration (`pull -> fetch & merge -> rebuild -> push`).
- `src/vitalarchive/cli.py`: Command-line interface (`init-config`, `sync`, `export`, `status`, `doctor`).

## Verification

Run the test suite (includes static privacy/hardcoding hygiene checks):

```bash
pytest -q
```

Never place real API keys, bearer tokens, `config.toml`, or real health payloads inside this repository.
