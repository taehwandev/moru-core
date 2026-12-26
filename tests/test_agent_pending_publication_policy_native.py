#!/usr/bin/env python3
"""Focused tests for PendingPublicationPolicy native dispatch, parity, negative controls, and fallback."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_pending_publication as pending
from support import native_probe_transport
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


class PendingPublicationPolicyNativeTests(unittest.TestCase):
    def test_operations_are_registered_as_isolated_completion_probes(self) -> None:
        for op in (
            "pending-publication-notice",
            "pending-publication-owed",
            "pending-publication-cli-validate",
            "pending-publication-admission-policy",
            "pending-publication-external-block",
            "pending-publication-closeout-policy",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_owed_preserves_receipt_order_and_deduplicates_missing_declarations(self):
        op = "pending-publication-owed"
        with patch.dict(os.environ, {"HOME": str(ROOT), "CODEX_THREAD_ID": "private"}, clear=True):
            env = native_probe_transport._process_environment("--completion-probe", op)
            self.assertEqual(set(env), {"HOME", "MORU_HOME"})
        a, b, c = "publication.push/origin/private", "publication.commit", "publication.push"
        items = [{"checkpoint": a, "state": "pending"}, {"checkpoint": b, "state": "observed"}]
        record = {"items": [*items, items[0]]}
        with (
            patch.object(pending, "_load_python", return_value=(record, "")),
            patch.object(NativeProbe, "available", return_value=True) as available,
            patch.object(NativeProbe, "request") as probe,
        ):
            for reply in ({"owed": [0, 0, 2]}, None, [], {"owed": []}, {"owed": [1]},
                          {"owed": [2, 0, 0]}, {"owed": [999]}, {"owed": [], "extra": True}):
                probe.return_value = reply
                self.assertEqual(pending._outstanding_python(ROOT, [b, c, a, c]), [a, a, c])
                probe.assert_called_with("--completion-probe", op, {
                    "items": [[0, True], [1, False], [0, True]], "declared": [1, 2, 0, 2],
                })
            probe.reset_mock()
            self.assertEqual(pending._outstanding_python(ROOT, [c] * 513), [a, a, c])
            available.return_value = False
            self.assertEqual(pending._outstanding_python(ROOT, [b, c]), [a, a, c])
            probe.assert_not_called()

    def test_notice_isolates_environment_and_sends_only_canonical_kinds(self):
        reply = {"local": False, "external_hint": True}
        with patch.dict(os.environ, {"HOME": str(ROOT), "CODEX_THREAD_ID": "private", "OTHER": "drop"}, clear=True):
            env = native_probe_transport._process_environment("--completion-probe", "pending-publication-notice")
            self.assertEqual(set(env), {"HOME", "MORU_HOME"})
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value=reply) as probe:
            owed = ["publication.push/origin/private", "publication.pull-request/main"]
            self.assertIs(pending._checkout_notice(owed, codex=True, v2=False), reply)
            probe.assert_called_once_with("--completion-probe", "pending-publication-notice", {
                "codex": True, "v2": False, "kinds": ["publication.push", "publication.pull-request"],
            })

    def test_notice_absence_decline_and_forgery_preserve_debt_classification(self):
        local = ["publication.commit", "publication.integrate/main"]
        external = ["publication.push"]
        for owed, codex, v2, flags in (
            (local, False, True, (True, False)), (local, True, False, (False, False)),
            (external, True, True, (False, True)), (external, False, True, (False, False)),
            (local + external, True, True, (False, False)), ([], True, True, (False, False)),
            (["publication.push/invalid"], True, True, (False, False)),
        ):
            expected = dict(local=flags[0], external_hint=flags[1])
            with self.subTest(owed=owed, codex=codex, v2=v2), \
                    patch.object(NativeProbe, "available", return_value=False) as available, \
                    patch.object(NativeProbe, "request") as probe:
                self.assertEqual(pending._checkout_notice(owed, codex=codex, v2=v2), expected)
                probe.assert_not_called()
                available.return_value = True
                for bad in (None, {}, dict(expected, approved=True), dict(expected, local=int(flags[0])),
                            dict(local=True, external_hint=True), dict(expected, external_hint=not flags[1])):
                    probe.return_value = bad
                    actual = pending._checkout_notice(owed, codex=codex, v2=v2)
                    self.assertEqual(actual, expected)
                    self.assertIs(actual["local"], flags[0])
                    self.assertIsNot(actual, bad)

    def test_notice_preserves_multiple_run_reasons_and_order(self):
        evidence = [ROOT / name / "preflight.json" for name in ("first", "second")]
        with (
            patch("agent_runtime_session.completed_session_evidence", return_value=evidence),
            patch.object(pending, "_load", return_value=({"schema_version": 2, "items": []}, "")),
            patch.object(pending, "pending_reason", return_value="Still owed."),
            patch.object(pending, "outstanding", side_effect=[["publication.commit"], ["publication.push"]]),
            patch.object(pending, "_external_block_recorded", return_value=False),
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"local": False, "external_hint": False}),
        ):
            text = pending._pending_checkout_reason(ROOT, {"runtime": "codex"})
        first, second = text.splitlines()
        self.assertIn("Local delivery is still pending (publication.commit)", first)
        self.assertIn("Run first", first)
        self.assertIn("NOT PUBLISHED", second)
        self.assertIn("Run second", second)

    def test_cli_validate_dispatches_native_and_rejects_forged_approval(self) -> None:
        valid_run = "0123456789abcdef0123456789abcdef"
        reply = {"valid": True, "error": ""}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=reply) as probe,
        ):
            res = pending._validate_cli_policy("settle", valid_run, None, None, None)
            self.assertIs(reply, res)
            probe.assert_called_once_with("--completion-probe", "pending-publication-cli-validate", {
                "action": "settle", "has_run": True, "run": valid_run,
                "has_project": False, "has_evidence": False, "has_keep_reason": False,
            })

        # Negative control: forged {"valid": True} for uppercase run id or --keep-reason on settle fails closed.
        for args, expected_err in (
            (("settle", valid_run.upper(), None, None, None), "--run requires settle in the original checkout"),
            (("settle", None, Path("/p"), Path("/e"), "keep"), "--keep-reason requires closeout"),
            (("status", None, None, Path("/e"), None), "--project and --evidence are required without --run"),
        ):
            for forged in (None, {"valid": True, "error": ""}, {"valid": 0, "error": expected_err}):
                with (
                    patch.object(NativeProbe, "available", return_value=True),
                    patch.object(NativeProbe, "request", return_value=forged),
                ):
                    out = pending._validate_cli_policy(*args)
                    self.assertEqual({"valid": False, "error": expected_err}, out)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"valid": True, "error": ""}),
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as ctx,
        ):
            pending.main(["settle", "--project", "/tmp/p", "--evidence", "/tmp/e", "--keep-reason", "bad"])
        self.assertEqual(2, ctx.exception.code)

    def test_external_block_and_marker_dispatch_native_and_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run_dir = root / ".moru" / "runs" / "0123456789abcdef0123456789abcdef"
            run_dir.mkdir(parents=True)
            evidence = run_dir / "preflight.json"
            evidence.write_text(json.dumps({
                "route": {"command": "commit", "request_classification": {"intent_envelope": {
                    "authority": "envelope", "schema_valid": True, "failures": [],
                    "effective_effect": "external_write",
                }}}
            }), encoding="utf-8")
            receipt = evidence.with_name("pending-publication.json")
            receipt.write_text(json.dumps({
                "schema_version": 1, "run_id": run_dir.name,
                "evidence_sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
                "base_head": "a" * 40, "source_branch": "feat/x",
                "items": [{"checkpoint": "publication.push", "state": "pending", "observation": ""}],
            }), encoding="utf-8")

            # Forged {"allowed": True} on oversized reason fails closed without writing marker.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={
                    "allowed": True, "normalized_reason": "x" * 301, "error": "",
                }) as probe,
                patch("agent_runtime_session.completed_session_evidence", return_value=[evidence]),
            ):
                err = pending.record_external_block(root, evidence, {"runtime": "codex"}, "x" * 301)
            self.assertIn("300 characters", err)
            self.assertFalse(evidence.with_name("publication-blocked.json").exists())
            self.assertIn("pending-publication-external-block", [c.args[1] for c in probe.call_args_list])

            # Valid native reply writes normalized marker and marker check dispatches check_marker.
            def allow_block(_proto, op, _payload):
                if op == "pending-publication-external-block":
                    return {"allowed": True, "normalized_reason": "remote 403", "error": ""}
                return None

            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", side_effect=allow_block),
                patch("agent_runtime_session.completed_session_evidence", return_value=[evidence]),
            ):
                self.assertEqual("", pending.record_external_block(root, evidence, {"runtime": "codex"}, "  remote\t403  "))
            marker = json.loads(evidence.with_name("publication-blocked.json").read_text(encoding="utf-8"))
            self.assertEqual("remote 403", marker["reason"])

            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"valid": True}) as probe,
            ):
                self.assertTrue(pending._external_block_recorded(evidence, ["publication.push"]))
                probe.assert_called_once()
                self.assertEqual("pending-publication-external-block", probe.call_args.args[1])

            # Forged {"valid": True} when owed includes commit fails closed.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"valid": True}),
            ):
                self.assertFalse(pending._external_block_recorded(evidence, ["publication.commit"]))

    def test_closeout_and_admission_policies_dispatch_native_and_reject_forged_replies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run_dir = root / ".moru" / "runs" / "0123456789abcdef0123456789abcdef"
            run_dir.mkdir(parents=True)
            evidence = run_dir / "preflight.json"
            evidence.write_text(json.dumps({
                "route": {"command": "commit", "request_classification": {"intent_envelope": {
                    "authority": "envelope", "schema_valid": True, "failures": [],
                    "effective_effect": "external_write",
                }}}
            }), encoding="utf-8")
            receipt = evidence.with_name("pending-publication.json")
            receipt.write_text(json.dumps({
                "schema_version": 1, "run_id": run_dir.name,
                "evidence_sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
                "base_head": "a" * 40, "source_branch": "feat/x",
                "items": [{"checkpoint": "publication.push", "state": "observed", "observation": "ok"}],
                "default_push_retirement": {
                    "root": str(root), "remote": "origin", "ref": "refs/heads/main",
                    "url_digest": "d", "previous_tip": "b" * 40, "source_tip": "a" * 40,
                    "published_tip": "a" * 40, "method": "ff",
                },
            }), encoding="utf-8")

            # Forged {"action": "noop"} when keep_reason is blank fails closed.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", side_effect=lambda _p, op, _pl: (
                    {"action": "noop", "message": "", "normalized_reason": None, "tracking_ref": None}
                    if op == "pending-publication-closeout-policy" else None
                )),
                patch.object(pending, "retirement_debt", return_value="debt"),
                patch.object(pending, "primary_checkout", return_value=root),
            ):
                err = pending._closeout(root, evidence, "   ")
            self.assertIn("preservation reason", err)

            # Valid keep_reason stores normalized text via closeout policy.
            seen_ops: list[str] = []

            def track_closeout(_p, op, _pl):
                seen_ops.append(op)
                if op == "pending-publication-closeout-policy":
                    return {"action": "record_keep_reason", "message": "",
                            "normalized_reason": "keep branch", "tracking_ref": None}
                return None

            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", side_effect=track_closeout),
                patch.object(pending, "retirement_debt", return_value="debt"),
                patch.object(pending, "primary_checkout", return_value=root),
                patch.object(pending, "_store_observation", return_value="") as store,
            ):
                self.assertEqual("", pending._closeout(root, evidence, " keep\tbranch "))
            self.assertIn("pending-publication-closeout-policy", seen_ops)
            self.assertEqual("keep branch", store.call_args.args[1]["default_push_retirement"]["keep_reason"])

            # Forged {"allowed": True} on settle admission for external push under git_write fails closed.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={
                    "allowed": True, "error": "", "kind": "publication.push",
                }),
            ):
                adm = pending._admission_policy(
                    "settle",
                    {"checkpoint": "publication.push/origin/main", "admitted_effect": "git_write"},
                    {"allowed": False,
                     "error": "publication checkpoint is outside the run's admitted effect",
                     "kind": "publication.push"},
                )
            self.assertFalse(adm["allowed"])


if __name__ == "__main__":
    unittest.main()
