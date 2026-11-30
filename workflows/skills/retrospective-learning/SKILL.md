---
name: retrospective-learning
description: "Retrospective Learning Workflow: Use at task closeout or after failure recovery to evaluate reusable skill lessons vs. local repairs without unverified rule drift."
keyflow_id: sys_workflows_retrospective_learning_md_skill
status: stable
type: ai-generated
metadata:
  internal: true
---

# Retrospective Learning Workflow

Use when the active workflow requires a closeout check, when a required hook or gate failed,
when the user explicitly reports that a previously completed result was wrong
and asks to correct that same result, or when completed work exposed a reusable
gap in a skill the agent actually used. This bundle is the single owner of the
failure-repair and skill-learning automation boundary.

## Read

- For an ordinary successful no-gap check, this entrypoint is sufficient.
- `references/current-guidance.md` when the two-flow decision boundary is unclear.
- `references/failure-repair.md` only after a required hook or gate fails.
- `references/skill-feedback.md` after
  successful work reveals a reusable skill gap, when authoring the
  observation-time draft, or during a bounded skill-maintenance task.
- Related `SKILL.md` entrypoints named by the reference before loading their detailed references.

## Process

1. Classify the event as blocking failure repair or successful-task closeout.
   A user-confirmed wrong completion is blocking failure repair even when the
   earlier lifecycle recorded success; do not wait for recurrence or treat the
   correction as ordinary successful-task feedback.
2. Open only the matching focused reference.
3. Correct ordinary task, invocation, missing-evidence and environment failures
   at their actual owner. Only an evidenced framework defect requires a durable
   Moru Core repair and structural receipt; keep that repair inside one cycle.
   Select the active Moru Core root as the canonical repair owner. An
   upstream or reference Moru Core checkout is not a repair target unless
   the user explicitly starts a runtime migration task.
4. After task verification and review, but before finish, inspect the skills
   actually loaded and applied and complete the required `retrospective check`.
   On successful work too, compare the agreed requirements and clarifying
   discussion, ticket/plan, execution, verification and delivered result. Use
   existing references and retained decisions, not a transcript/history scan.
   Explain the earliest divergence and why later steps missed it, or why the
   chain held. Include user intervention and recovered detours; eventual success
   does not erase them. Distinguish legitimate requirement evolution from
   mishandled uncertainty, lost agreement, execution drift and weak verification.
   Judge the full context, never a word, phrase, turn count or retry count.
   Keep this short; no new investigation is needed to find a lesson.
   Load the detailed maintenance flow only for an evidenced reusable gap that
   remains after the authorized fix. Do not reopen an already corrected issue
   or force a skill edit merely because code changed.
5. Record the exact fields `skills_checked`, `outcome`, and `observation`.
   New routes declare `retrospective_contract: causal_v1` and also require
   `alignment_evidence`, `causal_assessment`, and `learning_decision` on this
   same gate. Reference the agreed baseline, applicable Q&A/ticket/plan and
   result/check evidence, including authorized revisions and user interventions
   (or their absence). Explain correction versus requirement evolution against
   that baseline; mark uncertainty rather than silently choosing evolution.
   Say when an artifact is absent or evidence is unknown. Explain the cause and
   detection gap, then cite the actual repair target and observed check result
   or justify no change. Resolve cited references against retained/current
   evidence; a named future repair is not a verified repair. An authorized
   follow-up may track non-blocking work, never an unmet acceptance condition.
   An unresolved acceptance condition blocks task
   completion; a filled field alone does not prove that the result is correct.
   The validator checks completeness, not the truth of the agent's judgment.
   New routes also bind `project_memory_contract: decision_v1`. On this same
   gate record `memory_decision: stored|not_needed` and `memory_reason`.
   For a verified reusable project fact, capture/replace it in the existing
   project-memory store before recording this gate, or reuse a current record,
   and supply `memory_record: <id>:<digest>`. Gate and finish read it back;
   future capture promises do not pass. Use `not_needed` with the observed
   reason and no record when canonical guidance already covers it or no
   reusable fact exists. Never force a lesson or infer its truth from keywords.
   Keep capture within current write authority, and discuss recalled advice's
   application or omission in `causal_assessment`. No new gate or history store
   is needed. Finish verifies persistence without writing or promoting advice.
   Active/resumed runs keep the contract frozen in their own manifest, including
   the old three-field contract of unversioned runs. Updating runtime code
   never silently upgrades, reclassifies or backfills those historical records.
   Every named skill must resolve to a canonical Moru Core bundle or an
   allowlisted project-local bundle; normalize hyphens to underscores when
   binding it to the feedback record.
   `outcome` must be `no_reusable_gap`, `reusable_gap`, or `no_skill_used`.
   `observation` must be `not_needed` or `recorded`. Pair
   `no_reusable_gap` and `no_skill_used` with `not_needed`. For a reusable gap,
   record the bound observation before continuing; same-closeout maintenance
   cannot start from a deferred observation. A reusable gap may produce at most
   one content-free observation tied to an actually used skill.
   At least one named skill must be one this run actually loaded: a bundle in
   the route's `required_docs`, or `retrospective_learning`, which the closeout
   check uses. Name as many further skills as
   the retrospective genuinely covered; only a list with no loaded skill in it
   at all is refused, and the refusal names what the run did load.
6. For a reusable gap, write the proposal through `skill-draft` (or pass
   `--draft-proposal` / `--draft-proposal-file` directly to `skill-feedback` to
   auto-stage in one call) while this run still holds the context. When a gap is
   provably confounded by an evidenced external/transient cause (network,
   timeout, environment) or passing rerun, record `no_reusable_gap` with
   `efficiency: unmeasured` rather than encoding noise into skill prose; this
   never waives a failed gate checkpoint.
7. Keep observation, drafting, curation, review, staging, and canonical
   maintenance as distinct records, and complete them automatically in the same
   closeout when `reusable_gap` is recorded. In an active writable worktree,
   canonical skill and rule updates carry standing `local_write` self-evolution
   authority (never overriding `--read-only`/`analysis`, protected-checkout
   isolation, or explicit user prohibitions; publishing the verified fix to
   Moru Core `main` follows AGENTS.md Failure And Recovery): do not pause to ask the user for
   permission to edit a canonical skill. The agent authors the canonical skill
   change, and `skill-maintenance` verifies the changed target and re-seals the
   active review attestation before finish when no other file drifted.
8. Read the `Skill learning backlog` line that start and finish print whenever
   anything waits. It counts what earlier runs left in the review queue and in
   staging, and ages the oldest from when it was queued. It is a report, not a
   gate: unrelated historical items still never block the current run, so
   draining the queue is a task to schedule, not an obstacle to clear.

## Do Not

- Do not look for legacy flat compatibility paths; load this skill bundle as the canonical context-loading target.
- Do not load broad references for unrelated work just because this skill was nearby in the route.
- Do not let an agent report successful closeout while the current reusable gap
  is still waiting for curation, review, or verified maintenance.
- Do not skip the retrospective check merely because no reusable gap is
  expected. New runs require an explicit assessment even for clean success;
  missing evidence never means `no_reusable_gap`. Reuse the existing gate and
  batch ready records, rather than adding a separate report or approval cycle.
- Do not force a skill edit for every correction. Repair the owner that caused
  the mismatch: requirement/decision capture, ticket/plan, execution, check, or
  completion judgment. Use skill maintenance only for an evidenced reusable
  rule gap; existing guidance covering an execution lapse needs no duplicate.
- Do not route a user-confirmed wrong completion as an ordinary follow-up,
  optional improvement, or successful-task observation.
- Do not treat prose keywords as truth, recurrence, or promotion evidence.
- Do not let an observation hook, draft recorder, curator, or reviewer bypass the
  maintenance verifier when changing a canonical skill.
- Do not collapse the authority boundaries, even though the same closeout must
  complete them for a reusable gap.
- Do not treat an authored draft as proof of verification; the changed canonical
  target still needs the maintenance receipt.
- Do not put proposal prose into an observation, review-queue, staged, or
  completed record; those keep `safe_slugs_and_opaque_ids_only`.
- Do not enforce a precondition in a hook that cannot yet be satisfied. When two
  hooks each need the other's output, name one owning hook and check it once, at
  the later one. The observation-exists check is owned by finish, not by gate
  recording, because the order records the gate first and emits the observation
  second; enforcing it at gate time closed the loop and made every reusable gap
  unrecordable.

## Verification

- If route wiring changes, confirm the route loads this `SKILL.md` entrypoint.
- If detailed guidance changes, validate links and frontmatter for all three references.
- If failure-repair ownership or output changes, prove the executable recovery
  policy selects the active canonical rules root and not a reference checkout.
- If routing changes, prove tracked work retains `retrospective check`, its
  structured evidence is validated, and every skill-learning hook remains
  optional.
- Prove a reusable-gap observation queues same-closeout follow-up and blocks
  finish until `no_change`, `applied`, or `rejected` is recorded.
- Prove unrelated historical review-queue items never block the current run,
  and that start and finish still report how many wait and how old the oldest
  is, so a queue nothing drains cannot stay invisible.
- Prove a user-confirmed wrong completion enters blocking failure repair while
  an optional improvement or unrelated follow-up does not.
- Prove correction routing requires an explicit completed-result anchor, keeps
  `triage`, `ambiguity`, and read-only `analysis` available for diagnosis, and
  still refuses work routes that would bypass repair.
- Prove a `skills checked` list naming no skill the route required, and not
  `retrospective_learning`, is refused, and that one loaded name is enough so a
  wider retrospective is never punished for the extra names.
- Prove `observation: recorded` is refused until the current occurrence has a
  matching stored observation for one checked skill, and that this refusal lives
  in finish so the documented gate-then-observation order stays reachable.
- Prove every cross-hook precondition names its owning hook and is reachable by
  recording the full ordered sequence, so a later contract change cannot leave a
  check enforced where it cannot be satisfied.
- Prove new observations reject legacy signal slugs while the curator preserves
  historical records, applies only the versioned exact compatibility table, and
  reports every unmapped legacy record without fuzzy merging.
- Prove same-closeout staged maintenance is the only path that can write
  canonical skill files, subject to its verification and approval policy.
- Prove a recorded draft leaves the observation record content-free, that the
  draft store is capped and rejects unusable content, that staging binds the
  reviewed proposal by digest, and that staging requires a usable draft.
- Prove project-local maintenance is restricted to
  `.agents/shared/llm-skills/<skill>/**` and
  `.agents/local/skills/<skill>/**`, with a real bundle `SKILL.md` and matching
  promotion target.
