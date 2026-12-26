"""Process-local probe selection for Python lifecycle commands.

Owner: LifecycleProbe; allowed imports: stdlib and NativeProbe;
forbidden imports: lifecycle policy, state readers and writers;
callers/tests: agent-hook, agent_review_rules_inputs, test_agent_hook_lifecycle_backend;
verification: command isolation, explicit backend and scoped handoff tests.
"""

from contextlib import contextmanager
from contextvars import ContextVar, copy_context

from support.native_probe_transport import NativeProbe


_COMMANDS = frozenset({
    "start", "gate", "gate-batch", "verify", "checkpoint", "review", "finish", "cancel", "resume",
})

# Include process startup in the comparison. Both captures together cost
# more than Python with its per-review hash memo. Only the rules scan won.
LIFECYCLE_NATIVE_OPERATIONS = frozenset({
    ("--completion-probe", "review-rules-digests"),
})
_CALLER = ContextVar("lifecycle_probe_caller", default=None)


class LifecycleProbe:
    @staticmethod
    @contextmanager
    def scope(command: str):
        if command not in _COMMANDS:
            yield
            return
        # Save the caller's backend (including an enclosing python_only)
        # for the measured exceptions. Never change a child's environment.
        token = _CALLER.set(copy_context())
        try:
            with NativeProbe.python_only():
                yield
        finally:
            _CALLER.reset(token)

    def __init__(self, protocol: str, operation: str):
        self.key = protocol, operation

    def _call(self, method, *args):
        caller = _CALLER.get()
        if caller is not None and self.key in LIFECYCLE_NATIVE_OPERATIONS:
            return caller.run(method, *args)
        return method(*args)

    def available(self) -> bool:
        return self._call(NativeProbe.available)

    def request(self, payload: dict):
        return self._call(NativeProbe.request, *self.key, payload)
