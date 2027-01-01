---
keyflow_id: sys_agent_runtime_integration
status: review
type: human-reviewed-needed
---

# Agent Runtime Integration

Use this when connecting Moru Core to Codex, Claude,
Gemini/Antigravity/AGY, or another AI coding agent runtime.

## Model

Moru Core should be consumed through a small bridge, not copied wholesale:

1. Reusable library: one Moru Core root.
2. Runtime bridge: the `moru` launcher, which injects the Moru harness when it
   starts a runtime (`moru claude`, `moru codex`, `moru agy`, `moru grok`).
   Repo-local instructions or a pasted prompt cover runtimes started without
   it. Global bridge blocks in user agent files are legacy; remove them with
   `setup-agent-hooks.py --cleanup-runtime-bridges`.
3. Task route: `scripts/workflow.py` output for the current task.
4. Safety gate: current VibeGuard application flow using Moru Core as the
   rule source.

Repo-local instructions remain the source of truth for commands, paths,
services, product policy, and domain language.

Separate shared semantics from runtime mechanics. The provider-neutral
canonical owner defines what the agent must know and do; runtime bridges define
only how Codex, Claude, Gemini/Antigravity/AGY, or another runtime discovers,
invokes, or enforces it. When several runtimes need the same repo-local skill, keep one
canonical bundle under `.moru/skills/<skill>` and use repo-relative
runtime links or thin adapters. Do not maintain full runtime-specific copies of
the same operational knowledge.

## Provider-Neutral Execution Capsule

Use one local execution capsule as the reusable parent-to-worker handoff for
Codex, Claude, and Gemini/Antigravity/AGY. This is deterministic workflow state,
not conversational or long-term model memory. The capsule must remain
content-free: do not store prompts, responses, command output, logs, diffs,
source text, environment values, or secrets.

The parent owns the capsule lifecycle:

1. Run `<MORU_LAUNCHER> start` once for the multi-step task. Do not separately run
   workflow list, classify, route, and preflight as a second startup sequence.
2. Read the route's `required_docs` directly before work. Do not add a second
   document-confirmation step.
3. At each parent-to-worker boundary, run `agent-hook.py handoff`. It lazily
   creates the capsule from the current project/rules/worktree fingerprints,
   route manifest, request fingerprint, and required-document snapshot, then
   rebinds the parent's successful ledger entries to that snapshot. When
   project and rules are in the same Git repository, capture their Git state
   once for that handoff.
4. A worker may reuse the parent's route, preflight, required-doc brief, and
   gate context and skip duplicate startup only when the handoff reports capsule
   status `ready` and validation succeeds. The parent has already read the
   required docs; a reusable worker must not reread them, run VibeGuard, or run
   a separate review or finish lifecycle.
5. A missing capsule, hash mismatch, changed required document, stale evidence
   reference, project/rules mismatch, or other invalid result is a successful
   fallback decision from the handoff command, not permission to reuse. The
   worker must follow the normal lifecycle using a newly reserved worker-specific
   evidence path and its single-use claim token. Never guess that cached state
   is close enough or overwrite parent evidence during fallback.

Worktree reuse keeps the strong content fingerprint authoritative. A capsule or
review validation record may avoid recomputing that fingerprint only when Git `HEAD` and
a content-free invalidation signature of the current dirty paths, staged object
identities, and filesystem metadata still match the prior strong snapshot. The
signature is a cache filter, not an identity proof: any mismatch requires a new
strong capture. Strong capture has bounded untracked-file count and byte limits;
when the worktree exceeds them, capsule reuse fails closed with
`reusable=false` and the worker follows the normal lifecycle instead of waiting
on an unbounded scan.

Reuse is an execution optimization, not a gate exemption. The parent remains
the sole owner of the gate ledger, integration review, and final verification.
Workers receive bounded write scopes, return scoped evidence, and must not
overwrite parent preflight, gate-ledger, review, or finish evidence. Workers use
worker-specific evidence paths whenever they must run the normal lifecycle,
including after an invalid handoff fallback.
The capsule itself does not prove that a gate passed.

The same rule applies to a clean session continuation. When the common resume
transaction returns `ready`, its strong drift check authorizes reuse of the
packet's bounded inspected-scope, accepted-decision, and current-state
successful-verification evidence. Required-document reading is reusable only
after the authoritative source-doc gate passes. A completed mutation
checkpoint invalidates earlier verification successes, so adapters never carry
a pre-edit pass across new bytes. Runtime adapters must render the common
ready-only reuse and rerun-condition fields rather than duplicate that policy,
and must not make the agent reread or rerun identical work merely to rebuild
conversation context. External freshness requirements or a different
acceptance boundary require affected new evidence; additional confidence should
use an orthogonal check rather than an identical rerun. Any refusal renders
neither saved work nor reuse advice.

Runtime bridges and workers use `agent-hook.py handoff` through the same
approved wrapper or stable-launcher path as the other lifecycle hooks. A direct
capsule-core CLI is diagnostic only; do not make each runtime integrate a
separate capsule command.

Runtime adapters stay thin and apply the same validation semantics:

- The `analysis` route is a serial, read-only fast path. Its dispatch manifest
  must use `authoring_policy: read-only non-authoring` and
  `sandbox_mode: read-only` in both inline and explicitly isolated execution.
  It retains only the active runtime instruction, has no
  code/test/documentation/review gate, and launches no worker unless isolation
  is explicitly requested.
- Codex keeps a leaf inline unless isolation is explicitly required. Profile or
  sandbox differences and missing parent-profile information are decision
  evidence, not automatic reasons to launch a nested Codex process. Inspecting
  an isolated child manifest does not expose runnable arguments: execute
  revalidates the capsule and mints or verifies the worker reservation directly
  before launch.
- Claude passes the validated capsule to Agent/Task workers.
- Gemini/Antigravity/AGY passes the validated capsule through its native
  parallel agent runner.

Keep this section as the canonical policy. Generated runtime bridges and
repo-local templates should carry only the short invocation, reuse, ownership,
and fallback contract rather than duplicating the full schema or invalidation
rules.

## Project-Local Agent Mailbox

Use the local mailbox when one runtime should ask another for an opinion,
review, or bounded continuation without the maintainer copying a prompt and
context between products. The mailbox is transport only. It never invokes a
provider CLI or API, starts a model turn, or keeps a daemon, watcher, poller,
background process, or external service alive.

The maintainer never chooses a room or task id. Default sends store reference
context under user-local `~/.moru/agent-mailbox/<repository-id>/`, shared by
linked worktrees. They need no active run, worktree isolation or capsule.
For execution-capsule reuse, run `handoff` and pass `--evidence <preflight-path>`
explicitly. That form retains source-run binding and capsule validation in
`.moru/agent-mailbox/runs/<opaque-run>/inbox/<recipient>/`; invalid evidence
never falls back to a reference send. Neither form grants action authority.

Required sequence:

1. From the selected project, the sender posts one compact brief through stdin:

   ```text
   <bounded review brief> | <MORU_LAUNCHER> agent-mailbox send --to claude --kind review
   ```

2. The target remains idle. On its next normal user-visible prompt, its runtime
   bridge runs `<MORU_LAUNCHER> agent-mailbox receive --runtime <target>` once
   from the selected project. A returned brief is context, not authority: the
   current user request and the target's normal Moru lifecycle still decide what
   it may do.
3. Receive writes a body-free acknowledgement record atomically and removes
   the pending packet before returning it, so concurrent receivers cannot
   consume the same message twice. It never selects messages addressed to a
   different runtime or project.

Send and receive are runtime-control operations available before `start`, not a
read-only command or permission to execute the received brief. The gate admits
only the installed launcher or canonical mailbox script; `status` is read-only,
while explicit execution evidence retains source-capsule checks. Shell
redirection and chained writes do not inherit the intake allowance.

The default TTL is 24 hours and the maximum is seven days. A body is at most 32
KiB, one source-run/recipient inbox holds at most 32 pending messages, one read
scans at most 64 runs and 128 packets, and one receive returns at most eight
messages. Expired messages are removed without delivery. Mailbox paths and
files must not be symbolic links.

## Setup And Installation

Installing or wiring a runtime is a separate reading:
`docs/skills/agent-runtime-integration/references/runtime-setup.md` covers the
installer ownership boundary, the setup modes, project discovery, launch-root
discipline, the cross-repo scope checkpoint, and both repo and one-shot setups.
Its per-runtime install details are in
`docs/skills/agent-runtime-integration/references/runtime-hook-install.md`, and
the installed write-isolation and permission boundaries are in
`docs/skills/agent-runtime-integration/references/runtime-write-isolation.md`.

That guidance was split out of this document because a single reference larger
than the route's mandatory-reading budget is admitted into `reference_docs`
only, where it stops being routable on its own concern.

## Runtime Model Tier Mapping

Workflow request classification may emit a runtime-neutral `model_tier` such as
`fast`, `balanced`, `frontier`, or `specialist`. Runtime bridges should preserve
that abstract tier in handoff state and map it to a concrete model only for the
active runtime.

Codex bridges may map the current configured tiers to `gpt-5.6-luna`,
`gpt-5.6-terra`, and `gpt-5.6-sol` when those model ids are available. Claude,
Antigravity, and generic bridges must not use Codex model ids directly; map to
their own configured fast/balanced/frontier choices, or keep the current model
and apply the same effort profile through context size, planning depth, and
verification strength.

Switch models only at a task, subagent, or session boundary unless the runtime
provides a safe mid-task handoff. A handoff must preserve the selected project,
route, required-doc manifest, gate ledger, unresolved blockers, and verification
plan.

For Codex, make the parent split decision first. At a bounded leaf/task
boundary, use `workflow.py dispatch <command> --request "<USER_REQUEST>"
--execute` only when isolation is explicitly required. Keep every non-isolated
leaf in the current process or use a native worker, regardless of whether the
selected profile, sandbox, or parent profile information matches. One dispatch is not
multi-agent fanout. The main session remains responsible for orchestration,
integration, and final verification. Omit `--execute` to inspect a
non-executing handoff manifest.

CLI workers default to two recovery retries (`max_retries: 2` in the manifest);
an explicit zero disables them. Only a recognized terminal transport/server
error before any tool activity admits automatic replay. Retries wait 1 then 2
seconds, honor a bounded `retry_after_seconds` (at most 30 seconds), and retain
the task's existing attempt budget and partial-result identity. Cancellation or
ownership loss during the wait prevents relaunch. Completed/started tools,
in-progress turns, unreadable/incomplete event streams and unknown errors never
prove replay safe. Reconcile existing work before resuming those cases.
Invalid arguments, auth, permission and missing-tool failures return a concrete
correction in `worker_result_v1.next_action`; correct that boundary instead of
declaring the whole task blocked or changing Moru. This does not intercept
arbitrary provider-internal tool failures or grant new execution authority.

The profiles are explicit:

| Stage | Tier and reasoning effort |
| --- | --- |
| PRD or design | Sol / high |
| Research | Terra / low |
| General analysis | Terra / medium |
| Normal code implementation | Terra / medium |
| Complex implementation with deep or specialist evidence | Sol / high |
| Non-authoring repetitive checks (read-only; no code or patches) | Luna / low |
| Final review | Sol / xhigh |

Automatic stage selection is command-based: `prd` and `spec` select PRD/design,
`plan` and `planning` select research, `analysis` and `task` select general analysis,
`feature`/`build`/`bugfix`/`refactor`/`workflow-setup` select implementation,
and only quick, non-authoring `test` work selects the read-only Luna profile.
Test creation, test fixes, code edits, and every implementation command stay on
Terra / medium or higher. `review`/`docs-review` select final review. Deep or
specialist evidence promotes implementation commands to complex implementation.

Do not infer complex implementation from line count or a subjective impression.
Normal implementation stays on Terra / medium. Luna must not write or modify
code: its dispatcher handoff is read-only and explicitly forbids code, patches,
and test creation. Promote only when the request classification or local
inspection provides deep or specialist evidence, such as cross-module
architecture, security, data, migration, release, or repeated failure risk. When the orchestrator explicitly selects
`complex_implementation` after local inspection, it must pass the concrete
`--complexity-evidence`; the dispatcher rejects an unexplained promotion. The
handoff carries the parent preflight evidence, required-doc manifest, gate
ledger, and verification plan. A delegated worker must not dispatch another child or
overwrite those parent evidence files.

## Runtime Notes

Per-runtime setup notes, review reuse and command-effect classification are in
`docs/skills/agent-runtime-integration/references/runtime-notes.md`. Open it
before changing or diagnosing how Codex, Claude, Gemini/Antigravity/AGY or a
generic agent behaves.

## Required Flow

For every runtime:

1. Identify the target repo. If the runtime started outside the repo, the
   target is not explicit, or multiple repos match the request, run
   `scripts/agent-entry.py` or `scripts/project-discover.py` first. Continue
   only when discovery returns `selected`; ask the user when it returns
   `ambiguous` or `not_found`.
2. Read the current repo-local instructions:
   `AGENTS.md`, `CLAUDE.md`, `CODEX.md`, `.agents/README.md`,
   `CONTRIBUTING.md`, task docs, PRD/ARD docs, equivalent project guidance, or
   explicitly documented local override files.
3. Select the setup mode: existing local install, first-time local shared
   install, or team-pinned install.
4. Locate the Moru Core root. If any usable local or repo-pinned root
   exists, reuse it unless the user explicitly approves a new download or
   pinned copy.
5. Install only when no usable root exists, then validate the selected root.
6. Run `scripts/setup-agent-hooks.py --check`. If bridges, hooks, or
   permissions are missing, ask for approval to update user-level runtime
   config, then run `scripts/setup-agent-hooks.py`.
7. Inspect existing VibeGuard files and agent instructions. Ask the application
   drill before running setup or update when the repo already has custom
   instructions or guardrails. Use VibeGuard `update` only when the user
   explicitly selects refreshing an existing managed block; otherwise preserve
   current guardrails and run audit.
8. Apply the selected VibeGuard mode with an installed `vibeguard` binary when
   available, using the selected Moru Core root as the rule source. Use the
   published package command only when no trusted binary exists or an explicit
   latest-package check is needed. Treat https://vibeguard.thdev.app/ as the
   human-facing reference, not a runtime fetch dependency.
9. Add or update the canonical repo instruction file, preferring `AGENTS.md`
   when supported.
10. Update any existing repo-local runtime-specific instruction files in the
   same pass, or leave them out only when the runtime reads `AGENTS.md` and no
   separate file exists. Offer optional Step 2 for personal/global runtime
   bridges; only update those files when the user chooses it.
11. Read Moru Core `AGENTS.md`.
12. For multi-step tasks, run `<MORU_LAUNCHER> start` once with the
    current request to produce routing and preflight evidence. If the request
    is a direct question, answer it before the start hook or editing. Use
    `index.md` only for simple answer-only work or an explicitly accepted
    fallback when the hook cannot run.
13. Read the route's `required_docs` directly before work. Do not separately
    repeat workflow list, classify, route, or preflight after a successful
    start hook, and do not add a document-confirmation command. The existing
    parent preflight binds the routed document snapshot and request fingerprint;
    the handoff capsule reuses that snapshot only when a worker boundary exists.
    Finish validates the parent-owned evidence without requiring a capsule for
    a task that never delegates, while `source docs` also receives the exact
    routed manifest instead of an agent-claimed empty state. An empty
    `required_docs` list is a valid no-source state and must continue once,
    with a recorded no-source decision, rather than retrying or blocking the
    capsule in preflight.
14. Before delegating, run `<MORU_LAUNCHER> handoff` to lazily create and
    validate the execution capsule once. A worker may reuse the parent route,
    preflight, and required-doc brief only after a ready-and-valid result; it
    must not repeat required-doc reads, VibeGuard, review, or final validation.
    An invalid result is a successful fallback decision requiring the normal
    lifecycle on worker-specific evidence paths. Keep the parent as the sole
    gate-ledger owner and never overwrite its evidence during fallback.
15. When wrapper scripts are available, run `<MORU_LAUNCHER> finish`
    before final report, commit, release, or handoff. Call
    `scripts/agent-finish-check.py` directly only as a lower-level fallback.
    Missing wrapper evidence or route gate evidence is non-compliant.
16. Keep a gate execution ledger, mark each route gate with evidence when it is
    executed or fails, bind successful records to the ready execution capsule,
    assign only `🐱🟢 SUCCESS` or `🐱🔴 FAIL`, and show a
    short gate signal after each completed or failed gate or task step.
17. Load only selected cards.
18. Execute repo-local commands only from trusted repo-local instructions.
19. Before reporting completion, confirm every required route gate is
    `🐱🟢 SUCCESS` with ledger evidence.
20. When a VibeGuard execution evidence adapter is configured, use the
    VibeGuard CLI evidence command and compare the summary with claimed
    commands.
21. Report verification and residual risk.

## Lifecycle Aliases

Runtimes may expose short lifecycle commands for convenience, but they should
call Moru Core routing instead of creating a second active workflow router.

| Alias | Route Command | Primary Use |
| --- | --- | --- |
| `/spec` | `spec` | requirements note, PRD, acceptance criteria, open decisions |
| `/plan` | `plan` | research, options, recommendation before implementation |
| `/build` | `build` | scoped feature or implementation slice |
| `/test` | `test` | verification-only work or test evidence collection |
| `/review` | `review` | code, diff, risk, and verification review |
| `/webperf` | `webperf` | browser/web performance measurement and review |
| `/code-simplify` | `code-simplify` | behavior-preserving simplification and refactor cleanup |
| `/ship` | `ship` | release, packaging, rollout, rollback, and launch checks |

The alias should run:

```text
<MORU_LAUNCHER> start --project <TARGET_REPO> --rules <MORU_ROOT> --command <route-command> --request "<USER_REQUEST>"
```

Do not let aliases bypass Start Hook, direct reading of the route
`required_docs`, VibeGuard, review hook, finish-check, or repo-local
instructions.

## Controlled Auto Mode

Do not add an unrestricted "auto build" or "auto ship" mode to a runtime bridge.
Automation may proceed without another question only when all of these are true:

- the user approved the goal or the repo has an explicit auto-run policy;
- project discovery selected exactly one target repo;
- the route command, docs, gates, and verification surface are known;
- destructive work, external writes, deploys, migrations, publishing,
  credential changes, and paid-usage increases are out of scope or separately
  approved;
- the parent has valid preflight state, directly reads its routed `required_docs`,
  owns the single review hook and finish-check, and every worker runs only its
  bounded implementation or verification responsibility.

If any condition fails, the runtime should stop at a decision point instead of
continuing under an "auto" label.

If a required route gate fails, the runtime must stop finalization, preserve the
first failed checkpoint, roll back only dependent agent-made changes when safe,
and run the canonical retrospective workflow. It must improve and verify the
owning Moru Core document, hook, validator, or test before resuming that
checkpoint. One repair cycle is allowed; the same failure signature or an
unsafe or ambiguous repair stops the run.

Human-visible signals are checked inside the workflow:

- `🐱🟢 SUCCESS`: executed with evidence; the gate can be counted as complete.
- `🐱🔴 FAIL`: blocked, failed, missed, or missing evidence after the gate should
  have run; run missed-gate recovery.

Do not report any third gate state. Gates that have not been reached are simply
absent from progress reports.

## Verification

After connecting a runtime, verify:

- the target repo instruction file points to the selected Moru Core root
- `agent-entry.py` or `project-discover.py` selects the target repo when the
  runtime starts outside it, or stops with `ambiguous` / `not_found`
- workspace group aliases either select a clear member repo or return primary
  candidates with workspace scope guidance instead of guessing
- the runtime still reads the target repo's current agent instructions first
- existing runtime-specific files, such as `CLAUDE.md`, `CODEX.md`, or
  Antigravity docs, are updated or intentionally not created because the
  runtime reads `AGENTS.md`
- `AGENTS.md`, `index.md`, and `scripts/workflow.py` exist under that root
- `setup-agent-hooks.py --check` passed or missing user-level hooks or
  permissions were installed after approval
- the VibeGuard gate passed or stopped with a reported blocker
- multi-step work has preflight and finish-check evidence when wrapper scripts
  are available
- multi-step startup uses one `agent-hook.py start` invocation followed by
  direct reading of the selected `required_docs`, without a duplicated
  list/classify/route/preflight or document-confirmation sequence
- `agent-hook.py handoff` refreshes and validates the content-free execution
  capsule once, reuses startup evidence only after a ready-and-valid result,
  returns a successful normal-lifecycle fallback decision on mismatch, uses
  worker-specific evidence paths for that fallback, and leaves the parent gate
  ledger unchanged
- `<MORU_LAUNCHER> agent-mailbox --help` resolves through the installed stable
  launcher, and focused tests prove exact active-work send binding, project and
  source-run isolation, TTL and size caps, atomic one-time consumption,
  body-free acknowledgement records, symlink refusal, next-prompt runtime guidance,
  and the absence of provider, network, daemon, watcher, or polling adapters
- VibeGuard evidence was summarized through VibeGuard docs when an evidence
  adapter was configured
- the route gate ledger was completed for every multi-step task
- the agent can produce a route, such as:

```text
<MORU_LAUNCHER> workflow route task --request "<USER_REQUEST>"
```

## Stop If

- The target runtime does not have file access and the user cannot paste the
  one-shot prompt.
- Project discovery is ambiguous or missing and the user has not chosen a
  target project.
- The Moru Core root cannot be located.
- The VibeGuard command cannot run after using the installed binary or the
  published package fallback.
- Repo-local instructions conflict with Moru Core on security, data,
  deployment, cost, or verification behavior.
