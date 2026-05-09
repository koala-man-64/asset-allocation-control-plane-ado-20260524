#!/usr/bin/env bash
set -euo pipefail

repo_path="${REPO_PATH:-$(pwd)}"
repo_path="$(cd "${repo_path}" && pwd)"
cd "${repo_path}"

echo "Running Python lint gate"
python scripts/automation/run_quality_gate.py lint-python

echo "Running fast API and workflow gate"
python scripts/automation/run_quality_gate.py test-fast-api

echo "Running Azure DevOps migration gates"
python -m pytest \
  tests/test_azure_devops_finalize_cutover.py \
  tests/test_azure_pipelines_control_plane.py \
  tests/test_azure_provisioning_scripts.py \
  -q

echo "Running startup smoke"
python - <<'PY'
from api.service.app import create_app

app = create_app()
assert app.openapi()
print("control-plane startup smoke passed")
PY

echo "Running packaging smoke"
python -m pip install build
python -m pip install -e . --no-deps
rm -rf build dist
python -m build --wheel --sdist
python - <<'PY'
from pathlib import Path
from zipfile import ZipFile

wheel_path = next(Path("dist").glob("*.whl"))
legacy_entries = {
    "alpaca/price_cache.py",
    "alpaca/reconciler.py",
    "alpaca/state.py",
    "alpaca/execution/__init__.py",
    "alpaca/execution/execution_service.py",
    "alpaca/execution/order_factory.py",
    "alpaca/execution/rebalance_planner.py",
}
with ZipFile(wheel_path) as wheel:
    names = set(wheel.namelist())
leaking = sorted(legacy_entries & names)
if leaking:
    raise SystemExit(f"legacy Alpaca runtime modules leaked into wheel: {leaking}")
print(f"packaging smoke passed: {wheel_path.name}")
PY

echo "Running contract artifact gate"
python scripts/automation/run_quality_gate.py contract-artifacts
