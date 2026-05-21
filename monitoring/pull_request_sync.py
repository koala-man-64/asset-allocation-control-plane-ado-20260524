from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence
from urllib.parse import quote

import httpx


DEFAULT_AZURE_DEVOPS_API_VERSION = "7.1"
DEFAULT_AZURE_DEVOPS_POLICY_API_VERSION = "7.1-preview.1"
DEFAULT_AZURE_DEVOPS_TIMEOUT_SECONDS = 5.0
DEFAULT_ACTIVE_PULL_REQUEST_TOP = 100
DEFAULT_PULL_REQUEST_BUILD_TOP = 25

_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_FAILED_BUILD_RESULTS = {"failed", "canceled", "cancelled", "partiallysucceeded"}
_PENDING_APPROVAL_STATES = {"pending", "inprogress"}


@dataclass(frozen=True)
class AzureDevOpsPullRequestConfig:
    org_url: str
    project: str
    pat: str
    api_version: str = DEFAULT_AZURE_DEVOPS_API_VERSION
    timeout_seconds: float = DEFAULT_AZURE_DEVOPS_TIMEOUT_SECONDS


class AzureDevOpsPullRequestClient:
    def __init__(
        self,
        config: AzureDevOpsPullRequestConfig,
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

    def list_active_pull_requests(self, *, top: int = DEFAULT_ACTIVE_PULL_REQUEST_TOP) -> list[dict[str, Any]]:
        payload = self._request_json(
            "GET",
            "/_apis/git/pullrequests",
            params={
                "searchCriteria.status": "active",
                "$top": str(max(1, min(int(top), 250))),
            },
        )
        values = payload.get("value") if isinstance(payload, dict) else None
        return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []

    def list_pull_request_commits(self, *, repository_id: str, pull_request_id: int) -> list[dict[str, Any]]:
        payload = self._request_json(
            "GET",
            f"/_apis/git/repositories/{quote(repository_id, safe='')}/pullRequests/{pull_request_id}/commits",
        )
        values = payload.get("value") if isinstance(payload, dict) else None
        return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []

    def list_pull_request_work_items(self, *, repository_id: str, pull_request_id: int) -> list[dict[str, Any]]:
        payload = self._request_json(
            "GET",
            f"/_apis/git/repositories/{quote(repository_id, safe='')}/pullRequests/{pull_request_id}/workitems",
        )
        values = payload.get("value") if isinstance(payload, dict) else None
        return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []

    def list_pull_request_reviewers(self, *, repository_id: str, pull_request_id: int) -> list[dict[str, Any]]:
        payload = self._request_json(
            "GET",
            f"/_apis/git/repositories/{quote(repository_id, safe='')}/pullRequests/{pull_request_id}/reviewers",
        )
        values = payload.get("value") if isinstance(payload, dict) else None
        return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []

    def set_pull_request_reviewer_vote(
        self,
        *,
        repository_id: str,
        pull_request_id: int,
        reviewer_id: str,
        vote: int,
    ) -> dict[str, Any]:
        return self._request_json(
            "PUT",
            (
                f"/_apis/git/repositories/{quote(repository_id, safe='')}/pullRequests/"
                f"{pull_request_id}/reviewers/{quote(str(reviewer_id).strip(), safe='')}"
            ),
            json_body={
                "id": str(reviewer_id).strip(),
                "vote": int(vote),
            },
        )

    def list_work_items(self, ids: Sequence[int]) -> list[dict[str, Any]]:
        cleaned_ids = [int(item) for item in ids if int(item) > 0]
        if not cleaned_ids:
            return []
        payload = self._request_json(
            "POST",
            "/_apis/wit/workitemsbatch",
            json_body={
                "ids": cleaned_ids,
                "fields": ["System.Id", "System.Title", "System.WorkItemType", "System.State"],
            },
        )
        values = payload.get("value") if isinstance(payload, dict) else None
        return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []

    def get_ref_head(self, *, repository_id: str, ref_name: str) -> str:
        filter_name = _ref_filter(ref_name)
        if not filter_name:
            return ""
        payload = self._request_json(
            "GET",
            f"/_apis/git/repositories/{quote(repository_id, safe='')}/refs",
            params={"filter": filter_name},
        )
        values = payload.get("value") if isinstance(payload, dict) else None
        if not isinstance(values, list):
            return ""
        for item in values:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if name == ref_name:
                return _normalize_sha(item.get("objectId"))
        return ""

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

    def list_builds_for_branch(
        self,
        *,
        branch_name: str,
        top: int = DEFAULT_PULL_REQUEST_BUILD_TOP,
    ) -> list[dict[str, Any]]:
        payload = self._request_json(
            "GET",
            "/_apis/build/builds",
            params={
                "branchName": str(branch_name).strip(),
                "$top": str(max(1, min(int(top), 100))),
                "queryOrder": "queueTimeDescending",
            },
        )
        values = payload.get("value") if isinstance(payload, dict) else None
        return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []

    def queue_build(
        self,
        *,
        definition_id: int,
        source_branch: str,
        repository_id: str | None = None,
        repository_name: str | None = None,
        repository_type: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "definition": {"id": int(definition_id)},
            "sourceBranch": str(source_branch).strip(),
        }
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

    def list_policy_evaluations(
        self,
        *,
        project_id: str,
        pull_request_id: int,
        top: int = 100,
    ) -> list[dict[str, Any]]:
        artifact_id = f"vstfs:///CodeReview/CodeReviewId/{str(project_id).strip()}/{int(pull_request_id)}"
        payload = self._request_json(
            "GET",
            "/_apis/policy/evaluations",
            params={
                "artifactId": artifact_id,
                "$top": str(max(1, min(int(top), 100))),
            },
            api_version=DEFAULT_AZURE_DEVOPS_POLICY_API_VERSION,
        )
        values = payload.get("value") if isinstance(payload, dict) else None
        return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []

    def requeue_policy_evaluation(self, *, evaluation_id: str) -> dict[str, Any]:
        evaluation_id_text = str(evaluation_id or "").strip()
        if not evaluation_id_text:
            raise ValueError("Azure DevOps policy evaluation id is required.")
        return self._request_json(
            "PATCH",
            f"/_apis/policy/evaluations/{quote(evaluation_id_text, safe='')}",
            json_body={"status": "queued"},
            api_version=DEFAULT_AZURE_DEVOPS_POLICY_API_VERSION,
        )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _env_value(env: Mapping[str, str], *names: str) -> str:
    for name in names:
        value = str(env.get(name) or "").strip()
        if value:
            return value
    return ""


def azure_devops_pull_request_config_from_env(
    env: Mapping[str, str] = os.environ,
) -> AzureDevOpsPullRequestConfig | None:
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
    return AzureDevOpsPullRequestConfig(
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


def _normalize_sha(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if _HEX_SHA_RE.fullmatch(text) else ""


def _to_int_or_none(value: Any) -> int | None:
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _ref_filter(ref_name: str) -> str:
    text = str(ref_name or "").strip()
    return text.removeprefix("refs/") if text.startswith("refs/") else text


def _normalize_pull_request_status(value: Any) -> str:
    text = str(value or "").strip()
    return text if text in {"active", "abandoned", "completed"} else "unknown"


def _normalize_merge_status(value: Any) -> str:
    text = str(value or "").strip()
    return text if text in {"notSet", "queued", "conflicts", "succeeded", "rejectedByPolicy", "failure"} else "unknown"


def _commit_id(container: Mapping[str, Any] | None) -> str:
    if not isinstance(container, Mapping):
        return ""
    return _normalize_sha(container.get("commitId"))


def _repo_info(pr: Mapping[str, Any]) -> tuple[str, str]:
    repository = pr.get("repository") if isinstance(pr.get("repository"), dict) else {}
    repo_name = str(repository.get("name") or "").strip()
    repo_id = str(repository.get("id") or "").strip()
    return repo_name or repo_id or "unknown", repo_id


def _link(label: str, href: str) -> dict[str, str]:
    text = str(href or "").strip()
    return {"label": label, "href": text} if text else {}


def _web_href(item: Mapping[str, Any]) -> str:
    links = item.get("_links") if isinstance(item.get("_links"), dict) else {}
    web = links.get("web") if isinstance(links.get("web"), dict) else {}
    return str(web.get("href") or "").strip()


def _build_web_url(build: Mapping[str, Any], *, env: Mapping[str, str]) -> str:
    existing = _web_href(build)
    if existing:
        return existing
    project_url = _project_web_url(env)
    build_id = _to_int_or_none(build.get("id"))
    if not (project_url and build_id):
        return ""
    return f"{project_url}/_build/results?buildId={build_id}&view=results"


def _project_web_url(env: Mapping[str, str]) -> str:
    org_url = _env_value(env, "SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL", "AZURE_DEVOPS_ORG_URL")
    project = _env_value(env, "SYSTEM_STATUS_AZURE_DEVOPS_PROJECT", "AZURE_DEVOPS_PROJECT")
    if not (org_url and project):
        return ""
    return f"{org_url.rstrip('/')}/{quote(project, safe='')}"


def _pr_web_url(pr: Mapping[str, Any], *, repo_name: str, env: Mapping[str, str]) -> str:
    existing = _web_href(pr)
    if existing:
        return existing
    project_url = _project_web_url(env)
    pull_request_id = _to_int_or_none(pr.get("pullRequestId"))
    if not (project_url and repo_name and pull_request_id):
        return ""
    return f"{project_url}/_git/{quote(repo_name, safe='')}/pullrequest/{pull_request_id}"


def _commit_web_url(*, repo_name: str, commit_id: str, env: Mapping[str, str]) -> str:
    project_url = _project_web_url(env)
    if not (project_url and repo_name and commit_id):
        return ""
    return f"{project_url}/_git/{quote(repo_name, safe='')}/commit/{commit_id}"


def _work_item_web_url(*, work_item_id: int, env: Mapping[str, str]) -> str:
    project_url = _project_web_url(env)
    return f"{project_url}/_workitems/edit/{work_item_id}" if project_url and work_item_id > 0 else ""


def _commit_summary(commit: Mapping[str, Any], *, repo_name: str, env: Mapping[str, str]) -> dict[str, Any] | None:
    commit_id = _normalize_sha(commit.get("commitId"))
    if not commit_id:
        return None
    author = commit.get("author") if isinstance(commit.get("author"), dict) else {}
    links = []
    commit_href = _web_href(commit) or _commit_web_url(repo_name=repo_name, commit_id=commit_id, env=env)
    if commit_href:
        links.append({"label": "Commit", "href": commit_href})
    return {
        "commitId": commit_id,
        "comment": str(commit.get("comment") or "").strip() or None,
        "authorName": str(author.get("name") or "").strip() or None,
        "authorEmail": str(author.get("email") or "").strip() or None,
        "authoredAt": str(author.get("date") or "").strip() or None,
        "links": links,
        "warnings": [],
    }


def _work_item_refs(
    refs: Sequence[Mapping[str, Any]],
    *,
    details_by_id: Mapping[int, Mapping[str, Any]],
    env: Mapping[str, str],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[int] = set()
    for ref in refs:
        work_item_id = _to_int_or_none(ref.get("id"))
        if work_item_id is None or work_item_id in seen:
            continue
        seen.add(work_item_id)
        detail = details_by_id.get(work_item_id, {})
        fields = detail.get("fields") if isinstance(detail.get("fields"), dict) else {}
        links = []
        href = _work_item_web_url(work_item_id=work_item_id, env=env)
        if href:
            links.append({"label": "Work item", "href": href})
        rows.append(
            {
                "id": work_item_id,
                "title": str(fields.get("System.Title") or "").strip() or None,
                "workItemType": str(fields.get("System.WorkItemType") or "").strip() or None,
                "state": str(fields.get("System.State") or "").strip() or None,
                "links": links,
            }
        )
    return rows


def _normalize_reviewer_vote(value: Any) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def _reviewer_vote_label(vote: int) -> str:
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


def _reviewer_summary(reviewer: Mapping[str, Any], *, pr_href: str) -> dict[str, Any] | None:
    reviewer_id = str(reviewer.get("id") or "").strip()
    display_name = str(reviewer.get("displayName") or "").strip()
    unique_name = str(reviewer.get("uniqueName") or "").strip()
    if not (reviewer_id or display_name or unique_name):
        return None
    vote = _normalize_reviewer_vote(reviewer.get("vote"))
    links = []
    href = str(reviewer.get("reviewerUrl") or "").strip() or pr_href
    if href:
        links.append({"label": "Reviewer", "href": href})
    return {
        "id": reviewer_id or None,
        "displayName": display_name or None,
        "uniqueName": unique_name or None,
        "vote": vote,
        "voteLabel": _reviewer_vote_label(vote),
        "isRequired": bool(reviewer.get("isRequired")),
        "hasDeclined": bool(reviewer.get("hasDeclined")),
        "isFlagged": bool(reviewer.get("isFlagged")),
        "links": links,
    }


def _pull_request_merge_ref(pull_request_id: int) -> str:
    return f"refs/pull/{int(pull_request_id)}/merge"


def _build_result_token(build: Mapping[str, Any]) -> str:
    return str(build.get("result") or "").strip().lower()


def _build_status_token(build: Mapping[str, Any]) -> str:
    return str(build.get("status") or "").strip().lower()


def _stage_status_for_build(build: Mapping[str, Any]) -> str:
    result = _build_result_token(build)
    status = _build_status_token(build)
    if result in {"failed", "partiallysucceeded"}:
        return "failed"
    if result in {"canceled", "cancelled"}:
        return "canceled"
    if result == "succeeded":
        return "succeeded"
    if status in {"inprogress"}:
        return "running"
    if status in {"notstarted", "postponed"}:
        return "pending"
    return "unknown"


def _build_definition_id(build: Mapping[str, Any]) -> int | None:
    definition = build.get("definition") if isinstance(build.get("definition"), dict) else {}
    return _to_int_or_none(definition.get("id"))


def _latest_builds_by_definition(builds: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    latest: list[Mapping[str, Any]] = []
    seen_definition_ids: set[int] = set()
    for build in builds:
        definition_id = _build_definition_id(build)
        if definition_id is None:
            latest.append(build)
            continue
        if definition_id in seen_definition_ids:
            continue
        seen_definition_ids.add(definition_id)
        latest.append(build)
    return latest


def _failed_stage_from_build(build: Mapping[str, Any], *, env: Mapping[str, str]) -> dict[str, Any] | None:
    build_id = _to_int_or_none(build.get("id"))
    if build_id is None:
        return None

    stage_status = _stage_status_for_build(build)
    result = _build_result_token(build)
    if stage_status not in {"failed", "canceled"} and result not in _FAILED_BUILD_RESULTS:
        return None

    definition = build.get("definition") if isinstance(build.get("definition"), dict) else {}
    pipeline_name = str(definition.get("name") or "").strip() or "Pull request validation"
    build_number = str(build.get("buildNumber") or "").strip() or None
    href = _build_web_url(build, env=env)
    links = [{"label": "Build", "href": href}] if href else []
    warnings: list[str] = []
    if result == "partiallysucceeded":
        warnings.append("Validation completed partially succeeded.")

    return {
        "name": pipeline_name,
        "status": stage_status,
        "result": stage_status,
        "runId": build_id,
        "runName": build_number,
        "pipelineName": pipeline_name,
        "action": {
            "kind": "retry-stage",
            "label": "Retry validation run",
            "href": href or None,
            "links": links,
        },
        "links": links,
        "warnings": warnings,
    }


def _timeline_records(timeline: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    records = timeline.get("records") if isinstance(timeline, Mapping) else None
    return [record for record in records if isinstance(record, Mapping)] if isinstance(records, list) else []


def _approval_id_from_timeline_record(record: Mapping[str, Any]) -> str:
    for key in ("identifier", "approvalId"):
        value = str(record.get(key) or "").strip()
        if value:
            return value
    return ""


def _is_pending_approval_timeline_record(record: Mapping[str, Any]) -> bool:
    record_type = str(record.get("type") or "").strip().lower()
    state = str(record.get("state") or "").strip().lower()
    result = str(record.get("result") or "").strip().lower()
    if record_type != "checkpoint.approval":
        return False
    if result in {"succeeded", "failed", "canceled", "cancelled", "skipped"}:
        return False
    return state in _PENDING_APPROVAL_STATES


def _normalize_pipeline_approval_status(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text == "timedout":
        text = "timed-out"
    return text if text in {"pending", "approved", "rejected", "skipped"} else "unknown"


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


def _pending_approval_stages_from_build(
    build: Mapping[str, Any],
    *,
    timeline: Mapping[str, Any],
    approvals_by_id: Mapping[str, Mapping[str, Any]],
    env: Mapping[str, str],
) -> list[dict[str, Any]]:
    build_id = _to_int_or_none(build.get("id"))
    if build_id is None:
        return []

    definition = build.get("definition") if isinstance(build.get("definition"), dict) else {}
    pipeline_name = str(definition.get("name") or "").strip() or "Pull request validation"
    build_number = str(build.get("buildNumber") or "").strip() or None
    href = _build_web_url(build, env=env)
    links = [{"label": "Build", "href": href}] if href else []
    stages: list[dict[str, Any]] = []

    for record in _timeline_records(timeline):
        if not _is_pending_approval_timeline_record(record):
            continue
        approval_id = _approval_id_from_timeline_record(record)
        record_name = str(record.get("name") or "").strip()
        if not approval_id:
            stages.append(
                {
                    "name": record_name or "Pipeline approval",
                    "status": "pending",
                    "result": "pending",
                    "runId": build_id,
                    "runName": build_number,
                    "pipelineName": pipeline_name,
                    "links": links,
                    "warnings": ["Pending pipeline approval is missing an Azure DevOps approval id."],
                }
            )
            continue

        approval = approvals_by_id.get(approval_id, {})
        approval_status = _normalize_pipeline_approval_status(approval.get("status")) if approval else "pending"
        if approval and approval_status != "pending":
            continue

        approver = _assigned_approver(approval)
        instructions = str(approval.get("instructions") or "").strip() or None
        action = {
            "kind": "approve-check",
            "label": "Approve pipeline gate",
            "href": href or None,
            "links": links,
        }
        stages.append(
            {
                "name": record_name or "Pipeline approval",
                "status": "pending",
                "result": "pending",
                "runId": build_id,
                "runName": build_number,
                "pipelineName": pipeline_name,
                "approval": {
                    "approvalId": approval_id,
                    "status": "pending",
                    "approverDisplayName": str(approver.get("displayName") or "").strip() or None,
                    "approverUniqueName": _identity_unique_name(approver) or None,
                    "instructions": instructions,
                    "reason": str(record.get("message") or record_name or "Pipeline gate is waiting for approval.").strip(),
                    "action": action,
                    "links": links,
                },
                "action": action,
                "links": links,
                "warnings": [],
            }
        )
    return stages


def _result_for_pr(
    *,
    merge_status: str,
    source_head_sha: str,
    target_head_sha: str,
    last_merge_source_commit: str,
    last_merge_target_commit: str,
) -> tuple[str, list[str], list[str]]:
    warnings: list[str] = []
    errors: list[str] = []
    if merge_status in {"conflicts", "failure"}:
        warnings.append(f"Azure DevOps merge evaluation is {merge_status}.")
        return "conflict", warnings, errors
    if merge_status == "rejectedByPolicy":
        errors.append("Azure DevOps rejected the pull request by policy.")
        return "error", warnings, errors
    if not (source_head_sha and target_head_sha and last_merge_source_commit and last_merge_target_commit):
        warnings.append("Pull request head or merge-basis evidence is incomplete.")
        return "unknown", warnings, errors
    if source_head_sha != last_merge_source_commit:
        warnings.append("Source branch moved after the last merge evaluation.")
        return "source-stale", warnings, errors
    if target_head_sha != last_merge_target_commit:
        warnings.append("Target branch moved after the last merge evaluation.")
        return "target-stale", warnings, errors
    if merge_status == "succeeded":
        return "synced", warnings, errors
    warnings.append(f"Azure DevOps merge evaluation is {merge_status}.")
    return "unknown", warnings, errors


def _empty_summary() -> dict[str, int]:
    return {
        "totalPullRequests": 0,
        "drafts": 0,
        "ready": 0,
        "synced": 0,
        "targetStale": 0,
        "sourceStale": 0,
        "conflicts": 0,
        "unknown": 0,
        "unavailable": 0,
        "error": 0,
        "failedStages": 0,
        "pendingApprovals": 0,
    }


def _summary_for(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    summary = _empty_summary()
    summary["totalPullRequests"] = len(rows)
    for row in rows:
        if bool(row.get("isDraft")):
            summary["drafts"] += 1
        else:
            summary["ready"] += 1
        result = str(row.get("result") or "unknown")
        if result == "synced":
            summary["synced"] += 1
        elif result == "target-stale":
            summary["targetStale"] += 1
        elif result == "source-stale":
            summary["sourceStale"] += 1
        elif result == "conflict":
            summary["conflicts"] += 1
        elif result in {"unavailable", "error", "unknown"}:
            summary[result] += 1
        else:
            summary["unknown"] += 1
        stages = row.get("stages")
        if isinstance(stages, list):
            for stage in stages:
                if not isinstance(stage, Mapping):
                    continue
                stage_status = str(stage.get("result") or stage.get("status") or "").strip().lower()
                action = stage.get("action") if isinstance(stage.get("action"), Mapping) else {}
                approval = stage.get("approval") if isinstance(stage.get("approval"), Mapping) else {}
                if stage_status in {"failed", "canceled", "cancelled"}:
                    summary["failedStages"] += 1
                if (
                    str(action.get("kind") or "").strip() == "approve-check"
                    or _normalize_pipeline_approval_status(approval.get("status")) == "pending"
                ):
                    summary["pendingApprovals"] += 1
    return summary


def _aggregate_result(summary: Mapping[str, int]) -> str:
    if summary.get("error", 0) > 0:
        return "error"
    if summary.get("conflicts", 0) > 0:
        return "conflict"
    if summary.get("sourceStale", 0) > 0:
        return "source-stale"
    if summary.get("targetStale", 0) > 0:
        return "target-stale"
    if summary.get("unavailable", 0) > 0:
        return "unavailable"
    if summary.get("unknown", 0) > 0:
        return "unknown"
    return "synced"


def collect_pull_request_sync(
    *,
    checked_at: str | None = None,
    env: Mapping[str, str] = os.environ,
    ado_client: Any | None = None,
) -> dict[str, Any]:
    checked_at_value = checked_at or _utc_now_iso()
    errors: list[str] = []
    warnings: list[str] = []

    if ado_client is None:
        ado_config = azure_devops_pull_request_config_from_env(env)
        if ado_config is None:
            return {
                "checkedAt": checked_at_value,
                "status": "unavailable",
                "result": "unavailable",
                "summary": _empty_summary(),
                "pullRequests": [],
                "links": [],
                "warnings": [],
                "errors": [
                    "Azure DevOps pull request state is unavailable: set "
                    "SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL, SYSTEM_STATUS_AZURE_DEVOPS_PROJECT, "
                    "and SYSTEM_STATUS_AZURE_DEVOPS_PAT."
                ],
            }
        ado_client = AzureDevOpsPullRequestClient(ado_config)

    try:
        pull_requests = ado_client.list_active_pull_requests(top=DEFAULT_ACTIVE_PULL_REQUEST_TOP)
    except Exception as exc:
        return {
            "checkedAt": checked_at_value,
            "status": "unavailable",
            "result": "unavailable",
            "summary": _empty_summary(),
            "pullRequests": [],
            "links": [],
            "warnings": [],
            "errors": [f"Azure DevOps pull request state is unavailable: {exc}"],
        }

    rows: list[dict[str, Any]] = []
    for pr in pull_requests:
        repo_name, repository_id = _repo_info(pr)
        pull_request_id = _to_int_or_none(pr.get("pullRequestId"))
        if not (repository_id and pull_request_id):
            warnings.append("Skipped a pull request without repository id or pull request id.")
            continue

        source_ref_name = str(pr.get("sourceRefName") or "").strip()
        target_ref_name = str(pr.get("targetRefName") or "").strip()
        merge_status = _normalize_merge_status(pr.get("mergeStatus"))
        source_head_sha = ""
        target_head_sha = ""
        commits: list[dict[str, Any]] = []
        work_item_refs: list[dict[str, Any]] = []
        reviewers: list[dict[str, Any]] = []
        stages: list[dict[str, Any]] = []
        row_warnings: list[str] = []
        row_errors: list[str] = []

        try:
            source_head_sha = ado_client.get_ref_head(repository_id=repository_id, ref_name=source_ref_name)
        except Exception as exc:
            row_warnings.append(f"Source branch head is unavailable: {exc}")
        try:
            target_head_sha = ado_client.get_ref_head(repository_id=repository_id, ref_name=target_ref_name)
        except Exception as exc:
            row_warnings.append(f"Target branch head is unavailable: {exc}")
        try:
            raw_commits = ado_client.list_pull_request_commits(
                repository_id=repository_id,
                pull_request_id=pull_request_id,
            )
            commits = [
                item
                for item in (
                    _commit_summary(commit, repo_name=repo_name, env=env)
                    for commit in raw_commits[:20]
                    if isinstance(commit, dict)
                )
                if item is not None
            ]
            if not source_head_sha and commits:
                source_head_sha = commits[0]["commitId"]
        except Exception as exc:
            row_warnings.append(f"Pull request commits are unavailable: {exc}")
        try:
            raw_work_items = ado_client.list_pull_request_work_items(
                repository_id=repository_id,
                pull_request_id=pull_request_id,
            )
            work_item_ids = [
                item
                for item in (_to_int_or_none(ref.get("id")) for ref in raw_work_items if isinstance(ref, dict))
                if item is not None
            ]
            work_item_details = ado_client.list_work_items(work_item_ids)
            details_by_id = {
                int(item["id"]): item
                for item in work_item_details
                if isinstance(item, dict) and _to_int_or_none(item.get("id")) is not None
            }
            work_item_refs = _work_item_refs(raw_work_items, details_by_id=details_by_id, env=env)
        except Exception as exc:
            row_warnings.append(f"Linked work items are unavailable: {exc}")
        try:
            raw_reviewers = ado_client.list_pull_request_reviewers(
                repository_id=repository_id,
                pull_request_id=pull_request_id,
            )
            pr_href = _pr_web_url(pr, repo_name=repo_name, env=env)
            reviewers = [
                item
                for item in (
                    _reviewer_summary(reviewer, pr_href=pr_href)
                    for reviewer in raw_reviewers
                    if isinstance(reviewer, dict)
                )
                if item is not None
            ]
        except Exception as exc:
            row_warnings.append(f"Pull request reviewers are unavailable: {exc}")
        try:
            raw_builds = ado_client.list_builds_for_branch(
                branch_name=_pull_request_merge_ref(pull_request_id),
                top=DEFAULT_PULL_REQUEST_BUILD_TOP,
            )
            latest_builds = _latest_builds_by_definition(
                [build for build in raw_builds if isinstance(build, dict)]
            )
            matching_builds = [
                build
                for build in latest_builds
                if str(
                    (
                        build.get("repository")
                        if isinstance(build.get("repository"), dict)
                        else {}
                    ).get("id")
                    or ""
                ).strip()
                == repository_id
            ]
            failed_stages = [
                item
                for item in (
                    _failed_stage_from_build(build, env=env)
                    for build in matching_builds
                )
                if item is not None
            ]
            pending_approval_stages: list[dict[str, Any]] = []
            for build in matching_builds:
                build_id = _to_int_or_none(build.get("id"))
                if build_id is None:
                    continue
                try:
                    timeline = ado_client.get_build_timeline(build_id=build_id)
                except Exception as exc:
                    row_warnings.append(f"Pull request validation timeline is unavailable for run {build_id}: {exc}")
                    continue
                approval_ids = [
                    approval_id
                    for approval_id in (
                        _approval_id_from_timeline_record(record)
                        for record in _timeline_records(timeline)
                        if _is_pending_approval_timeline_record(record)
                    )
                    if approval_id
                ]
                approvals_by_id: dict[str, Mapping[str, Any]] = {}
                if approval_ids:
                    try:
                        approvals = ado_client.list_pipeline_approvals(
                            approval_ids=approval_ids,
                            state="pending",
                            top=len(approval_ids),
                        )
                        approvals_by_id = {
                            str(approval.get("id") or "").strip(): approval
                            for approval in approvals
                            if isinstance(approval, Mapping) and str(approval.get("id") or "").strip()
                        }
                    except Exception as exc:
                        row_warnings.append(
                            f"Pipeline approval details are unavailable for run {build_id}: {exc}"
                        )
                pending_approval_stages.extend(
                    _pending_approval_stages_from_build(
                        build,
                        timeline=timeline,
                        approvals_by_id=approvals_by_id,
                        env=env,
                    )
                )
            stages = failed_stages + pending_approval_stages
        except Exception as exc:
            row_warnings.append(f"Pull request validation runs are unavailable: {exc}")

        last_merge_source_commit = _commit_id(pr.get("lastMergeSourceCommit"))
        last_merge_target_commit = _commit_id(pr.get("lastMergeTargetCommit"))
        result, sync_warnings, sync_errors = _result_for_pr(
            merge_status=merge_status,
            source_head_sha=source_head_sha,
            target_head_sha=target_head_sha,
            last_merge_source_commit=last_merge_source_commit,
            last_merge_target_commit=last_merge_target_commit,
        )
        row_warnings.extend(sync_warnings)
        row_errors.extend(sync_errors)

        pr_links = []
        href = _pr_web_url(pr, repo_name=repo_name, env=env)
        if href:
            pr_links.append({"label": "Pull request", "href": href})

        created_by = pr.get("createdBy") if isinstance(pr.get("createdBy"), dict) else {}
        rows.append(
            {
                "repo": repo_name,
                "repositoryId": repository_id,
                "pullRequestId": pull_request_id,
                "title": str(pr.get("title") or f"PR {pull_request_id}").strip(),
                "status": _normalize_pull_request_status(pr.get("status")),
                "isDraft": bool(pr.get("isDraft")),
                "createdByDisplayName": str(created_by.get("displayName") or "").strip() or None,
                "sourceRefName": source_ref_name,
                "targetRefName": target_ref_name,
                "sourceHeadSha": source_head_sha or None,
                "targetHeadSha": target_head_sha or None,
                "lastMergeSourceCommit": last_merge_source_commit or None,
                "lastMergeTargetCommit": last_merge_target_commit or None,
                "lastMergeCommit": _commit_id(pr.get("lastMergeCommit")) or None,
                "mergeStatus": merge_status,
                "result": result,
                "createdAt": str(pr.get("creationDate") or "").strip() or None,
                "updatedAt": str(pr.get("closedDate") or "").strip() or None,
                "workItems": work_item_refs,
                "commits": commits,
                "_reviewers": reviewers,
                "stages": stages or None,
                "links": pr_links,
                "warnings": row_warnings,
                "errors": row_errors,
            }
        )

    summary = _summary_for(rows)
    result = _aggregate_result(summary)
    status = "available"
    if errors and not rows:
        status = "unavailable"
        result = "unavailable"
    elif errors or any(row.get("errors") for row in rows):
        status = "partial"
    elif any(row.get("warnings") for row in rows):
        status = "partial"

    return {
        "checkedAt": checked_at_value,
        "status": status,
        "result": result,
        "summary": summary,
        "pullRequests": rows,
        "links": [],
        "warnings": warnings,
        "errors": errors,
    }
