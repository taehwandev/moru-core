from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from agent_gate_evidence import read_gate_evidence_ledger, reset_gate_evidence_ledger
from agent_hook_gate_records import _gate_progress, _normalize_gate_record, gate_batch_hook, gate_hook, preflight_evidence_path
from agent_run_registry import register_run

# The join advice belongs to the array rejection alone. Asserting its absence
# elsewhere is what keeps it from drifting back onto every wrong-typed field.
ARRAY_HINT = 'pass "a.md, b.md" rather than ["a.md", "b.md"]'


class GateValidationRoutingTests(unittest.TestCase):
    def test_environment_isolation(self):
        from support.native_probe_transport import _process_environment
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE_KEY": "fixture"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", "hook-gate-validation"),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})

    def test_ordered_dispatch_and_fallback(self):
        import agent_hook_gate_records as hooks
        records = [{"gate": " documentation ", "fields": {"target": "private"}},
                   {"gate": "roles", "status": "FAIL"}, {"gate": "roles"},
                   {"gate": "tests", "evidence": "private"}]
        expected = ["documentation", "skip", "delegation", "standard"]
        for reply in ({"routes": expected}, None, {"routes": expected[:-1]},
                      {"routes": expected[::-1]}, {"routes": ["skip"] * 4}, {"routes": [False] * 4}):
            with (self.subTest(reply=reply), patch.object(hooks.NativeProbe, "available", return_value=True),
                  patch.object(hooks.NativeProbe, "request", return_value=reply) as req):
                self.assertEqual(hooks._validation_routes(records), expected)
                req.assert_called_once_with("--completion-probe", "hook-gate-validation", {"rows": [
                    {"gate": "documentation", "status": "SUCCESS"}, {"gate": "roles", "status": "FAIL"},
                    {"gate": "roles", "status": "SUCCESS"}, {"gate": "tests", "status": "SUCCESS"},
                ]})

    def test_local_routes_and_single_record(self):
        import agent_hook_gate_records as hooks
        rows = [{"gate": gate} for gate in ("agent briefs", "write scopes", "integration review",
                                            "multi-agent split decision")]
        with patch.object(hooks.NativeProbe, "request") as req:
            with patch.object(hooks.NativeProbe, "available", return_value=False):
                self.assertEqual(hooks._validation_routes(rows), ["delegation"] * 4)
            self.assertEqual(hooks._validation_routes(rows[:1]), ["delegation"])
            req.assert_not_called()


class GateRecordInvocationTests(unittest.TestCase):
    def test_status_aliases_never_turn_an_unknown_verdict_into_success(self):
        for status in ("pass", "passed", "ok"):
            self.assertEqual("SUCCESS", _normalize_gate_record({"gate": "tests", "status": status})["status"])
        self.assertEqual("FAIL", _normalize_gate_record({"gate": "tests", "status": "FAIL"})["status"])
        for bad in ("pending", False, ""):
            with self.assertRaisesRegex(ValueError, "invalid status"):
                _normalize_gate_record({"gate": "tests", "status": bad})

    def test_rejected_retrospective_stays_missing_until_a_valid_retry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            evidence = project / ".moru" / "preflight.json"
            evidence.parent.mkdir()
            preflight = {
                "project": str(project), "rules": str(ROOT),
                "route": {"command": "small-change", "gates": ["retrospective check"],
                          "required_docs": ["common/skills/agent-operating-skill/SKILL.md"]},
            }
            evidence.write_text(json.dumps(preflight), encoding="utf-8")
            reset_gate_evidence_ledger(evidence, preflight)
            args = SimpleNamespace(project=project, rules=ROOT, evidence=evidence,
                                   output=None, repair_cycle=0, gate_json=None, hook="gate-batch")
            fields = {"skills_checked": "bounded_local_change",
                      "outcome": "no_reusable_gap", "observation": "not_needed"}
            args.gate_record = [json.dumps({"gate": "retrospective check", "fields": fields})]
            before = read_gate_evidence_ledger(evidence)
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(1, gate_batch_hook(args))
            self.assertIn("unknown canonical skills", output.getvalue())
            self.assertEqual(before, read_gate_evidence_ledger(evidence))
            self.assertEqual({"remaining_gates": ["retrospective check"], "ledger_complete": False},
                             _gate_progress(args))

            fields["skills_checked"] = "agent_operating_skill"
            args.gate_record = [json.dumps({"gate": "retrospective check", "fields": fields})]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(0, gate_batch_hook(args))
            self.assertEqual({"remaining_gates": [], "ledger_complete": True}, _gate_progress(args))

            from agent_finish_retrospective_default import record_finish_retrospective
            args.hook = "finish"
            with self.assertRaises(ValueError):
                record_finish_retrospective(args, '{"outcome":"unobserved"}')
            fields.update(skills_checked="none", outcome="no_skill_used")
            record_finish_retrospective(args, json.dumps(fields))
            from agent_gate_evidence import gate_evidence_path_for_preflight
            ledger = read_gate_evidence_ledger(gate_evidence_path_for_preflight(evidence))
            self.assertEqual("no_skill_used", ledger["entries"][-1]["fields"]["outcome"])

    def test_batch_reports_remaining_gates_without_a_second_query(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            evidence = project / ".moru" / "preflight.json"
            evidence.parent.mkdir()
            preflight = {"project": str(project), "rules": str(ROOT),
                         "route": {"command": "analysis", "gates": ["investigate", "report"]}}
            evidence.write_text(json.dumps(preflight), encoding="utf-8")
            reset_gate_evidence_ledger(evidence, preflight)
            args = SimpleNamespace(project=project, rules=ROOT, evidence=evidence,
                                   output=project / "result.json", repair_cycle=0, gate_json=None, hook="gate-batch")
            for gate, remaining in (("investigate", "['report']"), ("report", "[]")):
                args.gate_record = [json.dumps({"gate": gate, "evidence": "Observed scoped result."})]
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(0, gate_batch_hook(args))
                self.assertIn(f"Remaining route gates: {remaining}", output.getvalue())
                self.assertIn("finish still validates", output.getvalue())
                result = json.loads(args.output.read_text())
                self.assertEqual("SUCCESS", result["status"])
                self.assertEqual(gate, result["gate_evidence"][0]["gate"])
                self.assertEqual(gate == "report", result["gate_progress"]["ledger_complete"])

    def test_progress_does_not_treat_failure_or_unreadable_state_as_complete(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "preflight.json"
            path.write_text(json.dumps({"route": {"gates": ["report"]}}), encoding="utf-8")
            args = SimpleNamespace(evidence=path)
            with patch("agent_hook_gate_records.merge_gate_evidence_from_ledger",
                       return_value=({}, {"warnings": [], "failed_gates": {"report": {}}})):
                self.assertEqual({"remaining_gates": ["report"], "ledger_complete": False},
                                 _gate_progress(args))
            path.write_text("broken JSON", encoding="utf-8")
            self.assertEqual({"remaining_gates": None, "ledger_complete": False}, _gate_progress(args))

    def test_missing_evidence_is_an_invocation_error_for_each_gate_hook(self) -> None:
        """A nonexistent explicit path is a caller mistake, not a repair checkpoint."""

        hooks = (("gate", gate_hook), ("gate-batch", gate_batch_hook))
        for hook_name, hook in hooks:
            with self.subTest(hook=hook_name), tempfile.TemporaryDirectory() as temp_dir:
                project = Path(temp_dir)
                evidence_path = project / "missing" / "preflight.json"
                output_path = project / f"{hook_name}-result.json"
                record = {
                    "gate": "risk review",
                    "evidence": "missing evidence path",
                    "source": "manual",
                    "status": "SUCCESS",
                }
                args = SimpleNamespace(
                    evidence=evidence_path,
                    project=project,
                    rules=ROOT,
                    hook=hook_name,
                    field=[],
                    gate_name="risk review",
                    gate_evidence="missing evidence path",
                    source="manual",
                    status="SUCCESS",
                    gate_record=[json.dumps(record)],
                    gate_json=None,
                    output=output_path,
                    repair_cycle=0,
                )
                stdout = io.StringIO()

                with redirect_stdout(stdout):
                    result = hook(args)

                payload = json.loads(output_path.read_text(encoding="utf-8"))

            self.assertEqual(1, result)
            self.assertIn("invocation request:", stdout.getvalue())
            self.assertNotIn("recovery request:", stdout.getvalue())
            self.assertEqual("fix_invocation_and_rerun", payload["policy"]["next_action"])

    def test_invocation_error_releases_repair_attempt_for_each_gate_hook(self) -> None:
        """Pre-write rejection must leave the single repair retry available."""

        hooks = (
            ("gate", gate_hook, "agent_hook_gate_records.record_hook_gate"),
            (
                "gate-batch",
                gate_batch_hook,
                "agent_hook_gate_records.record_hook_gate_batch",
            ),
        )
        for hook_name, hook, record_target in hooks:
            with self.subTest(hook=hook_name), tempfile.TemporaryDirectory() as temp_dir:
                project = Path(temp_dir)
                evidence_path = project / ".moru" / "preflight.json"
                rollback = Mock()
                record = {
                    "gate": "risk review",
                    "evidence": "invalid invocation",
                    "source": "manual",
                    "status": "SUCCESS",
                }
                args = SimpleNamespace(
                    evidence=evidence_path,
                    project=project,
                    rules=ROOT,
                    hook=hook_name,
                    field=[],
                    gate_name="risk review",
                    gate_evidence="invalid invocation",
                    source="manual",
                    status="SUCCESS",
                    gate_record=[json.dumps(record)],
                    gate_json=None,
                    output=None,
                    repair_cycle=1,
                    repair_invocation_rollback=rollback,
                )

                with (
                    patch(record_target, side_effect=ValueError("invalid record")),
                    redirect_stdout(io.StringIO()),
                ):
                    result = hook(args)

                self.assertEqual(1, result)
                rollback.assert_called_once_with()

    def test_foreign_owner_rejection_is_an_invocation_error_for_each_gate_hook(self) -> None:
        """A caller rejected before ledger mutation has no checkpoint to repair."""

        hooks = (("gate", gate_hook), ("gate-batch", gate_batch_hook))
        for hook_name, hook in hooks:
            with self.subTest(hook=hook_name), tempfile.TemporaryDirectory() as temp_dir:
                project = Path(temp_dir)
                evidence_path = project / ".moru" / "runs" / "probe" / "preflight.json"
                output_path = evidence_path.with_name(f"{hook_name}-result.json")
                evidence_path.parent.mkdir(parents=True)
                route = {"command": "review", "gates": ["risk review"]}
                owner = {"pid": 111, "start_token": "owner-a"}
                foreign_owner = {"pid": 222, "start_token": "owner-b"}

                with patch("agent_run_registry.process_owner", return_value=owner):
                    run = register_run(project, evidence_path, route, {})
                    preflight = {
                        "agent_run_id": run["run_id"],
                        "project": str(project),
                        "rules": str(ROOT),
                        "route": route,
                    }
                    evidence_path.write_text(json.dumps(preflight), encoding="utf-8")
                    reset_gate_evidence_ledger(evidence_path, preflight)

                record = {
                    "gate": "risk review",
                    "evidence": "foreign success",
                    "source": "manual",
                    "status": "SUCCESS",
                }
                args = SimpleNamespace(
                    evidence=evidence_path,
                    project=project,
                    rules=ROOT,
                    hook=hook_name,
                    field=[],
                    gate_name="risk review",
                    gate_evidence="foreign success",
                    source="manual",
                    status="SUCCESS",
                    gate_record=[json.dumps(record)],
                    gate_json=None,
                    output=output_path,
                    repair_cycle=0,
                )
                stdout = io.StringIO()
                with (
                    patch(
                        "agent_run_registry.process_owner",
                        return_value=foreign_owner,
                    ),
                    redirect_stdout(stdout),
                ):
                    result = hook(args)

                payload = json.loads(output_path.read_text(encoding="utf-8"))

            self.assertEqual(1, result)
            self.assertIn("invocation request:", stdout.getvalue())
            self.assertNotIn("recovery request:", stdout.getvalue())
            self.assertEqual(
                "fix_invocation_and_rerun",
                payload["policy"]["next_action"],
            )

    def test_permission_denial_is_an_invocation_error_for_each_gate_hook(self) -> None:
        """An environment denial before ledger mutation has no checkpoint to repair."""

        hooks = (
            ("gate", gate_hook, "agent_hook_gate_records.record_hook_gate"),
            (
                "gate-batch",
                gate_batch_hook,
                "agent_hook_gate_records.record_hook_gate_batch",
            ),
        )
        for hook_name, hook, record_target in hooks:
            with self.subTest(hook=hook_name), tempfile.TemporaryDirectory() as temp_dir:
                project = Path(temp_dir)
                evidence_path = project / ".moru" / "preflight.json"
                output_path = evidence_path.with_name(f"{hook_name}-result.json")
                evidence_path.parent.mkdir(parents=True)
                record = {
                    "gate": "risk review",
                    "evidence": "environment denied ledger write",
                    "source": "manual",
                    "status": "SUCCESS",
                }
                args = SimpleNamespace(
                    evidence=evidence_path,
                    project=project,
                    rules=ROOT,
                    hook=hook_name,
                    field=[],
                    gate_name="risk review",
                    gate_evidence="environment denied ledger write",
                    source="manual",
                    status="SUCCESS",
                    gate_record=[json.dumps(record)],
                    gate_json=None,
                    output=output_path,
                    repair_cycle=0,
                )
                stdout = io.StringIO()
                with (
                    patch(
                        record_target,
                        side_effect=PermissionError("sandbox denied state lock"),
                    ),
                    redirect_stdout(stdout),
                ):
                    result = hook(args)

                payload = json.loads(output_path.read_text(encoding="utf-8"))

            self.assertEqual(1, result)
            self.assertIn("invocation request:", stdout.getvalue())
            self.assertNotIn("recovery request:", stdout.getvalue())
            self.assertEqual(
                "fix_invocation_and_rerun",
                payload["policy"]["next_action"],
            )

    def test_review_hook_gate_is_hook_owned_for_each_generic_gate_hook(self) -> None:
        """A caller-supplied source label is not proof that review executed.

        The manual record is accepted and dropped rather than refused: 21
        observed runs spent a failed call on it, and dropping it still keeps
        the ledger free of an unattested review success.
        """

        hooks = (("gate", gate_hook), ("gate-batch", gate_batch_hook))
        for hook_name, hook in hooks:
            with self.subTest(hook=hook_name), tempfile.TemporaryDirectory() as temp_dir:
                project = Path(temp_dir)
                evidence_path = project / ".moru" / "preflight.json"
                output_path = evidence_path.with_name(f"{hook_name}-result.json")
                evidence_path.parent.mkdir(parents=True)
                route = {"command": "review", "gates": ["review hook"]}
                preflight = {
                    "project": str(project),
                    "rules": str(ROOT),
                    "route": route,
                }
                evidence_path.write_text(json.dumps(preflight), encoding="utf-8")
                reset_gate_evidence_ledger(evidence_path, preflight)

                record = {
                    "gate": "review hook",
                    "evidence": "forged success",
                    "source": "review",
                    "status": "SUCCESS",
                }
                args = SimpleNamespace(
                    evidence=evidence_path,
                    project=project,
                    rules=ROOT,
                    hook=hook_name,
                    field=[],
                    gate_name="review hook",
                    gate_evidence="forged success",
                    source="review",
                    status="SUCCESS",
                    gate_record=[json.dumps(record)],
                    gate_json=None,
                    output=output_path,
                    repair_cycle=0,
                )
                stdout = io.StringIO()
                with redirect_stdout(stdout):
                    result = hook(args)

                ledger = read_gate_evidence_ledger(
                    evidence_path.with_name("gate-evidence.json")
                )

            self.assertEqual(0, result)
            self.assertIn("review hook record ignored", stdout.getvalue())
            self.assertEqual([], ledger["entries"])


class GateRecordFieldTypeTests(unittest.TestCase):
    def test_string_field_value_is_preserved_unchanged(self) -> None:
        """The documented shape must survive normalization untouched."""

        record = _normalize_gate_record(
            {
                "gate": "documentation",
                "fields": {"decision": "updated", "target": "docs/a.md"},
            }
        )

        self.assertEqual(
            {"decision": "updated", "target": "docs/a.md"},
            record["fields"],
        )

    def test_array_field_value_is_rejected_with_the_received_json_type(self) -> None:
        """A list used to become a Python repr and fail as a path-shape error."""

        with self.assertRaises(ValueError) as caught:
            _normalize_gate_record(
                {
                    "gate": "documentation",
                    "fields": {"decision": "updated", "target": ["docs/a.md"]},
                }
            )

        message = str(caught.exception)
        self.assertIn("gate record for documentation", message)
        self.assertIn("non-string field target", message)
        self.assertIn("received JSON array", message)
        self.assertIn(ARRAY_HINT, message)

    def test_boolean_field_value_is_rejected_instead_of_becoming_true(self) -> None:
        """`str(True)` produced "True", which no lowercase enum compare matches."""

        with self.assertRaises(ValueError) as caught:
            _normalize_gate_record(
                {"gate": "risk review", "fields": {"resolved": True}}
            )

        message = str(caught.exception)
        self.assertIn("gate record for risk review", message)
        self.assertIn("non-string field resolved", message)
        self.assertIn("received JSON boolean", message)
        self.assertNotIn("True", message)
        self.assertNotIn(ARRAY_HINT, message)

    def test_number_field_value_is_rejected_as_a_json_number(self) -> None:
        """One documented shape beats a second, silently stringified one."""

        with self.assertRaises(ValueError) as caught:
            _normalize_gate_record({"gate": "source docs", "fields": {"count": 2}})

        message = str(caught.exception)
        self.assertIn("received JSON number", message)
        self.assertNotIn(ARRAY_HINT, message)

    def test_object_field_value_is_rejected_as_a_json_object(self) -> None:
        """A nested object is the same wrong-type mistake as an array."""

        with self.assertRaises(ValueError) as caught:
            _normalize_gate_record(
                {"gate": "source docs", "fields": {"manifest": {"a": "b"}}}
            )

        message = str(caught.exception)
        self.assertIn("received JSON object", message)
        self.assertNotIn(ARRAY_HINT, message)

    def test_null_field_value_is_dropped_rather_than_stored_as_none(self) -> None:
        """Null must read as absent, the way canonical_gate_fields treats it."""

        record = _normalize_gate_record(
            {
                "gate": "documentation",
                "fields": {"decision": "updated", "target": None},
            }
        )

        self.assertEqual({"decision": "updated"}, record["fields"])

    def test_gate_json_file_path_rejects_a_non_string_field_value(self) -> None:
        """The file input must not bypass the validation --gate-record gets."""

        with tempfile.TemporaryDirectory() as temp_dir:
            project = Path(temp_dir)
            evidence_path = project / ".moru" / "preflight.json"
            evidence_path.parent.mkdir(parents=True)
            gate_json = project / "records.json"
            gate_json.write_text(
                json.dumps(
                    [
                        {
                            "gate": "documentation",
                            "status": "SUCCESS",
                            "source": "manual",
                            "fields": {
                                "decision": "updated",
                                "target": ["docs/a.md"],
                                "reason": "updated the routed required doc",
                            },
                        }
                    ]
                ),
                encoding="utf-8",
            )
            args = SimpleNamespace(
                evidence=evidence_path,
                project=project,
                rules=ROOT,
                hook="gate-batch",
                field=[],
                gate_record=[],
                gate_json=gate_json,
                output=None,
                repair_cycle=0,
            )
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                result = gate_batch_hook(args)

        self.assertEqual(1, result)
        self.assertIn("received JSON array", stdout.getvalue())
        self.assertNotIn("route-relative path", stdout.getvalue())


class HookGateRecordsNativeCallersTest(unittest.TestCase):
    def test_progress_uses_one_bound_read_and_sends_only_presence_bits(self) -> None:
        import agent_hook_gate_records as hooks

        gates = ["tests", "report", "tests"]
        path = Mock()
        path.read_text.return_value = json.dumps({"route": {"gates": gates}})
        merged = ({"report": "private evidence", "unrelated": "other"}, {"warnings": []})
        details = ["1 gate evidence entries recorded", "recorded gate: report"]
        progress = {"remaining_gates": ["tests", "tests"], "ledger_complete": False}
        valid = {**progress, "details": details}
        for reply in (valid, None, dict(valid, remaining_gates=["tests"]),
                      dict(valid, ledger_complete=0), dict(valid, details=[None]),
                      dict(valid, remaining_gates=[], ledger_complete=True)):
            path.reset_mock()
            with (patch.object(hooks, "preflight_evidence_path", return_value=path),
                  patch.object(hooks, "merge_gate_evidence_from_ledger", return_value=merged) as merge,
                  patch.object(hooks.NativeProbe, "request", return_value=reply) as probe):
                got, summary = hooks._hook_progress_and_summary(SimpleNamespace(), "gate-batch", ["report"], 0)
            self.assertEqual((got, summary), (progress, details))
            self.assertEqual(summary is details, reply is valid)
            path.read_text.assert_called_once_with(encoding="utf-8")
            merge.assert_called_once_with(route={"gates": gates}, evidence_path=path)
            probe.assert_called_once_with("--completion-probe", "hook-gate-records", {
                "kind": "progress_and_summary", "hook": "gate-batch", "gates": gates,
                "evidence": {"report": True, "tests": False}, "has_warnings": False,
                "entry_gates": ["report"], "ignored_hook_owned_gates": 0,
            })

    def test_progress_does_not_retry_stale_or_unreadable_ledger_as_complete(self) -> None:
        import agent_hook_gate_records as hooks

        path = Mock()
        path.read_text.return_value = json.dumps({"route": {"gates": ["tests"]}})
        stale = {"details": ["stale"], "remaining_gates": [], "ledger_complete": True}
        for result in (({"tests": "old"}, {"warnings": ["stale"]}), OSError("unavailable")):
            path.reset_mock()
            with (patch.object(hooks, "preflight_evidence_path", return_value=path),
                  patch.object(hooks, "merge_gate_evidence_from_ledger", side_effect=[result]) as merge,
                  patch.object(hooks.NativeProbe, "request", return_value=stale) as probe):
                got, summary = hooks._hook_progress_and_summary(SimpleNamespace(), "gate", ["tests"], 0)
            self.assertEqual(got, {"remaining_gates": None, "ledger_complete": False})
            self.assertEqual(summary, ["gate evidence recorded: tests"])
            path.read_text.assert_called_once_with(encoding="utf-8")
            merge.assert_called_once()
            if isinstance(result, OSError):
                probe.assert_not_called()
            else:
                self.assertTrue(probe.call_args.args[2]["has_warnings"])

    def test_transport_isolates_hook_gate_records_probe(self) -> None:
        from support.native_probe_transport import _process_environment

        with patch.dict("os.environ", {"HOME": "/tmp", "OPENROUTER_API_KEY": "secret"}, clear=True):
            env = _process_environment("--completion-probe", "hook-gate-records")
        self.assertIsNotNone(env)
        self.assertNotIn("OPENROUTER_API_KEY", env or {})

    def test_normalize_and_filter_and_batch_parse_use_native_and_fall_back(self) -> None:
        from agent_hook_gate_records import _filter_hook_owned_records, _native_prepare_gate_records_batch
        from support.native_probe_transport import NativeProbe

        native_record = {
            "gate": "tests", "status": "SUCCESS", "source": "manual", "evidence": "", "fields": {"check": "pytest"},
        }
        with patch.object(NativeProbe, "request", return_value={"ok": True, "record": native_record}) as probe:
            self.assertEqual(native_record, _normalize_gate_record({"gate": "tests"}))
            self.assertEqual("hook-gate-records", probe.call_args.args[1])
            self.assertEqual("normalize_one", probe.call_args.args[2]["kind"])

        with patch.object(NativeProbe, "request", return_value={"ok": False, "error": "native invalid status"}):
            with self.assertRaisesRegex(ValueError, "native invalid status"):
                _normalize_gate_record({"gate": "tests", "status": "bad"})

        prepared = {"kept": [native_record], "ignored_hook_owned_gates": 0}
        with patch.object(NativeProbe, "request", return_value=prepared) as probe:
            self.assertIs(prepared, _native_prepare_gate_records_batch(['{"gate":"tests"}']))
            self.assertEqual("prepare_batch", probe.call_args.args[2]["kind"])

        with patch.object(NativeProbe, "request", return_value={"ok": False, "error_kind": "value", "error": "bad json"}):
            self.assertEqual({}, _native_prepare_gate_records_batch(["{}"]))

        with patch.object(NativeProbe, "request", return_value={"kept": [native_record], "ignored_hook_owned_gates": 1}) as probe:
            self.assertEqual(([native_record], 1), _filter_hook_owned_records([native_record, {"gate": "review hook"}]))
            self.assertEqual("filter_hook_owned", probe.call_args.args[2]["kind"])

        # Malformed replies fall back cleanly to Python behavior.
        for malformed in (None, {}, {"ok": True, "record": "bad"}, {"kept": "bad", "ignored_hook_owned_gates": 0}):
            with patch.object(NativeProbe, "request", return_value=malformed):
                self.assertEqual("SUCCESS", _normalize_gate_record({"gate": "tests", "status": "pass"})["status"])
                kept, ignored = _filter_hook_owned_records([{"gate": "tests"}, {"gate": "review hook"}])
                self.assertEqual(1, len(kept))
                self.assertEqual(1, ignored)


if __name__ == "__main__":
    unittest.main()
