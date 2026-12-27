# vitalarchive

Lossless, multi-device personal health archiver built on the official [Garmin Connect Personal API Python SDK](https://github.com/garmin/connect-personal-api-python) and [`rclone`](https://rclone.org/).

## Design Overview

- **Encrypted Monthly Raw Vault (`vault/YYYY-MM.jsonl.gz` + optional `vault/activity_files/`)**: Full raw API responses (including intraday heart rate, overnight HRV readings, hourly SpO2, activities, VO2 Max, weight, hydration, food logs, and optional original FIT/ZIP activity binaries) are stored per month and synced to an encrypted `rclone crypt` remote. Past months stay immutable; any machine with your Garmin key and `rclone` config can pull, merge, backfill, and rebuild without clobbering history.
- **Sanitized Plaintext Analysis Export (`analysis/`)**: Rebuilt deterministically offline from the local vault using a strict column allowlist (`daily.csv`, `sleep.csv`, `activities.csv`, `latest.json`, `manifest.json`, `README.md`). No account/device IDs, owner names/avatars, GPS tracks, location/activity names, tokens, or raw JSON enter the plaintext export.
- **Zero Hardcoding**: All paths, remotes, and timezones live in your local user config (`~/.config/vitalarchive/config.toml` on Linux, `~/Library/Application Support/vitalarchive/config.toml` on macOS) or environment variables.

## Quick Start

1. Install in editable or tool mode (Python 3.12+):
   ```bash
   pip install -e .
   ```
2. Configure `rclone` with a cloud remote (e.g. `gdrive:`) and an encrypted `crypt` remote pointing at your vault subfolder (e.g. `gdrive-vault:` -> `gdrive:Garmin/vault`).
3. Create your local config outside this repository:
   ```bash
   vitalarchive init-config
   ```
   Edit the generated `config.toml` to point to your local Garmin Personal API key file, display timezone (e.g. `Asia/Shanghai`), and `rclone` remotes.
4. Run an incremental sync or historical backfill:
   ```bash
   vitalarchive sync --days 7
   # Full historical summaries + intraday curves for the last 180 days:
   vitalarchive sync --start-date 2025-01-01 --detail-days 180
   ```
5. Check local status or rebuild exports offline:
   ```bash
   vitalarchive status
   vitalarchive export
   ```

## License

BSD-3-Clause. See `LICENSE`.
