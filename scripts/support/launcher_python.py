"""Self-contained Python launcher compatibility body; single alias owner."""

LAUNCHER_SCRIPT = r'''#!/usr/bin/env python3
import os
import sys
from pathlib import Path

STATE_DIR_NAME = ".moru"
ROOT_POINTER_NAME = "moru-root"
REQUIRED_MARKERS = ("AGENTS.md", "index.md", "scripts/workflow.py")
SCRIPT_ALIASES = {
    "workflow": "workflow.py",
    "checkout-identity": "checkout_identity.py",
    "agent-hook": "agent-hook.py",
    "agent-preflight": "agent-preflight.py",
    "agent-finish-check": "agent-finish-check.py",
    "execution-capsule": "agent_execution_capsule.py",
    "agent-entry": "agent-entry.py",
    "project-discover": "project-discover.py",
    "setup-agent-hooks": "setup-agent-hooks.py",
    "agent-finish-status": "agent_finish_status.py",
    "agent-os-status": "agent-os-status.py",
    "agent-hq-report": "agent_hq_report.py",
    "agent-os-watchdog": "agent-os-watchdog.py",
    "agent-os-maintenance": "agent-os-maintenance.py",
    "agent-mailbox": "agent-mailbox.py",
    "mailbox-hook": "agent_mailbox_hook.py",
    "project-memory": "agent_project_memory.py",
    "work-cards": "agent_work_cards.py",
    "check-android-skill-manifest": "check_android_external_skill_manifest.py",
    "check-react-rn-skill-manifest": "check_react_rn_external_skill_manifest.py",
    "figma-validate": "figma-handoff/figma_validate.py",
    "figma-handoff": "figma-handoff/figma-handoff.py",
    "figma-live-smoke": "figma-handoff/live_smoke.py",
    "behavior-eval": "agent_behavior_eval.py",
    "experience-eval": "agent_experience_eval.py",
    "overhead-report": "moru_overhead_report.py",
    "pending-publication": "agent_pending_publication.py",
    "runs-prune": "runs-prune.py",
    "lessons-compact": "lessons-compact.py",
    "smoke-checks": "run_smoke_checks.py",
    "mutation-check": "mutation-check.py",
    "microsoft-decision": "research-triage/microsoft_decision.py",
    "codex-statusline-setup": "support/codex_statusline_setup.py",
    "loop": "agent_loop.py",
    "path-claims": "path_claims.py",
    "workflow-dispatch": "workflow_dispatch.py",
    "workflow-dispatch-launch": "workflow_dispatch_launch.py",
    "claude-pretool-gate": "claude_pretool_gate.py",
    "claude-statusline": "claude_statusline.py",
    "claude-continuation-hook": "claude_continuation_hook.py",
    "claude-stop-gate": "claude_stop_gate.py",
    "claude-prompt-hook": "claude_prompt_hook.py",
    "codex-pretool-gate": "codex_pretool_gate.py",
    "codex-stop-gate": "codex_stop_gate.py",
    "operator-review": "codex_operator_review.py",
    "agy-statusline": "agy_statusline.py",
    "agy-hook": "agy_hook_adapter.py",
    "grok-statusline": "grok_statusline.py",
    "grok-hook": "grok_hook_adapter.py",
    "muse-hook": "muse_hook_adapter.py",
    "doctor": "agent_doctor.py",
    "next": "agent_next_action.py",
    "context-budget": "agent_context_budget.py",
    "context-bundle": "agent_context_bundle.py",
    "worker": "agent_lab_worker.py",
}
HOOK_ALIASES = {
    "start",
    "cancel",
    "fingerprint",
    "handoff",
    "resume",
    "checkpoint",
    "gate",
    "gate-batch",
    "verify",
    "review",
    "finish",
    "skill-feedback",
    "skill-draft",
    "skill-curate",
    "skill-review",
    "skill-maintenance",
    "repair-verify",
}
# Calling agent-finish-check.py directly skips agent-hook.py's repair-cycle
# ceremony (the structural repair receipt checks in
# main()) entirely -- it is a lower-level fallback for human debugging only,
# never the normal agent path. Require an explicit opt-in so an agent cannot
# casually use it to dodge the wrapped `finish` hook's guardrails.
DIRECT_FINISH_CHECK_ENV = "MORU_ALLOW_DIRECT_FINISH_CHECK"
CHECKED_CALLBACKS = {
    "claude_pretool_gate.py", "codex_pretool_gate.py", "claude_stop_gate.py", "codex_stop_gate.py",
    "claude_continuation_hook.py", "claude_prompt_hook.py", "agent_mailbox_hook.py",
    "agy_hook_adapter.py", "grok_hook_adapter.py",
    "claude_statusline.py", "agy_statusline.py", "grok_statusline.py",
}

def main():
    if len(sys.argv) < 2:
        return _soft_fail("missing Moru Core script alias")

    script_alias = sys.argv[1]
    passthrough_args = list(sys.argv[2:])
    if script_alias in ("--help", "-h", "help"):
        # Agents reach for --help first; an unsupported-alias error cost them a call.
        print("usage: moru-hook <alias> [args]; moru-hook <alias> --help shows an alias's options")
        print("lifecycle: " + ", ".join(sorted(HOOK_ALIASES)))
        print("scripts: " + ", ".join(sorted(SCRIPT_ALIASES)))
        return 0
    if script_alias == "codex-statusline-setup" and passthrough_args:
        help_only = passthrough_args in (["--help"], ["-h"])
        print("usage: moru-hook codex-statusline-setup", file=sys.stdout if help_only else sys.stderr)
        return 0 if help_only or _env("MORU_HOOK_SOFT_FAIL") == "1" else 2
    if script_alias in HOOK_ALIASES or script_alias == "--version":
        script_name = "agent-hook.py"
        passthrough_args.insert(0, script_alias)
    elif script_alias == "agent-finish-check" and _env(DIRECT_FINISH_CHECK_ENV) != "1":
        return _soft_fail(
            "direct agent-finish-check is a human-debugging fallback and skips the "
            "finish hook's repair-cycle checks; run 'moru-hook finish' instead, "
            f"or set {DIRECT_FINISH_CHECK_ENV}=1 to use it directly on purpose"
        )
    else:
        script_name = SCRIPT_ALIASES.get(script_alias)
    if not script_name:
        return _soft_fail(f"unsupported Moru Core script alias: {script_alias}")

    root = _find_root()
    if root is None:
        return _soft_fail(
            "Moru Core root is not configured. Run setup-agent-hooks.py from the current Moru Core checkout."
        )

    script = root / "scripts" / script_name
    if not script.is_file():
        return _soft_fail(
            "Moru Core root pointer is stale. Run setup-agent-hooks.py from the current Moru Core checkout."
        )

    os.environ.setdefault("MORU_HOME", str(root))
    if script_alias in ("agent-hq-report", "smoke-checks") or (
        script_alias == "path-claims" and passthrough_args[:1] == ["check"]
    ):
        # The selected compatibility path must not retry through native probes.
        os.environ["MORU_LAUNCHER_BACKEND"] = "python"
    if script_alias == "codex-statusline-setup":
        sys.path.insert(0, str(root / "scripts"))
    main_options = {"display_python": "python3"} if script_alias == "mutation-check" else {}
    return _run_in_process(script, passthrough_args,
                           explicit_main=script_alias in ("behavior-eval", "checkout-identity", "mutation-check", "smoke-checks"),
                           main_options=main_options)

def _checked_gate_imports(directory):
    # A native decline can be caused by a same-size source edit within one
    # second. Never let an old timestamp cache undo that decision in Python.
    import _imp
    from importlib import machinery
    from importlib.util import source_hash, spec_from_file_location

    checked = (3).to_bytes(4, "little")  # PEP 552 hash-based + check_source

    class GateSource(machinery.SourceFileLoader):
        def get_data(self, path):
            data = super().get_data(path)
            if path != self.path and path.endswith(".pyc"):
                if data[4:8] != checked or _imp.check_hash_based_pycs == "never":
                    raise OSError("unchecked bytecode")
            return data

        def source_to_code(self, data, path, **kwargs):
            self.digest = source_hash(data)
            return super().source_to_code(data, path, **kwargs)

        def set_data(self, path, data, **kwargs):
            # On a miss CPython normally emits a timestamp header. Use the
            # exact bytes compiled above. Keep its cache path, mode, atomic
            # write and -B handling, and let CPython validate every hit.
            super().set_data(path, data[:4] + checked + self.digest + data[16:], **kwargs)

    finder = machinery.FileFinder.path_hook(
        (machinery.ExtensionFileLoader, machinery.EXTENSION_SUFFIXES),
        (GateSource, machinery.SOURCE_SUFFIXES))

    # Argument-taking callbacks re-enter their own file via runpy. The
    # Codex pretool wrapper instead hands off to the shared Claude gate.
    # Limit the __main__ finder to that one file in either case.
    handoff = sys.argv[0]
    if os.path.basename(handoff) == "codex_pretool_gate.py":
        handoff = os.path.join(directory, "claude_pretool_gate.py")

    class GateMain:
        def find_spec(self, fullname, target=None):
            if fullname == "__main__":
                return spec_from_file_location(fullname, handoff, loader=GateSource(fullname, handoff))

    def gate_path(path):
        if path != directory and not path.startswith(directory + os.sep):
            raise ImportError
        if path == handoff and os.path.isfile(path):
            return GateMain()
        return finder(path)

    sys.path_hooks.insert(0, gate_path)
    for path in list(sys.path_importer_cache):
        if path == directory or path.startswith(directory + os.sep):
            del sys.path_importer_cache[path]

def _callback_backend(name, args):
    # Scope reads to this interpreter. Exporting MORU_LAUNCHER_BACKEND
    # here would also override unrelated commands started by the gate.
    from contextlib import contextmanager, nullcontext
    try:
        if name in ("claude_pretool_gate.py", "codex_pretool_gate.py"):
            from support.native_probe_transport import NativeProbe
            return NativeProbe.python_only()
        if name == "agy_hook_adapter.py" and args == ["pre-invocation"]:
            from agent_registry_read import callback_bindings
            from support.native_doc_transcript import local_agy_discovery

            @contextmanager
            def pre_invocation():
                with callback_bindings(), local_agy_discovery():
                    yield

            return pre_invocation()
        if (name in ("claude_continuation_hook.py", "claude_stop_gate.py", "codex_stop_gate.py")
                or (name in ("agy_hook_adapter.py", "grok_hook_adapter.py")
                    and args in (["pre-tool"], ["stop"]))):
            from agent_registry_read import callback_bindings
            return callback_bindings()
    except ImportError:
        # Older checkouts and incomplete installs retain their own handling.
        pass
    return nullcontext()

def _run_in_process(script, passthrough_args, explicit_main=False, main_options=None):
    # Every gated tool call, every prompt and every Stop pays for this launcher,
    # and spawning a second interpreter to reach the script cost 24 ms of the
    # 72 ms a PreToolUse gate took -- a third of it, before any policy ran. The
    # script is ordinary Python and this process has nothing to protect, so run
    # it here.
    #
    # The two things the child gave for free have to be restored by hand: the
    # scripts directory as sys.path[0], which is how these modules import each
    # other, and sys.argv as the script sees it.
    sys.argv = [str(script), *passthrough_args]
    scripts_directory = str(script.parent)
    if scripts_directory not in sys.path:
        sys.path.insert(0, scripts_directory)

    # A crash used to reach the caller as the child's non-zero exit, which
    # MORU_HOOK_SOFT_FAIL then absorbed. In-process it would reach the runtime as
    # a launcher traceback and a hook that brings down the tool call it gates,
    # so the same failure is converted back into the same exit code here.
    # KeyboardInterrupt is deliberately not caught: an interrupt belongs to the
    # operator, not to the hook.
    try:
        import importlib
        if script.name in CHECKED_CALLBACKS:
            _checked_gate_imports(scripts_directory)

        with _callback_backend(script.name, passthrough_args):
            if script.stem.isidentifier():
                module = importlib.import_module(script.stem)
                main_fn = getattr(module, "main", None)
                import inspect
                params = list(inspect.signature(main_fn).parameters.values()) if callable(main_fn) else None
                if callable(main_fn) and explicit_main:
                    code = int(main_fn(passthrough_args, **(main_options or {})) or 0)
                elif callable(main_fn) and params is not None and len(params) == 0:
                    code = int(main_fn() or 0)
                else:
                    import runpy
                    runpy.run_path(str(script), run_name="__main__")
                    code = 0
            elif explicit_main:
                import runpy
                # The native alias already tried dispatch. A direct library call
                # also keeps the declared Python backend from initiating a retry.
                code = runpy.run_path(str(script))["main"](passthrough_args, **(main_options or {}))
            else:
                import runpy
                runpy.run_path(str(script), run_name="__main__")
                code = 0
    except SystemExit as requested:
        code = requested.code
        if code is None:
            code = 0
        elif not isinstance(code, int):
            print(code, file=sys.stderr)
            code = 1
    except Exception:
        import traceback
        traceback.print_exc()
        code = 1

    if code and _env("MORU_HOOK_SOFT_FAIL") == "1":
        return 0
    return code

def _find_root():
    candidates: list[Path] = []
    env_root = _env("MORU_HOME").strip()
    if env_root:
        candidates.append(Path(env_root).expanduser())

    pointer_path = Path.home() / STATE_DIR_NAME / ROOT_POINTER_NAME
    try:
        pointer = pointer_path.read_text().strip()
    except OSError:
        pointer = ""
    if pointer:
        candidates.append(Path(pointer).expanduser())

    cwd = Path.cwd()
    candidates.append(cwd)
    candidates.extend(cwd.parents)
    candidates.extend(
        [
            Path.home() / "moru-core",
            Path.home() / "git" / "moru-core",
            Path.home() / "GitHub" / "moru-core",
        ]
    )

    seen: set[Path] = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if _is_moru_root(resolved):
            return resolved
    return None

def _is_moru_root(path):
    return all((path / marker).exists() for marker in REQUIRED_MARKERS)

def _env(name):
    return os.environ.get(name) or ""

def _soft_fail(message):
    print(f"Moru Core hook skipped: {message}", file=sys.stderr)
    if _env("MORU_HOOK_SOFT_FAIL") == "1":
        return 0
    return 1

if __name__ == "__main__":
    raise SystemExit(main())
'''
