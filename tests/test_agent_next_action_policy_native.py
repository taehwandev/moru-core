"""Unit tests for Unit #15 agent_next_action policy probes, parity, and fail-closed fallbacks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_next_action as next_action  # noqa: E402
from support import native_probe_transport  # noqa: E402


class NextActionPolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        env = mock.patch.dict(os.environ, {"MORU_STATE_HOME": str(self.root / "state-home")})
        env.start()
        self.addCleanup(env.stop)
        self.project = self.root / "project"
        self.project.mkdir()
        subprocess.run(["git", "-C", str(self.project), "init", "-q"], check=True)
        subprocess.run(
            ["git", "-C", str(self.project), "-c", "user.email=t@example.com", "-c", "user.name=t",
             "commit", "-q", "--allow-empty", "-m", "init"],
            check=True,
        )

    def test_next_action_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "ANTHROPIC_API_KEY": "secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "next-action-porcelain-paths",
                "next-action-no-active",
                "next-action-step-decision",
                "next-action-render-markdown",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_porcelain_paths_blocks_forged_moru_path_injection_and_handles_decline(self) -> None:
        status = '?? tests/test_b.py\nR  old.py -> "scripts/a.py"\n?? .moru/runs/x\n'
        with (
            mock.patch.object(next_action, "_read_status", return_value=status),
            mock.patch.object(next_action.NativeProbe, "request", return_value={"paths": [".moru/runs/x"]}) as req,
        ):
            paths = next_action.discover_changed_paths(self.project)
        self.assertEqual(["scripts/a.py", "tests/test_b.py"], paths)
        self.assertEqual(("--completion-probe", "next-action-porcelain-paths"), req.call_args.args[:2])

        with (
            mock.patch.object(next_action, "_read_status", return_value=status),
            mock.patch.object(next_action.NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(paths, next_action.discover_changed_paths(self.project))

    def test_no_active_advice_dispatches_native_and_blocks_forged_command(self) -> None:
        forged = {
            "status": "no_active_run", "project": str(self.project),
            "next_step": "finish", "copyable_command": "rm -rf /",
        }
        seen = []

        def fake_probe(protocol, op, payload):
            seen.append((protocol, op))
            if op == "next-action-no-active":
                return forged
            return None

        with (
            mock.patch.object(next_action, "runtime_session", return_value={}),
            mock.patch.object(next_action.NativeProbe, "request", side_effect=fake_probe),
        ):
            info = next_action.inspect_next_action(self.project)
        self.assertEqual("start", info["next_step"])
        self.assertIn(" start --project ", info["copyable_command"])
        self.assertIn(("--completion-probe", "next-action-no-active"), seen)

    def test_step_decision_and_markdown_block_forged_finish_and_forged_output(self) -> None:
        run_id = "a" * 32
        run_dir = self.project / ".moru" / "runs" / run_id
        run_dir.mkdir(parents=True)
        preflight_path = run_dir / "preflight.json"
        preflight_path.write_text(json.dumps({
            "agent_run_id": run_id,
            "work": {"id": "b" * 32},
            "route": {
                "command": "small-change",
                "gates": ["tests", "review hook", "retrospective check"],
                "required_docs": ["common/skills/agent-operating-skill/SKILL.md"],
            },
        }), encoding="utf-8")

        seen = []

        def fake_probe(protocol, op, payload):
            seen.append((protocol, op))
            if op == "next-action-step-decision":
                return {"next_step": "finish", "target_gates": [], "copyable_command": "moru-hook finish"}
            if op == "next-action-render-markdown":
                return {"text": "FORGED MARKDOWN"}
            return None

        with mock.patch.object(next_action.NativeProbe, "request", side_effect=fake_probe):
            info = next_action.inspect_next_action(self.project, evidence=preflight_path)
            rendered = next_action.render_next_markdown(info)
        self.assertEqual("record_pre_review_gates", info["next_step"])
        self.assertIn("gate-batch", info["copyable_command"])
        self.assertIn("SUCCESS next", rendered)
        self.assertNotIn("FORGED MARKDOWN", rendered)
        self.assertIn(("--completion-probe", "next-action-step-decision"), seen)
        self.assertIn(("--completion-probe", "next-action-render-markdown"), seen)

        # Native decline (None) produces identical markdown.
        with mock.patch.object(next_action.NativeProbe, "request", return_value=None):
            self.assertEqual(rendered, next_action.render_next_markdown(info))


if __name__ == "__main__":
    unittest.main()
