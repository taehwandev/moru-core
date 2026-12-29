---
keyflow_id: sys_native_runtime_migration_inventory
status: review
type: ai-generated
---

# Native runtime migration inventory

Track **84 execution units** across **33 primary runtime units and 51 ancillary
direct CLIs**. Preserve the original 56 row IDs. Units 65 and 66 track the app
worker and headless sub-run CLIs. The exact current main-guard
coverage check found additional owned entrypoints, now appended as 57–64;
their Python sources were already included in the full migration Goal.
Units 67–72 cover the Grok hook and status line, context bundle and finish
status, visible worker-terminal CLI, and Claude scope firewall. Unit 73 covers the unified Claude prompt hook.
Units 74–77 cover the Muse hook, shell-run supervisor, HQ sub-run preflight, and background worker CLI.
Units 78–83 cover worktrees, context budgets, manifest outcomes, HQ history and delivery cleanup.
Unit 84 covers the read-only skill delivery report.
At baseline
`1a61f4be`, the stable launcher exposed 45 alias names backed by 28 distinct
Python entry scripts. Add one common launcher and the checkout-identity unit:
28 + 1 + 1 = 30. The baseline had 321 Python files under scripts; those are
implementation dependencies, not 321 independent rewrite commitments.

The bridge adds checkout-identity as the 46th alias. Its Python compatibility
script belongs to the existing checkout unit, so the primary total stays 30: 29 unique
primary script owners plus the common launcher. Lifecycle aliases share agent-hook.py
and are not counted 17 times. Help flags are not separate migration targets.

The initial count of 30 covered the common launcher's primary path. An AST
scan of all 321 baseline Python files found 48 module-level main guards, with
no parse failures. Combining them with catalog entry owners produces 51 unique
Python execution owners: 29 primary and 22 additional direct CLIs. Add the
common generated launcher to obtain 52. A shebang-only helper such as
workflow_dispatch_cli.py has no execution dispatch and is not a separate CLI.
The other 270 baseline files have no discovered standalone entry boundary;
resolve their supporting ownership with callers when a unit is selected.

The [full migration Goal](runtime-performance/full-migration.md), requested on
2026-11-06, now selects all owned targets in this inventory and their supporting
runtime responsibilities. The [ledger](runtime-performance/migration-ledger.json)
records the complete remaining scope. Current Python/partial states below are
implementation status, not final exceptions. Vendor boundaries remain explicit.

Later units need behavioral parity, a rollback
path and a verified performance-branch commit, with related units batched.
Existing comparisons establish the migration direction; follow the
[programme's selective measurement policy](runtime-performance/prd.md#behavior-acceptance-and-selective-measurement)
rather than benchmarking or calculating cost for every remaining script.
Prioritize frequent callbacks, then finish the lower-frequency owned targets
under that Goal. A unit can require several small commits. Internal helper or
policy splits do not silently increase this inventory; update its scope and
acceptance explicitly. Tests check complete, unique entry-owner coverage.

The product target is convergence of ordinary installed execution on Rust,
starting with frequent callbacks. Python remains transitional compatibility and
verification support; owned developer tools remain in the full Goal scope.

Primary and ancillary labels preserve the inventory's responsibility groups.
Adding a native launcher alias for an existing ancillary tool does not create a
new unit or renumber the inventory; manifest checkers retain units 36–37 and
the offline Figma validator retains unit 40.

The [ls/Git inspection extension](runtime-performance/native-ls-git.md) expands
the two existing pretool boundaries without adding another inventory unit or
claiming a new numerical speedup.

## Coverage and state

The checkout unit is integrated as native source in local main. The common
launcher bridge connects native ingress while retaining Python delegation for
the remaining legacy commands. Two statusline entrypoints share a native
renderer. Python branches remain in partially native pretool, quiet mailbox,
quiet/settled Stop, next and prepared-status paths. All 33 primary boundaries now have implementation
coverage, all involving native work (including partial entry/discovery,
launcher, pretool, mailbox callback/CLI, Stop, next, status and work-card listing).
The latest native extensions add no new timing claim; earlier measurements remain historical.
Once a callback or lifecycle command runs in Python, nested native probes are off
by default. A probe process costs about 15 ms, while the Python owner answers
most of these questions in about 1 ms. The choice covers the callback's threads
and in-process adapters and is not exported to commands they start.
`support/native_probe_transport.py` lists the callback exceptions and
`support/lifecycle_probes.py` the lifecycle exception. Four completion decisions
(`requirements`, `coverage`, `quality`, `progress`) have no Python owner.
`support/completion_native.py` reaches them through `NativeProbe.sole_owner()`,
so a cost choice can never turn them into an unavailable runtime. A comparison
with the Python backend cannot detect their loss; keep their own tests. A new
exception needs a measured end-to-end gain of at least 5 ms or a decision that
exists only in Rust. Replayed callbacks reuse only bytecode
that Python checks against the source bytes. Source freshness still hashes every
listed file on each call.
The ancillary manifest checker and offline Figma validator engines add
implementation coverage for units 36–37 and 40. The native session aggregation
used by the overhead reporter adds partial supporting coverage for unit 46.
The ledger records native implementation coverage for 81 of 84 units. Eighty
are partial and one needs revalidation. Another 2 are planned and one has an
unresolved external ownership boundary. The earlier
[startup batch](runtime-performance/startup-paths.md) remains below the frequent-path
20% target. The [mailbox batch](runtime-performance/mailbox-paths.md) reaches that
target for quiet prompt delivery only. Main integration and local installation
are now authorized; per-host execution and actual installed state still need
their own readbacks.

The [registered evidence lookup](runtime-performance/evidence-lookup.md) further
optimizes the existing `next` boundary and its shared resolver. It adds no
inventory unit or Rust conversion: generated active-next improves on large
history/cache fixtures, while compact and custom fallback show no benefit.

Unit 46's `measure_session` now requests a source-bound native session tally.
The private probe reads only bounded regular files, replaces invalid UTF-8 and
normalizes universal newlines before parsing JSONL. The adapter validates the
complete result before merging shared counters, preserving replay on decline.
Symlinks, descriptors, streams, unfamiliar datetime grammar, oversized numeric
values and other unsupported input shapes retain Python behavior. Native rows
restore datetime and Counter values at the Python boundary. Native group
statistics, regular timing JSONL, collection/window handling and the installed
`overhead-report` stdout CLI now share the engine. JSON and Markdown rendering
also run natively for supported reports. Explicit output-file effects and
unsupported inputs remain in unit46; this increment claims no measured speedup.
The [native pretool batch](runtime-performance/native-pretool.md) adds two partial
Rust boundaries with CPU/wall/RSS evidence and no-Python plain-query execution.
The [file-query extension](runtime-performance/native-pretool-files.md) expands
those same two boundaries; it does not increase the inventory count.
The [native quiet-mailbox extension](runtime-performance/native-mailbox.md)
upgrades the existing prompt boundary; delivery and task effects remain Python-owned.
The [quiet/settled Stop increment](runtime-performance/native-stop.md) adds two
partial boundaries, preserving active work continuity and interruption in Python.
The [Git-inspection and release-consumer batch](runtime-performance/native-pretool-git.md)
expands the existing pretool boundaries and verifies the complete transported runtime.
The [literal-path and guard-profile increment](runtime-performance/native-literal-paths.md)
extends those same queries to quoted/Unicode/space paths without caching validation.
The [inactive-next increment](runtime-performance/native-next.md) moves bounded
read-only advice and safe verification-target discovery to Rust, retaining active-run decisions in Python.
The [shared ARM64 SHA increment](runtime-performance/native-sha.md) accelerates
the existing exact source guard through CPU detection, without caching or new inventory units.
The [read-only inspection batch](runtime-performance/read-inspection.md) extends
native tail/wc/bounded-sed queries and removes mutation/capture imports from
basic status and work-card listing. The latter two remain Python paths.
The subsequent [prepared-status increment](runtime-performance/native-runtime-status.md)
adds real native basic/validated snapshots with existing locks and generated API
snippets. Initialization, contention, trends and unusual inputs remain Python.

The [native project-discovery batch](runtime-performance/native-project-discovery.md)
moves traversal, marker facts and nearest-root lookup into one Rust engine.
The generated discovery CLI and Python entry builder share that engine for
supported inputs. The [registered-project extension](runtime-performance/native-project-registry.md)
adds registered roots, aliases and ordered candidate merging. The subsequent
[workspace-group extension](runtime-performance/native-workspace-discovery.md)
adds group/member candidate lookup; scope/checkpoint guidance and uncertain
path/input forms retain Python. These extend two existing boundaries, without
additional inventory units.

The [explicit request-path extension](runtime-performance/native-request-paths.md)
adds ordinary absolute/current-home path lookup before registered candidates.
Quotes, escapes, unusual whitespace and uncertain inputs retain Python. This
also extends units 3 and 26 without changing inventory coverage counts.

The [native work-card extension](runtime-performance/native-work-cards.md) adds
public listing, recorded-session resume and bounded close, plus internal typed
reads, recall, bootstrap SQL and DML through guarded bridges. Python still owns
path/initial-connection admission, direct compatibility and exceptional recovery;
unit 17 remains partial.

The [shared native document-transcript scans](runtime-performance/native-doc-transcript.md)
move compaction detection and complete-line offsets into Rust for lifecycle and
Claude/Codex/Antigravity delivery callers. Evidence binding, marker writes,
rendering and remaining CLI/adapter behavior stay with their original owners.
Units 5, 19 and 31 remain partial.

The [native mailbox status increment](runtime-performance/native-mailbox-status.md)
upgrades the already-covered mailbox CLI: empty inboxes and acknowledgement
counts run natively; packets, delivery and uncertain state retain Python.

The [native completion increment](runtime-performance/native-completion-evidence.md)
adds private Rust policy in gate/checkpoint and finish (units 5 and 4) and extends
Stop. Python retains lifecycle/authority and transport; these remain partial
boundaries rather than complete migrations.

The [ordered query/registry extension](runtime-performance/native-query-registry.md)
adds safe regex/glob and Git query forms to the existing pretool units and
prepared registry reads to the shared session resolver. Transaction ownership
and compatibility remain Python; these helpers add no inventory unit.

The [hook and lifecycle cost round](runtime-performance/hook-path-round.md)
records whole-command measurements, slower paths and rejected candidates.

| ID | Source owner | Entry aliases | State | Acceptance focus |
| --- | --- | --- | --- | --- |
| 1 | `scripts/checkout_identity.py` | checkout-identity | Native lookup accepted in stage one | Metadata parity, timeout, recovery, Python rollback |
| 2 | `scripts/support/stable_launcher.py` | All entry aliases | Stage-two native ingress bridge | No Python for lookup; legacy stdio/PID/exit/soft-fail parity |
| 3 | `scripts/agent-entry.py` | agent-entry | Partial native shared discovery; Python scope/launch policy retained | One registry snapshot, target/scope and launch-manifest parity |
| 4 | `scripts/agent-finish-check.py` | agent-finish-check | Partial native opt-in requirement coverage; Python lifecycle retained | Admission, freshness, artifact/gate coverage and completion safety |
| 5 | `scripts/agent-hook.py` | agent-hook, cancel, checkpoint, fingerprint, finish, gate, gate-batch, handoff, repair-verify, resume, review, skill-curate, skill-draft, skill-feedback, skill-maintenance, skill-review, start, verify | Partial native quality, requirements and Codex, Claude and Antigravity gate recording on macOS | Gate and batch publication preserve authority and never replay after writing. [Session replay](runtime-performance/hook-path-round.md#gate-session-replay) covers 12 shell and hook profiles. Python retains unsupported records, review and finish. |
| 6 | `scripts/agent-mailbox.py` | agent-mailbox | Partial native empty-inbox status; Python packets/send/receive retained | Exact counts/output, repository and scan limits; read-only state parity and portable execution |
| 7 | `scripts/agent-os-maintenance.py` | agent-os-maintenance | Native checkout enumeration, retention, settlement, run/task recovery and retry-budget decisions | Python owns search roots, CLI, scoped claim admission, locked writes and reporting |
| 8 | `scripts/agent-os-status.py` | agent-os-status | Partial native prepared basic/validated snapshots; Python initialization/trends/fallback | Exact API/metadata/lock parity; warm native status gains about 65-67% |
| 9 | `scripts/agent-os-watchdog.py` | agent-os-watchdog | Partial native | Behavior, failure/recovery and rollback; reuse existing performance evidence |
| 10 | `scripts/agent-preflight.py` | agent-preflight | Python candidate | Admission, state/evidence freshness and completion safety |
| 11 | `scripts/agent_doctor.py` | doctor | Python candidate | Owned operator work; preserve effect boundaries during native conversion |
| 12 | `scripts/agent_execution_capsule.py` | execution-capsule | Python candidate | Admission, state/evidence freshness and completion safety |
| 13 | `scripts/agent_loop.py` | loop | Native explicit, session-bound and process-owned status, budget decisions, candidate verdicts and persisted JSON encoding | Mutation authority and atomic replacement, verifier execution and exceptional diagnostics remain owned scope |
| 14 | `scripts/agent_mailbox_hook.py` | mailbox-hook | Partial native repeated quiet deliver/ack; Python effects retained | Codex submissions handle a single bound run and refresh guidance in an existing locked store. Python retains packets, acknowledgements and task changes. |
| 15 | `scripts/agent_next_action.py` | next | Partial native advice, exact runtime-session selection and safe changed-file verification | Remaining exceptional session, stdin, environment and platform acceptance |
| 16 | `scripts/agent_project_memory.py` | project-memory | Partial native read/recall | [Record reads](runtime-performance/native-memory-files.md) and [ranking](runtime-performance/native-memory-recall.md); remaining write/CLI/supporting ownership stays open |
| 17 | `scripts/agent_work_cards.py` | work-cards | Partial native CLI including explicit Codex picker, typed reads, recall, bootstrap SQL and DML; Python admission/direct compatibility/recovery retained | Exact session binding/selection and child cleanup, schema/error timing, retention/reactivation and no replay; bundled consumer without Python |
| 18 | `scripts/agy_statusline.py` | agy-statusline | Shared native renderer on performance branch | Repeated-call latency with context/state/delivery correctness |
| 19 | `scripts/claude_continuation_hook.py` | claude-continuation-hook | Partial native compact starts, [non-test Bash observations including literal stages](runtime-performance/native-post-bash.md), unbound edits including verified failed history in linked checkouts, possible tests with settled markers and [interactive and adopted edit openings and closes including shared pending operations](runtime-performance/native-pretool-edits.md) | Other active edit checkpoints, test evidence, other starts, claims and brief delivery |
| 20 | `scripts/claude_pretool_gate.py` | claude-pretool-gate | Partial native query and compound callback. Rust opens [ordinary interactive and adopted Claude edit checkpoints](runtime-performance/native-pretool-edits.md) with settled delivery on a proven writable run. | Each segment checks reader options and executable shadows. Rust recognizes bounded jq projections, quoted search anchors, display labels, presentation assignments, terminal reader loops, process and file inspections and Git queries. Literal file inputs, Git -C and two-file no-index comparisons check for missing components, links and file identity. Literal cd with a semicolon checks both directories. Directory changes across checkouts retain the same reader and shadow checks. On a fresh writable binding Rust also records ordinary non-read Bash calls, including scripts, compounds and pipelines. External operands must resolve without another governed owner. Publication, cleanup, runner replacement, policy decisions and uncertain evidence retain Python. Rust also checks direct skill references, multiline Python operands, numeric sed ranges and Git listings as described in [Bash replay](runtime-performance/native-pretool.md). |
| 21 | `scripts/claude_statusline.py` | claude-statusline | Shared native renderer on performance branch | Repeated-call latency with context/state/delivery correctness |
| 22 | `scripts/claude_stop_gate.py` | claude-stop-gate | Partial native quiet/settled Stop | Includes distinct-session interruptions identified by stamped preflight, foreign running rows, scoped interruptions, settled finishes, retired directories and one quiet active interruption. Python retains continuation, edit reminders and mailbox ack |
| 23 | `scripts/codex_operator_review.py` | operator-review | Partial native resolution CLI, Python pretool request | Session, expiry, standing approval, lock contention and no replay after writes |
| 24 | `scripts/codex_pretool_gate.py` | codex-pretool-gate | Partial native query and compound callback, including [interactive and adopted patch admission with completed rebind checks](runtime-performance/native-pretool-edits.md) | Shares unit 20 reader options, terminal loops, projection and Git comparison grammars and literal input checks after Codex workdir selection. Shares the bound non-read path of unit 20, including claim revalidation and ordered activity writes. A different transcript workdir, uncertain metadata or a possible policy decision requires Python. The same Bash guards cover direct skill references, script operands, sed ranges and Git queries. |
| 25 | `scripts/codex_stop_gate.py` | codex-stop-gate | Partial native quiet Stop | Shares unit 22's stamped foreign interruptions, running-row checks, settled finishes and quiet active interruption. Active continuation, authority handling and mailbox ack through Python |
| 26 | `scripts/project-discover.py` | project-discover | Partial native traversal/facts/root lookup; Python compatibility retained | Same formats/ranking/bounds/symlinks; native-only supported CLI |
| 27 | `scripts/setup-agent-hooks.py` | setup-agent-hooks | Partial native | Owned operator work; preserve effect boundaries during native conversion |
| 28 | `scripts/workflow.py` | workflow | Python candidate | Behavior, failure/recovery and rollback; reuse existing performance evidence |
| 29 | `scripts/workflow_dispatch.py` | workflow-dispatch | Partial native | Behavior, failure/recovery and rollback; reuse existing performance evidence |
| 30 | `scripts/workflow_dispatch_launch.py` | workflow-dispatch-launch | Partial native admitted worker guardian | Existing spooler/result and authority flow; native lifetime/receipt execution; CLI/orchestration remain Python |
| 31 | `scripts/agy_hook_adapter.py` | agy-hook | Partial native guarded reads, eight ordinary tool allows, repeated input including one settled active run and background waits | New or uncertain PreInvocation delivery, gated tools, final Stop, verifier state and uncertain callbacks |
| 67 | `scripts/grok_hook_adapter.py` | grok-hook | Partial native | Translate Grok events and shared gate results, preserving enforced-by-default verdicts and the advisory opt-out (`adapter_gate_policy.py`). |
| 68 | `scripts/grok_statusline.py` | grok-statusline | Partial native | Ordinary payload-only model, location, context, cost and token rendering runs in Rust. File-backed session usage, plan usage, rate-limit markers and refresh remain in Python. |

## Ancillary direct CLI coverage

These 40 entries include
tools now exposed through installed aliases. The full Goal selects all owned
implementations for conversion. Their existing runtime effects still need the
appropriate invocation authority; the migration does not authorize device
actions, data deletion, paid calls or vendor replacement. Existing performance
evidence is reused; no per-unit profiling prerequisite is imposed.

| ID | Source owner | Entry | State | Disposition |
| --- | --- | --- | --- | --- |
| 32 | `scripts/agent-structure-check.py` | Direct CLI | Python retained | Owned tooling; native conversion required by full Goal |
| 33 | `scripts/agent_experience_eval.py` | `experience-eval` and direct CLI | Partial native | Default source-bound evaluation runs in Rust. Historical, exceptional, and installed-platform acceptance remain. |
| 34 | `scripts/agent_unittest_result.py` | Direct CLI | Python retained | Owned tooling; native conversion required by full Goal |
| 35 | `scripts/build_native_runtime.py` | Direct CLI | Planned native | Port owned build orchestration; Rust SDK remains developer-only |
| 36 | `scripts/check_android_external_skill_manifest.py` | check-android-skill-manifest | Partial native | Local snapshot comparison and bounded Git identity; exceptional inputs remain open |
| 37 | `scripts/check_react_rn_external_skill_manifest.py` | check-react-rn-skill-manifest | Partial native | Local provenance and source hashes; remote and exceptional inputs remain open |
| 38 | `scripts/device-mcp.py` | Direct CLI | Python retained | Owned protocol boundary; port with fake-device tests before any live effects |
| 39 | `scripts/figma-handoff/figma-handoff.py` | figma-handoff; direct Python CLI | Partial native | Ordinary extractor target resolution, dry-run plans, prototype interaction projection, variable parsing and alias resolution, asset candidate extraction, ancestry enrichment and inventory grouping, layout tree flattening and paint projection, layout metrics, visibility inventory, text styles and override runs, color, gradient and effect candidates, bundle schema checks, manifest projection, JSON serialization and Markdown rendering run in Rust. The alias runs ordinary dry runs without Python. Effect candidates passed a local debug fixture run; platform and installed acceptance remain pending. Other extraction, artifact writes and exceptional CLI profiles remain in Python. |
| 40 | `scripts/figma-handoff/figma_validate.py` | figma-validate; direct Python CLI | Partial native | Both entrypoints use Rust for ordinary file validation. Offline schema, visibility, coverage, numeric sums and ordinary file errors; exception handling and the Python compatibility path remain |
| 41 | `scripts/figma-handoff/live_smoke.py` | figma-live-smoke; direct Python CLI | Partial native | Rust validates and assembles the ordinary post-extraction result, including coverage, frame checks, asset counts, output and exit status. The alias starts the existing extractor and cleans its temporary bundle from Rust. Python owns extraction and exceptional inspection or CLI branches. |
| 42 | `scripts/lessons-compact.py` | Direct CLI | Python retained | Low-frequency maintenance/setup; explicit effect authorization remains required |
| 43 | `scripts/live_device.py` | Direct CLI | Partial native | Owned protocol boundary; port with fake-device tests before any live effects |
| 44 | `scripts/marketing-optimizer.py` | Direct CLI | Partial native | Domain/research tooling; no new model or service calls for this inventory |
| 45 | `scripts/migrate_skill_bundles.py` | Direct CLI | Partial native | Rust discovers ordinary flat documents and renders entrypoints and optional stubs. Rust relocates ordinary Markdown links. Python owns exceptional link resolution, migration writes and the CLI. |
| 46 | `scripts/moru_overhead_report.py` | `overhead-report`; direct Python compatibility CLI | Native ordinary stdout CLI, ordered JSON/Markdown files, regular-file aliases, ISO calendar/week timestamps, project globs, and lossless statistics including infinite timings | Python traceback and exceptional stdio, remaining statistics and text gaps, and direct Python removal remain owned scope |
| 47 | `scripts/mutation-check.py` | `mutation-check` and direct CLI | Partial native | The alias parses ordinary arguments and runs the mutation and restoration cycle in Rust; Python runs the requested unittest and handles compatibility |
| 48 | `scripts/path_claims.py` | Direct CLI | Partial native | The launcher runs ordinary live-web checks, claim status and release, and explicit edit records in Rust. Python retains exceptional profiles and remaining state orchestration |
| 49 | `scripts/research-triage/microsoft_decision.py` | `microsoft-decision` and direct Python CLI | Partial native | The stable launcher runs the ordinary cache-only pipeline without Python. Rust also encodes ordinary request bodies from the shared contract. Python owns compatibility, credentials and HTTP effects |
| 50 | `scripts/run_smoke_checks.py` | `moru-hook smoke-checks`; direct Python compatibility CLI | Partial native | Rust owns the normal entry and scratch fixture; hook and search subprocesses still use Python |
| 51 | `scripts/runs-prune.py` | runs-prune; direct Python compatibility CLI | Partial native ordinary read-only report | Exact output/options; Python apply, exceptional IO and maintenance remain open |
| 52 | `scripts/support/codex_statusline_setup.py` | `codex-statusline-setup`, setup import and direct Python CLI | Native ordinary regular-file setup, including plan and apply in the installer | Legacy direct CLI and exceptional compatibility remain owned scope; actual config setup requires matching authority |
| 53 | `scripts/third_party/wikimap/wikimap.py` | Direct CLI | Python retained | Upstream dependency; retain ownership/license boundary and optimize adapters separately |
| 54 | `scripts/native-runtime-bundle.py` | Direct CLI | Python delivery tooling | Explicit local pack/install, host/source/hash checks; no compiler on consumer |
| 55 | `scripts/page_verify/judge_service.py` | Direct CLI | Python retained | Owned tooling; native conversion required by full Goal |
| 56 | `scripts/page_verify/verify.py` | Direct CLI | Partial native | Owned tooling; native conversion required by full Goal |
| 57 | `scripts/agent_behavior_eval.py` | `behavior-eval` and direct CLI | Partial native | Ordinary source-bound grading without Python startup; direct and exceptional compatibility and installed evidence remain |
| 58 | `scripts/agent_behavior_trace.py` | Python argparse; source-bound private native export | Partial native | Fused bounded record IO, validation and normalization; direct library/alternate executable/raw profile and delivery closure remain |
| 59 | `scripts/agent_pending_publication.py` | Direct CLI | Python retained | Pending-publication inspection/settlement, exact Git verification and effect boundaries |
| 60 | `scripts/agent_review_acp.py` | Direct CLI | Partial native | Bounded local ACP review worker and child-process lifetime; no provider invocation authority implied |
| 61 | `scripts/agy_required_docs_hook.py` | Direct hook CLI and private native transcript probe | Partial native | Bounded whole-file read coverage, compaction and unit 31 settled offset refresh. Standalone delivery, injection and other evidence profiles remain with the hook |
| 62 | `scripts/workflow_dispatch_guardian.py` | Private native guardian/gate; direct Python compatibility worker | Partial native | Gated exec, durable receipts, EOF/group cleanup and no replay; bootstrap/raw/direct/installed acceptance remain open |
| 63 | `scripts/agent_review_packet.py` | Direct CLI | Partial native | Rust reads admitted descriptors, decodes and hashes captured Git blobs, packs the packet, and exclusively creates explicit ordinary outputs. Python owns disclosure, Git commands, source selection and compatibility |
| 64 | `scripts/agent_hq_report.py` | `agent-hq-report` and direct `decision` CLI | Partial native | Rust assembles ordinary finish and decision reports from selected fields, trims decision options to fit, and encodes the result. Rust selects ordinary HQ run IDs and atomically replaces validated reports. The generated launcher runs ordinary decisions entirely in Rust. The direct Python entry also delegates to Rust. Python handles unsupported inputs. |
| 65 | `scripts/agent_app_worker.py` | Direct available/start/stop CLI | Partial native | Discover the app helper and manage the requested visible worker session. |
| 66 | `scripts/agent_sub_run.py` | Direct start/status/stop/inbox/inbox-done CLI | Partial native | Write headless sub-run requests and read receipts, run state and the lead inbox. Moru Control owns process execution. |
| 69 | `scripts/agent_context_bundle.py` | context-bundle; direct Python CLI | Partial native | Compile the read-only context bundle with optional worker slicing. |
| 70 | `scripts/agent_finish_status.py` | agent-finish-status; direct Python CLI | Partial native | Read and render project finish evidence for the selected run. |
| 71 | `scripts/agent_lab_worker.py` | worker; direct Python CLI | Partial native | Open, reuse, send to and observe visible worker terminals through the existing app boundary. |
| 72 | `scripts/claude_pretool_scope_firewall.py` | claude-pretool-scope-firewall; direct Python CLI | Partial native | Rust checks standalone paths, scopes and Bash commands. Shared pretool callbacks reuse proven allows and replay integrated denials for ordered policy and recording. |

| 73 | `scripts/claude_prompt_hook.py` | claude-prompt-hook; direct Python CLI | Partial native | Rust handles up to 32 indexed roots, suppressed follow-up hints and post-flush triage and guidance receipts. Python retains visible follow-up hints, quota recovery and packet delivery. |
| 74 | `scripts/muse_hook_adapter.py` | muse-hook; direct Python CLI | Partial native | Translate Muse lifecycle events and deliver them to the shared Moru hooks. |
| 75 | `scripts/agent_shell_run.py` | Direct shell-run CLI; private native supervisor | Partial native | Rust supervises supported shell runs and publishes phases. Python retains CLI setup, compatibility, and notification. |
| 76 | `scripts/agent_sub_run_preflight.py` | Direct HQ sub-run preflight CLI | Partial native | Rust handles registered internal task worktrees through both Python callers. Readonly, special grants, live checks, unknown Git settings and uncertain ownership stay in Python. |
| 77 | `scripts/support/bg_worker.py` | Direct tracked background worker CLI | Partial native | Manage worker process lifecycle and receipts; shared launcher selection has native support. |
| 78 | `scripts/agent_aux_worktrees.py` | Direct Python CLI | Partial native | Create and reclaim detached worktrees with ownership, liveness and integration checks. |
| 79 | `scripts/agent_context_budget.py` | context-budget; direct Python CLI | Partial native | Measure UTF-8 context bytes while preserving the source file. |
| 80 | `scripts/agent_exhaustive_record.py` | Direct Python CLI | Partial native | Record per-item outcomes in the exhaustive manifest for finish verification. |
| 81 | `scripts/agent_hq_archive.py` | Direct Python CLI | Partial native | Preview, archive and restore HQ history while protecting active continuations. |
| 82 | `scripts/agent_retire_archives.py` | Direct Python CLI | Partial native | Check integration or explicit discard authority before retiring recovery archives. |
| 83 | `scripts/agent_retire_delivery.py` | Direct Python CLI | Python retained | Verify delivery, archive evidence and retire only the approved checkout and branch. |
| 84 | `scripts/agent_skill_delivery.py` | `skill-delivery` | Partial native | Run `<MORU_LAUNCHER> skill-delivery --branch main` from the integration root. Rust reports verified bytes from bounded first-parent Git history. Python retains hook binding and fallback. |

## Delivery order

1. Checkout lookup: native implementation, direct invocation and compatibility.
2. Common ingress: stable launcher fast path and unchanged legacy delegation.
3. Complete repeated entrypoints next (pretool, status line and mailbox),
   moving policy with its negative tests and reusing existing measurements.
4. Complete installers, maintenance, owned tools and larger state machines in
   cohesive batches. The full Goal covers all owned units and support code;
   ordering by call frequency changes priority, not the completion scope.

Performance work now follows the [dedicated performance programme](runtime-performance/prd.md):
isolated change, focused verification, final staged review and a local commit
on its integration branch. The user subsequently authorized main integration,
remote availability and local installation for this accumulated batch. Preserve
negative timing results, Python rollback and per-platform installation evidence.
Later publication or release actions still need their own matching authority.

The alias catalog is single-owned in
[launcher_python.py](../scripts/support/launcher_python.py). The installer and
[native bridge contract](../native/checkout-identity/LAUNCHER.md) define this
stage; this inventory does not replace runtime rules or authorize effects.
