from __future__ import annotations

import sys
from types import ModuleType
from typing import Any, Dict, Mapping, Sequence

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field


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


class PullRequestApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewerUniqueName: str | None = Field(default=None, min_length=1, max_length=320)


class PullRequestRetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runId: int = Field(ge=1)


class PullRequestApproveCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runId: int = Field(ge=1)
    approvalId: str = Field(min_length=1, max_length=128)
    comment: str | None = Field(default=None, min_length=1, max_length=512)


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


def _reviewer_vote(value: Any) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def _reviewer_matches_viewer(reviewer: Dict[str, Any], viewer_hints: dict[str, set[str]]) -> bool:
    reviewer_unique = _normalize_identity_token(reviewer.get("uniqueName"))
    reviewer_display = _normalize_identity_token(reviewer.get("displayName"))
    return (
        bool(reviewer_unique and reviewer_unique in viewer_hints.get("uniqueNames", set()))
        or bool(reviewer_display and reviewer_display in viewer_hints.get("displayNames", set()))
    )


def _pull_request_merge_ref(pull_request_id: int) -> str:
    return f"refs/pull/{int(pull_request_id)}/merge"


def _build_status_for_retry(build: Dict[str, Any]) -> str:
    result = str(build.get("result") or "").strip().lower()
    status = str(build.get("status") or "").strip().lower()
    if result in {"failed", "partiallysucceeded"}:
        return "failed"
    if result in {"canceled", "cancelled"}:
        return "canceled"
    if result == "succeeded":
        return "succeeded"
    if status == "inprogress":
        return "running"
    if status in {"notstarted", "postponed"}:
        return "pending"
    return "unknown"


def _approval_status(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in {"pending", "approved", "rejected", "skipped"} else "unknown"


def _timeline_records(timeline: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    records = timeline.get("records") if isinstance(timeline, Mapping) else None
    return [record for record in records if isinstance(record, Mapping)] if isinstance(records, list) else []


def _timeline_approval_id(record: Mapping[str, Any]) -> str:
    for key in ("identifier", "approvalId"):
        value = str(record.get(key) or "").strip()
        if value:
            return value
    return ""


def _matching_pending_approval_record(
    timeline: Mapping[str, Any],
    *,
    approval_id: str,
) -> Mapping[str, Any] | None:
    approval_id_text = str(approval_id or "").strip()
    for record in _timeline_records(timeline):
        record_type = str(record.get("type") or "").strip().lower()
        state = str(record.get("state") or "").strip().lower()
        result = str(record.get("result") or "").strip().lower()
        if record_type != "checkpoint.approval":
            continue
        if _timeline_approval_id(record) != approval_id_text:
            continue
        if state in {"pending", "inprogress"} and result not in {"succeeded", "failed", "canceled", "cancelled"}:
            return record
    return None


def _approval_detail_by_id(
    approvals: Sequence[Mapping[str, Any]],
    *,
    approval_id: str,
) -> Mapping[str, Any] | None:
    approval_id_text = str(approval_id or "").strip()
    return next((item for item in approvals if str(item.get("id") or "").strip() == approval_id_text), None)


def _to_int_or_none(value: Any) -> int | None:
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _project_id_from_build(build: Mapping[str, Any]) -> str:
    project = build.get("project") if isinstance(build.get("project"), dict) else {}
    definition = build.get("definition") if isinstance(build.get("definition"), dict) else {}
    definition_project = definition.get("project") if isinstance(definition.get("project"), dict) else {}
    for candidate in (project, definition_project):
        project_id = str(candidate.get("id") or "").strip()
        if project_id:
            return project_id
    return ""


def _policy_evaluation_context(evaluation: Mapping[str, Any]) -> Mapping[str, Any]:
    context = evaluation.get("context")
    return context if isinstance(context, dict) else {}


def _policy_evaluation_settings(evaluation: Mapping[str, Any]) -> Mapping[str, Any]:
    configuration = evaluation.get("configuration") if isinstance(evaluation.get("configuration"), dict) else {}
    settings = configuration.get("settings") if isinstance(configuration.get("settings"), dict) else {}
    return settings


def _policy_evaluation_build_definition_id(evaluation: Mapping[str, Any]) -> int | None:
    context = _policy_evaluation_context(evaluation)
    settings = _policy_evaluation_settings(evaluation)
    return _to_int_or_none(context.get("buildDefinitionId")) or _to_int_or_none(settings.get("buildDefinitionId"))


def _policy_evaluation_build_id(evaluation: Mapping[str, Any]) -> int | None:
    return _to_int_or_none(_policy_evaluation_context(evaluation).get("buildId"))


def _policy_evaluation_status(evaluation: Mapping[str, Any]) -> str:
    return str(evaluation.get("status") or "").strip().lower()


def _matching_build_policy_evaluation(
    evaluations: Sequence[Mapping[str, Any]],
    *,
    definition_id: int,
    run_id: int,
) -> Mapping[str, Any] | None:
    matches = [
        evaluation
        for evaluation in evaluations
        if _policy_evaluation_build_definition_id(evaluation) == definition_id
    ]
    current_run = next(
        (evaluation for evaluation in matches if _policy_evaluation_build_id(evaluation) == run_id),
        None,
    )
    return current_run or (matches[0] if matches else None)


_normalize_identity_token_impl = _normalize_identity_token
_normalize_identity_token = _compat_export("_normalize_identity_token", _normalize_identity_token_impl)
_viewer_identity_hints_impl = _viewer_identity_hints
_viewer_identity_hints = _compat_export("_viewer_identity_hints", _viewer_identity_hints_impl)
_reviewer_matches_viewer_impl = _reviewer_matches_viewer
_reviewer_matches_viewer = _compat_export("_reviewer_matches_viewer", _reviewer_matches_viewer_impl)
_pull_request_merge_ref_impl = _pull_request_merge_ref
_pull_request_merge_ref = _compat_export("_pull_request_merge_ref", _pull_request_merge_ref_impl)
_build_status_for_retry_impl = _build_status_for_retry
_build_status_for_retry = _compat_export("_build_status_for_retry", _build_status_for_retry_impl)
_approval_status_impl = _approval_status
_approval_status = _compat_export("_approval_status", _approval_status_impl)
_matching_pending_approval_record_impl = _matching_pending_approval_record
_matching_pending_approval_record = _compat_export(
    "_matching_pending_approval_record",
    _matching_pending_approval_record_impl,
)
_approval_detail_by_id_impl = _approval_detail_by_id
_approval_detail_by_id = _compat_export("_approval_detail_by_id", _approval_detail_by_id_impl)
_project_id_from_build_impl = _project_id_from_build
_project_id_from_build = _compat_export("_project_id_from_build", _project_id_from_build_impl)
_policy_evaluation_build_id_impl = _policy_evaluation_build_id
_policy_evaluation_build_id = _compat_export("_policy_evaluation_build_id", _policy_evaluation_build_id_impl)
_policy_evaluation_status_impl = _policy_evaluation_status
_policy_evaluation_status = _compat_export("_policy_evaluation_status", _policy_evaluation_status_impl)
_matching_build_policy_evaluation_impl = _matching_build_policy_evaluation
_matching_build_policy_evaluation = _compat_export(
    "_matching_build_policy_evaluation",
    _matching_build_policy_evaluation_impl,
)


def build_router(*, runtime: ModuleType) -> tuple[APIRouter, dict[str, Any]]:
    router = APIRouter()

    @router.post("/pull-request-sync/{repository_id}/{pull_request_id}/approve")
    def approve_pull_request(
        repository_id: str,
        pull_request_id: int,
        payload: PullRequestApproveRequest,
        request: Request,
    ) -> JSONResponse:
        require_system_operate_access = _runtime_attr(runtime, "require_system_operate_access")
        azure_devops_pull_request_config_from_env = _runtime_attr(
            runtime,
            "azure_devops_pull_request_config_from_env",
        )
        azure_devops_pull_request_client_cls = _runtime_attr(runtime, "AzureDevOpsPullRequestClient")
        viewer_identity_hints = _runtime_attr(runtime, "_viewer_identity_hints")
        reviewer_matches_viewer = _runtime_attr(runtime, "_reviewer_matches_viewer")

        auth_context = require_system_operate_access(request)
        viewer_hints = viewer_identity_hints(auth_context)
        requested_unique_name = _normalize_identity_token(payload.reviewerUniqueName)

        ado_config = azure_devops_pull_request_config_from_env()
        if ado_config is None:
            raise HTTPException(status_code=503, detail="Azure DevOps pull request actions are not configured.")

        ado_client = azure_devops_pull_request_client_cls(ado_config)
        try:
            reviewers = ado_client.list_pull_request_reviewers(
                repository_id=repository_id,
                pull_request_id=pull_request_id,
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to load pull request reviewers: {exc}") from exc

        normalized_reviewers = [
            reviewer
            for reviewer in reviewers
            if isinstance(reviewer, dict)
            and not bool(reviewer.get("hasDeclined"))
            and _reviewer_vote(reviewer.get("vote")) < 10
        ]
        if requested_unique_name:
            normalized_reviewers = [
                reviewer
                for reviewer in normalized_reviewers
                if _normalize_identity_token(reviewer.get("uniqueName")) == requested_unique_name
            ]

        if not normalized_reviewers:
            raise HTTPException(status_code=409, detail="No pending pull request approval is available.")

        reviewer = next(
            (item for item in normalized_reviewers if reviewer_matches_viewer(item, viewer_hints)),
            None,
        )
        if reviewer is None:
            raise HTTPException(
                status_code=403,
                detail="Pull request approval is only allowed for the current reviewer session.",
            )

        reviewer_id = str(reviewer.get("id") or "").strip()
        if not reviewer_id:
            raise HTTPException(status_code=409, detail="The selected reviewer is missing an Azure DevOps reviewer id.")

        try:
            ado_client.set_pull_request_reviewer_vote(
                repository_id=repository_id,
                pull_request_id=pull_request_id,
                reviewer_id=reviewer_id,
                vote=10,
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to approve pull request: {exc}") from exc

        reviewer_name = str(reviewer.get("displayName") or reviewer.get("uniqueName") or reviewer_id).strip()
        return JSONResponse(
            {
                "repositoryId": repository_id,
                "pullRequestId": int(pull_request_id),
                "action": "approve",
                "status": "completed",
                "message": f"Approved pull request review for {reviewer_name}.",
                "reviewerUniqueName": str(reviewer.get("uniqueName") or "").strip() or None,
                "links": [],
                "warnings": [],
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/pull-request-sync/{repository_id}/{pull_request_id}/retry")
    def retry_pull_request_validation(
        repository_id: str,
        pull_request_id: int,
        payload: PullRequestRetryRequest,
        request: Request,
    ) -> JSONResponse:
        require_system_operate_access = _runtime_attr(runtime, "require_system_operate_access")
        azure_devops_pull_request_config_from_env = _runtime_attr(
            runtime,
            "azure_devops_pull_request_config_from_env",
        )
        azure_devops_pull_request_client_cls = _runtime_attr(runtime, "AzureDevOpsPullRequestClient")
        build_status_for_retry = _runtime_attr(runtime, "_build_status_for_retry")
        pull_request_merge_ref = _runtime_attr(runtime, "_pull_request_merge_ref")
        project_id_from_build = _runtime_attr(runtime, "_project_id_from_build")
        matching_build_policy_evaluation = _runtime_attr(runtime, "_matching_build_policy_evaluation")
        policy_evaluation_build_id = _runtime_attr(runtime, "_policy_evaluation_build_id")
        policy_evaluation_status = _runtime_attr(runtime, "_policy_evaluation_status")

        require_system_operate_access(request)

        ado_config = azure_devops_pull_request_config_from_env()
        if ado_config is None:
            raise HTTPException(status_code=503, detail="Azure DevOps pull request actions are not configured.")

        ado_client = azure_devops_pull_request_client_cls(ado_config)
        try:
            build = ado_client.get_build(build_id=payload.runId)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to load validation run: {exc}") from exc

        repository = build.get("repository") if isinstance(build.get("repository"), dict) else {}
        definition = build.get("definition") if isinstance(build.get("definition"), dict) else {}
        build_repository_id = str(repository.get("id") or "").strip()
        source_branch = str(build.get("sourceBranch") or "").strip()
        build_status = build_status_for_retry(build)
        if build_repository_id != str(repository_id).strip():
            raise HTTPException(status_code=409, detail="Validation run does not belong to the requested repository.")
        if source_branch != pull_request_merge_ref(pull_request_id):
            raise HTTPException(status_code=409, detail="Validation run does not belong to the requested pull request.")
        if build_status not in {"failed", "canceled"}:
            raise HTTPException(status_code=409, detail="Only failed or canceled validation runs can be retried.")

        definition_id_int = _to_int_or_none(definition.get("id"))
        if definition_id_int is None:
            raise HTTPException(status_code=409, detail="Validation run is missing a pipeline definition id.")

        project_id = project_id_from_build(build)
        if not project_id:
            raise HTTPException(status_code=409, detail="Validation run is missing an Azure DevOps project id.")

        try:
            evaluations = ado_client.list_policy_evaluations(
                project_id=project_id,
                pull_request_id=pull_request_id,
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to load pull request policy evaluations: {exc}") from exc

        evaluation = matching_build_policy_evaluation(
            evaluations,
            definition_id=definition_id_int,
            run_id=payload.runId,
        )
        if evaluation is None:
            raise HTTPException(
                status_code=409,
                detail="No build policy evaluation matches the selected validation run.",
            )

        current_run_id = policy_evaluation_build_id(evaluation)
        if current_run_id is not None and current_run_id != payload.runId:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Validation run is no longer the current policy evaluation. "
                    "Refresh pull request sync before retrying."
                ),
            )

        evaluation_status = policy_evaluation_status(evaluation)
        if evaluation_status not in {"rejected", "broken"}:
            raise HTTPException(
                status_code=409,
                detail=f"Current build policy evaluation is {evaluation_status or 'unknown'}, not failed.",
            )

        evaluation_id = str(evaluation.get("evaluationId") or "").strip()
        if not evaluation_id:
            raise HTTPException(status_code=409, detail="Build policy evaluation is missing an evaluation id.")

        try:
            queued = ado_client.requeue_policy_evaluation(evaluation_id=evaluation_id)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to queue validation rerun: {exc}") from exc

        queued_run_id = policy_evaluation_build_id(queued)
        queued_run_name = str(definition.get("name") or "").strip() or None
        return JSONResponse(
            {
                "repositoryId": repository_id,
                "pullRequestId": int(pull_request_id),
                "action": "retry-stage",
                "status": "accepted",
                "message": "Queued the pull request build policy evaluation.",
                "runId": queued_run_id,
                "runName": queued_run_name,
                "links": [],
                "warnings": [],
            },
            status_code=202,
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/pull-request-sync/{repository_id}/{pull_request_id}/approve-check")
    def approve_pull_request_pipeline_check(
        repository_id: str,
        pull_request_id: int,
        payload: PullRequestApproveCheckRequest,
        request: Request,
    ) -> JSONResponse:
        require_system_operate_access = _runtime_attr(runtime, "require_system_operate_access")
        azure_devops_pull_request_config_from_env = _runtime_attr(
            runtime,
            "azure_devops_pull_request_config_from_env",
        )
        azure_devops_pull_request_client_cls = _runtime_attr(runtime, "AzureDevOpsPullRequestClient")
        pull_request_merge_ref = _runtime_attr(runtime, "_pull_request_merge_ref")
        matching_pending_approval_record = _runtime_attr(runtime, "_matching_pending_approval_record")
        approval_status = _runtime_attr(runtime, "_approval_status")
        approval_detail_by_id = _runtime_attr(runtime, "_approval_detail_by_id")

        require_system_operate_access(request)

        ado_config = azure_devops_pull_request_config_from_env()
        if ado_config is None:
            raise HTTPException(status_code=503, detail="Azure DevOps pull request actions are not configured.")

        ado_client = azure_devops_pull_request_client_cls(ado_config)
        try:
            build = ado_client.get_build(build_id=payload.runId)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to load validation run: {exc}") from exc

        repository = build.get("repository") if isinstance(build.get("repository"), dict) else {}
        definition = build.get("definition") if isinstance(build.get("definition"), dict) else {}
        build_repository_id = str(repository.get("id") or "").strip()
        source_branch = str(build.get("sourceBranch") or "").strip()
        if build_repository_id != str(repository_id).strip():
            raise HTTPException(status_code=409, detail="Validation run does not belong to the requested repository.")
        if source_branch != pull_request_merge_ref(pull_request_id):
            raise HTTPException(status_code=409, detail="Validation run does not belong to the requested pull request.")

        try:
            timeline = ado_client.get_build_timeline(build_id=payload.runId)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to load validation timeline: {exc}") from exc

        approval_record = matching_pending_approval_record(timeline, approval_id=payload.approvalId)
        if approval_record is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Pipeline approval is no longer pending for the selected validation run. "
                    "Refresh pull request sync before approving."
                ),
            )

        try:
            approvals = ado_client.list_pipeline_approvals(approval_ids=[payload.approvalId], top=1)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to load pipeline approval: {exc}") from exc

        approval = approval_detail_by_id(approvals, approval_id=payload.approvalId)
        if approval is None:
            raise HTTPException(status_code=409, detail="Pipeline approval is not available or no longer pending.")

        current_status = approval_status(approval.get("status"))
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
        updated_approval = approval_detail_by_id(updated_approvals, approval_id=payload.approvalId) or {}
        updated_status = approval_status(updated_approval.get("status")) or "approved"
        if updated_status == "unknown":
            updated_status = "approved"

        return JSONResponse(
            {
                "repositoryId": repository_id,
                "pullRequestId": int(pull_request_id),
                "action": "approve-check",
                "status": "completed",
                "message": "Approved the pull request pipeline gate.",
                "runId": int(payload.runId),
                "runName": str(definition.get("name") or "").strip() or None,
                "approvalId": payload.approvalId,
                "approvalStatus": updated_status,
                "links": [],
                "warnings": [],
            },
            headers={"Cache-Control": "no-store"},
        )

    return router, {
        "approve_pull_request": approve_pull_request,
        "retry_pull_request_validation": retry_pull_request_validation,
        "approve_pull_request_pipeline_check": approve_pull_request_pipeline_check,
    }
