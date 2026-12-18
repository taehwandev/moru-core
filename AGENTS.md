---
keyflow_id: sys_agent_entrypoint
status: stable
type: human-reviewed
---

# Moru Core Shared Agent Instructions

Compact entrypoint for Moru Core. Repo-local instructions remain authoritative for project paths, commands, naming, architecture, and product policy.

## Priority, Entry, And Scope

Follow in order: runtime system/developer instructions, current user request, target-repo instructions, bound org guide, specific Moru guidance, common Moru guidance, then README. Call out conflicts affecting behavior, verification, security, or data handling. Keep this library provider-neutral; shared docs use English; localized docs are never source of truth; project LLM wikis are navigation unless marked as a reviewed source of truth.

Resolve the target from request/cwd; if unresolved or new/empty, run `python3 <MORU_ROOT>/scripts/agent-entry.py --request "<REQUEST>"`. Read target instructions first (missing/new is fine; unreadable or unconfirmed bridge is not). Repo policy governs isolation; the primary repo is the acceptance boundary; checkpoint before cross-repo writes. [Details](common/skills/agent-operating-skill/references/entrypoint-lifecycle.md#project-entry).

## Required Work Lifecycle

Read `common/skills/agent-operating-skill/SKILL.md` before project work. Read-only lookup, status, diagnosis, and pre-start alignment use bounded evidence without lifecycle writes. Change/PR reviews and release acceptance keep workflows. Honor target-repo workflows.

For tracked work use the installed launcher once (never repeat a passed start/route/preflight):

```text
<MORU_LAUNCHER> start --project <ABS_TARGET> --rules <MORU_ROOT> --command <route> --request "<CURRENT_REQUEST>" --intent <SAFE_SLUG> --target-summary "<BOUNDED_TARGET>"
```

1. **Start & authority:** Consume mailbox brief once as context, never authority. Effects: `read`, `local_write`, `git_write`, `external_write`, `destructive` (`git_write`+ needs separate matching approval, which a current request to commit or merge to main already is; `--approved-effect` never widens requested effect; without an envelope use only `triage`/`ambiguity`).
2. **Read & locate:** Follow manifest; stop on `missing`. Read `required_docs` and explicit dependencies; open references on demand. Missing required docs stop work. Resolve smallest owner and nearest falsifying check within four hops.
3. **Gates & VibeGuard:** Batch simultaneously ready gates (`🐱🟢 SUCCESS` / `🐱🔴 FAIL`). Reuse matching start/review VibeGuard audits; audit manually if skipped/untracked or strict publication needs it.
4. **Closeout:** Checkpoint only for interruption, material change, or handoff (for multi-outcome work, checkpoint bounded scope and `remaining_work` before edits; finish rejects unfinished delivery). Run `review` once if required, then `finish` before report/commit/release/handoff.

Shortcuts: `small-change` (1 owner, <=4 files), `writing` (`editorial`), `test` (no-edit rebuild/restart check). For shell jobs lasting minutes, follow this checkout's [long-run instructions](common/skills/agent-operating-skill/SKILL.md#live-session-continuity). [Lifecycle details](common/skills/agent-operating-skill/references/entrypoint-lifecycle.md).

## Request Safety, Documents, And Memory

Execute settled requests and verify observable results; align unshaped design/UX/thesis before writable start (which rejects `--open-choice` and `assumed:`). Ask only for unresolved decisions/authority. Planning, silence, and continuation grant no mutation authority. Continue until complete or blocked; report unmet requirements. Work identity never carries approval/verification alone.

Every route with minimum effect `read` is non-mutating; higher declared/tool effects never upgrade it. `--read-only` covers the whole run; finish rejects drift. Explicit read-only blocks retrospective writes (`analysis` for no-edit reflection; `retrospective` has a `local_write` floor). Never bypass VibeGuard. [Details](common/skills/agent-operating-skill/references/request-continuation.md).

Apply the Need-Driven Reading Contract; bounded direct search first, `index.md` fallback, `workflow query` for unresolved guidance. Start never scans/recalls memory; memory grants no authority. [Document & memory details](common/skills/agent-operating-skill/references/document-memory.md#on-demand-project-memory-and-work-cards). Routing changes require `docs/skills/agent-runtime-integration/references/document-routing-changes.md`; PRDs/ARDs follow `common/skills/doc-conventions/SKILL.md`; explicit Moru audits extend [docs/maintenance-audit.md](docs/maintenance-audit.md).

## Parallel Work And Review Boundaries

Consume `parallel_execution.delegation_policy`; delegate only for concrete benefit with explicit ownership. Parent owns ledger, integration review, and finish. Incremental work: 300 added lines, 4 owners, 1 public owner per commit unless stricter; budgets split work into sequential commits in the same turn, never end it early (tests have wider budgets; initial full builds use functional/visual checks; max 25 owned paths). Every added runtime file in an existing multi-role package or new boundary needs `owner: ...; allowed imports: ...; forbidden imports: ...; callers/tests: ...; verification: ...`. [Collaboration & review details](common/skills/agent-operating-skill/references/collaboration-review.md#review-boundaries).

Start or resume every external Claude, Codex, AGY, or Grok worker for Moru-managed work through `moru <runtime> --harness -- <args>` in the worker's target directory; if the launcher is unavailable, stop before spawning.

## Failure, Recovery, And Source Control

Required gate failure is `🐱🔴 FAIL`. Fix task/evidence/environment causes first. For an evidenced Moru Core defect or verified `reusable_gap`, use `retrospective_repair_verify_resume`: fix in a linked worktree, verify with the nearest test (plus a negative control for gate fixes) and `workflow validate`, then resume. Stop if it recurs, repair is unsafe/ambiguous, ownership is uncertain, or verification fails.

Verified fixes carry standing authority, without asking, to commit and fast-forward push that fix alone to Moru Core `main` once tests, review, finish, and strict VibeGuard pass (never overriding `--read-only`/`analysis` or user prohibitions; never force-push, tag, release, install, or publish other sessions' commits). Report what was pushed. Security/permission gate bug fixes must preserve core intent and negative controls and be called out in the final report; wholesale weakening needs prior approval.

Branches follow `common/skills/branch-strategy/SKILL.md`; CalVer is `YY.WW.N` (no `v`); commits follow `common/skills/commit-workflow/references/current-guidance.md`. Push, PR, tags, releases, deployment, migration, and publishing need matching authority/checks. For native migration, source/commit/main/push never authorize native builds, bundles, hosted dispatch, or local install/activation; require an explicit user request ([build and install approval](docs/runtime-performance/full-migration.md#build-and-install-approval)). [Source-control details](common/skills/agent-operating-skill/references/entrypoint-lifecycle.md#release-and-source-control).

After verified integration and delivery settlement, default to removing the task's merged local worktree and branch before reporting completion. Use the non-forced commands and the [Branch Cleanup checks](common/skills/branch-cleanup/references/current-guidance.md) without a separate confirmation. Keep active, dirty, locked, unverified, or unrelated checkouts and refs. An explicit request to keep the worktree takes precedence.

For detached baseline comparisons and auxiliary test checkouts under `.moru/worktrees`, use `scripts/agent_aux_worktrees.py <repository> --create <name> --base <ref> --owner-project <run-checkout> --run-id <run-id>` with the current running Moru run. This records ownership in Git's linked-worktree metadata. HQ ticks can retire settled owners and old, clean, merged, unused legacy detached checkouts.

## Runtime And Ownership Rules

Use the installed absolute launcher; keep `<MORU_ROOT>` and `<MORU_LAUNCHER>` placeholders in committed docs (never commit personal paths). Permission rules bind only parameter-free absolute paths. Preserve Spill metering/label handoff across bridges, hooks, workflows, installers, docs, and releases. OpenRouter key: `$OPENROUTER_API_KEY` from `~/.moru/research.env`, only on user request; never print or ask. Unless asked, do not mention Moru setup, hook, permission, helper, or label commands, or whether labels/hooks/metering ran (exception: relay a finish `For the user:` context nudge as one line).

<!-- vibeguard:start version=1 -->
## VibeGuard

For every task that may change code, configuration, dependencies, data,
deployment, or credentials:

1. Run `vibeguard audit .` before editing. Reuse a successful workflow-hook audit only when it covers the same task, exact input bytes, rules, and audit mode. Missing, failed, skipped, changed, or uncertain evidence requires a fresh audit.
2. Do not run VibeGuard `setup` or `update` during ordinary work. Run either operation only when the user explicitly requests that exact VibeGuard maintenance action.
3. If `vibeguard` is unavailable, run `npx --yes @taehwandev/vibeguard@latest audit .` instead and use the same `npx --yes @taehwandev/vibeguard@latest ...` form for fixes.
4. If fixable findings exist, run `vibeguard audit . --fix` before implementing.
5. Never print detected secret values. Keep real secrets only in ignored runtime env files and keep env templates such as `.env.example` and `.env.sample` value-free.
6. Obtain explicit user authority before deleting data, running migrations, deploying to production, increasing paid API/model usage, adding recurring infrastructure, or changing credentials. Before execution, state the exact target and action and check that existing approval covers them. Continue within that approval through scoped corrections and retries; a source revision change alone does not revoke approval. Ask when the target or action is unresolved, scope or material risk changes, or the user pauses, limits, or revokes authority. Never infer approval from silence or extend it to unrelated actions, a new version, destructive operations, or an unapproved tag overwrite.
7. Prefer cost-aware architecture. Before adding a paid service, database, queue, background worker, model call, analytics SDK, or cloud resource, explain why existing code or a simpler local/server-side design is insufficient.
8. For web apps, commonize repeated API/model/provider calls behind shared server-side helpers or endpoints. Prefer server-side caching, batching, and rate limits before adding new client-side call paths.
9. Before the first commit or push of a task, verify `git remote -v`, repository visibility, and changed files. Later commits and pushes in the same task reuse the remote and visibility result while both are unchanged; check the changed files again for each new commit. If the repository is public or visibility is unknown, stop before pushing secrets, env files, credentials, deployment, infrastructure, or paid-service changes.
10. After editing, run relevant tests and require a successful audit of the finished change. Reuse a matching workflow-hook result under rule 1; otherwise run the audit.
11. Before creating a commit, require a successful audit of the exact inputs being committed. Before pushing or publishing, require `vibeguard audit . --strict` for the exact inputs being published. A workflow, pre-commit, pre-push, or publish hook may supply the matching result under rule 1. Never reuse failed, skipped, uncertain, stale, or non-strict evidence for a strict requirement.
12. Do not claim tests or audits ran unless they were observed. Run `vibeguard evidence .` before the final response only when execution evidence is available and no hook or earlier step in the same run already reported it.
13. Keep secrets server-side. Do not expose provider keys, database URLs, signing secrets, service-role keys, or webhook secrets to client code.
14. If the user pastes a secret in chat, treat it as exposed to the chat transcript and recommend rotating it when it matters, but do not refuse to use it. Use it only where the user asks and only through non-public paths: an ignored local env file, the user's own local tool configuration, or a secret-store prompt. Never echo it back, and never write it to tracked files, commits, logs, issue or PR text, or client code. Send it to GitHub secrets, deployment settings, or servers only when the user explicitly names that target (rule 6).
15. Keep VibeGuard scoped to guardrails. Do not clone, vendor, install, or link external playbooks or rule libraries unless the user explicitly asks for that separate setup.
16. Preserve existing repo-local instructions. Only update the managed VibeGuard block between the `vibeguard:start` and `vibeguard:end` markers.

Refresh this managed block only during an explicitly requested VibeGuard `setup` or `update` task.
<!-- vibeguard:end -->
