---
keyflow_id: sys_runtime_native_post_bash
status: review
type: ai-generated
---

# Bash completion callbacks

[Inventory unit 19](../native-runtime-migration.md) remains partial. These are
local macOS ARM64 release measurements through disposable stable launchers.
Codex has no corresponding shell completion callback. Its 13,232 distinct
command execution records in the same window contribute no callbacks here.

## Frozen inputs

Use the 24 hours ending 2026-12-29 10:15 UTC, excluding the endpoint. Scan
Claude session files in sorted order and match Bash tool uses to recorded
results by tool ID within the window. Keep the input object and response or
error. Shuffle 3,964 matches with Python Random seed 836128, keep the first
occurrence of each exact command (3,874 distinct) and take the first 1,200.
There are 1,121 PostToolUse and 79 PostToolUseFailure events. Never execute
the recorded commands. Substitute a disposable project, session and home
using the Claude app hook profile. Keep aggregates only.

Run the same sequence with one running binding, with that binding in a
linked checkout, and with an empty registry and existing locks. Start each
observation with no history. Trap interpreter entry separately to verify
unchanged stdin and no prior effect. Alternate baseline (320a5cf8) and
candidate order on successive inputs, then force Python. Compare both
streams, exit status and state files including modes. Validate and mask only
the variable ISO timestamp on Python test entries. Times are median wall ms
including launcher startup and fallback.

| Layout | Native count | All ms | Native ms | Replay ms | Python ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| Active | 1,110 → 1,135 | 20.04 → 14.90 | 19.77 → 14.82 | 185.83 → 189.59 | 180.50 |
| Linked active | 1,110 → 1,135 | 19.84 → 14.79 | 19.55 → 14.62 | 184.48 → 189.95 | 180.50 |
| No run | 1,200 → 1,200 | 18.75 → 13.81 | 18.75 → 13.81 | — | 176.35 |

Across 3,600 pairs, the median fell from 19.57 to 14.53 ms (25.75%,
pooled at 0.01 ms resolution). No output, status, file or mode differences.
Python was silent throughout. Each active layout produced 1,183 routine
observer writes and 17 test entries. Without a run, all 1,200 left state
untouched. In each active layout, 1,043 successful and 67 failed events
finished natively before, 1,066 and 69 after. The first decline was always
the possible-runner check with a live claim. Of 90 initial declines, 73
were routine writes. The 25 recovered cases matched direct runner names
(20) or subcommand markers (5) in the whole-command filter.

Python retains 17 test entries and 48 routine writes. Grouping the latter
by form gives 12 masked runners, 11 heredocs, 9 assignment expressions,
7 redirects, 4 escapes, 3 directory changes with expressions and 2 other
forms. The replay median is conditional on this smaller set.

## Boundary

The Bash completion path checks the continuation adapter's static import
closure (244 of 486 source files in this build) including lazy imports and
the launcher. Unresolved loaders select all sources. Every callback still
checks module shadows, the selected root and exact bytes of each dependency.
Other continuation events retain the full receipt.

Literal command stages can exclude runner names used as arguments. Restrict
tokens to the common subset of Python shlex and the optional observation
probe. Defer ambiguous punctuation, wrappers and possible runners on bound
runs. Reuse the locked registry reader and private atomic replacement,
preserving the last 32 test entries in order. No test result, verification
receipt or gate decision moves to this path. See test_native_post_bash,
test_native_pretool_freshness and test_native_claude_post.

A second comparison used 180 generated stage, wrapper, separator and runner
combinations (seed 836129), half failures. Both active layouts went from 31
to 49 native completions. All 79 test entries in each stayed in Python.
All 180 unbound events were native. No differences across 540 comparisons.

## Prompt comparison

The same day contained 225 distinct Claude user message inputs. Include
earlier adjacent 24-hour windows in descending order, shuffling each with
the same seed and deduplicating by exact content until reaching 1,200.
This includes 235 runtime notices. Model the first observed turn per session
with empty caches (265), later turns with warmed receipts (935), and a
synthetic transcript without provider errors. Installed cache state was
outside the measurement.

| Layout | Native / 1,200 | Native ms | Replay ms | All ms |
| --- | ---: | ---: | ---: | ---: |
| Active | 809 | 26.83 | 314.80 | 31.54 |
| Linked active | 809 | 26.86 | 334.38 | 31.81 |
| No run | 809 | 26.50 | 322.99 | 32.06 |

In each layout the first declines were absent route cache (246), uncertain
question classification (88), leader text (28), preserved or marked-up
questions (27), and short confirmations (2). Python was silent on 712 turns
(378 with writes) and emitted context on 488 (445 with writes). All 391
replays were either silent without changes (51) or produced context (340).
No differences. On the common day only five of 51 prompt replays were
silent, about 1.3 seconds of potential savings at the active median gap.
The active Bash pairs saved 9.95 seconds in 1,200 samples, about 33 seconds
extrapolated to 3,964 matches. No installed or Linux acceptance.

## Focused checks

Run from the checkout root. Use a separate Cargo test target for the
callback cost suite, which requires a debug launcher. The transient replay
driver used the disposable projects and launchers from
`test_native_claude_post` and `test_native_prompt_submit` with the selection
and reset rules above.

```sh
python3 scripts/build_native_runtime.py
export PYTHONPATH=scripts:tests
export CARGO_TARGET_DIR="$PWD/.moru/native/cargo-target"
cargo test --locked --offline --release --manifest-path native/checkout-identity/Cargo.toml \
  --bin moru-native-launcher -- claude_post observed_test pretool_guard --test-threads=1
python3 -B -m unittest test_native_post_bash
python3 -B -m unittest test_native_pretool_freshness
python3 -B -m unittest test_native_claude_post test_agent_observed_tests test_claude_continuation_hook
python3 -B -m unittest test_native_pretool test_native_pretool_active_bash \
  test_native_pretool_bash test_native_pretool_bound \
  test_native_pretool_guards
python3 -B -m unittest test_native_pretool_edits test_native_pretool_files \
  test_native_pretool_firewall test_native_pretool_git \
  test_native_pretool_nonread test_native_pretool_patch \
  test_native_pretool_patch_extensions test_native_pretool_queries
python3 -B -m unittest test_callback_replay_scope test_native_project_discovery \
  test_native_prompt_sources test_native_prompt_submit \
  test_native_runs_prune test_native_stable_launcher \
  test_native_statusline_aliases test_native_work_cards \
  test_support_native_source_inputs test_workflow_native_entry
python3 -B -m unittest test_native_agy_invocation test_native_adapter_callbacks \
  test_native_session_profiles test_native_migration_ledger
export CARGO_TARGET_DIR="$PWD/.moru/native/post-test"
cargo test --locked --offline --manifest-path native/checkout-identity/Cargo.toml \
  --test pretool_replay -- --test-threads=1
python3 -B -m unittest test_native_callback_cost
```
