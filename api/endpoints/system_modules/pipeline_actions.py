from __future__ import annotations

import os
import sys
from types import ModuleType
from typing import Any, Mapping

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from monitoring.pipeline_sync import (
    _ACTIVE_RUN_STATUSES,
    _FAILED_RUN_RESULTS,
    _approval_id_from_timeline_record,
    _build_web_url,
    _definition_default_branch,
    _definition_name,
    _is_pending_approval_timeline_record,
    _is_pipeline_family_definition,
    _normalize_pipeline_approval_status,
    _normalize_run_result,
    _normalize_run_status,
    _project_web_url,
    _timeline_records,
    _to_int_or_none,
)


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


class PipelineQueueRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pipelineId: int = Field(ge=1)
    sourceBranch: str | None = Field(default=None, min_length=1, max_length=256)


class PipelineRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pipelineId: int = Field(ge=1)
    runId: int = Field(ge=1)


class PipelineRetryStageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pipelineId: int = Field(ge=1)
    runId: int = Field(ge=1)
    stageName: str | None = Field(default=None, min_length=1, max_length=160)


class PipelineApproveCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pipelineId: int = Field(ge=1)
    runId: int = Field(ge=1)
    approvalId: str = Field(min_length=1, max_length=128)
    comment: str | None = Field(default=None, min_length=1, max_length=512)


def _validate_path_payload_ids(
    *,
    pipeline_id: int,
    run_id: int | None = None,
    payload: PipelineQueueRequest | PipelineRunRequest | PipelineRetryStageRequest | PipelineApproveCheckRequest,
) -> None:
    if int(payload.pipelineId) != int(pipeline_id):
        raise HTTPException(status_code=409, detail="Pipeline action payload does not match the requested pipeline.")
    if run_id is not None and getattr(payload, "runId", None) != int(run_id):
        raise HTTPException(status_code=409, detail="Pipeline action payload does not match the requested run.")


def _load_allowed_definition(ado_client: Any, *, pipeline_id: int) -> Mapping[str, Any]:
    try:
        definitions = ado_client.list_definitions()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to load pipeline definitions: {exc}") from exc
    definition = next(
        (
            item
            for item in definitions
            if isinstance(item, Mapping) and _to_int_or_none(item.get("id")) == int(pipeline_id)
        ),
        None,
    )
    if definition is None or not _is_pipeline_family_definition(definition):
        raise HTTPException(status_code=409, detail="Pipeline is not in the System Status action allowlist.")
    return definition


def _load_run(ado_client: Any, *, pipeline_id: int, run_id: int) -> Mapping[str, Any]:
    try:
        build = ado_client.get_build(build_id=int(run_id))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to load pipeline run: {exc}") from exc
    if not isinstance(build, Mapping):
        raise HTTPException(status_code=409, detail="Pipeline run payload was not returned by Azure DevOps.")
    definition = build.get("definition") if isinstance(build.get("definition"), Mapping) else {}
    build_pipeline_id = _to_int_or_none(definition.get("id"))
    if build_pipeline_id != int(pipeline_id):
        raise HTTPException(status_code=409, detail="Pipeline run does not belong to the requested pipeline.")
    build_id = _to_int_or_none(build.get("id"))
    if build_id != int(run_id):
        raise HTTPException(status_code=409, detail="Azure DevOps returned a different pipeline run.")
    return build


def _build_links(build: Mapping[str, Any]) -> list[dict[str, str]]:
    href = _build_web_url(build, env=os.environ)
    return [{"label": "Pipeline run", "href": href}] if href else []


def _definition_links(definition: Mapping[str, Any]) -> list[dict[str, str]]:
    project_url = _project_web_url(os.environ)
    pipeline_id = _to_int_or_none(definition.get("id"))
    if not (project_url and pipeline_id):
        return []
    return [{"label": "Pipeline", "href": f"{project_url}/_build?definitionId={pipeline_id}"}]


def _run_response_values(build: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "runId": _to_int_or_none(build.get("id")),
        "runName": str(build.get("buildNumber") or "").strip() or None,
        "links": _build_links(build),
    }


def _queue_response_values(queued: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "runId": _to_int_or_none(queued.get("id")),
        "runName": str(queued.get("buildNumber") or "").strip() or None,
        "links": _build_links(queued),
    }


def _queue_pipeline_from_definition(
    ado_client: Any,
    *,
    definition: Mapping[str, Any],
    source_branch: str | None = None,
) -> Mapping[str, Any]:
    requested_branch = str(source_branch or "").strip()
    default_branch = str(_definition_default_branch(definition) or "").strip()
    if requested_branch and default_branch and requested_branch != default_branch:
        raise HTTPException(
            status_code=409,
            detail="Pipeline queue source branch must match the definition default branch.",
        )
    if requested_branch and not default_branch:
        raise HTTPException(
            status_code=409,
            detail="Pipeline default branch is unavailable; refresh pipeline sync before queueing.",
        )
    branch = requested_branch or default_branch or None
    try:
        queued = ado_client.queue_pipeline(
            pipeline_id=int(_to_int_or_none(definition.get("id")) or 0),
            source_branch=branch,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to queue pipeline: {exc}") from exc
    return queued if isinstance(queued, Mapping) else {}


def _queue_pipeline_from_run(
    ado_client: Any,
    *,
    pipeline_id: int,
    build: Mapping[str, Any],
) -> Mapping[str, Any]:
    repository = build.get("repository") if isinstance(build.get("repository"), Mapping) else {}
    source_branch = str(build.get("sourceBranch") or "").strip() or None
    try:
        queued = ado_client.queue_pipeline(
            pipeline_id=int(pipeline_id),
            source_branch=source_branch,
            repository_id=str(repository.get("id") or "").strip() or None,
            repository_name=str(repository.get("name") or "").strip() or None,
            repository_type=str(repository.get("type") or "").strip() or None,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to queue pipeline rerun: {exc}") from exc
    return queued if isinstance(queued, Mapping) else {}


def _failed_stage_exists(timeline: Mapping[str, Any], *, stage_name: str | None = None) -> bool:
    requested = str(stage_name or "").strip().lower()
    for record in _timeline_records(timeline):
        record_type = str(record.get("type") or "").strip().lower()
        if record_type not in {"stage", "phase"}:
            continue
        name = str(record.get("name") or record.get("identifier") or "").strip()
        result = str(record.get("result") or "").strip()
        if requested and name.lower() != requested:
            continue
        if result in {"failed", "canceled", "cancelled"}:
            return True
    return False


def _matching_pending_approval_record(
    timeline: Mapping[str, Any],
    *,
    approval_id: str,
) -> Mapping[str, Any] | None:
    approval_id_text = str(approval_id or "").strip()
    for record in _timeline_records(timeline):
        if not _is_pending_approval_timeline_record(record):
            continue
        if _approval_id_from_timeline_record(record) == approval_id_text:
            return record
    return None


def _approval_detail_by_id(
    approvals: list[Mapping[str, Any]],
    *,
    approval_id: str,
) -> Mapping[str, Any] | None:
    approval_id_text = str(approval_id or "").strip()
    return next((item for item in approvals if str(item.get("id") or "").strip() == approval_id_text), None)


_validate_path_payload_ids_impl = _validate_path_payload_ids
_validate_path_payload_ids = _compat_export("_validate_path_payload_ids", _validate_path_payload_ids_impl)
_load_allowed_definition_impl = _load_allowed_definition
_load_allowed_definition = _compat_export("_load_allowed_definition", _load_allowed_definition_impl)
_load_run_impl = _load_run
_load_run = _compat_export("_load_run", _load_run_impl)
_failed_stage_exists_impl = _failed_stage_exists
_failed_stage_exists = _compat_export("_failed_stage_exists", _failed_stage_exists_impl)
_matching_pending_approval_record_impl = _matching_pending_approval_record
_matching_pending_approval_record = _compat_export(
    "_matching_pending_approval_record",
    _matching_pending_approval_record_impl,
)
_approval_detail_by_id_impl = _approval_detail_by_id
_approval_detail_by_id = _compat_export("_approval_detail_by_id", _approval_detail_by_id_impl)


def build_router(*, runtime: ModuleType) -> tuple[APIRouter, dict[str, Any]]:
    router = APIRouter()

    def _client() -> Any:
        azure_devops_pipeline_sync_config_from_env = _runtime_attr(
            runtime,
            "azure_devops_pipeline_sync_config_from_env",
        )
        azure_devops_pipeline_sync_client_cls = _runtime_attr(runtime, "AzureDevOpsPipelineSyncClient")
        ado_config = azure_devops_pipeline_sync_config_from_env()
        if ado_config is None:
            raise HTTPException(status_code=503, detail="Azure DevOps pipeline actions are not configured.")
        return azure_devops_pipeline_sync_client_cls(ado_config)

    @router.post("/pipeline-sync/{pipeline_id}/queue")
    def queue_pipeline(
        pipeline_id: int,
        payload: PipelineQueueRequest,
        request: Request,
    ) -> JSONResponse:
        require_system_operate_access = _runtime_attr(runtime, "require_system_operate_access")
        require_system_operate_access(request)
        _validate_path_payload_ids(pipeline_id=pipeline_id, payload=payload)

        ado_client = _client()
        definition = _load_allowed_definition(ado_client, pipeline_id=pipeline_id)
        queued = _queue_pipeline_from_definition(
            ado_client,
            definition=definition,
            source_branch=payload.sourceBranch,
        )
        values = _queue_response_values(queued)
        return JSONResponse(
            {
                "pipelineId": int(pipeline_id),
                "pipelineName": _definition_name(definition),
                "action": "queue",
                "status": "accepted",
                "message": "Queued the pipeline run.",
                "runId": values["runId"],
                "runName": values["runName"],
                "stageName": None,
                "approvalId": None,
                "approvalStatus": None,
                "details": {},
                "links": values["links"] or _definition_links(definition),
                "warnings": [],
            },
            status_code=status.HTTP_202_ACCEPTED,
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/pipeline-sync/{pipeline_id}/runs/{run_id}/cancel")
    def cancel_pipeline_run(
        pipeline_id: int,
        run_id: int,
        payload: PipelineRunRequest,
        request: Request,
    ) -> JSONResponse:
        require_system_operate_access = _runtime_attr(runtime, "require_system_operate_access")
        require_system_operate_access(request)
        _validate_path_payload_ids(pipeline_id=pipeline_id, run_id=run_id, payload=payload)

        ado_client = _client()
        definition = _load_allowed_definition(ado_client, pipeline_id=pipeline_id)
        build = _load_run(ado_client, pipeline_id=pipeline_id, run_id=run_id)
        run_status = _normalize_run_status(build.get("status"))
        if run_status not in _ACTIVE_RUN_STATUSES:
            raise HTTPException(status_code=409, detail="Only queued or running pipeline runs can be canceled.")
        try:
            canceled = ado_client.cancel_run(run_id=int(run_id))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to cancel pipeline run: {exc}") from exc
        values = _run_response_values(canceled if isinstance(canceled, Mapping) else build)
        return JSONResponse(
            {
                "pipelineId": int(pipeline_id),
                "pipelineName": _definition_name(definition),
                "action": "cancel",
                "status": "accepted",
                "message": "Requested cancellation for the pipeline run.",
                "runId": values["runId"] or int(run_id),
                "runName": values["runName"],
                "stageName": None,
                "approvalId": None,
                "approvalStatus": None,
                "details": {"previousStatus": run_status},
                "links": values["links"],
                "warnings": [],
            },
            status_code=status.HTTP_202_ACCEPTED,
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/pipeline-sync/{pipeline_id}/runs/{run_id}/retry")
    def retry_pipeline_run(
        pipeline_id: int,
        run_id: int,
        payload: PipelineRunRequest,
        request: Request,
    ) -> JSONResponse:
        require_system_operate_access = _runtime_attr(runtime, "require_system_operate_access")
        require_system_operate_access(request)
        _validate_path_payload_ids(pipeline_id=pipeline_id, run_id=run_id, payload=payload)

        ado_client = _client()
        definition = _load_allowed_definition(ado_client, pipeline_id=pipeline_id)
        build = _load_run(ado_client, pipeline_id=pipeline_id, run_id=run_id)
        run_status = _normalize_run_status(build.get("status"))
        run_result = _normalize_run_result(build.get("result"))
        if not (run_status == "completed" and run_result in _FAILED_RUN_RESULTS):
            raise HTTPException(status_code=409, detail="Only failed or canceled completed pipeline runs can be retried.")
        queued = _queue_pipeline_from_run(ado_client, pipeline_id=pipeline_id, build=build)
        values = _queue_response_values(queued)
        return JSONResponse(
            {
                "pipelineId": int(pipeline_id),
                "pipelineName": _definition_name(definition),
                "action": "retry-run",
                "status": "accepted",
                "message": "Queued a replacement pipeline run.",
                "runId": values["runId"],
                "runName": values["runName"],
                "stageName": None,
                "approvalId": None,
                "approvalStatus": None,
                "details": {"retriedRunId": int(run_id), "retriedResult": run_result},
                "links": values["links"],
                "warnings": [],
            },
            status_code=status.HTTP_202_ACCEPTED,
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/pipeline-sync/{pipeline_id}/runs/{run_id}/retry-stage")
    def retry_pipeline_stage(
        pipeline_id: int,
        run_id: int,
        payload: PipelineRetryStageRequest,
        request: Request,
    ) -> JSONResponse:
        require_system_operate_access = _runtime_attr(runtime, "require_system_operate_access")
        require_system_operate_access(request)
        _validate_path_payload_ids(pipeline_id=pipeline_id, run_id=run_id, payload=payload)

        ado_client = _client()
        definition = _load_allowed_definition(ado_client, pipeline_id=pipeline_id)
        build = _load_run(ado_client, pipeline_id=pipeline_id, run_id=run_id)
        try:
            timeline = ado_client.get_build_timeline(build_id=int(run_id))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to load pipeline timeline: {exc}") from exc
        if not _failed_stage_exists(timeline, stage_name=payload.stageName):
            raise HTTPException(status_code=409, detail="No failed pipeline stage matches the retry request.")

        queued = _queue_pipeline_from_run(ado_client, pipeline_id=pipeline_id, build=build)
        values = _queue_response_values(queued)
        warnings = [
            "Azure DevOps classic build APIs do not expose a stable per-stage rerun operation; queued a replacement run."
        ]
        return JSONResponse(
            {
                "pipelineId": int(pipeline_id),
                "pipelineName": _definition_name(definition),
                "action": "retry-stage",
                "status": "accepted",
                "message": "Queued a replacement run for the failed pipeline stage.",
                "runId": values["runId"],
                "runName": values["runName"],
                "stageName": payload.stageName,
                "approvalId": None,
                "approvalStatus": None,
                "details": {"retriedRunId": int(run_id)},
                "links": values["links"],
                "warnings": warnings,
            },
            status_code=status.HTTP_202_ACCEPTED,
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/pipeline-sync/{pipeline_id}/runs/{run_id}/approve-check")
    def approve_pipeline_check(
        pipeline_id: int,
        run_id: int,
        payload: PipelineApproveCheckRequest,
        request: Request,
    ) -> JSONResponse:
        require_system_operate_access = _runtime_attr(runtime, "require_system_operate_access")
        require_system_operate_access(request)
        _validate_path_payload_ids(pipeline_id=pipeline_id, run_id=run_id, payload=payload)

        ado_client = _client()
        definition = _load_allowed_definition(ado_client, pipeline_id=pipeline_id)
        build = _load_run(ado_client, pipeline_id=pipeline_id, run_id=run_id)
        try:
            timeline = ado_client.get_build_timeline(build_id=int(run_id))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to load pipeline timeline: {exc}") from exc

        approval_record = _matching_pending_approval_record(timeline, approval_id=payload.approvalId)
        if approval_record is None:
            raise HTTPException(
                status_code=409,
                detail="Pipeline approval is no longer pending for the selected run. Refresh pipeline sync before approving.",
            )

        try:
            approvals = ado_client.list_pipeline_approvals(approval_ids=[payload.approvalId], top=1)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to load pipeline approval: {exc}") from exc
        normalized_approvals = [item for item in approvals if isinstance(item, Mapping)]
        approval = _approval_detail_by_id(normalized_approvals, approval_id=payload.approvalId)
        if approval is None:
            raise HTTPException(status_code=409, detail="Pipeline approval is not available or no longer pending.")
        current_status = _normalize_pipeline_approval_status(approval.get("status"))
        if current_status != "pending":
            raise HTTPException(status_code=409, detail=f"Pipeline approval is {current_status}, not pending.")

        try:
            updated = ado_client.approve_pipeline_approval(
                approval_id=payload.approvalId,
                comment=payload.comment,
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to approve pipeline gate: {exc}") from exc

        updated_values = updated.get("value") if isinstance(updated, Mapping) else None
        updated_approvals = [
            item for item in updated_values if isinstance(item, Mapping)
        ] if isinstance(updated_values, list) else []
        updated_approval = _approval_detail_by_id(updated_approvals, approval_id=payload.approvalId) or {}
        updated_status = _normalize_pipeline_approval_status(updated_approval.get("status"))
        if updated_status == "unknown":
            updated_status = "approved"

        values = _run_response_values(build)
        return JSONResponse(
            {
                "pipelineId": int(pipeline_id),
                "pipelineName": _definition_name(definition),
                "action": "approve-check",
                "status": "completed",
                "message": "Approved the pipeline gate.",
                "runId": int(run_id),
                "runName": values["runName"],
                "stageName": str(approval_record.get("name") or "").strip() or None,
                "approvalId": payload.approvalId,
                "approvalStatus": updated_status,
                "details": {},
                "links": values["links"],
                "warnings": [],
            },
            headers={"Cache-Control": "no-store"},
        )

    return router, {
        "queue_pipeline": queue_pipeline,
        "cancel_pipeline_run": cancel_pipeline_run,
        "retry_pipeline_run": retry_pipeline_run,
        "retry_pipeline_stage": retry_pipeline_stage,
        "approve_pipeline_check": approve_pipeline_check,
    }
