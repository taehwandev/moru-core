---
keyflow_id: sys_branch_cleanup
status: review
type: ai-generated
---

# Branch Cleanup

Use for requested cleanup of merged branches or stale worktrees. Deletion is
destructive Git work: every target must pass the gates below; otherwise preserve
and report it. Remote deletion requires an explicit request.

For a branch or run with unpublished work, determine the owner's deletion
intent from their direct message. Open a destructive `cleanup` run with
`--owner-message-evidence` set to a JSON object containing `session_id`,
`message_id` (or the native record's `timestamp`), and the full verbatim
`quote`. Put the exact branch name or run ID in scope. The gate checks the
original Claude project transcript, Codex interactive rollout, AGY transcript
(typed into its TUI, per AGY's input history) or interactive Grok session,
including repository and session identity. For HQ workers it can follow the
recorded parent session in HQ run status. Ticket and inbox copies carry no
approval.
If a pasted or quoted passage is the source of the target, or the intent is
ambiguous, get a direct owner message before opening the destructive run.
Some runtimes record plain pasted text in the same form as typed text. Apply
the same intent check to that text before submitting the quote.

## Default After Integration

### Approved Push To The Remote Default

This closeout applies in every Moru-managed project, including existing
projects and Moru Control. Prefer a fast-forward that preserves the original
commits. If it cannot fast-forward, rebase the task commits on the current
default and push fast-forward. Do not squash or otherwise rewrite the delivery
as the merge strategy.

Declare the exact remote and default branch in the commit run's
`publication.push/<remote>/<branch>` checkpoint. After finish, push and settle
publication, then complete closeout before reporting. The push approval
includes local retirement of this run's original linked checkout and branch.
From outside that checkout run `<MORU_LAUNCHER> pending-publication closeout
--project <WORKTREE> --evidence <COMMIT_EVIDENCE>`. The closeout archives the
run records, removes the worktree normally and uses `git branch -d` for
ancestry. When the published SHA differs, record the original and published
SHAs and require identical trees or an exact tree delta for non-ancestry
deletion. The deletion compares the original ref against its proven tip.

Keep a dirty, locked, still-used or unproven pair. Record the reason with
`--keep-reason "<concrete reason>"` and include the retained branch and reason
in the report. Stop blocks while a confirmed default push has no retirement
or preservation record. The approval applies only to the run's local pair.

### Other Integrated Deliveries

After a delivery is integrated and settled, clean up that delivery's own local
worktree and branch by default without asking again. Apply the checks below
before removing anything. Confirm integration against the authoritative target,
record the branch tip, and run plain `git worktree remove` from the primary
checkout followed by `git branch -d`. Verify that both entries are gone. Keep
anything Git refuses, anything needed by active or unfinished work, and any
ignored evidence needed for handoff or recovery. A request to keep a checkout
takes precedence. Repository-wide cleanup remains scoped to the user's request.

When the authorized delivery ends at local integration, retire that task's own
pair by default without a separate cleanup request. Use the named local
integration branch (for example `main` or `develop`) for that task alone.
Verify the reviewed tip is its ancestor, the checkout is
clean, and all runs have settled. Record both tips and preserve recovery
evidence before normal removal. Check both the worktree list and local refs
after each delivery, before opening its replacement. Never push just to clean up.
Keep the other ownership, protected branch and PR checks below.

For one owned GitHub task, run from the primary checkout after settlement:
`python3 <MORU_ROOT>/scripts/agent_retire_delivery.py <branch> <full-reviewed-tip>`.
Git must register exactly one
matching checkout at that tip. For a remote-only follow-up after local
removal, supply the former worktree path before the branch to verify absence.
This checks origin integration and removes the local pair. For authorized
fast-forward integration with immediate local cleanup and no outstanding
delivery checkpoints, run the command with
`--integrate-local` before merging. It verifies the reviewed tip on the
integration branch and retires the local pair in one invocation. Use `--local-only`
after a separate, settled local-only integration. For this mode, unrelated edits
in the primary checkout may stay in place when the integration tip is stable,
the reviewed tip is its ancestor, the primary index has no conflicts and it
tracks no files inside the task checkout. Never stash or commit someone else's
work to enable cleanup. The linked task checkout must still be clean and settled.
Integration and remote cleanup still require a clean primary checkout.
Only after showing the classification
and obtaining explicit remote deletion authority, use `--delete-remote` to
include the matching origin branch. On refusal, inspect and report retained
items. Do not retry a transfer or force removal.

Use the same command for each verified local pair in a sweep.
It moves recognized, ignored Moru run records to
`<project>/.moru/cleanup-archives/` before normal worktree removal. A failed
archive or unexpected ignored files keep the checkout. Recognized regenerable
build and tool output can be removed by Git with the checkout. For ignored
directories, recognize Unity `.utmp/`, `Library/`, `Temp/`, `Logs/`, and `obj/`
beside tracked `ProjectSettings/ProjectVersion.txt`, SwiftPM `.build/` and
`.swiftpm/` beside tracked `Package.swift`, and Gradle/Kotlin `build/`,
`.gradle/`, or `.kotlin/` beside a tracked `build.gradle` or
`build.gradle.kts` (a tracked `settings.gradle` or `settings.gradle.kts` also
identifies root `.gradle/` and `.kotlin/` caches). Store evidence
outside these generated directories, in run-owned paths that can be archived.

## Uncommitted Copies And Stale Index Locks

A bound, destructive `cleanup` run may discard uncommitted copies in a settled
sibling under `.moru/worktrees/`. Use one literal `git -C <sibling>` command:
`restore --staged --worktree -- .`, then `clean -fd -- .` for untracked files.
The gate admits it only when every staged and on-disk version already exists at
the same path in the history of the default branch, `main` or `develop` (local or
`origin`) and no run or process uses the checkout. Then remove the clean worktree
without `--force`. Drafts found nowhere else need the owner's approval of that exact
worktree, passed by the lead as `--approved-discard`.

A run approved for `git_write` or `destructive` may move the primary checkout's
stale lock aside: `mv -n <primary>/.git/index.lock
<primary>/.git/index.lock.stale-<id>`. The lock must be empty, over ten minutes
old and held by no Git process. Any other `.git` path stays refused.

## Cleanup Archives

For a detached comparison under `.moru/worktrees`, use
`python3 <MORU_ROOT>/scripts/agent_aux_worktrees.py <project> --only <name> --dry-run`.
Omit `--dry-run` only for an eligible checkout. This mode leaves archives intact.
An absent sibling owner needs one archive with its source name and exactly one
completed or cancelled run matching the owner marker. A live owner directory
takes precedence. Keep ambiguous cases.

Run `python3 <MORU_ROOT>/scripts/agent_retire_archives.py <project>` (add
`--dry-run` to classify) instead of `rm`. It removes
`.moru/cleanup-archives/*` and `.moru/recovery-*` items older than a day only
when their checkout commit or every file is on the origin default branch.
`--discard <name>` needs the same owner message evidence as a named discard.
Deletion receipts and unproven items stay. HQ closeout and ticks run it.

HQ also retires a checkout holding a superseded draft or check files once its request
is done and the receipt shows work for that repository on the default branch. It first
saves `draft-<checkout>-*` here: patches, untracked files and check files up to 8 MB.
Larger files and build output are only listed. The next pass removes the checkout.
Open or draft-only requests, keep reasons, unmerged commits, live processes and
private ignored files keep the checkout.
Draft archives expire after 14 days if the checkout is gone and the recorded result is
still on the default branch. Other drafts stay until an owner discards them.

## Registered Task Worktrees

Pass the absolute path from `git worktree list --porcelain` for a merged sibling
checkout. Registration, owner, branch and tip must agree. Keep aliases, unknown
owners and active builds. Only an explicitly scoped discard removes a dirty one.

## Inspect First

1. Repo-local policy for integration and protected branches. Resolve the work
   owner's hosting account ID via `common/skills/branch-strategy/SKILL.md`
   (`<account-id>/<work-unit>/<description>`, first segment = owner) across
   personal, shared, and company repos.
2. `git fetch --prune`, then `git worktree list` and `git branch -vv`.
3. For a multi-item request, inventory every in-scope branch, worktree and
   stash before declaring the investigation complete. Classify each as
   integrated/safe, active/dirty, protected, unmerged, uncertain, or out of
   scope, with evidence and next action. Continue independent checks and approved
   deletions when one item is blocked; never claim an unexamined item is unsafe.

## Deletion Gates

### Ownership

Delete only branches whose owner segment matches the verified hosting account ID
for the target host, unless the user directly authorizes an exception. Preserve
and report branches owned by others or lacking an owner prefix. Commit authors,
shared tips, local-only status, and missing upstreams never establish ownership.
Honor explicit user instructions covering named ownerless items; a question or
approval about one subset does not narrow the rest of an existing request.

### Protected Branches

Preserve the integration branch, `main`/`master`/`trunk`/`develop`, and repo-declared
protected branches. A `release/*` branch present on any configured remote is
protected, including its local copy.

A local-only `release/*` branch is eligible for normal cleanup if a settled HQ
sub-run record binds that exact branch to its checkout, or the owner directly
requests deletion of that named branch. Check live remotes for the same branch
name and prove the exact local tip is an ancestor of the live origin default.
An unavailable remote, unresolved proof, dirty or active checkout, or moved tip
blocks removal. Remove the checked worktree normally and use `git branch -d`.
This exception applies only to the local branch and its linked worktree. Tags
and remote refs are outside its scope.

New HQ worktrees use owner-qualified task branch names outside the reserved
`release/*` and integration branch names. HQ preflight refuses reserved names.

### Merge Judgment

Use the cheapest authoritative evidence and stop once it decides the branch:

1. For PR-backed branches, fetch once immediately before classification and
   query the forge once for all candidates. A PR is sufficient proof when its
   state is `MERGED`, its base is the integration branch, and its recorded head
   SHA equals the fetched remote branch tip. Delete that branch without an
   ancestry check, `git cherry`, content diff, or repeated per-branch PR query.
2. A PR that is open, closed without merge, aimed at another base, or whose
   head SHA no longer matches the branch tip is unmerged. Preserve it and stop;
   do not run content-equivalence heuristics trying to turn it into a deletion.
3. Without an authoritative PR record, fall back to
   `git merge-base --is-ancestor <branch> origin/<integration>` against the
   remote default branch. The shared `agent_checkout_judgment.default_integration_ref`
   resolves `origin/HEAD`, or the published `main`, `master`, `trunk`, or `develop` when the
   symbolic ref is absent. Use the local default only when the repository has
   no remotes. A configured origin with no known default tip blocks cleanup.
   The shared integration judgment accepts ancestry, complete `git cherry`
   patch equivalence on a merge-free branch range, or a successful
   `git merge-tree --write-tree` whose result equals the default branch's tree.
   Preserve active, locked and dirty checkouts. Verify the exact branch tip and
   integration evidence immediately before deletion. Try `git branch -d` first.
   Use `git branch -D` only with explicit authority and verified integration
   evidence for that exact tip.
4. A task branch that is not in the default branch is also integrated when a
   surviving local branch, or a live remote branch, holds all of its commits
   (`git cherry`, no merge commits) and the same final content on every path it
   changed. The carrier cannot be deleted by the same command. Protected,
   release, active, dirty and locked rules still apply. Delete with
   `git branch -D` in its own command; the gate verifies this evidence.
5. When the user requests investigation of locally integrated work without a PR,
   inspect all branch-only commits with patch equivalence and compare candidate
   integration commits and paths when patches differ. Treat matches as evidence
   (distinguishing identical patches, reviewed changes, and unresolved diffs)
   and retain branch tips for recovery. Never override an authoritative unmerged
   PR with these checks.

### Worktree State

Uncommitted changes in a branch's worktree mean in-progress work. Preserve both
the worktree and the branch even when the branch tip is merged.

## Process

Keep one before/after snapshot. Batch independent reads; keep removals and
branch deletions sequential. Reuse fresh lookup evidence when state is
unchanged; after interruption, refresh preconditions once.

1. `git fetch --prune`; classify each worktree as clean, dirty, or gone-directory.
2. `git worktree prune -v` to drop registrations whose directory is gone.
3. Remove clean worktrees whose branch passed all gates with
   `git worktree remove <path>` before deleting the branch (keep worktrees
   whose requested push or other delivery is still pending).
   Allow time for large build dirs. After an interruption, re-confirm merge state before retrying normal removal.
4. Re-fetch only if slow worktree removal occurred after classification.
5. Remote deletion (explicit request only): show the classification table, then
   batch the approved deletes into one push bound with
   `--force-with-lease=refs/heads/<branch>:<sha>`.

## Recovery

Log the tip SHA of every branch before deleting it (`git branch <name> <sha>`
locally, or re-push the recorded SHA remotely).

## Do Not

- Do not commit or push content changes from a cleanup task.
- Do not delete unowned branches. Use the remote integration branch unless
  retiring the same task after settled local-only integration as described above.

## Stop If

- Integration branch, naming policy, or ownership is unresolved without user exception.
- An authoritative PR is not merged, integration evidence is insufficient, or a leased deletion reports a moved tip.
- A branch is checked out, dirty, active, protected, or outside authorized ownership.

## Report

Report before/after counts (worktrees, local/remote branches), logged SHAs of
deleted branches, any cleanup incidents, and coverage of all requested item
types (including uninvestigated items and every preserved item's concrete
reason). A successful cleanup gate or a partial deletion is not proof the entire
request is done.
