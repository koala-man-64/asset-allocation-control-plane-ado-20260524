from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys


BLOCKED_FILENAMES = {".npmrc", ".pypirc", "pip.conf"}
TEXT_SUFFIXES = {"", ".json", ".yaml", ".yml", ".txt", ".md", ".env", ".log"}
SECRET_PATTERNS = (
    re.compile(r"_authToken\s*=", re.I),
    re.compile(r"DefaultEndpointsProtocol=.*AccountKey=", re.I),
    re.compile(r"postgres(?:ql)?://[^:\s]+:[^@\s]+@", re.I),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b(AZURE_STORAGE_CONNECTION_STRING|POSTGRES_DSN)\s*=", re.I),
    re.compile(r"\bpypi-[A-Za-z0-9_\-]{20,}"),
)


def iter_files(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    return sorted(path for path in root.rglob("*") if path.is_file())


def is_text_candidate(path: Path) -> bool:
    return path.suffix.lower() in TEXT_SUFFIXES


def scan_file(path: Path) -> list[str]:
    findings: list[str] = []
    if path.name in BLOCKED_FILENAMES:
        findings.append(f"blocked secret-bearing file name: {path.name}")
    if not is_text_candidate(path):
        return findings
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return findings
    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            findings.append(f"matched secret pattern: {pattern.pattern}")
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail if staged Azure Pipeline artifacts contain obvious secrets.")
    parser.add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args(argv)

    failures: list[str] = []
    for root in args.paths:
        if not root.exists():
            continue
        for path in iter_files(root):
            for finding in scan_file(path):
                failures.append(f"{path}: {finding}")

    if failures:
        print("Refusing to publish secret-bearing artifacts:", file=sys.stderr)
        for failure in failures:
            print(f"- {failure}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
