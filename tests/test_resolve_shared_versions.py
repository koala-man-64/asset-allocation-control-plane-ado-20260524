from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def load_resolver() -> ModuleType:
    path = repo_root() / "scripts" / "workflows" / "resolve_shared_versions.py"
    spec = importlib.util.spec_from_file_location("resolve_shared_versions", path)
    if spec is None or spec.loader is None:
        raise AssertionError(f"Could not load resolver from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_auto_override_resolves_latest_compatible_version(monkeypatch: pytest.MonkeyPatch) -> None:
    module = load_resolver()
    monkeypatch.setattr(module, "list_published_versions", lambda _package_name: ["3.20.0", "3.21.0", "3.22.0"])

    assert module.resolve_version("asset-allocation-contracts>=3.20,<4", "auto") == "3.22.0"


def test_auto_override_is_case_insensitive_and_trimmed(monkeypatch: pytest.MonkeyPatch) -> None:
    module = load_resolver()
    monkeypatch.setattr(module, "list_published_versions", lambda _package_name: ["3.20.0", "3.21.0"])

    assert module.resolve_version("asset-allocation-contracts>=3.20,<4", " AUTO ") == "3.21.0"


def test_exact_override_still_requires_published_stable_semver(monkeypatch: pytest.MonkeyPatch) -> None:
    module = load_resolver()
    monkeypatch.setattr(module, "list_published_versions", lambda _package_name: ["3.20.0", "3.21.0"])

    with pytest.raises(RuntimeError, match="is not published"):
        module.resolve_version("asset-allocation-contracts>=3.20,<4", "3.22.0")
