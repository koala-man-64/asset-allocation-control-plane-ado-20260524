#!/usr/bin/env bash
set -euo pipefail

repo_path="${REPO_PATH:-$(pwd)}"
repo_path="$(cd "${repo_path}" && pwd)"
export CONTROL_PLANE_REPO_PATH="${repo_path}"
install_dev_lockfile="${INSTALL_DEV_LOCKFILE:-false}"
run_pip_check="${RUN_PIP_CHECK:-false}"
shared_deps_file="${repo_path}/shared-python-deps.txt"

python -m pip install --upgrade pip
python -m pip install -r "${repo_path}/requirements.lock.txt"

if [ "${install_dev_lockfile}" = "true" ] && [ -f "${repo_path}/requirements-dev.lock.txt" ]; then
  python -m pip install -r "${repo_path}/requirements-dev.lock.txt"
fi

python - <<'PY' > "${shared_deps_file}"
import os
import re
import tomllib
from pathlib import Path

DEPENDENCY_NAME_RE = re.compile(r"^([A-Za-z0-9_.-]+)")
FIRST_PARTY_SHARED_PREFIX = "asset-allocation-"


def normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def dependency_name(dependency: str) -> str:
    match = DEPENDENCY_NAME_RE.match(dependency.strip())
    if not match:
        raise SystemExit(f"Unable to parse dependency name from pyproject entry: {dependency}")
    return normalize_name(match.group(1))


repo_path = Path(os.environ["CONTROL_PLANE_REPO_PATH"])
pyproject = tomllib.loads((repo_path / "pyproject.toml").read_text(encoding="utf-8"))

for dependency in pyproject["project"]["dependencies"]:
    name = dependency_name(dependency)
    if name.startswith(FIRST_PARTY_SHARED_PREFIX):
        print(dependency)
PY

if [ -s "${shared_deps_file}" ]; then
  python "${repo_path}/scripts/repo/dependency_governance.py" \
    check-shared-compat \
    --requirements "${shared_deps_file}" \
    --pyproject "${repo_path}/pyproject.toml" \
    --allow-newer-contracts
  python -m pip install --force-reinstall --no-cache-dir --no-deps -r "${shared_deps_file}"
fi

python -m pip install -e "${repo_path}" --no-deps

if [ "${run_pip_check}" = "true" ]; then
  python "${repo_path}/scripts/repo/dependency_governance.py" \
    pip-check \
    --pyproject "${repo_path}/pyproject.toml"
fi
