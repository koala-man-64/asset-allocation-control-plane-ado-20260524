from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from typing import Any


MANIFEST_NAME = "release-manifest.json"
IMAGE_DIGEST_PATTERN = re.compile(
    r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$"
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Resolve and verify a release image digest from a local Gitea release manifest."
    )
    parser.add_argument("--repo", required=True, help="Repository slug, for example owner/repo.")
    parser.add_argument("--branch", required=True, help="Expected release branch.")
    parser.add_argument("--workflow", default="release.yml", help=argparse.SUPPRESS)
    parser.add_argument("--artifact", required=True, help=argparse.SUPPRESS)
    parser.add_argument("--manifest-path", default=os.getenv("RELEASE_MANIFEST_PATH", ""))
    parser.add_argument("--image-repository", required=True, help="Expected container image repository name.")
    parser.add_argument("--run-id", type=int, help="Expected release run id recorded in the manifest.")
    parser.add_argument("--expected-digest", help="Expected image digest to verify against the release manifest.")
    parser.add_argument("--expected-git-sha", help="Expected release git SHA to verify against the release manifest.")
    parser.add_argument("--allow-rollback", action="store_true", help="Allow an older verified release manifest.")
    parser.add_argument("--max-age-days", type=int, default=14, help="Maximum rollback release age.")
    parser.add_argument("--actions-output", help="Optional Actions output file path.")
    return parser.parse_args()


def read_release_manifest(manifest_path: str | Path) -> dict[str, Any]:
    path = Path(manifest_path)
    if not path.is_file():
        raise SystemExit(f"{MANIFEST_NAME} was not found at {path}")
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise SystemExit(f"{MANIFEST_NAME} did not contain a JSON object")
    return loaded


def release_artifact(**_kwargs: object) -> dict[str, Any]:
    raise SystemExit(
        "Remote Actions artifact lookup is disabled for local Gitea. Pass --manifest-path with a checked-out "
        "release-manifest.json artifact."
    )


def parse_actions_timestamp(value: str, *, label: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SystemExit(f"{label} is not a valid ISO-8601 timestamp: {value}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def require_manifest_fields(manifest: dict[str, Any]) -> None:
    required = {
        "artifact_kind",
        "repo",
        "git_sha",
        "artifact_ref",
        "image_digest",
        "release_run_id",
        "release_run_attempt",
        "created_at",
    }
    missing = sorted(name for name in required if not str(manifest.get(name) or "").strip())
    if missing:
        raise SystemExit(f"{MANIFEST_NAME} is missing required fields: {', '.join(missing)}")


def validate_image_digest(image_digest: str, *, image_repository: str) -> None:
    if not IMAGE_DIGEST_PATTERN.fullmatch(image_digest):
        raise SystemExit("release image_digest must be a fully-qualified image@sha256:<64 hex> reference")
    image_without_digest = image_digest.split("@", 1)[0]
    if not image_without_digest.endswith(f"/{image_repository}"):
        raise SystemExit(f"release image_digest does not point to repository {image_repository}")


def manifest_text(manifest: dict[str, Any], key: str, *matrix_keys: str) -> str:
    value = manifest.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    matrix = manifest.get("version_matrix")
    if isinstance(matrix, dict):
        for matrix_key in matrix_keys:
            matrix_value = matrix.get(matrix_key)
            if isinstance(matrix_value, str) and matrix_value.strip():
                return matrix_value.strip()
    return ""


def validate_manifest(
    *,
    manifest: dict[str, Any],
    run: dict[str, Any] | None = None,
    repo: str,
    branch: str,
    current_branch_sha: str,
    image_repository: str,
    expected_digest: str | None,
    expected_git_sha: str | None,
    allow_rollback: bool,
    max_age_days: int,
) -> dict[str, str]:
    require_manifest_fields(manifest)

    if str(manifest["artifact_kind"]) != "container-image":
        raise SystemExit(f"{MANIFEST_NAME} did not describe a container-image artifact")
    if str(manifest["repo"]) != repo:
        raise SystemExit(f"{MANIFEST_NAME} repo did not match the current repository")

    run_id = str(manifest["release_run_id"]).strip()
    run_attempt = str(manifest["release_run_attempt"]).strip()
    if run is not None:
        if str(run.get("id") or "").strip() and str(run.get("id")).strip() != run_id:
            raise SystemExit(f"{MANIFEST_NAME} release_run_id did not match the selected workflow run")
        if str(run.get("run_attempt") or "").strip() and str(run.get("run_attempt")).strip() != run_attempt:
            raise SystemExit(f"{MANIFEST_NAME} release_run_attempt did not match the selected workflow run")
        release_branch = str(run.get("head_branch") or "").strip()
        if release_branch and release_branch != branch:
            raise SystemExit(f"Selected release run is for branch {release_branch}, expected {branch}")
        run_head_sha = str(run.get("head_sha") or "").strip()
        if run_head_sha and str(manifest["git_sha"]).strip() != run_head_sha:
            raise SystemExit(f"{MANIFEST_NAME} git_sha did not match the selected workflow run")

    release_git_sha = str(manifest["git_sha"]).strip()
    if expected_git_sha and release_git_sha != expected_git_sha:
        raise SystemExit(f"{MANIFEST_NAME} git_sha does not match the requested git SHA")
    if not allow_rollback and release_git_sha != current_branch_sha:
        raise SystemExit(
            f"Selected release {release_git_sha} does not match current {branch} HEAD {current_branch_sha}"
        )

    created_at = str(manifest["created_at"]).strip()
    created = parse_actions_timestamp(created_at, label=f"{MANIFEST_NAME} created_at")
    if allow_rollback and datetime.now(timezone.utc) - created > timedelta(days=max_age_days):
        raise SystemExit(f"Rollback release run {run_id} is older than {max_age_days} days")

    image_digest = str(manifest["image_digest"]).strip()
    validate_image_digest(image_digest, image_repository=image_repository)
    if expected_digest and image_digest != expected_digest:
        raise SystemExit(f"{MANIFEST_NAME} image_digest does not match the requested digest")

    artifact_ref = str(manifest["artifact_ref"]).strip()
    if not artifact_ref or "@" in artifact_ref:
        raise SystemExit(f"{MANIFEST_NAME} artifact_ref must be the release tag image reference")

    return {
        "image_digest": image_digest,
        "image_source": "guarded-rollback" if allow_rollback else "current-main-release",
        "release_artifact": MANIFEST_NAME,
        "release_branch": branch,
        "control_plane_sha": release_git_sha,
        "release_git_sha": release_git_sha,
        "release_run_id": run_id,
        "release_run_attempt": run_attempt,
        "release_created_at": created_at,
        "release_run_url": "",
        "contracts_version": manifest_text(manifest, "contracts_version", "contracts"),
        "runtime_common_version": manifest_text(manifest, "runtime_common_version", "runtime_common"),
        "control_plane_version": manifest_text(manifest, "control_plane_version", "control_plane"),
    }


def resolve_release_image(
    *,
    repo: str,
    branch: str,
    workflow: str,
    artifact_name: str,
    image_repository: str,
    manifest_path: str | None = None,
    run_id: int | None = None,
    expected_digest: str | None = None,
    expected_git_sha: str | None = None,
    allow_rollback: bool = False,
    max_age_days: int = 14,
) -> dict[str, str]:
    del workflow, artifact_name
    if not manifest_path:
        raise SystemExit(
            "Local Gitea release artifact lookup by run id is not implemented. Pass --manifest-path with the "
            "release-manifest.json artifact."
        )

    manifest = read_release_manifest(manifest_path)
    manifest_run_id = str(manifest.get("release_run_id") or "").strip()
    if run_id is not None and manifest_run_id != str(run_id):
        raise SystemExit(f"{MANIFEST_NAME} release_run_id does not match the requested run id")
    if allow_rollback and not (expected_digest and expected_git_sha):
        raise SystemExit("Guarded rollback requires expected_digest and expected_git_sha")

    release_git_sha = str(manifest.get("git_sha") or "").strip()
    current_branch_sha = expected_git_sha or release_git_sha
    return validate_manifest(
        manifest=manifest,
        run={
            "id": manifest_run_id,
            "run_attempt": str(manifest.get("release_run_attempt") or "").strip(),
            "head_branch": branch,
            "head_sha": release_git_sha,
            "created_at": str(manifest.get("created_at") or "").strip(),
        },
        repo=repo,
        branch=branch,
        current_branch_sha=current_branch_sha,
        image_repository=image_repository,
        expected_digest=expected_digest,
        expected_git_sha=expected_git_sha,
        allow_rollback=allow_rollback,
        max_age_days=max_age_days,
    )


def emit_outputs(outputs: dict[str, str], actions_output: str | None) -> None:
    if actions_output:
        output_path = Path(actions_output)
        with output_path.open("a", encoding="utf-8") as handle:
            for key, value in outputs.items():
                handle.write(f"{key}={value}\n")
        return

    for key, value in outputs.items():
        print(f"{key}={value}")


def main() -> None:
    args = parse_args()
    outputs = resolve_release_image(
        repo=args.repo,
        branch=args.branch,
        workflow=args.workflow,
        artifact_name=args.artifact,
        image_repository=args.image_repository,
        manifest_path=args.manifest_path,
        run_id=args.run_id,
        expected_digest=args.expected_digest,
        expected_git_sha=args.expected_git_sha,
        allow_rollback=args.allow_rollback,
        max_age_days=args.max_age_days,
    )
    emit_outputs(outputs, args.actions_output)


if __name__ == "__main__":
    main()
