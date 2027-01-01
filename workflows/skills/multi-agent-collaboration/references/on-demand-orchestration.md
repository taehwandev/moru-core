---
keyflow_id: sys_on_demand_orchestration
status: stable
type: ai-generated
---

# On-Demand Orchestration

Use when choosing whether exploration, implementation, challenge, or closeout
needs a separate agent. One lead owns requirements, decisions, integration, and
the final report. Keep work completable with the currently available runtime.

## Roles And Reasons

For a consequential design or owner decision needing competing opinions, use
`agent_sub_run.py discuss --for <inbox-id> --question "..." --runtime codex --runtime claude`.
The helper runs independent answers, peer reviews and a single synthesis in
sequence, with two or three distinct standard runtimes and at most seven
read-only sub runs. It retains the result under `.moru/hq/discussions/`.
Use the synthesis for the lead's final report. Inspect failed or interrupted
records before retrying; the request ID prevents duplicate dispatch.

A persona defines its purpose, trigger, allowed scope, output, and stop condition.
The lead may perform every role in the same session. A role name grants no tools
or authority and is never assigned permanently to one provider or model.

| Role | Trigger | Allowed scope and output | Stop condition |
| --- | --- | --- | --- |
| Explorer | A source, behavior, or current fact blocks a named decision | Read bounded sources; return the answer, exact evidence, and remaining uncertainty | Enough evidence answers the question or a concrete access limit is established |
| Builder | Scope and acceptance checks are clear | Change only owned paths; return changed paths, checks, and blockers | The bounded result is verified or a new decision returns to the lead |
| Challenger | A consequential assumption needs a counterexample | Inspect requirements and the exact change; return reproducible failure conditions and impact; no edits | The named risk is assessed with evidence or remains explicitly unresolved |
| Closer | Work is ready for a completion claim | Compare the original request, final result, and valid evidence; return gaps and residual uncertainty; no publication | Every requirement has evidence or an explicit unmet outcome |

Combine challenge and closeout for small changes. Separate challenge only when
the risk or decision benefits from another perspective. Existing explorer,
worker, and reviewer roles can perform these jobs; no new agent installation
is needed merely to name a persona.

## Choose Execution

1. Use same-session role changes for bounded exploration and ordinary closeout.
2. Use a native worker when isolating substantial search output or running
   independent work improves the result enough to cover startup, context,
   token, waiting, and integration cost. Parallel work retains the contract and
   ownership rules in [the collaboration reference](current-guidance.md).
   A Moru app session that owns an HQ project delegates through Moru Control;
   `claude`, `codex`, and `agy` sub runs execute tracked in the background by
   default (recording `conversationId`, progress, and full answer; pass
   `--terminal` only when the owner explicitly asked to watch the run in
   the requesting Task). Continue approvals and follow-ups in the same
   session with `followup --run <RUN_ID> --brief-file -`.
   A run that ended as `decision_needed` is answered with `followup` or closed
   with `stop`; either ends it as `stopped`, after which `retire` applies.
   A run is unverified on any one of closeout `not_finished`/`unverified`,
   `coreFinish.verified` false, or a `finishStatus` other than `completed`.
   `retire` keeps its checkout while the request is open, and only a later
   verified `finished` run of the chain resolves it. A request that orders an
   install closes as done only with an observed live check
   (`[live-check:runtime]`).
   A chain holds at most 20 runs; past that, start a fresh sub run.
   A run that HQ itself started may also start, follow up and discuss with
   `agy` and `grok` (both run with every tool auto-approved) and may pass
   `--allow-raw-agents`; the owner approved this on 2026-12-19. Read the requests the HQ secretary handed over
   with `python3 <MORU_ROOT>/scripts/agent_sub_run.py inbox`. The lead
   directs and does not do the work itself: hand each part to a sub run with
   `start --for <id> --runtime <claude|codex|agy> --brief-file -
   [--isolation worktree|readonly|shared]` (default `worktree`; Moru Control
   creates it; use the runtime the operator names) or to another open session
   with `hand --for <id> --session <session id> --brief-file -` (that session
   reports back with `report --for <id>`). Wait for all parts with one
   `wait --for <id>` instead of polling each run. If a sub run stays in the
   queue, use `status --req-id <REQ_ID>` to see the reason. Madang confirmation
   waits and receipt write failures report `stalled` immediately. An unanswered
   request stays `queued` until the dispatcher heartbeat is overdue. If no heartbeat
   is available, use the request age instead. `MORU_HQ_SUB_RUN_STALL_MINUTES`
   sets this threshold (default 3 minutes). Slot and quota waits stay `pending` with their
   admission reason. The running project leader can use `unstick --req-id <REQ_ID>` for a stalled background request.
   Recovery takes the shared start claim, applies normal admission, and returns the tracked run ID once accepted.
   A sub run refused a command
   waits as `permission_needed` until the CEO answers in the CEO Room, then goes
   on by itself. Use `status --run-id` and `stop --run-id` as needed, check the results,
   bring a finished worktree run's changes into the project uncommitted with
   `land --run-id <id>` (it removes that run's worktree), or commit a
   `git_write`-approved run with `land --run-id <id> --commit`, and close each request with `inbox-done --id <id>
   --summary <text>` (or `--summary-file`). A request closes as done only after
   a sub run for it, a reported `hand`, or `--handed-to <session id>`; otherwise pass `--direct
   "<reason>"`, which the CEO Room shows. Add `--state failed` when it could not
   be done. Keep the
   ids for the slice; when a worker reports a shared-contract contradiction,
   stop the other writers whose slices depend on that contract before
   answering, then restart them with the refreshed brief. Without the app, use
   the runtime's own worker.

   To stop a local process by PID, use
   `python3 <MORU_ROOT>/scripts/agent_sub_run.py --project <PROJECT> kill --pid <PID> [<PID> ...] [--signal TERM|KILL]`.
   The command defaults to TERM. It checks each process for the leader's session
   or one of its sub-run sessions, including detached jobs, eligible group members
   and descendants. The leader runtime, Moru Control and the dispatcher are protected.
3. Use another runtime only for a needed review perspective or confirmed tool
   access, through an available execution and result-return path. Another
   product does not by itself prove a different model or independent evidence.
4. Start with at most two helpers. Add a third only for a distinct benefit.
   Do not launch helpers merely because a phase, role, or provider exists.
5. Keep helpers one-shot and bounded: reuse one valid `handoff` capsule across
   same-wave workers, stay within `<= 4` handoffs per run, close helper threads
   once their slice returns, and avoid persistent message/wait polling loops or
   unrequested external runtime consultations inside multi-slice goal runs.

The brief names the question or risk, the decision its answer may change,
owned/read-only and forbidden scope, relevant evidence, acceptance checks,
expected output, and stop condition. Pass the necessary instructions and
required-doc takeaways through the existing valid handoff; keep raw search
results and logs in the worker context. With a valid handoff brief, workers do
not re-read `AGENTS.md`, `SKILL.md`, `preflight.json`, or `required_docs`. For
CLI helper invocations (`moru codex --harness -- exec -o <result> ... > <log> 2>&1`,
redirected `moru claude --harness -- -p ...`, or `<MORU_LAUNCHER> worker start`),
spool intermediate `stdout`/`stderr` to run-local files and return
only the bounded `worker_result_v1` summary (`<= 4096` bytes, preserving
`blockers` and spilling long details to a local artifact). The lead integrates
bounded findings.

## Multi-Perspective Deliberation

Use when helpers are asked for ideas, framings, or judgments rather than one
verifiable answer. The goal is a map of distinct options, not the most
confident voice's conclusion.

1. **Blind first round.** Give every helper the same neutral brief: confirmed
   facts, available evidence with its limits, constraints, and open questions.
   Leave out the lead's draft, other helpers' output, and any role or wording
   that presupposes a conclusion. The lead records its own position before
   reading theirs.
2. **Ask for divergence.** Request a premise challenge and two or three
   directions that differ in framing or mental model, not variants of one idea.
   Each direction states its audience, evidence status (present, partial,
   missing and which check would supply it), misuse risk, and the strongest
   argument against it.
3. **Anonymous cross round.** Give each helper the other directions without
   names. Ask it to steelman the strongest opposing direction, say what it
   would adopt or reject and on what evidence, and name the disagreement that
   remains. Do not ask helpers to converge.
4. **Weigh evidence, not force.** Do not rank directions by confidence,
   length, repetition, or how many helpers echoed them. Keep a direction backed
   by one helper when its evidence holds; drop a popular one when its evidence
   does not. Note where a helper only restated the brief.
5. **Report an option map.** Shared ground, real disagreements with the
   evidence or decision that would settle each, and the choices left to the
   user. Give a single recommendation only when asked, labeled as the lead's
   view and separate from the map.

Helpers from the same model family, or shown the same draft, are not
independent; say so when reporting. Stop when the options and the remaining
disagreements are mapped.

## Existing Access And Failures

Check a provider only when its help is needed; do not inventory every product
at startup. Never assume installation, authentication, subscription, quota,
tools, or permission. Unknown access remains unknown. Classify an observed
failure as unavailable tool, authentication, quota, permission/policy, or
transient execution/network failure; do not infer a missing subscription from
a generic failure or a sandbox-restricted credential lookup.

An established unavailable state stops equivalent calls during that task until
the condition changes. Retry a transient read once only after the prior call
has ended and the failure is understood; retain pending handles without
duplicate launches. Continue with available tools and same-session work when
they can satisfy acceptance. Never install, log in, upgrade, enable billing,
switch to paid APIs, or create recurring calls automatically.

For an authorized AGY read-only review, use the existing ACP client instead of
an ad hoc fixed `--print-timeout` wrapper:

```text
python3 <MORU_ROOT>/scripts/agent_review_acp.py --project <TARGET_REPO> --prompt-file <RUN_DIR>/review-input.txt --output <RUN_DIR>/review-result.json --executable <EXISTING_ACP_BINARY>
```

Select the existing real ACP executable, never a wrapper that injects permission
bypasses. Supply a bounded source question and retain the default model/effort.
The client requires advertised plan mode, denies tools and preserves only final
response text. Current-session processing chunks renew the 120-second idle
timer; metadata and foreign-session traffic do not. A separate 900-second total
limit bounds a genuinely long turn. Activity is liveness evidence, not approval.
Startup transport failure gets one retry before any prompt is submitted; after
ambiguous submission retain the session and observe it, never launch a duplicate.
The output record is atomically persisted before submission, bound to the project
and prompt digest, bound to the resolved runtime path and executable SHA-256,
and protected by a process-scoped lock. Runtime changes (including an older
unbound record) require inspection, never automatic migration or resubmission.
Reusing that output
observes its recorded session or returns its completed result; it never submits
another prompt. Replayed history alone is not a completion receipt. A changed
request needs a distinct output record. No prompt or reasoning text is journaled.
Timeouts cancel only the owned turn and distinguish confirmed cancellation from
an unknown outcome. Inspect the result and continue independently authorized work
using available evidence when this review is optional; a required review still
needs actual findings or an explicit user waiver. Do not raise model budgets,
change settings, or repeat equivalent model calls automatically.

For scripted builds with several headless writers, follow
`common/skills/agent-operating-skill/references/collaboration-review.md`
`### Long-Running Multi-Runtime Builds`.

## Closeout And Verification

Reuse checks only while their covered inputs and freshness remain valid. Add
the missing behavior evidence appropriate to the change, such as reproduction,
tests, measurements, or actual UI verification. Keep same-session self-review,
a separately executed review, and direct execution evidence distinct.

Unavailable optional review does not block an otherwise evidenced result. A
required independent review or acceptance check remains unmet until satisfied;
self-review cannot waive it. Report that limit and the unresolved requirement.
Preserve the route's required gates, authority, and publication boundaries.

For initial evaluation, note useful findings and rework avoided when observable.
Use time or usage only when already available; no extra telemetry or model
calls are needed to measure the policy.

For changes to orchestration behavior, grade normalized traces against the shared
offline cases and real local artifacts when that boundary needs verification:

```text
python3 <MORU_ROOT>/scripts/agent_behavior_eval.py --cases <MORU_ROOT>/tests/fixtures/agent-behavior-cases.json --traces <RUN_DIR>/behavior-traces.json --artifact-root <ARTIFACT_ROOT>
```

The grader checks event order, duplicate submissions, forbidden actions, terminal
state, provider/case coverage and declared artifact contents. It runs no model or
trace-supplied command. Artifacts live under
`<ARTIFACT_ROOT>/<provider>/<case_id>/<relative_path>` so cases cannot borrow
another provider's result. Observation-only recovery stays `needs_inspection`
until a completion receipt is available. Synthetic traces test the grading contract; they are not
live Codex, Claude or AGY performance scores. This adds no unconditional gate:
reuse relevant checks and select this evaluation for an affected behavior seam.

ACP records now retain ordered content-free events alongside their existing result.
`prompt_submitted` counts the durable submission boundary before a possibly
partial write; it does not prove provider acceptance. Finished status describes
the observed protocol outcome, not approval of review findings. An explicit
native candidate can export those observations without a new provider turn:

```text
python3 <MORU_ROOT>/scripts/agent_behavior_trace.py --review-record <RUN_DIR>/review-result.json --provider agy --case-id <CASE_ID> --native-executable <NATIVE_CANDIDATE>
```

The Rust normalizer preserves event order and duplicate submissions, rejects
unknown/content-bearing fields and requires one final receipt at the end.
Provider labels describe the supplied execution context, not proof of a live
multi-provider benchmark. Missing/older records, repeated final receipts and
unavailable native candidates fail closed; no Python normalization, synthetic
trace, model retry, build, installation or activation is performed automatically.
Worker completion requires both zero exit and a bounded, valid normalized
`worker_result_v1` packet with no blockers. Missing, malformed, blocked or
`needs_inspection` packets fail without replay; their result and next action stay
available. An `ok` verdict also requires successful recorded checks. `findings`
can complete only an explicit review/analysis dispatch and remains a findings
verdict for its consumer. The Rust pure validator and Python compatibility path
have matching contract tests. `MORU_WORKER_COMPLETION_NATIVE` selects an explicit
candidate; an unavailable/rejecting candidate fails closed without fallback.

Each real child runs under an ephemeral guardian. The dispatch process alone
retains the lifeline write end; EOF after its death, cancellation or supersession
stops the guardian's owned process group, escalating for descendants that ignore
SIGTERM. Neither the worker nor its descendants inherit the lifeline. A late zero
exit cannot complete a cancelled or newer attempt. This covers macOS/POSIX process
groups, not descendants deliberately escaping them or the guardian itself being
killed.

Before execution, a locked content-free receipt is atomically written and fsynced.
The child waits for a go-pipe until the guardian persists its running receipt.
The receipt stores only run/task/attempt, opaque execution identity, state and exit
code; commands and environment travel only through an anonymous pipe. The stable
dispatch output slot fences duplicate enqueueing under a new scheduler task.
Admission precedes clearing old output. Same-attempt, successful, uncertain,
interrupted, foreign and malformed receipts require inspection instead of replay.
Only the same task's next attempt after a known nonzero exit may use the existing
replay-safe retry policy. Guardian failure leaves an uncertain receipt; recovery
never signals a stored PID. No daemon, service, installation or provider call is
added.
