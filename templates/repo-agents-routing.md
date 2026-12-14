---
keyflow_id: sys_850baab06765
status: stable
type: ai-generated
---

# Repo Agent Routing Template

Add this block to repo-local `AGENTS.md` (point `CLAUDE.md`, `CODEX.md`, `.agents/README.md`, or AGY adapters back to `AGENTS.md` rather than duplicating it).

```text
Shared Moru Core library:
<MORU_ROOT>/AGENTS.md
<MORU_ROOT>/index.md
<MORU_ROOT>/scripts/agent-entry.py
<MORU_ROOT>/scripts/project-discover.py
<MORU_LAUNCHER>

Repo-local instructions win for product paths, commands, and policy. When starting outside the target repo or on an ambiguous alias, run `agent-entry.py` or `project-discover.py` (consulting `~/.moru/projects.json` workspace groups) before editing; an explicitly named new-project path may be created on `not_found`. Prefer launching the runtime from inside the selected primary repo (`cd <TARGET_REPO> && moru codex`; pass `-- --add-dir <MORU_ROOT>` only when needed). Before writing to a secondary repo, record a workspace scope checkpoint (`workspace scope checkpoint=<evidence>`). Do not copy shared Moru Core skills into repo-local files; do not read `index.md` after successful routing.

Read-only lookup, explanation, status, and checks of a supplied diagnosis use bounded direct evidence without start, fingerprint, mailbox, checkpoint, gate, review, or finish calls (applicable project instructions still apply; checking a diagnosis is not a diff review). Explicit change/PR reviews and release acceptance retain their review workflow; a no-edit review delegated by another runtime's lead stays read-only. Enter the writable lifecycle before any authorized edit. When updating an installed routing block, replace its older blanket multi-step requirements and preserve product-specific contracts, safety rules and metering integration.

VibeGuard is required before code, doc, config, dependency, data, deployment, or credential changes. In tracked runs, read `VibeGuard overall` from start/review hooks instead of repeating the audit; run manually only if skipped, untracked, or `--strict` before push/publish. Do not run VibeGuard `setup`/`update` blindly on repos with existing guardrails.

For tracked work, run `<MORU_LAUNCHER> start` once with `--request "<USER_REQUEST>"`, read the route's `required_docs` directly (graph neighbors stay `reference_docs` unless promoted), and follow its command manifest. Answer direct questions first (for new app/feature questions, cover PRD -> ARD -> implementation). Keep gate evidence current (`🐱🟢 SUCCESS` / `🐱🔴 FAIL` only; `🐱🔴 FAIL` triggers one missed-gate repair-verify cycle). After the scoped diff is ready, run `<MORU_LAUNCHER> review` and `<MORU_LAUNCHER> finish` before final report, commit, release, or handoff (pass `--allow-vibeguard-review <reason>` if `Needs review`). Resolve `<MORU_ROOT>` to an absolute path in commands; never commit personal paths (`${MORU_HOME}` or `.agents/moru-core` in committed docs).

Parallel work: consume `parallel_execution.delegation_policy`; delegate automatically for >=2 disjoint slices with a stable contract, integration owner, and focused verification. Run `<MORU_LAUNCHER> handoff` at each parent-to-worker boundary; parent owns the gate ledger and workers use worker-specific evidence paths. Use Codex `dispatch --execute` only when isolation is explicitly required; matching or unavailable parent profile information stays in-process or uses a native worker.

Scope & choices: attribute user-visible choices with `--decision-source request:<quote>|conversation:<quote>|repo:<path[:line]>`; never auto-fill `assumed` (`--open-choice`) choices—align first with findings, a 2-3 line sample, and Grill-Me questions (`grill_me: true` requires Grill-Me evidence). Default versioning: weekly CalVer — package/app version and Git release tag `YY.WW.N`, no `v` prefix (never default new projects to `0.1.0` unless the repo declares SemVer). Documentation enforcement is owned centrally by Moru Core finish-check; Do not duplicate or restate its rules here—source of truth: `<MORU_ROOT>/workflows/skills/documentation-update/SKILL.md`.
```

For one-shot prompting without editing repo instructions, use `templates/use-moru-prompt.md`.
Use `<MORU_LAUNCHER> workflow` (or `<MORU_ROOT>/index.md` as fallback) to select optional skills on demand; do not copy the catalog into repo-local instructions.
