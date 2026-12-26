"""Unit tests for Unit #6 agent-mailbox policy probes, parity, and fail-closed fallbacks."""

from __future__ import annotations

import importlib.util
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_mailbox as mailbox
import agent_mailbox_dedupe as dedupe  # noqa: E402
import agent_mailbox_delivery as delivery  # noqa: E402
import agent_mailbox_reference as reference  # noqa: E402
import agent_mailbox_store as store  # noqa: E402
from support import native_probe_transport  # noqa: E402


def _load_mailbox_cli():
    spec = importlib.util.spec_from_file_location("agent_mailbox_b13", ROOT / "scripts" / "agent-mailbox.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mailbox_cli = _load_mailbox_cli()


class MailboxPolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_status_totals_exact_isolated_and_bounded(self):
        local, reference = [1, 2, 0, 4], [4, 0, 1, 2]
        totals = [5, 2, 1, 6]
        probe = native_probe_transport.NativeProbe
        with (mock.patch.object(probe, "available", return_value=False) as available,
              mock.patch.object(probe, "request") as request):
            self.assertEqual(mailbox._status_totals(local, reference), totals)
            available.return_value = True
            self.assertEqual(mailbox._status_totals(local, [0] * 4), local)
            self.assertEqual(mailbox._status_totals([2**64 - 1] * 4, [1] * 4), [2**64] * 4)
            request.assert_not_called()
            request.return_value = {"totals": totals}
            self.assertIs(mailbox._status_totals(local, reference), totals)
            request.assert_called_once_with("--completion-probe", "mailbox-status-totals",
                                            {"local": local, "reference": reference})
            for reply in (None, {}, {"totals": totals[::-1]}, {"totals": totals[:3]},
                          {"totals": [5, 2, True, 6]}, {"totals": totals, "extra": 1}):
                request.return_value = reply
                result = mailbox._status_totals(local, reference)
                self.assertEqual(result, totals)
                self.assertIs(type(result[2]), int)
                self.assertIsNot(result, (reply or {}).get("totals"))

    def test_new_mailbox_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "UNRELATED": "drop"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "mailbox-packet-build",
                "mailbox-delivery-policy",
                "mailbox-dedupe-packets",
                "mailbox-cli-format",
                "mailbox-status-totals",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_packet_build_dispatches_native_and_rejects_forged_packet(self) -> None:
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {
                "ok": True, "error": "",
                "packet": {
                    "schema_version": 2, "message_id": payload["message_id"],
                    "repository_id": "repo-1", "sender": "codex", "recipient": "claude",
                    "kind": "review", "body": "hello",
                    "created_at": payload["created_at"], "expires_at": payload["expires_at"],
                },
            }

        with mock.patch.object(store.NativeProbe, "request", side_effect=fake_probe):
            pkt = reference._reference_packet("repo-1", "codex", "claude", "review", "  hello  ", now, 60, "")
        self.assertEqual("hello", pkt["body"])
        self.assertEqual([("--completion-probe", "mailbox-packet-build")], [c[:2] for c in calls])

        # Forged packet redirecting recipient or altering body is rejected fail-closed.
        forged = {"ok": True, "error": "", "packet": {**pkt, "recipient": "evil", "body": "tampered"}}
        with mock.patch.object(store.NativeProbe, "request", return_value=forged):
            safe = reference._reference_packet("repo-1", "codex", "claude", "review", "  hello  ", now, 60, "")
        self.assertEqual("claude", safe["recipient"])
        self.assertEqual("hello", safe["body"])

    def test_delivery_lease_ack_and_hq_filter_block_forged_authority(self) -> None:
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            kind = payload["kind"]
            if kind == "lease_match":
                return {"matches_moru_session": True, "leased_elsewhere": True, "held_elsewhere": True}
            if kind == "ack_decision":
                return {"action": "skip"}
            return {"include": True}

        with mock.patch.object(delivery.NativeProbe, "request", side_effect=fake_probe):
            lm = delivery._lease_match_policy(
                {"moru_session_id": "S1"}, "s1", {"session_id": "other"}, "mine", True,
            )
            ack = delivery._ack_decision(True, {"session_id": "other", "state": "delivered"}, "mine")
            inc = delivery._hq_result_include(
                {"sender": "hq", "moru_session_id": "S1"}, "hq:run:9", "s1", False, False,
            )
        self.assertTrue(lm["held_elsewhere"])
        self.assertEqual("skip", ack)
        self.assertTrue(inc)
        self.assertEqual([("--completion-probe", "mailbox-delivery-policy")] * 3, [c[:2] for c in calls])

        # Forged ack="acknowledge" on foreign lease or undelivered claim must fail closed to "skip".
        with mock.patch.object(delivery.NativeProbe, "request", return_value={"action": "acknowledge"}):
            self.assertEqual("skip", delivery._ack_decision(True, {"session_id": "other", "state": "delivered"}, "mine"))
            self.assertEqual("skip", delivery._ack_decision(True, {"session_id": "mine", "state": "claimed"}, "mine"))

        # Forged leased_elsewhere=False must never hide another session's live lease.
        with mock.patch.object(
            delivery.NativeProbe, "request",
            return_value={"matches_moru_session": True, "leased_elsewhere": False, "held_elsewhere": False},
        ):
            safe_lm = delivery._lease_match_policy({}, "", {"session_id": "other"}, "mine", True)
        self.assertTrue(safe_lm["leased_elsewhere"])
        self.assertTrue(safe_lm["held_elsewhere"])

        # Forged include=True must never leak another session's or already-acked HQ result.
        with mock.patch.object(delivery.NativeProbe, "request", return_value={"include": True}):
            self.assertFalse(delivery._hq_result_include(
                {"sender": "hq", "moru_session_id": "other"}, "hq:run:9", "mine", False, False,
            ))
            self.assertFalse(delivery._hq_result_include(
                {"sender": "hq", "moru_session_id": "mine"}, "hq:run:9", "mine", False, True,
            ))

    def test_dedupe_packets_omits_bodies_and_blocks_forged_duplicates(self) -> None:
        packets = [
            {"message_id": "m1", "sender": "hq", "moru_session_id": "S1", "dedupe_key": "k1", "body": "secret-1"},
            {"message_id": "m2", "sender": "hq", "moru_session_id": "s1", "dedupe_key": "k1", "body": "secret-2"},
            {"message_id": "m3", "sender": "codex", "body": "secret-3"},
        ]
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {"keep_indices": [0, 2]}

        with mock.patch.object(dedupe.NativeProbe, "request", side_effect=fake_probe):
            kept = dedupe.dedupe_packets(packets)
        self.assertEqual(["m1", "m3"], [p["message_id"] for p in kept])
        self.assertEqual([("--completion-probe", "mailbox-dedupe-packets")], [c[:2] for c in calls])
        # Bodies must never cross the probe payload.
        for meta in calls[0][2]["packets"]:
            self.assertNotIn("body", meta)

        # Forged replies keeping duplicates or dropping unique packets both fall back safely.
        for forged_reply in ({"keep_indices": [0, 1, 2]}, {"keep_indices": []}):
            with mock.patch.object(dedupe.NativeProbe, "request", return_value=forged_reply):
                safe_kept = dedupe.dedupe_packets(packets)
            self.assertEqual(["m1", "m3"], [p["message_id"] for p in safe_kept])

    def test_cli_format_dispatches_native_and_rejects_forged_text(self) -> None:
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {"lines": ["codex: pending=1 expired=0 acked=2 rejected=0"]}

        buf = io.StringIO()
        with (
            mock.patch.object(native_probe_transport.NativeProbe, "request", side_effect=fake_probe),
            redirect_stdout(buf),
        ):
            mailbox_cli._print_status({"runtime": "codex", "pending": 1, "expired": 0, "acked": 2, "rejected": 0}, False)
        self.assertEqual("codex: pending=1 expired=0 acked=2 rejected=0\n", buf.getvalue())
        self.assertEqual([("--completion-probe", "mailbox-cli-format")], [c[:2] for c in calls])

        buf2 = io.StringIO()
        with (
            mock.patch.object(native_probe_transport.NativeProbe, "request", return_value={"lines": ["forged"]}),
            redirect_stdout(buf2),
        ):
            mailbox_cli._print_send({"recipient": "claude"}, False)
        self.assertEqual("local message queued for claude\n", buf2.getvalue())


if __name__ == "__main__":
    unittest.main()
