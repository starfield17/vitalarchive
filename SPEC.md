# vitalarchive Specification

## Soul

- **Is**: A small, lossless personal health archiver built on the official Garmin Connect Personal API SDK. It keeps complete raw API payloads in encrypted monthly shards synced via `rclone`, and derives sanitized plaintext analysis tables (`daily.csv`, `sleep.csv`, `latest.json`, `manifest.json`) that can be read offline or by cloud AI assistants from any machine.
- **Is not**: A web dashboard, an MCP server, a replacement for medical advice, or a repository containing any personal health data, credentials, or machine-specific paths.

## Core Invariants

- **F1 (Lossless Raw Vault)**: Every non-empty API response is preserved verbatim as a JSON record inside monthly shards (`vault/YYYY-MM.jsonl.gz`) keyed by `(endpoint, record_key)` with `fetched_at` UTC timestamps. Analysis tables are pure deterministic projections rebuilt offline from the vault.
- **F2 (Empty-Skeleton Protection)**: HTTP 200 skeleton responses (e.g., `sleep` returning all-null fields on days without watch wear) must never overwrite an existing non-empty record and are not persisted as valid data.
- **F3 (Multi-Device Convergence)**: Remote sync always pulls remote shards into a staging directory and performs deterministic record-level merge (set union by `(endpoint, record_key)`, keeping newer non-empty `fetched_at`) before pushing. Switching between Linux and macOS never wipes historical records.
- **F4 (Timezone Integrity)**: All timestamps written to analysis tables derive strictly from API GMT timestamps or explicit offsets. System local time (`localtime`) is never used to interpret or shift API payloads.
- **F5 (Allowlist Privacy Boundary)**: Only explicitly allowlisted analytical columns are written to the plaintext `analysis/` export. Account IDs, device IDs, GPS tracks, API keys, tokens, and raw JSON never enter `analysis/`.
- **F6 (Zero Hardcoding & Public Hygiene)**: No hardcoded user paths, credentials, tokens, personal timezones, or real user fixtures exist anywhere in tracked repository files.

## Data Contract (`analysis/`)

- `README.md`: Auto-generated data dictionary covering units, UTC timestamps, missing-value semantics (blank != 0), 120s HR sampling interval, and `spo2_hourly_coverage` denominator (`non_null_hours / total_hourly_slots`).
- `daily.csv`: One row per calendar date, UTF-8, allowlisted summary metrics (including `vo2_max`, `weight_kg`, `hydration_ml` when present), blank for missing values, `is_partial` flag.
- `sleep.csv`: One row per sleep session (`session_id` distinguishes primary sleep and naps).
- `activities.csv`: One row per workout/activity using allowlisted performance metrics only (zero GPS coordinates, location/activity names, or owner identifiers).
- `latest.json`: Latest synced date, partial status, heart-rate zones, fitness age, and allowlisted recent summary using native JSON types.
- `manifest.json`: Schema version, generation timestamp, endpoint date coverage, row counts, encrypted vault counts, and SHA-256 checksums (written last).
