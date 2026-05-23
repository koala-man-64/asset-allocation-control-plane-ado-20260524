from __future__ import annotations

import json
import logging
import math
import os
import re
import sys
from datetime import datetime, timezone
from types import ModuleType
from typing import Any, Dict, List, Literal, Optional, Sequence

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from api.service.dependencies import get_settings, get_system_health_cache
from monitoring.arm_client import ArmConfig, AzureArmClient
from monitoring.control_plane import (
    CATALOG_BACKED_STATUS_VIEW_JOB_NAMES,
    STATUS_VIEW_OPERATIONAL_JOB_NAMES,
    collect_jobs_and_executions,
    describe_arm_exception,
    merge_container_app_job_names,
    resolve_container_app_job_names,
)
from monitoring.deployment_provenance import collect_deployment_provenance
from monitoring.pipeline_sync import collect_pipeline_sync
from monitoring.pull_request_sync import collect_pull_request_sync
from monitoring.system_health import DEFAULT_SYSTEM_HEALTH_JOB_EXECUTIONS_PER_JOB, collect_system_health_snapshot
from monitoring.system_health_modules.env_config import _env_int_or_default
from monitoring.ttl_cache import TtlCache

from .domain_metadata import DomainMetadataSnapshotResponse, _build_domain_metadata_snapshot_payload

logger = logging.getLogger("asset-allocation.api.system.status_read")
_DEPLOYMENT_PROVENANCE_CACHE = TtlCache[Dict[str, Any]](ttl_seconds=60.0)
_PULL_REQUEST_SYNC_CACHE = TtlCache[Dict[str, Any]](ttl_seconds=60.0)
_PIPELINE_SYNC_CACHE = TtlCache[Dict[str, Any]](ttl_seconds=60.0)


def _runtime_attr(runtime: ModuleType, name: str) -> Any:
    return getattr(runtime, name)


def _system_attr(name: str, default: Any) -> Any:
    system_module = sys.modules.get("api.endpoints.system")
    if system_module is None:
        return default
    return getattr(system_module, name, default)


def _compat_export(name: str, target: Any) -> Any:
    def _wrapper(*args: Any, **kwargs: Any) -> Any:
        resolved = _system_attr(name, target)
        if resolved is _wrapper:
            resolved = target
        return resolved(*args, **kwargs)

    _wrapper.__name__ = getattr(target, "__name__", name)
    _wrapper.__doc__ = getattr(target, "__doc__", None)
    _wrapper.__module__ = __name__
    return _wrapper


def _sanitize_system_health_json_value(value: Any) -> tuple[Any, int]:
    if value is None or isinstance(value, (str, bool)):
        return value, 0

    if isinstance(value, int):
        return value, 0

    if isinstance(value, float):
        return (value, 0) if math.isfinite(value) else (None, 1)

    if isinstance(value, dict):
        sanitized: Dict[Any, Any] = {}
        replacements = 0
        for key, item in value.items():
            sanitized_item, item_replacements = _sanitize_system_health_json_value(item)
            sanitized[key] = sanitized_item
            replacements += item_replacements
        return sanitized, replacements

    if isinstance(value, (list, tuple)):
        sanitized_items: List[Any] = []
        replacements = 0
        for item in value:
            sanitized_item, item_replacements = _sanitize_system_health_json_value(item)
            sanitized_items.append(sanitized_item)
            replacements += item_replacements
        return sanitized_items, replacements

    try:
        if hasattr(value, "isoformat") and callable(value.isoformat):
            return value.isoformat(), 0
    except Exception:
        pass

    try:
        coerced = value.item() if hasattr(value, "item") and callable(value.item) else value
    except Exception:
        coerced = value

    if coerced is not value:
        return _sanitize_system_health_json_value(coerced)

    return value, 0


def _resolve_system_health_payload(
    request: Request,
    *,
    refresh: bool,
) -> tuple[Dict[str, Any], bool, bool]:
    settings_fn = _system_attr("get_settings", get_settings)
    system_health_cache_fn = _system_attr("get_system_health_cache", get_system_health_cache)
    collect_system_health_snapshot_fn = _system_attr(
        "collect_system_health_snapshot",
        collect_system_health_snapshot,
    )
    module_logger = _system_attr("logger", logger)

    settings = settings_fn(request)

    include_ids = False
    if settings.auth_required:
        raw_env = os.environ.get("SYSTEM_HEALTH_VERBOSE_IDS")
        raw = raw_env.strip().lower() if raw_env else ""
        include_ids = raw in {"1", "true", "t", "yes", "y", "on"}

    cache: TtlCache[Dict[str, Any]] = system_health_cache_fn(request)

    def _refresh() -> Dict[str, Any]:
        return collect_system_health_snapshot_fn(include_resource_ids=include_ids)

    try:
        result = cache.get(_refresh, force_refresh=bool(refresh))
    except Exception as exc:
        module_logger.exception("System health cache refresh failed.")
        raise HTTPException(status_code=503, detail=f"System health unavailable: {exc}") from exc

    payload: Dict[str, Any] = dict(result.value or {})
    request_id = request.headers.get("x-request-id", "")
    module_logger.info(
        "System health payload ready: cache_hit=%s refresh_error=%s layers=%s alerts=%s resources=%s recent_jobs=%s",
        result.cache_hit,
        bool(result.refresh_error),
        len(payload.get("dataLayers") or []),
        len(payload.get("alerts") or []),
        len(payload.get("resources") or []),
        len(payload.get("recentJobs") or []),
    )
    recent_runs_preview: list[str] = []
    for run in (payload.get("recentJobs") or [])[:10]:
        if not isinstance(run, dict):
            continue
        job_name = str(run.get("jobName") or "").strip() or "?"
        status = str(run.get("status") or "").strip() or "unknown"
        start_time = str(run.get("startTime") or "").strip() or "n/a"
        recent_runs_preview.append(f"{job_name}:{status}@{start_time}")
    if recent_runs_preview:
        module_logger.info("System health recentJobs preview: %s", " | ".join(recent_runs_preview))
    elif payload.get("recentJobs") == []:
        module_logger.warning("System health recentJobs is empty.")

    payload, sanitization_replacements = _sanitize_system_health_json_value(payload)
    if sanitization_replacements:
        module_logger.warning(
            "System health payload sanitized before JSON response: replacements=%s request_id=%s",
            sanitization_replacements,
            request_id,
        )

    return payload, bool(result.cache_hit), bool(result.refresh_error)


def _extract_arm_error_message(response: httpx.Response) -> str:
    """
    Best-effort extraction of a human-friendly error message from ARM responses.

    Some ARM endpoints return a JSON string like:
      "Reason: Bad Request. Body: {\"error\":\"...\",\"success\":false}"
    """

    def _from_mapping(payload: Dict[str, Any]) -> str:
        err = payload.get("error")
        if isinstance(err, dict):
            message = err.get("message") or err.get("Message") or err.get("detail") or err.get("details")
            if isinstance(message, str) and message.strip():
                return message.strip()
            code = err.get("code") or err.get("Code")
            if isinstance(code, str) and code.strip():
                return code.strip()
            return json.dumps(err, ensure_ascii=False)
        if isinstance(err, str) and err.strip():
            return err.strip()
        message = payload.get("message") or payload.get("Message")
        if isinstance(message, str) and message.strip():
            return message.strip()
        return json.dumps(payload, ensure_ascii=False)

    def _from_text(text: str) -> str:
        cleaned = (text or "").strip()
        if not cleaned:
            return ""
        match = re.search(r"Body:\s*(\{.*\})\s*$", cleaned)
        if match:
            fragment = match.group(1)
            try:
                nested = json.loads(fragment)
            except json.JSONDecodeError:
                return cleaned
            if isinstance(nested, dict):
                return _from_mapping(nested)
            if isinstance(nested, str) and nested.strip():
                return nested.strip()
            return fragment
        return cleaned

    try:
        payload = response.json()
    except Exception:
        return _from_text(response.text)

    if isinstance(payload, dict):
        return _from_mapping(payload)
    if isinstance(payload, str):
        return _from_text(payload)
    return _from_text(response.text)


def _normalize_job_name_key(value: Any) -> str:
    return str(value or "").strip().lower()


def _status_view_domain_job_names(
    system_health_payload: Dict[str, Any],
    *,
    additional_job_names: Sequence[str] = (),
) -> List[str]:
    names: List[str] = []
    seen: set[str] = set()

    def add_job_name(raw: Any) -> None:
        job_name = str(raw or "").strip()
        if not job_name:
            return
        key = _normalize_job_name_key(job_name)
        if not key or key in seen:
            return
        seen.add(key)
        names.append(job_name)

    for layer in system_health_payload.get("dataLayers") or []:
        if not isinstance(layer, dict):
            continue
        for domain in layer.get("domains") or []:
            if not isinstance(domain, dict):
                continue
            add_job_name(domain.get("jobName"))

    for job_name in additional_job_names:
        add_job_name(job_name)

    return names


def _merge_live_job_resources(
    existing_resources: Sequence[Dict[str, Any]],
    live_resources: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    existing_by_key = {
        _normalize_job_name_key(resource.get("name")): resource
        for resource in existing_resources
        if isinstance(resource, dict)
        and str(resource.get("resourceType") or "").strip() == "Microsoft.App/jobs"
        and _normalize_job_name_key(resource.get("name"))
    }
    target_keys = {
        _normalize_job_name_key(resource.get("name"))
        for resource in live_resources
        if isinstance(resource, dict)
        and str(resource.get("resourceType") or "").strip() == "Microsoft.App/jobs"
        and _normalize_job_name_key(resource.get("name"))
    }

    merged: List[Dict[str, Any]] = []
    for resource in existing_resources:
        if not isinstance(resource, dict):
            continue
        resource_type = str(resource.get("resourceType") or "").strip()
        resource_key = _normalize_job_name_key(resource.get("name"))
        if resource_type == "Microsoft.App/jobs" and resource_key in target_keys:
            continue
        merged.append(dict(resource))

    for live_resource in live_resources:
        if not isinstance(live_resource, dict):
            continue
        resource_key = _normalize_job_name_key(live_resource.get("name"))
        merged_resource = dict(live_resource)
        existing_resource = existing_by_key.get(resource_key)
        if existing_resource:
            if existing_resource.get("signals") and not merged_resource.get("signals"):
                merged_resource["signals"] = existing_resource["signals"]
            if isinstance(existing_resource.get("tags"), dict):
                live_tags = merged_resource.get("tags")
                if isinstance(live_tags, dict):
                    merged_resource["tags"] = {**existing_resource["tags"], **live_tags}
                elif not live_tags:
                    merged_resource["tags"] = existing_resource["tags"]
        merged.append(merged_resource)
    return merged


def _same_job_run(left: Dict[str, Any], right: Dict[str, Any]) -> bool:
    job_names_match = _normalize_job_name_key(left.get("jobName")) == _normalize_job_name_key(
        right.get("jobName")
    )

    left_execution_name = str(left.get("executionName") or "").strip()
    right_execution_name = str(right.get("executionName") or "").strip()
    left_start_time = str(left.get("startTime") or "").strip()
    right_start_time = str(right.get("startTime") or "").strip()

    execution_names_match = bool(
        left_execution_name and right_execution_name and left_execution_name == right_execution_name
    )
    start_times_match = bool(left_start_time and right_start_time and left_start_time == right_start_time)

    return job_names_match and (
        execution_names_match or (not (left_execution_name and right_execution_name) and start_times_match)
    )


def _merge_live_job_runs(
    existing_runs: Sequence[Dict[str, Any]],
    live_runs: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    merged: List[Dict[str, Any]] = [dict(run) for run in existing_runs if isinstance(run, dict)]

    for live_run in live_runs:
        if not isinstance(live_run, dict):
            continue
        if not _normalize_job_name_key(live_run.get("jobName")):
            continue

        filtered = [run for run in merged if not _same_job_run(run, live_run)]
        filtered.insert(0, dict(live_run))
        merged = filtered

    merged.sort(key=lambda run: str(run.get("startTime") or ""), reverse=True)
    return merged


def _deployment_provenance_ttl_seconds() -> float:
    raw = os.environ.get("SYSTEM_STATUS_DEPLOYMENT_PROVENANCE_TTL_SECONDS")
    try:
        ttl = float(raw.strip()) if raw else 60.0
    except ValueError:
        ttl = 60.0
    return max(5.0, min(ttl, 600.0))


def get_deployment_provenance_cache() -> TtlCache[Dict[str, Any]]:
    _DEPLOYMENT_PROVENANCE_CACHE.set_ttl_seconds(_deployment_provenance_ttl_seconds())
    return _DEPLOYMENT_PROVENANCE_CACHE


def _pull_request_sync_ttl_seconds() -> float:
    raw = os.environ.get("SYSTEM_STATUS_PULL_REQUEST_SYNC_TTL_SECONDS")
    try:
        ttl = float(raw.strip()) if raw else 60.0
    except ValueError:
        ttl = 60.0
    return max(5.0, min(ttl, 600.0))


def get_pull_request_sync_cache() -> TtlCache[Dict[str, Any]]:
    _PULL_REQUEST_SYNC_CACHE.set_ttl_seconds(_pull_request_sync_ttl_seconds())
    return _PULL_REQUEST_SYNC_CACHE


def _pipeline_sync_ttl_seconds() -> float:
    raw = os.environ.get("SYSTEM_STATUS_PIPELINE_SYNC_TTL_SECONDS")
    try:
        ttl = float(raw.strip()) if raw else 60.0
    except ValueError:
        ttl = 60.0
    return max(5.0, min(ttl, 600.0))


def get_pipeline_sync_cache() -> TtlCache[Dict[str, Any]]:
    _PIPELINE_SYNC_CACHE.set_ttl_seconds(_pipeline_sync_ttl_seconds())
    return _PIPELINE_SYNC_CACHE


def _resolve_deployment_provenance_payload(
    system_health_payload: Dict[str, Any],
    *,
    refresh: bool,
) -> tuple[Dict[str, Any], bool, bool]:
    collect_deployment_provenance_fn = _system_attr(
        "collect_deployment_provenance",
        collect_deployment_provenance,
    )
    utc_timestamp = _system_attr("_utc_timestamp", lambda: datetime.now(timezone.utc).isoformat())
    deployment_provenance_cache_fn = _system_attr(
        "get_deployment_provenance_cache",
        get_deployment_provenance_cache,
    )

    cache = deployment_provenance_cache_fn()

    def _refresh() -> Dict[str, Any]:
        return collect_deployment_provenance_fn(
            resources=system_health_payload.get("resources") or [],
            checked_at=utc_timestamp(),
        )

    result = cache.get(_refresh, force_refresh=bool(refresh))
    payload = dict(result.value or {})
    if result.refresh_error:
        warnings = list(payload.get("warnings") or [])
        warnings.append(f"Deployment provenance refresh failed; serving cached payload: {result.refresh_error}")
        payload["warnings"] = warnings
    return payload, bool(result.cache_hit), bool(result.refresh_error)


def _resolve_pull_request_sync_payload(
    *,
    refresh: bool,
) -> tuple[Dict[str, Any], bool, bool]:
    collect_pull_request_sync_fn = _system_attr(
        "collect_pull_request_sync",
        collect_pull_request_sync,
    )
    utc_timestamp = _system_attr("_utc_timestamp", lambda: datetime.now(timezone.utc).isoformat())
    pull_request_sync_cache_fn = _system_attr(
        "get_pull_request_sync_cache",
        get_pull_request_sync_cache,
    )

    cache = pull_request_sync_cache_fn()

    def _refresh() -> Dict[str, Any]:
        return collect_pull_request_sync_fn(checked_at=utc_timestamp())

    result = cache.get(_refresh, force_refresh=bool(refresh))
    payload = dict(result.value or {})
    if result.refresh_error:
        warnings = list(payload.get("warnings") or [])
        warnings.append(f"Pull request sync refresh failed; serving cached payload: {result.refresh_error}")
        payload["warnings"] = warnings
    return payload, bool(result.cache_hit), bool(result.refresh_error)


def _resolve_pipeline_sync_payload(
    *,
    refresh: bool,
) -> tuple[Dict[str, Any], bool, bool]:
    collect_pipeline_sync_fn = _system_attr(
        "collect_pipeline_sync",
        collect_pipeline_sync,
    )
    utc_timestamp = _system_attr("_utc_timestamp", lambda: datetime.now(timezone.utc).isoformat())
    pipeline_sync_cache_fn = _system_attr(
        "get_pipeline_sync_cache",
        get_pipeline_sync_cache,
    )

    cache = pipeline_sync_cache_fn()

    def _refresh() -> Dict[str, Any]:
        return collect_pipeline_sync_fn(checked_at=utc_timestamp())

    result = cache.get(_refresh, force_refresh=bool(refresh))
    payload = dict(result.value or {})
    if result.refresh_error:
        warnings = list(payload.get("warnings") or [])
        warnings.append(f"Pipeline sync refresh failed; serving cached payload: {result.refresh_error}")
        payload["warnings"] = warnings
    return payload, bool(result.cache_hit), bool(result.refresh_error)


def _normalize_identity_token(value: Any) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _viewer_identity_hints(auth_context: Any | None) -> dict[str, set[str]]:
    claims = auth_context.claims if auth_context is not None and isinstance(getattr(auth_context, "claims", None), dict) else {}
    unique_names = {
        _normalize_identity_token(item)
        for item in (
            getattr(auth_context, "subject", None),
            claims.get("preferred_username"),
            claims.get("email"),
            claims.get("upn"),
        )
        if _normalize_identity_token(item)
    }
    display_names = {
        _normalize_identity_token(item)
        for item in (
            claims.get("name"),
            claims.get("display_name"),
        )
        if _normalize_identity_token(item)
    }
    return {
        "uniqueNames": unique_names,
        "displayNames": display_names,
    }


def _reviewer_matches_viewer(reviewer: Dict[str, Any], viewer_hints: dict[str, set[str]]) -> bool:
    reviewer_unique = _normalize_identity_token(reviewer.get("uniqueName"))
    reviewer_display = _normalize_identity_token(reviewer.get("displayName"))
    return (
        bool(reviewer_unique and reviewer_unique in viewer_hints.get("uniqueNames", set()))
        or bool(reviewer_display and reviewer_display in viewer_hints.get("displayNames", set()))
    )


def _reviewer_vote_label(value: Any) -> str:
    try:
        vote = int(str(value).strip())
    except (TypeError, ValueError):
        return "unknown"
    if vote >= 10:
        return "approved"
    if vote >= 5:
        return "approved-with-suggestions"
    if vote <= -10:
        return "rejected"
    if vote < 0:
        return "waiting"
    if vote == 0:
        return "not-voted"
    return "unknown"


def _pending_reviewers(reviewers: list[Dict[str, Any]]) -> list[Dict[str, Any]]:
    required = [
        reviewer
        for reviewer in reviewers
        if not bool(reviewer.get("hasDeclined"))
        and bool(reviewer.get("isRequired"))
        and int(reviewer.get("vote") or 0) < 10
    ]
    if required:
        return required
    return [
        reviewer
        for reviewer in reviewers
        if not bool(reviewer.get("hasDeclined")) and int(reviewer.get("vote") or 0) < 10
    ]


def _project_pull_request_approval(
    row: Dict[str, Any],
    *,
    viewer_hints: dict[str, set[str]],
) -> Dict[str, Any] | None:
    reviewers = [item for item in row.get("_reviewers") or [] if isinstance(item, dict)]
    if not reviewers:
        return None

    pending = _pending_reviewers(reviewers)
    pr_href = ""
    for link in row.get("links") or []:
        if isinstance(link, dict) and str(link.get("href") or "").strip():
            pr_href = str(link.get("href") or "").strip()
            break

    if pending:
        matching_pending = next(
            (reviewer for reviewer in pending if _reviewer_matches_viewer(reviewer, viewer_hints)),
            None,
        )
        selected = matching_pending or pending[0]
        selected_name = str(selected.get("displayName") or selected.get("uniqueName") or "another reviewer").strip()
        viewer_can_approve = matching_pending is not None
        reason = (
            "Minimum reviewer policy is waiting on your vote."
            if viewer_can_approve
            else f"Minimum reviewer policy is waiting on {selected_name}."
        )
        action = {
            "kind": "approve",
            "label": "Approve pull request",
            "href": pr_href or None,
            "disabledReason": None if viewer_can_approve else reason,
            "links": [{"label": "Pull request", "href": pr_href}] if pr_href else [],
        }
        return {
            "requiresUserApproval": True,
            "reviewerDisplayName": selected.get("displayName"),
            "reviewerUniqueName": selected.get("uniqueName"),
            "vote": _reviewer_vote_label(selected.get("vote")),
            "reason": reason,
            "action": action,
            "links": list(selected.get("links") or []),
        }

    approved = next(
        (
            reviewer
            for reviewer in reviewers
            if int(reviewer.get("vote") or 0) >= 10 and not bool(reviewer.get("hasDeclined"))
        ),
        reviewers[0],
    )
    return {
        "requiresUserApproval": False,
        "reviewerDisplayName": approved.get("displayName"),
        "reviewerUniqueName": approved.get("uniqueName"),
        "vote": _reviewer_vote_label(approved.get("vote")),
        "reason": "No pending approvals reported.",
        "action": None,
        "links": list(approved.get("links") or []),
    }


def _project_pull_request_sync_payload_for_viewer(
    payload: Dict[str, Any],
    *,
    viewer_hints: dict[str, set[str]],
) -> Dict[str, Any]:
    rows = payload.get("pullRequests") if isinstance(payload.get("pullRequests"), list) else []
    projected_rows: List[Dict[str, Any]] = []
    approval_required = 0
    failed_stage_count = 0

    for row in rows:
        if not isinstance(row, dict):
            continue
        projected = dict(row)
        approval = _project_pull_request_approval(projected, viewer_hints=viewer_hints)
        if approval is not None:
            projected["approval"] = approval
        projected.pop("_reviewers", None)
        stages = projected.get("stages")
        if isinstance(stages, list):
            failed_stage_count += len(stages)
        if approval and approval.get("requiresUserApproval"):
            approval_required += 1
        projected_rows.append(projected)

    summary = dict(payload.get("summary") or {})
    summary["approvalRequired"] = approval_required
    summary["failedStages"] = failed_stage_count
    next_payload = dict(payload)
    next_payload["summary"] = summary
    next_payload["pullRequests"] = projected_rows
    return next_payload


def _overlay_live_domain_job_runtime(system_health_payload: Dict[str, Any]) -> Dict[str, Any]:
    split_csv = _system_attr("_split_csv", lambda raw: [item.strip() for item in (raw or "").split(",") if item.strip()])
    utc_timestamp = _system_attr("_utc_timestamp", lambda: datetime.now(timezone.utc).isoformat())
    arm_config_cls = _system_attr("ArmConfig", ArmConfig)
    azure_arm_client = _system_attr("AzureArmClient", AzureArmClient)
    collect_jobs_and_executions_fn = _system_attr("collect_jobs_and_executions", collect_jobs_and_executions)
    resolve_job_names_fn = _system_attr("resolve_container_app_job_names", resolve_container_app_job_names)
    catalog_job_names = _system_attr(
        "CATALOG_BACKED_STATUS_VIEW_JOB_NAMES",
        CATALOG_BACKED_STATUS_VIEW_JOB_NAMES,
    )
    status_view_operational_job_names = _system_attr(
        "STATUS_VIEW_OPERATIONAL_JOB_NAMES",
        STATUS_VIEW_OPERATIONAL_JOB_NAMES,
    )
    merge_job_names = _system_attr("merge_container_app_job_names", merge_container_app_job_names)
    env_int_or_default = _system_attr("_env_int_or_default", _env_int_or_default)
    default_job_executions_per_job = _system_attr(
        "DEFAULT_SYSTEM_HEALTH_JOB_EXECUTIONS_PER_JOB",
        DEFAULT_SYSTEM_HEALTH_JOB_EXECUTIONS_PER_JOB,
    )
    describe_arm_exception_fn = _system_attr("describe_arm_exception", describe_arm_exception)
    module_logger = _system_attr("logger", logger)

    operational_job_names = merge_job_names(
        status_view_operational_job_names,
        [os.environ.get("BACKTEST_ACA_JOB_NAME") or "backtests-job"],
        [os.environ.get("REGIME_ACA_JOB_NAME") or ""],
    )
    fallback_job_names = _status_view_domain_job_names(
        system_health_payload,
        additional_job_names=merge_job_names(catalog_job_names, operational_job_names),
    )

    subscription_id_raw = os.environ.get("SYSTEM_HEALTH_ARM_SUBSCRIPTION_ID")
    subscription_id = subscription_id_raw.strip() if subscription_id_raw else ""
    resource_group_raw = os.environ.get("SYSTEM_HEALTH_ARM_RESOURCE_GROUP")
    resource_group = resource_group_raw.strip() if resource_group_raw else ""
    allowlist = split_csv(os.environ.get("SYSTEM_HEALTH_ARM_JOBS"))

    if not (subscription_id and resource_group):
        return system_health_payload

    requested_job_names = fallback_job_names
    if allowlist and "*" not in allowlist:
        requested_job_names = merge_job_names(allowlist, fallback_job_names)

    api_version_env = os.environ.get("SYSTEM_HEALTH_ARM_API_VERSION")
    api_version = api_version_env.strip() if api_version_env else ""
    if not api_version:
        api_version = arm_config_cls.api_version

    timeout_env = os.environ.get("SYSTEM_HEALTH_ARM_TIMEOUT_SECONDS")
    try:
        timeout_seconds = float(timeout_env.strip()) if timeout_env else 5.0
    except ValueError:
        timeout_seconds = 5.0

    cfg = arm_config_cls(
        subscription_id=subscription_id,
        resource_group=resource_group,
        api_version=api_version,
        timeout_seconds=timeout_seconds,
    )

    checked_at = utc_timestamp()
    max_executions_per_job = env_int_or_default(
        "SYSTEM_HEALTH_JOB_EXECUTIONS_PER_JOB",
        default_job_executions_per_job,
        min_value=1,
        max_value=25,
    )
    try:
        with azure_arm_client(cfg) as arm:
            if not (allowlist and "*" not in allowlist):
                try:
                    discovered_job_names = resolve_job_names_fn(arm, configured_job_names=[])
                    requested_job_names = merge_job_names(discovered_job_names, fallback_job_names)
                except Exception as exc:
                    requested_job_names = merge_job_names(fallback_job_names)
                    module_logger.warning(
                        "Status-view live job discovery failed; using fallback jobs count=%s error=%s",
                        len(requested_job_names),
                        describe_arm_exception_fn(exc),
                        exc_info=True,
                    )
            if not requested_job_names:
                return system_health_payload
            live_resources_raw, live_runs = collect_jobs_and_executions_fn(
                arm,
                job_names=requested_job_names,
                last_checked_iso=checked_at,
                include_ids=False,
                max_executions_per_job=max_executions_per_job,
                resource_health_enabled=False,
            )
    except Exception as exc:
        module_logger.warning(
            "Status-view live domain job runtime overlay failed for jobs=%s error=%s",
            requested_job_names,
            describe_arm_exception_fn(exc),
            exc_info=True,
        )
        return system_health_payload

    live_resources = [resource.to_dict(include_ids=False) for resource in live_resources_raw]

    payload = dict(system_health_payload)
    payload["resources"] = _merge_live_job_resources(payload.get("resources") or [], live_resources)
    payload["recentJobs"] = _merge_live_job_runs(payload.get("recentJobs") or [], live_runs)
    return payload


def build_system_status_view(
    request: Request,
    refresh: bool = False,
    *,
    auth_context: Any | None = None,
) -> Dict[str, Any]:
    build_domain_metadata_snapshot_payload_fn = _system_attr(
        "_build_domain_metadata_snapshot_payload",
        _build_domain_metadata_snapshot_payload,
    )
    utc_timestamp = _system_attr("_utc_timestamp", lambda: datetime.now(timezone.utc).isoformat())

    system_health_payload, system_health_cache_hit, _refresh_error = _resolve_system_health_payload(
        request,
        refresh=bool(refresh),
    )
    system_health_payload = _overlay_live_domain_job_runtime(system_health_payload)
    deployment_provenance_payload, deployment_provenance_cache_hit, _deployment_refresh_error = (
        _resolve_deployment_provenance_payload(system_health_payload, refresh=bool(refresh))
    )
    pull_request_sync_payload, pull_request_sync_cache_hit, _pull_request_refresh_error = (
        _resolve_pull_request_sync_payload(refresh=bool(refresh))
    )
    pull_request_sync_payload = _project_pull_request_sync_payload_for_viewer(
        pull_request_sync_payload,
        viewer_hints=_viewer_identity_hints(auth_context),
    )
    pipeline_sync_payload, pipeline_sync_cache_hit, _pipeline_refresh_error = _resolve_pipeline_sync_payload(
        refresh=bool(refresh)
    )
    metadata_snapshot_payload = build_domain_metadata_snapshot_payload_fn(refresh=bool(refresh))
    return {
        "version": 1,
        "generatedAt": utc_timestamp(),
        "systemHealth": system_health_payload,
        "deploymentProvenance": deployment_provenance_payload,
        "pullRequestSync": pull_request_sync_payload,
        "pipelineSync": pipeline_sync_payload,
        "metadataSnapshot": metadata_snapshot_payload,
        "sources": {
            "systemHealth": "cache" if system_health_cache_hit else "live-refresh",
            "deploymentProvenance": "cache" if deployment_provenance_cache_hit else "live-refresh",
            "pullRequestSync": "cache" if pull_request_sync_cache_hit else "live-refresh",
            "pipelineSync": "cache" if pipeline_sync_cache_hit else "live-refresh",
            "metadataSnapshot": "persisted-snapshot",
        },
    }


class SymbolSyncStateResponse(BaseModel):
    id: int
    last_refreshed_at: Optional[str] = None
    last_refreshed_sources: Optional[Dict[str, Any]] = None
    last_refresh_error: Optional[str] = None


class SystemStatusViewSources(BaseModel):
    systemHealth: Literal["cache", "live-refresh"]
    deploymentProvenance: Literal["cache", "live-refresh"]
    pullRequestSync: Literal["cache", "live-refresh"]
    pipelineSync: Literal["cache", "live-refresh"]
    metadataSnapshot: Literal["persisted-snapshot"] = "persisted-snapshot"


class SystemStatusViewResponse(BaseModel):
    version: int = 1
    generatedAt: str
    systemHealth: Dict[str, Any] = Field(default_factory=dict)
    deploymentProvenance: Dict[str, Any] = Field(default_factory=dict)
    pullRequestSync: Dict[str, Any] = Field(default_factory=dict)
    pipelineSync: Dict[str, Any] = Field(default_factory=dict)
    metadataSnapshot: DomainMetadataSnapshotResponse = Field(default_factory=DomainMetadataSnapshotResponse)
    sources: SystemStatusViewSources


_sanitize_system_health_json_value_impl = _sanitize_system_health_json_value
_sanitize_system_health_json_value = _compat_export(
    "_sanitize_system_health_json_value",
    _sanitize_system_health_json_value_impl,
)
_resolve_system_health_payload_impl = _resolve_system_health_payload
_resolve_system_health_payload = _compat_export(
    "_resolve_system_health_payload",
    _resolve_system_health_payload_impl,
)
_extract_arm_error_message_impl = _extract_arm_error_message
_extract_arm_error_message = _compat_export("_extract_arm_error_message", _extract_arm_error_message_impl)
_normalize_job_name_key_impl = _normalize_job_name_key
_normalize_job_name_key = _compat_export("_normalize_job_name_key", _normalize_job_name_key_impl)
_status_view_domain_job_names_impl = _status_view_domain_job_names
_status_view_domain_job_names = _compat_export(
    "_status_view_domain_job_names",
    _status_view_domain_job_names_impl,
)
_merge_live_job_resources_impl = _merge_live_job_resources
_merge_live_job_resources = _compat_export("_merge_live_job_resources", _merge_live_job_resources_impl)
_same_job_run_impl = _same_job_run
_same_job_run = _compat_export("_same_job_run", _same_job_run_impl)
_merge_live_job_runs_impl = _merge_live_job_runs
_merge_live_job_runs = _compat_export("_merge_live_job_runs", _merge_live_job_runs_impl)
get_deployment_provenance_cache_impl = get_deployment_provenance_cache
get_deployment_provenance_cache = _compat_export(
    "get_deployment_provenance_cache",
    get_deployment_provenance_cache_impl,
)
get_pull_request_sync_cache_impl = get_pull_request_sync_cache
get_pull_request_sync_cache = _compat_export(
    "get_pull_request_sync_cache",
    get_pull_request_sync_cache_impl,
)
get_pipeline_sync_cache_impl = get_pipeline_sync_cache
get_pipeline_sync_cache = _compat_export(
    "get_pipeline_sync_cache",
    get_pipeline_sync_cache_impl,
)
_resolve_deployment_provenance_payload_impl = _resolve_deployment_provenance_payload
_resolve_deployment_provenance_payload = _compat_export(
    "_resolve_deployment_provenance_payload",
    _resolve_deployment_provenance_payload_impl,
)
_resolve_pull_request_sync_payload_impl = _resolve_pull_request_sync_payload
_resolve_pull_request_sync_payload = _compat_export(
    "_resolve_pull_request_sync_payload",
    _resolve_pull_request_sync_payload_impl,
)
_resolve_pipeline_sync_payload_impl = _resolve_pipeline_sync_payload
_resolve_pipeline_sync_payload = _compat_export(
    "_resolve_pipeline_sync_payload",
    _resolve_pipeline_sync_payload_impl,
)
_overlay_live_domain_job_runtime_impl = _overlay_live_domain_job_runtime
_overlay_live_domain_job_runtime = _compat_export(
    "_overlay_live_domain_job_runtime",
    _overlay_live_domain_job_runtime_impl,
)
build_system_status_view_impl = build_system_status_view
build_system_status_view = _compat_export("build_system_status_view", build_system_status_view_impl)


def build_router(
    *,
    runtime: ModuleType,
    symbol_sync_state_response_model: Any,
    system_status_view_response_model: Any,
) -> tuple[APIRouter, dict[str, Any]]:
    router = APIRouter()

    @router.get("/health")
    def system_health(request: Request, refresh: bool = Query(False)) -> JSONResponse:
        route_logger = _runtime_attr(runtime, "logger")
        validate_auth = _runtime_attr(runtime, "validate_auth")
        resolve_system_health_payload = _runtime_attr(runtime, "_resolve_system_health_payload")

        request_id = request.headers.get("x-request-id", "")
        route_logger.info(
            "System health request: refresh=%s path=%s host=%s fwd=%s request_id=%s",
            refresh,
            request.url.path,
            request.headers.get("host", ""),
            request.headers.get("x-forwarded-for", ""),
            request_id,
        )
        validate_auth(request)
        payload, cache_hit, refresh_error = resolve_system_health_payload(request, refresh=bool(refresh))

        headers: dict[str, str] = {
            "Cache-Control": "no-store",
            "X-System-Health-Cache": "hit" if cache_hit else "miss",
        }
        if refresh_error:
            headers["X-System-Health-Cache-Degraded"] = "1"
        return JSONResponse(payload, headers=headers)

    @router.get("/symbol-sync-state", response_model=symbol_sync_state_response_model)
    def get_symbol_sync_state_endpoint(request: Request) -> JSONResponse:
        validate_auth = _runtime_attr(runtime, "validate_auth")
        get_settings = _runtime_attr(runtime, "get_settings")
        get_symbol_sync_state = _runtime_attr(runtime, "get_symbol_sync_state")
        iso = _runtime_attr(runtime, "_iso")
        route_logger = _runtime_attr(runtime, "logger")

        validate_auth(request)
        settings = get_settings(request)
        dsn = (settings.postgres_dsn or os.environ.get("POSTGRES_DSN") or "").strip()
        if not dsn:
            raise HTTPException(status_code=503, detail="Postgres is not configured (POSTGRES_DSN).")

        try:
            state = get_symbol_sync_state(dsn)
        except Exception as exc:
            route_logger.exception("Failed to load symbol sync state.")
            raise HTTPException(status_code=500, detail=f"Failed to load symbol sync state: {exc}") from exc

        if not state:
            return JSONResponse(
                {
                    "id": 1,
                    "last_refreshed_at": None,
                    "last_refreshed_sources": None,
                    "last_refresh_error": None,
                },
                headers={"Cache-Control": "no-store"},
            )

        return JSONResponse(
            {
                "id": state["id"],
                "last_refreshed_at": iso(state["last_refreshed_at"]),
                "last_refreshed_sources": state["last_refreshed_sources"],
                "last_refresh_error": state["last_refresh_error"],
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/status-view", response_model=system_status_view_response_model)
    def system_status_view(request: Request, refresh: bool = Query(False)) -> JSONResponse:
        validate_auth = _runtime_attr(runtime, "validate_auth")
        build_system_status_view = _runtime_attr(runtime, "build_system_status_view")
        route_logger = _runtime_attr(runtime, "logger")
        request_id = request.headers.get("x-request-id", "") or getattr(request.state, "request_id", "")

        route_logger.info(
            "System status-view route entered: refresh=%s path=%s host=%s request_id=%s",
            refresh,
            request.url.path,
            request.headers.get("host", ""),
            request_id,
        )
        auth_context = validate_auth(request)
        payload = build_system_status_view(request, refresh=bool(refresh), auth_context=auth_context)
        route_logger.info(
            "System status-view route completed: refresh=%s request_id=%s system_health_source=%s deployment_provenance_source=%s pull_request_sync_source=%s pipeline_sync_source=%s metadata_snapshot_source=%s",
            refresh,
            request_id,
            payload.get("sources", {}).get("systemHealth"),
            payload.get("sources", {}).get("deploymentProvenance"),
            payload.get("sources", {}).get("pullRequestSync"),
            payload.get("sources", {}).get("pipelineSync"),
            payload.get("sources", {}).get("metadataSnapshot"),
        )
        return JSONResponse(
            payload,
            headers={
                "Cache-Control": "no-store",
                "X-System-Health-Cache": "hit"
                if payload.get("sources", {}).get("systemHealth") == "cache"
                else "miss",
                "X-Domain-Metadata-Source": "persisted-snapshot",
            },
        )

    @router.get("/lineage")
    def system_lineage(request: Request) -> JSONResponse:
        validate_auth = _runtime_attr(runtime, "validate_auth")
        get_lineage_snapshot = _runtime_attr(runtime, "get_lineage_snapshot")
        route_logger = _runtime_attr(runtime, "logger")

        validate_auth(request)
        payload = get_lineage_snapshot()
        route_logger.info(
            "System lineage generated: layers=%s strategies=%s domains=%s",
            len(payload.get("layers") or []),
            len(payload.get("strategies") or []),
            len((payload.get("impactsByDomain") or {}).keys()),
        )
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    return router, {
        "system_health": system_health,
        "get_symbol_sync_state_endpoint": get_symbol_sync_state_endpoint,
        "system_status_view": system_status_view,
        "system_lineage": system_lineage,
    }
