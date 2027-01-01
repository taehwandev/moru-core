---
keyflow_id: sys_agent_runtime_notes
status: review
type: human-reviewed-needed
---

# Agent Runtime Notes

Use this for behaviour specific to one runtime or to shell command
classification: review reuse across shared-library updates, command effects and
user authority, and the Codex, Claude, Gemini/Antigravity/AGY and generic agent
notes. The shared execution contract is in
`docs/skills/agent-runtime-integration/references/current-guidance.md`.

## Runtime Notes

### Review reuse across shared-library updates

Keep the final integrated review. Project changes, altered route/run bindings,
changed acceptance code, configuration or guidance still invalidate its attestation.
For a separate Git-backed shared library, new review attestations also bind a
conservative content fingerprint: every tracked/nonignored input is included
except library tests and the explicitly enumerated shell-admission modules in
`agent_review_rules_inputs.py`. Those modules do not execute review or finish
acceptance; if that ownership changes they must leave the exclusion set.
Unknown files remain included. This is not a filename heuristic that declares
all scripts or documentation irrelevant, nor a permission to ignore warnings.

An unrelated shared commit can preserve the attestation only when that fingerprint
matches. Same-repository reviews, old attestations without this binding, non-Git
roots and failed/unstable captures retain exact-state validation. Project
fingerprints and final validation are not weakened. Unchanged shared Git state
uses the existing fast path; the content fallback runs only after shared drift.
Validation caches may still rerun their own affected checks conservatively;
that alone does not require repeating the human/agent review or restarting work.

Before integration, workers run focused checks of their owned changes. After
their writes settle, review and verify the integrated result. Reuse passing
checks only for unchanged covered inputs; rerun affected checks after a repair,
and broaden when dependencies or impact cannot be established. Do not substitute
test counts, file length or mock-only coverage for the requested observable result.

### Command effects and user authority

The shared shell classifier used by Codex and Claude separates a verified read
from a command requiring normal write checks. Its legacy `mutating` fallback
also contains unverified commands: it is not proof of a side effect, nor a
permanent ban on the executable. Do not request write authority merely to make
a read pass. When the user has already authorized a write, carry that exact
target and effect into writable workflow entry without asking the same question
again. A previous read-only run does not revoke the user's later authorization.
Native filesystem/network permissions remain independent of workflow evidence.

The pretool boundary refines the legacy fallback into `unknown` separately
from recognized writes. Its diagnostic names the unsupported boundary without
echoing arguments or credentials; it never grants execution permission. A
changed start intake or read-to-write transition gets a fresh run path, while
an unchanged intake reuses its run. Explicit evidence remains explicit. Only
successful registration settles superseded runs in the same runtime session;
failed entry must leave the earlier run intact. A new request also settles
the session's interrupted and failed runs in other checkouts, files untouched.
Active sibling claims (running, paused, resuming) stay independent, including
Claude subagents sharing the parent's session id (scope: worktree-hygiene guidance).

HTTP inspection is provider-independent. Use `curl -q` (or `--disable` as the
first argument) with GET/HEAD and stdout; this disables implicit curlrc actions
without reading private configuration. Explicit headers, including `-H @file`,
can supply authentication without printing its value. Supported presentation,
timeout and read options are classified by `scripts/claude_bash_http.py`.
Config loading, unknown options, uploads, request bodies, other methods and
file outputs retain normal write checks; an authorized write can use them.
Shell redirection, executable substitutions and chained writes are still
classified independently. A read classification neither authorizes arbitrary
external targets nor guarantees that a remote server implements GET safely.
Never claim authentication or event inspection succeeded from classification
tests alone; those require an observed service response within user scope.

Codex:

- Prefer repo-local `AGENTS.md` plus the routing block.
- Start Codex through the `moru` launcher from inside the selected target repo:
  `cd <TARGET_REPO> && moru codex` (or `moru codex --harness -- <args>` for
  headless workers). Deliberate raw judge calls that intentionally invoke a
  runtime CLI directly without the Moru Core harness are limited to
  `scripts/agent_review_acp.py` and `scripts/page_verify/verify_backend.py`.
- When continuing a session started outside its task worktree, use
  `git -C "<worktree>" <args>` for Git or
  `cd "<worktree>" && <command>` for other shell commands. Use an absolute,
  shell-quoted path, keep any supplied `workdir` consistent, and use absolute
  worktree paths for file-edit tools. Codex 0.155.1's
  [exec handler](https://github.com/openai/codex/blob/rust-v0.155.1/codex-rs/core/src/tools/handlers/unified_exec/exec_command.rs)
  sends only `tool_input.command` to `PreToolUse`, omitting `workdir`; the hook
  receives the session cwd. Moru cannot safely infer the missing execution
  directory from a bound run. Explicit command targeting preserves the real
  destination for both execution and inspection. Reuse the bound task after a
  location denial; do not restart its workflow or create another worktree.
  This compatibility path does not grant sandbox access, suppress native
  approval, or permit commands that explicitly target a protected checkout.
- Pass `-- --add-dir <MORU_ROOT>` only when the task must include the
  shared Moru Core root in the session workspace, such as maintaining
  Moru Core itself or editing shared runtime bridge files.
- Do not expect `AGENTS.md` or `.codex/rules` to change sandbox roots; they
  control behavior and permission matching, not the runtime's workspace root.
- When target setup is requested for Codex, register only the resolved
  `<TARGET_REPO>/.moru/worktrees` directory in the Moru-owned `moru-workspace`
  permission profile. Extend `:workspace` so Codex keeps its normal protected
  path controls while generated linked worktrees become writable without a
  repeated approval prompt when the user selects that profile. Installing
  worktree support must not set or replace `default_permissions`: filesystem
  access policy belongs to the user, not to the isolation workflow.
- Preserve unrelated `~/.codex/config.toml` settings and existing workspace
  roots, including `default_permissions`, `approval_policy`, `sandbox_mode`, and
  legacy workspace settings. Their presence does not prevent maintaining the
  optional Moru profile. Reject conflicts inside that profile, such as an
  explicitly denied requested root or a different base profile. Broader project
  access requires its own user-authorized roots; never infer parent-directory
  access from a request to set up worktrees. Existing Moru default selections are
  preserved, not silently migrated. A Codex-scoped target setup must not create
  or alter Claude project settings.
- Use `<MORU_LAUNCHER> start` once for multi-step work; do not run a second
  classify, route, or preflight sequence after it succeeds.
- Keep the managed Codex `PreToolUse` and `Stop` hooks enabled when the optional
  user-level runtime bridge is installed. It resolves only the active run bound
  to the current `CODEX_THREAD_ID` and delegates retrospective and reusable-skill
  enforcement to the provider-neutral `finish` validators; it must not infer
  outcomes from prompts, transcripts, diffs, or the last assistant message.
- Preserve unrelated entries when merging `~/.codex/hooks.json`. Identify the
  managed entries by the stable `codex-pretool-gate` and `codex-stop-gate`
  aliases, not by event, timeout, or neighboring hook shape. The pretool hook
  performs only deterministic mutation, worktree, ticket-branch, and active-run
  checks; routing, document selection, VibeGuard, and review stay outside the
  per-tool path.
- Moru Core command permissions belong in user-level
  `~/.codex/rules/default.rules` as narrow `prefix_rule` entries for the
  current `<MORU_ROOT>/scripts/*.py` files. The managed `cd` rule covers the
  directory-change command for newly generated worktree paths; it does not
  approve the following command, file edits, Git writes, or sandbox access.
- Generate direct `python3 <script>` argv prefixes for those same scripts using
  resolved absolute paths only. Agents should invoke these wrappers as direct
  argv commands, not through `$HOME`, `${HOME}`, `~`, relative paths, or shell
  `-lc` strings; once the absolute script path is a separate argv item, long
  trailing workflow arguments such as repeated `--gate-record` values are
  suffix-matched by the runtime policy and should not prompt again.
- When a Codex tool call needs escalation, request the persistent permission
  with `prefix_rule=["python3", "/absolute/path/to/moru-core/scripts/<name>.py"]`.
  Do not include changing arguments such as `--project`, `--request`, `--gate-record`,
  `$(pwd)`, or user-provided text in the saved prefix.
- Treat an exec result that only reports `Script running with cell ID ...` or
  a session id as transport state, not proof that the escalated command began.
  Follow `CODEX_APPROVAL_WAIT_BRIDGE_PHRASE` in
  `scripts/support/runtime_bridge.py` for the canonical waiting and recovery
  contract. Quiet waits call for read-only diagnosis, not automatic cancellation
  or inferred denial. Keep one pending equivalent request and resume it with the
  matching wait tool. For an idempotent local command that normally completes
  immediately, the phrase allows one bounded wait and then a confirmed
  interrupt once it reports no progress and target-state evidence still shows
  no side effect. Outside that recovery, cancel only for a user stop, an
  explicit failure/timeout, or evidence that the request cannot progress;
  unconfirmed execution alone is not that evidence. Before retrying, confirm
  the cancelled request is no longer pending and reconcile possible side
  effects. Never automatically retry a non-idempotent external write.
- `setup-agent-hooks.py` should leave only absolute, parameter-free
  Moru Core script prefix rules in the managed Codex block and remove stale
  Moru Core rules that were saved with `$HOME`, `${HOME}`, `~`, relative
  script paths, shell `-lc`, or command-specific arguments.
- Keep Codex-specific commands or sandbox notes in the target repo, not in the
  shared Moru Core.

Claude:

- If `CLAUDE.md` already exists, update it with the routing block or a pointer
  to `AGENTS.md`.
- If no Claude-specific file exists and Claude reads `AGENTS.md` in the target
  environment, do not create `CLAUDE.md` just for duplication.
- If Claude is operating from chat without repo instruction discovery, paste
  `templates/use-moru-prompt.md`.
- Tell Claude the exact Moru Core root path or a repo-pinned submodule path.
- Moru Core command permissions belong in the user-level
  `~/.claude/settings.json`, not repo-local `.claude/settings.json`, because
  the Moru Core `scripts/*.py` entrypoints are shared across projects.
- Claude managed hooks should call the stable launcher
  `<MORU_LAUNCHER>`, not a moving checkout path such as
  `/absolute/path/to/moru-core/scripts/workflow.py`. The setup script
  refreshes `~/.moru/moru-root` to the current checkout and
  removes stale managed hook commands that still point at old roots. The stable
  launcher supports both script aliases such as `workflow` and direct
  `agent-hook.py` subcommand aliases such as `start`, `handoff`, `review`,
  `checkpoint`, `resume`, and `finish`; these aliases must execute the hook, not skip with
  success.
- Claude Moru Core permissions should allow only that stable launcher and
  the narrow managed helper commands with the runtime's trailing wildcard form
  for arguments, for example
  `Bash(/absolute/home/.moru/bin/moru-hook *)`. Do not
  approve or document broad `python3`, relative `scripts/<name>.py`, or
  argument-specific variants for shared wrappers.
- A non-runtime Python query helper may run read-only in a protected checkout
  only when the environment inherited from Claude's parent process contains
  `MORU_CLAUDE_READ_ONLY_PYTHON_SCRIPTS`. The value is strict JSON with this
  exact shape:

  ```json
  {
    "schema_version": 1,
    "scripts": [
      {
        "path": "/canonical/absolute/path/to/query.py",
        "sha256": "<64 lowercase hexadecimal characters>"
      }
    ]
  }
  ```

  Generate that declaration in operator-controlled launcher setup before
  starting Claude. The path must already be canonical, must name a regular
  non-symlink file, and the digest must be the SHA-256 of its current bytes.
  Invoke it with the resolved Python executable used by the hook and repeat the
  same absolute canonical script path as the first operand; relative operands,
  including `cd /path && python query.py`, are never allowed. Arguments are not
  classified, so declare only a helper that cannot write for any accepted
  argument. `MORU_STATE_HOME/read-only-scripts.json` is not an authorization
  surface and is ignored.
- Remove `MORU_CLAUDE_READ_ONLY_PYTHON_SCRIPTS` from the parent environment to
  revoke all helper access. Editing a declared script revokes that entry
  automatically because its digest no longer matches; after an intentional,
  reviewed edit, compute the new lowercase SHA-256 and refresh the parent
  declaration before starting a new Claude process. Malformed JSON, unknown
  fields, duplicate paths, missing files, non-canonical or relative paths,
  symlinks, digest mismatches, and a Python executable other than the hook's
  current runtime all fail closed.
- The managed Claude `UserPromptSubmit` workflow label hook uses
  `workflow route triage --advisory`. That hook fires on every prompt and never
  sees the prompt text, so it has no request to classify: `--advisory` emits the
  document listing and label context while asserting no request intake and
  satisfying no downstream gate. It must not pass prompt content, and it must
  not use `--request-classified`, which is honored only for a delegated worker
  backed by a ready and valid parent execution capsule bound to the same exact
  request and workflow command. Work routes must use
  resolved-scope evidence such as
  `clear-scoped`, `answered ... separate actionable`, or `blockers resolved`;
  `classified`, `done`, `handled`, `clarified`, or `no blockers` is not enough
  by itself. `setup-agent-hooks.py` should replace stale managed Claude hooks
  that omit the evidence flag. The hook should fail soft when the root pointer
  is stale so Claude startup is not blocked before the user can repair setup.

Gemini/Antigravity/AGY:

- Use `AGENTS.md` as the project instruction surface that Antigravity reads.
- The managed user-level bridge installed by `setup-agent-hooks.py` must tell
  AGY to run `agent-entry.py` or `project-discover.py` before project work when
  it starts outside the target repo or cannot identify one clear target.
- The same bridge must require graph-backed routing/search before document
  selection so AGY reads route `required_docs` for the current task instead of
  depending on user-supplied keywords.
- Do not create an extra Antigravity-specific file only to duplicate guidance
  already available from `AGENTS.md`.
- If Antigravity-specific docs already exist, update their pointer in the same
  pass as the canonical instruction file.
- If local evidence shows a different active instruction surface, stop and ask
  before adding duplicate guidance.
- Do not assume Antigravity has loaded `AGENTS.md` unless local evidence or the
  user confirms that behavior; instruct it to read the Moru Core root
  explicitly when in doubt.
- Moru Core command permissions may live in
  `~/.gemini/config/config.json` or the legacy
  `~/.gemini/antigravity-cli/settings.json`, depending on the active AGY
  runtime. Runtime hooks remain in `~/.gemini/config/hooks.json` under the
  durable `moru` hook group (`<MORU_LAUNCHER> agy-hook ...`), whose
  `pre-invocation` handler caches prompt/entry guidance per user input and
  delivers unread `required_docs` in-process; setup retires any older standalone
  `moru-core` `agy_required_docs_hook.py` group once run from a durable root.
- AGY Moru Core permissions follow the same absolute-wrapper rule as
  Claude, using AGY's literal-prefix `command(...)` shape without Claude's
  `:*` or ` *` wildcard suffixes, for example
  `command(/absolute/home/.moru/bin/moru-hook)`.
  Avoid `$HOME`, `${HOME}`, `~`, relative script paths, and saved prefixes that
  include task-specific arguments.
- Antigravity runtimes bind active runs natively when
  `ANTIGRAVITY_CONVERSATION_ID` is present in the environment, and also support
  explicit `--runtime-session-id` (or `--run-id <run-id>` on post-start hooks)
  when a shell invocation does not export a conversation id. Spill tool
  detection prefers `ANTIGRAVITY_CONVERSATION_ID`, `ANTIGRAVITY_AGENT`,
  `ANTIGRAVITY_CLI_ALIAS`, and `ANTIGRAVITY_TRAJECTORY_ID` over a stale fallback
  `SPILL_AI_TOOL` environment variable.
- Do not open binary assets (`.glb`, `.blend`, `.fbx`, `.pyc`, `.wasm`,
  archives, fonts) or empty/malformed media files with `read_file`: AGY attaches
  non-text reads as multimodal media and aborts the turn with HTTP 400
  `INVALID_ARGUMENT` when the payload is unsupported, empty, or corrupted.
  Inspect binary metadata via shell tools (`ls`, `file`, `python3`);
  `agy_hook_adapter.py` enforces this guard in `PreToolUse` while allowing valid
  non-empty images and text files.

Generic agents:

- Use `.agents/README.md` or the runtime's documented project instruction file.
- If file discovery is unavailable, use the one-shot prompt.
