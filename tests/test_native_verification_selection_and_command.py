"""Focused native-caller contract tests for unittest selection, verification command, and hook receipt."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))


def _load_worktree_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sel_mod = _load_worktree_module("_wt_agent_unittest_selection", "scripts/agent_unittest_selection.py")
import agent_verification_command as cmd_mod
import agent_verification_hook as hook_mod
from support.native_probe_transport import NativeProbe


class NativeUnittestSelectionTests(unittest.TestCase):
    def test_encode_probes_native_and_propagates_encoded_error_or_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp).resolve()
            (directory / "pkg").mkdir()
            (directory / "pkg" / "test_ok.py").write_text("pass\n", encoding="utf-8")
            with patch.object(
                sel_mod,
                "_native_encode_probe",
                return_value={"encoded": '@selectors:["pkg.test_ok"]'},
            ) as probe:
                self.assertEqual(
                    '@selectors:["pkg.test_ok"]',
                    sel_mod.UnittestSelection.encode(directory, ["pkg.test_ok"]),
                )
                self.assertEqual(["pkg.test_ok"], probe.call_args.args[0]["names"])
                self.assertEqual(str(directory), probe.call_args.args[0]["directory"])
                names = ["pkg.test_ok.A.one", "pkg.test_ok.A.two", "pkg.test_ok.A.one"]
                for response in (names, names[1:], names[:1], ["other"], []):
                    probe.return_value = {"encoded": "@selectors:" + json.dumps(response, separators=(",", ":"))}
                    self.assertEqual('@selectors:["pkg.test_ok.A.one","pkg.test_ok.A.two"]',
                                     sel_mod.UnittestSelection.encode(directory, names))
                probe.return_value = {"encoded": '@selectors:["../escape"]'}
                with self.assertRaisesRegex(ValueError, "identifiers"):
                    sel_mod.UnittestSelection.encode(directory, ["../escape"])
                probe.return_value = {"error": "named test selectors require exact filesystem casing"}
                with self.assertRaisesRegex(ValueError, "exact filesystem casing"):
                    sel_mod.UnittestSelection.encode(directory, ["pkg.test_ok"])
                probe.return_value = None
                self.assertEqual(
                    '@selectors:["pkg.test_ok"]',
                    sel_mod.UnittestSelection.encode(directory, ["pkg.test_ok"]),
                )


class NativeVerificationCommandTests(unittest.TestCase):
    def test_pending_progress_binds_command_count_and_route_order(self):
        from agent_next_verification import _verify_advice

        args = ("tool path", ROOT, ROOT, ROOT / "preflight.json", ["a"] * 65)
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value=None) as probe:
            for remaining, expected in ((None, None), (["review", "other"], ["tests", "review", "tests"]),
                                        (["tests"], ["tests", "tests"])):
                pending = {"remaining": remaining, "route": ["tests", "review", "tests"], "count": 1}
                probe.return_value = None
                command, update = _verify_advice(*args, pending=pending)
                self.assertEqual(expected, update["remaining_gates"])
                self.assertEqual(64, command.count("--test-selector"))
                probe.return_value = {"command": command, "progress": update}
                self.assertIs(update, _verify_advice(*args, pending=pending)[1])
                for bad in (dict(update, ledger_complete=True), dict(update, pending_test_targets=True),
                            dict(update, remaining_gates=[])):
                    probe.return_value = {"command": command, "progress": bad}
                    self.assertIsNot(bad, _verify_advice(*args, pending=pending)[1])
                probe.return_value = {"command": "wrong"}
                self.assertEqual((command, update), _verify_advice(*args, pending=pending))

    def test_non_git_change_requires_eligible_root_and_current_timestamp(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "doc.md"
            target.write_text("body", encoding="utf-8")
            timestamp = "2099-01-01T00:00:00Z"
            preflight = {"project": str(root), "timestamp": timestamp}
            def changed():
                return cmd_mod.verification_target_is_changed(
                    root, target, preflight=preflight, target_relative="doc.md")
            with patch.object(cmd_mod, "run_verification_command", return_value={"returncode": 1}), \
                    patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request") as probe:
                self.assertFalse(changed())
                probe.assert_not_called()
                preflight["git_status"] = {"review_only": True}
                for reply in ({"changed": True}, {"changed": True, "timestamp": timestamp, "modified_ns": 0},
                              {"changed": True, "timestamp": "old", "modified_ns": target.stat().st_mtime_ns}):
                    probe.return_value = reply
                    self.assertFalse(changed())
                for stamp, expected in ((timestamp, False), ("1970-01-01T00:00:00Z", True),
                                        ("0001-01-01T00:00:00+01:00", False),
                                        ("9999-12-31T23:59:59-01:00", False)):
                    preflight["timestamp"] = stamp
                    probe.return_value = {"changed": not expected, "timestamp": stamp,
                                          "modified_ns": target.stat().st_mtime_ns}
                    self.assertEqual(expected, changed())
                    probe.return_value = None
                    self.assertEqual(expected, changed())
                preflight["timestamp"] = "2025-02-29T00:00:00Z"
                probe.return_value = None
                self.assertFalse(changed())

    def test_skill_bundle_new_target_and_target_changed_probe_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            expected_path = root / "new_skill" / "SKILL.md"
            native_found = {
                "found": True,
                "resolved": str(expected_path),
                "scope": "rules",
                "relative": "new_skill/SKILL.md",
                "root": str(root),
            }
            with patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value=native_found) as probe:
                resolved = cmd_mod.resolve_skill_bundle_target(root, root, "new_skill/SKILL.md")
                self.assertEqual((expected_path, "rules", "new_skill/SKILL.md", root), resolved)
                self.assertEqual("skill_bundle_new", probe.call_args.args[2]["mode"])
                probe.return_value = {"found": False}
                self.assertIsNone(cmd_mod.resolve_skill_bundle_target(root, root, "new_skill/SKILL.md"))
                probe.return_value = None
                self.assertEqual(
                    (expected_path, "rules", "new_skill/SKILL.md", root),
                    cmd_mod.resolve_skill_bundle_target(root, root, "new_skill/SKILL.md"),
                )

            doc = root / "doc.md"
            doc.write_text("body\n", encoding="utf-8")
            with patch.object(cmd_mod, "run_verification_command", return_value={"returncode": 0, "stdout": ""}), \
                    patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value={"changed": True}) as probe:
                self.assertFalse(cmd_mod.verification_target_is_changed(root, doc))
                preflight = {"execution_snapshot": {"required_docs": [
                    {"path": "doc.md"}, {"path": "doc.md", "sha256": "later"},
                ]}, "request": "not part of projection"}
                options = dict(preflight=preflight, target_relative="doc.md")
                self.assertFalse(cmd_mod.verification_target_is_changed(root, doc, **options))
                probe.assert_not_called()
                preflight["execution_snapshot"]["required_docs"][0]["sha256"] = "a" * 64
                for reply in (None, {"changed": False}, {"changed": False, "current_sha256": "b" * 64},
                              {"changed": True, "current_sha256": "b" * 64}):
                    probe.return_value = reply
                    self.assertTrue(cmd_mod.verification_target_is_changed(root, doc, **options))
                    payload = probe.call_args.args[2]
                    self.assertNotIn("request", payload["preflight"])
                    self.assertEqual([{"path": "doc.md", "sha256": "a" * 64}],
                                     payload["preflight"]["execution_snapshot"]["required_docs"])
                    self.assertEqual("verification-target-changed", probe.call_args.args[1])


class NativeVerificationHookReceiptTests(unittest.TestCase):
    def test_receipt_read_and_evaluate_execution_probe_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            receipt = Path(tmp) / "result.json"
            receipt.write_text(json.dumps({
                "tests_run": 1,
                "successful": True,
                "passed_ids": ["t.Case.test_a"],
                "failed_ids": [],
                "ids_complete": True,
                "passed_selectors": ["t.Case.test_a"],
                "failed_selectors": [],
                "passed_count": 1,
                "skip_events": 0,
            }), encoding="utf-8")
            observed: dict = {}
            native_reply = {
                "valid": True,
                "count": 1,
                "passed": True,
                "observed": {
                    "passed_ids": ["t.Case.test_a"],
                    "failed_ids": [],
                    "passed_selectors": ["t.Case.test_a"],
                    "failed_selectors": [],
                    "ids_complete": True,
                    "passed_count": 1,
                    "skip_events": 0,
                },
            }
            with patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value=native_reply) as probe:
                self.assertEqual(
                    (1, True),
                    hook_mod._native_read_receipt(receipt, '@selectors:["t.Case.test_a"]', observed),
                )
                self.assertEqual("receipt_read", probe.call_args.args[2]["mode"])
                self.assertEqual(1, observed["passed_count"])
                for bad in (dict(native_reply, count=2), dict(native_reply, passed=False),
                            dict(native_reply, observed=dict(native_reply["observed"], passed_count=True)),
                            dict(native_reply, observed=dict(native_reply["observed"], passed_ids=["other"]))):
                    probe.return_value = bad
                    untouched = {}
                    self.assertIsNone(hook_mod._native_read_receipt(receipt, '@selectors:["t.Case.test_a"]', untouched))
                    self.assertEqual({}, untouched)
                probe.return_value = native_reply
                self.assertIsNone(hook_mod._native_read_receipt(receipt, "test_*.py", {}))
                alias = receipt.with_name("alias")
                alias.symlink_to(receipt)
                self.assertEqual((0, False), hook_mod._native_read_receipt(alias, "test_*.py", {}))
                if hasattr(os, "mkfifo"):
                    fifo = receipt.with_name("fifo")
                    os.mkfifo(fifo)
                    with patch.object(hook_mod.os, "open", side_effect=AssertionError("FIFO open")):
                        self.assertEqual((0, False), hook_mod._native_read_receipt(fifo, "test_*.py", {}))
                probe.return_value = {"valid": False, "count": 0, "passed": False}
                self.assertEqual((0, False), hook_mod._native_read_receipt(receipt, "test_*.py", observed))

            binding = {"schema_version": 1, "id": "current", "snapshot": {"project": "local"}}
            evaluate = hook_mod._evaluate_execution_verdict
            with patch.object(NativeProbe, "available", return_value=False):
                expected = evaluate(binding, 0, 1, True, True, 0.1, observed)
            execution = json.loads(expected[2])
            verdict = dict(success=True, result=expected[1], execution_json=json.dumps(execution, sort_keys=True),
                           failure_signature_input=expected[3], fields=expected[4])
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value=verdict
            ) as probe:
                out = evaluate(binding, 0, 1, True, True, 0.1, observed)
                self.assertEqual(verdict["execution_json"], out[2])
                self.assertIs(verdict["fields"], out[4])
                self.assertTrue(probe.call_args.args[2]["include_fields"])
                for changed in ({"id": "foreign"}, {"tests_run": True}, {"snapshot": {}}, {"passed_ids": []}):
                    probe.return_value = dict(verdict, execution_json=json.dumps(dict(execution, **changed)))
                    self.assertEqual(expected, evaluate(binding, 0, 1, True, True, 0.1, observed))
                for invalid in (None, dict(verdict, fields={}), dict(verdict, execution_json="{"),
                                {k: v for k, v in verdict.items() if k != "fields"}):
                    probe.return_value = invalid
                    self.assertEqual(expected, evaluate(binding, 0, 1, True, True, 0.1, observed))
                probe.return_value = verdict
                for args in ((1, 1, True, True), (0, 0, True, True), (0, 1, False, True), (0, 1, True, False)):
                    out = evaluate(binding, *args, 0.1, observed)
                    self.assertFalse(out[0])
                    self.assertEqual({}, out[4])


if __name__ == "__main__":
    unittest.main()
