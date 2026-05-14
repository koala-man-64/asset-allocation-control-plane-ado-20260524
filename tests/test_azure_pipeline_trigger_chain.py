from __future__ import annotations

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
MAIN_PIPELINE_TRIGGER = "      trigger:\n        branches:\n          include:\n            - main"


def read(path: str) -> str:
    return (REPO_ROOT / path).read_text(encoding="utf-8")


def pipeline_resource_block(text: str, alias: str) -> str:
    marker = f"    - pipeline: {alias}\n"
    start = text.index(marker)
    next_resource = text.find("\n    - pipeline:", start + len(marker))
    next_section = text.find("\npool:", start + len(marker))
    if next_section == -1:
        next_section = text.find("\nstages:", start + len(marker))
    candidates = [idx for idx in (next_resource, next_section) if idx != -1]
    end = min(candidates) if candidates else len(text)
    return text[start:end]


def test_release_is_triggered_by_control_plane_ci_only() -> None:
    release = read("azure-pipelines/release.yml")

    assert "\ntrigger: none\npr: none\n" in release
    assert release.count(MAIN_PIPELINE_TRIGGER) == 1
    assert "source: asset-allocation-control-plane-ci" in pipeline_resource_block(release, "controlPlaneCi")
    assert MAIN_PIPELINE_TRIGGER in pipeline_resource_block(release, "controlPlaneCi")


def test_deploy_is_triggered_by_control_plane_release_only() -> None:
    deploy = read("azure-pipelines/deploy-prod.yml")

    assert "\ntrigger: none\npr: none\n" in deploy
    assert deploy.count(MAIN_PIPELINE_TRIGGER) == 1
    assert "source: asset-allocation-control-plane-release" in pipeline_resource_block(deploy, "controlPlaneRelease")
    assert MAIN_PIPELINE_TRIGGER in pipeline_resource_block(deploy, "controlPlaneRelease")


def test_shared_package_prerequisite_stages_precede_dependent_workflows() -> None:
    workflows = {
        "azure-pipelines/ci.yml": "Validate",
        "azure-pipelines/security.yml": "Security",
        "azure-pipelines/release.yml": "Release",
    }

    for path, dependent_stage in workflows.items():
        text = read(path)
        assert "- stage: ContractsPrerequisite" in text
        assert "- stage: RuntimeCommonPrerequisite" in text
        assert f"- stage: {dependent_stage}" in text
        assert "dependsOn: ContractsPrerequisite" in text
        assert "dependsOn: RuntimeCommonPrerequisite" in text
        assert "asset-allocation-contracts" in text
        assert "asset-allocation-runtime-common" in text
        assert text.index("- stage: ContractsPrerequisite") < text.index("- stage: RuntimeCommonPrerequisite")
        assert text.index("- stage: RuntimeCommonPrerequisite") < text.index(f"- stage: {dependent_stage}")


def test_deploy_prerequisite_stages_validate_release_manifest_before_prod_environment() -> None:
    deploy = read("azure-pipelines/deploy-prod.yml")

    assert "- stage: ContractsPrerequisite" in deploy
    assert "- stage: RuntimeCommonPrerequisite" in deploy
    assert "- stage: DeployProd" in deploy
    assert "version_matrix.contracts" in deploy
    assert "version_matrix.runtime_common" in deploy
    assert deploy.index("- stage: ContractsPrerequisite") < deploy.index("- stage: RuntimeCommonPrerequisite")
    assert deploy.index("- stage: RuntimeCommonPrerequisite") < deploy.index("- stage: DeployProd")
    assert deploy.index("- stage: DeployProd") < deploy.index("environment: prod-control-plane")
