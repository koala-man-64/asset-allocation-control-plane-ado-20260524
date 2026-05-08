from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest


DIGEST = "assetalloc.azurecr.io/asset-allocation-api@sha256:" + ("a" * 64)


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def load_resolver() -> ModuleType:
    path = repo_root() / "scripts" / "workflows" / "resolve_release_image_digest.py"
    spec = importlib.util.spec_from_file_location("resolve_release_image_digest", path)
    if spec is None or spec.loader is None:
        raise AssertionError(f"Could not load resolver from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def manifest(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "artifact_kind": "container-image",
        "repo": "asset-allocation/asset-allocation-control-plane",
        "git_sha": "release-sha",
        "artifact_ref": "assetalloc.azurecr.io/asset-allocation-api:release-sha",
        "image_digest": DIGEST,
        "release_run_id": "42",
        "release_run_attempt": "1",
        "created_at": "2026-05-04T12:00:00Z",
    }
    payload.update(overrides)
    return payload


def validate(
    *,
    manifest_payload: dict[str, object] | None = None,
    current_branch_sha: str = "release-sha",
    expected_digest: str | None = None,
    expected_git_sha: str | None = None,
    allow_rollback: bool = False,
    max_age_days: int = 14,
) -> dict[str, str]:
    module = load_resolver()
    return module.validate_manifest(
        manifest=manifest_payload or manifest(),
        run={
            "id": "42",
            "run_attempt": "1",
            "head_branch": "main",
            "head_sha": "release-sha",
        },
        repo="asset-allocation/asset-allocation-control-plane",
        branch="main",
        current_branch_sha=current_branch_sha,
        image_repository="asset-allocation-api",
        expected_digest=expected_digest,
        expected_git_sha=expected_git_sha,
        allow_rollback=allow_rollback,
        max_age_days=max_age_days,
    )


def test_release_artifact_lookup_is_disabled() -> None:
    module = load_resolver()

    with pytest.raises(SystemExit, match="Remote Actions artifact lookup is disabled"):
        module.release_artifact()


def test_validate_manifest_rejects_wrong_repo() -> None:
    with pytest.raises(SystemExit, match="repo did not match"):
        validate(manifest_payload=manifest(repo="asset-allocation/other-repo"))


def test_validate_manifest_rejects_wrong_artifact_kind() -> None:
    with pytest.raises(SystemExit, match="container-image"):
        validate(manifest_payload=manifest(artifact_kind="sbom"))


def test_validate_manifest_rejects_digest_mismatch() -> None:
    with pytest.raises(SystemExit, match="image_digest does not match"):
        validate(expected_digest="assetalloc.azurecr.io/asset-allocation-api@sha256:" + ("b" * 64))


def test_validate_manifest_rejects_git_sha_mismatch() -> None:
    with pytest.raises(SystemExit, match="git_sha does not match"):
        validate(expected_git_sha="other-sha")


def test_validate_manifest_rejects_stale_main_release() -> None:
    with pytest.raises(SystemExit, match="does not match current main HEAD"):
        validate(current_branch_sha="newer-main-sha")


def test_validate_manifest_rejects_non_main_release() -> None:
    module = load_resolver()

    with pytest.raises(SystemExit, match="expected main"):
        module.validate_manifest(
            manifest=manifest(),
            run={"id": "42", "run_attempt": "1", "head_branch": "feature/stale", "head_sha": "release-sha"},
            repo="asset-allocation/asset-allocation-control-plane",
            branch="main",
            current_branch_sha="release-sha",
            image_repository="asset-allocation-api",
            expected_digest=None,
            expected_git_sha=None,
            allow_rollback=False,
            max_age_days=14,
        )


def test_validate_manifest_rejects_expired_rollback_release() -> None:
    stale_created_at = (datetime.now(timezone.utc) - timedelta(days=15)).isoformat()
    with pytest.raises(SystemExit, match="older than 14 days"):
        validate(
            manifest_payload=manifest(created_at=stale_created_at),
            current_branch_sha="newer-main-sha",
            expected_digest=DIGEST,
            expected_git_sha="release-sha",
            allow_rollback=True,
        )


def test_resolve_release_image_requires_manifest_path() -> None:
    module = load_resolver()

    with pytest.raises(SystemExit, match="Pass --manifest-path"):
        module.resolve_release_image(
            repo="asset-allocation/asset-allocation-control-plane",
            branch="main",
            workflow="release.yml",
            artifact_name="control-plane-release",
            image_repository="asset-allocation-api",
        )


def test_resolve_release_image_accepts_manifest_path(tmp_path: Path) -> None:
    module = load_resolver()
    manifest_path = tmp_path / "release-manifest.json"
    manifest_path.write_text(json.dumps(manifest()), encoding="utf-8")

    outputs = module.resolve_release_image(
        repo="asset-allocation/asset-allocation-control-plane",
        branch="main",
        workflow="release.yml",
        artifact_name="control-plane-release",
        image_repository="asset-allocation-api",
        manifest_path=str(manifest_path),
    )

    assert outputs["image_digest"] == DIGEST
    assert outputs["image_source"] == "current-main-release"
    assert outputs["release_run_id"] == "42"


def test_resolve_release_image_rejects_run_id_mismatch(tmp_path: Path) -> None:
    module = load_resolver()
    manifest_path = tmp_path / "release-manifest.json"
    manifest_path.write_text(json.dumps(manifest()), encoding="utf-8")

    with pytest.raises(SystemExit, match="release_run_id does not match"):
        module.resolve_release_image(
            repo="asset-allocation/asset-allocation-control-plane",
            branch="main",
            workflow="release.yml",
            artifact_name="control-plane-release",
            image_repository="asset-allocation-api",
            manifest_path=str(manifest_path),
            run_id=99,
        )
