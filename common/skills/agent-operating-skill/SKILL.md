---
name: agent-operating-skill
description: "Core operating contract: need-driven reading, ownership, and verification."
keyflow_id: sys_common_agent_operating_skill_md_skill
status: stable
type: ai-generated
---

# Agent Operating Skill

## Need-Driven Reading Contract

1. Keep outcome, target and authority; no unrequested redesign. Read instructions,
   required_docs (in full, not a range) and safety/check dependencies. Resolve
   isolation/branch before the first edit, not at commit/PR; reuse a bound worktree.
2. Start unresolved in-scope decisions at the owner/nearest test and adjacent
   sections/pages sharing the same thesis or state flow. Expand for
   missing/conflicting evidence, applicable rules or failures. Empty searches
   need a new lead.
3. Optional reads/tools must answer a decision. Reuse unchanged reads and
   compaction takeaways; read only new/changed/lost guidance. Deduplicate paths.
   Links, spare budget, catalogs, tools, platform names and graph neighbors
   select nothing alone. Stop at the answering entrypoint; report excess
   selection, never waive it.
4. Judge readiness from epistemic state, never prompt keywords: execute settled
   work directly (including coupled in-scope consistency fixes, and Draft-First
   human prose on `writing`/`editorial`, started by you even if the route
   says `triage`); when bounded inspection leaves outcome shape, UX flow or incompatible prose genre open—or requires unapproved
   sibling-page expansion—align pre-`start` with findings, a concrete sketch or
   2–3-line sample, full scope and focused questions. Change only the authorized
   outcome; incidental findings grant no cleanup authority. "All"/"to the end"
   covers same-feature siblings and remaining items: do them unasked. Verified Moru Core
   defect fixes may commit and push to `main` unasked (AGENTS.md Failure And
   Recovery). Unchanged pointers need no edit.
5. Stop after the full outcome/checks, not a done subset; extra checks need evidence.

## Live Session Continuity

On follow-up, keep the objective, authority and valid evidence. Answer status
briefly and continue. A completed task stays completed unless reopened by the
user or new evidence. Reuse passed checks while their relevant inputs and
acceptance criteria still match and gate contracts permit.
Recheck only the affected part on change, staleness, gaps or request. Use automatic
checkpoints for routine progress and resume state for interruption, changed
scope or handoff. Continue independent work while waiting.
Wait on the existing handle only when its result is needed.

For multi-minute shell jobs, launch from the project root with
`python3 <MORU_ROOT>/scripts/agent_shell_run.py start --name NAME -- COMMAND`
(Moru Core: this checkout). Immediately send the user the status command
`python3 <MORU_ROOT>/scripts/agent-os-status.py --long-runs` and explain the status
receipt records completion/failure. Moru desktop owns its notifications; standalone
shell runs never send system notifications. Do not poll. Suggest a new chat for unrelated work.

Before reporting, reconcile the full user-requested scope against results.
Continue any authorized, independent work that remains despite a passed hook,
finished subset, question or pending decision. Distinguish unchecked work from
verified blockers. Report partials. Retain authority unless changed or revoked;
do not narrow the original scope to the last approved subset.

With native support, map multiple outcomes to stable IDs, owners, observing
gates and artifacts in optional `work.requirements`. Keep IDs across action
continuations; advance revisions on change. See
`docs/runtime-performance/native-completion-evidence.md`.
Coverage checks mapped files/gates, not omitted requirements or semantic truth.
Judge outcomes against actual observing results; coverage grants no authority.

The prompt hook delivers this per session/revision without granting authority.

## Proportionate Execution

Match route to effect, owner and risk. Publication needs external-write authority,
safety checks and readback. Skip unrelated builds/tests. Use workspace tools
(`read_file`, `write_file`, `edit_file`, `run_command`) within repo evidence,
authority, safety refusals and stop conditions.

Prepare repo records before review/finish. Keep later IDs, URLs and times in
operational evidence unless tracking is required. Receipts alone never justify
repeating hooks. Never create journals, diffs, tests, worktree moves or tasks
to feed a gate. Report manifest conflicts.

Parallel slices: one worktree and `start` each; when merged, remove it and
`git branch -d`.

## Execution Round Trips

Batch independent reads and ready gates. Launch a new CLI worker in its checkout
via `moru <runtime> --harness -- …`. Report blockers and sequence dependent actions.

Settled installs/procedures may use a same-model `low` native worker per
`references/runtime-collaboration.md` when worth coordinating; keep short commands
inline. Hooks own admission, checks and fields. Agents own scope, evidence and
next action. Never duplicate checks or read validators.

## Read

- `references/current-guidance.md` for unresolved hook rejection, goal reuse,
  isolation, adapter contracts, read sizing or latency claims.
