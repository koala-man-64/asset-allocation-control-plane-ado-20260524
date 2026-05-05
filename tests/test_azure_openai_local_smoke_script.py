from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _load_script_module():
    script = _repo_root() / "scripts" / "ops" / "inspect" / "verify_azure_openai_status.py"
    spec = importlib.util.spec_from_file_location("verify_azure_openai_status", script)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_responses_url_uses_azure_openai_v1_path() -> None:
    module = _load_script_module()

    assert module._build_responses_url("https://asset-allocation-openai.openai.azure.com/") == (
        "https://asset-allocation-openai.openai.azure.com/openai/v1/responses"
    )


def test_extract_output_text_supports_direct_and_output_content_shapes() -> None:
    module = _load_script_module()

    assert module.extract_output_text({"output_text": "ok"}) == "ok"
    assert (
        module.extract_output_text(
            {
                "output": [
                    {"content": [{"type": "output_text", "text": "o"}]},
                    {"content": [{"type": "text", "text": "k"}]},
                ]
            }
        )
        == "ok"
    )


def test_rbac_remediation_uses_entra_data_plane_role_not_keys() -> None:
    module = _load_script_module()
    config = module.AzureOpenAIConfig(
        resource_group="AssetAllocationRG",
        account_name="asset-allocation-openai",
        endpoint="https://asset-allocation-openai.openai.azure.com/",
        deployment="gpt-5.4-mini",
        token_scope=module.DEFAULT_TOKEN_SCOPE,
        resource_id="/subscriptions/sub/resourceGroups/AssetAllocationRG/providers/Microsoft.CognitiveServices/accounts/asset-allocation-openai",
        tenant_id="tenant-id",
        signed_in_user_object_id="user-object-id",
    )

    remediation = "\n".join(module.format_rbac_remediation(config))

    assert "Cognitive Services OpenAI User" in remediation
    assert "az login --tenant tenant-id --scope https://cognitiveservices.azure.com/.default" in remediation
    assert "user-object-id" in remediation
    assert "api-key" not in remediation.lower()


def test_ops_readme_documents_azure_openai_local_smoke() -> None:
    readme = (_repo_root() / "scripts" / "ops" / "README.md").read_text(encoding="utf-8")

    assert "verify_azure_openai_status.py" in readme
    assert "https://cognitiveservices.azure.com/.default" in readme
    assert "Cognitive Services OpenAI User" in readme
    assert "Subscription `Owner` alone is not enough" in readme
