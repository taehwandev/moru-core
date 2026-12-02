---
keyflow_id: moru_core_agents_checklist
status: review
type: ai-generated
---

# Moru Core Checklist (Small-Model Core Profile)

Follow these rules in order. One line is one rule.

## 1. Choose One Path
1. **Read-only (`lookup`)**: Read files or run read-only commands, then answer directly. Do not run `start`, `review`, or `finish` (explicit PR/change reviews still keep their review workflow).
2. **Local change (`change`)**: Run `moru-hook start --command small-change --intent <slug> --target-summary "<scope>"`, edit only requested files, run the nearest test command, run `moru-hook review --review-outcome pass --code-review-evidence "<summary>" --docs-freshness-evidence "<decision>"`, then run `moru-hook finish`.
3. **Publish (`publish`)**: Only after explicit user approval, run `moru-hook start --command commit --approved-effect git_write` (local commit) or `--approved-effect external_write` (push) with `--intent` and `--target-summary`, then `review`, `finish`, `vibeguard audit . --strict`, and commit/push.

## 2. Verification Rules
4. Never claim tests passed unless you actually ran them after your last file edit.
5. In `MORU_WORKFLOW_PROFILE=core`, a fresh passing test run is auto-verified at `finish`; no manual `gate-batch` JSON or retrospective form is needed.
6. If a hook prints `STATUS: BLOCK`, run the exact command shown on the `NEXT:` line. Do not guess or retry broken flags.

## 3. Hard Safety Rules
7. Never print, commit, or push secrets, API keys, tokens, or `.env` values.
8. Never stage, revert, or overwrite unrelated user changes in `git status`.
9. Always ask the user before `git push`, production deploy, data deletion, migrations, or paid API changes.
10. If a required check fails or a command is blocked, stop and report the exact blocker instead of bypassing it.
