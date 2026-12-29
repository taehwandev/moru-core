---
keyflow_id: sys_native_pretool_edits
status: review
type: ai-generated
---

# Edit callbacks for one active run

## Ownership

Rust can open a fresh checkpoint for ordinary Claude Edit and Write calls
on an interactive session's own writable run or an already adopted Claude
worker's run. Python retains every denial,
question and note. A post observes an edit and can leave an interrupted
close for recovery. Codex patch admission has no checkpoint transition and
can reuse the edit gate when every target belongs to one proven checkout.

## Inputs and refusal boundary

The stable launcher selects the runtime and forwards the original arguments,
environment, cwd and stdin. `pretool_process.rs` buffers a single JSON event.
`pretool_guard.rs` checks the launcher pointer, home, interpreter environment,
module shadows, directory membership and current source bytes on each admission.
An unsupported request returns the original bytes to Python once before output,
file creation or truncation. The interruption rule below applies only to an
admitted Claude opening. A successful ordinary gate returns 0
with both streams empty. The gate never applies a patch.

* Use the exact PreToolUse alias, event, tool name, session, agent identity,
  cwd, input, transcript path and tool id. Claude targets file_path or
  notebook_path. Codex accepts a string or one patch, input or command field.
  Python strips the body and splits all line boundaries. It checks every add,
  update, delete and move, resolving relative names at cwd and both lexical
  and actual owners (only the parent for unlink). Unknown syntax, conflicting
  keys, other separators, moves, deletes and ambiguous delivery paths stay
  in Python. Document delivery also scans embedded file headers.
* Preserve runtime overrides, hidden worker and HQ leader guards, required
  document delivery, scratch and host exclusions, optional scope firewall,
  writable route and execution mode, worktree policy, protected branches,
  ticket and staged skill exceptions, entry freshness, session rebinding,
  automatic start, file budget, claims and final evidence lookup. An error,
  question, denial, advisory, unbound worker, missing lock, contested lock,
  unfamiliar profile or unproven path goes to Python, including its lesson
  recording and error handling. Never turn a Python refusal into silent exit.
* `pretool_edit.rs` checks canonical checkout and target, Git metadata, branch,
  policy, sensitive names, links, nested projects, overrides and local/global
  state. `pretool_edit_run.rs` reads the registry and preflight, requiring one
  running claim with matching project, evidence key, run, runtime, session,
  generation, command, request and route fingerprints, valid writable envelope,
  no missing or blocking items and fresh evidence. No lifecycle transition is
  implicit in this check.
* For Codex `apply_patch` and `ApplyPatch`, `pretool_edit_patch.rs` requires
  PreToolUse and at most 512 KiB, LF only. Accept one to eight relative
  Update File sections, each with changed hunks, or a single Add File.
  A nonempty context locator or context line can precede the changed hunk. A single
  update may use a canonical absolute path inside the checkout. One add
  can accompany two to seven updates in any order. Two adds qualify only
  for a shader followed by its matching metadata file. Mixed pairs and
  all other multiple adds stay on the Python path.
  Require a relative add with one or more plus lines, no embedded headers,
  an existing safe parent and a positively absent leaf under lock. Reject duplicate
  names even with ASCII case changes. Validate every path before hashing
  sources. Record each add's position and check all targets in input order
  under both registry locks. Check each existing regular file, its
  ancestors and link count before preparing one set of activity records.
  Even the last failure replays the entire input with no delivery or activity
  effect. Only a checkout requiring entry qualifies. The private v1 packet must reference
  those exact preflight bytes, with no pending edit or sidecar. The packet
  can only disqualify a request. Authorization comes from the gate above.

## Lock and write order

1. Python resolves each active binding under project `.state.lock.lock` then
   `.run-registry.json.lock` and releases both after the registry snapshot.
   Delivery takes the run's `required-docs-delivered.json.lock` separately.
   First delivery, compaction, pending notes, marker upgrades and uncertain
   transcripts require Python. The core profile skips delivery.
2. For Codex patches, Rust holds existing project then registry locks exclusively
   through the gate, rechecks policy and prepares every activity descriptor without
   creation. `pretool_edit_delivery.rs` takes the existing delivery lock last
   for standard profiles. It admits only settled markers. A complete quiet
   transcript tail advances offset in ordered offset, boundaries, answered,
   words, before JSON (UTF-8, Python default spacing, unescaped Unicode, no
   newline). Write `compaction-user-words.json.tmp` and rename over
   `compaction-user-words.json` under that lock. Release delivery before
   activity. Absent transcript with zero marker offset needs no offset write.
3. Only a new chargeable Write can append the absolute target plus LF to
   `claude-pretool-gate/<session>.newfiles` before Claude checkpointing.
   After admission, `pretool_edit_records.rs` mirrors the main-session
   workflow-entry effects in order. Create missing parent directories,
   write zero bytes to `<session>.edited`, then append the checkout path as
   UTF-8 plus LF to global `claude-session-projects/<session>` if absent.
   These use ordinary umask. Each write is best effort. For Codex, never
   replay after the first attempt. Release registry then project. Codex writes no packet,
   baseline, registry or file budget for a patch. The gate never creates
   the added file. A Codex Add File is outside Python's Write-only budget.

## Claude transaction inside the Python gate

* Pre resolves exact run-local evidence again. Missing target or binding and
  internal state paths block the edit. Outside-project paths, the session's
  sprawl acknowledgement and delegation plan have no local checkpoint.
  A missing Write target is create, other edits are update. Hash ASCII
  `json.dumps([tool_use_id, tool_name, relative_posix_path])` with SHA-256
  for a nonempty id. PostToolUse and PostToolUseFailure resolve the same
  target owners and id. An unmatched post leaves the pending bracket intact.
* Check canonical local path, parent symlinks and Git ignore. Take
  `.checkpoint-transaction.lock` for the full cycle. Under project then
  registry locks obtain the run and release that pair. Match the actual
  process owner (PID and start token). Recheck ignores, open private regular
  files without following links, validate closed schema, run, generation,
  text and size bounds. Duplicate pending id returns the predecessor.
  Unknown post id, unreadable or out-of-run binding and unbound trust fail.
* Read the sidecar for post, capture opening porcelain v2, project and rules
  HEAD, immutable diff, dirty bytes, closing status and signature. Retry a
  moving snapshot within the existing limit. Preserve required-doc digest.
  `capsule_binding.rs` projects the snapshot digest. Rehash the actual binding
  file. Recompute first unfinished from ordered gates and latest matching
  ledger entries. Preserve last completed, initial HEAD and work. Increment
  generation on each rewrite. Increment the optional mutation count on pre.
  Use phase acting and UTC ISO updated_at. Pending stores kind, paths, both
  drift states, UTC started_at and optional hashed ids. Merge siblings with
  outstanding count and the first baseline. Refuse unsafe supersession.
* Post compares the original baseline to current changes, merges only changed
  declared boundaries and clears verification. Reread the private baseline and
  recapture changed files to reject undeclared effects, bad shapes, limits or
  generation mismatch. Close only this id. Keep the rest pending.
* Reacquire project then registry while holding transaction. Recheck active
  state, owner, resume generation, candidate schema, ignores, predecessor and
  generation, and sidecar locality. For a pending bracket publish
  `.mutation-baseline.json` first. Its sorted, ASCII-escaped, two-space
  indented JSON plus LF holds packet_generation, states and path_boundaries.
  Keys hash relative path bytes. Values hash porcelain record plus missing,
  mode, link target or file mode and bytes with NUL delimiters. Boundaries
  map hashed paths to the deepest declared owner hash. Use a UUID sibling,
  chmod 0600 and replace. Revalidate packet, encoded length (24 KiB), path
  and fresh Git ignore after opening the directory. Publish
  `continuation.json` as sorted compact UTF-8 JSON without LF, exclusive
  private sibling, flush, fsync, replace and directory fsync. Remove the
  baseline only after the last close. Registry bytes stay unchanged for
  both events. Only explicit reconciliation updates registry state and time.
  Release in reverse order.
* Only a refusal consisting entirely of `not_git_ignored` and
  `local_boundary_unavailable` counts as unavailable storage. The adapter
  blocks other checkpoint refusals and bound pre exceptions. Post observes
  without blocking. A newer orphan baseline cannot
  authorize a close. Explicit reconciliation stays in Python.

## Interactive edits on Darwin

Without sub-run or worker overrides, select one running claim with a matching
session, runtime, project, canonical evidence, generation and process owner.
An absent binding generation denotes zero. A resume must match explicitly.
Reject duplicate ids or evidence keys, claiming rows and unproven live
peers. A running, paused or resuming peer must bind a different session.
Unrelated terminal history does not need a surviving preflight. Repeat the
proof under project then registry locks, comparing only the selected claim.
An adoption marker or pending handoff cannot grant interactive admission.

* Codex applies the existing whole-patch and settled-packet checks. Repeat
  the target and binding checks at delivery before any activity write.
  No adoption lock or mutation transaction is needed for an interactive patch.
* Claude uses the same locked close and Git snapshot as adopted callbacks.
  Match each operation by its digest. Require distinct ids accounting for
  the entire outstanding count, and distinct ordinary file boundaries.
  Keep their original order, even when several ids name the same file.
  Merge every changed declared file and remove only the matching id.
  Drop the count at one and clear pending at zero.
* With siblings left, reread the ignored original baseline and restamp its
  generation. Repeat the selected claim and target checks before the first
  write. After replacing the sidecar, reopen the directory, repeat Git's
  packet ignore check and revalidate the claim and files again. A failure
  here leaves an orphan for reconciliation and cannot invoke Python.
  The last close removes the sidecar after replacing and syncing the packet.
  An inconsistent boundary map, including a second pre that adds a boundary
  missing from the original clean state, goes to Python before any write.

## Adopted edit callbacks

With a sub-run override, require an already adopted, generation-one sub-run on Darwin.
Match the exact canonical cwd, runtime, session, preflight, binding marker,
owner receipt, live ancestor PID and birth token. Require a born loose branch,
ordinary files, no sparse or nested checkout, no unresolved handoff and no
foreign path claims. Check actual Git and state files again across the reads.
Missing, busy or redirected locks and unsupported shapes replay the full event
before output or writes. No handoff, registry update or denial is native here.
The selected row need not be last. Verify unique ids and canonical keys
for the same project. Only completed, cancelled or failed siblings qualify.
With no worktree policy file, require a linked topic checkout and the full
workflow entry checks. Never infer an entry waiver.

* For a Claude opening, require a direct binding and owner receipt. Read
  both under the project and registry locks, release the pair, then take
  the existing owner lock before the transaction. Repeat the proof on
  every admission check, including after the last Git command. Release
  the owner lock before any retry. The interruption rule below applies.

* `claude_post_active.rs` accepts a matching pending Edit or Write,
  including failure notifications. Resolve under project then registry locks.
  Check the adoption lock and packet ignore, take the transaction lock and
  repeat the locked proof. Under that transaction read both fresh ignores,
  the private predecessor and its baseline. Require a canonical v1 packet
  with simple work, the exact binding digest, relative target and tool digest.
  Check the ordered gates and latest results. Apply the same sibling rules as
  interactive closes. Incomplete operation identities, nonempty
  verification or remaining work, rename, deletion, unproven filename or
  unsupported status requires Python.
* A final close uses nine Git processes, or twelve with a distinct rules
  checkout. A shared close rereads the ignored baseline once more.
  Bracket the immutable-OID diff and the rules snapshot with fresh porcelain
  and Trace2 root checks. Use optional locks off and disable automatic index
  refresh on diff. A stat-only rescan can otherwise rewrite the Git index
  during a decline. Require the scan count to match tracked worktree changes.
  Reread the ignored baseline and recapture dirty state. Reacquire project
  then registry, recheck the predecessor and repeat the ignore lookup after
  opening the private directory. Read the selected claim again after the last
  Git call. Reject changes to the target, Git metadata, ledger or packet.
  Publish in the order above, with no replay after exclusive sibling creation.
* `pretool_edit_adopted.rs` extends Codex patch admission under the existing
  project and registry locks. Try the owner and transaction locks without
  waiting in reverse order. With settled delivery, inspect up to 8 MiB of
  quiet transcript tail. An unanswered boundary is safe only with an empty
  before list. Recheck the claim and every target immediately before delivery
  or activity effects. A completed Codex rebind needs a placeholder
  matching the marker, the same transition in the bound preflight and
  two valid receipts naming the actual session. A direct binding must
  have neither the transition nor the second receipt. Codex has no paired
  post-edit hook.

## Interruption rule for Claude PreToolUse Edit and Write

Only this callback can return the original event to Python after a write.
It must reach a state Python can itself leave when interrupted at that
point. A fresh Python invocation must behave exactly like a retry after the
Python interruption, including output, status, file bytes and permissions.
No other pre-tool gate or post observer inherits this exception.

1. `pretool_edit_open.rs` proves a single matching live session and owner
   under project then registry locks. Check all live bindings and compare
   only this run on reentry. Decline pending adoption, ambiguous peers, unsupported
   policies, missing locks and any input requiring a message. Under the
   separate delivery lock, require a settled marker and a quiet transcript
   tail. Preview the offset without advancing it. Check the writable route,
   checkout, branch, workflow entry, budget, target and activity destinations.
2. `claude_edit_checkpoint.rs` previews the transaction with no writes.
   Require private storage and a canonical packet in scoped, acting,
   reviewing or done phase with the
   exact preflight binding, a known work schema, no pending edit or orphan
   baseline, valid counters and a matching gate ledger. Preview both ignore
   paths together. Independent project and rules previews may overlap.
   Each brackets its reads with status. Repeat the nested snapshots on
   the write path and require identical observations. Python resets the
   packet phase to acting. A previous reviewing or done phase grants no
   authority to reopen a terminal run.
3. Release the transaction before delivery. Recheck the source and binding,
   then recompute the offset under the delivery lock and replace it only
   when it matches the preview. Release delivery, recheck read-only status,
   isolation and entry, and append the budget line for an uncounted new
   source. Resolve the session again at the gate and adapter boundaries.
4. Ask Git about the packet before the transaction, then again after the
   owner check under the transaction. Rebuild the snapshot and candidate,
   reacquire project then registry, check both ignored paths and compare
   the predecessor and generation. Replace the baseline. Reopen the private
   directory, set its mode, and ask Git about the packet a fourth time.
   Reread the selected claim **after the last Git call**. Python alone
   does not repeat that check. Publish the packet, release the locks, touch
   activity and append the project only if still missing from the index.
5. After the offset, wait out brief lock contention. A failed operation or
   changed claim, policy, generation, target, HEAD, index or ignore result
   unwinds the locks before replay. Rust emits nothing. Python can replace
   the offset, recognize a counted path, recover an orphan baseline and
   recognize the same pending operation by tool id. Activity is an empty
   marker and the project index checks membership before append. Only
   Python can deliver a newly due note or deny on a changed rule.

## Measurement and interruption checks

### Worker openings and patch targets after 6948cfc1

On macOS ARM64, repeat the interactive selection below and the 83 HQ
Claude inputs at the 2026-12-29 13:37:24 UTC cutoff. Use current surviving
records for those runs. Relocate inputs into isolated homes, alternate
interactive layouts and use linked worker checkouts. Restore the selected
running owner, controlled target bytes and quiet transcript. Preserve
missing policy, packet and delivery files. These copies cannot recover
the precise historical checkout or competing writers.

Alternate baseline and candidate releases at the same paths. Count native
exits separately with a failing interpreter. Compare exit, stdout, stderr,
file modes and bytes with Python after normalizing generated UTC stamps.
All 154 openings and patches matched. All 28 declines left state unchanged
and passed the exact input to Python. Medians include declines.

| PreToolUse | Calls | Old native | New native | Old ms | New ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| HQ Claude | 83 | 0 | 65 | 401.88 | 259.24 |
| Interactive Claude | 41 | 31 | 37 | 278.63 | 269.92 |
| Interactive Codex | 13 | 3 | 7 | 239.85 | 22.57 |
| Additional HQ Codex | 17 | 0 | 17 | 239.43 | 21.86 |

The original 17 HQ Codex ids were unavailable. Keep their earlier 6/17
result separate. Select 17 more literal patches from surviving owned
sessions in the same 45-day interactive window, newest first, up to eight
per checkout, with generation one and owner receipts. Thirteen had
completed a rebind. Four were direct. One needed a context line before
the changed hunk. No Codex post callback is registered.

* HQ Claude previously declined on the sub-run environment. Ten targets
  were outside the checkout, two in local state and six more had blocked
  history outside the adopted claim proof.
* Interactive Claude gained five reviewing or done predecessors and a
  Swift filename with a single plus between identifiers. Keep three
  missing delivery markers and one internal state target in Python.
* Interactive Codex previously rejected six absolute targets, three
  target suffixes and a paired add. Five of the six lacked a packet.
  The remaining run had an unsupported effect. New target checks cover
  C# and shader files, Ruby updates and paired shader metadata.
* The 31 interactive Claude calls native on both sides took 275.20 and
  269.81 ms median wall time. Five completed instrumented openings with
  separate rules had 17 Git processes each. Median summed process times
  were 142.34 ms for eight status calls, 40.87 ms for four diffs and
  40.78 ms for five ignore checks. Preview work overlaps. The 32 flock
  calls took 0.033 ms in total at the median. Retain all Git questions.
  Each snapshot needs both ends of the status bracket. The live reads
  follow a lock release and the delivery write. The four live ignore
  checks span lock acquisition, owner checks and baseline publication.

For post callbacks, open each bracket with Python when applicable.
Both releases completed 40 of 41 interactive closes and 65 of 83 worker
closes. All 124 candidate results matched Python. On the 261 recovered
inputs, native completion rose from 139 to 214 (+28.74 percentage points).
Even charging the baseline all 17 unavailable inputs and the candidate
none gives a lower bound of +20.86 points over 278. Including the separate
17 worker patches instead gives 139 to 231 of 278 (+33.09 points).

`test_native_claude_worker_edits` repeats the interactive interruption
matrix with the owner lock. `test_native_pretool_patch_extensions` changes
receipts and targets during delivery and interrupts or reports errors
after offset, activity and project index writes. Only the Claude opening
can replay after a write. No installed runtime or Linux acceptance.

### Interactive Claude openings after 316dd4cf

Use the same cutoff and selection as the 41 Claude calls below, 38 Edits
and three Writes. Copy recorded inputs, binding and ledger fields and
surviving packet state into isolated homes. Rebind the project and owner,
relocate targets and alternate primary and linked layouts. Use controlled
file contents and a quiet transcript. Preserve absent delivery markers.
These are local macOS ARM64 replays with reconstructed checkout state.
No installed or Linux acceptance.

Alternate the two release launchers on the same absolute paths, restoring
files between calls. Use a failing interpreter separately to distinguish
native exits from exact replay. The baseline replayed all 41. The new
release completed 29 Edits and two Writes in Rust (75.61%). All 41
matched Python on exit status, both streams, file modes and bytes after
normalizing UTC timestamps. Each of the ten replays left state unchanged
before entering Python.

| Calls | Pairs | Baseline median ms | Candidate median ms | Reduction |
| --- | ---: | ---: | ---: | ---: |
| Completed in Rust | 31 | 429.93 | 300.24 | 30.16% |
| All, including Python | 41 | 424.81 | 307.23 | 27.68% |

| First exclusion or completed step | Calls | Action |
| --- | ---: | --- |
| Project state or unsupported target grammar | 1 + 1 | Replay before delivery |
| Missing delivery marker | 3 | Let Python decide delivery |
| Unsupported predecessor phase | 5 | Replay before offset replacement |
| Settled delivery, writable admission, budget and transaction proved | 31 | Offset, optional new-file line, baseline, packet, activity, project index |

`test_native_claude_open.py` checks generated inputs, lock contention,
moving Git answers and final claim races. `test_native_claude_open_retry.py`
compares each of the six completed writes to a Python process killed
at that point and retried. Change the selected generation or another
session, report an error after success, and verify lock release and
unchanged stdin on retry. Check that a newly protected branch denies and
a new compaction delivers just one note. Interrupt individual filesystem
operations as well. A private random temporary can survive SIGKILL, so
check its name separately from the recovered durable state.

### Interactive edits at 2817a0d3

On macOS ARM64, screen the previous 45 days ending 2026-12-29 15:14 UTC.
Read 45 Claude and 59 Codex session logs with surviving non-HQ bindings.
Match unique calls in the recorded run interval by session and checkout.
Use literal patches only. Of 240 matches, exclude 20 generation conflicts
and 136 outside the bound checkout. Cap each checkout at 32 calls per
runtime and each runtime at 60. The resulting 54 edits span seven
sessions, nine runs and six checkouts. There is no Codex post callback.

Replay the same inputs with relocated targets, matching registry snapshots,
preflight and ledger data, isolated homes and a test process owner. Alternate
primary and linked checkouts. Reopen the selected row as running, use a
quiet transcript and controlled file bytes, and open each local Claude
bracket with Python. Historical contents, permissions and the precise time
of past ownership changes are unknown. These are local replays.

The baseline completed zero of 95. The first exclusions for Claude pre were
target grammar (8) and required workflow entry (33). Claude post reached
the state path refusal (1) or only had an unbound observer (40). Codex pre
first declined absolute names (6), add syntax (1), target grammar (3) and
registry history (3). The design could cover at most 43 of these calls.

Instrumented Python medians in ms from five Claude pairs and three patches
are below. Startup includes interpreter entry and shutdown outside the
instrumented interval. Git counts include a separate rules checkout.

| Stage | Wall | Git calls | Git | Lock wait | Startup |
| --- | ---: | ---: | ---: | ---: | ---: |
| Claude pre | 516.03 | 10 | 190.61 | 0.05 | 39.57 |
| Claude post | 486.70 | 12 | 205.04 | 0.03 | 37.69 |
| Codex pre | 290.31 | 0 | 0 | 0.03 | 37.36 |

An isolated eight-pair Python experiment deferred the resume module during
Claude pre. The median changed by less than one percent on a busy host.
Keep the reference unchanged, including its post-write refusal path.

Alternate the baseline and candidate release launchers on restored inputs.
Check native completion separately with a failing interpreter. Wall medians
in ms cover the completed pairs. System load varied during these runs.

| Stage | Native / calls | Baseline | Candidate |
| --- | ---: | ---: | ---: |
| Claude pre | 0 / 41 | — | — |
| Claude post | 39 / 41 | 1177.53 | 476.28 |
| Codex pre | 3 / 13 | 591.76 | 35.77 |
| Combined | 42 / 95 | 1134.24 | 465.96 |

Coverage was 44.2 percent with a 58.9 percent median reduction for those
calls. One ordinary Edit replayed once and completed on repeat. Its first
decline cause was not captured. Keep the original denominator.
Compare exit status, stdout, stderr, file modes and bytes against Python,
normalizing wall-clock fields only. No mismatches. Generated primary and
linked states cover resumed claims, peer transitions and reordered closes.
The crash checks interrupt six final-close and nine shared-close steps
and retry with Python. No Linux or installed runtime acceptance.

### Own running session at 37298a8c

On macOS ARM64, screen up to 200 recent local session logs per runtime,
cap each checkout at 60 calls, deduplicate and match live registry sessions.
Exclude dynamic or ambiguous patch expressions. Freeze the selected IDs by
digest. Bind copies to temporary linked worktrees and isolated homes. Reuse
the tool inputs with relocated targets, current matching records and a local
test owner. Reconstruct one pending operation per direct Claude target with
Python, controlled before/after bytes and a separate rules checkout. These
are replays, not a reconstruction of historical file contents.

At baseline the sub-run evidence override was the first replay for all
100 pre and 83 post callbacks. Ordinary matched fixture medians in ms over
12 iterations include instrumentation. Lock time measures flock waits.
Startup estimates launcher, interpreter entry and shutdown outside the
instrumented Python interval. Python imports and other logic are in total.

| Call | Count | Total | Git processes | Git | Locks | SHA-256 | Startup |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Edit pre | 66 | 513.42 | 10 | 167.04 | 0.066 | 0.143 | 55.71 |
| Edit post | 66 | 513.55 | 12 | 179.41 | 0.032 | 0.110 | 58.36 |
| Write pre | 17 | 501.86 | 10 | 150.18 | 0.073 | 0.133 | 54.06 |
| Write post | 17 | 504.93 | 12 | 166.83 | 0.034 | 0.098 | 52.34 |
| apply_patch pre | 17 | 296.65 | 0 | 0 | 0.035 | 0.037 | 48.88 |

Weighting those ordinary costs by frequency gives 47.46 s before and
42.48 s after. The larger pool improved by only 6 of 100 calls. Claude
opening still has the post-publication check above. For Codex, four
targets were nonordinary, three had empty hunks and four lacked settled
delivery. Within Claude the post side had the higher estimated cost.

Alternate the old and new release launchers, restore identical state and
check native completion with a failing interpreter. For each completion
compare the original Python exit code, both streams, bytes and modes at
the same clock instant. There were zero differences. Medians in ms below
cover the completed pairs. The baseline completed none in Rust.

| Call | Rust / total | Wall before | Wall after | CPU before | CPU after |
| --- | ---: | ---: | ---: | ---: | ---: |
| Edit post | 60 / 66 | 492.66 | 245.35 | 484.57 | 211.33 |
| Write post | 9 / 17 | 521.66 | 235.99 | 504.54 | 221.35 |
| Claude post | 69 / 83 | 494.57 | 243.86 | 486.01 | 212.26 |
| Codex patch pre | 6 / 17 | 279.36 | 27.12 | 271.22 | 24.42 |

Ten Claude targets were outside the project and two in project state.
Two other declines were transient. Both completed on repeat. Keep the
original denominator and timings. The exact cause was not captured.

As a separate warm-cache control in a primary checkout, use the unmodified
interpreter path and 18 alternating pairs per callback. Claude post wall
fell from 192.18 to 137.63 ms and CPU from 168.95 to 98.57 ms. Codex patch
wall fell from 111.05 to 23.88 ms and CPU from 104.57 to 21.42 ms.

Shuffle generated operations with seeds 37298 through 37301 in primary and
linked checkouts. Compare 36 closes including stat-only Python refreshes and
16 patches, with eight peer or repeat controls. Separately inject one of nine
peer changes just after each of the nine Git reads. Change the target, HEAD,
ref, Git index, ignore file, running state, owner receipt, sidecar or packet.
All 81 declined before writing. Updating unrelated completed history at the
last read still allowed the native close.

In a disposable instrumented copy, terminate after packet sibling creation,
write, fsync, rename, directory sync and baseline removal. For Codex stop
after words creation, write and rename, activity directory creation, open
and truncation, project index directory creation, open and append. Compare
interrupted bytes and modes and retry through Python. All 15 states matched,
including the leftover baseline after replacement and before unlink. No
installed or Linux acceptance.

### Earlier unbound observations with a surviving edit marker

After a completed or cancelled run, a marker can coexist with another
session's running claim. For ordinary direct Edit and Write targets, repeat
the locked history and path checks across source validation. Require the
independent active binding lookup to find no match. At `f269c2d0` a matching
session on a failed row also forced replay. This path has no checkpoint, registry
or marker write. The source-scan test changes ownership, finishes a peer,
introduces a path claim and swaps a symlink at that boundary. The launcher
test compares Python output and state with seed 192024.

On macOS ARM64, replay 179 local calls from 12 checkouts against the release
at `d7f4ae36` and this change. Use one frozen set of relocated registry,
run, delivery, marker and transcript snapshots, mirrored target presence
and alternating pair order. Only literal Codex patches qualify. These are
current checkout observations, not reconstructed historical permissions.
Times are median milliseconds through native exit or a trapped interpreter.
They exclude Python execution and do not establish end-to-end speedup.

| Callback | Native before | Native after | Wall before | Wall after |
| --- | ---: | ---: | ---: | ---: |
| Claude pre | 0/120 | 0/120 | 17.75 | 17.48 |
| Codex pre | 0/59 | 0/59 | 25.20 | 25.44 |
| Claude post | 10/120 | 16/120 | 17.32 | 19.83 |

All six additional observations had peer activity. Active checkpoint
transitions still require Python. A separate diagnostic changing only
matched generation-one bindings to generation zero and refreshing their
packet digests left all 20 Codex calls in replay. Keep the existing gate.

### Linked edits with failed history

A failed run may retain a pending edit. Python selects only running, paused
or resuming bindings on post-tool lookup. The failed packet cannot receive
a close, even if its session and operation match. Keep pre-tool admission
and recovery in Python. For a marked Edit or Write, `claude_post_failed.rs`
checks every unfinished binding under the existing project then registry
lock, releases both for source validation, requires the independent active
lookup to find no match, then repeats the locked proof. It accepts an
ordinary linked checkout with one other running session and a matching
failed row, or failed and terminal history with no live row. Retired
preflights may be absent. Their keys and paths still have to match. Leave
claims, uncertain bindings and unsupported layouts to Python. There are
no writes, Git commands, marker updates or decisions to allow an edit.

#### Git process trace

Compare fresh Python callbacks at `6847a0db` on macOS ARM64 in a linked
checkout P with separate rules checkout R. Nine interleaved trials in
shuffled situation order. Each cell gives median elapsed / child user
plus system CPU milliseconds, from process creation through wait. The
operands C and B are absolute paths to `continuation.json` and
`.mutation-baseline.json` in the registered run directory.

| Code | Exact Git arguments |
| --- | --- |
| I | `check-ignore -q C` or `check-ignore -q B` |
| J | `check-ignore --stdin -z` with C or C then B, each NUL terminated |
| S | `status --porcelain=v2 -z --untracked-files=all --branch --no-ahead-behind` |
| D | `diff <opening-oid> --binary --no-renames --diff-filter=a --no-ext-diff --no-textconv --` |
| U | `status --porcelain=v2 -z --untracked-files=all` |
| T | `rev-parse --show-toplevel` |

Read down each column for one callback. The first check precedes the
transaction lock. X means the checkpoint transaction.
L means project state then registry.

| Git call | Locks | Own pre | Own post | Fact and consumer |
| --- | --- | ---: | ---: | --- |
| P I C | none | 21.11 / 10.92 | 20.91 / 11.21 | Refuse non-local storage before creating a lock |
| P J | X | 16.03 / 10.82 | 24.31 / 12.34 | After waiting and reading owner, verify predecessor C and post baseline B |
| P S | X | 21.82 / 13.37 | 23.69 / 12.32 | Root via Trace2, HEAD and dirty records for fingerprint and post scope |
| P D | X | 23.54 / 12.89 | 20.62 / 12.31 | Hash tracked changes against the observed object |
| R S | X | 22.70 / 14.52 | 23.02 / 13.29 | Independent rules root, HEAD and dirty records |
| R D | X | 19.49 / 11.82 | 24.79 / 12.11 | Bind rules contents to their own object |
| R S | X | 21.43 / 13.43 | 22.16 / 14.19 | Retry if rules HEAD or signature moved during diff |
| P S | X | 25.73 / 13.96 | 26.93 / 13.20 | Retry across both roots, use closing records for pending baseline |
| P I B | X | – | 17.31 / 11.08 | Reopen baseline after drift and ledger reads for scope validation |
| P U | X | – | 17.74 / 11.85 | Reject newly undeclared changes against the reread baseline |
| P J | X L | 17.21 / 10.91 | 18.96 / 10.12 | After relocking and checking ownership, verify C and any new B |
| P J C | X L | 21.36 / 11.17 | 17.11 / 10.18 | Recheck after baseline publication and private directory open |

The 10 pre and 12 post calls took 226.33 / 128.14 and 262.57 / 144.27
in aggregate medians. The two statuses bracket intervening reads and
possible changes. Post scope needs a fresh observation even after a clean
closing status. Sharing a long-lived `check-ignore --stdin -z` child across
reads returned a stale positive after force-staging a previously ignored
file. A fresh process rejected it. The unchanged Python already batches
same-window ignores and uses one status for root, HEAD and file records.

Empty history and completed history with a failed peer took zero Git
processes on both callbacks. With another session running and this
session's failed run, post also took zero. The pre fixture refused resume
of a stopped v1 run. Its ten reads took 197.89 / 128.91 in aggregate.
The first nine run outside the registry locks. P I C (19.83 / 12.37)
checks the candidate. P T (18.41 / 11.61) and R T (18.20 / 10.65) select
the capture roots and determine if one snapshot can serve both. P S, D, S
(20.65 / 12.10, 17.74 / 12.19, 20.94 / 13.06) and R S, D, S
(20.69 / 12.65, 16.50 / 11.83, 20.14 / 12.44) independently bracket the
two drift fingerprints. P I C (17.76 / 11.62) checks the packet again
under project then registry lock before reserving the run. A successful
resume can involve further reads and writes.

#### Recorded post-tool replay

Sample the latest 200 local Claude session files, deduplicate tool IDs
and cap at 40 edits per surviving checkout, 120 total. Replay copied
events through both release launchers with a trapping interpreter.
Mirror marker, lock, registry, preflight, continuation, sidecar and
target presence, relocating absolute paths and refreshing corresponding
project and binding hashes. Retain linked metadata and the current loose
branch. Keep external targets outside. Compare every newly silent result
against forced Python from the original tree, including both streams,
exit status, file modes and bytes. These are present-day bindings.
The 16 native events in the earlier sample came from a different snapshot.

| Snapshot on 2026-12-29, 8 checkouts | Events | Native at 6847a0db | Native after | Differences on new admissions |
| --- | ---: | ---: | ---: | ---: |
| Matching running session | 39 | 0 | 0 | – |
| No running session | 26 | 0 | 16 | 0 |
| Another session running | 55 | 0 | 43 | 0 |
| Total | 120 | 0 | 59 | 0 |

#### End-to-end timings and adversarial checks

Measure 24 interleaved release pairs per row after warmup, alternating
order, shuffling situations with seed 6847. Use fresh stable launcher
processes in auto mode including Python fallback. Times are median ms
on the shared Mac. A ten-pair pilot showed the same two post gains
and noisy results elsewhere. The empty case has no registry rows.
No running session means a completed row and a failed peer.

| Situation | Callback | Wall before | Wall after | CPU before | CPU after |
| --- | --- | ---: | ---: | ---: | ---: |
| Own running | Pre | 548.77 | 602.06 | 325.90 | 310.92 |
| Own running | Post | 622.76 | 592.64 | 328.57 | 327.77 |
| Empty | Pre | 163.04 | 196.97 | 124.04 | 128.98 |
| Empty | Post | 153.94 | 162.27 | 109.25 | 112.55 |
| No running session | Pre | 220.72 | 190.78 | 128.98 | 126.40 |
| No running session | Post | 162.40 | 42.22 | 113.65 | 27.30 |
| Running peer and own failure | Pre | 513.93 | 547.62 | 304.55 | 297.53 |
| Running peer and own failure | Post | 159.15 | 37.77 | 109.50 | 26.79 |

The two new post paths saved 74% and 76% wall time. No speedup is
established for an active checkpoint, empty history or pre-tool admission.

For the separate local comparison, freeze the Python clock and UUID
sequence, compare the release launcher to forced Python from an archive
of `6847a0db`, and restore the same file bytes and modes at the same
paths between runs. Exercise a Korean target and combined staged,
unstaged, renamed, deleted and untracked changes. At each of 9 pre and
11 post Git process gaps inject a same-file edit, ref advance, branch
switch, generation change, finish or unrelated registry append. Defer
registry changes inside the final critical section until unlock. Compare
both streams, status and filesystem after each callback. Exit immediately
before and after each baseline and packet replacement and baseline unlink,
then compare recovery including leftover siblings. All 120 changes and
eight exit points matched. The committed launcher cases in
`test_native_claude_failed_edits` use seeds 19421 and 19422. The Rust
source-scan test changes live ownership, registration and checkout state
while the initial locks are released. Installed and Linux checks remain open.

### Earlier patch measurements

The 48-hour local sample contained 1,775 code-mode calls mentioning the patch
tool, including 840 apparent single updates and 626 of those with eligible
extensions. These syntax counts cannot establish runtime eligibility. On a
synthetic busy checkout the Python patch path resolved the session four times.
Claude pre and post started seven and nine Git processes respectively with a
shared project and rules root. The reads straddle locks, Git observations and
publication. They remain in place.

On macOS with Python 3.9.6, compare the stable launcher in auto mode at
`4efaca77` and with this change. Each row has 24 serial release pairs in
balanced randomized order with warm bytecode. Measure wall time and child
user plus system CPU in milliseconds, including process startup. Each repeat
starts with an existing marker and index, a zero offset and a complete quiet
transcript. The larger case adds 48,000 bytes to preflight. Each result
matched forced Python output and state.

| Synthetic rows | Wall before | Wall after | CPU before | CPU after |
| --- | ---: | ---: | ---: | ---: |
| 1 | 164.073 | 40.163 | 142.152 | 31.465 |
| 10,000 | 202.108 | 47.043 | 149.236 | 29.651 |

Use the release launcher with `test_native_pretool_patch` and the existing
edit, patch target and continuation suites. The explicit macOS module
`native_pretool_patch_interrupt` compiles a temporary C fixture with `cc`
and loads it only in the private native child. Run it in the build lane with
`PYTHONPATH=scripts:tests python3 -B -m unittest native_pretool_patch_interrupt`.
It sends SIGKILL after each of ten first-use and four repeat filesystem
effects. After each interruption check the packet, registry and absence of a
baseline, retry through the stable launcher and compare all state with Python.
The fixture also checks a terminal run past the final effect. This evidence
covers the private macOS checkout. Installed and Linux behavior remain open.

## Several updates

For 48 hours ending 2026-12-27 06:09:51 UTC, count only operation markers in
local Codex run records. Collapse repeated call IDs (207 copies). Hook logs
did not give separate file counts. Of 1,684 code-mode calls with the patch
tool marker, 816 had one update, 341 several updates, 200 only adds (198
single), 3 only deletes, 0 only moves and 234 mixed operations. Leave 90
uncertain calls unclassified. A move counts with its source. These are
syntax counts, with no inference about paths, state or eventual permission.
The 341 calls ranged from two to eight updates, with 201 pairs. Use two
existing files as the primary case. A second file with another hard link
must force raw replay even after the first passed its filesystem checks.
Kill the launcher at the replay pipe write, restore the second file and check all
first-use interruption points and retries against forced Python.

Against `23159a8f`, repeat the 24-pair procedure with a 6.96 MB synthetic
session, a settled marker about 210 KB behind and a words offset about 6 KB
behind. Compare full output and state each time. Check replay in the old
release and Python-free completion in the new one with a failing interpreter.
These runs include contention on the build host.

| Files | Wall before | Wall after | CPU before | CPU after |
| --- | ---: | ---: | ---: | ---: |
| 2 | 330.219 | 62.279 | 121.687 | 27.982 |
| 8 | 432.389 | 62.067 | 126.625 | 28.384 |

For a single add against `10868cbf` in the same synthetic session, the
24 interleaved release pairs took 163.566 and 40.066 ms wall, 117.139 and
29.181 ms CPU. The reference replays, while the new release completes
with a failing interpreter. Check the ten first-use interruption points
and verify that the requested file stays absent even after recovery.

## One add with several updates

Of the 234 mixed calls, 211 had one add and at least two updates without
other operations. The two largest sequences started with an add followed
by three updates (79) or four updates (56). Prove the add's absence and
each update's existence separately. A failure on the second or last file
must replay every section together, without changing the delivery offset
or recording activity. A successful callback still prepares a single set
of records. Test an interruption after each first-use effect and compare
the recovery state to forced Python.

Against `57b47d4e`, use the same 6.96 MB session and 24 interleaved
release pairs per sequence. Both requests replayed in the old release
and finished in the new one with a failing interpreter first on PATH.
Each trial matched the output and state of forced Python.

| Operations | Wall before | Wall after | CPU before | CPU after |
| --- | ---: | ---: | ---: | ---: |
| Add, 3 updates | 242.779 | 58.361 | 129.183 | 26.723 |
| Add, 4 updates | 301.725 | 73.207 | 131.135 | 30.739 |
