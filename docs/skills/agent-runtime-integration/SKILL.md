---
name: agent-runtime-integration
description: "Agent Runtime Integration: Use this when connecting Moru Core to Codex, Claude, Gemini/Antigravity/AGY, or another AI coding agent runtime."
keyflow_id: sys_docs_agent_runtime_integration_md_skill
status: review
type: ai-generated
metadata:
  internal: true
---

# Agent Runtime Integration

Use when routed to `docs/skills/agent-runtime-integration/SKILL.md` or when work needs this Moru Core guidance area.

## Read

- `references/current-guidance.md` for the execution contract a wired runtime follows.
- `references/runtime-notes.md` for per-runtime behaviour, review reuse across
  shared-library updates, and command effects and user authority.
- `references/runtime-setup.md` for installing or wiring a runtime into a repository.
- `references/runtime-hook-install.md` for what runtime setup installs per runtime:
  hooks, agent roles, permission profile, launcher, mailbox, status lines, and bridge blocks.
- `references/runtime-write-isolation.md` for the installed PreToolUse enforcement,
  run evidence binding, worktree write isolation, and Git/Bash permission boundaries.
- `references/organization-guides.md` when a company or team shares rules across
  several target repositories.
- Related `SKILL.md` entrypoints named by the reference before loading their detailed references.

## Process

1. Read this entrypoint first to confirm this guidance area applies.
2. Open `references/current-guidance.md` only when the task actually touches this area,
   and `references/runtime-setup.md` when it installs or wires a runtime; open
   `references/runtime-hook-install.md` or `references/runtime-write-isolation.md`
   only when the task touches those installed surfaces. Open
   `references/runtime-notes.md` only for one runtime's behaviour, review reuse or
   command classification.
3. Follow the reference's decision rules, stop conditions, and verification requirements before editing, reviewing, or reporting completion.

## Do Not

- Do not look for legacy flat compatibility paths; load this skill bundle as the canonical context-loading target.
- Do not load broad references for unrelated work just because this skill was nearby in the route.

## Verification

- If route wiring changes, confirm the route loads this `SKILL.md` entrypoint.
- If detailed guidance changes, validate links and frontmatter for
  `references/current-guidance.md`, `references/runtime-notes.md`,
  `references/runtime-setup.md`,
  `references/runtime-hook-install.md`, `references/runtime-write-isolation.md`,
  and `references/organization-guides.md`.

## Required-document drift recovery

- If finish reports that a required document changed during the run, stop before
  final reporting and record a documentation-success receipt for each affected
  route-relative document.
- The receipt must include `decision=updated`,
  `artifact_receipt_version=1`, `baseline_sha256`, `final_sha256`, and
  `final_size_bytes`; then run the prescribed repair verification and resume
  from the first failed checkpoint.
- Do not bypass the required-document snapshot or treat a successful code
  review as sufficient evidence for finish while the receipt is missing.
