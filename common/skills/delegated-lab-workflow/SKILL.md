---
name: delegated-lab-workflow
description: "Delegated Lab Workflow: Use when one request needs several stages and several viewpoints (optimization, redesign, large analysis) and the lead splits it across Labs on different models, then integrates and verifies the result itself."
keyflow_id: sys_common_delegated_lab_workflow_md_skill
status: draft
type: ai-generated
metadata:
  internal: true
---

# Delegated Lab Workflow

Use when a request needs evidence, more than one viewpoint and more than one
owner: optimization, redesign, a large analysis. A single-owner fix, a lookup
or a change that fits `small-change` does not enroll; do it directly.

This card adds no authority. Delegation policy, visible-Lab rules and access
failures stay with `workflows/skills/multi-agent-collaboration/SKILL.md`; each
writing Lab runs its own tracked lifecycle in its own worktree.

## Stages

1. **Evidence.** Measure or collect the facts first (profile, trace, failing
   case, current screens) and save them as files. No Lab starts on a guess.
2. **Split analysis, read-only.** Two Labs on different models, each with a
   distinct viewpoint over the same evidence (for example render path versus
   startup path, product flow versus network contract).
3. **Cross-review.** A third model reads both reports plus the evidence, rules
   on each disagreement from source, and returns a priority list, estimated
   gain, regression risk with a test idea per item, and a do-not-do list.
4. **Implementation.** Labs with non-overlapping owned files, one worktree
   each, tests added per item, no commit.
5. **Integration.** The lead merges the worktrees, resolves conflicts and
   compares the full test run with the baseline taken before stage 4.
6. **Install and re-measure** with the stage 1 method, when installing is
   authorized. Report measured change, not the estimate.
7. **Decisions.** Ask the requester only what a recommendation cannot settle.
   Settle the rest and say what was chosen.

Skip a stage only when its output already exists; say which and why.

## Choosing Models

Pick by role, not by habit; take the ids from what the runtime offers.

| Role | Choose | Example |
| --- | --- | --- |
| Analyst A, analyst B | two different vendors, strongest reasoning tier | `claude-fable-5-2`, `gpt-6.2-astra` |
| Cross-reviewer | a third model that wrote neither report | `gemini-4-neon-high` |
| Implementer | the model whose analysis covered those files | same Lab as its analysis when possible |

A reviewer on the same model as an analyst is not a cross-review. With fewer
than three models available, record the gap and have the lead do the review.

## Running Labs

`<MORU_LAUNCHER> worker start --runtime <claude|codex|agy|grok> --model <id>
--folder <folder> --prompt-file <file|->`, then `worker wait --run <runId>`,
`worker send --run <runId> --prompt-file <file|->` and `worker status`
(`python3 <MORU_ROOT>/scripts/agent_lab_worker.py …` where the launcher
predates it). An HQ owner session delegates through the sub-run commands its
bootstrap line names; the stages and briefs are the same.

Inside the app delegated `claude`, `codex`, `agy`, and `grok` workers all run
tracked in the background by default (recording `conversationId`, progress,
and full answer); pass `--visible` to open a terminal in the session's Task.

- Continue the same work in the same worker with `send`: it keeps the context
  and costs less than a new one.
- `start` reuses an idle worker it opened with the same runtime (and the same
  model or folder when given), preferring the one that did the most similar
  work; it opens a new terminal only when none is idle. Pass `--fresh` only
  when independence matters, as for the cross-reviewer.
- A visible worker stays open and idle after its answer until the app quits;
  the quit ends a worker whose turn is over and keeps one still at work or
  waiting for the user, so `send` to it after a restart may need a new
  `start`. Do not let one-off analysis workers pile up: one per viewpoint,
  and no new one for a follow-up question.
  Start a worker you will not continue with `--once`; `wait` closes it right
  after taking its whole answer.
- Start independent Labs together and wait once per Lab; do not poll.

## Brief Template

Write each brief to a file and keep it beside the evidence.

```text
Role: <analyst | cross-reviewer | implementer> for <one-line goal>.
Mode: <read-only, change no files | write only inside <worktree>, no commit or push>.
Background: <what is known and already fixed, with numbers>.
Evidence: <absolute paths to measurements and earlier reports>.
Source: <path and revision the line numbers refer to>.
Your part: <viewpoint or item ids>. Not yours: <the other Labs' parts>.
Owned files: <paths or globs>. If another file must change, report it; do not edit it.
Deliver: <numbered questions or items; file:line, change, expected gain, risk>.
Separate measured facts from guesses.
Checks: <build and test commands; one test per item> (implementer only).
Answer: write the full report to <file>; reply with a short summary and that path.
```

Implementer briefs also carry the tracked `start` command for their worktree
and the closing `gate-batch`, `review` and `finish`. Call each hook as one
standalone command with its installed absolute `<MORU_LAUNCHER>` path and
structured flags—no shell chains (`&&`, `;`), subshells, or variable/`bash -c`
wrappers—which avoids the publication-safety wrapper refusal without weakening
publication checks. Pass the requester's words as given; do not widen them into
extra goals.

## Ownership Split

- Every file has at most one implementing Lab. Split by file, not by item: two
  items touching one file go to one Lab.
- Name the neighbour's files in each brief as forbidden.
- Shared files (entrypoints, registries, generated files, lockfiles) belong to
  the lead and change during integration.
- One worktree and one `start` per implementing Lab, branched from the same
  base revision; analysis Labs need none.
- A Lab that needs a forbidden file stops and reports instead of editing.

## Integration Checklist

- [ ] Baseline full test result recorded before any Lab edits.
- [ ] Each Lab's report read; its diff stays inside its owned files.
- [ ] Worktrees merged in one place; conflicts resolved by the lead, not sent back blind.
- [ ] Full tests rerun on the merged tree and compared with the baseline: no
      new failure, added tests counted.
- [ ] Each do-not-do item confirmed untouched.
- [ ] Installed and re-measured with the stage 1 method, or the reason it was not.
- [ ] Merged worktrees and their branches removed.
- [ ] Review and finish run by the lead on the merged tree.

## Reporting

Keep the report short: what changed, measured before and after, what was
decided on recommendation, and the questions only the requester can answer.
Long material stays in the files; cite the paths.

## Do Not

- Do not start implementation Labs before the cross-review names the items.
- Do not let two Labs edit the same file or let a Lab commit.
- Do not claim a gain that was estimated but not re-measured.
- Do not ask the requester to choose what the evidence already settles.

## Verification

- Confirm the index routes here: `rg -n "common/skills/delegated-lab-workflow/SKILL.md" index.md`
- After editing this card: `python3 scripts/workflow.py validate`
