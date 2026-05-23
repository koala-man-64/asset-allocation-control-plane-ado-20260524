from __future__ import annotations

import io
import json
import os
import re
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx


DEFAULT_AZURE_DEVOPS_API_VERSION = "7.1"
DEFAULT_AZURE_DEVOPS_TIMEOUT_SECONDS = 5.0
DEFAULT_AZURE_DEVOPS_PIPELINE_IDS = tuple(range(1, 22))

PRODUCTION_REPO_PIPELINES: dict[str, dict[str, int]] = {
    "asset-allocation-control-plane": {"release": 8, "deploy": 9},
    "asset-allocation-jobs": {"release": 13, "deploy": 14},
    "asset-allocation-ui": {"release": 17, "deploy": 18},
}

PACKAGE_RELEASE_PIPELINES: dict[str, dict[str, Any]] = {
    "asset-allocation-contracts": {
        "release": 2,
        "artifact": "contracts-release",
        "packageName": "asset-allocation-contracts",
    },
    "asset-allocation-runtime-common": {
        "release": 5,
        "artifact": "runtime-common-release",
        "packageName": "asset-allocation-runtime-common",
    },
}

RELEASE_ARTIFACTS: dict[str, str] = {
    "asset-allocation-contracts": "contracts-release",
    "asset-allocation-runtime-common": "runtime-common-release",
    "asset-allocation-control-plane": "control-plane-release",
    "asset-allocation-jobs": "jobs-release",
    "asset-allocation-ui": "ui-release",
}

PROVENANCE_TAG_ALIASES: dict[str, tuple[str, ...]] = {
    "repo": ("aa_repo", "repo", "asset-allocation/repo"),
    "sourceSha": ("aa_source_sha", "sourceSha", "build.sourceSha"),
    "artifactDigest": ("aa_image_digest", "aa_artifact_digest", "artifactDigest", "imageDigest"),
    "packageVersion": ("aa_package_version", "packageVersion", "package_version"),
    "contractsVersion": ("aa_contracts_version", "contractsVersion", "contracts_version"),
    "runtimeCommonVersion": (
        "aa_runtime_common_version",
        "runtimeCommonVersion",
        "runtime_common_version",
    ),
    "releasePipeline": ("aa_release_pipeline", "releasePipeline"),
    "releaseRunId": ("aa_release_run_id", "releaseRunId"),
    "releaseRunNumber": ("aa_release_run_number", "releaseRunNumber"),
    "deployPipeline": ("aa_deploy_pipeline", "deployPipeline"),
    "deployRunId": ("aa_deploy_run_id", "deployRunId"),
    "deployRunNumber": ("aa_deploy_run_number", "deployRunNumber"),
    "environment": ("aa_environment", "environment"),
}

_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")


@dataclass(frozen=True)
class AzureDevOpsPipelineConfig:
    org_url: str
    project: str
    pat: str
    api_version: str = DEFAULT_AZURE_DEVOPS_API_VERSION
    timeout_seconds: float = DEFAULT_AZURE_DEVOPS_TIMEOUT_SECONDS


class AzureDevOpsPipelineClient:
    def __init__(
        self,
        config: AzureDevOpsPipelineConfig,
        *,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._config = config
        self._client = http_client

    def list_recent_runs(self, *, definition_ids: Sequence[int], top: int = 100) -> list[dict[str, Any]]:
        ids = [str(int(item)) for item in definition_ids if int(item) > 0]
        if not ids:
            return []
        url = f"{self._config.org_url.rstrip('/')}/{self._config.project}/_apis/build/builds"
        params = {
            "definitions": ",".join(ids),
            "$top": str(max(1, min(int(top), 250))),
            "queryOrder": "queueTimeDescending",
            "api-version": self._config.api_version,
        }
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(self._config.timeout_seconds),
            trust_env=False,
            auth=httpx.BasicAuth("", self._config.pat),
        )
        close_client = self._client is None
        try:
            response = client.get(url, params=params)
            response.raise_for_status()
            payload = response.json()
        finally:
            if close_client:
                client.close()

        values = payload.get("value") if isinstance(payload, dict) else None
        return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []

    def get_release_manifest(self, *, run_id: int, artifact_name: str) -> dict[str, Any] | None:
        if run_id <= 0 or not artifact_name.strip():
            return None
        url = f"{self._config.org_url.rstrip('/')}/{self._config.project}/_apis/build/builds/{run_id}/artifacts"
        params = {
            "artifactName": artifact_name,
            "api-version": self._config.api_version,
        }
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(self._config.timeout_seconds),
            trust_env=False,
            auth=httpx.BasicAuth("", self._config.pat),
        )
        close_client = self._client is None
        try:
            response = client.get(url, params=params)
            response.raise_for_status()
            payload = response.json()
            resource = payload.get("resource") if isinstance(payload, dict) else None
            download_url = str(resource.get("downloadUrl") or "").strip() if isinstance(resource, dict) else ""
            if not download_url:
                return None
            artifact_response = client.get(download_url)
            artifact_response.raise_for_status()
            return _release_manifest_from_artifact_bytes(artifact_response.content)
        finally:
            if close_client:
                client.close()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _env_value(env: Mapping[str, str], *names: str) -> str:
    for name in names:
        value = str(env.get(name) or "").strip()
        if value:
            return value
    return ""


def _release_manifest_from_artifact_bytes(content: bytes) -> dict[str, Any] | None:
    if not content:
        return None
    stripped = content.strip()
    if stripped.startswith(b"{"):
        payload = json.loads(stripped.decode("utf-8"))
        return payload if isinstance(payload, dict) else None

    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        candidates = [
            name
            for name in archive.namelist()
            if name.replace("\\", "/").endswith("release-manifest.json")
        ]
        if not candidates:
            return None
        with archive.open(sorted(candidates)[0]) as manifest_file:
            payload = json.loads(manifest_file.read().decode("utf-8"))
            return payload if isinstance(payload, dict) else None


def azure_devops_config_from_env(env: Mapping[str, str] = os.environ) -> AzureDevOpsPipelineConfig | None:
    org_url = _env_value(env, "SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL", "AZURE_DEVOPS_ORG_URL")
    project = _env_value(env, "SYSTEM_STATUS_AZURE_DEVOPS_PROJECT", "AZURE_DEVOPS_PROJECT")
    pat = _env_value(env, "SYSTEM_STATUS_AZURE_DEVOPS_PAT", "AZURE_DEVOPS_EXT_PAT", "AZURE_DEVOPS_PAT")
    if not (org_url and project and pat):
        return None

    timeout_raw = _env_value(env, "SYSTEM_STATUS_AZURE_DEVOPS_TIMEOUT_SECONDS")
    try:
        timeout_seconds = float(timeout_raw) if timeout_raw else DEFAULT_AZURE_DEVOPS_TIMEOUT_SECONDS
    except ValueError:
        timeout_seconds = DEFAULT_AZURE_DEVOPS_TIMEOUT_SECONDS

    api_version = _env_value(env, "SYSTEM_STATUS_AZURE_DEVOPS_API_VERSION") or DEFAULT_AZURE_DEVOPS_API_VERSION
    return AzureDevOpsPipelineConfig(
        org_url=org_url,
        project=project,
        pat=pat,
        api_version=api_version,
        timeout_seconds=timeout_seconds,
    )


def parse_pipeline_definition_ids(raw: str | None) -> tuple[int, ...]:
    if not raw or not raw.strip():
        return DEFAULT_AZURE_DEVOPS_PIPELINE_IDS
    ids: list[int] = []
    seen: set[int] = set()
    for token in raw.split(","):
        value = token.strip()
        if not value:
            continue
        try:
            parsed = int(value)
        except ValueError:
            continue
        if parsed <= 0 or parsed in seen:
            continue
        seen.add(parsed)
        ids.append(parsed)
    return tuple(ids) or DEFAULT_AZURE_DEVOPS_PIPELINE_IDS


def _normalize_run_status(value: Any) -> str:
    text = str(value or "").strip()
    return text if text in {"notStarted", "inProgress", "completed", "cancelling", "postponed"} else "unknown"


def _normalize_run_result(value: Any) -> str:
    text = str(value or "").strip()
    return text if text in {"succeeded", "partiallySucceeded", "failed", "canceled", "skipped"} else "unknown"


def _normalize_sha(value: Any) -> str:
    text = str(value or "").strip()
    return text.lower() if _HEX_SHA_RE.fullmatch(text) else ""


def _to_int_or_none(value: Any) -> int | None:
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _run_url(build: Mapping[str, Any]) -> str:
    links = build.get("_links") if isinstance(build.get("_links"), dict) else {}
    web = links.get("web") if isinstance(links.get("web"), dict) else {}
    href = str(web.get("href") or "").strip()
    return href


def _run_summary_from_build(build: Mapping[str, Any]) -> dict[str, Any]:
    definition = build.get("definition") if isinstance(build.get("definition"), dict) else {}
    pipeline_id = _to_int_or_none(definition.get("id"))
    pipeline_name = str(definition.get("name") or f"pipeline-{pipeline_id or 'unknown'}").strip()
    source_sha = _normalize_sha(build.get("sourceVersion"))
    links = []
    run_url = _run_url(build)
    if run_url:
        links.append({"label": "Pipeline run", "href": run_url})
    return {
        "pipelineId": pipeline_id,
        "pipelineName": pipeline_name,
        "runId": _to_int_or_none(build.get("id")),
        "runNumber": str(build.get("buildNumber") or "").strip() or None,
        "status": _normalize_run_status(build.get("status")),
        "result": _normalize_run_result(build.get("result")),
        "sourceSha": source_sha or None,
        "sourceBranch": str(build.get("sourceBranch") or "").strip() or None,
        "queuedAt": str(build.get("queueTime") or "").strip() or None,
        "startedAt": str(build.get("startTime") or "").strip() or None,
        "finishedAt": str(build.get("finishTime") or "").strip() or None,
        "links": links,
        "warnings": [],
    }


def _latest_successful_runs(builds: Sequence[Mapping[str, Any]]) -> dict[int, dict[str, Any]]:
    latest: dict[int, dict[str, Any]] = {}
    for build in builds:
        summary = _run_summary_from_build(build)
        pipeline_id = summary.get("pipelineId")
        if not isinstance(pipeline_id, int) or pipeline_id in latest:
            continue
        if summary.get("status") == "completed" and summary.get("result") == "succeeded":
            latest[pipeline_id] = summary
    return latest


def _active_pipeline_ids(builds: Sequence[Mapping[str, Any]]) -> set[int]:
    active: set[int] = set()
    for build in builds:
        summary = _run_summary_from_build(build)
        pipeline_id = summary.get("pipelineId")
        if isinstance(pipeline_id, int) and summary.get("status") in {"notStarted", "inProgress", "cancelling", "postponed"}:
            active.add(pipeline_id)
    return active


def _resource_tags(resource: Mapping[str, Any]) -> dict[str, str]:
    raw = resource.get("tags") if isinstance(resource.get("tags"), dict) else {}
    return {str(key): str(value) for key, value in raw.items() if str(key).strip() and value is not None}


def _tag_value(tags: Mapping[str, str], logical_name: str) -> str:
    for tag_name in PROVENANCE_TAG_ALIASES[logical_name]:
        value = str(tags.get(tag_name) or "").strip()
        if value:
            return value
    return ""


def _manifest_version_matrix(manifest: Mapping[str, Any] | None) -> dict[str, str | None]:
    raw = manifest.get("version_matrix") if isinstance(manifest, Mapping) else None
    matrix = raw if isinstance(raw, Mapping) else {}
    return {
        "contracts": _matrix_value(matrix, "contracts"),
        "runtimeCommon": _matrix_value(matrix, "runtime_common", "runtimeCommon"),
        "controlPlane": _matrix_value(matrix, "control_plane", "controlPlane"),
        "jobs": _matrix_value(matrix, "jobs"),
        "ui": _matrix_value(matrix, "ui"),
    }


def _matrix_value(matrix: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = str(matrix.get(key) or "").strip()
        if value:
            return value
    return None


def _manifest_package_version(manifest: Mapping[str, Any] | None) -> str | None:
    if not isinstance(manifest, Mapping):
        return None
    value = str(manifest.get("package_version") or manifest.get("packageVersion") or "").strip()
    return value or None


def _version_matrix_from_tags(*, repo: str, tags: Mapping[str, str]) -> dict[str, str | None]:
    package_version = _tag_value(tags, "packageVersion") or None
    matrix: dict[str, str | None] = {
        "contracts": _tag_value(tags, "contractsVersion") or None,
        "runtimeCommon": _tag_value(tags, "runtimeCommonVersion") or None,
        "controlPlane": None,
        "jobs": None,
        "ui": None,
    }
    if package_version:
        repo_field = {
            "asset-allocation-control-plane": "controlPlane",
            "asset-allocation-jobs": "jobs",
            "asset-allocation-ui": "ui",
        }.get(repo)
        if repo_field:
            matrix[repo_field] = package_version
    return matrix


def _merge_version_matrix(
    primary: Mapping[str, str | None],
    fallback: Mapping[str, str | None],
) -> dict[str, str | None]:
    return {
        "contracts": primary.get("contracts") or fallback.get("contracts"),
        "runtimeCommon": primary.get("runtimeCommon") or fallback.get("runtimeCommon"),
        "controlPlane": primary.get("controlPlane") or fallback.get("controlPlane"),
        "jobs": primary.get("jobs") or fallback.get("jobs"),
        "ui": primary.get("ui") or fallback.get("ui"),
    }


def _manifest_links(manifest: Mapping[str, Any] | None) -> list[dict[str, str]]:
    if not isinstance(manifest, Mapping):
        return []
    artifact_uri = str(manifest.get("artifact_uri") or "").strip()
    if not artifact_uri:
        return []
    return [{"label": "Release artifact", "href": artifact_uri}]


def _infer_repo(resource_name: str, tags: Mapping[str, str]) -> str:
    tagged = _tag_value(tags, "repo")
    if tagged:
        return tagged
    name = resource_name.lower()
    if "ui" in name:
        return "asset-allocation-ui"
    if "control-plane" in name or "api" in name or "broker" in name or "callback" in name:
        return "asset-allocation-control-plane"
    return "asset-allocation-jobs"


def _run_summary_from_tags(
    *,
    tags: Mapping[str, str],
    kind: str,
    pipeline_id: int | None,
    source_sha: str,
) -> dict[str, Any] | None:
    pipeline_name = _tag_value(tags, f"{kind}Pipeline")
    run_id = _to_int_or_none(_tag_value(tags, f"{kind}RunId"))
    run_number = _tag_value(tags, f"{kind}RunNumber")
    if not (pipeline_name or run_id or run_number):
        return None
    return {
        "pipelineId": pipeline_id,
        "pipelineName": pipeline_name or f"{kind}-pipeline",
        "runId": run_id,
        "runNumber": run_number or None,
        "status": "completed",
        "result": "succeeded",
        "sourceSha": source_sha or None,
        "sourceBranch": None,
        "queuedAt": None,
        "startedAt": None,
        "finishedAt": None,
        "links": [],
        "warnings": [],
    }


def _resource_link(resource: Mapping[str, Any], env: Mapping[str, str]) -> list[dict[str, str]]:
    azure_id = str(resource.get("azureId") or "").strip()
    if not azure_id:
        subscription_id = _env_value(env, "SYSTEM_HEALTH_ARM_SUBSCRIPTION_ID")
        resource_group = _env_value(env, "SYSTEM_HEALTH_ARM_RESOURCE_GROUP")
        resource_type = str(resource.get("resourceType") or "").strip()
        resource_name = str(resource.get("name") or "").strip()
        resource_kind = {
            "Microsoft.App/containerApps": "containerApps",
            "Microsoft.App/jobs": "jobs",
        }.get(resource_type)
        if subscription_id and resource_group and resource_kind and resource_name:
            azure_id = (
                f"/subscriptions/{subscription_id}/resourceGroups/{resource_group}"
                f"/providers/Microsoft.App/{resource_kind}/{resource_name}"
            )
    if not azure_id:
        return []
    return [
        {
            "label": "Azure resource",
            "href": f"https://portal.azure.com/#resource{azure_id}/overview",
        }
    ]


def _is_monitored_azure_resource(resource: Mapping[str, Any]) -> bool:
    resource_type = str(resource.get("resourceType") or "").strip()
    return resource_type in {"Microsoft.App/containerApps", "Microsoft.App/jobs"}


def _result_for_resource(
    *,
    resource_status: str,
    live_source_sha: str,
    latest_successful_run: Mapping[str, Any] | None,
    has_active_pipeline: bool,
    tags: Mapping[str, str],
    ado_unavailable: bool,
) -> tuple[str, str, list[str]]:
    warnings: list[str] = []
    if resource_status == "error":
        return "error", "error", ["Live Azure resource health is error."]
    if ado_unavailable:
        return "unavailable", "unavailable", ["Azure DevOps pipeline state is unavailable."]
    if not tags:
        warnings.append("Live resource is missing provenance tags.")
    if not live_source_sha:
        return "partial", "unknown", [*warnings, "Live resource source SHA tag is missing."]
    tagged_release_source = _normalize_sha(tags.get("aa_release_source_sha"))
    if tagged_release_source and tagged_release_source != live_source_sha:
        return "partial", "mismatch", [*warnings, "Live source SHA differs from stamped release source SHA."]
    if has_active_pipeline:
        return "available", "running", warnings
    if not latest_successful_run:
        return "partial", "unknown", [*warnings, "No latest successful release pipeline run was available."]
    latest_source_sha = _normalize_sha(latest_successful_run.get("sourceSha"))
    if not latest_source_sha:
        return "partial", "unknown", [*warnings, "Latest successful pipeline run has no source SHA."]
    if latest_source_sha == live_source_sha:
        return "available", "consistent", warnings
    return "available", "stale", [
        *warnings,
        f"Live source SHA {live_source_sha[:12]} differs from latest successful run {latest_source_sha[:12]}.",
    ]


def _empty_summary() -> dict[str, int]:
    return {
        "totalResources": 0,
        "consistent": 0,
        "stale": 0,
        "mismatch": 0,
        "running": 0,
        "unknown": 0,
        "unavailable": 0,
        "error": 0,
    }


def _summary_for(resources: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    summary = _empty_summary()
    summary["totalResources"] = len(resources)
    for resource in resources:
        result = str(resource.get("result") or "unknown")
        if result in summary:
            summary[result] += 1
        else:
            summary["unknown"] += 1
    return summary


def _aggregate_result(summary: Mapping[str, int]) -> str:
    if summary.get("error", 0) > 0:
        return "error"
    if summary.get("mismatch", 0) > 0:
        return "mismatch"
    if summary.get("stale", 0) > 0:
        return "stale"
    if summary.get("running", 0) > 0:
        return "running"
    if summary.get("unavailable", 0) > 0:
        return "unavailable"
    if summary.get("unknown", 0) > 0 or summary.get("totalResources", 0) == 0:
        return "unknown"
    return "consistent"


def _release_manifest_for_repo(
    *,
    ado_client: Any | None,
    repo: str,
    run_id: int | None,
    cache: dict[tuple[str, int], dict[str, Any] | None],
) -> dict[str, Any] | None:
    artifact_name = RELEASE_ARTIFACTS.get(repo)
    if ado_client is None or not artifact_name or not run_id:
        return None
    cache_key = (artifact_name, run_id)
    if cache_key not in cache:
        getter = getattr(ado_client, "get_release_manifest", None)
        if callable(getter):
            try:
                cache[cache_key] = getter(run_id=run_id, artifact_name=artifact_name)
            except Exception:
                cache[cache_key] = None
        else:
            cache[cache_key] = None
    return cache[cache_key]


def _latest_package_versions(
    *,
    latest_successful: Mapping[int, Mapping[str, Any]],
    ado_client: Any | None,
    checked_at: str,
    manifest_cache: dict[tuple[str, int], dict[str, Any] | None],
) -> list[dict[str, Any]]:
    packages: list[dict[str, Any]] = []
    for repo, config in PACKAGE_RELEASE_PIPELINES.items():
        release_pipeline_id = int(config["release"])
        latest_run = latest_successful.get(release_pipeline_id)
        run_id = _to_int_or_none(latest_run.get("runId")) if latest_run else None
        manifest = _release_manifest_for_repo(
            ado_client=ado_client,
            repo=repo,
            run_id=run_id,
            cache=manifest_cache,
        )
        warnings: list[str] = []
        if not latest_run:
            warnings.append(f"No latest successful {repo} release run was available.")
        elif manifest is None:
            warnings.append(
                f"release-manifest.json was unavailable for {repo} release run {run_id}."
            )

        version = _manifest_package_version(manifest)
        version_matrix = _manifest_version_matrix(manifest)
        if repo == "asset-allocation-contracts" and version and not version_matrix.get("contracts"):
            version_matrix["contracts"] = version
        if repo == "asset-allocation-runtime-common" and version and not version_matrix.get("runtimeCommon"):
            version_matrix["runtimeCommon"] = version

        packages.append(
            {
                "repo": repo,
                "packageName": str(config["packageName"]),
                "version": version,
                "versionMatrix": version_matrix,
                "releaseRun": latest_run,
                "checkedAt": checked_at,
                "links": _manifest_links(manifest),
                "warnings": warnings,
            }
        )
    return packages


def collect_deployment_provenance(
    *,
    resources: Sequence[Mapping[str, Any]],
    checked_at: str | None = None,
    env: Mapping[str, str] = os.environ,
    ado_client: Any | None = None,
) -> dict[str, Any]:
    checked_at_value = checked_at or _utc_now_iso()
    errors: list[str] = []
    warnings: list[str] = []
    monitored_resources = [resource for resource in resources if _is_monitored_azure_resource(resource)]

    if not (_env_value(env, "SYSTEM_HEALTH_ARM_SUBSCRIPTION_ID") and _env_value(env, "SYSTEM_HEALTH_ARM_RESOURCE_GROUP")):
        errors.append(
            "Azure ARM resource provenance is unavailable: set SYSTEM_HEALTH_ARM_SUBSCRIPTION_ID and SYSTEM_HEALTH_ARM_RESOURCE_GROUP."
        )

    definition_ids = parse_pipeline_definition_ids(env.get("SYSTEM_STATUS_AZURE_DEVOPS_PIPELINE_IDS"))
    builds: list[dict[str, Any]] = []
    ado_unavailable = False
    if ado_client is None:
        ado_config = azure_devops_config_from_env(env)
        if ado_config is None:
            ado_unavailable = True
            errors.append(
                "Azure DevOps pipeline state is unavailable: set SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL, SYSTEM_STATUS_AZURE_DEVOPS_PROJECT, and SYSTEM_STATUS_AZURE_DEVOPS_PAT."
            )
        else:
            ado_client = AzureDevOpsPipelineClient(ado_config)

    if ado_client is not None:
        try:
            builds = ado_client.list_recent_runs(definition_ids=definition_ids, top=120)
        except Exception as exc:
            ado_unavailable = True
            errors.append(f"Azure DevOps pipeline state is unavailable: {exc}")

    latest_successful = _latest_successful_runs(builds)
    active_pipeline_ids = _active_pipeline_ids(builds)
    manifest_cache: dict[tuple[str, int], dict[str, Any] | None] = {}
    latest_packages = _latest_package_versions(
        latest_successful=latest_successful,
        ado_client=ado_client,
        checked_at=checked_at_value,
        manifest_cache=manifest_cache,
    )
    rows: list[dict[str, Any]] = []

    for resource in monitored_resources:
        tags = _resource_tags(resource)
        resource_name = str(resource.get("name") or "").strip()
        repo = _infer_repo(resource_name, tags)
        pipeline_config = PRODUCTION_REPO_PIPELINES.get(repo, {})
        release_pipeline_id = pipeline_config.get("release")
        deploy_pipeline_id = pipeline_config.get("deploy")
        live_source_sha = _normalize_sha(_tag_value(tags, "sourceSha"))
        latest_run = latest_successful.get(release_pipeline_id or 0) or latest_successful.get(
            deploy_pipeline_id or 0
        )
        package_version = _tag_value(tags, "packageVersion") or None
        version_matrix = _version_matrix_from_tags(repo=repo, tags=tags)
        tagged_release_run_id = _to_int_or_none(_tag_value(tags, "releaseRunId"))
        manifest_run_id = tagged_release_run_id
        if manifest_run_id is None and latest_run and latest_run.get("sourceSha") == (live_source_sha or None):
            manifest_run_id = _to_int_or_none(latest_run.get("runId"))
        release_manifest = _release_manifest_for_repo(
            ado_client=ado_client,
            repo=repo,
            run_id=manifest_run_id,
            cache=manifest_cache,
        )
        if release_manifest is not None:
            package_version = package_version or _manifest_package_version(release_manifest)
            version_matrix = _merge_version_matrix(
                version_matrix,
                _manifest_version_matrix(release_manifest),
            )
        has_active_pipeline = any(
            pipeline_id in active_pipeline_ids
            for pipeline_id in (release_pipeline_id, deploy_pipeline_id)
            if isinstance(pipeline_id, int)
        )
        row_status, result, row_warnings = _result_for_resource(
            resource_status=str(resource.get("status") or ""),
            live_source_sha=live_source_sha,
            latest_successful_run=latest_run,
            has_active_pipeline=has_active_pipeline,
            tags=tags,
            ado_unavailable=ado_unavailable,
        )
        if (
            manifest_run_id
            and release_manifest is None
            and not package_version
            and not any(value for value in version_matrix.values())
        ):
            row_warnings = [
                *row_warnings,
                f"release-manifest.json was unavailable for {repo} release run {manifest_run_id}.",
            ]
        release_run = _run_summary_from_tags(
            tags=tags,
            kind="release",
            pipeline_id=release_pipeline_id,
            source_sha=live_source_sha,
        )
        deploy_run = _run_summary_from_tags(
            tags=tags,
            kind="deploy",
            pipeline_id=deploy_pipeline_id,
            source_sha=live_source_sha,
        )
        rows.append(
            {
                "resourceName": resource_name,
                "resourceType": str(resource.get("resourceType") or "unknown"),
                "environment": _tag_value(tags, "environment") or "prod",
                "repo": repo,
                "packageVersion": package_version,
                "versionMatrix": version_matrix,
                "artifactDigest": _tag_value(tags, "artifactDigest") or None,
                "sourceSha": live_source_sha or None,
                "releaseRun": release_run,
                "deployRun": deploy_run,
                "latestSuccessfulRun": latest_run,
                "status": row_status,
                "result": result,
                "checkedAt": checked_at_value,
                "links": _resource_link(resource, env),
                "warnings": row_warnings,
            }
        )

    if not rows and not errors:
        warnings.append("No monitored Azure Container Apps or Container App Jobs were present in system health resources.")

    summary = _summary_for(rows)
    result = _aggregate_result(summary)
    if errors and not rows:
        status = "unavailable"
        result = "unavailable"
    elif errors:
        status = "partial"
    elif any(row.get("status") == "partial" for row in rows):
        status = "partial"
    else:
        status = "available"

    return {
        "checkedAt": checked_at_value,
        "status": status,
        "result": result,
        "summary": summary,
        "latestPackages": latest_packages,
        "resources": rows,
        "links": [],
        "warnings": warnings,
        "errors": errors,
    }
