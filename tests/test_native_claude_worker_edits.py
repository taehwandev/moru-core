"""Real pre-tool launcher and Python retries for an already adopted Claude worker."""
import fcntl
import json
import sys
import unittest
from unittest.mock import patch

import test_native_claude_open as opening
import test_native_claude_open_retry as retry
import test_native_pretool_patch as fixtures
from native_pretool_support import encode


class WorkerRetry(retry.OpeningRetry):
    """Repeat every interruption and lock-release check with the ownership lock."""

    def prepare(self, layout, generation, create):
        super().prepare(layout, 1, create)
        return self.worker()


@unittest.skipUnless(sys.platform == "darwin", "Darwin process birth token")
class WorkerEdit(opening.Opening):
    def test_claim(self):
        self.prepare(generation=1)
        c = self.worker()
        marker = c.evidence.with_name("sub-run-binding.json")
        owner = c.evidence.with_name("sub-run-owner.claim")
        for change in (dict(runtime="codex"), dict(rebind=True), dict(workDir="/"),
                       dict(placeholderSessionId="another")):
            self.changed(marker, lambda value: value.update(change))
        self.changed(owner, lambda value: value.update(sessionId="another"))
        self.changed(owner, lambda value: value.update(at="invalid"))
        self.changed(c.registry, lambda value: value["runs"][0].update(owner={}))
        self.changed(c.registry, lambda value: value["runs"][0].update(resume_generation=2))
        self.changed(c.registry, lambda value: value["runs"][-1].update(state="running"))
        self.changed(c.registry, lambda value: value["runs"].append(value["runs"][0]))
        self.changed(c.evidence, lambda value: value.update(sub_run_rebind={}))
        self.decline(MORU_SUB_RUN_SESSION_ID="another")
        self.decline(MORU_SUB_RUN_EVIDENCE=str(self.peer))
        self.decline(MORU_CORE_RUN_ID="b"*32)
        for name in ("sub-run-rebind.claim", ".checkpoint-transaction"):
            c.evidence.with_name(name).touch()
            self.decline()
            c.evidence.with_name(name).unlink()
        for name in (".sub-run-owner.claim.lock", ".checkpoint-transaction.lock"):
            with c.evidence.with_name(name).open() as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                self.decline()
        owner.unlink()
        self.decline()

    def test_policy(self):
        self.prepare(generation=1)
        c = self.worker()
        self.changed(c.policy, lambda policy: policy.update(require_workflow_entry=False))
        self.changed(c.policy, lambda policy: policy.update(protected_branches=["topic/edit"]))
        c.policy.unlink()
        self.decline()  # No undeclared worker on the primary checkout.

    def test_swift_extension(self):
        c = self.prepare(layout=True, generation=4)
        for name in ("+Item.swift", "Item+.swift", "Item++View.swift", "Item+View.py",
                     "Item+View/base.swift", "Item+Secret.swift", "Item+View.swift"):
            target = c.source.parent / name
            target.parent.mkdir(exist_ok=True)
            target.write_text("before\n")
            self.payload["tool_input"]["file_path"] = str(target)
            self.raw = encode(self.payload)
            if name == "Item+View.swift":
                c.calls.unlink()
                self.compare()
            else:
                self.decline()

    def test_no_declaration_in_linked_worker(self):
        initial = fixtures.initialize_git

        def undeclared(root):
            (root / ".agents/shared/worktree-policy.json").unlink()
            initial(root)

        with patch.object(fixtures, "initialize_git", undeclared):
            f = opening.Opening()
            self.addCleanup(f.doCleanups)
            f.setUp()
        f.prepare(layout=True, generation=1)
        c = f.worker()
        self.assertFalse(c.policy.exists())
        f.compare()

    def test_phases_and_source_budgets(self):
        for i, (phase, suffix, budget) in enumerate([
            ("reviewing", "mjs", True), ("done", "cs", True), ("acting", "shader", False),
            ("reviewing", "cs", True), ("done", "mjs", True), ("acting", "shader", False),
        ]):
            with self.subTest(phase=phase, suffix=suffix, worker=i >= 2):
                f = opening.Opening()
                try:
                    f.setUp()
                    c = f.prepare(bool(i % 2), 1, True)
                    if i >= 2:
                        f.worker()
                    data = json.loads(f.packet.read_bytes())
                    data["phase"] = phase
                    opening.canonical(f.packet, data)
                    f.payload["tool_input"]["file_path"] = str(c.source.with_suffix("." + suffix))
                    f.raw = encode(f.payload)
                    f.compare()
                    self.assertEqual(budget, c.budget.exists())
                finally:
                    f.doCleanups()
