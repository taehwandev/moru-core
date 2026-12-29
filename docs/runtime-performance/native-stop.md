---
keyflow_id: sys_runtime_native_stop
status: review
type: ai-generated
---

# Native quiet Stop callbacks

## Authority and state boundary

Rust handles silent `claude-stop-gate` and `codex-stop-gate` calls for settled
sessions and one narrow active case. Python still owns every block, bounded
continuation, approval and delivery decision for inventory units 22 and 25.

Native requires a valid source/environment snapshot, a canonical Git project,
quiet project/reference mailbox state and existing nonblocking locks. Shared
`LocalState` owns bounded regular-file reads, symlink rejection and compatible
locks for mailbox and Stop consumers. Missing locks require replay.
Any queued message/lease, armed task, unmatched budget, missing or busy lock, source drift,
unknown state or uncertain path replays raw input once to Python. Even a disabled
Stop gate must acknowledge shown messages. A Claude gate with a different
`MORU_STOP_RUNTIME` replays through Python to select the correct mailbox.

For a session-targeted Stop, Rust uses the prompt delivery group reader. It
resolves literal members, checks each sibling's local, run-bound and shared
queues and holds the existing mailbox locks through the Stop decision.
It checks membership again and verifies the sibling locks. A packet, lease,
ambiguous group, missing required lock or uncertain repository identity
returns the original request to Python. Test both runtimes with
`test_native_stop_groups`.

Stop can recognize one spent turn budget under the task lock. Its filename
must match the SHA-256 of the Python session identity serialized with sorted
keys and default JSON spacing. The budget must be a regular file of at most
1 KiB containing only a message ID. Its matching task must be continued or
completed for this exact session and runtime. The existing 64-file limit
includes the budget. A budget written before the corresponding task update
cannot satisfy this check. Only Python resets the budget on the next prompt.

Claude mailbox and Stop callbacks with a desktop session and a possible HQ owner
defer to Python even when no message is waiting. A rejection can set a leader
deadline, and an observed successful turn can clear it. A missing transcript
alone cannot clear a live deadline for that leader.

The preliminary registry check can only reject a candidate. Rust repeats it
under the project and registry locks. In addition to terminal history, one matching
`running` row can qualify in a single session project. Its runtime, session,
generation, route, preflight and private checkpoint must agree. A scoped,
acting, verifying or reviewing checkpoint needs a reconciled objective, empty
remaining work and no blocker, pending mutation, requirements or exhaustive
manifest. The project and rules Git snapshots must still match.

For a committed Stop snapshot, one Git call reads the exact root and initial
HEAD. The diff must resolve HEAD and the second status and HEAD observations
still bracket the content check. A separate rules root gets its own snapshot.
On supporting macOS versions, the kernel checks the entire claim path for
symlinks both before opening and at open. Other systems walk the components.
Checkout discovery and reciprocal links are still checked twice.

Rust takes the existing checkpoint transaction lock without waiting and
rechecks the registry, preflight and checkpoint bytes before writing. It reuses
the parsed claim only after comparing both files under that lock with the
exact bytes validated under the registry lock. It
atomically replaces the private registry, changing only the selected row's
state to `interrupted` and its UTC `updated_at`. Like Python's
`record_turn_boundary`, a failed write permits turn end. Replay ends before
the write attempt. Python handles checkpoint refresh and progress counters.

Rust checks registered worktrees for delivery debt and repeats discovery
under lock. A registration whose checkout directory is absent is skipped, as
in Python; an existing but incomplete checkout selects Python. The limits are
96 linked checkouts, 1,024 registry rows, 128 checked claims and 4 MiB of
preflights per checkout (1 MiB per file), and 1,024 operator review directory
entries including at most 128 JSON records. Overflow, worker evidence, Git
directory overrides and ambiguous state select Python. Stop never deletes a
checkout.

Registry rows are filtered before these limits apply. `cancelled`, `failed`
and `reconcile_required` rows are skipped because neither Python Stop path
visits them. Duplicate evidence keys or run IDs select Python. Except for
the two interruption cases below, a `paused`,
`resuming`, `interrupted` or `blocked` row is quiet only when its preflight
names another session, its private checkpoint of at most 24 KiB is bound to
those exact preflight bytes, and no publication record exists beside it. Every
completed row is still checked, so a newer finish cannot hide an older
publication duty. A completed row with the canonical evidence key for
`.moru/runs/<run_id>/preflight.json` may outlive its entire run directory.
Python cannot select a session binding there. Rust verifies the directory
is absent without following symlinks, both during selection and under lock.
An existing directory with missing or truncated evidence still selects Python.
This exception never applies to unfinished rows. It adds no new write and
leaves later publication checks and the active interruption transaction intact.
The registry text read before the source check must be
unchanged under both locks.

An `interrupted` row cannot supply an active or completed binding. Python's
`record_turn_boundary` checks its session before looking at any checkpoint.
Under lock Rust can exclude a distinct session from the canonical v2 preflight
when its run ID, project, command, generation and snapshot fingerprints agree
with the registry. Publication records still force replay. The checkpoint can
be absent or a private regular file. Its contents never authorize this decision.
An unstamped preflight still needs the bound packet proof. An interruption of
the current session still needs a settled scoped packet. Neither exception
permits a reminder, checkpoint refresh, marker or acknowledgement in Rust.

Claude's legacy edit marker must be absent, already covered by a newer/equal
finished/settled marker, or already reported by a newer/equal stop-blocked marker.
An exact repeated Claude Stop can suppress a duplicate legacy reminder. Indexed
session projects are checked too, with an 8 KiB/eight-root native bound; ambiguous
or noncanonical index entries select Python. Timestamps use monotonic ordering
of the same filesystem values, without inventing a new completion receipt.

The native payload boundary is an absolute existing cwd, ASCII alphanumeric/
hyphen/underscore session id up to 128 bytes and at most 64 KiB JSON. Unsupported
inputs/arguments preserve Python behavior. The selected project must have an
ordinary local `.moru` directory, distinct from global state, proving it is the
same opted-in nearest Git root selected by the Python adapters.

## Stamped interruption replay

On macOS ARM64, seed 74242 selected 220 distinct turn ends per runtime,
retaining repeated sessions. Both variants started each pair with the same
checkout state. The 72-hour window ended at 2026-12-29
10:20 UTC. The collector used Claude Stop summaries (32 MB tails, excluding
subagents) and Codex task completions (1.5 MB tails), requiring a surviving Git
root. The frozen sample covered 56 Claude and 149 Codex session/root pairs.

The copies had 32 registries, 489 preflights and 485 checkpoints. All sampled
roots had registries. Same-session, same-generation preflights and checkpoints
survived locally for 91 Claude and 19 Codex events. These are later snapshots.
Historical Git contents, global queues, approvals and hook flags could not be
reconstructed. The replay remapped checkout identities and bindings, preserved
local marker ordering and used synthetic Git peers, quiet mailboxes and the
outside hook profiles with ordinary Stop payloads. This estimates admission on
retained state only.

| First isolated reason | Claude before → after | Codex before → after |
| --- | ---: | ---: |
| Other session's interrupted checkpoint | 11 → 0 | 20 → 0 |
| Missing interrupted preflight behind that checkpoint | 0 → 3 | 0 → 0 |
| Unreported edits requiring a block | 14 → 14 | 0 → 0 |
| Completed preflight over 1 MiB | 2 → 2 | 10 → 10 |
| Possible checkout notice | 0 → 0 | 3 → 3 |
| Own reviewing interruption, blocked row or matching running peer | 0 → 0 | 3 → 3 |
| **Native** | **193 → 201** | **184 → 204** |

Isolation tested unreported edits first, then registry subsets. The 31 foreign
checkpoint cases comprised 21 stale hashes, seven detailed work records and
three pending mutations. Three also lacked another interruption's preflight.
The combined share rose from 377/440 to 405/440 (+6.36 percentage points).

The Python trap counted invocations even with soft fail enabled. For timing,
the baseline (`6f295288`) and candidate release launchers ran in alternating
order on the shuffled events with real Python available. The harness restored
file bytes, modes and marker times outside the timer. All 440
pairs agreed on exit, stdout, stderr and file changes, including 14 blocks.
The 28 newly native events also matched forced Python with no file changes.

| Median wall ms | Claude | Codex | Combined |
| --- | ---: | ---: | ---: |
| Native at each revision | 84.63 → 72.00 | 80.41 → 73.22 | 82.37 → 72.79 |
| Replayed at each revision | 911.57 → 801.11 | 930.81 → 1039.48 | 928.87 → 819.05 |
| Same 35 calls still replayed | 832.90 → 801.11 | 1066.99 → 1039.48 | 960.53 → 819.05 |
| Same 28 newly native calls | 969.77 → 80.16 | 903.09 → 66.07 | 912.66 → 67.46 |

Python stops root discovery at the nearest eligible Git root. Codex defers
project search imports until a non-Git fallback and interruption imports until
active evidence exists. An unchanged or missing HEAD skips default branch
discovery for checkout notices. Across the same 35 Python replays on synthetic
checkouts, Git calls fell from 131 to 41. The timings reflect shared host
load. The share met the delivery threshold. The retained
replay median did not fall by 25%. Linux and installation remain unverified.

## Completed directory replay

On macOS ARM64, a bounded sample used the last 500 KB of each of 95 recent
session files per runtime. Claude Stop summaries and Codex task completions
provided session and checkout identities. Repeated identities were weighted
by event count. The same isolated copies of registry and claim state were
used for both release binaries, with synthetic Git roots, peer registrations
and quiet mailbox locks. This measures history admission with Python absent
from PATH, not historical live callback frequency or installed performance.

| Runtime | Missing completed directory | Foreign running | Own unfinished | Other declines | Native before → after |
| --- | ---: | ---: | ---: | ---: | ---: |
| Claude | 65 | 50 | 6 | 6 | 11/138 → 37/138 |
| Codex | 53 | 56 | 2 | 2 | 11/124 → 15/124 |

The first matching history condition labels each baseline decline. Of 118
missing-directory cases, 88 still needed Python after further checks.
For an isolated Codex active interruption preceded by one retired completed
row, 12 alternating AB/BA pairs after warm-up gave median wall time
428.3 ms before and 128.9 ms after. Each call started from identical
registry bytes and ended interrupted. Timing excludes fixture setup.

## Concurrent session replay

The second replay used the same 95 recent files per runtime, 500,000-byte
tails, existing Git checkouts and event weighting on macOS 27.3 ARM64.
It yielded 82 distinct inputs and 179 events on December 29. Both release
launchers ran against the same isolated histories with remapped paths,
project IDs and preflight hashes, synthetic Git peers and quiet mailboxes.
Only Git was on PATH. The earlier 262-event sample was a different window.
The following historical measurements are for `3b728951` before the linked
checkout notice fix. They count silent exits, including potential missed
notices, and cannot establish correct admission.

| Runtime | Before | After |
| --- | ---: | ---: |
| Claude | 39/73 | 60/73 |
| Codex | 83/106 | 90/106 |
| Total | 122/179 (68.2%) | 150/179 (83.8%) |

| Python decision | Native boundary |
| --- | --- |
| `same_runtime_session` matches session ID and normalized runtime. CLI matches either runtime. | A distinct ID or a different known non-CLI runtime can prove a foreign claim. Require a canonical v2 preflight and private, bound checkpoint. |
| Missing or unreadable evidence cannot supply an exact binding. Generation defaults to zero in the binding and must match the row. | Replay partial, missing, stale, unsupported or unbound running claims. |
| Active resolution can break ties by exact process owner. Owner liveness cannot turn a foreign session into a match. | Replay two matching runs. Repeat selection under lock and reject a changed selected ID even with identical registry bytes. Interrupt only that ID. |
| `record_turn_boundary` handles an interrupted match without writing. Codex checks publication directly when no active match exists. Claude still checks edit markers. | Accept an already interrupted, scoped checkpoint with no blockers, pending mutation or remaining work. Keep legacy, task and mailbox checks. |
| `pending_session_reason` checks completed runs in every checkout. Even without debt, a linked checkout's `publication.json` can trigger a one-time integration notice. | Replay matching pending receipts, unsettled packets and possible local checkout notices before writing. |

The two local history groups overlap in seven events. Of 12 events with a
foreign running row, two became native, one encountered a claiming row,
four had missing retained checkpoints and five had complex retained work.
Of 19 with retired completed directories, two were already native, seven
became native, five encountered claiming, one lacked a checkpoint and five
had complex retained work. Across all events, the first additional admission
was a finish snapshot (14), a scoped interruption (13), or a foreign run
alone (1). The remaining 29 required Python for claiming (15), partial
history (5), complex retained work (5), own running work (2), own blocked
work (1) or a pending mutation (1).

For one synthetic Codex Stop with another session's running row, two warm-up
pairs and 12 alternating AB/BA pairs gave median wall time 348.6 ms forced
Python 3.9.6 and 30.6 ms native. State remained unchanged. This is one
callback shape. The sample estimates history admission only.

### Publication checks for every matching completion

| Python input | Native boundary |
| --- | --- |
| `.moru/run-registry.json`, run preflight and `continuation.json` | Require exact canonical binding and a settled packet without declared remaining work. Existing matching legacy evidence replays. A missing legacy file or retired completed directory supplies no binding. |
| `pending-publication.json` | Any present receipt replays, including malformed, legacy and fully observed records. Python owns settlement, Git observations, `retirement_debt` and the version 2 `_retirement_notice`. |
| `publication-blocked.json` | Only relevant for Codex external debt with a record. The pending receipt already forces replay. |
| `.git`, `retirement-notified.json`, `publication.json` | Without pending debt, a real Git directory excludes a local checkout notice. Otherwise check the regular marker before the receipt. Absence of the receipt or its local checkout field, or a different string effect, excludes the notice. Uncertain reads and potential git_write notices replay. Python checks branch and base, Git ancestry and checkout safety, verifies finish inputs and writes the marker. |

The 179-event replay retained only counts. A fresh paired replay froze 81
distinct inputs (189 events) using the same tail bounds, event weighting
and Git-only PATH on macOS ARM64. Both release binaries used the same
isolated copies, preserving primary versus linked Git layouts and copying
notice markers. One event per runtime switched to Python. The replay does
not determine whether Git would actually trigger those notices.

| Runtime | 3b728951 | With notice guard |
| --- | ---: | ---: |
| Claude | 55/69 | 54/69 |
| Codex | 94/120 | 93/120 |
| Total | 149/189 (78.8%) | 147/189 (77.8%) |

Run the two `test_native_stop_foreign.ForeignStopTests.test_random_*` methods
in separate processes. Each compares 1,000 registries (seed 7795773) against
the Python decision in process, with only Git on PATH for native calls.
The final twelve cases per runtime include a linked checkout with a real
finish receipt, both before and after notification. Deterministic cases
additionally compare output, exit and file state, including interrupted
registry bytes at a common instant.

## Active session verification

Run `python3 -B -m unittest discover -s tests -p 'test_native_stop*.py'` with a
current launcher. The active fixtures put a failing Python first on PATH and
compare registry bytes with the Python writer at the same UTC instant.
Forced Python disables the optional progress advisor. For reminders, the
fixtures compare both backends without that helper, then compare replay and
the direct Python entry with it available, including its counter and lock.

Set `MORU_TEST_NATIVE_LAUNCHER` to a release launcher. Run
`python3 -B tests/test_native_stop_active.py --benchmark --runtime claude --peers 20`
for one workload. Repeat for each runtime and 0, 20, 60 or 90 linked checkouts.
Use `--baseline PATH` to include a previous launcher in the same rounds.
Each checkout has eight completed claims. The driver restores the running
claim between calls and reverses the order on alternate rounds. It prints
elapsed and child CPU milliseconds (user plus system, including Git).
After 48 seconds of sampling it finishes the current round. If fewer than ten
rounds ran, resume with `--first N` for the next zero-based round and compute
the medians over all ten raw samples per variant.

## Original settled session verification

The affected run passed **151 Python tests and 10 Rust tests**. Eleven new
methods invoke actual generated callbacks and compare exact output and resulting
state for quiet/terminal history, no registry, finished/settled/already-reported
edits, new edits, active remaining work in both runtimes, approval/user-stop/
retry flags, global blockers, versioned interruption, legacy closeout, shown
message acknowledgement with the gate disabled, malformed/unknown registry
state, another indexed project's edits, lock absence/symlinks/contention and
unsupported inputs. Positive checks remove Python from PATH while retaining Git;
negative checks require exit 127 without native mutations before real replay.

The comparison harness preserves private file/directory modes and marker
timestamps when restoring fixture state. Its first clone attempt reset those
properties, causing the existing secure continuation reader to reject restored
packets; correcting the fixture restored the expected continuation/interruption
comparisons. This was a harness error, not a native-policy correction.
Only generated clock fields are normalized for serial effect comparisons.
No live messages, sessions or transcripts are read or changed by the tests.

The later early-rejection refinement repeats the same final locked predicate.
All 11 affected Stop tests and 10 Rust tests passed again. The matching
artifact measurement is recorded below;
unchanged mailbox/legacy/continuity checks retain their completed evidence.

## Original settled session measurements

Measurements use the same generated callback in auto and forced Python modes,
balanced AB/BA pairs, prepared isolated bytecode, warm filesystem, serial child
CPU and BSD time per-process peak RSS on the local host. Ordinary quiet/settled
cases are measured alongside a real active-work continuation fallback with
exact block output; differential tests verify its still-active run. This checks the cost of
handing unfinished work back to Python, not only a cheap syntax rejection.

On Darwin 27.0.1 arm64, Python 3.9.6 and Rust 1.94.1, 24 balanced AB/BA pairs per
case plus one warm-up per variant completed in a **21.38-second bounded run**.
Run duration includes fixture preparation; callback timers exclude it. No other
verification or provider call was started during the measurement.

| Callback | Wall median Python → auto, ms | Wall p95 Python → auto, ms | CPU median Python → auto, ms | Reported peak RSS median Python → auto, MiB |
| --- | ---: | ---: | ---: | ---: |
| Claude no work | 87.540 → 34.104 | 90.772 → 37.640 | 79.872 → 27.632 | 18.42 → 4.02 |
| Codex no work | 86.546 → 34.184 | 88.843 → 36.332 | 79.584 → 27.956 | 17.92 → 4.02 |
| Claude settled edits | 91.319 → 36.411 | 146.654 → 46.853 | 84.310 → 28.855 | 18.41 → 4.02 |
| Claude indexed settled project | 89.024 → 34.871 | 91.463 → 37.804 | 81.676 → 28.775 | 18.39 → 4.02 |
| Active remaining-work fallback | 124.155 → 130.916 | 137.112 → 141.222 | 106.586 → 110.359 | Not compared |

Quiet/settled medians improve by 60–61%, exceeding the 20%/5 ms selected-path
target. Active-work replay costs an additional **6.76 ms wall (5.4%) and
3.77 ms CPU (3.5%)** in this run. Those costs remain part of the tradeoff; the
fallback is not described as faster. Actual callback mix was not collected, so
these results do not establish net session-wide savings. The preliminary
registry check keeps obvious unfinished work off the expensive source scan.
RSS is the tool's per-process maximum, not an aggregate process-tree total;
replay RSS is deliberately not compared.

Raw samples, platform and source/utility hashes are retained in ignored
`.moru/performance/native-stop.json`. The final measured launcher is 830,368
bytes, SHA-256
`bb5ebb22d2c62c41eb19ae8e1669d8196b18f25f03dd28e62d6e9ba5b35e359a`.
All 365 receipt inputs and binary hashes match. Its source guard still covers
332 Python files in seven directories; no cross-call cache was introduced.

```sh
python3 -B scripts/build_native_runtime.py
PYTHONPATH=scripts:tests python3 -B -m unittest test_native_stop test_native_mailbox test_agent_stop_continuation test_agent_run_interruption test_claude_stop_gate test_codex_stop_gate test_agent_work_completion test_work_continuity_lifecycle_e2e test_native_stable_launcher test_native_bundle
CARGO_TARGET_DIR="$PWD/.moru/native/cargo-target" cargo test --locked --offline --manifest-path native/checkout-identity/Cargo.toml
PYTHONPATH=scripts:tests python3 -B tests/benchmark_native_pretool.py --workloads stop --samples 24 --budget-seconds 90 --output .moru/performance/native-stop.json
```

Local source review/commit precedes main integration and installed readback.
Rollback remains `MORU_LAUNCHER_BACKEND=python`; optional artifact absence or
source mismatch preserves compatibility. No live frequency, whole-agent or
token-savings claim follows from these callback fixtures. Other hosts retain
the portable bundle's existing per-host build/receipt requirements.
