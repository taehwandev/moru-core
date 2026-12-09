---
keyflow_id: sys_agent_runtime_setup
status: review
type: human-reviewed-needed
---

# Agent Runtime Setup

Use this when installing or wiring Moru Core into a runtime or a repository:
which entries an installer may own, which setup mode a request needs, and how a
runtime finds the project it is meant to work in.

The execution contract a runtime follows once it is wired -- the capsule, the
required flow, the model tiers -- is
`docs/skills/agent-runtime-integration/references/current-guidance.md`.

## Installer Ownership Boundary

A runtime reads one settings file, so every installer writes into a space it
shares with tools it knows nothing about. Setup, update, repair, and uninstall
may touch only entries whose provenance is readable, and provenance must be
something the installer produced, not something it recognises.

| Signal | Verdict |
| --- | --- |
| a unique alias inside the command the installer generated | ownership |
| a marker block the installer emitted around its lines | ownership |
| a matching timeout, event, or install directory | resemblance |
| an environment value another product also sets | resemblance |
| the absence of another product's file | not proof that product is gone |

Resemblance is where this goes wrong, because two products configuring the same
runtime naturally look alike. Two hooks on the same event with the same timeout
prove nothing about who wrote either. An environment entry is the hardest case:
its value is the same string whoever set it, so an installer that removes it on
value equality will eventually delete a live setting belonging to something
else. Record what was actually written, keep that record in the installer's own
state directory, and remove only what the record names. A stale entry left
behind is a cheaper failure than a working one deleted.

Removal granularity matters as much as the predicate. Configuration formats
group entries, and dropping a group to remove one owned entry takes its
neighbours with it. Filter within the group and keep the rest.

Never write into another product's install tree, and never make setup depend on
another product being installed. When a companion tool is absent, degrade to
doing less rather than to cleaning up on its behalf.

Synchronous lifecycle hooks must be bounded, whoever owns them: a runtime kills
what overruns, and the failure surfaces as that lifecycle event failing rather
than as the slow hook being named. When diagnosing a hook timeout, identify the
owning command first — the reported failure is the event, not the culprit — and
leave the fix with the product that owns it. Implementation details of another
product's hook belong in that product's documentation, not here.

## Setup Modes

Select one mode before wiring a runtime:

- Existing local install: required by default when Moru Core is already
  present on the machine. Reuse that root and do not clone another copy unless
  the user explicitly approves a new copy after seeing the found path.
- First-time local shared install: clone once to a stable path such as
  `~/.moru/core` when no usable root exists.
- Team-pinned install: use a submodule, vendored dependency, or workspace
  dependency when every teammate and agent must use the same reviewed version.

A usable root contains `AGENTS.md`, `index.md`, and `scripts/workflow.py`.
Validate the selected root with:

```text
<MORU_LAUNCHER> workflow validate
```

Moru instructions reach every agent through the `moru` launcher
([`moru-cli`](https://github.com/getmoru/moru-cli)): install it, run
`moru setup` once, then start agents with `moru` or
`moru <claude|codex|agy|gemini|grok>`. It injects the Moru Core harness at
launch, so nothing is written into global instruction files or target repos.

Check runtime hooks and permission allowlists with:

```text
<MORU_LAUNCHER> setup-agent-hooks --check
```

If hooks or permissions are missing, ask for approval to write
user-level runtime config, then run:

```text
<MORU_LAUNCHER> setup-agent-hooks
```

Without a `--runtime` selector, that one command configures every detected
Claude, Codex, AGY, and Grok installation. It writes no instruction bridge; it
reports whether `moru` is installed and how to install it (advisory: `--check`
does not fail on it), and points at the cleanup below when an older bridge block
remains. Each managed merge is idempotent, so the
same command is also the convenient repair path after updating Moru Core;
merging or pulling the repository alone never rewrites user-level runtime
settings.

On macOS, the same setup also installs and loads one Moru-owned LaunchAgent for
the selected Moru root. It runs the bounded `agent-os-maintenance.py
--all-projects` pass at login and every 24 hours over the Moru root, every
project in `~/.moru/projects.json`, checkouts with Moru run state directly under
the search roots (never Desktop, Documents or Downloads unless registered), and
their `.moru/worktrees/*`, without a daemon or per-agent polling loop. Unfinished
runs untouched for 30 days are settled, registry records and run directories
share that window, and packets the registry no longer records are removed after
14 days. Active or recently live-owned runs and unclassified directories remain
fail-closed and are not deleted. `--dry-run` prints per-checkout counts only. `--check`
reports the scheduler missing when either its plist or loaded service is absent.

To repair only one runtime without touching other agent settings, pass its
runtime selector. For example, Codex-only setup uses:

```text
<MORU_LAUNCHER> setup-agent-hooks --runtime codex
```

To apply automatic approval review on another computer, explicitly opt in:

```text
<MORU_LAUNCHER> setup-agent-hooks --runtime codex --codex-auto-review
```

This selects `approvals_reviewer = "auto_review"` in the local Codex config.
Ordinary setup preserves the existing reviewer, including an unset selection.
The option leaves `approval_policy`, sandbox settings and permission profiles
unchanged. `--dry-run` previews the change; `--check` reports a pending change
without writing. Pulling Moru alone does not apply the local setting. Use a
Codex version supporting automatic review; the supported values are documented
in the [official configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference)
(verified 2026-10-09 with Codex 0.161.0).

A runtime-scoped check or repair validates and changes that runtime's managed
hooks and permission rules only.

Legacy bridge cleanup: earlier setups wrote a managed "Moru Core Runtime
Bridge" block into `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`,
`~/.gemini/GEMINI.md`, `~/.antigravity/AGENTS.md`, and
`~/.grok/rules/moru-core.md`. With `moru` those instructions arrive twice.
Preview and remove only those managed blocks (current, `BEGIN/END MANAGED
RUNTIME BRIDGE`, and any `<name>-runtime-bridge` marker pair); every other byte
stays, and the Moru-owned Grok rule file is deleted once empty:

```text
<MORU_LAUNCHER> setup-agent-hooks --cleanup-runtime-bridges --dry-run
<MORU_LAUNCHER> setup-agent-hooks --cleanup-runtime-bridges
```

This setup is global because the Moru Core Python wrappers and graph-backed
document routing are shared by every target repo. Keep it narrow: install or
repair only Moru Core-managed hooks and allow only
Moru Core-managed entrypoints and suffix-aware runtime matchers. Do not
broadly allow `python3`.

The per-runtime results of that setup are split by topic:

- `docs/skills/agent-runtime-integration/references/runtime-hook-install.md` covers what it installs
  for Codex, Claude, and AGY: the Codex `Stop` hook, native agent roles,
  permission profile, launcher, mailbox entrypoint, status lines, the Spill
  label bridge, and the legacy instruction-file bridge cleanup.
- `docs/skills/agent-runtime-integration/references/runtime-write-isolation.md` covers the PreToolUse
  enforcement hooks, exact-session run evidence, worktree write isolation,
  Git and Bash permission boundaries, and shell mutation bracketing.

If a usable root is found, runtime setup must stop install selection there and
reuse it. Do not download, clone, vendor, copy, overwrite, or add a second root
unless the user approves this question:

```text
Moru Core already exists locally at <path>. Do you want me to download or
pin a new copy anyway, or should I reuse the existing root?
```

## Project Discovery Entry

When a runtime starts from a personal directory such as `~`, or when the target
repo is not explicit in the current request, resolve the project before reading
project docs or running task commands. Use the local entry helpers:

```text
<MORU_LAUNCHER> project-discover --request "<USER_REQUEST>" --cwd "<CURRENT_DIRECTORY>"
<MORU_LAUNCHER> agent-entry --runtime <codex|claude|antigravity|generic> --request "<USER_REQUEST>" --cwd "<CURRENT_DIRECTORY>"
```

`project-discover.py` returns one of three states:

- `selected`: a single target project is safe to use; open its instruction
  files before project work.
- `ambiguous`: multiple candidates have comparable evidence; ask the user to
  choose one before reading project docs, editing, testing, committing, or
  reporting completion.
- `not_found`: no usable project was found; ask for the target path before
  project work.

`agent-entry.py` wraps the same discovery result with the Moru Core root,
workflow script, preflight script, finish-check script, selected project
instruction files, workspace scope guidance, runtime launch guidance, and
next-step checklist. User-level runtime bridges should call it when the current
working directory might not be the target project.

Project discovery uses safe local evidence only: explicit paths in the request,
the current working directory, common project markers, repo-local instruction
files, configured search roots, and an optional local registry. It does not
scan broad home directories by default; pass `--search-root` for a known parent
or `--include-default-search-roots` only when the user accepts that broader
search cost and ambiguity risk. It must not use prompt guessing as a substitute
for a selected project. If the result is ambiguous or missing, stop and ask.

Optional local project registry:

```json
{
  "projects": [
    {
      "root": "~/Downloads/nunu-os-main",
      "aliases": ["nunu", "nunu-os"]
    }
  ],
  "workspace_groups": [
    {
      "name": "product-x",
      "aliases": ["product-x"],
      "members": [
        {
          "role": "app",
          "root": "~/GitHub/product-x-app",
          "aliases": ["app", "desktop"]
        },
        {
          "role": "web",
          "root": "~/GitHub/product-x-web",
          "aliases": ["web"]
        }
      ]
    }
  ],
  "search_roots": ["~/Documents", "~/Downloads"]
}
```

Store that file at `~/.moru/projects.json`, or pass a specific path
with `--registry`. The registry is local machine state and may contain personal
paths; do not commit it to target repos. This is separate from global
retrospective lessons, which must remain reusable and path-free.

Use `workspace_groups` when a product alias can mean several repos, such as an
app shell, web surface, shared API, or docs repo. If only the group alias
matches the request, discovery should not guess a single repo. It should return
the primary candidates and require a target decision. If a member alias also
matches, such as `web` or `desktop`, that member can become the selected
primary repo.

## Runtime Launch Root Discipline

Project instructions and runtime launch roots solve different problems.
`AGENTS.md`, `CLAUDE.md`, `CODEX.md`, and `.agents/README.md` tell the agent
what behavior to follow. They do not grant filesystem write scope. When a
runtime starts from `~`, a workspace parent, or a different repo, first run
`agent-entry.py`; when it returns `selected`, start or relaunch the runtime with
the selected target project as the primary workspace.

For Codex, launch through `moru` from inside the selected repo:

```text
cd <TARGET_REPO> && moru codex
```

When the current task may also edit or run shared Moru Core files, pass the
selected Moru Core root explicitly after `--`:

```text
cd <TARGET_REPO> && moru codex -- --add-dir <MORU_ROOT>
```

Use `--add-dir` only for additional roots that belong in the current session's
workspace. Prefer one selected target repo over broad parent folders such as
`~/GitHub` when the target is known. Do not use unrestricted filesystem modes
as the default fix for missing workspace roots.

`agent-entry.py --runtime codex` includes these launch commands in its
`runtime_launch` section after project discovery succeeds. User-level runtime
bridges may show this section to the operator or use it as a relaunch hint, but
they must still stop on `ambiguous` or `not_found`.

## Cross-Repo Scope Checkpoint

For multi-repo products, distinguish the primary repo from secondary repos:

- Primary repo: the repo whose user path or acceptance result defines success
  for the current task.
- Secondary repo: a repo that may need to be read or changed because it owns a
  web route, app bridge, shared contract, API schema, configuration, docs, or
  other source of truth.

Start with the primary repo when the request is clear. During orientation, stop
for a workspace scope checkpoint before writing to a secondary repo. The
checkpoint must state:

```text
starting primary:
new source of truth:
secondary repo:
mode: single-repo | primary-led secondary read | primary-led secondary write | multi-session
write scope:
verification:
session model:
```

Use these modes:

- `single-repo`: only the primary repo is changed and verified.
- `primary-led secondary read`: the primary repo remains the only write target;
  the secondary repo is inspected to confirm contracts or behavior.
- `primary-led secondary write`: the primary repo owns acceptance, but a small
  secondary repo change is needed. Use one session with the primary as `-C` and
  the secondary as an added workspace only when the write scope is small and
  clearly bounded.
- `multi-session`: both repos need meaningful implementation, verification, or
  commits. Use separate sessions and a lead agent or lead checklist for the
  shared contract, ordering, verification, and commit split.

Do not silently broaden from one repo to another because investigation found a
related file. If the secondary change is more than a small bounded contract,
route, bridge, config, or docs update, prefer `multi-session`.

When wrapper finish evidence is available and a secondary repo was written,
record one of these checkpoints through the gate hook before finish:

```text
agent-hook.py gate --gate-name "workspace scope checkpoint" --status SUCCESS --gate-evidence "<checkpoint evidence>"
agent-hook.py gate --gate-name "scope expansion checkpoint" --status SUCCESS --gate-evidence "<checkpoint evidence>"
agent-hook.py gate --gate-name "cross-repo scope checkpoint" --status SUCCESS --gate-evidence "<checkpoint evidence>"
```

The finish-check policy validates that the evidence names the starting primary
repo, secondary/source-of-truth repo, chosen mode, and cross-repo verification.

## Long-Lived Repo Setup

Agents started through the `moru` launcher receive the Moru harness directly,
so a repo needs no committed routing block. Do not add one by default; with
`moru` its instructions arrive twice. When an existing repo carries a managed
`BEGIN/END MANAGED MORU CORE ROUTING` (or `POINTER`, or legacy `TAO AGENT OS`)
block, remove only that block, keep every repo-owned line, and keep
`CLAUDE.md`/`GEMINI.md` importing `AGENTS.md`.

The rest of this section applies only when the user explicitly wants a repo to
carry Moru routing for runtimes started without `moru`. In that case, add a
short routing block to the instruction file each agent runtime reads:

- Codex-style runtimes: `AGENTS.md`.
- Claude-style runtimes: `CLAUDE.md`.
- Codex-specific local docs: `CODEX.md` when the repo already uses it.
- Gemini/Antigravity/AGY: `AGENTS.md`.
- Generic agents: the project instruction file the runtime actually reads, or
  `.agents/README.md` when the repo uses a shared agent folder.
- Personal or global runtime docs: treat these as optional Step 2 bridge work.
  Update them only when the user chooses the stronger future-behavior setup.
  Examples include `~/.codex/AGENTS.md`, `~/.claude/CLAUDE.md`,
  `~/.antigravity`, `~/.antigravitycli`, and `~/.antigravity-ide`.

Prefer one canonical instruction file, usually `AGENTS.md`, when all active
runtimes read it. When `CLAUDE.md`, `CODEX.md`, `.agents/README.md`, or
Antigravity CLI docs already exist, update them in the same application pass so
they point to the selected Moru Core root or back to `AGENTS.md`. Do not
create a separate runtime-specific file only to duplicate guidance that the
runtime already reads from `AGENTS.md`.

Every runtime bridge must explicitly tell the agent to read the current target
project's own instructions first. Do not rely on implicit discovery. State the
runtime-specific entrypoint directly: Codex-style agents should read the current
project's `AGENTS.md`, Claude should read the current project's `CLAUDE.md`
when present, Codex-specific setups should read `CODEX.md` when present, and
Gemini/Antigravity/AGY should read the current project's `AGENTS.md`.
Then tell the agent to follow Moru Core as shared guidance only after those
local instructions.

After the start hook and required-doc reading, runtime bridges must also tell
the parent agent to consume `parallel_execution.delegation_policy`. When
the active runtime exposes workers and the multi-agent collaboration skill finds
at least two meaningful disjoint slices with a stable contract, integration
owner, and focused verification, the parent delegates automatically without
waiting for explicit user multi-agent wording. Otherwise it records the
concrete serial reason. At each parent-to-worker boundary, run `agent-hook.py
handoff` to refresh and validate the shared execution capsule before a worker
reuses parent startup evidence.
Keep eligibility and capsule details in their canonical shared skills; the
bridge is only the invocation pointer. Map eligible execution to the runtime's
native primitive: Codex subagents/parallel workers, Claude Agent/Task workers,
or the Gemini/AGY Antigravity parallel runner.

Use `templates/repo-agents-routing.md` as the source block. Keep the block
short and point to:

```text
<MORU_ROOT>/AGENTS.md
<MORU_ROOT>/index.md
<MORU_ROOT>/scripts/agent-entry.py
<MORU_ROOT>/scripts/project-discover.py
<MORU_LAUNCHER>
<MORU_ROOT>/scripts/workflow.py
<MORU_ROOT>/scripts/setup-agent-hooks.py
<MORU_ROOT>/scripts/agent-preflight.py
<MORU_ROOT>/scripts/agent-finish-check.py
```

For committed repo-local instruction files, keep the root reference portable.
Use `${MORU_HOME}` when each machine can set the variable, or a
repo-relative pinned path such as `.agents/moru-core` when Moru Core is
kept with the target repo. Do not commit personal absolute paths such as
`/Users/.../moru-core`; keep them in shell environment setup, one-shot
prompts, or uncommitted user-level runtime bridges only.

Do not paste the full Moru Core library into runtime-specific files.

Project-local knowledge under `.codex`, `.claude`, and `.agents` remains
independently owned project input and must not be hidden by a blanket
runtime-directory rule.

## One-Shot Prompt Setup

Use one-shot prompting when:

- the target repo is not wired yet
- the agent runtime does not automatically load repo instruction files
- you are using a web chat or temporary session
- you want Claude, Gemini/Antigravity/AGY, or another agent to follow
  Moru Core for one task without changing repo files

Paste `templates/use-moru-prompt.md` into the agent, replacing the
target repo, task, Moru Core root, and VibeGuard docs placeholders.

The prompt explicitly tells the runtime to read `AGENTS.md` and `index.md`,
because not every agent automatically discovers Codex-style `AGENTS.md` files.
