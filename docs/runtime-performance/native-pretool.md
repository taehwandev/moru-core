---
keyflow_id: sys_runtime_native_pretool_result
status: review
type: ai-generated
---

# Native plain-query pretool callbacks

The initial experiment below is retained for its exact artifact. The
[cache compatibility correction](native-pretool-cache-compat.md) records the
subsequent installed-source failure, regression repair and matching new timing.
The later [file-query extension](native-pretool-files.md) adds bounded file
inspection forms while retaining this original Git/pwd experiment.

## Decision and scope

Serve repeated plain queries for both Claude and Codex pretool callbacks in
the existing Rust launcher. Inventory units 20 and 24 are **partially converted**:
complex commands, writes and unsupported compatibility conditions retain the
Python gate. This does not remove the whole product's Python dependency.

Registration establishes a frequency proxy: pretool callbacks run for matching
tool uses, prompt delivery per prompt, and Stop at turn end. The existing native
statusline serves redraws. No real session history or invocation counters were
collected; this is not a measured live call-count ranking.

The Codex status-query workload improves median wall time 69.3%, CPU 70.7% and
process maximum RSS 89.4% below. Both aliases serve supported queries with Python
and Git absent from PATH. The callback classifies the command, never executes
it, and silently defers to the provider's native permission flow.

## Contract and ownership

`pretool_query.rs` accepts a finite ASCII grammar: `pwd`; selected `git status`,
`diff`, `rev-parse` and current-branch queries; and optional unquoted absolute
`git -C`. Quotes, shell syntax, assignments, executable-path variants, extra
flags and operands select compatibility. `git diff --stat --output=x` cannot
use the native return.

`pretool_process.rs` handles original JSON and replays received stdin bytes once
for unsupported input. `pretool_guard.rs` verifies the same valid source root,
supported environment, executable/launcher resolution and a build-time snapshot
of all **329 runtime Python sources and seven source directories**. Hashing
streams through a 16 KiB buffer; sorted membership checks detect new sources.
Sourceless bytecode, extension shadows, changed/missing files and unsupported
state/project override paths select Python. No decision is cached across calls.
Known developer cache directories are excluded by one shared build-time list;
unknown directories and cache-named directory symlinks still select compatibility.

A full bounded code snapshot replaces an initially considered eager-import
graph: static imports alone do not account for lazy imports called during
module initialization. The snapshot covers Core code, not `.moru` history,
user repository files, usage databases or a search index. Its cost is included
in the benchmark. Source updates need a matching build for the native path.

`pretool_transcript.rs` now resolves the exact-command Codex workdir before
query scope and filesystem checks, as described below. It reads at most the
runtime-provided 512 KiB tail, retains nothing, and selects Python for uncertain
records, unsupported escapes, NUL paths and unusual line separators. Only
synthetic transcripts were used in checks.

Build-time `pretool_contract.py` emits the snapshot without importing policy.
Shared `native_source_inputs.py` owns builder/installer/bundle input enumeration;
receipt validation reads candidate code as data rather than executing it.
One cached `sha2` dependency and locked transitive crates were added. There was
no download, paid call, service or daemon. The existing
`MORU_LAUNCHER_BACKEND=python` rollback remains available.

## Exact-command workdir normalization

The old native path checked file operands against the hook payload's cwd before
consulting the selected Codex call. A file existing only in the call's workdir
therefore replayed Python unnecessarily. Before this change, the real generated
callback returned 127 with an empty PATH for both classic JSON and code-mode
calls, while the Python reference returned silent success.

The Rust resolver now supplies the effective cwd to the entire existing query
scope before file, Git, producer, filter and consumer shadow checks. It matches
only the newest bounded call and exact command. Duplicate matching calls must
agree on workdir; ambiguous, missing and relative workdirs retain the reference
scope. An explicit absolute `cd` still overrides that scope. The process's real
cwd remains a separate shadow context, and Claude does not adopt Codex metadata.
Unsupported records preserve original received bytes for one Python replay.
Source-integrity checks establish the Moru rules root, not project authority.
Writes still replay the existing project-specific Python policy.

Verification covers 43 distinct Python tests, two Rust property tests and eight
fresh relocated debug-fixture callbacks with Python and Git absent from PATH.
The cross-project test registers writable project A and read-only project B for
the same session; a mutation recorded for B produces B's read-only denial rather
than borrowing A's authority. All 589 bound runtime-source hashes and four actual
runtime/config file hashes matched after checks. The temporary fixture's missing
Git ignore/setup was corrected before that authority test passed.

A separate Codex source reviewer caught raw control characters that strict JSON
decoding rejects even inside code-mode values. The resolver now replays at the
first invalid value; escaped classic JSON remains supported. The reviewer
rechecked this fix and ordering only; this is not AGY/Claude review. No timing,
Linux, release artifact or installed-runtime acceptance is claimed. Units 20 and
24 remain partial, including unsupported metadata and full mutation policy.

The source-only integration recheck includes concurrent harness commit
`522aabf2`: all 43 focused Python tests and eight relocated callbacks passed
again with a newly bound 599-source debug fixture. Its five newly introduced
Python support files remain explicitly unmigrated in the ledger, including the
observed-review trace-export CLI under review tooling and dispatch process
completion/lifetime helpers. This does not attest the whole harness or retire
any Python source.

## Verification and review findings

**303 unique Python tests and nine Rust tests passed** across the focused
suites. Unchanged passing selectors were reused; one command did not run all
checks together. Coverage includes generated entrypoints, Unicode/space cwd,
Codex function/custom-call transcripts, no-Python/Git execution, exact
exit/stdout/stderr parity, malformed inputs, writes, rejected neighbors,
source/root changes, opaque module shadows, source enumeration, statusline,
legacy launcher, build and portable-bundle compatibility.

A separate same-runtime reviewer found a real parity gap: an invalid
`MORU_STATE_HOME` could make Python emit an internal-error warning while native
returned silently. The reproducer failed before guard repair. Repaired tests
require observed baseline parity and proof of Python fallback. The reviewer
also identified sourceless/extension module shadows; directory validation and
an explicit `.pyc` fixture cover that class. This is a second execution
perspective, not independent-model or external-provider evidence.

Early assertions assumed a specific symlink loop or shadow always caused a
warning/failure. Actual Python behavior did not support that assumption in
every fixture. Checks now require exact baseline parity plus fallback proof,
without inventing a diagnostic. A sandbox restriction on `ps` was resolved by
rerunning only the owned-process cleanup selector with process-metadata access;
it passed. No production policy was weakened for a test.

## Controlled measurement

Rust 1.94.1, Python 3.9.6, macOS 27.0.1 arm64. The same generated temporary-home
callback and source run in `auto` and forced `python` modes. Each workload has
24 balanced randomized AB/BA pairs, prepared isolated bytecode, warm filesystem
and an unreserved host. The 90-second budget includes setup; the run took
15.42 s. The driver runs children serially and checks exact silent success.

macOS `/usr/bin/time -l` records per-process maximum RSS bytes. Child-resource
deltas measure CPU; elapsed time includes the identical wrapper overhead.
Partial samples survive failure/budget exhaustion. Final source, utility and
binary hashes all matched the report. There was one completed bounded timing
run, without retrying to select a desired result.

Each cell is Python → Rust/auto, milliseconds:

| Callback | Wall median | Wall p95 | CPU median | CPU p95 |
| --- | ---: | ---: | ---: | ---: |
| Claude status | 102.759 → 30.994 | 158.165 → 63.732 | 84.064 → 24.213 | 106.528 → 33.791 |
| Codex status with transcript | 70.377 → 21.590 | 114.911 → 41.562 | 64.579 → 18.947 | 89.067 → 26.037 |
| Claude cached diff | 67.897 → 22.882 | 100.793 → 32.081 | 62.118 → 20.011 | 78.731 → 23.867 |
| Codex pwd | 65.455 → 21.084 | 70.017 → 24.207 | 60.162 → 18.352 | 64.341 → 21.431 |
| Quoted-query fallback | 66.371 → 69.182 | 74.932 → 81.070 | 61.003 → 63.474 | 66.543 → 72.001 |

Process maximum RSS, median / p95 in MiB (1 MiB = 1,048,576 bytes):

| Native callback | Python | Rust |
| --- | ---: | ---: |
| Claude status | 21.27 / 21.59 | 2.31 / 2.33 |
| Codex status with transcript | 21.66 / 21.80 | 2.30 / 2.34 |
| Claude cached diff | 21.27 / 21.52 | 2.30 / 2.33 |
| Codex pwd | 21.44 / 21.64 | 2.30 / 2.33 |

Fallback adds 2.81 ms median wall (4.2%) and 2.47 ms CPU (4.1%). Its RSS is not
compared: compatibility starts a Python child and process RSS is not a
simultaneous process-tree total. Fast native callbacks have no Python/Git child,
as separately exercised with an empty PATH. No whole-agent or concurrent memory,
token savings, cold-disk, live call frequency or cross-host speed is proven.
Rows are paired workload experiments, not a time series between workloads.

The launcher is 796,704 bytes, SHA-256
`d5f164a1db5a1b9d3bf6dd0d1bd669660c3c441763e76f144196cfd4563686ac`.
Its ignored receipt binds 355 native/build/runtime inputs. Portable packaging
uses the same source contract; no existing release asset or tag is replaced.

## Reproduction and delivery boundaries

```sh
python3 scripts/build_native_runtime.py
PYTHONPATH=scripts:tests python3 -B -m unittest test_support_native_source_inputs test_native_pretool test_native_statusline test_stable_launcher test_stable_launcher_help test_codex_exec_workdir test_native_stable_launcher test_build_native_runtime test_native_bundle test_claude_pretool_gate
CARGO_TARGET_DIR=.moru/native/cargo-target cargo test --locked --offline --manifest-path native/checkout-identity/Cargo.toml
PYTHONPATH=scripts:tests python3 -B tests/benchmark_native_pretool.py --samples 24 --budget-seconds 90
```

Process cleanup and macOS time need OS metadata access where a sandbox blocks
those read-only queries. Raw data is ignored `.moru/performance/native-pretool.json`;
artifacts/receipts are ignored `.moru/native/`. Source integration, actual local
activation and a future portable release require separate readbacks. Revert
this unit or select Python to restore legacy callbacks. The cases below extend
this earlier query path to ordinary activity on a bound run.

## Bound Bash decisions for units 20 and 24

Both aliases call `claude_pretool_gate.py`. The Codex wrapper selects its runtime.
This is the order for a bound session, including the exits a native callback
would have to rule out. A silent success leaves execution permission to the
runtime. A mutating or unknown classification alone decides no verdict.
**Text** marks checks that use only the command string or its parsed words.
For mixed steps the text-only parts are runner classification, lexical
splitting, command operators, segment precedence, removal and stage triggers,
the publication signal and the Bash firewall pattern. Applying those checks
still depends on settings, runtime or filesystem state.
The file effects column excludes diagnostic and denial records listed below.

| Step | Inputs and checks, in order | Possible result | File effects |
| --- | --- | --- | --- |
| 1. Callback | Alias, source binding, original bytes, event and tool. Python `main` reads JSON. | Native query or bound activity return, otherwise replay original input once. Blank or non-object input passes in Python. Malformed JSON warns. | Bound activity described below. |
| 2. Entry | Auto-start setting, runtime, tool, session and cwd. Clear pending output. For Codex use the newest matching execution in the bounded transcript tail. | Probe when enabled. A missing eligible writable entry can start and retry after the first decision. An active binding needs no new start. | A successful start writes workflow state. |
| 3. Process **Text** | Enabled Bash guard strips passive heredocs and checks broad process termination. | Deny unsafe termination. | None |
| 4. Runner | Unless `MORU_SHELL_RUN_DIR` is set, `agent_build_guard.shell_kind` checks words, wrappers, shell bodies, active heredocs, substitutions and queue lane. Select the shell. | Queue a denial with separate runner instructions for a single test or a queued build or suite. No elapsed-time cutoff. Continue checking the original command. | No job starts. |
| 5. Workers | Raw input, background flag, environment, session, grants and script contents. Then check leader identity and ancestor HQ ownership. | Deny hidden workers or leader operations. | None on ordinary calls |
| 6. Closeout | Hook review, finish or gate-batch target, session evidence, required documents and delivery state. Check optional scope firewall flag. | Queue missing context. When enabled the firewall buffers the inner verdict. | Delivery marker and lock possible |
| 7. `_decide` | Enabled flag, session ID, gated tool, install health and resolvable cwd. | Bypass disabled or unrelated calls. Warn on broken installation or resolution failure. | None |
| 8. `_call_scope` | Extract command, drop passive heredocs, guard label syntax, mask proven read substitutions, split operators and redirects. Check scratch redirects, leading directory change and Git `-C`. | Effective and Git working directories, tokens and simplicity. Unparsed text still participates in path and publication checks. | None |
| 9. Kind | Check typed HQ operation and receipt first. Reject unmodelled operators as mutations. Check single backup removal or split compounds, unwrap shell keywords and track possible test directories. Check PATH, trusted tools, scripts, declarations, digests and Git state. | HQ can supply its own roots. Mutation outranks bootstrap, start, runtime control and read in that order. `command_effect` refines the kind and records why an effect is unknown. | None |
| 10. Exceptions | Session and checkout state for merged worktree removal, scratch helpers and named projects. Check absolute touch, copy destination, literal heredoc and assigned targets, including parent and final links. | Reclassify removal or scratch. A complete write target can replace the launch roots. | None |
| 11. Path candidates **Text** | Whole operands, values after equals, embedded slash forms with and without quotes and escape handling. Use raw text when tokenization fails. | Include relative names and embedded absolute candidates. A slash in a relative token can produce both. | None |
| 12. Governed roots | Check the command directory and trusted read operands. Expand variables and home, inspect parents, links and nested Git or policy markers. Unresolvable targets or expansions add declared and primary roots. Apply scratch filter, remove retiring checkout, then select current and launch roots. | Preserve every governed project. The current run cannot authorize a second one. | None |
| 13. Removal | For tokenized calls check retirement proof, checkout loss, live runs, archives and exact discard grants before any root exit. | Deny loss or approve verified discard. | State lookup locks possible |
| 14. Early exits | No governed root or read verdict. Claude checks foreground CLI worker and timeout first. | Ungoverned policy or ordinary read exit. | No activity |
| 15. Read contract | Except start and runtime control, look up this session at every root. Check evidence readability, explicit read-only and route minimum effect. | Refuse writes on a read run or unreadable evidence. | Lookup locks |
| 16. Cleanup | Literal removal, move, Git recovery and archive retirement grants. Check cleanup scope, branch deletion and owned linked checkout. | Approve exact recovery or deny unsafe cleanup. | Lookup locks |
| 17. Special exits | HQ receipt, Claude foreground CLI worker, main checkout override, Control new-project and scratch helper, in order. | Pass receipt or scratch, deny foreground worker, request exceptional approval or operator decision. | No ordinary activity |
| 18. Publication syntax **Text** | Strip passive heredocs. Inspect substitutions recursively and raw command segments without redirect targets. Follow wrappers and shell payloads. Check Git push or tag, GitHub, Vercel and Apple uploads. | Depth of three or more or over four wrappers is unreadable. Only the open-run check relaxes unreadable text without a publication signal. | None |
| 19. Publication state | Apply project publication prefixes and cwd rules per root. For a publication settle this session's paused runs superseded by a later finish. | Queue settlement notes. Verified merged removal can now return approval. | Settlement may update registry and run state. |
| 20. Control | On runtime control check finish readiness against active or paused evidence and gates. Bootstrap and control check Git isolation, ordinary invocation, protected refs and hazards. | Deny early finish, explicitly approve qualifying Git operations or pass. | No Bash activity |
| 21. Isolation | Check worktree denial for every root. For start, handle help, named target, administrative or read route, then target policy and override. | Start returns separately. A permitted primary topic and a linked topic can both proceed. A linked checkout must satisfy branch policy too. | None |
| 22. Protected checkout | A primary requiring a linked checkout, protected branch or cross-checkout write invokes policy. Check declared versus default policy, where the shell stands, overrides, readable expansion, protected action, other entries, publication and remote deletion. | Approve, defer, ask or refuse. Default policy can continue to entry. Codex denies unresolved isolation. | Entry lookup locks possible |
| 23. Stage and hazards | Queue Git add or commit advice. Check live isolation and workflow requirement. Check shared Git hazards, protected remote deletion and worktree-only discard. | Without required entry return the isolated verdict. Otherwise ask on applicable hazards or continue. | Advice deferred |
| 24. Entry | Check ticket rule if a file target exists. At each root validate runtime and session, live registry claim, generation, worker binding, owner, evidence key and preflight age. Multiple active matches need a unique process owner. Check paused versus finished precedence and possible resume. | Missing, stale or conflicting evidence cannot admit an ordinary mutation. | Project state lock then registry lock per lookup. Adoption, rebind or resume can change state. |
| 25. Open or finished | With entry repeat open-run hold even for compound commands. An unreadable command elsewhere needs untouched-run proof. Without entry check finished publication, exact inputs, mismatch, unknown effect and entry remedy. | Deny an open publication, approve matching finished work, or return the appropriate refusal or operator question. | Lookup locks and possible operator question |
| 26. Budget and recheck | `_entered_mutation_verdict` checks optional sprawl, then reads the live session claim again. The new-file counter is for Write and the Claude continuation checkpoint is for edit tools. | A vanished claim returns entry denial. Skip both activity records for a subagent. | Lookup locks. No Bash budget or edit checkpoint. |
| 27. Activity | For the main session use the sanitized session ID and resolved project. | Ordinary success. Each operation handles its own OS errors. | Write the empty `.moru/claude-pretool-gate/<session>.edited` first. Append the UTF-8 project plus LF to the global `claude-session-projects/<session>` only if absent. |
| 28. Emit | Preserve a denial over runner replacement. Apply stage advice only without ask or deny. Combine notes, context and warnings. The optional firewall checks Bash secret env references after inner effects on a non-denial. | At most one JSON answer, or silent exit 0. Codex warnings go to stderr. Claude can include a system message. | Stage note marker possible. Errors and denials can record diagnostics or lessons. |

Explicit approval and plain `ask` defer silently on Codex. Claude can approve
or ask, with ordinary Git deletion left to native permissions. Operator
decisions use a Claude policy note or Codex approval state and denial until
approval. A transcript can suppress a repeated note.
A silent result alone cannot prove that the two activity files were written.

### Guards shared by Bash reads and bound commands

Both aliases screen the full command before choosing a reader or looking
up a writable run. A lookup can be a read to the kind classifier while
another Python guard follows the wrapper into its arguments. Rust defers
possible process signals, build or test invocations and foreground CLI
workers. A match replays the entire input once, including earlier stages
of a compound command. Python owns the verdict and any denial lesson.

An occurrence of `kill` inside literal `skill` can pass the signal check
only if it accounts for every normalized match and every stage starts with
a known direct program. Shells, wrappers, substitutions and uncertain quoting
still replay. A standalone dot at the end or before a separator has no
script operand. A following filename, even across a newline, still needs
worker inspection. These exceptions leave the other guards in place.

With a session ID, check the working directory selected for the callback
and up to eleven parents. The nearest regular HQ owner record can
stay native when it names a different running leader. Uncertain paths and
invalid records require Python. Bound Bash and edit paths recheck the record
under lock before recording activity. The source checks for both aliases
include the four Python guards, the leader rule and the queue classifier.

A record that names this session, under `moru_project_leader`'s exact rule,
makes it the leader. A leader's Bash call is native only with two proofs: the
silent read sequence above, and the closed grammar in `pretool_leader_shell`,
a subset of `shell_allowed`. The grammar takes plain stages joined by `;`,
`&&`, `||`, `|` or newlines, with `2>&1` and `/dev/null` redirections. It
admits listed readers and read-only Git subcommands. It takes no expansions,
globs, comments, loops, assignments, program paths or `[`. The record is read
again after the source check. Edits, Monitor, AGY, quoted-stage exceptions,
recorded activity and every refusal still replay.

On a local macOS ARM64 build, 170 distinct commands plus three repeated
with a leader marker exposed 173 silent passes for Claude and 160 for Codex
before the fix. Python only holds foreground CLI workers for Claude. After
the fix all 346 alias comparisons matched, as did 21 additional variants
in both ordinary and leader sessions for each alias (84 comparisons).
`test_native_pretool_guards` checks exact replay, neighboring native reads,
absent and active runs, linked checkouts and Codex transcript selection.

### Native completion on a bound run

A projection of steps 8–12 is useful only when the whole callback can finish.
The process keeps the original bytes until every guard has passed. The existing
query owner runs first where applicable. The second path covers a main session
in a canonical checkout on a permitted topic with required workflow entry.
Codex must confirm the same directory from its transcript. Neither alias runs
the submitted command.

* Steps 3–7. Check the process signal on normalized input. Inspect program
  positions for builds, tests and workers, including script and wrapper forms.
  Replay when a worker, leader, runner replacement or closeout delivery could
  apply. Exclude background requests, agent IDs, conflicting environment
  settings and unsupported payloads. A settings or credential word alone
  changes no verdict. Stage advice needs a Git stage or commit segment.
  The optional step 28 Bash firewall checks secret environment references.
  Replay a match before writing because Python applies it after inner effects.
* Steps 8–10. Split quoted arguments and operators, including pipelines,
  conditionals and line breaks. Resolve a leading `cd … &&`, normalize proven
  scratch redirects, then apply leading Git `-C` directories in order. Check
  executable identities and the Python script in the relevant directories.
  A read can exclude its operands or end the callback without activity.
  Start, runtime control, bootstrap, HQ, scratch helper and removal have
  separate exits. Replay those possibilities. Mutation and unknown effect
  follow the same activity path once isolation and entry succeed. The unknown
  effect explanation matters when policy or entry fails, which Python handles.
  A leading `python3 -c` can preserve newlines in a single quoted operand.
  Bound compounds reuse the checked Git listing, ancestry and revision
  queries and numeric sed print ranges. A formatted Git stash listing
  uses the reader path with one bounded format option.
* Steps 11–12. Check the command directory, then the writable segments'
  operands, including values after `=`, embedded slash candidates before and
  after quote removal, environment variables and home paths. Follow links
  before walking missing parents. Check policy, project versus global state,
  home configuration and the first 8,192 characters of opt-in documents.
  Prefer the nearest opted-in Git root to a plain marker. An external path
  without another governed owner is eligible. A second owner, unresolved
  expansion requiring declared and primary roots, ambiguous temporary
  checkout, loop or unreadable path needs Python. No guessed root is used.
* Steps 13–23. Exclude cleanup, protected branches and overrides, stage
  actions, unsafe Git options and extended project policies. Follow publication
  through the supported shell runner payloads. Replay other wrappers, uploads,
  substitutions, unparsed text and any case needing a note, settlement,
  question or denial. The gate binds the full Python source contract.
* Steps 24–27. Acquire the existing project state lock and then the registry
  lock. Require a unique canonical session match, fresh generation-zero
  writable evidence, matching fingerprints and no outstanding path claims.
  Release the lookup locks to recheck scope and isolation. Acquire them again
  in order and compare the selected row and evidence. An unrelated peer may
  change state. Missing or busy locks go to Python to wait before any effect.
  Python releases its lookup locks before recording activity. Rust holds
  both through the prepared writes to avoid a stale admission. Bash consumes
  no new-file budget or Edit checkpoint. Refresh the empty marker first,
  append the UTF-8 project with LF only if absent, then return silent success.
  Never replay after a write starts. A later call can repair a missing index
  entry without replacing a peer's bytes.

### Bash replay comparison against `2817a0d3`

Rebuild the 24-hour window ending 2026-12-29 10:15 UTC from execution
records in sorted file order, Claude Bash first and Codex CommandExecution
second. Shuffle with seed 836128 and keep the first 1,774 distinct nonblank
alias and command pairs. Freeze their order for both builds. Use only
aggregate results. The earlier sample below was unavailable. This rebuild
gave a different baseline, so compare only the same rows across builds.

The first declining check and the Python result split the 1,002 replays
as follows. Only silent calls were eligible.

| First decline | Silent | Denied | Note | Newly native |
| --- | ---: | ---: | ---: | ---: |
| Raw command guard | 284 | 17 | 1 | 68 |
| Other program | 152 | 17 | 0 | 0 |
| Git | 101 | 0 | 0 | 5 |
| Heredoc | 89 | 5 | 0 | 0 |
| Worker check | 46 | 2 | 0 | 16 |
| Python program | 35 | 0 | 0 | 0 |
| File descriptor | 34 | 4 | 0 | 0 |
| Sed | 33 | 0 | 0 | 7 |
| Multiline operand | 24 | 2 | 0 | 4 |
| Other checks | 146 | 10 | 0 | 0 |
| Total | 944 | 57 | 1 | 100 |

Run the paired callback procedure below in both layouts. On macOS ARM64
the local release completed 872 of 1,774 calls in each, up from 772
(43.52% to 49.15%, a gain of 5.64 percentage points before rounding).
All previous native completions remained native. There were 645 reads
and 227 silent non-reads, including 54 compounds. Claude supplied 113
reads and 22 of 266 silent non-reads, Codex 532 reads and 205 of 575
silent non-reads. All 3,548 pairs matched in streams, exit status and
effects. The other 902 calls per layout, including 57 denials and one
note, replayed before effects. Linux and installed behavior remain open.

Use the release launcher test binary with
`python3 -B tests/native_bound_scope_differential.py BINARY`. Run
`--guards --count 25000 --part N` for parts 0–7 across both aliases,
absent and writable runs, ordinary and leader sessions. Check termination,
build, foreground CLI, visible worker and leader policy even for compounds.
Of 200,000 cases, 18,307 passed the read checks and none hid a Python
guard. All 100,000 leader cases replayed. Run
`--chains --count 12500 --part N` for parts 0–15. Of 200,000 scope
comparisons, 58,748 matched and 141,252 replayed. With
`--sample SAMPLE --parts 1`, 758 matched and 1,016 replayed.
Neither scope run had a mismatch.

### Additional bound Bash coverage after `2437cfdd`

Reuse the frozen window, order, aliases and remapped homes above. On local
macOS ARM64 the release completed 933 of 1,774 in each layout, up from
872 (49.15% to 52.59%, +3.44 percentage points). All 61 gains were silent
in Python. No earlier completion regressed. All 57 denials and the note
replayed. The commands stayed inert and only counts were retained.

| Rule, ranked by additional completions | Calls | Conditions |
| --- | ---: | --- |
| Quoted reader operands | 24 | Account for every signal substring, prove direct stage heads and recheck the full reader grammar. Revalidate the writable binding without recording activity. |
| Single Python input body | 21 | Require a quoted identifier, literal terminator and Python stdin. Allow at most one following checked read line. |
| Fixed Python import path and script | 9 | Resolve both import roots. Require bytecode suppression, optional warning suppression and one checked script. |
| Supervised unit tests | 5 | Verify the runner options, delimiter, optional environment and literal test targets or discovery arguments. |
| Unit tests with the fixed import path | 2 | Verify the bytecode flag precedes the module flag on the outer interpreter. |

The raw guard runs first. The build check inspects the outer interpreter's
first arguments. A runner payload still goes through publication checks.
Python treats the import assignment as an unknown effect. It also leaves
interpreter heredocs intact, with no parsed argv. For that case inspect
absolute and home paths before and after quote removal. Both unknown effects
require writable admission and the usual activity records. Ambiguous paths,
other owners, delivery, worker, publication, removal, secret, read-only and
leader cases still replay.

Of the previous 902 replays, 844 were silent. Keep the previous decline
cohorts fixed when counting overlapping signals. In 12 raw and 8 worker
cases the earlier change had already cleared that check and a later check
declined. The breakdown below uses categories only.

| Previous cohort | Silent | Deciding words or forms |
| --- | ---: | --- |
| Raw guard | 216 | Literal skill 71, build or test stem 32, Codex 21, Python module 20, Node 15, later check 12, time 9, exec 7, xcodebuild and Claude 6 each, signal and npm 4 each, next, cargo and swift 2 each, npx, bash and go 1 each |
| Other program | 152 | Launcher 44 (15 gate batches, 6 each start, gate, review and checkpoint, 2 each finish and pending publication, 1 other), other executable path 29, assignments 22 including 9 Python import paths, ffmpeg 10, copy and for 8 each, narrow and other literals 5 each, while and VibeGuard 4 each, gh 3, curl, adb and xargs 2 each, plutil, xcrun, mv and command 1 each |
| Heredoc | 89 | Direct Python 44, cat and wrapped Python 10 each, directory prefix 9, other 6, multiple bodies 5, bytecode flag 3, assignment 2 |
| Python | 35 | Shell runner 31, other script 4 |
| Descriptor | 34 | Standard error duplicated onto standard output 34 |
| Worker | 30 | Dot with operand 19, later check 8, sh, bash and source 1 each |

Repeat the comparison commands above with the extended generators. In
200,000 guard comparisons, 11,791 passed the native checks, including
zero of 100,000 leader cases. In 200,000 compound comparisons, 49,935
matched and 150,065 replayed. On the frozen scope comparison, 817
matched and 957 replayed. All three comparisons had zero mismatches.
In each layout, all 1,774 callback pairs matched on streams, exit status,
byte-for-byte replay and files. Claude completed 113 reads and 31 of 266
silent non-reads. Codex completed 556 reads and 233 of 575 silent non-reads.
That gives 669 reads and 264 silent non-reads, including 77 compounds.
Linux and installed acceptance remain open.

### Earlier replay evidence

Use the fixed-cwd sample below without excluding words or path locations.
Run the two hook-app profiles against an isolated HOME and the same absolute
fixture paths for normal and forced Python launches. Preserve the background
flag and alternate the two launch orders. Restore files between each pair
and prime timestamped denial lessons where needed. A Python trap separately
requires a silent native completion with identical effects, or one replay of
the original bytes with no prior effect. Check stdout, stderr, exit status,
activity touches and resulting file bytes. Never execute the command.

| macOS ARM64 local release | Compared | Silent non-reads | Native Claude | Native Codex | Native total | Compound among native | Differences |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Linked topic | 1,774 | 815 | 12/225 | 204/590 | 216 (26.50%) | 45 | 0 |
| Primary topic | 1,774 | 815 | 12/225 | 204/590 | 216 (26.50%) | 45 | 0 |

The shared guards reduced native completions from 227 to 216 of 815 silent
non-reads. In each layout a further 611 reads completed natively, bringing
the total to 827 of 1,774 calls (46.62%). Python handled the other 947.

For each layout run `python3 -B tests/native_bound_replay.py SAMPLE LAYOUT`
with `LAYOUT` set to `linked` or `active`. Use `--parts 18 --part N` for
shorter runs and sum the counters across parts. This is one sample in two
layouts. It establishes local parity on these fixtures. It gives no installed
or Linux acceptance.

For the scope differential pass the launcher unit test binary to
`python3 -B tests/native_bound_scope_differential.py BINARY --part N --count 21000`
for N from 0 to 15, then use `--sample SAMPLE --parts 1` on the frozen rows.
Compare kind, effective and Git working directories, simplicity and ordered
governed roots with Python, including the process, worker, runner and open
publication guards. On generated inputs 234,848 projections matched and
101,152 replayed. On recorded inputs 592 matched and 1,182 replayed.
These projection counts include reads and multi-root results. They do not
count as native completions. In an isolated build, removing one guard at a
time made each of 43 corresponding replay checks fail. The Rust tests also
change a claim between lookups and interrupt the activity pair.

### Earlier non-read coverage screen at `16b2cd5d`

A second sample used the first 1,774 unique calls from a seeded shuffle
(836128) of Claude Bash and Codex CommandExecution events over the 24 hours
ending 2026-12-29 10:15 UTC. The earlier sample included extracted source
literals. These counts use actual execution records for Codex. Only aggregate
results are reported. Commands were inert input to the decision functions.

Use the two hook-app profiles, a running writable session on a linked topic,
a temporary home, a fixed checkout cwd and PWD, auto-start off and original
background flags. Replace user home prefixes with the temporary home. Keep
every non-read kind with exit 0 and empty stdout and stderr. In the second
column of results also map each recorded project cwd prefix into the checkout
and allow a directory change that resolves inside it.

| First reason the proposed path check would decline | Fixed cwd | With cwd mapping |
| --- | ---: | ---: |
| Hook, settings, credentials or secret indicators | 156 | 156 |
| Removal indicators | 27 | 22 |
| Effective cwd or Git directory change outside the profile | 9 | 7 |
| Home path outside the checkout | 327 | 264 |
| Other external, system, temporary or escaping relative path | 59 | 67 |
| Other existing external path or link | 7 | 7 |
| Unresolved slash candidate with raw text or absolute syntax | 41 | 55 |
| Embedded candidate without a matching simple relative token | 43 | 43 |
| Path inspection error | 5 | 5 |
| Still possible before other checks | 141 | 184 |
| Silent non-reads | 815 | 810 |
| Minimum completions at 25 percent | 204 | 203 |

This conservative screen considers all named operands, including
read inputs. It counts an absent slash suffix of a matching plain relative
token as potentially local. A text match can be a false positive. These
counts describe this design's exclusions. The fixed-cwd remainder
includes 13 expansion candidates, 8 worker or shell matches, 19 possible
stage hints, 39 runner or sub-run commands and 62 others in first-match order.
This estimate precedes the remaining checks. Unknown effects alone did not exclude
a command. This screen did not reach the minimum. The current implementation above
replaces the screen with checks of actual governed owners.

### Python lookup cost and parity at `16b2cd5d`

On POSIX a bare executable keeps its basename through PATH lookup. Reject
a non-Python name before searching for an interpreter. The digest exception
also requires an absolute script, so a bare executable with a relative first
argument needs no interpreter check for that exception. Preserve resolution
of absolute paths, including symlink loop errors. No successful or failed
lookup is cached across calls.

Compare the two helpers with their versions at `a312e2c7` using three parts
of 67,000 generated argument lists each (seeds 852027 to 852029), the 1,774
event inputs and explicit loop controls. Both results and exception classes
matched. This differential covers Python helpers only.

On macOS ARM64, alternate the two Python implementations in process at the
same absolute fixture paths, restoring state for each pair. Compare status,
stdout, stderr, activity touches and file contents. Prime timestamped lesson
state where needed. Run the release launcher with a Python trap on the same
requests to check native completions or exact, effect-free replay. Both
checkout types matched on 1,774 requests each. The 815 silent non-reads
included 225 Claude and 590 Codex calls. Of those, 678 touched activity,
469 needed fewer searches and zero finished in Rust in either checkout.
Separately, 120 fresh process pairs compared the normal launcher with
forced Python on non-reads. All outputs, statuses and state matched,
including 108 silent calls and 100 activity updates across the two aliases
and two checkout types.

| Per 815 silent non-reads | Earlier Python | Updated Python |
| --- | ---: | ---: |
| `shutil.which` calls in either checkout | 28,682 | 10,242 |
| Median decision time on a primary topic | 49.35 ms | 40.38 ms |
| Median decision time on a linked topic | 56.98 ms | 44.00 ms |

These are three concurrent parts on a shared host. The timing excludes
interpreter startup. No installed or Linux measurement was made.
