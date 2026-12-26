"""Prompt source drift must replay before request recording or output."""
import ast
from contextlib import contextmanager
import os
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from test_native_prompt_submit import ARGS, PROJECT, PromptFixture

with patch.object(sys, "path", [str(PROJECT / "native/checkout-identity"), *sys.path]):
    import pretool_contract as contract


class PromptSources(PromptFixture):
    @contextmanager
    def changed(self, name):
        path = self.source / "scripts" / name
        data = path.read_bytes()
        stamp = path.stat()
        # Keep the Python module usable. A same-size comment or docstring
        # edit with restored times still invalidates the source receipt.
        changed = data.replace(b'"""', b"'''", 2)
        self.assertNotEqual(data, changed)
        try:
            path.write_bytes(changed)
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            yield
        finally:
            path.write_bytes(data)

    def test_shared_and_private_owners(self):
        for runtime in ARGS:
            self.warm(runtime)
            with self.changed("claude_statusline.py"):
                self.compare(runtime, self.raw(), native=True)
            with self.changed("claude_prompt_hook.py"):
                self.compare(runtime, self.raw(), native=runtime == "codex")
            for name in ("support/launcher_python.py", "agent_mailbox_hook.py", "agent_mailbox_task.py"):
                with self.subTest(runtime=runtime, name=name), self.changed(name):
                    self.compare(runtime, self.raw("Another request"), native=False)

    def test_advisory_and_new_shadow(self):
        self.warm("claude")
        for name in ("workflow.py", "workflow_followup_hint.py"):
            with self.subTest(name=name), self.changed(name):
                self.compare("claude", self.raw("What time?"), native=False)
        patterns = self.source / "scripts/workflow_request_patterns.py"
        original = patterns.read_bytes()
        self.addCleanup(patterns.write_bytes, original)
        patterns.write_bytes(original.replace(rb'\?', rb'\!', 1))
        self.assertEqual((0, b"", b""), self.compare("claude", self.raw("Example?"), native=False))
        patterns.write_bytes(original)
        self.warm("codex")
        shadow = self.source / "scripts" / "new_module.py"
        self.addCleanup(shadow.unlink)
        shadow.write_bytes(b"")
        for runtime in ARGS:
            self.compare(runtime, self.raw(), native=False)

    def test_unresolved_inprocess_calls_require_full_contract(self):
        name = "scripts/claude_prompt_hook.py"
        original = (self.source / name).read_text()
        for source in (original.replace('SCRIPTS / "workflow.py"', 'target'),
                       original.replace('Path(__file__).resolve().parent', 'target'),
                       original + "\nsecond = run_hook_script_inprocess\n",
                       original + "\nfrom agent_inprocess import run_hook_script_inprocess as other\n"):
            with self.assertRaises(ValueError):
                list(contract._imports(name, ast.parse(source)))
