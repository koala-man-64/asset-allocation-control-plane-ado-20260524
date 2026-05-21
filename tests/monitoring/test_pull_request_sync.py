from __future__ import annotations

import json
from typing import Any, Sequence

import httpx

from monitoring.pull_request_sync import (
    AzureDevOpsPullRequestClient,
    AzureDevOpsPullRequestConfig,
    collect_pull_request_sync,
)


class FakePullRequestClient:
    def __init__(
        self,
        *,
        pull_requests: Sequence[dict[str, Any]] | Exception,
        refs: dict[tuple[str, str], str] | None = None,
        commits: dict[tuple[str, int], Sequence[dict[str, Any]]] | None = None,
        work_items: dict[tuple[str, int], Sequence[dict[str, Any]]] | None = None,
        reviewers: dict[tuple[str, int], Sequence[dict[str, Any]]] | None = None,
        builds_by_branch: dict[str, Sequence[dict[str, Any]]] | None = None,
        timelines_by_build: dict[int, dict[str, Any]] | None = None,
        approvals_by_id: dict[str, dict[str, Any]] | None = None,
        work_item_details: Sequence[dict[str, Any]] | None = None,
    ) -> None:
        self._pull_requests = pull_requests
        self._refs = refs or {}
        self._commits = commits or {}
        self._work_items = work_items or {}
        self._reviewers = reviewers or {}
        self._builds_by_branch = builds_by_branch or {}
        self._timelines_by_build = timelines_by_build or {}
        self._approvals_by_id = approvals_by_id or {}
        self._work_item_details = list(work_item_details or [])

    def list_active_pull_requests(self, *, top: int = 100) -> list[dict[str, Any]]:
        if isinstance(self._pull_requests, Exception):
            raise self._pull_requests
        return list(self._pull_requests)

    def get_ref_head(self, *, repository_id: str, ref_name: str) -> str:
        return self._refs.get((repository_id, ref_name), "")

    def list_pull_request_commits(self, *, repository_id: str, pull_request_id: int) -> list[dict[str, Any]]:
        return list(self._commits.get((repository_id, pull_request_id), []))

    def list_pull_request_work_items(self, *, repository_id: str, pull_request_id: int) -> list[dict[str, Any]]:
        return list(self._work_items.get((repository_id, pull_request_id), []))

    def list_pull_request_reviewers(self, *, repository_id: str, pull_request_id: int) -> list[dict[str, Any]]:
        return list(self._reviewers.get((repository_id, pull_request_id), []))

    def list_work_items(self, ids: Sequence[int]) -> list[dict[str, Any]]:
        requested = set(ids)
        return [item for item in self._work_item_details if item.get("id") in requested]

    def list_builds_for_branch(self, *, branch_name: str, top: int = 25) -> list[dict[str, Any]]:
        return list(self._builds_by_branch.get(branch_name, []))[:top]

    def get_build_timeline(self, *, build_id: int) -> dict[str, Any]:
        return dict(self._timelines_by_build.get(int(build_id), {"records": []}))

    def list_pipeline_approvals(
        self,
        *,
        approval_ids: Sequence[str] | None = None,
        state: str | None = None,
        top: int = 100,
    ) -> list[dict[str, Any]]:
        ids = [str(item) for item in approval_ids or []]
        approvals = [self._approvals_by_id[item] for item in ids if item in self._approvals_by_id]
        if state:
            approvals = [item for item in approvals if str(item.get("status") or "").lower() == state]
        return approvals[:top]


def _pr(
    *,
    pull_request_id: int = 280,
    merge_status: str = "succeeded",
    source_sha: str = "2222222222222222222222222222222222222222",
    target_sha: str = "1111111111111111111111111111111111111111",
    is_draft: bool = False,
) -> dict[str, Any]:
    return {
        "pullRequestId": pull_request_id,
        "title": "AB#178 Add symbol cleanup run review UI",
        "status": "active",
        "isDraft": is_draft,
        "sourceRefName": "refs/heads/feature",
        "targetRefName": "refs/heads/main",
        "mergeStatus": merge_status,
        "creationDate": "2026-05-15T13:39:30Z",
        "createdBy": {"displayName": "rudy"},
        "repository": {"id": "repo-ui", "name": "asset-allocation-ui"},
        "lastMergeSourceCommit": {"commitId": source_sha},
        "lastMergeTargetCommit": {"commitId": target_sha},
        "lastMergeCommit": {"commitId": "3333333333333333333333333333333333333333"},
        "_links": {"web": {"href": f"https://dev.azure.com/example/_git/ui/pullrequest/{pull_request_id}"}},
    }


def test_collect_pull_request_sync_marks_synced_pr_with_commits_and_work_items() -> None:
    source_sha = "2222222222222222222222222222222222222222"
    target_sha = "1111111111111111111111111111111111111111"
    client = FakePullRequestClient(
        pull_requests=[_pr(source_sha=source_sha, target_sha=target_sha)],
        refs={
            ("repo-ui", "refs/heads/feature"): source_sha,
            ("repo-ui", "refs/heads/main"): target_sha,
        },
        commits={
            ("repo-ui", 280): [
                {
                    "commitId": source_sha,
                    "comment": "Add review UI",
                    "author": {
                        "name": "rudy",
                        "email": "rdprokes@gmail.com",
                        "date": "2026-05-15T14:34:47Z",
                    },
                }
            ]
        },
        work_items={("repo-ui", 280): [{"id": "178"}]},
        work_item_details=[
            {
                "id": 178,
                "fields": {
                    "System.Title": "Review symbol cleanup results and exceptions",
                    "System.WorkItemType": "User Story",
                    "System.State": "Active",
                },
            }
        ],
    )

    payload = collect_pull_request_sync(
        checked_at="2026-05-15T15:00:00+00:00",
        env={
            "SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL": "https://dev.azure.com/example",
            "SYSTEM_STATUS_AZURE_DEVOPS_PROJECT": "AdaptiveAssetAllocation",
        },
        ado_client=client,
    )

    assert payload["status"] == "available"
    assert payload["result"] == "synced"
    assert payload["summary"]["totalPullRequests"] == 1
    assert payload["summary"]["synced"] == 1
    row = payload["pullRequests"][0]
    assert row["repo"] == "asset-allocation-ui"
    assert row["sourceHeadSha"] == source_sha
    assert row["targetHeadSha"] == target_sha
    assert row["commits"][0]["comment"] == "Add review UI"
    assert row["workItems"][0]["id"] == 178
    assert row["workItems"][0]["links"][0]["href"].endswith("/_workitems/edit/178")


def test_collect_pull_request_sync_reports_missing_credentials_loudly() -> None:
    payload = collect_pull_request_sync(
        checked_at="2026-05-15T15:00:00+00:00",
        env={},
        ado_client=None,
    )

    assert payload["status"] == "unavailable"
    assert payload["result"] == "unavailable"
    assert payload["pullRequests"] == []
    assert any("Azure DevOps pull request state is unavailable" in item for item in payload["errors"])


def test_collect_pull_request_sync_marks_target_stale_when_main_moves() -> None:
    source_sha = "2222222222222222222222222222222222222222"
    target_sha = "9999999999999999999999999999999999999999"
    client = FakePullRequestClient(
        pull_requests=[_pr(source_sha=source_sha)],
        refs={
            ("repo-ui", "refs/heads/feature"): source_sha,
            ("repo-ui", "refs/heads/main"): target_sha,
        },
    )

    payload = collect_pull_request_sync(
        checked_at="2026-05-15T15:00:00+00:00",
        env={},
        ado_client=client,
    )

    assert payload["result"] == "target-stale"
    assert payload["summary"]["targetStale"] == 1
    assert payload["pullRequests"][0]["result"] == "target-stale"
    assert "Target branch moved after the last merge evaluation." in payload["pullRequests"][0]["warnings"]


def test_collect_pull_request_sync_marks_merge_conflicts() -> None:
    client = FakePullRequestClient(
        pull_requests=[_pr(merge_status="conflicts")],
        refs={
            ("repo-ui", "refs/heads/feature"): "2222222222222222222222222222222222222222",
            ("repo-ui", "refs/heads/main"): "1111111111111111111111111111111111111111",
        },
    )

    payload = collect_pull_request_sync(
        checked_at="2026-05-15T15:00:00+00:00",
        env={},
        ado_client=client,
    )

    assert payload["result"] == "conflict"
    assert payload["summary"]["conflicts"] == 1
    assert payload["pullRequests"][0]["mergeStatus"] == "conflicts"


def test_collect_pull_request_sync_collects_reviewers_and_failed_validation_runs() -> None:
    source_sha = "2222222222222222222222222222222222222222"
    target_sha = "1111111111111111111111111111111111111111"
    client = FakePullRequestClient(
        pull_requests=[_pr(source_sha=source_sha, target_sha=target_sha)],
        refs={
            ("repo-ui", "refs/heads/feature"): source_sha,
            ("repo-ui", "refs/heads/main"): target_sha,
        },
        reviewers={
            ("repo-ui", 280): [
                {
                    "id": "reviewer-1",
                    "displayName": "Rudy Prokes",
                    "uniqueName": "rdprokes@example.com",
                    "vote": 0,
                    "isRequired": True,
                }
            ]
        },
        builds_by_branch={
            "refs/pull/280/merge": [
                {
                    "id": 1958,
                    "buildNumber": "asset-allocation-ui-ci-20260517.1",
                    "status": "completed",
                    "result": "failed",
                    "definition": {"id": 44, "name": "asset-allocation-ui-ci"},
                    "repository": {"id": "repo-ui", "name": "asset-allocation-ui", "type": "TfsGit"},
                }
            ]
        },
    )

    payload = collect_pull_request_sync(
        checked_at="2026-05-17T12:00:00+00:00",
        env={
            "SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL": "https://dev.azure.com/example",
            "SYSTEM_STATUS_AZURE_DEVOPS_PROJECT": "AdaptiveAssetAllocation",
        },
        ado_client=client,
    )

    assert payload["summary"]["failedStages"] == 1
    row = payload["pullRequests"][0]
    assert row["_reviewers"][0]["uniqueName"] == "rdprokes@example.com"
    assert row["stages"][0]["pipelineName"] == "asset-allocation-ui-ci"
    assert row["stages"][0]["runId"] == 1958
    assert row["stages"][0]["action"]["kind"] == "retry-stage"


def test_collect_pull_request_sync_projects_pending_pipeline_approvals() -> None:
    source_sha = "2222222222222222222222222222222222222222"
    target_sha = "1111111111111111111111111111111111111111"
    approval_id = "b2d2ab90-b959-4cc1-a63b-663965c445d2"
    client = FakePullRequestClient(
        pull_requests=[_pr(source_sha=source_sha, target_sha=target_sha)],
        refs={
            ("repo-ui", "refs/heads/feature"): source_sha,
            ("repo-ui", "refs/heads/main"): target_sha,
        },
        builds_by_branch={
            "refs/pull/280/merge": [
                {
                    "id": 1960,
                    "buildNumber": "asset-allocation-ui-deploy-20260517.3",
                    "status": "inProgress",
                    "definition": {"id": 44, "name": "asset-allocation-ui-deploy"},
                    "repository": {"id": "repo-ui", "name": "asset-allocation-ui", "type": "TfsGit"},
                }
            ]
        },
        timelines_by_build={
            1960: {
                "records": [
                    {
                        "type": "Checkpoint.Approval",
                        "name": "Deploy approval",
                        "state": "inProgress",
                        "identifier": approval_id,
                    }
                ]
            }
        },
        approvals_by_id={
            approval_id: {
                "id": approval_id,
                "status": "pending",
                "instructions": "Approve production deploy.",
                "steps": [
                    {
                        "status": "pending",
                        "assignedApprover": {
                            "displayName": "Rudy Prokes",
                            "uniqueName": "rdprokes@example.com",
                        },
                    }
                ],
            }
        },
    )

    payload = collect_pull_request_sync(
        checked_at="2026-05-17T12:00:00+00:00",
        env={
            "SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL": "https://dev.azure.com/example",
            "SYSTEM_STATUS_AZURE_DEVOPS_PROJECT": "AdaptiveAssetAllocation",
        },
        ado_client=client,
    )

    assert payload["summary"]["pendingApprovals"] == 1
    stage = payload["pullRequests"][0]["stages"][0]
    assert stage["action"]["kind"] == "approve-check"
    assert stage["approval"]["approvalId"] == approval_id
    assert stage["approval"]["approverUniqueName"] == "rdprokes@example.com"
    assert stage["approval"]["instructions"] == "Approve production deploy."


def test_collect_pull_request_sync_ignores_stale_failed_validation_runs() -> None:
    source_sha = "2222222222222222222222222222222222222222"
    target_sha = "1111111111111111111111111111111111111111"
    client = FakePullRequestClient(
        pull_requests=[_pr(source_sha=source_sha, target_sha=target_sha)],
        refs={
            ("repo-ui", "refs/heads/feature"): source_sha,
            ("repo-ui", "refs/heads/main"): target_sha,
        },
        builds_by_branch={
            "refs/pull/280/merge": [
                {
                    "id": 1960,
                    "buildNumber": "asset-allocation-ui-ci-20260517.2",
                    "status": "completed",
                    "result": "succeeded",
                    "definition": {"id": 44, "name": "asset-allocation-ui-ci"},
                    "repository": {"id": "repo-ui", "name": "asset-allocation-ui", "type": "TfsGit"},
                },
                {
                    "id": 1959,
                    "buildNumber": "asset-allocation-ui-security-20260517.1",
                    "status": "completed",
                    "result": "failed",
                    "definition": {"id": 45, "name": "asset-allocation-ui-security"},
                    "repository": {"id": "repo-ui", "name": "asset-allocation-ui", "type": "TfsGit"},
                },
                {
                    "id": 1958,
                    "buildNumber": "asset-allocation-ui-ci-20260517.1",
                    "status": "completed",
                    "result": "failed",
                    "definition": {"id": 44, "name": "asset-allocation-ui-ci"},
                    "repository": {"id": "repo-ui", "name": "asset-allocation-ui", "type": "TfsGit"},
                },
            ]
        },
    )

    payload = collect_pull_request_sync(
        checked_at="2026-05-17T12:00:00+00:00",
        env={
            "SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL": "https://dev.azure.com/example",
            "SYSTEM_STATUS_AZURE_DEVOPS_PROJECT": "AdaptiveAssetAllocation",
        },
        ado_client=client,
    )

    assert payload["summary"]["failedStages"] == 1
    stages = payload["pullRequests"][0]["stages"]
    assert len(stages) == 1
    assert stages[0]["runId"] == 1959


def test_pull_request_client_requeues_policy_evaluation_with_preview_api() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        params = dict(request.url.params.multi_items())
        assert params["api-version"] == "7.1-preview.1"
        if request.method == "GET":
            assert request.url.path.endswith("/AdaptiveAssetAllocation/_apis/policy/evaluations")
            assert params["artifactId"] == "vstfs:///CodeReview/CodeReviewId/project-1/280"
            return httpx.Response(200, json={"value": [{"evaluationId": "eval-1"}]})
        if request.method == "PATCH":
            assert request.url.path.endswith("/AdaptiveAssetAllocation/_apis/policy/evaluations/eval-1")
            assert json.loads(request.content.decode("utf-8")) == {"status": "queued"}
            return httpx.Response(200, json={"evaluationId": "eval-1", "status": "queued"})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    client = AzureDevOpsPullRequestClient(
        AzureDevOpsPullRequestConfig(
            org_url="https://dev.azure.com/example",
            project="AdaptiveAssetAllocation",
            pat="token",
        ),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    evaluations = client.list_policy_evaluations(project_id="project-1", pull_request_id=280)
    requeued = client.requeue_policy_evaluation(evaluation_id="eval-1")

    assert evaluations == [{"evaluationId": "eval-1"}]
    assert requeued == {"evaluationId": "eval-1", "status": "queued"}
    assert [request.method for request in requests] == ["GET", "PATCH"]


def test_pull_request_client_queries_and_approves_pipeline_approval() -> None:
    requests: list[httpx.Request] = []
    approval_id = "b2d2ab90-b959-4cc1-a63b-663965c445d2"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        params = dict(request.url.params.multi_items())
        assert params["api-version"] == "7.1"
        if request.method == "GET":
            assert request.url.path.endswith("/AdaptiveAssetAllocation/_apis/pipelines/approvals")
            assert params["approvalIds"] == approval_id
            assert params["state"] == "pending"
            assert params["$expand"] == "steps"
            return httpx.Response(200, json={"value": [{"id": approval_id, "status": "pending"}]})
        if request.method == "PATCH":
            assert request.url.path.endswith("/AdaptiveAssetAllocation/_apis/pipelines/approvals")
            assert json.loads(request.content.decode("utf-8")) == [
                {
                    "approvalId": approval_id,
                    "status": "approved",
                    "comment": "Approved from test.",
                }
            ]
            return httpx.Response(200, json={"value": [{"id": approval_id, "status": "approved"}]})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    client = AzureDevOpsPullRequestClient(
        AzureDevOpsPullRequestConfig(
            org_url="https://dev.azure.com/example",
            project="AdaptiveAssetAllocation",
            pat="token",
        ),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    approvals = client.list_pipeline_approvals(approval_ids=[approval_id], state="pending")
    approved = client.approve_pipeline_approval(approval_id=approval_id, comment="Approved from test.")

    assert approvals == [{"id": approval_id, "status": "pending"}]
    assert approved == {"value": [{"id": approval_id, "status": "approved"}]}
    assert [request.method for request in requests] == ["GET", "PATCH"]
