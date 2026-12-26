"""Unit tests for Unit #6 Phase 2 mailbox native policy probes, parity, and fail-closed fallbacks."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _entry in (str(ROOT / "tests"), str(ROOT / "scripts")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import agent_mailbox_dedupe as dedupe  # noqa: E402
import agent_mailbox_delivery as delivery  # noqa: E402
import agent_mailbox_reference as reference  # noqa: E402
import agent_mailbox_store as store  # noqa: E402
import agent_mailbox_task_binding as binding  # noqa: E402
from agent_execution_capsule import refresh_execution_capsule  # noqa: E402
from agent_gate_evidence import record_gate_evidence  # noqa: E402
from agent_route_state import request_fingerprint  # noqa: E402
from agent_run_registry import evidence_binding_key, register_run, registry_path, transition_run  # noqa: E402
from support import native_probe_transport  # noqa: E402
from support.global_state import project_state_dir_target  # noqa: E402
from test_agent_continuation_checkpoint import initialize_git  # noqa: E402


class PendingResultTests(unittest.TestCase):
    def test_targeted_batch_runs_once_after_unlock(self):
        mailbox = mock.Mock()
        mailbox.lease_dir.return_value = mailbox.dedupe_dir.return_value = Path(".")
        mailbox.pending.return_value = [
            (None, None, {"sender": "hq", "moru_session_id": target, "message_id": suffix,
                          "dedupe_key": "hq:run:" + suffix, "body": "private"})
            for target, suffix in [("S1", "z"), ("other", "x"), ("s1", "a")]
        ]
        lock = mock.MagicMock()

        def probe(protocol, operation, payload):
            lock.__exit__.assert_called_once()
            self.assertEqual(payload, {"rows": [[1, False, False], [0, False, False]]})
            return {"pending": [0, 1]}

        with (
            mock.patch.object(delivery, "_stores", return_value=[mailbox]),
            mock.patch.object(delivery, "state_lock", return_value=lock),
            mock.patch.object(delivery, "_read_lease", return_value={}),
            mock.patch.object(delivery, "check_dedupe_record", return_value=None),
            mock.patch.object(delivery.NativeProbe, "request", side_effect=probe) as request,
        ):
            result = delivery.pending_hq_results(Path("."), "claude", "s1")
        self.assertEqual(result, ["hq:run:a", "hq:run:z"])
        request.assert_called_once_with("--completion-probe", "mailbox-pending-results", mock.ANY)

    def test_filter_before_dedupe_and_reject_forged_ranks(self):
        rows = [("b", True, False), ("a", False, False), ("c", False, True),
                ("b", False, False), ("a", False, False)]
        with mock.patch.object(delivery.NativeProbe, "request") as request:
            self.assertEqual(delivery._pending_result_keys([]), [])
            self.assertEqual(delivery._pending_result_keys(rows * 820), ["a", "b"])
            request.assert_not_called()
            for reply in (None, [], {"pending": [0, 1]}, {"pending": [False, True]},
                          {"pending": [1, 0]}, {"pending": [2]}, {"pending": [-1, 99]},
                          {"pending": []}, {"pending": [0, 1], "extra": True}):
                with self.subTest(reply=reply):
                    request.return_value = reply
                    self.assertEqual(delivery._pending_result_keys(rows), ["a", "b"])
            request.side_effect = FileNotFoundError
            self.assertEqual(delivery._pending_result_keys(rows), ["a", "b"])


class MailboxPhase2NativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project, self.rules = self.root / "project", self.root / "rules"
        self.project.mkdir()
        self.rules.mkdir()
        (self.project / "AGENTS.md").write_text("uses moru\n", encoding="utf-8")
        (self.rules / "guide.md").write_text("guidance\n", encoding="utf-8")
        initialize_git(self.project)
        (self.project / ".moru").mkdir(exist_ok=True)
        (self.project / ".moru" / "state-ready").touch()
        initialize_git(self.rules)
        env = mock.patch.dict(os.environ, {"MORU_STATE_HOME": str(self.root / "state")})
        env.start()
        self.addCleanup(env.stop)
        self.identity = {"runtime": "codex", "session_id": "phase2-session"}
        self.route = {
            "command": "task", "gates": ["request intake"], "required_docs": [], "lifecycle_version": 2,
            "request_classification": {"intent_envelope": {
                "schema_valid": True, "envelope_present": True, "failures": [], "effective_effect": "local_write",
            }},
        }
        self.intake = {"request": "implement mailbox phase2", "request_classified": False}
        state = project_state_dir_target(self.project)
        self.run = register_run(self.project, state / "preflight.json", self.route, self.intake)
        self.evidence = state / "runs" / self.run["run_id"] / "preflight.json"
        self.evidence.parent.mkdir(parents=True)
        reg = json.loads(registry_path(self.project).read_text(encoding="utf-8"))
        reg["runs"][0]["evidence_key"] = evidence_binding_key(self.project, self.evidence)
        registry_path(self.project).write_text(json.dumps(reg), encoding="utf-8")
        self.preflight = {
            "project": str(self.project), "rules": str(self.rules), "route": self.route,
            "request_intake": self.intake, "runtime_session": self.identity,
        }
        self._refresh_capsule()

    def _refresh_capsule(self) -> None:
        self.evidence.write_text(json.dumps(self.preflight), encoding="utf-8")
        record_gate_evidence(
            evidence_path=self.evidence, preflight=self.preflight,
            gate="request intake", status="SUCCESS", evidence="explicit scoped test authorization",
        )
        refresh_execution_capsule(self.project, self.rules, self.evidence, self.route)

    def test_phase2_mailbox_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "UNRELATED": "drop"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "mailbox-pending-results",
                "mailbox-task-binding-policy",
                "mailbox-store-packet-validate",
                "mailbox-delivery-claim-policy",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_task_binding_admit_writable_scope_native_and_fail_closed(self) -> None:
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            if operation == "mailbox-task-binding-policy" and payload.get("kind") == "admit_writable_scope":
                return {"ok": True, "error": ""}
            return None

        with mock.patch.object(binding.NativeProbe, "request", side_effect=fake_probe):
            bound = binding.task_binding(self.project, self.identity, self.evidence)
        self.assertEqual(request_fingerprint(self.intake), bound["request"])
        self.assertIn(
            ("--completion-probe", "mailbox-task-binding-policy", "admit_writable_scope"),
            [(p, o, body.get("kind")) for p, o, body in calls if isinstance(body, dict)],
        )

        # Forged ok=True on read-only execution mode or read-floor command must fail closed.
        forged_admit = lambda _p, op, _b: {"ok": True, "error": ""} if op == "mailbox-task-binding-policy" else None
        for update in (
            {"execution_mode": {"read_only": True}},
            {"route": {**self.route, "command": "analysis"}},
            {"route": {**self.route, "request_classification": {"intent_envelope": {
                "schema_valid": True, "envelope_present": True, "failures": ["missing"], "effective_effect": "local_write",
            }}}},
        ):
            with self.subTest(update=update), mock.patch.dict(self.preflight, update):
                self._refresh_capsule()
                with mock.patch.object(binding.NativeProbe, "request", side_effect=forged_admit):
                    with self.assertRaisesRegex(ValueError, "writable scope"):
                        binding.task_binding(self.project, self.identity, self.evidence)

        # Native decline falls back cleanly for valid writable scope.
        self._refresh_capsule()
        with mock.patch.object(binding.NativeProbe, "request", return_value=None):
            self.assertEqual(bound["request"], binding.task_binding(self.project, self.identity, self.evidence)["request"])

    def test_validate_task_packet_native_and_fail_closed(self) -> None:
        mstore = store.MailboxStore(self.project, evidence_path=self.evidence)
        packet = mstore.enqueue(sender="codex", recipient="codex", kind="task", body="Run step", ttl_seconds=600)
        bound = binding.task_binding(self.project, self.identity, self.evidence)
        expected_fp = hashlib.sha256(f"{self.run['run_id']}/preflight.json".encode()).hexdigest()
        seen_ops = []

        def fake_probe(protocol, operation, payload):
            seen_ops.append((operation, payload.get("kind")))
            if operation == "mailbox-store-packet-validate" and payload.get("kind") == "validate_v1_packet":
                return {"ok": True, "error": ""}
            if operation == "mailbox-task-binding-policy" and payload.get("kind") == "validate_task_packet":
                return {"ok": True, "error": "", "expected_evidence_fingerprint": expected_fp}
            return None

        with mock.patch.object(binding.NativeProbe, "request", side_effect=fake_probe):
            binding.validate_task(self.project, self.identity, packet, bound)
        self.assertIn(("mailbox-store-packet-validate", "validate_v1_packet"), seen_ops)
        self.assertIn(("mailbox-task-binding-policy", "validate_task_packet"), seen_ops)

        # Forged ok=True must never admit non-task, expired, tampered evidence_fingerprint, or wrong request binding.
        forged = {"ok": True, "error": "", "expected_evidence_fingerprint": expected_fp}
        expired = {
            **packet,
            "created_at": (datetime.now(timezone.utc) - timedelta(seconds=600)).isoformat(),
            "expires_at": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
        }
        cases = [
            ({**packet, "kind": "opinion"}, bound, "live execution-bound task"),
            (expired, bound, "live execution-bound task"),
            ({**packet, "evidence_fingerprint": "0" * 64}, bound, "outside the current authorized request"),
            (packet, {**bound, "request": "f" * 64}, "outside the current authorized request"),
        ]
        for bad_pkt, bad_bind, msg in cases:
            with self.subTest(msg=msg), mock.patch.object(binding.NativeProbe, "request", return_value=forged):
                with self.assertRaisesRegex(ValueError, msg):
                    binding.validate_task(self.project, self.identity, bad_pkt, bad_bind)

    def test_validate_completion_binding_native_and_fail_closed(self) -> None:
        bound = binding.task_binding(self.project, self.identity, self.evidence)
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((operation, payload.get("kind")))
            if operation == "mailbox-task-binding-policy" and payload.get("kind") == "validate_completion_binding":
                return {"ok": True, "error": ""}
            return None

        with mock.patch.object(binding.NativeProbe, "request", side_effect=fake_probe):
            binding.validate_completion_binding(self.project, self.identity, bound)
        self.assertIn(("mailbox-task-binding-policy", "validate_completion_binding"), calls)

        # Forged ok=True on bad path, wrong request, stale session, or cancelled run must fail closed.
        forged = {"ok": True, "error": ""}
        with mock.patch.object(binding.NativeProbe, "request", return_value=forged):
            with self.assertRaisesRegex(ValueError, "valid run-local evidence binding"):
                binding.validate_completion_binding(self.project, self.identity, {**bound, "evidence": "../preflight.json"})
            with self.assertRaisesRegex(ValueError, "request binding has changed"):
                binding.validate_completion_binding(self.project, self.identity, {**bound, "request": "0" * 64})
            with self.assertRaisesRegex(ValueError, "session binding is missing or stale"):
                binding.validate_completion_binding(
                    self.project, {"runtime": "codex", "session_id": "other-session"}, bound,
                )
            transition_run(self.project, self.evidence, "cancelled")
            with self.assertRaisesRegex(ValueError, "bound run state: cancelled"):
                binding.validate_completion_binding(self.project, self.identity, bound)

    def test_stop_readiness_and_awaits_review_native_fail_closed_and_context_fast_path(self) -> None:
        now = time.time()
        pending_rec = {"session_id": "s1", "status": "pending", "expires_at": now + 60}
        expired_rec = {"session_id": "s1", "status": "pending", "expires_at": now - 1}
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((operation, payload.get("kind")))
            if payload.get("kind") == "awaits_review":
                return {"awaits": True}
            if payload.get("kind") == "stop_readiness":
                return {"signal_ready": True, "ready": True}
            return None

        with mock.patch.object(binding.NativeProbe, "request", side_effect=fake_probe):
            self.assertTrue(binding._native_awaits_review(pending_rec, "s1", now=now))
            # Forged awaits=True on expired or foreign review fails closed to False.
            self.assertFalse(binding._native_awaits_review(expired_rec, "s1", now=now))
            self.assertFalse(binding._native_awaits_review(pending_rec, "other", now=now))
            # Forged signal_ready/ready=True on blocked stop flags fails closed to False.
            self.assertFalse(binding.stop_signal_ready({"stop_hook_active": True}, self.identity))
            self.assertFalse(binding.stop_signal_ready({"user_interrupted": True}, self.identity))
            self.assertFalse(binding.stop_signal_ready({"stop_reason": "user_stop"}, self.identity))
            self.assertTrue(binding.stop_ready({}, self.identity, self.project))
            with mock.patch("agent_continuation_store.read_continuation_packet", return_value={"packet": {"phase": "blocked"}}):
                self.assertFalse(binding.stop_ready({}, self.identity, self.project))

        self.assertIn(("mailbox-task-binding-policy", "awaits_review"), calls)
        self.assertIn(("mailbox-task-binding-policy", "stop_readiness"), calls)

        # Isolate continuation storage so its workspace probes cannot mask a StopContext regression.
        ctx = binding.StopContext(self.evidence, False)
        with (
            mock.patch("agent_continuation_store.continuation_path", return_value=self.root / "packet.json"),
            mock.patch("agent_continuation_store.read_continuation_packet", return_value={}),
            mock.patch.object(binding.NativeProbe, "request") as probe_mock,
        ):
            self.assertTrue(binding.stop_signal_ready({}, self.identity, context=ctx))
            self.assertTrue(binding.stop_ready({}, self.identity, self.project, context=ctx))
        probe_mock.assert_not_called()

    def test_v1_v2_packet_validation_and_receipt_projection_fail_closed(self) -> None:
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        mstore = store.MailboxStore(self.project, evidence_path=self.evidence, clock=lambda: now)
        v1 = mstore.enqueue(sender="codex", recipient="claude", kind="review", body="ok", ttl_seconds=600)
        rstore = reference.ReferenceMailboxStore(self.project, clock=lambda: now)
        v2 = rstore.enqueue(sender="codex", recipient="claude", kind="review", body="ok v2", ttl_seconds=600)
        v2_path = rstore.root / "inbox" / "claude" / f"{v2['message_id']}.json"

        seen = []

        def fake_probe(protocol, operation, payload):
            seen.append((operation, payload.get("kind")))
            kind = payload.get("kind")
            if kind in ("validate_v1_packet", "validate_v2_packet"):
                return {"ok": True, "error": ""}
            if kind == "acknowledgement_project":
                if payload["schema_version"] == 1:
                    return {"receipt": {"schema_version": 1, **payload["packet"], "consumed_at": payload["consumed_at"]}}
                return {"receipt": {"schema_version": 2, **payload["packet"], "consumed_at": payload["consumed_at"]}}
            return None

        with mock.patch.object(store.NativeProbe, "request", side_effect=fake_probe):
            store._validate_packet(v1, self.project, self.run["run_id"], "claude", str(v1["message_id"]))
            self.assertEqual(v2["message_id"], reference._read_reference_packet(v2_path, rstore.repository_id, "claude")["message_id"])
            r1 = store._acknowledgement(v1, now)
        self.assertEqual(1, r1["schema_version"])
        self.assertIn(("mailbox-store-packet-validate", "validate_v1_packet"), seen)
        self.assertIn(("mailbox-store-packet-validate", "validate_v2_packet"), seen)
        self.assertIn(("mailbox-store-packet-validate", "acknowledgement_project"), seen)

        # Forged ok=True must never admit invalid v1 or v2 packets.
        with mock.patch.object(store.NativeProbe, "request", return_value={"ok": True, "error": ""}):
            for mutated in (
                {**v1, "project_fingerprint": "0" * 64},
                {**v1, "source_run_id": "0" * 32},
                {**v1, "recipient": "codex"},
                {**v1, "dedupe_key": ""},
                {**v1, "expires_at": v1["created_at"]},
            ):
                with self.subTest(v1_mutated=list(mutated)):
                    with self.assertRaises(ValueError):
                        store._validate_packet(mutated, self.project, self.run["run_id"], "claude", str(v1["message_id"]))
            bad_v2_path = self.root / f"{v2['message_id']}.json"
            bad_v2_path.write_text(json.dumps({**v2, "repository_id": "foreign-repo"}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "repository/runtime binding"):
                reference._read_reference_packet(bad_v2_path, rstore.repository_id, "claude")

        # Forged receipt must be rejected fail-closed.
        with mock.patch.object(store.NativeProbe, "request", return_value={"receipt": {"forged": True}}):
            safe_r1 = store._acknowledgement(v1, now)
        self.assertEqual(v1["message_id"], safe_r1["message_id"])
        self.assertEqual(1, safe_r1["schema_version"])

    def test_dedupe_record_projection_native_and_fail_closed(self) -> None:
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        ddir = self.root / "dedupe"
        exp_digest = dedupe.dedupe_digest("HQ", "AGY", "S1", "hq:run:1")
        exp_record = {
            "schema_version": 1, "message_id": "a" * 32, "dedupe_key": "hq:run:1",
            "sender": "hq", "recipient": "antigravity", "moru_session_id": "S1",
            "state": "queued", "recorded_at": now.isoformat(), "expires_at": "2026-01-02T00:00:00+00:00",
        }
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((operation, payload.get("kind")))
            return {"digest": exp_digest, "record": exp_record}

        # Patch only this module's binding. Atomic writes have their own capsule policy.
        with mock.patch.object(dedupe, "NativeProbe") as policy:
            policy.request.side_effect = fake_probe
            dedupe.write_dedupe_record(ddir, "HQ", "AGY", "S1", "hq:run:1", "a" * 32, now, exp_record["expires_at"], state="queued")
        self.assertEqual([("mailbox-store-packet-validate", "dedupe_record_project")], calls)
        self.assertEqual(exp_record, json.loads((ddir / f"{exp_digest}.json").read_text(encoding="utf-8")))

        # Forged traversal digest or tampered record state is rejected fail-closed.
        ddir2 = self.root / "dedupe2"
        forged = {"digest": "../escape", "record": {**exp_record, "state": "acked"}}
        with mock.patch.object(dedupe.NativeProbe, "request", return_value=forged):
            dedupe.write_dedupe_record(ddir2, "HQ", "AGY", "S1", "hq:run:1", "a" * 32, now, exp_record["expires_at"], state="queued")
        self.assertFalse((self.root / "escape.json").exists())
        self.assertEqual("queued", json.loads((ddir2 / f"{exp_digest}.json").read_text(encoding="utf-8"))["state"])

    def test_delivery_claim_select_and_lease_transition_native_and_fail_closed(self) -> None:
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        rstore = reference.ReferenceMailboxStore(self.project, clock=lambda: now)
        mine = rstore.enqueue(sender="hq", recipient="claude", kind="result", body="secret-mine",
                              ttl_seconds=3600, moru_session_id="S1", dedupe_key="hq:run:1")
        other = rstore.enqueue(sender="hq", recipient="claude", kind="result", body="secret-other",
                               ttl_seconds=3600, moru_session_id="S2", dedupe_key="hq:run:2")
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((operation, payload))
            kind = payload.get("kind")
            if operation == "mailbox-delivery-claim-policy" and kind == "claim_select":
                idx = [c["index"] for c in payload["candidates"] if c["message_id"] == mine["message_id"]]
                return {"claim_indices": idx, "commit_acked_indices": []}
            if operation == "mailbox-delivery-claim-policy" and kind == "lease_transition":
                return {"update": True, "next_state": "delivered" if payload["action"] == "mark_delivered" else "claimed"}
            return None

        deliv = delivery.SessionDelivery(self.project, "claude", "sess-1", clock=lambda: now, moru_session_id="S1")
        with mock.patch.object(delivery.NativeProbe, "request", side_effect=fake_probe):
            claimed = deliv.claim()
            deliv.mark_delivered([mine["message_id"]])
            deliv.retry_rejected()
        self.assertEqual([mine["message_id"]], [p["message_id"] for p in claimed])
        claim_calls = [p for op, p in calls if op == "mailbox-delivery-claim-policy" and p.get("kind") == "claim_select"]
        self.assertEqual(1, len(claim_calls))
        for row in claim_calls[0]["candidates"]:
            self.assertNotIn("body", row)
        trans_actions = [p["action"] for op, p in calls if op == "mailbox-delivery-claim-policy" and p.get("kind") == "lease_transition"]
        self.assertEqual(["mark_delivered", "retry_rejected"], trans_actions)

        # Forged claim_indices attempting to steal S2's packet or delete un-acked packets must fail closed.
        forged_claim = {"claim_indices": [0, 1], "commit_acked_indices": [0, 1]}
        deliv2 = delivery.SessionDelivery(self.project, "claude", "sess-2", clock=lambda: now, moru_session_id="S1")
        with mock.patch.object(delivery.NativeProbe, "request", return_value=forged_claim):
            self.assertEqual([], deliv2.claim())  # mine is leased by sess-1, other belongs to S2
        self.assertEqual(2, rstore.status("claude")["pending"])

        # Forged lease_transition must never mutate another session's lease.
        lease_path = rstore.lease_dir("claude") / f"{mine['message_id']}.json"
        before = lease_path.read_text(encoding="utf-8")
        with mock.patch.object(delivery.NativeProbe, "request", return_value={"update": True, "next_state": "delivered"}):
            deliv2.mark_delivered([mine["message_id"]])
            deliv2.retry_rejected()
        self.assertEqual(before, lease_path.read_text(encoding="utf-8"))
        self.assertNotEqual(mine["message_id"], other["message_id"])


if __name__ == "__main__":
    unittest.main()
