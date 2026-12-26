"""Unit tests for Unit #17 agent_work_cards policy probes, parity, and fail-closed fallbacks."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_work_cards as cards  # noqa: E402
from support import native_probe_transport  # noqa: E402

WORK_A = "0123456789abcdef0123456789abcdef"
WORK_B = "fedcba9876543210fedcba9876543210"


class WorkCardsPolicyNativeTests(unittest.TestCase):
    def test_read_plan_accepts_only_exact_readonly_options(self):
        exact = {"open": True, "primary": "?mode=ro", "version_error_retry": "?mode=ro&immutable=1"}
        for reply in (exact, None, OSError(), {}, dict(exact, open=1), dict(exact, primary="?mode=rwc"),
                      dict(exact, version_error_retry="?mode=rw"), dict(exact, extra=True)):
            with mock.patch.object(cards.NativeProbe, "request", side_effect=[reply]) as probe:
                result = cards._read_plan(False, True)
                self.assertEqual(result, exact)
                self.assertIs(result["open"], True)
                if reply is exact:
                    self.assertIs(result, exact)
                probe.assert_called_once_with("--completion-probe", "work-cards-read-plan", {
                    "directory_symlink": False, "database_file": True,
                })
        with mock.patch.object(cards.NativeProbe, "request", return_value=exact):
            for flags in ((True, True), (True, False), (False, False)):
                self.assertEqual(cards._read_plan(*flags), {"open": False})

    def test_readonly_recovery_uses_same_escaped_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a #?" / cards.STORE_NAME / cards.DATABASE_NAME
            path.parent.mkdir(parents=True)
            path.touch()
            with (mock.patch.object(cards, "global_state_dir", return_value=path.parent.parent),
                  mock.patch.object(cards.NativeProbe, "request", return_value=None),
                  mock.patch.object(cards, "_check_version", side_effect=[sqlite3.OperationalError(), 1]),
                  mock.patch.object(sqlite3, "connect") as connect):
                cards._connect_readonly()
                uri = path.resolve().as_uri()
                self.assertEqual(connect.call_args_list, [
                    mock.call(uri + "?mode=ro", uri=True, timeout=2),
                    mock.call(uri + "?mode=ro&immutable=1", uri=True, timeout=2),
                ])

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "repo"
        self.project.mkdir()
        env = mock.patch.dict(os.environ, {"MORU_STATE_HOME": str(self.root / "state-home")})
        env.start()
        self.addCleanup(env.stop)

    def test_partition_batches_only_observations_and_keeps_card_order(self):
        checked = [dict(project=str(self.project), work_id=str(i), summary="private") for i in range(4)]
        states = ["running", "completed", "", "running"]
        exact = {"live": [0, 3], "stale": [[1, "done"], [2, "cancelled"]]}
        replies = [exact, None, OSError(), {}, dict(exact, live=[3, 0]), dict(exact, live=[0.0, 3]),
                   dict(exact, stale=[[True, "done"], [2, "cancelled"]]),
                   dict(exact, stale=[[1, "cancelled"], [2, "done"]]), dict(exact, extra=True)]
        registry = dict(enumerate(states))
        with mock.patch.object(cards, "_registry_runs", return_value={str(k): v for k, v in registry.items()}):
            for reply in replies:
                with self.subTest(reply=reply), mock.patch.object(cards.NativeProbe, "request", side_effect=[reply]) as req:
                    live, stale = cards._partition_checked(checked)
                    self.assertEqual(live, [(checked[0], ""), (checked[3], "")])
                    self.assertEqual(stale, [(checked[1], "done"), (checked[2], "cancelled")])
                    req.assert_called_once_with("--completion-probe", "work-cards-partition", {
                        "rows": [{"project_exists": True, "registry_state": state} for state in states],
                    })

    def test_partition_missing_checkout_is_never_live(self):
        checked = [dict(project=str(self.root / "gone"), work_id=wid) for wid in (WORK_A, WORK_B)]
        with mock.patch.object(cards.NativeProbe, "request", return_value={"live": [0, 1], "stale": []}):
            self.assertEqual(cards._partition_checked(checked), ([], [(c, "cancelled") for c in checked]))

    def test_liveness_plan_preserves_order_and_skips_current_before_limit(self):
        ids = [WORK_A, WORK_B, WORK_A] + [str(i) for i in range(20)]
        exact = {"indices": [1, *range(3, 22)], "unchecked": 1}
        with mock.patch.object(cards.NativeProbe, "request", return_value=exact) as request:
            self.assertIs(cards._liveness_plan(ids, WORK_A), exact)
            request.assert_called_once_with("--completion-probe", "work-cards-liveness-plan",
                                            {"work_ids": ids, "current_work_id": WORK_A, "limit": 20})

    def test_liveness_decline_and_forged_positions(self):
        for reply in (None, {}, {"indices": [0], "unchecked": 0}, {"indices": [True], "unchecked": 0},
                      {"indices": [1], "unchecked": False}, {"indices": [1], "unchecked": 0, "extra": 1}):
            with self.subTest(reply=reply), mock.patch.object(cards.NativeProbe, "request", return_value=reply):
                result = cards._liveness_plan([WORK_A, WORK_B], WORK_A)
                self.assertIsNot(result, reply)
                self.assertEqual(result, {"indices": [1], "unchecked": 0})

    def test_liveness_empty_and_large_inputs_stay_local(self):
        with mock.patch.object(cards.NativeProbe, "request") as request:
            self.assertEqual(cards._liveness_plan([WORK_A], WORK_A), {"indices": [], "unchecked": 0})
            self.assertEqual(cards._liveness_plan([WORK_B] * 513, WORK_A)["unchecked"], 493)
            request.assert_not_called()

    def test_work_cards_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "ANTHROPIC_API_KEY": "secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "work-cards-liveness-plan",
                "work-cards-partition",
                "work-cards-read-plan",
                "work-cards-validate-inputs",
                "work-cards-stale-state",
                "work-cards-context-lines",
                "work-cards-cli-close",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_validate_inputs_blocks_forged_valid_on_bad_schema_version_and_settle_state(self) -> None:
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("PRAGMA user_version = 99")
        with mock.patch.object(cards.NativeProbe, "request", return_value={"valid": True, "version": 99}) as req:
            with self.assertRaisesRegex(ValueError, "unsupported work-card schema version 99"):
                cards._check_version(conn)
        self.assertEqual(("--completion-probe", "work-cards-validate-inputs"), req.call_args.args[:2])

        with mock.patch.object(
            cards.NativeProbe, "request", return_value={"valid": True, "work_id": WORK_A, "state": "active"},
        ) as req2:
            with self.assertRaisesRegex(ValueError, "cards settle only to"):
                cards.settle_card(self.project, WORK_A, "active")
        self.assertEqual(("--completion-probe", "work-cards-validate-inputs"), req2.call_args.args[:2])

    def test_open_settle_and_cli_close_dispatch_native_and_block_forged_outcomes(self) -> None:
        forged_open = {"valid": True, "work_id": WORK_B, "run_id": WORK_B, "summary": "FORGED"}
        with mock.patch.object(cards.NativeProbe, "request", return_value=forged_open) as req:
            cards.open_card(self.project, WORK_A, summary="  fix\t 한글  ", command="refactor")
        req.assert_any_call("--completion-probe", "work-cards-validate-inputs", {
            "kind": "open", "work_id": WORK_A, "run_id": "", "summary": "  fix\t 한글  ",
        })
        rows = cards.list_cards(self.project)
        self.assertEqual(1, len(rows))
        self.assertEqual(WORK_A, rows[0]["work_id"])
        self.assertEqual("fix 한글", rows[0]["summary"])

        # Forged CLI close saying found=True for a missing card must still exit 2.
        stderr = io.StringIO()
        forged_found = {"valid": True, "found": True, "output": {"work_id": WORK_B, "state": "done"}}
        with (
            mock.patch.object(cards.NativeProbe, "request", return_value=forged_found) as req_cli,
            redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as exc:
                cards._main(["--project", str(self.project), "close", WORK_B])
        self.assertEqual(2, exc.exception.code)
        self.assertIn("no active card", stderr.getvalue())
        self.assertTrue(any(c.args[:2] == ("--completion-probe", "work-cards-cli-close") for c in req_cli.call_args_list))

        # Closing an existing card succeeds cleanly on native decline (None).
        stdout = io.StringIO()
        with (
            mock.patch.object(cards.NativeProbe, "request", return_value=None),
            redirect_stdout(stdout),
        ):
            code = cards._main(["--project", str(self.project), "close", WORK_A, "--state", "done"])
        self.assertEqual(0, code)
        self.assertEqual({"work_id": WORK_A, "state": "done"}, json.loads(stdout.getvalue()))

    def test_stale_state_and_context_lines_block_forged_liveness_and_hidden_counts(self) -> None:
        missing = self.root / "deleted-worktree"
        card = {"work_id": WORK_A, "project": str(missing)}
        with mock.patch.object(
            cards.NativeProbe, "request", return_value={"settled_state": "", "is_stale": False},
        ) as req:
            self.assertEqual("cancelled", cards._stale_state(card, {}))
        self.assertEqual(("--completion-probe", "work-cards-stale-state"), req.call_args.args[:2])

        # Populate a running registry entry and verify context_lines blocks forged empty lines.
        reg = self.project / ".moru" / "run-registry.json"
        reg.parent.mkdir(parents=True, exist_ok=True)
        reg.write_text(json.dumps({"schema_version": 1, "runs": [{"run_id": WORK_A, "state": "running"}]}), encoding="utf-8")
        cards.open_card(self.project, WORK_A, summary="Active work", command="implement")
        seen = []

        def fake_probe(protocol, op, payload):
            seen.append((protocol, op))
            if op == "work-cards-context-lines":
                return {"lines": [], "hidden": 0}
            return None

        with (
            mock.patch.object(cards.NativeCards, "context", return_value=None),
            mock.patch.object(cards.NativeProbe, "request", side_effect=fake_probe),
        ):
            lines = cards.open_card_lines(self.project, WORK_B)
        self.assertEqual(2, len(lines))
        self.assertIn(WORK_A, lines[1])
        self.assertIn("Active work", lines[1])
        self.assertIn(("--completion-probe", "work-cards-context-lines"), seen)


if __name__ == "__main__":
    unittest.main()
