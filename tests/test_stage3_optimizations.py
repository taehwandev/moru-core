"""Regression tests for Stage 3 Moru Core optimizations:
1) Codex prompt recording inside mailbox-hook deliver for auto-start,
2) workflow route triage --advisory read-only answer_first short-circuit,
3) compact work_checkpoint_advice on reused sessions,
4) route_pages enumerator for exhaustive UI redesign requests.
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import agent_exhaustive_scope
import agent_hook_continuation
import agent_mailbox_hook
import claude_pretool_auto_start
import workflow


class Stage3OptimizationTests(unittest.TestCase):
    def test_mailbox_hook_deliver_records_codex_prompt_for_auto_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(claude_pretool_auto_start, "global_state_dir", return_value=Path(tmp)),
                mock.patch.object(claude_pretool_auto_start, "user_store_write_error", return_value=""),
                mock.patch.object(agent_mailbox_hook, "_delivery", return_value=None),
            ):
                rc = agent_mailbox_hook._deliver(
                    {"session_id": "codex-s1", "cwd": tmp, "prompt": "워크트리 전부 정리해줘"},
                    "codex",
                )
                self.assertEqual(rc, 0)
                self.assertEqual(claude_pretool_auto_start.current_request("codex-s1"), "워크트리 전부 정리해줘")

    def test_advisory_triage_short_circuits_read_only_answer_first_questions(self) -> None:
        route = {
            "command": "triage",
            "platform": None,
            "concerns": [],
            "missing": [],
            "docs": [],
            "required_docs": ["common/skills/agent-operating-skill/SKILL.md"],
            "reference_docs": [],
            "gates": ["source docs"],
            "notes": ["Advisory listing only"],
        }
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            payload = json.dumps({"session_id": "s-ro", "prompt": "지금 상태가 어떻게 돼?"})
            with (
                mock.patch.object(workflow, "classify_request", return_value={"response_mode": "answer_first"}),
                mock.patch.object(workflow, "already_delivered", return_value=False),
                mock.patch.object(workflow, "record_delivery"),
                mock.patch("workflow_followup_hint.followup_hint", return_value="SHOULD_NOT_RUN") as mock_followup,
                redirect_stdout(buf),
            ):
                workflow._print_advisory_once(route, Path(tmp), payload)
        out = buf.getvalue()
        self.assertIn("read-only answer_first", out)
        self.assertNotIn("## Read First", out)
        self.assertNotIn("SHOULD_NOT_RUN", out)
        mock_followup.assert_not_called()

    def test_work_checkpoint_advice_is_one_line_when_reused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            evidence = root / ".moru" / "runs" / ("a" * 32) / "preflight.json"
            evidence.parent.mkdir(parents=True)
            args = SimpleNamespace(
                command="feature",
                project=root,
                rules=root,
                evidence=evidence,
                verbose=False,
            )
            compact = agent_hook_continuation.work_checkpoint_advice(args, reused=True)
            full = agent_hook_continuation.work_checkpoint_advice(args, reused=False)
            self.assertEqual(len(compact), 1)
            self.assertGreater(len(full), 2)

    def test_route_pages_enumerator_locks_all_nextjs_pages_for_exhaustive_ui_request(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in ("src/app/page.tsx", "src/app/about/page.tsx", "src/app/pricing/page.tsx"):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("export default function Page() { return null; }\n", encoding="utf-8")
            evidence = root / "run" / "preflight.json"
            evidence.parent.mkdir(parents=True)
            evidence.write_text("{}", encoding="utf-8")

            note = agent_exhaustive_scope.maybe_bootstrap_exhaustive_manifest(
                root, evidence, "디자인 전부다 페이지 바꿔줘"
            )
            self.assertIsNotNone(note)
            self.assertIn("route_pages (3 items locked", note or "")
            manifest = agent_exhaustive_scope.load_manifest(evidence)
            assert manifest is not None
            self.assertEqual(
                list(manifest["items"].keys()),
                ["src/app/about/page.tsx", "src/app/page.tsx", "src/app/pricing/page.tsx"],
            )


if __name__ == "__main__":
    unittest.main()
