"""rclone boundary for multi-device encrypted vault sync and plaintext analysis publishing."""

from __future__ import annotations

import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from vitalarchive.config import RemoteConfig


class RemoteSyncError(RuntimeError):
    """Raised when an rclone operation fails."""


class RcloneRemote:
    """Thin subprocess wrapper around rclone; never reads or logs rclone.conf secrets."""

    def __init__(self, config: RemoteConfig) -> None:
        self._config = config

    def binary(self) -> str | None:
        return shutil.which(self._config.rclone_bin)

    def _run(self, args: list[str], *, allow_not_found: bool = False) -> subprocess.CompletedProcess[str]:
        exe = self.binary()
        if not exe:
            raise RemoteSyncError(f"rclone executable not found: {self._config.rclone_bin}")
        proc = subprocess.run(
            [exe, *args],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            stderr = proc.stderr.strip()
            if allow_not_found and (
                "directory not found" in stderr.lower()
                or "not found" in stderr.lower()
                or proc.returncode == 3
            ):
                return proc
            raise RemoteSyncError(f"rclone {' '.join(args[:2])} failed (exit {proc.returncode}): {stderr[:400]}")
        return proc

    def list_remotes(self) -> list[str]:
        proc = self._run(["listremotes"])
        return [line.strip() for line in proc.stdout.splitlines() if line.strip()]

    def pull_vault(self, staging_dir: Path) -> bool:
        """Pull encrypted monthly vault shards into a clean staging directory."""
        if not self._config.enabled or not self._config.vault_remote:
            return False
        staging_dir.mkdir(parents=True, exist_ok=True)
        proc = self._run(
            [
                "copy",
                self._config.vault_remote,
                str(staging_dir),
                "--include",
                "*.jsonl.gz",
            ],
            allow_not_found=True,
        )
        return proc.returncode == 0

    def pull_activity_files(self, local_activity_files_dir: Path) -> bool:
        """Pull immutable encrypted original activity files without overwriting local copies."""
        if not self._config.enabled or not self._config.vault_remote:
            return False
        local_activity_files_dir.mkdir(parents=True, exist_ok=True)
        remote_sub = f"{self._config.vault_remote.rstrip('/')}/activity_files"
        proc = self._run(
            [
                "copy",
                remote_sub,
                str(local_activity_files_dir),
                "--ignore-existing",
            ],
            allow_not_found=True,
        )
        return proc.returncode == 0

    def push_vault(self, local_vault_dir: Path) -> bool:
        """Push local monthly vault shards and encrypted activity binaries to the encrypted remote.

        When ``vault_backup_remote`` is configured (must not overlap ``vault_remote``),
        overwritten shards are moved into a UTC-timestamped revision subfolder before replacement.
        """
        if not self._config.enabled or not self._config.vault_remote:
            return False
        if not local_vault_dir.is_dir():
            return False
        args = [
            "copy",
            str(local_vault_dir),
            self._config.vault_remote,
            "--include",
            "*.jsonl.gz",
            "--include",
            "activity_files/**",
        ]
        if self._config.vault_backup_remote:
            stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
            backup_target = f"{self._config.vault_backup_remote.rstrip('/')}/{stamp}"
            args.extend(["--backup-dir", backup_target])
        self._run(args)
        return True

    def push_analysis(self, local_analysis_dir: Path) -> bool:
        """Push sanitized analysis files first, then manifest.json last."""
        if not self._config.enabled or not self._config.analysis_remote:
            return False
        if not local_analysis_dir.is_dir():
            return False
        # Publish data files first, excluding manifest.json.
        self._run(
            [
                "copy",
                str(local_analysis_dir),
                self._config.analysis_remote,
                "--exclude",
                "manifest.json",
                "--exclude",
                ".*",
            ]
        )
        manifest = local_analysis_dir / "manifest.json"
        if manifest.is_file():
            self._run(["copyto", str(manifest), f"{self._config.analysis_remote.rstrip('/')}/manifest.json"])
        return True
