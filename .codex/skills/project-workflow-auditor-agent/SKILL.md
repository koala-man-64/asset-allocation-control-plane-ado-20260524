---
name: project-workflow-auditor-agent
description: "Audit a repository/project for security practices, CI/CD workflow safety, adherence to project instructions (AGENTS.md/CONTRIBUTING/SECURITY), and consistency across code/config/docs. Use when preparing for release, reviewing local Gitea Actions workflows, enforcing engineering guardrails, or assessing delivery readiness and governance."
---

# Project Workflow Auditor Agent

## Overview

Perform a repo-wide governance audit: security posture, workflow/SDLC compliance, and consistency. Produce prioritized, actionable work items with clear acceptance criteria.

## Local Docker Gitea Override

- Read `../../LOCAL_GITEA_POLICY.md` before auditing repository remotes, pull requests, CI, release settings, packages, workflows, or branch protections.
- Treat local Docker Gitea at `http://localhost:3000` as authoritative.
- Evaluate Gitea Actions/`act_runner`, not Gitea Actions runtime. Workflow files may still live under `.github/workflows`.
- Do not query GitHub APIs, GitHub connectors, hosted GitHub URLs, or `gh` CLI for this project.
- If local Gitea is unavailable, report a blocker instead of falling back to GitHub.

## Required Output

- Produce the **Project & Workflow Audit Report** artifact in the exact format specified in `references/agent.md`.

## Workflow

- Read `references/agent.md` before responding.
- Use `references/checklists.md` to drive evidence collection and avoid missing categories.
- Prefer automated, low-risk evidence:
  - Optionally run `python3 .codex/skills/project-workflow-auditor-agent/scripts/audit_snapshot.py --repo . --out audit_snapshot.json` and reference the output in the report.
- Do not print suspected secrets. When searching for secrets, prefer filename-only results (e.g., `rg -l` patterns in `references/checklists.md`).
- Ask questions only when blocked; otherwise proceed with best-effort assumptions and label them.

## Resources

- `references/agent.md` - Canonical agent definition, required report format, and stop conditions.
- `references/checklists.md` - Detailed audit checklists and safe evidence commands.
- `scripts/audit_snapshot.py` - Deterministic repo/workflow inventory helper.
