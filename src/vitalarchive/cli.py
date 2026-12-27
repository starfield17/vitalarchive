"""Command-line interface for vitalarchive."""

from __future__ import annotations

import argparse
import os
import stat
import sys
from datetime import date
from pathlib import Path

from vitalarchive import __version__
from vitalarchive.config import load_config, render_default_config_toml
from vitalarchive.exporter import export_analysis
from vitalarchive.remote import RcloneRemote
from vitalarchive.sync import run_sync
from vitalarchive.vault import MonthlyVault


def _parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    return date.fromisoformat(raw)


def _cmd_init_config(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    target = cfg.config_path
    if target.exists() and not args.force:
        print(f"Config already exists: {target} (use --force to overwrite)")
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_default_config_toml(), encoding="utf-8")
    os.chmod(target, 0o600)
    print(f"Wrote local config template: {target}")
    return 0


def _cmd_sync(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    report = run_sync(
        cfg,
        days=args.days,
        detail_days=args.detail_days,
        start_date=_parse_date(args.start_date),
        end_date=_parse_date(args.end_date),
        no_pull=args.no_pull,
        no_push=args.no_push,
        download_activity_files=True if args.download_activity_files else None,
        verification_tag=args.verification_tag,
    )
    print(f"Range: {report.start_date} .. {report.end_date}")
    print(f"Pulled from remote vault: {report.pulled_records} record(s)")
    print(f"Fetched & merged from Garmin: {report.fetched_records} record(s)")
    if report.downloaded_activity_files:
        print(f"Downloaded original activity files (encrypted vault only): {report.downloaded_activity_files}")
    print(f"Updated monthly shards: {sorted(report.dirty_months)}")
    if report.export:
        print(
            f"Exported analysis: {report.export.daily_rows} daily rows, "
            f"{report.export.sleep_rows} sleep rows, "
            f"{report.export.activity_rows} activity rows "
            f"({report.export.date_min} .. {report.export.date_max})"
        )
    if cfg.storage.build_local_sqlite:
        print(f"Local SQLite rebuilt: {report.sqlite_records} raw records")
    print(f"Pushed vault={report.pushed_vault}, analysis={report.pushed_analysis}")
    if report.errors:
        print(f"Warnings/errors ({len(report.errors)}):", file=sys.stderr)
        for err in report.errors:
            print(f"  - {err}", file=sys.stderr)
        return 2
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    vault = MonthlyVault(cfg.storage.vault_dir)
    if cfg.storage.build_local_sqlite:
        n = vault.rebuild_sqlite(cfg.storage.sqlite_path)
        print(f"Local SQLite rebuilt: {n} raw records")
    res = export_analysis(
        vault,
        cfg.storage.analysis_dir,
        display_timezone=cfg.sync.display_timezone,
        verification_tag=args.verification_tag,
        activity_files_dir=cfg.storage.activity_files_dir,
    )
    print(
        f"Exported {res.daily_rows} daily rows, {res.sleep_rows} sleep rows, and {res.activity_rows} activity rows "
        f"({res.date_min} .. {res.date_max}) -> {res.analysis_dir}"
    )
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    vault = MonthlyVault(cfg.storage.vault_dir)
    months = vault.list_months()
    coverage = vault.existing_days_by_endpoint()
    print(f"Config: {cfg.config_path} (exists={cfg.config_path.is_file()})")
    print(f"Data dir: {cfg.storage.data_dir}")
    print(f"Monthly shards ({len(months)}): {months}")
    for ep, days in sorted(coverage.items()):
        print(f"  - {ep}: {len(days)} days ({min(days)} .. {max(days)})")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    ok = True
    print(f"vitalarchive {__version__}")
    print(f"Config path: {cfg.config_path} ({'found' if cfg.config_path.is_file() else 'using defaults'})")
    print(f"Data dir:    {cfg.storage.data_dir}")
    print(f"Timezone:    {cfg.sync.display_timezone}")

    key_path = cfg.garmin.api_key_file
    if key_path is not None:
        exists = key_path.is_file()
        mode = oct(stat.S_IMODE(key_path.stat().st_mode)) if exists else "missing"
        print(f"API key file: {key_path} (exists={exists}, mode={mode})")
        if not exists:
            ok = False
    else:
        has_env = bool(os.environ.get("GARMIN_PERSONAL_API_KEY"))
        default_sdk = Path.home() / ".config" / "garmin" / "connect-personal-api-key"
        print(f"API key source: env={has_env}, sdk_default_exists={default_sdk.is_file()}")

    remote = RcloneRemote(cfg.remote)
    exe = remote.binary()
    print(f"rclone binary: {exe or 'MISSING'}")
    if cfg.remote.enabled:
        if not exe:
            ok = False
        else:
            remotes = remote.list_remotes()
            print(f"rclone remotes: {remotes}")
            for label, target in (
                ("vault_remote", cfg.remote.vault_remote),
                ("vault_backup_remote", cfg.remote.vault_backup_remote),
                ("analysis_remote", cfg.remote.analysis_remote),
            ):
                if target:
                    root = target.split(":", 1)[0] + ":"
                    present = root in remotes
                    print(f"  - {label}={target} (configured={present})")
                    if not present:
                        ok = False
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vitalarchive",
        description="Lossless, multi-device Garmin Connect Personal API archiver.",
    )
    parser.add_argument("--version", action="version", version=f"vitalarchive {__version__}")
    parser.add_argument("--config", type=Path, default=None, help="Path to local config.toml")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init-config", help="Create a local config.toml outside the repository.")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing config.toml.")
    p_init.set_defaults(func=_cmd_init_config)

    p_sync = sub.add_parser("sync", help="Pull vault, fetch Garmin data, rebuild exports, push to remote.")
    p_sync.add_argument("--days", type=int, default=None, help="Lookback window in days.")
    p_sync.add_argument(
        "--detail-days",
        type=int,
        default=None,
        help="Optional shorter lookback window for daily intraday endpoints (heart_rate, hrv, spo2).",
    )
    p_sync.add_argument("--start-date", type=str, default=None, help="Inclusive start date YYYY-MM-DD.")
    p_sync.add_argument("--end-date", type=str, default=None, help="Inclusive end date YYYY-MM-DD.")
    p_sync.add_argument("--no-pull", action="store_true", help="Skip pulling remote vault shards.")
    p_sync.add_argument("--no-push", action="store_true", help="Skip pushing vault and analysis to remote.")
    p_sync.add_argument(
        "--download-activity-files",
        action="store_true",
        help="Download original FIT/ZIP activity binaries into the encrypted vault only.",
    )
    p_sync.add_argument("--verification-tag", type=str, default=None, help="Optional tag in latest.json/manifest.json.")
    p_sync.set_defaults(func=_cmd_sync)

    p_exp = sub.add_parser("export", help="Rebuild analysis CSV/JSON and local SQLite offline from vault.")
    p_exp.add_argument("--verification-tag", type=str, default=None, help="Optional tag in latest.json/manifest.json.")
    p_exp.set_defaults(func=_cmd_export)

    p_stat = sub.add_parser("status", help="Show local vault coverage.")
    p_stat.set_defaults(func=_cmd_status)

    p_doc = sub.add_parser("doctor", help="Check local configuration, key presence, and rclone remotes.")
    p_doc.set_defaults(func=_cmd_doctor)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
