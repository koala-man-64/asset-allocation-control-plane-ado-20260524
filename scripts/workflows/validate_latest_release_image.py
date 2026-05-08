from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any


_GIT_SHA_PATTERN = re.compile(r"^[a-f0-9]{40}$")
_DIGEST_PATTERN = re.compile(r"^sha256:[a-f0-9]{64}$")


def _fail(message: str) -> None:
    raise SystemExit(message)


def _load_mapping(path: Path, *, label: str) -> dict[str, Any]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        _fail(f"{label} not found: {path}")
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{label} is invalid JSON: {path}: {exc}") from exc

    if not isinstance(loaded, dict):
        _fail(f"{label} must be a JSON object: {path}")
    return loaded


def _require_text(mapping: dict[str, Any], key: str, *, label: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        _fail(f"{label} must contain a non-empty string field '{key}'.")
    return value.strip()


def _version_matrix(manifest: dict[str, Any]) -> dict[str, Any]:
    matrix = manifest.get("version_matrix")
    if not isinstance(matrix, dict):
        _fail("Release manifest must contain object field 'version_matrix'.")
    return matrix


def _manifest_version(manifest: dict[str, Any], manifest_key: str, matrix_key: str) -> str:
    value = manifest.get(manifest_key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    matrix = _version_matrix(manifest)
    matrix_value = matrix.get(matrix_key)
    if not isinstance(matrix_value, str) or not matrix_value.strip():
        _fail(f"Release manifest version_matrix.{matrix_key} must be a non-empty string.")
    return matrix_value.strip()


def _emit_output(key: str, value: str) -> None:
    if "\n" in value or "\r" in value:
        _fail(f"Output '{key}' must not contain newlines.")
    print(f"{key}={value}")


def validate(args: argparse.Namespace) -> None:
    manifest = _load_mapping(args.manifest, label="Release manifest")
    metadata = _load_mapping(args.acr_metadata, label="ACR manifest metadata")

    latest_release_sha = args.latest_release_sha.strip()
    if not _GIT_SHA_PATTERN.fullmatch(latest_release_sha):
        _fail(f"Selected release SHA is invalid: {latest_release_sha!r}.")

    manifest_repo = _require_text(manifest, "repo", label="Release manifest")
    if manifest_repo != args.github_repository:
        _fail(
            "Release manifest repo mismatch: "
            f"expected {args.github_repository!r}, got {manifest_repo!r}."
        )

    manifest_sha = _require_text(manifest, "git_sha", label="Release manifest")
    if manifest_sha != latest_release_sha:
        _fail(
            "Release manifest SHA mismatch: "
            f"selected release is {latest_release_sha}, manifest has {manifest_sha}."
        )

    artifact_kind = _require_text(manifest, "artifact_kind", label="Release manifest")
    if artifact_kind != "container-image":
        _fail(f"Release manifest artifact_kind must be 'container-image', got {artifact_kind!r}.")

    expected_ref = f"{args.acr_login_server}/{args.image_repository}:{latest_release_sha}"
    artifact_ref = _require_text(manifest, "artifact_ref", label="Release manifest")
    if artifact_ref != expected_ref:
        _fail(f"Release manifest artifact_ref mismatch: expected {expected_ref!r}, got {artifact_ref!r}.")

    expected_digest_prefix = f"{args.acr_login_server}/{args.image_repository}@"
    image_digest = _require_text(manifest, "image_digest", label="Release manifest")
    if not image_digest.startswith(expected_digest_prefix):
        _fail(
            "Release manifest image_digest does not point to the expected ACR repository: "
            f"{image_digest!r}."
        )

    digest_value = image_digest.removeprefix(expected_digest_prefix)
    if not _DIGEST_PATTERN.fullmatch(digest_value):
        _fail(f"Release manifest image_digest must use an immutable sha256 digest: {image_digest!r}.")

    metadata_digest = _require_text(metadata, "digest", label="ACR manifest metadata")
    if metadata_digest != digest_value:
        _fail(f"ACR metadata digest mismatch: expected {digest_value}, got {metadata_digest}.")

    tags = metadata.get("tags")
    if not isinstance(tags, list) or latest_release_sha not in {str(tag) for tag in tags}:
        _fail(f"ACR manifest {digest_value} is not tagged with release SHA {latest_release_sha}.")

    contracts_version = _manifest_version(manifest, "contracts_version", "contracts")
    runtime_common_version = _manifest_version(manifest, "runtime_common_version", "runtime_common")
    control_plane_version = _manifest_version(manifest, "control_plane_version", "control_plane")

    if args.event_name == "repository_dispatch":
        dispatch_digest = args.dispatch_image_digest.strip()
        if not dispatch_digest:
            _fail("repository_dispatch client_payload.image_digest is required.")
        if dispatch_digest != image_digest:
            _fail(
                "Stale deploy_runtime digest rejected: "
                f"payload {dispatch_digest}, selected release manifest {image_digest}."
            )

        dispatch_contracts = args.dispatch_contracts_version.strip()
        if dispatch_contracts and dispatch_contracts != contracts_version:
            _fail(
                "deploy_runtime contracts_version does not match selected release manifest: "
                f"payload {dispatch_contracts}, selected release manifest {contracts_version}."
            )
        trigger_source = (
            "repository_dispatch guarded rollback"
            if args.allow_rollback
            else "repository_dispatch release-manifest deploy_runtime"
        )
        reason = args.dispatch_reason.strip()
        if not reason:
            _fail("repository_dispatch client_payload.reason is required.")
    elif args.event_name == "workflow_dispatch":
        trigger_source = "workflow_dispatch guarded rollback" if args.allow_rollback else "workflow_dispatch release_run_id"
        reason = args.manual_reason.strip()
        if not reason:
            _fail("workflow_dispatch deploy reason is required.")
    elif args.event_name == "workflow_run":
        trigger_source = "workflow_run Control Plane Release"
        reason = args.workflow_run_reason.strip()
        if not reason:
            _fail("workflow_run deploy reason is required.")
    else:
        _fail(f"Unsupported deploy trigger: {args.event_name!r}.")

    selected_digest = args.selected_image_digest.strip()
    if selected_digest and selected_digest != image_digest:
        _fail(
            "Selected image does not match selected release manifest: "
            f"selected {selected_digest}, manifest {image_digest}."
        )

    _emit_output("image_digest", image_digest)
    _emit_output("image_source", "guarded-rollback" if args.allow_rollback else "current-main-release")
    _emit_output("contracts_version", contracts_version)
    _emit_output("runtime_common_version", runtime_common_version)
    _emit_output("control_plane_version", control_plane_version)
    _emit_output("artifact_ref", artifact_ref)
    _emit_output("release_run_id", args.latest_release_run_id.strip())
    _emit_output("control_plane_sha", latest_release_sha)
    _emit_output("release_git_sha", latest_release_sha)
    _emit_output("latest_release_run_id", args.latest_release_run_id.strip())
    _emit_output("latest_release_sha", latest_release_sha)
    _emit_output("trigger_source", trigger_source)
    _emit_output("reason", reason)


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate the selected control-plane release image.")
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--acr-metadata", required=True, type=Path)
    parser.add_argument("--github-repository", required=True)
    parser.add_argument("--acr-login-server", required=True)
    parser.add_argument("--image-repository", required=True)
    parser.add_argument("--latest-release-run-id", required=True)
    parser.add_argument("--latest-release-sha", required=True)
    parser.add_argument("--event-name", required=True)
    parser.add_argument("--dispatch-image-digest", default="")
    parser.add_argument("--dispatch-contracts-version", default="")
    parser.add_argument("--dispatch-reason", default="")
    parser.add_argument("--workflow-run-reason", default="")
    parser.add_argument("--manual-reason", default="")
    parser.add_argument("--selected-image-digest", default="")
    parser.add_argument("--allow-rollback", action="store_true")
    args = parser.parse_args()

    try:
        validate(args)
    except SystemExit:
        raise
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
