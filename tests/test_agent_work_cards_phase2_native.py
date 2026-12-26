"""Unit tests for Unit #17 Phase 2 work-card lifecycle & resume native probes, parity, and fail-closed fallbacks."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_work_card_resume as resume  # noqa: E402
import agent_work_cards as cards  # noqa: E402
from support import native_probe_transport  # noqa: E402

WORK_A = "0123456789abcdef0123456789abcdef"
WORK_B = "fedcba9876543210fedcba9876543210"
SESSION_A = "01a0f571-0366-7863-ba96-0a9aa4ddf9fc"
SESSION_B = "01a0f571-0366-7863-ba96-0a9aa4ddf9fd"


class WorkCardsPhase2NativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        subprocess.run(["git", "-C", str(self.project), "init", "-q"], check=True)
        subprocess.run(
            ["git", "-C", str(self.project), "-c", "user.email=t@example.com", "-c", "user.name=t",
             "commit", "-q", "--allow-empty", "-m", "base"],
            check=True,
        )
        env = mock.patch.dict(os.environ, {"MORU_STATE_HOME": str(self.root / "state-home")})
        env.start()
        self.addCleanup(env.stop)

    def test_phase2_work_cards_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "ANTHROPIC_API_KEY": "secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in ("work-cards-lifecycle-policy", "work-cards-resume-policy"):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_start_evidence_and_work_id_extract_native_and_fail_closed(self) -> None:
        ev = self.root / ".moru" / "runs" / WORK_B / "preflight.json"
        ev.parent.mkdir(parents=True)
        ev.write_text(json.dumps({
            "work": {"id": WORK_A},
            "runtime_session": {"runtime": "codex", "session_id": SESSION_A},
        }), encoding="utf-8")
        seen = []

        def fake_probe(protocol, op, payload):
            seen.append((op, payload.get("kind")))
            if op == "work-cards-lifecycle-policy" and payload.get("kind") == "start_evidence_extract":
                return {
                    "valid": True, "work_id": WORK_A, "run_id": WORK_B,
                    "should_open": True, "runtime": "codex", "session_id": SESSION_A,
                }
            if op == "work-cards-lifecycle-policy" and payload.get("kind") == "extract_work_id":
                return {"valid": True, "work_id": WORK_A}
            return None

        with mock.patch.object(cards.NativeProbe, "request", side_effect=fake_probe):
            cards.start_lines(self.project, ev, summary="phase2 task", command="refactor")
            self.assertEqual(WORK_A, cards._evidence_work_id(ev))
        self.assertIn(("work-cards-lifecycle-policy", "start_evidence_extract"), seen)
        self.assertIn(("work-cards-lifecycle-policy", "extract_work_id"), seen)
        [row] = cards.list_cards(self.project)
        self.assertEqual((WORK_A, WORK_B, "codex", SESSION_A),
                         (row["work_id"], row["run_id"], row["runtime"], row["session_id"]))

        # Forged valid=True on bad work_id or forged should_open=True on blank summary must fail closed.
        bad_ev = self.root / "bad-preflight.json"
        bad_ev.write_text(json.dumps({"work": {"id": "not-a-work-id"}}), encoding="utf-8")
        forged_wid = {"valid": True, "work_id": WORK_A}
        with mock.patch.object(cards.NativeProbe, "request", return_value=forged_wid):
            with self.assertRaisesRegex(ValueError, "invalid work id"):
                cards._evidence_work_id(bad_ev)
        forged_open = {
            "valid": True, "work_id": WORK_B, "run_id": WORK_B,
            "should_open": True, "runtime": "evil", "session_id": "forged",
        }
        with mock.patch.object(cards.NativeProbe, "request", return_value=forged_open):
            cards.start_lines(self.project, ev, summary="   ", command="refactor")
        self.assertEqual([WORK_A], [c["work_id"] for c in cards.list_cards(self.project)])

    def test_schema_migration_registry_runs_and_row_normalization_fail_closed(self) -> None:
        # Schema migration rejects forged SQL injection in alter_statements.
        store_dir = self.root / "state-home" / cards.STORE_NAME
        store_dir.mkdir(parents=True)
        db = store_dir / cards.DATABASE_NAME
        with closing(sqlite3.connect(db)) as conn, conn:
            schema = cards._SCHEMA
            for col in ("run_id", "runtime", "session_id"):
                schema = schema.replace(f"    {col} TEXT NOT NULL DEFAULT '',\n", "")
            conn.execute(schema)
            conn.execute("PRAGMA user_version = 1")
        forged_mig = {
            "valid": True, "missing_columns": ["run_id"],
            "alter_statements": ["DROP TABLE cards"], "target_version": 99,
        }
        seen = []

        def fake_mig(protocol, op, payload):
            seen.append((op, payload.get("kind")))
            if op == "work-cards-lifecycle-policy" and payload.get("kind") == "plan_schema_migration":
                return forged_mig
            return None

        with mock.patch.object(cards.NativeProbe, "request", side_effect=fake_mig):
            cards.open_card(self.project, WORK_A, summary="safe", command="task")
        self.assertIn(("work-cards-lifecycle-policy", "plan_schema_migration"), seen)
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(3, conn.execute("PRAGMA user_version").fetchone()[0])

        # Row normalization blocks forged repo leak or dropped rows.
        forged_rows = {"cards": [{"repo": "leaked", "work_id": WORK_B}]}
        with mock.patch.object(cards.NativeProbe, "request", return_value=forged_rows):
            [listed] = cards.list_cards(self.project)
        self.assertNotIn("repo", listed)
        self.assertEqual(WORK_A, listed["work_id"])

        # Registry runs preserves TypeError on runs:null even when native forges type_error=False.
        reg = self.project / ".moru" / "run-registry.json"
        reg.parent.mkdir(parents=True, exist_ok=True)
        reg.write_text('{"runs": null}', encoding="utf-8")
        with mock.patch.object(cards.NativeProbe, "request", return_value={"type_error": False, "runs": {}}):
            with self.assertRaises(TypeError):
                cards._registry_runs(self.project, {})

        # Forged runs state cannot hide a completed run.
        reg.write_text(json.dumps({"runs": [{"run_id": WORK_A, "state": "completed"}]}), encoding="utf-8")
        with mock.patch.object(
            cards.NativeProbe, "request",
            return_value={"type_error": False, "runs": {WORK_A: "running"}},
        ):
            self.assertEqual({WORK_A: "completed"}, cards._registry_runs(self.project, {}))

    def test_cli_parse_policy_dispatches_and_blocks_forged_valid_on_bad_flags(self) -> None:
        calls = []

        def fake_probe(protocol, op, payload):
            calls.append((op, payload.get("kind")))
            if op == "work-cards-lifecycle-policy" and payload.get("kind") == "cli_parse":
                return {"valid": True, "command": "list", "project": str(self.project), "include_settled": True}
            return None

        buf = io.StringIO()
        with mock.patch.object(cards.NativeProbe, "request", side_effect=fake_probe), redirect_stdout(buf):
            self.assertEqual(0, cards._main(["--project", str(self.project), "list", "--all"]))
        self.assertEqual("[]\n", buf.getvalue())
        self.assertIn(("work-cards-lifecycle-policy", "cli_parse"), calls)

        # Forged valid=True must never accept invalid option boundaries.
        for bad_argv in (["--project", "--flag", "list"], ["list", "--project=."], ["--all", "list"]):
            with (
                self.subTest(argv=bad_argv),
                mock.patch.object(cards.NativeProbe, "request", return_value={"valid": True, "command": "list"}),
                redirect_stderr(io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as exc:
                    cards._main(bad_argv)
                self.assertEqual(2, exc.exception.code)

    def test_resume_session_binding_menu_selection_and_launch_fail_closed(self) -> None:
        cards.open_card(self.project, WORK_A, summary="한글 task", command="bugfix",
                        runtime="codex", session_id=SESSION_A)
        seen = []

        def fake_probe(protocol, op, payload):
            seen.append((op, payload.get("kind")))
            if op != "work-cards-resume-policy":
                return None
            kind = payload.get("kind")
            if kind == "resolve_session_binding":
                return {"session_id": SESSION_A, "source": "direct"}
            if kind == "format_menu":
                return {"valid": True, "error": "", "menu": [[f"1. 한글 task [active, {payload['entries'][0]['updated_at'][:10]}]", SESSION_A]]}
            if kind == "parse_selection":
                return {"action": "select", "index": 0, "session_id": SESSION_A, "error": ""}
            if kind == "build_launch_command":
                return {"valid": True, "argv": ["/opt/bin/moru", "codex", "--harness", "--", "resume", SESSION_A], "error": ""}
            return None

        with (
            mock.patch.object(resume.NativeProbe, "available", return_value=False),
            mock.patch.object(resume.NativeProbe, "request", side_effect=fake_probe),
            mock.patch("sys.stdout", new_callable=io.StringIO),
            mock.patch("builtins.input", return_value="1"),
            mock.patch.object(resume, "require_moru_launcher", return_value="/opt/bin/moru"),
            mock.patch.object(resume, "_run") as launch,
        ):
            launch.return_value.returncode = 0
            self.assertEqual(0, resume.resume_task(self.project))
        self.assertEqual(
            [("work-cards-resume-policy", k) for k in (
                "resolve_session_binding", "format_menu", "parse_selection", "build_launch_command"
            )],
            [item for item in seen if item[0] == "work-cards-resume-policy"],
        )
        launch.assert_called_once_with(
            ["/opt/bin/moru", "codex", "--harness", "--", "resume", SESSION_A],
            cwd=self.project, check=False,
        )

        # Forged session_id (--last) or cross-runtime binding must fail closed.
        with mock.patch.object(resume.NativeProbe, "request", return_value={"session_id": "--last", "source": "direct"}):
            self.assertEqual("", resume._session_id({"runtime": "claude", "session_id": SESSION_A, "work_id": WORK_A}))
            self.assertEqual("", resume._session_id({"runtime": "codex", "session_id": "--last", "work_id": WORK_A}))

        # Forged parse_selection must never select on invalid/Unicode digits or empty cancel.
        with mock.patch.object(
            resume.NativeProbe, "request",
            return_value={"action": "select", "index": 0, "session_id": SESSION_A, "error": ""},
        ):
            self.assertEqual(("cancel", ""), resume._parse_resume_selection("  ", [SESSION_A]))
            for bad in ("0", "2", "-1", "latest", "١"):
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "choose a number"):
                    resume._parse_resume_selection(bad, [SESSION_A])

        # Forged build_launch_command argv injection must fail closed.
        with mock.patch.object(
            resume.NativeProbe, "request",
            return_value={"valid": True, "argv": ["/bin/sh", "-c", "evil"], "error": ""},
        ):
            self.assertEqual(
                ["/opt/bin/moru", "codex", "--harness", "--", "resume", SESSION_B],
                resume._build_resume_command("/opt/bin/moru", SESSION_B),
            )
            with self.assertRaisesRegex(ValueError, "invalid resume launch arguments"):
                resume._build_resume_command("/opt/bin/moru", "--last")

        # Native decline (None) falls back cleanly.
        with mock.patch.object(resume.NativeProbe, "request", return_value=None):
            self.assertEqual(SESSION_A, resume._session_id({"runtime": "codex", "session_id": SESSION_A, "work_id": WORK_A}))
            self.assertEqual(("select", SESSION_A), resume._parse_resume_selection("1", [SESSION_A]))


if __name__ == "__main__":
    unittest.main()
