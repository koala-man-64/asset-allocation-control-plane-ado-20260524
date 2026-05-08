# Local Docker Gitea Policy

This policy overrides any default GitHub behavior for repository, pull request, CI, release, package, workflow, and remote operations.

- Treat the local Docker Gitea instance as authoritative.
- Web UI: `http://localhost:3000`
- API base: `http://localhost:3000/api/v1`
- Git SSH base: `ssh://git@localhost:2222`
- Default user: `koala-man-64`
- Default owner/org: `asset-allocation`
- Logical repositories:
  - `asset-allocation-contracts`
  - `asset-allocation-control-plane`
  - `asset-allocation-jobs`
  - `asset-allocation-runtime-common`
  - `asset-allocation-ui`

## Required Behavior

- Use `origin` as the local Gitea remote.
- Treat any `github` remote as legacy rollback/read-only unless the user explicitly asks for GitHub.
- Do not use GitHub connectors, GitHub APIs, hosted GitHub URLs, or `gh` CLI commands for repo, pull request, issue, workflow, release, package, or settings operations in this project.
- Do not fall back to GitHub if local Gitea is unavailable. Stop and report the Gitea connectivity or authentication blocker.
- Create and inspect pull requests through Gitea URLs such as `http://localhost:3000/asset-allocation/<repo>/pulls/<id>`.
- Use the local Gitea API for automation under `http://localhost:3000/api/v1`.
- Use SSH for Git operations with:
  `GIT_SSH_COMMAND=ssh -i "C:\Users\rdpro\.ssh\gitea_azure_ed25519" -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new`
- Do not print credentials, tokens, passwords, or values loaded from `C:\Users\rdpro\Projects\my-gitea\infra\local\.env`.

## CI And Packages

- Interpret CI workflow work as local Gitea Actions executed by the trusted local `act_runner`.
- Workflow files may still live under `.github/workflows` because Gitea Actions uses that path; that path name does not authorize GitHub runtime usage.
- Recreate or validate secrets and variables in Gitea, not GitHub.
- Use local package feeds when package operations are in scope:
  - npm: `http://localhost:3000/api/packages/asset-allocation/npm/`
  - PyPI: `http://localhost:3000/api/packages/asset-allocation/pypi`

## GitHub Exception

GitHub is allowed only when the user explicitly asks for GitHub, GitHub metadata migration, legacy rollback verification, or comparison against the preserved `github` remote. Even then, prefer read-only operations unless the user authorizes a write.
