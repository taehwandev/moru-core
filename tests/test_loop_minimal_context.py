"""Tests for minimal context footprint on loop and reuse runs."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import agent_required_doc_delivery as delivery  # noqa: E402


def _load_agent_hook():
    spec = importlib.util.spec_from_file_location("agent_hook_mod", SCRIPTS_DIR / "agent-hook.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class LoopMinimalContextTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.project = self.root / "repo"
        self.project.mkdir()
        (self.project / ".git").mkdir()
        self.state_home = self.root / "state-home"
        self.state_home.mkdir()
        self._env_patch = patch.dict(os.environ, {"MORU_STATE_HOME": str(self.state_home)}, clear=False)
        self._env_patch.start()
        state_dir = delivery.project_state_dir_target(self.project)
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "run-registry.json").write_text("{}", encoding="utf-8")
        self.rules = self.root / "rules"
        (self.rules / "common").mkdir(parents=True)
        (self.rules / "common" / "a.md").write_text("# Doc A\n" + ("body line\n" * 120), encoding="utf-8")
        (self.rules / "common" / "b.md").write_text("# Doc B\nFresh unread doc.\n", encoding="utf-8")
        self.run_dir = self.project / ".moru" / "runs" / "run-1"
        self.run_dir.mkdir(parents=True)
        self.evidence = self.run_dir / "preflight.json"
        self.evidence.write_text(
            json.dumps({
                "project": str(self.project),
                "rules": str(self.rules),
                "route": {"command": "small-change", "required_docs": ["common/a.md"]},
            }),
            encoding="utf-8",
        )
        self.transcript = self.root / "transcript.jsonl"
        self.transcript.write_text('{"type": "system", "subtype": "compact_boundary"}\n', encoding="utf-8")
        self.payload = {
            "tool_name": "Edit",
            "cwd": str(self.project),
            "transcript_path": str(self.transcript),
            "tool_input": {"file_path": str(self.project / "app.py")},
        }

    def tearDown(self) -> None:
        self._env_patch.stop()
        self._tmp.cleanup()

    def test_core_profile_skips_full_required_doc_delivery(self) -> None:
        with patch.dict(os.environ, {"MORU_WORKFLOW_PROFILE": "core"}, clear=False):
            out = delivery.delivery_text(self.payload, lambda _p: self.evidence, read_in_context=lambda *_: set())
        self.assertEqual(out, "")

    def test_compacted_loop_replays_compact_takeaways_instead_of_full_markdown(self) -> None:
        fake_reuse = {
            "reused": ["common/a.md"],
            "unread": [],
            "takeaways": ["Keep edits scoped to one owner and verify with nearest unit tests."],
        }
        with (
            patch.dict(os.environ, {"MORU_WORKFLOW_PROFILE": "standard"}, clear=False),
            patch.object(delivery, "required_doc_reuse", return_value=fake_reuse),
        ):
            out = delivery.delivery_text(self.payload, lambda _p: self.evidence, read_in_context=lambda *_: set())
        self.assertIn("Moru reused doc takeaways", out)
        self.assertIn("Keep edits scoped to one owner", out)
        self.assertNotIn("body line", out)
        self.assertLess(len(out), 400)

    def test_compacted_run_without_takeaways_still_delivers_full_doc(self) -> None:
        fake_reuse = {"reused": ["common/a.md"], "unread": [], "takeaways": []}
        with (
            patch.dict(os.environ, {"MORU_WORKFLOW_PROFILE": "standard"}, clear=False),
            patch.object(delivery, "required_doc_reuse", return_value=fake_reuse),
        ):
            out = delivery.delivery_text(self.payload, lambda _p: self.evidence, read_in_context=lambda *_: set())
        self.assertIn("Doc A", out)
        self.assertIn("body line", out)

    def test_start_guidance_reuse_compresses_gate_and_closeout_lines(self) -> None:
        hook = _load_agent_hook()
        gates = ["tests", "review hook", "retrospective check"]
        full_fields = "\n".join(hook._structured_gate_field_lines(gates, {"retrospective_contract": "compact_v1"}, reused=False))
        reused_fields = "\n".join(hook._structured_gate_field_lines(gates, {"retrospective_contract": "compact_v1"}, reused=True))
        self.assertIn("Gate fields (reused", reused_fields)
        self.assertIn("tests(check, result)", reused_fields)
        self.assertLess(len(reused_fields) * 4, len(full_fields))

        full_closeout = "\n".join(hook._closeout_gate_lines(gates, reused=False))
        reused_closeout = "\n".join(hook._closeout_gate_lines(gates, reused=True))
        self.assertIn("finish --retrospective-record", reused_closeout)
        self.assertLess(len(reused_closeout) * 2, len(full_closeout))


if __name__ == "__main__":
    unittest.main()
