"""Bind direct shell test exits to a single runtime and checkout.

Owner: shell test observation. Allowed imports: stdlib, runtime and registry reads,
observed tests. Forbidden imports: shell status, log storage, gate mutation.
Callers/tests: agent_shell_run, test_agent_observed_tests.
Verification: real child exits, stale checkout and foreign run rejection.
"""

from __future__ import annotations

import os
import shlex
import threading
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, NamedTuple

from agent_observed_tests import (
    is_direct_test_argv, is_unittest_only_command, observed_tests_path, record_child_exit, worktree_fingerprint,
)

_SUMMARY_TAIL_BYTES = 65536


class _RunBinding(NamedTuple):
    evidence: Path
    run_id: str
    generation: int
    session: dict


def _binding(project: Path) -> _RunBinding | None:
    # Read only. A supervisor must never adopt a replacement run or guess the newest one.
    from agent_registry_read import active_run_bindings
    from agent_runtime_session import resolve_runtime_evidence
    from agent_state_read import evidence_binding_key, read_json_object

    states = frozenset({"running"})
    evidence = resolve_runtime_evidence(project, states=states)
    if not evidence or evidence.resolve(strict=True) != evidence or not evidence.is_relative_to(project):
        return None
    run = active_run_bindings(project, states).get(evidence_binding_key(project, evidence))
    payload = read_json_object(evidence)
    if not run or not run.get("run_id") or run["run_id"] != payload.get("agent_run_id"):
        return None
    if not isinstance(payload.get("runtime_session"), dict) or payload.get("project") != str(project):
        return None
    if observed_tests_path(evidence).is_symlink():
        return None
    return _RunBinding(evidence, run["run_id"], run.get("resume_generation", 0), payload["runtime_session"])


@dataclass(frozen=True)
class ShellTestObservation:
    project: Path
    binding: _RunBinding
    fingerprint: str
    command: tuple[str, ...]

    @classmethod
    def begin(cls, project: Path, cwd: str | None, command: list[str]) -> ShellTestObservation | None:
        """Capture before queueing. Missing evidence must not prevent command execution."""
        if cwd or not is_direct_test_argv(command):
            return None
        with suppress(OSError, ValueError, RuntimeError):
            project = project.resolve(strict=True)
            if Path.cwd() != project:
                return None
            binding = _binding(project)
            if binding:
                fingerprint = worktree_fingerprint(project)
                if fingerprint:
                    return cls(project, binding, fingerprint, tuple(command))
        return None

    @property
    def reads_summary(self) -> bool:
        return is_unittest_only_command(shlex.join(self.command))

    def forward_stderr(self, pipe: BinaryIO) -> Callable[[], str]:
        """Relay inherited-stream stderr, keeping only a bounded in-memory tail."""
        tail = bytearray()

        def relay() -> None:
            with suppress(OSError, ValueError):
                while chunk := os.read(pipe.fileno(), 4096):
                    tail.extend(chunk)
                    del tail[:-_SUMMARY_TAIL_BYTES]
                    with suppress(OSError):
                        os.write(2, chunk)

        thread = threading.Thread(target=relay, daemon=True)
        thread.start()

        def collected() -> str:
            thread.join(timeout=2)
            return bytes(tail).decode("utf-8", "replace")

        return collected

    def complete(self, exit_code: int, output: str = "") -> None:
        # Only the supervisor owns waitpid. Deferred wait and mutable status
        # files have no path to refresh or replay evidence.
        with suppress(OSError, ValueError, RuntimeError):
            if Path.cwd() == self.project and _binding(self.project) == self.binding:
                record_child_exit(
                    self.binding.evidence, list(self.command), exit_code,
                    project=self.project, fingerprint=self.fingerprint, output=output,
                )
