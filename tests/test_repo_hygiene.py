"""Static public-repository hygiene checks (F6): zero hardcoded paths or secrets."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Patterns that must never appear in tracked source/config/doc files.
FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("hardcoded Linux home path", re.compile(r"/home/[a-zA-Z0-9_.-]+")),
    ("hardcoded macOS user path", re.compile(r"/Users/[a-zA-Z0-9_.-]+")),
    ("hardcoded Windows user path", re.compile(r"C:\\\\Users\\\\[a-zA-Z0-9_.-]+")),
    ("bearer JWT token literal", re.compile(r"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}")),
)

SCAN_EXTENSIONS = {".py", ".toml", ".md", ".yml", ".yaml", ".json", ".txt"}


def test_no_hardcoded_user_paths_or_tokens_in_repo() -> None:
    violations: list[str] = []
    for path in sorted(REPO_ROOT.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(REPO_ROOT)
        if any(part in {".git", ".pytest_cache", "__pycache__", ".venv", "dist", "build"} for part in rel.parts):
            continue
        if path.suffix not in SCAN_EXTENSIONS and path.name != "LICENSE":
            continue
        if path.resolve() == Path(__file__).resolve():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for label, pattern in FORBIDDEN_PATTERNS:
            for match in pattern.finditer(text):
                violations.append(f"{rel}: matched {label} ({match.group(0)!r})")
    assert not violations, "Repo hygiene violations:\n" + "\n".join(violations)


def test_no_secret_or_data_files_present_in_repo() -> None:
    forbidden_names = {"config.toml", ".env"}
    forbidden_suffixes = {".key", ".pem", ".sqlite", ".sqlite3", ".db", ".csv", ".gz"}
    offenders: list[str] = []
    for path in sorted(REPO_ROOT.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(REPO_ROOT)
        if ".git" in rel.parts:
            continue
        if path.name in forbidden_names or path.suffix in forbidden_suffixes:
            offenders.append(str(rel))
    assert not offenders, f"Unexpected secret/data files in repo: {offenders}"


def test_bsd_3_clause_license_present() -> None:
    license_text = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "BSD 3-Clause License" in license_text
