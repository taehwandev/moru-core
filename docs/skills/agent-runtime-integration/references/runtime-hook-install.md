---
keyflow_id: sys_agent_runtime_hook_install
status: review
type: human-reviewed-needed
---

# Agent Runtime Hook Install

Use this when changing or diagnosing what `setup-agent-hooks` installs for each
runtime: Codex and Claude hooks, native agent roles, the Codex permission
profile, the stable launcher and mailbox entrypoint, status lines, the Spill
label bridge, and the legacy instruction-file bridge cleanup. Setup modes and
the command itself are in
`docs/skills/agent-runtime-integration/references/runtime-setup.md`.

## Muse Code

Muse Code 1.4.28 and later accept the system instructions that the `moru muse`
launcher injects. Install the opt-in hooks and named roles with
`<MORU_LAUNCHER> setup-agent-hooks --runtime muse`. Setup uses the Muse
configuration directory (`$XDG_CONFIG_HOME/muse` or `~/.config/muse`) and
preserves unrelated settings. Preview with `--dry-run` and check with `--check`.

The PreToolUse hook routes Muse's shell tools (`shell`, `bash`, `powershell`,
`exec_command`, text typed by `bash_input`) and file tools (`write_file`,
`edit_file`, `multi_edit`, `apply_patch`) through the shared workflow gate.
Read-only tools and Muse's own session tools (memory, goals, schedules,
subagents) pass; any tool naming a `path` is gated as a write of it. Code mode
(`code_exec`) and any other tool whose name does not read as read-only are
denied, so a new Muse tool never mutates ungated. Stop checks finish evidence
for the same native session or child thread. The explorer and reviewer roles
disallow every shell and file tool. Muse retains its own tool approvals and
sandbox.
Run headless sessions as `moru muse -- exec <prompt>`. The echo provider
does not accept appended system instructions, so use `--no-harness` for
an echo-only launch check.

## Codex And Claude Installs

For Codex, the same setup also merges one Moru Core-owned `Stop` hook into
`~/.codex/hooks.json` without replacing unrelated hooks such as local metering.
It installs three namespaced native agent files from
`templates/codex-agents/` into `~/.codex/agents/`: `moru_explorer` gathers bounded
read-only evidence, `moru_worker` implements an assigned slice, and
`moru_reviewer` reports correctness and verification risks without editing.
They reuse the rules in
`common/skills/agent-operating-skill/references/runtime-collaboration.md`.
A first-line Moru marker declares ownership. Setup refreshes only managed files,
preserves unrelated roles, and reports a conflict for an unmarked same-name
file, a symlink, or a non-file path instead of overwriting it; customize a
separately named role.
`--dry-run` and `--check` only inspect; check fails on missing, stale, or
conflicting roles, and installation fails on a conflict.

Codex TOML roles require `name`, `description`, and `developer_instructions`
and may set other config keys such as `sandbox_mode`, which Moru's explorer and
reviewer set to `read-only`; see the
[official subagent documentation](https://learn.chatgpt.com/docs/agent-configuration/subagents)
(verified 2026-10-08). Model and reasoning settings inherit.
Setup preserves `[agents]` settings such as a disabled state or concurrency
limit; a two-agent local limit is:

```toml
[agents]
max_concurrent_threads_per_session = 2
```

This limit excludes the main thread. Enabled agent tools never bypass the
eligibility rule or a valid handoff. Restart the client to load new roles.

It adds Codex's native `five-hour-limit` and `weekly-limit` items to
`tui.status_line`, preserving the existing item order and every unrelated
setting. When no status line was configured, it keeps Codex's default model and
current-directory items before the two limits. Codex itself supplies and draws
the remaining percentages, so this does not install a poller, call another API,
or depend on Agent Cat. The bottom line currently formats those built-ins as
compact text such as `5h 60% left · weekly 6% left`; the larger `/status` panel
is the Codex surface that draws block gauges. Codex exposes no custom renderer
slot for making the bottom line mirror that panel. Start a new Codex session
after setup to see the line.
The setup also maintains a Moru-owned `moru-workspace` permission profile in
`~/.codex/config.toml`. The profile extends Codex's built-in `:workspace`
profile and adds only exact generated worktree roots. A scoped target repair,
for example `setup-agent-hooks --runtime codex --target <TARGET_REPO>`, adds
`<TARGET_REPO>/.moru/worktrees` and does not write `.claude/settings.json`.
Existing user roots, default selection, `approval_policy`, `sandbox_mode`, and
network settings are preserved. Setup never selects this optional profile.
Without a selected default, setup skips creating optional profiles; existing
profiles without a default are reported as incomplete. Codex 0.154.0 rejects
profiles without `default_permissions`, so TOML syntax checks alone are insufficient.
Older setup selected the pre-rename workspace profile automatically;
updating alone does not undo a saved selection, whose provenance is unknown.
Setup reports a notice when that selection remains, without changing it.
With the user's explicit authorization, run
`python3 scripts/setup-agent-hooks.py --reset-codex-permission-default` to
replace that top-level Moru selection with the built-in `:workspace` default,
or repair a missing default when profiles remain. Never delete only the default
while retaining profiles. `--dry-run` previews the change;
`--check` exits nonzero when repair would occur. This migration does not run
other installers, remove the optional profile, or grant network/Full access.
Other selected profiles and explicit user policies remain untouched.
Reconnect the host and verify effective permissions separately: setup readiness
is not proof of network access, and changing a file does not change the active
session's sandbox. A DNS error alone does not identify which policy is active.
The installed Codex bridge also distinguishes tool-session state from execution
evidence. A result that only supplies a running cell or session id does not
prove that an escalated command started. The canonical waiting and recovery
contract is `CODEX_APPROVAL_WAIT_BRIDGE_PHRASE` in
`scripts/support/runtime_bridge.py`. Quiet waits call for read-only process or
target-state diagnosis, not automatic cancellation. Keep one pending equivalent
request and resume it with the matching wait tool. Do not attribute the delay
to hooks or tests without evidence. For an idempotent local command that
normally completes immediately, the phrase allows one bounded wait and then a
confirmed interrupt once it reports no progress and target-state evidence still
shows no side effect. Outside that recovery, cancel only for a user stop, an
explicit failure/timeout, or evidence that the request cannot progress;
unconfirmed execution alone is not that evidence. Before retrying, confirm the
cancelled request is no longer pending and reconcile possible side effects.
Never automatically retry a non-idempotent external write.
`start` binds evidence to Codex's exact `CODEX_THREAD_ID`; the Stop gate acts
only when that same session still owns an active run. It continues the turn
once with the remaining `finish` and same-closeout skill-maintenance work, then
stops an unchanged second attempt explicitly instead of looping or reporting a
false completion. A successful `finish` closes the run and lets Stop proceed, and so does a
settled `cancel`: both write a per-session record that the gate reads, and a
cancellation settles only against a verified clean checkout.
If the Codex launcher process is replaced while `CODEX_THREAD_ID` survives, a
lifecycle hook may reclaim only that exact session's run and only after the
recorded process owner's death is proven. The atomic takeover increments the
resume generation; a live owner, different session, settled run, or public
packet-less `resume --last` request remains refused.
For Claude, `setup-agent-hooks.py` installs a stable user-level launcher at
`<MORU_LAUNCHER>` and writes the current checkout to
`~/.moru/moru-root`. Rerun setup after moving or migrating
Moru Core so the pointer is refreshed without changing the Claude hook
command.
Claude setup installs the same roles from `templates/claude-agents/*.md.template`
(not `.md`, so doc validators skip them) into `~/.claude/agents/` under the
Codex ownership rules; frontmatter must open the file, so the marker is a YAML
comment on line two. Roles use `model: inherit`; explorer and reviewer set
`disallowedTools: Edit, Write, NotebookEdit` and keep Bash read-only by
instruction. Load them in a new session; pick one by `subagent_type`.
Claude still applies settings `ask` rules after a PreToolUse hook allows a
call, so a user `ask` rule naming a Git subcommand the gate approves as
ordinary (for example `Bash(git -C * rebase *)`) re-prompts it inside a task
worktree, and no allow rule cancels it. Claude setup, including `--check`,
prints a stderr notice listing such rules in `~/.claude/settings.json`; it never
edits them or fails because of them (`scripts/support/claude_ask_override_notice.py`).

The same stable launcher exposes `agent-mailbox` for all configured runtimes.
Setup adds that entrypoint to the managed narrow permission surface and
refreshes each runtime bridge with two rules: check the current project's local
mailbox once at the start of a normal user-visible task, and use
`agent-mailbox send` for bounded reference context without a development run.
Only explicit execution-evidence sends require `handoff`. Users never choose
room or task ids; linked worktrees share the reference inbox.

Reference state stays under user-local `~/.moru/agent-mailbox/`; explicit
run-bound handoffs retain the project's `.moru/agent-mailbox/` store. Setup
does not install a provider adapter, daemon, LaunchAgent, watcher, polling
process, external API service, or background queue for it. Sending writes a
local packet only. An idle target remains idle and incurs no model use until
the user gives that product its next normal prompt; the runtime then consumes
the addressed local brief once and continues under its own current request and
normal lifecycle.

## AGY And Grok Gate Enforcement

The `PreToolUse` adapters (`moru-hook agy-hook pre-tool`, `moru-hook grok-hook
pre-tool`) enforce the shared gate the same way Claude's hook does.
`scripts/adapter_gate_policy.py` owns the mapping:

| Gate result | Runtime receives |
| --- | --- |
| deny | deny with the gate's reason |
| ask, someone at the screen | ask |
| ask, headless or auto-approving run, or unknown | deny naming the approval needed |
| gate could not run | allow, with a repair note |

- `MORU_AGY_GATE=advisory` / `MORU_GROK_GATE=advisory` opts out: deny and ask
  become a "not enforced" note. `strict` is no longer needed. `...=0` still
  disables the gate itself.
- Headless means the runtime process was started with a prompt (`agy -p`,
  `--print`, `--prompt`; `grok -p`, `--single`, `--prompt-json`,
  `--prompt-file`, `grok agent`). AGY with `--dangerously-skip-permissions`
  also gets a deny, because nothing documents that it still shows a hook's ask.
- Project-leader and hidden-subagent refusals are unaffected by the opt-out.
- Skipping permission prompts does not skip hooks. Grok documents that `deny`
  rules and hooks still apply under `--always-approve`, and that `grok -p`
  trusts the folder for the user's own `~/.grok/hooks/`. AGY loads
  `~/.gemini/config/hooks.json` in print mode with
  `--dangerously-skip-permissions`; its hook documentation does not state how a
  `deny` behaves there, so confirm that live after an AGY update.
- Both runtimes fail open when the hook process itself crashes or times out.
- Claude Code also runs the tool after a `PreToolUse` timeout by default. Setup
  installs the Claude gate with `onFailure: "block"` (Claude Code 2.1.295 or
  later), so a timeout or a launcher that cannot start refuses that call and it
  can be retried. A crash inside the gate stays an allow through
  `MORU_HOOK_SOFT_FAIL=1`.

## Status Line

Setup installs a managed `statusLine` entry. Claude and AGY use the shared
renderer in `scripts/support/statusline.py`. It reads the session payload and
displays the model, the starting directory and the remaining quota in that
order. Each quota gauge uses the corresponding window in `rate_limits`.

```
Opus 5 · ~/git/moru-core/…/gauge · 5h ██▊░░░░░  35% · 7d ███████▌  94%
```

The path names the directory the session **started** in, not the one it is
currently in. The runtime reports both (`workspace.project_dir` and
`workspace.current_dir`), and the difference is what makes the segment worth
reading: a label that moved under you answers a question nobody asked, while a
fixed one lets you recognise at a glance which checkout this window belongs to.
Home folds to `~`, and past `PATH_LIMIT` the middle segments give
way to `…` -- every task worktree sits under the same `.moru/worktrees`, so that
is the part carrying no information. The leaf is never truncated; a half-written
worktree name is worse than a long one.

The gauge fills to what remains, so it empties as the budget does. It is drawn
at eighth-block resolution because whole blocks round both 3% and 12% to no
cells at all, and an exhausted window and one with a sliver left are the two
states most worth telling apart -- eight cells of eight give 64 steps, so 1%
still draws. Its width is fixed and the percentage is padded, because the line
is redrawn constantly and a segment that changes width moves everything after
it.

The path is blue. The quota is cyan, yellow below `CAUTION_REMAINING_PERCENT`,
and bold red below `LOW_REMAINING_PERCENT`. The renderer uses the terminal's palette
indices rather than exact values, so a theme adjusted for colour vision applies
its adjustment instead of being overridden. The ramp avoids green, because green
and red are the pair most often collapsed, and its three entries differ in
brightness as well as hue. And colour is never the only signal: the gauge length
carries the same reading and a window running out keeps its `!`, so `NO_COLOR=1`
loses emphasis and nothing else.

That slot holds one command and other tools install into it, so the managed
entry never replaces what it finds: it puts Moru in front and passes the untouched
payload on through `--chain`, keeping that output beside its own. A managed entry
is recognised by the `MORU_STATUSLINE=1` prefix rather than by the script name,
because a chained third-party script may itself be named for the status line.
Reinstalling rewrites the launcher path and preserves the existing chain instead
of nesting a second copy.

AGY executes a managed `statusLine` command configured in
`~/.gemini/antigravity-cli/settings.json`. When rate limits or quota information
are provided on stdin as JSON, the renderer draws what is left using
runtime_quota; when rate limits are absent, it silently renders the active Moru
run progress (`task X/Y`). It reads the window shapes both Claude and Codex
emit, so a later Codex surface needs no third renderer.

Codex also has a status line -- `/statusline` configures it and `status_line`
stores it -- but it selects from a fixed list of built-in items instead of
running a command. That list includes `five-hour-limit` and `weekly-limit`, so
setup safely adds those two items to `tui.status_line` and emits a
`codex / statusLine` row with the actual merge result. Existing picker choices
and their order are preserved. The quota data and rendering remain Codex-owned;
Moru does not install a second renderer or read a session transcript for this
runtime.

A row's status word is the report's vocabulary, not prose: `print_results` marks
anything it does not recognise as MISSING, so a merger that has nothing to do
must return `ok` (optionally followed by its reason in parentheses), a dry run
that would act must return `would_update`, and a completed write must return
`installed`.

## Spill And Instruction Bridges

Spill token metering is an optional local bridge, not a Moru Core
dependency. Moru Core setup does not install token-usage event hooks; those
belong to the Spill installer. If the local Spill setup helper exists,
`setup-agent-hooks.py` may add Moru Core-managed safe workflow label hooks
and runtime env for that bridge. If the helper is absent, the setup removes
only those Moru Core-managed Spill label hooks/env and keeps the Python
wrapper permissions installed.

`setup-agent-hooks.py` no longer writes an instruction bridge block into any
runtime's global instruction file: the `moru` launcher injects the Moru Core
harness at launch (`claude --append-system-prompt`, `codex -c
developer_instructions=...`, `agy`/`gemini -i` or a prepended `-p`, `grok
--rules`). Setup reports a `moru / launcher` row (`ok` or `not_installed` with
install guidance; advisory) and, when an older block remains, points at
`--cleanup-runtime-bridges`, which removes only Moru's managed blocks
(`scripts/support/runtime_bridge_cleanup.py`). The AGY preflight no longer
fails on a missing `GEMINI.md`/`AGENTS.md` bridge. `scripts/support/runtime_bridge.py`
keeps the canonical contract phrases and the legacy block shape for that
cleanup and its tests; nothing installs them.

Delegated background workers (`moru-hook worker start`) always run through
`moru <runtime> --harness -- <runtime args>` by resolving the launcher
(`$MORU_CLI_BIN`, then `~/.local/bin/moru`, then `moru` on `PATH`), with the
same flags, prompt transport, resume and permissions; when the launcher is
missing, managed workers refuse to spawn and print the install hint instead of
falling back to a raw runtime binary. Visible workers open through the Moru
app's `moru-ade task run`, which chooses the program itself.
