#!/usr/bin/env python3
"""How the agy and grok adapters apply the shared pre-mutation gate's verdict.

owner: adapter verdict policy (enforce or advise, ask or deny, gate failure);
allowed imports: stdlib, support.native_probe_transport, and, lazily, the process readers in agent_run_owner and
agent_leader_process; forbidden imports: gate policy, registry and lifecycle
writers; callers/tests: agy_hook_adapter.py, grok_hook_adapter.py and their
tests; verification: python3 -m unittest tests.test_agy_hook_adapter
tests.test_grok_hook_adapter.

The gate is enforced by default, as for Claude. ``MORU_AGY_GATE=advisory`` /
``MORU_GROK_GATE=advisory`` turn a deny or ask back into a note.

A gate that *ran* and denied is a deny. A gate that could not run allows, and
says so: a broken gate must not trap a session.
"""

from __future__ import annotations

import os
from collections.abc import Sequence

from support.native_probe_transport import NativeProbe

_ENV = {"antigravity": "MORU_AGY_GATE", "grok": "MORU_GROK_GATE"}
_PROCESS_NAMES = {"antigravity": frozenset({"agy", "agy-real"}), "grok": frozenset({"grok"})}
# A prompt on the command line: nobody is at the screen to answer.
_HEADLESS_FLAGS = {
    "antigravity": ("-p", "--print", "--prompt"),
    "grok": ("-p", "--single", "--prompt-json", "--prompt-file"),
}
# Flags that auto-approve a hook's ask. Grok still shows a hook ask under --always-approve; agy is not documented to.
_AUTO_APPROVE_FLAGS = {"antigravity": ("--dangerously-skip-permissions",), "grok": ()}
_MAX_ANCESTORS = 12


def advisory(runtime: str) -> bool:
    return os.environ.get(_ENV[runtime], "").strip().lower() == "advisory"


def runtime_argv(runtime: str) -> list[str]:
    """Arguments of the nearest ancestor that is this runtime; empty when it cannot be read."""

    try:
        from agent_leader_process import _process_arguments
        from agent_run_owner import _parent_pid

        pid = os.getppid()
        for _ in range(_MAX_ANCESTORS):
            if pid <= 1:
                break
            try:
                argv = [os.fsdecode(item) for item in _process_arguments(pid)[0]]
            except (OSError, ValueError):
                argv = []
            # The darwin reader puts the executable path first, ahead of argv[0].
            if any(os.path.basename(item) in _PROCESS_NAMES[runtime] for item in argv[:2]):
                return argv
            pid = _parent_pid(pid)
    except Exception:  # noqa: BLE001 - an unknown screen is treated as no screen
        return []
    return []


def someone_can_answer(runtime: str, argv: Sequence[str] | None = None) -> bool:
    """Whether an ask would reach a person; unknown means no."""

    args = list(runtime_argv(runtime) if argv is None else argv)
    if not args:
        return False
    flags = _HEADLESS_FLAGS[runtime] + _AUTO_APPROVE_FLAGS[runtime]
    if any(item == flag or item.startswith(f"{flag}=") for item in args for flag in flags):
        return False
    return not (runtime == "grok" and "agent" in args)  # `grok agent` is driven by a client program.


def apply(runtime: str, decision: str, reason: str) -> tuple[str, str]:
    """(decision, reason) the runtime should receive for the gate's deny or ask."""

    raw_reason = reason
    reason = reason or "Blocked by the Moru workflow gate."
    is_advisory = advisory(runtime)
    args = [] if (is_advisory or decision != "ask") else list(runtime_argv(runtime))
    can_answer = False if (is_advisory or decision != "ask") else someone_can_answer(runtime, args)
    if is_advisory:
        expected = ("allow", f"Moru workflow note (not enforced): {reason}")
    elif decision != "ask":
        expected = ("deny", reason)
    elif can_answer:
        expected = ("ask", reason)
    else:
        expected = (
            "deny",
            f"{reason} This needs the owner's approval and nobody can answer a prompt in this run. "
            "Do not retry or work around it: report the exact command and the approval it needs, "
            "and let the owner approve it or run it.",
        )
    if runtime in _ENV and len(args) <= 256 and all(type(item) is str for item in args):
        reply = NativeProbe.request("--completion-probe", "grok-hook-verdict-policy", {
            "runtime": runtime,
            "advisory": is_advisory,
            "decision": decision,
            "reason": raw_reason,
            "argv": args,
        })
        if (
            isinstance(reply, dict)
            and set(reply) == {"someone_can_answer", "decision", "reason"}
            and reply["someone_can_answer"] is can_answer
            and (reply["decision"], reply["reason"]) == expected
        ):
            return reply["decision"], reply["reason"]
    return expected


def failure_note(error: BaseException) -> str:
    return (f"Moru gate could not run ({type(error).__name__}); this call was allowed without a check. "
            "Report it for repair.")
