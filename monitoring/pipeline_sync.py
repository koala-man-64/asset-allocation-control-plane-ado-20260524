from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence
from urllib.parse import quote

import httpx


DEFAULT_AZURE_DEVOPS_API_VERSION = "7.1"
DEFAULT_AZURE_DEVOPS_TIMEOUT_SECONDS = 5.0
DEFAULT_PIPELINE_FAMILY_PREFIX = "asset-allocation-"
DEFAULT_PIPELINE_DEFINITION_TOP = 250
DEFAULT_PIPELINE_RUN_TOP = 250

_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_ACTIVE_RUN_STATUSES = {"notStarted", "inProgress", "cancelling", "postponed"}
_FAILED_RUN_RESULTS = {"failed", "canceled", "partiallySucceeded"}
_PENDING_APPROVAL_STATES = {"pending", "inprogress", "inProgress"}
_KNOWN_REPOS = (
    "asset-allocation-contracts",
    "asset-allocation-runtime-common",
    "asset-allocation-control-plane",
    "asset-allocation-jobs",
    "asset-allocation-ui",
)


@dataclass(frozen=True)
class AzureDevOpsPipelineSyncConfig:
    org_url: str
    project: str
    pat: str
    api_version: str = DEFAULT_AZURE_DEVOPS_API_VERSION
    timeout_seconds: float = DEFAULT_AZURE_DEVOPS_TIMEOUT_SECONDS


class AzureDevOpsPipelineSyncClient:
    def __init__(
        self,
        config: AzureDevOpsPipelineSyncConfig,
        *,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._config = config
        self._client = http_client

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any | None = None,
        api_version: str | None = None,
    ) -> dict[str, Any]:
        url = f"{self._config.org_url.rstrip('/')}/{self._config.project}{path}"
        request_params = dict(params or {})
        request_params["api-version"] = api_version or self._config.api_version
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(self._config.timeout_seconds),
            trust_env=False,
            auth=httpx.BasicAuth("", self._config.pat),
        )
        close_client = self._client is None
        try:
            response = client.request(method, url, params=request_params, json=json_body)
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                detail = _http_error_detail(response)
                message = f"{response.status_code} {response.reason_phrase} for {response.url}"
                if detail:
                    message = f"{message}: {detail}"
                raise RuntimeError(message) from exc
            payload = response.json()
        finally:
            if close_client:
                client.close()
        return payload if isinstance(payload, dict) else {}

    def list_definitions(
        self,
        *,
        name_prefix: str = DEFAULT_PIPELINE_FAMILY_PREFIX,
        top: int = DEFAULT_PIPELINE_DEFINITION_TOP,
    ) -> list[dict[str, Any]]:
        payload = self._request_json(
            "GET",
            "/_apis/build/definitions",
            params={
                "$top": str(max(1, min(int(top), 1000))),
                "includeAllProperties": "true",
                "queryOrder": "definitionNameAscending",
            },
        )
        values = payload.get("value") if isinstance(payload, dict) else None
        definitions = [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []
        prefix = str(name_prefix or "").strip().lower()
        if not prefix:
            return definitions
        return [
            definition
            for definition in definitions
            if str(definition.get("name") or "").strip().lower().startswith(prefix)
        ]

    def get_definition(self, *, definition_id: int) -> dict[str, Any]:
        return self._request_json("GET", f"/_apis/build/definitions/{int(definition_id)}")

    def list_recent_runs(
        self,
        *,
        definition_ids: Sequence[int],
        top: int = DEFAULT_PIPELINE_RUN_TOP,
    ) -> list[dict[str, Any]]:
        ids = [str(int(item)) for item in definition_ids if int(item) > 0]
        if not ids:
            return []
        payload = self._request_json(
            "GET",
            "/_apis/build/builds",
            params={
                "definitions": ",".join(ids),
                "$top": str(max(1, min(int(top), 1000))),
                "queryOrder": "queueTimeDescending",
            },
        )
        values = payload.get("value") if isinstance(payload, dict) else None
        return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []

    def get_build(self, *, build_id: int) -> dict[str, Any]:
        return self._request_json("GET", f"/_apis/build/builds/{int(build_id)}")

    def get_build_timeline(self, *, build_id: int) -> dict[str, Any]:
        return self._request_json("GET", f"/_apis/build/builds/{int(build_id)}/timeline")

    def list_pipeline_approvals(
        self,
        *,
        approval_ids: Sequence[str] | None = None,
        state: str | None = None,
        top: int = 100,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "$expand": "steps",
            "top": str(max(1, min(int(top), 100))),
        }
        cleaned_ids = [str(item or "").strip() for item in approval_ids or [] if str(item or "").strip()]
        if cleaned_ids:
            params["approvalIds"] = ",".join(cleaned_ids)
        if state:
            params["state"] = str(state).strip()
        payload = self._request_json("GET", "/_apis/pipelines/approvals", params=params)
        values = payload.get("value") if isinstance(payload, dict) else None
        return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []

    def approve_pipeline_approval(
        self,
        *,
        approval_id: str,
        comment: str | None = None,
    ) -> dict[str, Any]:
        approval_id_text = str(approval_id or "").strip()
        if not approval_id_text:
            raise ValueError("Azure DevOps pipeline approval id is required.")
        body = [
            {
                "approvalId": approval_id_text,
                "status": "approved",
                "comment": str(comment or "Approved from System Status.").strip(),
            }
        ]
        return self._request_json("PATCH", "/_apis/pipelines/approvals", json_body=body)

    def queue_pipeline(
        self,
        *,
        pipeline_id: int,
        source_branch: str | None = None,
        repository_id: str | None = None,
        repository_name: str | None = None,
        repository_type: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"definition": {"id": int(pipeline_id)}}
        if source_branch:
            body["sourceBranch"] = str(source_branch).strip()
        repository: dict[str, Any] = {}
        if repository_id:
            repository["id"] = str(repository_id).strip()
        if repository_name:
            repository["name"] = str(repository_name).strip()
        if repository_type:
            repository["type"] = str(repository_type).strip()
        if repository:
            body["repository"] = repository
        return self._request_json("POST", "/_apis/build/builds", json_body=body)

    def cancel_run(self, *, run_id: int) -> dict[str, Any]:
        return self._request_json(
            "PATCH",
            f"/_apis/build/builds/{int(run_id)}",
            json_body={"status": "cancelling"},
        )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _env_value(env: Mapping[str, str], *names: str) -> str:
    for name in names:
        value = str(env.get(name) or "").strip()
        if value:
            return value
    return ""


def azure_devops_pipeline_sync_config_from_env(
    env: Mapping[str, str] = os.environ,
) -> AzureDevOpsPipelineSyncConfig | None:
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
    return AzureDevOpsPipelineSyncConfig(
        org_url=org_url,
        project=project,
        pat=pat,
        api_version=api_version,
        timeout_seconds=timeout_seconds,
    )


def _http_error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return " ".join(response.text.strip().split())
    if not isinstance(payload, dict):
        return ""
    for key in ("message", "Message", "detail", "error", "error_description"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return " ".join(value.strip().split())
    value = payload.get("value")
    if isinstance(value, str) and value.strip():
        return " ".join(value.strip().split())
    return ""


def _to_int_or_none(value: Any) -> int | None:
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _normalize_sha(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if _HEX_SHA_RE.fullmatch(text) else ""


def _normalize_run_status(value: Any) -> str:
    text = str(value or "").strip()
    return text if text in {"notStarted", "inProgress", "completed", "cancelling", "postponed"} else "unknown"


def _normalize_run_result(value: Any) -> str:
    text = str(value or "").strip()
    return text if text in {"succeeded", "partiallySucceeded", "failed", "canceled", "skipped"} else "unknown"


def _normalize_stage_status(value: Any) -> str:
    text = str(value or "").strip()
    if text == "inProgress":
        return "running"
    if text in {"succeeded", "failed", "canceled", "skipped", "running", "pending"}:
        return text
    if text in {"notStarted", "postponed"}:
        return "pending"
    return "unknown"


def _normalize_pipeline_approval_status(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text == "timedout":
        return "skipped"
    return text if text in {"pending", "approved", "rejected", "skipped"} else "unknown"


def _web_href(item: Mapping[str, Any]) -> str:
    links = item.get("_links") if isinstance(item.get("_links"), Mapping) else {}
    web = links.get("web") if isinstance(links.get("web"), Mapping) else {}
    return str(web.get("href") or "").strip()


def _project_web_url(env: Mapping[str, str]) -> str:
    org_url = _env_value(env, "SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL", "AZURE_DEVOPS_ORG_URL")
    project = _env_value(env, "SYSTEM_STATUS_AZURE_DEVOPS_PROJECT", "AZURE_DEVOPS_PROJECT")
    if not (org_url and project):
        return ""
    return f"{org_url.rstrip('/')}/{quote(project, safe='')}"


def _pipeline_web_url(definition: Mapping[str, Any], *, env: Mapping[str, str]) -> str:
    existing = _web_href(definition)
    if existing:
        return existing
    project_url = _project_web_url(env)
    pipeline_id = _definition_id(definition)
    if not (project_url and pipeline_id):
        return ""
    return f"{project_url}/_build?definitionId={pipeline_id}"


def _build_web_url(build: Mapping[str, Any], *, env: Mapping[str, str]) -> str:
    existing = _web_href(build)
    if existing:
        return existing
    project_url = _project_web_url(env)
    build_id = _to_int_or_none(build.get("id"))
    if not (project_url and build_id):
        return ""
    return f"{project_url}/_build/results?buildId={build_id}&view=results"


def _definition_id(definition: Mapping[str, Any]) -> int | None:
    return _to_int_or_none(definition.get("id"))


def _definition_name(definition: Mapping[str, Any]) -> str:
    pipeline_id = _definition_id(definition)
    return str(definition.get("name") or f"pipeline-{pipeline_id or 'unknown'}").strip()


def _definition_path(definition: Mapping[str, Any]) -> str | None:
    path = str(definition.get("path") or "").strip()
    return path or None


def _definition_repository(definition: Mapping[str, Any]) -> Mapping[str, Any]:
    repository = definition.get("repository")
    return repository if isinstance(repository, Mapping) else {}


def _definition_default_branch(definition: Mapping[str, Any]) -> str | None:
    repository = _definition_repository(definition)
    branch = str(repository.get("defaultBranch") or definition.get("defaultBranch") or "").strip()
    return branch or None


def _is_pipeline_family_definition(definition: Mapping[str, Any]) -> bool:
    return _definition_name(definition).lower().startswith(DEFAULT_PIPELINE_FAMILY_PREFIX)


def _infer_repo_from_text(value: str) -> str:
    text = str(value or "").strip().lower()
    for repo in _KNOWN_REPOS:
        if text.startswith(repo) or repo in text:
            return repo
    return ""


def _infer_repo(definition: Mapping[str, Any], build: Mapping[str, Any] | None = None) -> str:
    for source in (
        _definition_repository(definition),
        build.get("repository") if isinstance(build, Mapping) and isinstance(build.get("repository"), Mapping) else {},
    ):
        for key in ("name", "fullName", "id"):
            repo = _infer_repo_from_text(str(source.get(key) or ""))
            if repo:
                return repo
    repo = _infer_repo_from_text(_definition_name(definition))
    if repo:
        return repo
    return "asset-allocation"


def _pipeline_type(definition: Mapping[str, Any]) -> str:
    name = _definition_name(definition).lower()
    path = str(definition.get("path") or "").strip().lower()
    text = f"{name} {path}"
    if "rollback" in text:
        return "rollback"
    if "security" in text or "pip-audit" in text or "audit" in text:
        return "security"
    if "compatibility" in text or "compat" in text:
        return "compatibility"
    if "governance" in text or "image-governance" in text:
        return "governance"
    if "release" in text:
        return "release"
    if "deploy" in text:
        return "deploy"
    if re.search(r"(^|[-_\s])ci($|[-_\s])", text) or "validate" in text:
        return "ci"
    return "other"


def _run_links(build: Mapping[str, Any], *, env: Mapping[str, str]) -> list[dict[str, str]]:
    href = _build_web_url(build, env=env)
    return [{"label": "Pipeline run", "href": href}] if href else []


def _definition_links(definition: Mapping[str, Any], *, env: Mapping[str, str]) -> list[dict[str, str]]:
    href = _pipeline_web_url(definition, env=env)
    return [{"label": "Pipeline", "href": href}] if href else []


def _run_summary_from_build(build: Mapping[str, Any], *, env: Mapping[str, str]) -> dict[str, Any]:
    definition = build.get("definition") if isinstance(build.get("definition"), Mapping) else {}
    pipeline_id = _to_int_or_none(definition.get("id"))
    pipeline_name = str(definition.get("name") or f"pipeline-{pipeline_id or 'unknown'}").strip()
    source_sha = _normalize_sha(build.get("sourceVersion"))
    reason = str(build.get("reason") or "").strip()
    return {
        "pipelineId": pipeline_id,
        "pipelineName": pipeline_name,
        "runId": _to_int_or_none(build.get("id")),
        "runNumber": str(build.get("buildNumber") or "").strip() or None,
        "status": _normalize_run_status(build.get("status")),
        "result": _normalize_run_result(build.get("result")),
        "reason": reason or None,
        "sourceSha": source_sha or None,
        "sourceBranch": str(build.get("sourceBranch") or "").strip() or None,
        "queuedAt": str(build.get("queueTime") or "").strip() or None,
        "startedAt": str(build.get("startTime") or "").strip() or None,
        "finishedAt": str(build.get("finishTime") or "").strip() or None,
        "links": _run_links(build, env=env),
        "warnings": [],
    }


def _run_sort_key(build: Mapping[str, Any]) -> tuple[str, int]:
    timestamp = (
        str(build.get("queueTime") or "").strip()
        or str(build.get("startTime") or "").strip()
        or str(build.get("finishTime") or "").strip()
    )
    return timestamp, _to_int_or_none(build.get("id")) or 0


def _definition_builds(
    builds: Sequence[Mapping[str, Any]],
    *,
    pipeline_id: int,
) -> list[Mapping[str, Any]]:
    matching = []
    for build in builds:
        definition = build.get("definition") if isinstance(build.get("definition"), Mapping) else {}
        if _to_int_or_none(definition.get("id")) == pipeline_id:
            matching.append(build)
    return sorted(matching, key=_run_sort_key, reverse=True)


def _timeline_records(timeline: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    records = timeline.get("records") if isinstance(timeline, Mapping) else None
    return [record for record in records if isinstance(record, Mapping)] if isinstance(records, list) else []


def _stage_result_from_record(record: Mapping[str, Any]) -> str:
    result = str(record.get("result") or "").strip()
    state = str(record.get("state") or "").strip()
    normalized_result = _normalize_stage_status(result)
    if normalized_result != "unknown":
        return normalized_result
    if state in {"inProgress"}:
        return "running"
    if state in {"pending", "notStarted", "postponed"}:
        return "pending"
    return _normalize_stage_status(state)


def _failed_stages_from_timeline(
    build: Mapping[str, Any],
    *,
    timeline: Mapping[str, Any],
    env: Mapping[str, str],
) -> list[dict[str, Any]]:
    build_id = _to_int_or_none(build.get("id"))
    if build_id is None:
        return []
    definition = build.get("definition") if isinstance(build.get("definition"), Mapping) else {}
    pipeline_id = _to_int_or_none(definition.get("id"))
    pipeline_name = str(definition.get("name") or "").strip() or "Pipeline"
    run_name = str(build.get("buildNumber") or "").strip() or None
    links = _run_links(build, env=env)
    stages: list[dict[str, Any]] = []
    for record in _timeline_records(timeline):
        record_type = str(record.get("type") or "").strip().lower()
        if record_type not in {"stage", "phase"}:
            continue
        result = _stage_result_from_record(record)
        if result not in {"failed", "canceled"}:
            continue
        name = str(record.get("name") or record.get("identifier") or "Pipeline stage").strip()
        action = {
            "kind": "retry-stage",
            "label": "Retry stage",
            "href": _build_web_url(build, env=env) or None,
            "pipelineId": pipeline_id,
            "runId": build_id,
            "stageName": name,
            "links": links,
        }
        stages.append(
            {
                "name": name,
                "status": result,
                "result": result,
                "runId": build_id,
                "runName": run_name,
                "pipelineName": pipeline_name,
                "approval": None,
                "action": action,
                "links": links,
                "warnings": [],
            }
        )
    return stages


def _approval_id_from_timeline_record(record: Mapping[str, Any]) -> str:
    for key in ("identifier", "approvalId", "id"):
        value = str(record.get(key) or "").strip()
        if value:
            return value
    return ""


def _is_pending_approval_timeline_record(record: Mapping[str, Any]) -> bool:
    record_type = str(record.get("type") or "").strip().lower()
    state = str(record.get("state") or "").strip()
    result = str(record.get("result") or "").strip()
    if record_type != "checkpoint.approval":
        return False
    if state not in _PENDING_APPROVAL_STATES:
        return False
    return result not in {"succeeded", "failed", "canceled", "cancelled", "skipped"}


def _identity_unique_name(identity: Mapping[str, Any]) -> str:
    return str(identity.get("uniqueName") or identity.get("mailAddress") or identity.get("id") or "").strip()


def _assigned_approver(approval: Mapping[str, Any]) -> Mapping[str, Any]:
    steps = approval.get("steps") if isinstance(approval.get("steps"), list) else []
    for step in steps:
        if not isinstance(step, Mapping):
            continue
        status = _normalize_pipeline_approval_status(step.get("status"))
        assigned = step.get("assignedApprover") if isinstance(step.get("assignedApprover"), Mapping) else {}
        if status == "pending" and assigned:
            return assigned
    for step in steps:
        if not isinstance(step, Mapping):
            continue
        assigned = step.get("assignedApprover") if isinstance(step.get("assignedApprover"), Mapping) else {}
        if assigned:
            return assigned
    return {}


def _pending_approvals_from_timeline(
    build: Mapping[str, Any],
    *,
    timeline: Mapping[str, Any],
    approvals_by_id: Mapping[str, Mapping[str, Any]],
    env: Mapping[str, str],
) -> list[dict[str, Any]]:
    build_id = _to_int_or_none(build.get("id"))
    if build_id is None:
        return []
    definition = build.get("definition") if isinstance(build.get("definition"), Mapping) else {}
    pipeline_id = _to_int_or_none(definition.get("id"))
    links = _run_links(build, env=env)
    approvals: list[dict[str, Any]] = []
    for record in _timeline_records(timeline):
        if not _is_pending_approval_timeline_record(record):
            continue
        approval_id = _approval_id_from_timeline_record(record)
        record_name = str(record.get("name") or "Pipeline approval").strip()
        if not approval_id:
            continue
        approval = approvals_by_id.get(approval_id, {})
        if approval and _normalize_pipeline_approval_status(approval.get("status")) != "pending":
            continue
        approver = _assigned_approver(approval)
        action = {
            "kind": "approve-check",
            "label": "Approve check",
            "href": _build_web_url(build, env=env) or None,
            "pipelineId": pipeline_id,
            "runId": build_id,
            "approvalId": approval_id,
            "links": links,
        }
        approvals.append(
            {
                "approvalId": approval_id,
                "status": "pending",
                "approverDisplayName": str(approver.get("displayName") or "").strip() or None,
                "approverUniqueName": _identity_unique_name(approver) or None,
                "instructions": str(approval.get("instructions") or "").strip() or None,
                "reason": str(record.get("message") or record_name or "Pipeline gate is waiting.").strip(),
                "action": action,
                "links": links,
            }
        )
    return approvals


def _approval_ids_from_timeline(timeline: Mapping[str, Any]) -> list[str]:
    ids: list[str] = []
    seen: set[str] = set()
    for record in _timeline_records(timeline):
        if not _is_pending_approval_timeline_record(record):
            continue
        approval_id = _approval_id_from_timeline_record(record)
        if approval_id and approval_id not in seen:
            seen.add(approval_id)
            ids.append(approval_id)
    return ids


def _action(
    *,
    kind: str,
    label: str,
    pipeline_id: int | None,
    href: str | None = None,
    run_id: int | None = None,
    stage_name: str | None = None,
    approval_id: str | None = None,
    disabled_reason: str | None = None,
    links: Sequence[Mapping[str, str]] = (),
) -> dict[str, Any]:
    return {
        "kind": kind,
        "label": label,
        "href": href,
        "disabledReason": disabled_reason,
        "pipelineId": pipeline_id,
        "runId": run_id,
        "stageName": stage_name,
        "approvalId": approval_id,
        "links": [dict(link) for link in links if isinstance(link, Mapping) and link.get("href")],
    }


def _row_actions(
    *,
    definition: Mapping[str, Any],
    latest_build: Mapping[str, Any] | None,
    active_builds: Sequence[Mapping[str, Any]],
    failed_stages: Sequence[Mapping[str, Any]],
    pending_approvals: Sequence[Mapping[str, Any]],
    env: Mapping[str, str],
) -> list[dict[str, Any]]:
    pipeline_id = _definition_id(definition)
    links = _definition_links(definition, env=env)
    href = links[0]["href"] if links else None
    actions = [
        _action(kind="open", label="Open pipeline", pipeline_id=pipeline_id, href=href, links=links),
        _action(kind="queue", label="Queue pipeline", pipeline_id=pipeline_id, href=href, links=links),
    ]
    first_active = active_builds[0] if active_builds else None
    if first_active is not None:
        run_id = _to_int_or_none(first_active.get("id"))
        run_links = _run_links(first_active, env=env)
        actions.append(
            _action(
                kind="cancel",
                label="Cancel run",
                pipeline_id=pipeline_id,
                run_id=run_id,
                href=run_links[0]["href"] if run_links else None,
                links=run_links,
            )
        )

    if latest_build is not None:
        latest_summary = _run_summary_from_build(latest_build, env=env)
        if latest_summary.get("status") == "completed" and latest_summary.get("result") in _FAILED_RUN_RESULTS:
            run_links = _run_links(latest_build, env=env)
            actions.append(
                _action(
                    kind="retry-run",
                    label="Retry run",
                    pipeline_id=pipeline_id,
                    run_id=_to_int_or_none(latest_build.get("id")),
                    href=run_links[0]["href"] if run_links else None,
                    links=run_links,
                )
            )

    if failed_stages:
        stage = failed_stages[0]
        stage_action = stage.get("action") if isinstance(stage.get("action"), Mapping) else None
        if stage_action:
            actions.append(dict(stage_action))

    if pending_approvals:
        approval = pending_approvals[0]
        approval_action = approval.get("action") if isinstance(approval.get("action"), Mapping) else None
        if approval_action:
            actions.append(dict(approval_action))

    return actions


def _empty_summary() -> dict[str, int]:
    return {
        "totalPipelines": 0,
        "healthy": 0,
        "running": 0,
        "failed": 0,
        "pendingApprovals": 0,
        "blocked": 0,
        "unknown": 0,
        "unavailable": 0,
        "error": 0,
    }


def _row_bucket(row: Mapping[str, Any]) -> str:
    if row.get("errors"):
        return "error"
    pending = row.get("pendingApprovals")
    if isinstance(pending, list) and pending:
        return "pendingApprovals"
    failed = row.get("failedStages")
    if isinstance(failed, list) and failed:
        return "failed"
    active = row.get("activeRuns")
    if isinstance(active, list) and active:
        return "running"
    latest = row.get("latestRun") if isinstance(row.get("latestRun"), Mapping) else {}
    if not latest:
        return "unknown"
    if latest.get("status") == "completed" and latest.get("result") == "succeeded":
        return "healthy"
    if latest.get("status") in _ACTIVE_RUN_STATUSES:
        return "running"
    if latest.get("result") in _FAILED_RUN_RESULTS:
        return "failed"
    return "unknown"


def _summary_for(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    summary = _empty_summary()
    summary["totalPipelines"] = len(rows)
    for row in rows:
        bucket = _row_bucket(row)
        if bucket == "pendingApprovals":
            summary["pendingApprovals"] += len(row.get("pendingApprovals") or [])
            summary["blocked"] += 1
        elif bucket in summary:
            summary[bucket] += 1
        else:
            summary["unknown"] += 1
    return summary


def _aggregate_result(summary: Mapping[str, int]) -> str:
    if summary.get("error", 0) > 0:
        return "error"
    if summary.get("blocked", 0) > 0 or summary.get("pendingApprovals", 0) > 0:
        return "blocked"
    if summary.get("failed", 0) > 0:
        return "attention"
    if summary.get("running", 0) > 0:
        return "running"
    if summary.get("unavailable", 0) > 0:
        return "unavailable"
    if summary.get("unknown", 0) > 0 or summary.get("totalPipelines", 0) == 0:
        return "unknown"
    return "healthy"


def _approval_details_by_id(
    *,
    ado_client: Any,
    approval_ids: Sequence[str],
) -> tuple[dict[str, Mapping[str, Any]], list[str]]:
    warnings: list[str] = []
    if not approval_ids:
        return {}, warnings
    try:
        approvals = ado_client.list_pipeline_approvals(
            approval_ids=approval_ids,
            state="pending",
            top=len(approval_ids),
        )
    except Exception as exc:
        return {}, [f"Pipeline approval details are unavailable: {exc}"]
    by_id = {
        str(approval.get("id") or "").strip(): approval
        for approval in approvals
        if isinstance(approval, Mapping) and str(approval.get("id") or "").strip()
    }
    return by_id, warnings


def collect_pipeline_sync(
    *,
    checked_at: str | None = None,
    env: Mapping[str, str] = os.environ,
    ado_client: Any | None = None,
) -> dict[str, Any]:
    checked_at_value = checked_at or _utc_now_iso()
    errors: list[str] = []
    warnings: list[str] = []

    if ado_client is None:
        ado_config = azure_devops_pipeline_sync_config_from_env(env)
        if ado_config is None:
            return {
                "checkedAt": checked_at_value,
                "status": "unavailable",
                "result": "unavailable",
                "summary": _empty_summary(),
                "pipelines": [],
                "links": [],
                "warnings": [],
                "errors": [
                    "Azure DevOps pipeline sync is unavailable: set "
                    "SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL, SYSTEM_STATUS_AZURE_DEVOPS_PROJECT, "
                    "and SYSTEM_STATUS_AZURE_DEVOPS_PAT."
                ],
            }
        ado_client = AzureDevOpsPipelineSyncClient(ado_config)

    try:
        definitions = ado_client.list_definitions(
            name_prefix=DEFAULT_PIPELINE_FAMILY_PREFIX,
            top=DEFAULT_PIPELINE_DEFINITION_TOP,
        )
    except Exception as exc:
        return {
            "checkedAt": checked_at_value,
            "status": "unavailable",
            "result": "unavailable",
            "summary": _empty_summary(),
            "pipelines": [],
            "links": [],
            "warnings": [],
            "errors": [f"Azure DevOps pipeline definitions are unavailable: {exc}"],
        }

    definitions = [
        definition for definition in definitions if isinstance(definition, Mapping) and _is_pipeline_family_definition(definition)
    ]
    definition_ids = [pipeline_id for pipeline_id in (_definition_id(item) for item in definitions) if pipeline_id]
    builds: list[Mapping[str, Any]] = []
    if definition_ids:
        try:
            builds = ado_client.list_recent_runs(definition_ids=definition_ids, top=DEFAULT_PIPELINE_RUN_TOP)
        except Exception as exc:
            errors.append(f"Azure DevOps pipeline runs are unavailable: {exc}")

    rows: list[dict[str, Any]] = []
    for definition in definitions:
        pipeline_id = _definition_id(definition)
        if pipeline_id is None:
            warnings.append(f"Skipped pipeline definition without id: {_definition_name(definition)}")
            continue
        matching_builds = _definition_builds(builds, pipeline_id=pipeline_id)
        latest_build = matching_builds[0] if matching_builds else None
        latest_run = _run_summary_from_build(latest_build, env=env) if latest_build is not None else None
        active_builds = [
            build
            for build in matching_builds
            if _normalize_run_status(build.get("status")) in _ACTIVE_RUN_STATUSES
        ][:5]
        active_runs = [_run_summary_from_build(build, env=env) for build in active_builds]
        failed_stages: list[dict[str, Any]] = []
        pending_approvals: list[dict[str, Any]] = []
        row_warnings: list[str] = []
        row_errors: list[str] = []

        timeline_target = latest_build or (active_builds[0] if active_builds else None)
        if timeline_target is not None:
            build_id = _to_int_or_none(timeline_target.get("id"))
            if build_id is not None:
                try:
                    timeline = ado_client.get_build_timeline(build_id=build_id)
                    failed_stages = _failed_stages_from_timeline(timeline_target, timeline=timeline, env=env)
                    approval_ids = _approval_ids_from_timeline(timeline)
                    approvals_by_id, approval_warnings = _approval_details_by_id(
                        ado_client=ado_client,
                        approval_ids=approval_ids,
                    )
                    row_warnings.extend(approval_warnings)
                    pending_approvals = _pending_approvals_from_timeline(
                        timeline_target,
                        timeline=timeline,
                        approvals_by_id=approvals_by_id,
                        env=env,
                    )
                except Exception as exc:
                    row_warnings.append(f"Pipeline timeline is unavailable for run {build_id}: {exc}")

        if latest_run and latest_run.get("status") == "completed" and latest_run.get("result") in _FAILED_RUN_RESULTS:
            if not failed_stages:
                row_warnings.append("Latest run failed but no failed stage evidence was available.")

        links = _definition_links(definition, env=env)
        if latest_build is not None:
            links = [*links, *_run_links(latest_build, env=env)]

        row = {
            "repo": _infer_repo(definition, latest_build),
            "pipelineId": pipeline_id,
            "pipelineName": _definition_name(definition),
            "pipelineType": _pipeline_type(definition),
            "definitionPath": _definition_path(definition),
            "defaultBranch": _definition_default_branch(definition),
            "latestRun": latest_run,
            "activeRuns": active_runs,
            "failedStages": failed_stages,
            "pendingApprovals": pending_approvals,
            "actions": _row_actions(
                definition=definition,
                latest_build=latest_build,
                active_builds=active_builds,
                failed_stages=failed_stages,
                pending_approvals=pending_approvals,
                env=env,
            ),
            "links": links,
            "warnings": row_warnings,
            "errors": row_errors,
        }
        rows.append(row)

    if not rows and not errors:
        warnings.append("No asset-allocation Azure DevOps pipeline definitions were discovered.")

    summary = _summary_for(rows)
    result = _aggregate_result(summary)
    if errors and not rows:
        status = "unavailable"
        result = "unavailable"
    elif errors or any(row.get("errors") for row in rows) or any(row.get("warnings") for row in rows):
        status = "partial"
    else:
        status = "available"

    return {
        "checkedAt": checked_at_value,
        "status": status,
        "result": result,
        "summary": summary,
        "pipelines": rows,
        "links": [],
        "warnings": warnings,
        "errors": errors,
    }
