#!/usr/bin/env bash
set -euo pipefail

repo_path="${REPO_PATH:-$(pwd)}"
repo_path="$(cd "${repo_path}" && pwd)"
image_tag="${IMAGE_TAG:?Set IMAGE_TAG to the image tag to build.}"
repo_context_name="${REPO_CONTEXT_NAME:-asset-allocation-control-plane}"
context_root="${BUILD_CONTEXT_ROOT:-}"
cleanup_context="false"

if [ -z "${context_root}" ]; then
  context_root="$(mktemp -d "${TMPDIR:-/tmp}/control-plane-docker-context.XXXXXX")"
  cleanup_context="true"
else
  rm -rf "${context_root}"
  mkdir -p "${context_root}"
fi

cleanup() {
  if [ "${cleanup_context}" = "true" ]; then
    rm -rf "${context_root}"
  fi
}
trap cleanup EXIT

context_repo="${context_root}/${repo_context_name}"
mkdir -p "$(dirname "${context_repo}")"
cp -a "${repo_path}" "${context_repo}"
rm -rf \
  "${context_repo}/.git" \
  "${context_repo}/.pytest_cache" \
  "${context_repo}/.tmp_pip" \
  "${context_repo}/artifacts" \
  "${context_repo}/build" \
  "${context_repo}/dist"

cat > "${context_root}/.dockerignore" <<'EOF'
asset-allocation-control-plane/.git
asset-allocation-control-plane/.pytest_cache
asset-allocation-control-plane/.tmp_pip
asset-allocation-control-plane/artifacts
asset-allocation-control-plane/build
asset-allocation-control-plane/dist
EOF

pip_config_path="${PIP_CONFIG_PATH:-}"
if [ -z "${pip_config_path}" ] && [ -n "${PIP_CONFIG_FILE:-}" ] && [ -f "${PIP_CONFIG_FILE}" ]; then
  pip_config_path="${PIP_CONFIG_FILE}"
fi

if [ -z "${pip_config_path}" ] && { [ -n "${PIP_INDEX_URL:-}" ] || [ -n "${PIP_EXTRA_INDEX_URL:-}" ]; }; then
  pip_config_path="${context_root}/pip.conf"
  {
    echo "[global]"
    if [ -n "${PIP_INDEX_URL:-}" ]; then
      echo "index-url = ${PIP_INDEX_URL}"
    fi
    if [ -n "${PIP_EXTRA_INDEX_URL:-}" ]; then
      echo "extra-index-url = ${PIP_EXTRA_INDEX_URL}"
    fi
  } > "${pip_config_path}"
fi

dockerfile="${context_repo}/Dockerfile.asset_allocation_api"
build_args=(
  --pull
  --file "${dockerfile}"
  --tag "${image_tag}"
)

if [ -z "${CONTRACTS_VERSION:-}" ] || [ -z "${RUNTIME_COMMON_VERSION:-}" ]; then
  # Derive shared package versions from the single repo source of truth when callers do not override them.
  eval "$(python "${repo_path}/scripts/repo/dependency_governance.py" emit-shared-versions --pyproject "${repo_path}/pyproject.toml")"
fi

contracts_version="${CONTRACTS_VERSION:-${contracts_version:-}}"
runtime_common_version="${RUNTIME_COMMON_VERSION:-${runtime_common_version:-}}"

: "${contracts_version:?Set CONTRACTS_VERSION or keep pyproject.toml readable for Docker builds.}"
: "${runtime_common_version:?Set RUNTIME_COMMON_VERSION or keep pyproject.toml readable for Docker builds.}"

if [ "${NO_CACHE:-false}" = "true" ]; then
  build_args+=(--no-cache)
fi

if [ -n "${OCI_SOURCE:-}" ]; then
  build_args+=(--label "org.opencontainers.image.source=${OCI_SOURCE}")
fi

if [ -n "${OCI_REVISION:-}" ]; then
  build_args+=(--label "org.opencontainers.image.revision=${OCI_REVISION}")
fi

build_args+=(--build-arg "CONTRACTS_VERSION=${contracts_version}")
build_args+=(--build-arg "RUNTIME_COMMON_VERSION=${runtime_common_version}")

if [ -n "${pip_config_path}" ] && [ -s "${pip_config_path}" ]; then
  build_args+=(--secret "id=pipconfig,src=${pip_config_path}")
fi

DOCKER_BUILDKIT="${DOCKER_BUILDKIT:-1}" docker build "${build_args[@]}" "${context_root}"
