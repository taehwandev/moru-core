---
keyflow_id: sys_hook_path_round
status: review
type: ai-generated
---

# Hook and lifecycle cost round, December 2026

## Scope and method

This round changed only commands that were measured as a whole. Each kept
change had interleaved before/after pairs with the release profile, compared
exit code, output and state with `MORU_LAUNCHER_BACKEND=python`, and kept every
uncertain request on the Python path. The machine was busy, so read each pair
as a comparison. The absolute times do not describe an idle host.

No inventory unit is complete. The state of units 5, 19, 20, 22, 24, 25, 31,
66, 73, 78 and 82 stays partial.

## Results (median wall time, ms)

| Path | Before | After | Owner of the answer |
| --- | ---: | ---: | --- |
| Claude `git status` query forms | 129 | 25 | Rust |
| Codex `git status` query forms | 240 | 27 | Rust |
| Claude `jq` filter with `and` | 860 | 71 | Rust |
| Claude local `python3 dir/name.py`, active run | 94 | 22 | Rust |
| Codex local `python3 dir/name.py`, active run | 109 | 23 | Rust |
| Codex one-file patch | 164 | 40 | Rust |
| Claude Stop, grouped desktop session | 196 | 39 | Rust |
| Codex Stop, grouped desktop session | 88 | 18 | Rust |
| AGY repeated input, other session active | 200 | 49 | Rust |
| AGY repeated input, own session active | 197 | 158 | Python |
| Claude edit follow-up, no bound run | 239 | 60 | Rust |
| Claude possible test follow-up, no bound run | 194 | 55 | Rust |
| Claude SessionStart after compaction | 283 | 79 | Rust |
| `gate` | 1,294 | 1,055 | Python |
| `gate-batch` | 1,129 | 977 | Python |
| `checkpoint` | 1,125 | 960 | Python |
| `start` | 3,525 | 3,385 | Python |
| First Claude closeout of a long session | 1,004 | 815 | Python |
| HQ retirement of a kept dirty checkout | 3,280 | 2,590 | Python |

Of 6,634 recorded read commands in seven days, Rust finishes 55.94 percent,
up from 53.27 percent. No command classified as a write was newly admitted.

## Known slower paths

The first prompt of a Claude session, a successful test in an active Claude
session, SessionStart resume and Grok StopFailure stay slower than the forced
Python backend, by 18 to 38 ms. Retirement of a checkout whose kept files were
just published rose from 5,646 to 6,479 ms because it checks once more before
removal. A command that Python must judge pays for the native attempt first.

## Rejected after measurement

- Batched path queries and batched structure reads in `review`: 1.2 percent
  faster and 18.6 percent slower.
- Lazy import of publication approval in the pretool gate: Codex rose from
  445 to 457 ms.
- Combined document hints: repeated reads became slower.
- Reordered shell launcher: no consistent change. `/bin/sh` startup dominates.

A native binary installed directly as `moru-hook` cut a read from 49 to 30 ms
in temporary homes. It is not adopted: a binary that cannot start would also
take away the Python fallback. Adoption needs an independent recovery path and
an explicit user decision.
