"""Verify the one-shot manual gate path against a temporary ledger."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import agent_hook_gate_records as hooks


class ManualBatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        project = Path(temp.name)
        path = project / ".moru" / "preflight.json"
        path.parent.mkdir()
        self.args = SimpleNamespace(project=project, rules=ROOT, evidence=path, hook="gate-batch",
                                    gate_json=None, output=project / "result.json", repair_cycle=0)
        self.preflight = {"project": str(project), "rules": str(ROOT),
                          "route": {"command": "analysis", "gates": ["investigate", "report"]}}
        path.write_text(json.dumps(self.preflight), encoding="utf-8")
        self.report = dict(gate="report", status="FAIL", source="manual", evidence="incomplete", fields={})
        self.review = dict(self.report, gate="review hook", status="SUCCESS", source="review")

    def _invoke(self, records, reply, status=0):
        self.args.gate_record = [json.dumps(item) for item in records]
        if self.args.evidence.exists():
            hooks.reset_gate_evidence_ledger(self.args.evidence, self.preflight)
        with (patch.object(hooks, "NativeProbe") as transport, redirect_stdout(io.StringIO())):
            transport.request.side_effect = [reply, None]
            self.assertEqual(hooks.gate_batch_hook(self.args), status)
        calls = [call.args[2] for call in transport.request.call_args_list]
        self.assertEqual([row["kind"] for row in calls], ["prepare_batch"] + (
            ["progress_and_summary"] if not status else []))
        self.assertEqual(calls[0], {"kind": "prepare_batch", "raw_records": self.args.gate_record})
        if not status:
            self.assertNotIn("incomplete", str(calls[1]))
        return json.loads(self.args.output.read_text(encoding="utf-8"))

    def test_mixed_batch_binds_records_before_writing_without_resending_evidence(self):
        investigation = dict(self.report, gate="investigate", status="SUCCESS", evidence="Observed scoped result.")
        records = [[self.review, dict(investigation, status="ok")], self.report]
        prepared = {"kept": [investigation, self.report], "ignored_hook_owned_gates": 1}
        for reply in (
            prepared, None, {}, {"ok": True, "records": [self.report]}, {"ok": False, "error": "obsolete"},
            dict(prepared, kept=[self.review]), dict(prepared, ignored_hook_owned_gates=True),
            dict(prepared, kept=[investigation, dict(self.report, status="SUCCESS")]),
            dict(prepared, kept=[investigation]), dict(prepared, kept=[], ignored_hook_owned_gates=3),
        ):
            with self.subTest(reply=reply):
                result = self._invoke(records, reply)
                self.assertEqual([(row["gate"], row["status"]) for row in result["gate_evidence"]],
                                 [("investigate", "SUCCESS"), ("report", "FAIL")])
                self.assertEqual(self.args.ignored_hook_owned_gates, 1)

    def test_native_errors_cannot_drop_valid_failures_or_mask_invalid_input(self):
        review = dict(self.review, gate="\x1creview hook\x1d")
        failure = dict(self.report, gate="\x1ereport", status="\x1cFAIL\x1f")
        for kind in ("value", "json"):
            reply = {"ok": False, "error_kind": kind, "error": "stale"}
            with self.subTest(kind=kind):
                result = self._invoke([[review, failure]], reply)
                self.assertEqual([("report", "FAIL")], [(row["gate"], row["status"])
                                                       for row in result["gate_evidence"]])
                self.assertEqual(self.args.ignored_hook_owned_gates, 1)
                result = self._invoke([dict(review, status="bad")], reply, 1)
                self.assertIn("invalid status", str(result["details"]))
                self.args.gate_record = ["["]
                with patch.object(hooks.NativeProbe, "request", return_value=reply) as request:
                    with self.assertRaises(json.JSONDecodeError):
                        hooks._gate_records_from_args(self.args)
                request.assert_called_once()

    def test_ignored_records_require_preflight_and_do_not_count_as_empty_input(self):
        reply = {"kept": [], "ignored_hook_owned_gates": 1}
        ignored = self._invoke([self.review], reply)
        self.assertEqual(ignored["gate_evidence"], [])
        self.assertIn("review hook record ignored", str(ignored["details"]))
        for records, message in (([[]], "gate-batch requires"),
                                 ([dict(self.review, status="bad")], "invalid status")):
            self.assertIn(message, str(self._invoke(records, reply, 1)["details"]))
        self.args.evidence.unlink()
        result = self._invoke([self.review], reply, 1)
        self.assertIn("preflight.json", str(result["details"]))

    def test_direct_filter_rejects_forged_review_and_keeps_only_exact_results(self):
        valid = {"kept": [dict(self.report)], "ignored_hook_owned_gates": 1}
        for reply in (valid, dict(valid, ignored_hook_owned_gates=True), dict(valid, kept=[self.review])):
            with patch.object(hooks.NativeProbe, "request", return_value=reply):
                kept, ignored = hooks._filter_hook_owned_records([self.review, self.report])
            self.assertEqual((kept, ignored), ([self.report], 1))
            self.assertEqual(kept is valid["kept"], reply is valid)
