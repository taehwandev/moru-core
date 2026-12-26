"""Unit tests for Unit #10 agent-preflight native dispatch, parity, and security fallbacks."""

from __future__ import annotations

from argparse import Namespace
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from support import native_probe_transport  # noqa: E402
from workflow_effect_policy import ROUTE_MINIMUM_EFFECT, route_minimum_effect  # noqa: E402


def _load_preflight():
    spec = importlib.util.spec_from_file_location("agent_preflight_b6", ROOT / "scripts" / "agent-preflight.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


preflight = _load_preflight()


def _ref_worker_env(payload: dict) -> dict:
    enforcement = payload["enforcement"]
    parent_ro = payload["parent_readonly"]
    expected_ev = payload["expected_evidence"]
    actual_ev = payload["actual_evidence"]
    expected_tok = payload["expected_token"]
    actual_tok = payload["actual_token"]
    if parent_ro == "1":
        err = (
            "reusable worker is missing parent-evidence-readonly enforcement"
            if enforcement != "parent-evidence-readonly"
            else "this worker received a reusable parent capsule and cannot create or overwrite parent evidence"
        )
    elif not expected_ev:
        err = (
            "worker capability enforcement scope is unsupported"
            if enforcement and enforcement != "worker-evidence-and-state"
            else ""
        )
    elif enforcement != "worker-evidence-and-state":
        err = "isolated worker is missing worker-evidence-and-state enforcement"
    elif actual_ev != expected_ev:
        err = "worker start must use the launcher-issued isolated evidence path"
    elif not expected_tok or actual_tok != expected_tok:
        err = "worker start must use the launcher-issued single-use reservation token"
    else:
        err = ""
    return {"ok": err == "", "error": err}


def _ref_worker_evidence(payload: dict) -> dict:
    under = payload["under_worker_root"]
    parts = payload["relative_parts_len"]
    name = payload["filename"]
    root_sym = payload["root_is_symlink"]
    parent_dir = payload["parent_is_dir"]
    parent_sym = payload["parent_is_symlink"]
    has_tok = payload["has_token"]
    tok_match = payload["token_matches"]
    if not under:
        err = "worker reservation tokens are valid only under the project worker evidence root" if has_tok else ""
    elif parts != 2 or name != "preflight.json":
        err = "worker evidence must use one reserved worker directory and preflight.json"
    elif root_sym:
        err = "worker evidence root must not resolve through a symlink"
    elif not parent_dir or parent_sym:
        err = "worker evidence directory must already be exclusively reserved and must not be a symlink"
    elif not has_tok:
        err = "worker evidence requires a single-use worker reservation token"
    elif not tok_match:
        err = "worker reservation token does not match this evidence path"
    else:
        err = ""
    return {"ok": err == "", "error": err}


class GateOutcomeTests(unittest.TestCase):
    def setUp(self):
        preflight._gate_outcome.cache_clear()
        self.addCleanup(preflight._gate_outcome.cache_clear)

    def test_outcome_matrix_and_reuse(self):
        for failed, routed, accepted, code in (
            (False, False, False, 0), (False, True, True, 0),
            (True, False, False, 1), (True, True, False, 1),
        ):
            reply = dict(initialize_gate=accepted, update_label=accepted, exit_code=code)
            with mock.patch.object(preflight.NativeProbe, "request", return_value=reply) as probe:
                for _ in range(2):
                    self.assertEqual(preflight._gate_outcome(failed, routed), (accepted, accepted, code))
                probe.assert_called_once_with("--completion-probe", "preflight-gate-outcome",
                                              {"failed": failed, "routed": routed})

    def test_late_failure_cannot_reuse_success(self):
        success = dict(initialize_gate=True, update_label=True, exit_code=0)
        with (mock.patch.object(preflight.NativeProbe, "request", return_value=success) as probe,
              mock.patch.object(preflight, "write_spill_label") as label):
            self.assertTrue(preflight._gate_outcome(False, True)[0])
            self.assertEqual(preflight._preflight_result_with_label(["gate failed"], {"command": "unknown"}), 1)
            label.assert_not_called()
            self.assertEqual(probe.call_count, 2)

    def test_decline_and_malformed_outcomes_keep_local_types(self):
        for reply in (None, {}, dict(initialize_gate=0, update_label=0, exit_code=True),
                      dict(initialize_gate=True, update_label=True, exit_code=0, extra=True)):
            preflight._gate_outcome.cache_clear()
            with mock.patch.object(preflight.NativeProbe, "request", return_value=reply):
                gate, update, code = preflight._gate_outcome(True, True)
                self.assertIs(gate, False)
                self.assertIs(update, False)
                self.assertIs(type(code), int)
                self.assertEqual(code, 1)


class AgentPreflightNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "proj"
        self.project.mkdir()

    def test_evidence_plan_dispatch(self) -> None:
        for code, route, state, failures in (
            (2, None, "absent", ["route failed"]),
            (0, None, "absent", ["invalid JSON"]),
            (0, {}, "empty", []),
            (0, {"missing": ["doc"]}, "present", ["missing doc"]),
            (0, {"command": "feature"}, "present", []),
        ):
            result = {"stderr": "diagnostic", "stdout": "private", "returncode": code}
            expected = preflight.route_command_record(result, route)
            bind = not failures and bool(route)
            reply = {"fields": list(expected), "snapshot": bind}
            with self.subTest(state=state, code=code), mock.patch.object(
                preflight.NativeProbe, "request", return_value=reply
            ) as probe, mock.patch.object(preflight, "route_command_record", side_effect=AssertionError):
                record, snapshot = preflight._evidence_plan(result, route, failures)
                self.assertEqual(list(expected.items()), list(record.items()))
                self.assertIs(bind, snapshot)
                probe.assert_called_once_with("--completion-probe", "preflight-evidence-plan", {
                    "status": code, "fields": list(result), "route": state, "failed": bool(failures),
                })

    def test_evidence_decline_or_forgery_uses_python(self) -> None:
        result = {"returncode": 0, "stdout": "malformed", "stderr": "detail"}
        for reply in (
            None, {}, {"fields": list(result), "snapshot": True},
            {"fields": list(result), "snapshot": 0},
            {"fields": ["returncode", "stderr"], "snapshot": False},
            {"fields": list(reversed(result)), "snapshot": False},
        ):
            with self.subTest(reply=reply), mock.patch.object(
                preflight.NativeProbe, "request", return_value=reply
            ), mock.patch.object(
                preflight, "route_command_record", wraps=preflight.route_command_record
            ) as fallback:
                self.assertEqual((result, False), preflight._evidence_plan(result, None, ["parse"]))
                fallback.assert_called_once_with(result, None)

    def test_new_preflight_probe_operations_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "UNRELATED": "drop"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "preflight-worker-env",
                "preflight-worker-evidence",
                "preflight-route-command",
                "preflight-read-only-mode",
                "preflight-gate-outcome",
                "preflight-evidence-plan",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_worker_env_dispatches_native_and_rejects_forged_allow(self) -> None:
        worker_ev = self.project / ".moru/workers/w1/preflight.json"
        cases = (
            ({}, None, "", None),
            ({"MORU_PARENT_EVIDENCE_READONLY": "1"}, None, "", "parent-evidence-readonly"),
            (
                {"MORU_PARENT_EVIDENCE_READONLY": "1", "MORU_CAPABILITY_ENFORCEMENT": "parent-evidence-readonly"},
                None, "", "reusable parent capsule",
            ),
            ({"MORU_CAPABILITY_ENFORCEMENT": "bogus"}, None, "", "unsupported"),
            (
                {"MORU_WORKER_EVIDENCE": str(worker_ev), "MORU_CAPABILITY_ENFORCEMENT": "wrong"},
                worker_ev, "tok", "worker-evidence-and-state",
            ),
            (
                {
                    "MORU_WORKER_EVIDENCE": str(worker_ev),
                    "MORU_CAPABILITY_ENFORCEMENT": "worker-evidence-and-state",
                    "MORU_WORKER_RESERVATION_TOKEN": "tok",
                },
                self.project / ".moru/preflight.json", "tok", "isolated evidence path",
            ),
            (
                {
                    "MORU_WORKER_EVIDENCE": str(worker_ev),
                    "MORU_CAPABILITY_ENFORCEMENT": "worker-evidence-and-state",
                    "MORU_WORKER_RESERVATION_TOKEN": "tok",
                },
                worker_ev, "wrong", "single-use reservation token",
            ),
            (
                {
                    "MORU_WORKER_EVIDENCE": str(worker_ev),
                    "MORU_CAPABILITY_ENFORCEMENT": "worker-evidence-and-state",
                    "MORU_WORKER_RESERVATION_TOKEN": "tok",
                },
                worker_ev, "tok", None,
            ),
        )
        for env, evidence, token, expected_err in cases:
            with self.subTest(env=env, expected_err=expected_err):
                args = Namespace(evidence=evidence, worker_reservation_token=token)
                calls = []

                def fake_probe(protocol, operation, payload):
                    calls.append((protocol, operation, payload))
                    return _ref_worker_env(payload)

                with (
                    mock.patch.dict(os.environ, env, clear=True),
                    mock.patch.object(preflight.NativeProbe, "request", side_effect=fake_probe),
                ):
                    if expected_err is None:
                        preflight._enforce_worker_environment(args)
                    else:
                        with self.assertRaisesRegex(ValueError, expected_err):
                            preflight._enforce_worker_environment(args)
                self.assertEqual([("--completion-probe", "preflight-worker-env")], [c[:2] for c in calls])

        # Forged ok=True must never bypass a mandatory worker env rejection.
        args = Namespace(evidence=None, worker_reservation_token="")
        with (
            mock.patch.dict(
                os.environ,
                {"MORU_PARENT_EVIDENCE_READONLY": "1", "MORU_CAPABILITY_ENFORCEMENT": "parent-evidence-readonly"},
                clear=True,
            ),
            mock.patch.object(preflight.NativeProbe, "request", return_value={"ok": True, "error": ""}),
            self.assertRaisesRegex(ValueError, "reusable parent capsule"),
        ):
            preflight._enforce_worker_environment(args)

    def test_worker_evidence_dispatches_native_and_rejects_forged_allow(self) -> None:
        state_home = self.root / "state"
        with mock.patch.dict(os.environ, {"MORU_STATE_HOME": str(state_home)}, clear=True):
            worker_dir = preflight.project_state_dir_target(self.project) / "workers" / "w1"
            worker_dir.mkdir(parents=True)
            worker_file = worker_dir / "preflight.json"

            calls = []

            def fake_probe(protocol, operation, payload):
                if operation == "doctor-state-policy":
                    return None  # Use local project-state checks outside the worker probe fixture.
                calls.append((protocol, operation, payload))
                if operation == "preflight-worker-env":
                    return {"ok": True, "error": ""}
                return _ref_worker_evidence(payload)

            args = Namespace(project=self.project, evidence=worker_file, worker_reservation_token="tok-1")
            with (
                mock.patch.object(preflight.NativeProbe, "request", side_effect=fake_probe),
                mock.patch.object(preflight, "worker_reservation_matches", return_value=True),
            ):
                resolved = preflight.resolve_evidence_path(args, self.project)
            self.assertEqual(worker_file, resolved)
            self.assertEqual(
                ["preflight-worker-env", "preflight-worker-evidence"],
                [op for _, op, _ in calls],
            )

            # Forged ok=True must never allow a mismatched reservation token or symlink escape.
            with (
                mock.patch.object(preflight.NativeProbe, "request", return_value={"ok": True, "error": ""}),
                mock.patch.object(preflight, "worker_reservation_matches", return_value=False),
                self.assertRaisesRegex(ValueError, "does not match"),
            ):
                preflight.resolve_evidence_path(args, self.project)

            outside = self.project / "custom-preflight.json"
            with (
                mock.patch.object(preflight.NativeProbe, "request", return_value={"ok": True, "error": ""}),
                self.assertRaisesRegex(ValueError, "only under the project worker evidence root"),
            ):
                preflight.resolve_evidence_path(
                    Namespace(project=self.project, evidence=outside, worker_reservation_token="tok-1"),
                    self.project,
                )

    def test_route_command_dispatches_native_and_falls_back_on_malformed(self) -> None:
        args = Namespace(
            command="refactor",
            project=self.project,
            request="Refactor module",
            request_classified=False,
            classification_evidence="",
            continuation_scope="prior",
            intent_envelope='{"mode":"work"}',
            approval_record="",
            runtime_session_id="sess-1",
            parent_evidence=None,
            platform=["web"],
            concern=["testing", "security"],
            surface_path=["scripts/agent-preflight.py"],
        )
        with mock.patch.object(preflight.NativeProbe, "request", return_value=None):
            expected = preflight.route_command(args, ROOT)

        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {"argv": expected}

        with mock.patch.object(preflight.NativeProbe, "request", side_effect=fake_probe):
            actual = preflight.route_command(args, ROOT)
        self.assertEqual(expected, actual)
        self.assertEqual([("--completion-probe", "preflight-route-command")], [c[:2] for c in calls])

        # Forged prefix or non-string argv falls back cleanly to Python.
        for bad in (None, {}, {"argv": ["sh", "-c", "evil"]}, {"argv": expected, "extra": 1}, {"argv": [1]}):
            with self.subTest(bad=bad), mock.patch.object(preflight.NativeProbe, "request", return_value=bad):
                self.assertEqual(expected, preflight.route_command(args, ROOT))

    def test_effective_read_only_native_parity_and_vibeguard_bypass_defense(self) -> None:
        for command, floor in (*ROUTE_MINIMUM_EFFECT.items(), ("no-such-route", "external_write")):
            for requested in (False, True):
                expected = requested or floor == "read"
                calls = []

                def fake_probe(protocol, operation, payload, *, _floor=floor, _expected=expected):
                    calls.append((protocol, operation, payload))
                    return {
                        "route_minimum_effect": _floor,
                        "read_only": _expected,
                        "skip_vibeguard": _expected,
                    }

                with mock.patch.object(preflight.NativeProbe, "request", side_effect=fake_probe):
                    self.assertEqual(expected, preflight.effective_read_only(command, requested))
                self.assertEqual([("--completion-probe", "preflight-read-only-mode")], [c[:2] for c in calls])

        # Forged reply attempting to mark a writable route read-only (skipping VibeGuard) is rejected.
        for forged in (
            {"route_minimum_effect": "read", "read_only": True, "skip_vibeguard": True},
            {"route_minimum_effect": "local_write", "read_only": True, "skip_vibeguard": True},
            {"route_minimum_effect": "local_write", "read_only": False, "skip_vibeguard": True},
            {"route_minimum_effect": "local_write", "read_only": 1, "skip_vibeguard": 1},
            None,
        ):
            with self.subTest(forged=forged), mock.patch.object(
                preflight.NativeProbe, "request", return_value=forged,
            ):
                self.assertFalse(preflight.effective_read_only("bugfix", False))
                self.assertEqual("local_write", route_minimum_effect("bugfix"))


if __name__ == "__main__":
    unittest.main()
