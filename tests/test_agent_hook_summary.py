from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from agent_route_state import request_fingerprint


def _load_agent_hook():
    spec = importlib.util.spec_from_file_location(
        "agent_hook_summary_test",
        ROOT / "scripts" / "agent-hook.py",
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load agent-hook.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


agent_hook = _load_agent_hook()


class ReusedGateFieldProbeTests(unittest.TestCase):
    gates = ["tests", "act", "retrospective check", "tests"]

    def test_compact_order_duplicates_and_isolation(self):
        from support.native_probe_transport import _process_environment

        summary = ("tests: check, result; retrospective check: skills_checked, outcome, observation; "
                   "tests: check, result; compact_v1 requires learning_decision")
        route = {"retrospective_contract": "compact_v1", "request": "private"}
        with patch.object(agent_hook.NativeProbe, "available", return_value=True), patch.object(
            agent_hook.NativeProbe, "request", return_value={"summary": summary, "tests": True}
        ) as probe:
            lines = agent_hook._structured_gate_field_lines(self.gates, route, reused=True)
        self.assertEqual([f"Gate fields (reused; gate-batch --template for full shape): {summary}",
                          agent_hook._TEST_EXAMPLE], lines)
        protocol, op, payload = probe.call_args.args
        self.assertEqual(("--completion-probe", "hook-gate-field-summary"), (protocol, op))
        self.assertEqual(["tests", "retrospective check", "tests"], [g for g, _ in payload["required"]])
        self.assertEqual("compact_v1", payload["contract"])
        self.assertNotIn("private", repr(payload))
        with patch.dict("os.environ", {"HOME": "/tmp", "OPENROUTER_API_KEY": "fixture"}, clear=True):
            env = _process_environment(protocol, op)
            self.assertEqual("/tmp", env["HOME"])
            self.assertNotIn("OPENROUTER_API_KEY", env)

    def test_missing_declined_or_forged_preserves_full_causal_contract(self):
        with patch.object(agent_hook.NativeProbe, "available", return_value=False), patch.object(
            agent_hook.NativeProbe, "request"
        ) as probe:
            expected = agent_hook._structured_gate_field_lines(self.gates, reused=True)
            probe.assert_not_called()
        self.assertTrue(expected[0].endswith("causal_v1 requires learning_decision, alignment_evidence, "
                                             "causal_assessment, memory_decision, memory_reason"))
        valid = {"summary": expected[0].split(": ", 1)[1], "tests": True}
        for reply in (None, [], {}, valid, dict(valid, tests=False), dict(valid, tests=1),
                      dict(valid, extra=True), dict(valid, summary="tests: check")):
            with self.subTest(reply=reply), patch.object(agent_hook.NativeProbe, "available", return_value=True), patch.object(
                agent_hook.NativeProbe, "request", return_value=reply
            ) as probe:
                self.assertEqual(expected, agent_hook._structured_gate_field_lines(self.gates, reused=True))
                probe.assert_called_once()

    def test_unknown_contract_and_empty_fields_skip_probe(self):
        with patch.object(agent_hook.NativeProbe, "available", return_value=True), patch.object(
            agent_hook.NativeProbe, "request"
        ) as probe:
            self.assertEqual([], agent_hook._structured_gate_field_lines(["act"], reused=True))
            lines = agent_hook._structured_gate_field_lines(
                ["retrospective check"], {"retrospective_contract": "future"}, reused=True)
            self.assertEqual(1, len(lines))
            self.assertIn("future requires learning_decision", lines[0])
            probe.assert_not_called()


class ReviewPrerequisiteProbeTests(unittest.TestCase):
    def test_plain_example_order_and_isolation(self):
        from support.native_probe_transport import _process_environment

        gates = ["request intake", "act", "act", "review hook", "tests", "review hook"]
        reply = {"prerequisites": ["act", "act"], "example": "act"}
        with patch.object(agent_hook.NativeProbe, "available", return_value=True), patch.object(
            agent_hook.NativeProbe, "request", return_value=reply
        ) as probe:
            lines = agent_hook._review_prerequisite_lines(gates)
        self.assertIn("['act', 'act']", lines[0])
        self.assertIn('"gate":"act"', lines[1])
        protocol, op, payload = probe.call_args.args
        self.assertEqual(("--completion-probe", "hook-review-prerequisites"), (protocol, op))
        self.assertEqual(gates, payload["gates"])
        self.assertEqual([False, False], payload["fielded"][1:3])
        self.assertTrue(payload["fielded"][4])
        with patch.dict("os.environ", {"HOME": "/tmp", "OPENROUTER_API_KEY": "fixture"}, clear=True):
            env = _process_environment(protocol, op)
            self.assertEqual("/tmp", env["HOME"])
            self.assertNotIn("OPENROUTER_API_KEY", env)

    def test_fielded_gate_rejects_forged_example_and_missing_evidence(self):
        gates = ["act", "tests", "review hook", "handoff"]
        with patch.object(agent_hook.NativeProbe, "available", return_value=False), patch.object(
            agent_hook.NativeProbe, "request"
        ) as probe:
            expected = agent_hook._review_prerequisite_lines(gates)
            probe.assert_not_called()
        self.assertEqual(1, len(expected))
        self.assertIn("['act', 'tests']", expected[0])
        valid = {"prerequisites": ["act", "tests"], "example": None}
        for reply in (valid, None, [], {}, dict(valid, example="act"), dict(valid, extra=True),
                      dict(valid, prerequisites=["act"]), dict(valid, prerequisites=["tests", "act"])):
            with self.subTest(reply=reply), patch.object(agent_hook.NativeProbe, "available", return_value=True), patch.object(
                agent_hook.NativeProbe, "request", return_value=reply
            ):
                self.assertEqual(expected, agent_hook._review_prerequisite_lines(gates))

    def test_empty_or_oversize_route_skips_probe(self):
        with patch.object(agent_hook.NativeProbe, "available", return_value=True), patch.object(
            agent_hook.NativeProbe, "request"
        ) as probe:
            for gates in (["tests"], ["request intake", "review hook"], ["review hook", "act"]):
                self.assertEqual([], agent_hook._review_prerequisite_lines(gates))
            self.assertEqual(2, len(agent_hook._review_prerequisite_lines(["act"] * 4096 + ["review hook"])))
            probe.assert_not_called()


class CloseoutGateProbeTests(unittest.TestCase):
    def test_exact_selection_and_isolation(self):
        from support.native_probe_transport import _process_environment

        for gates, selected in (
            (["tests", "cycle contract", "handoff"], ["cycle contract", "handoff"]),
            (["handoff", "review hook", "tests", "review hook", "commit readiness",
              "request intake", "tests"], ["tests", "tests"]),
            (["tests", "review hook"], []),
        ):
            with patch.object(agent_hook.NativeProbe, "available", return_value=True), patch.object(
                agent_hook.NativeProbe, "request", return_value={"gates": selected}
            ) as probe:
                self.assertIs(selected, agent_hook._closeout_record_gates(gates))
                probe.assert_called_once_with("--completion-probe", "hook-closeout-gates", {"gates": gates})
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "fixture", "HOME": "/tmp"}, clear=True):
            env = _process_environment("--completion-probe", "hook-closeout-gates")
            self.assertEqual("/tmp", env["HOME"])
            self.assertNotIn("OPENROUTER_API_KEY", env)

    def test_declined_or_forged_reply_keeps_exact_reminders(self):
        expected = ["handoff", "retrospective check"]
        gates = ["review hook", *expected, "commit readiness"]
        for reply in (None, [], {}, {"gates": False}, {"gates": ["handoff"]},
                      {"gates": expected[::-1]}, {"gates": expected, "extra": True},
                      {"gates": [*expected, "commit readiness"]}):
            with self.subTest(reply=reply), patch.object(agent_hook.NativeProbe, "available", return_value=True), patch.object(
                agent_hook.NativeProbe, "request", return_value=reply
            ):
                result = agent_hook._closeout_record_gates(gates)
                self.assertEqual(expected, result)
                self.assertIsNot(expected, result)

    def test_missing_binary_and_oversize_skip_probe(self):
        for available, gates in ((False, ["tests", "handoff"]), (True, ["tests"] * 4096 + ["handoff"])):
            with patch.object(agent_hook.NativeProbe, "available", return_value=available), patch.object(
                agent_hook.NativeProbe, "request"
            ) as probe:
                self.assertEqual(["handoff"], agent_hook._closeout_record_gates(gates))
                probe.assert_not_called()


class AgentHookSummaryTests(unittest.TestCase):

    def test_compact_route_prints_its_actual_evidence_contract(self):
        payload = {'route': {'command': 'small-change', 'retrospective_contract': 'compact_v1',
                             'gates': ['tests', 'review hook', 'retrospective check']}}
        with patch.object(Path, 'read_text', return_value=json.dumps(payload)):
            summary = '\n'.join(agent_hook._hook_summary_from_preflight(Path('manifest.json')))
        self.assertIn('compact_v1', summary)
        self.assertIn('learning_decision', summary)
        self.assertNotIn('decision_v1 requires', summary)

    def test_compact_start_keeps_reading_and_capture_decisions_actionable(self):
        payload = {"route": {"command": "build", "required_docs": ["required.md"],
                             "gates": ["tests", "review hook", "retrospective check"]}}
        with patch.object(Path, "read_text", return_value=json.dumps(payload)):
            summary = "\n".join(agent_hook._hook_summary_from_preflight(Path("manifest.json")))
        for field in ("required.md", "not a recursive reading queue", "missing history proof",
                      "unresolved in-scope question", "memory_record", "Write authority required",
                      "docs/project-memory.md", "--source <checked-evidence>", "--review-on"):
            self.assertIn(field, summary)

    def test_compact_finish_keeps_action_and_memory_authority_separate(self):
        closed, memory = agent_hook._closed_run_lines(Path("/nonexistent-fixture"))
        self.assertIn("verification, not pending actions", closed)
        self.assertIn("authorized steps in the verified scope", closed)
        self.assertIn(
            "report the initial request, any scope changes, and how each outcome was handled and verified",
            closed,
        )
        self.assertIn("New effects, targets or changed evidence need admission", closed)
        self.assertIn("before that gate and finish", memory)
        self.assertIn("Historical runs keep their original contract", memory)

    def test_publication_without_reuse_proof_does_not_invite_evidence_inventory(self):
        payload = {"route": {"command": "commit"}}
        with patch.object(Path, "read_text", return_value=json.dumps(payload)) as read:
            summary = "\n".join(agent_hook._hook_summary_from_preflight(Path("manifest.json")))
        read.assert_called_once()
        self.assertIn("Publication review reuse: unavailable", summary)
        self.assertIn("do not search old attestations", summary)
        self.assertIn("enabled pre-push hook", summary)
        self.assertIn("propagates failure", summary)

    def test_work_route_explains_same_run_commit_only_with_bound_git_authority(self):
        for effect in ("read", "local_write", "git_write", "external_write"):
            payload = {"route": {"command": "small-change", "gates": ["review hook"],
                "request_classification": {"intent_envelope": {"effective_effect": effect}}}}
            with self.subTest(effect=effect), patch.object(Path, "read_text", return_value=json.dumps(payload)):
                summary = "\n".join(agent_hook._hook_summary_from_preflight(Path("manifest.json")))
            self.assertEqual(effect in {"git_write", "external_write"}, "Same-run local commit:" in summary)
            if effect in {"git_write", "external_write"}:
                self.assertIn("stage before final review", summary)
                self.assertIn("no second commit start/review/finish", summary)
                self.assertIn("same session, target, HEAD and staged bytes", summary)

    def test_rules_file_error_names_the_installed_default_without_help_lookup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "AGENTS.md"
            path.write_text("project instructions")
            result = subprocess.run([sys.executable, str(SCRIPTS / "agent-hook.py"),
                "start", "--rules", str(path)], capture_output=True, text=True)
        self.assertEqual(2, result.returncode)
        self.assertIn(f"--rules {ROOT}", result.stderr)
        self.assertIn("omit --rules", result.stderr)
        self.assertNotIn("Use --help", result.stderr)

    def test_cleanup_omits_inapplicable_review_procedure_but_preserves_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory) / "preflight.json"
            evidence.write_text(json.dumps({"route": {
                "command": "cleanup",
                "required_docs": ["cleanup-contract.md"],
                "hooks": [{"hook": "review", "required": False}],
                "gates": ["ownership", "merge judgment", "worktree state", "cleanup report"],
            }}), encoding="utf-8")
            summary = "\n".join(agent_hook._hook_summary_from_preflight(evidence))
        self.assertIn("cleanup-contract.md", summary)
        self.assertIn("Conditional hooks: ['review']", summary)
        self.assertNotIn("Review hook requires", summary)
        self.assertNotIn("Closeout reuse:", summary)
        self.assertIn("review only if a diff is created or a commit is requested", summary)

    def test_closeout_reminder_names_post_review_gates_for_every_route_kind(self):
        from workflow_route import route_gates

        # Causal assessment is explicit, advertised on its own line so callers
        # can batch it without adding a separate learning cycle.
        cases = {
            "bugfix": ([], "after the review hook passes"),
            "docs": ([], "after the review hook passes"),
            "task": ([], "after the review hook passes"),
            "triage": ([], "before finish"),
            "multi-agent": (["handoff"], "after the review hook passes"),
            "spec": (["handoff", "cycle contract"], "after the review hook passes"),
            "review": ([], "after the review hook passes"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / "preflight.json"
            for command, (expected, when) in cases.items():
                with self.subTest(command=command):
                    evidence.write_text(json.dumps({"route": {
                        "command": command, "gates": route_gates(command),
                        "hooks": [{"hook": "review", "required": True}],
                    }}))
                    summary = agent_hook._hook_summary_from_preflight(evidence)
                    self.assertTrue(any(line.startswith("Retrospective: explicitly record")
                                        for line in summary))
                    self.assertIn("Missing is not no gap", "\n".join(summary))
                    reminders = [line for line in summary
                                 if line.startswith("Closeout gate reminder:")]
                    self.assertEqual(len(reminders), 1 if expected else 0)
                    if not expected:
                        continue
                    self.assertIn(f"{when}, record {expected} with gate-batch", reminders[0])
                    self.assertIn("call finish once", reminders[0])
                    self.assertNotIn("commit readiness", reminders[0])
                    self.assertEqual(
                        "handoff" in expected,
                        "worker handoff hook does not satisfy it" in reminders[0],
                    )

    def test_commit_route_has_no_closeout_record_reminder(self):
        from workflow_route import route_gates

        lines = agent_hook._closeout_gate_lines(route_gates("commit"))
        self.assertFalse(any(line.startswith("Closeout gate reminder:") for line in lines))
        self.assertTrue(any(line.startswith("Commit readiness:") for line in lines))

    def test_review_prerequisites_follow_manifest_order_not_a_generic_checklist(self):
        cases = [
            (["tests", "review hook", "retrospective check"], ["tests"]),
            (["source docs", "diff review", "verification", "review hook"],
             ["source docs", "diff review", "verification"]),
            (["review hook", "commit readiness"], []),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / "preflight.json"
            for gates, expected in cases:
                with self.subTest(gates=gates):
                    evidence.write_text(json.dumps({"route": {
                        "gates": gates, "hooks": [{"hook": "review", "required": True}],
                    }}))
                    summary = agent_hook._hook_summary_from_preflight(evidence)
                    reminder = next(
                        (line for line in summary if line.startswith("Before review,")), None
                    )
                    if not expected:
                        # Nothing to record before review prints no instruction.
                        self.assertIsNone(reminder)
                        continue
                    self.assertIn(f"evidence for: {expected}.", reminder)
                    self.assertNotIn("commit readiness", reminder)
                    self.assertNotIn("retrospective check", reminder)
                    self.assertEqual([evidence], list(Path(tmp).iterdir()))

    def test_fingerprint_output_never_overwrites_or_creates_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            existing = root / "source.py"
            existing.write_text("original = True\n")
            for flag in ("--output", "--out", "--output="):
                for target in (existing, root / "new" / "result.json"):
                    options = [flag + str(target)] if flag.endswith("=") else [flag, str(target)]
                    with self.subTest(flag=flag, target=target.name):
                        result = subprocess.run(
                            [sys.executable, "-B", str(SCRIPTS / "agent-hook.py"), "fingerprint",
                             "--project", str(root), "--request", "probe", *options],
                            capture_output=True, text=True,
                        )
                        self.assertNotEqual(0, result.returncode)
                        self.assertIn("unrecognized arguments" if flag == "--out" else "stdout-only", result.stderr)
                        self.assertEqual("original = True\n", existing.read_text())
                        self.assertFalse((root / "new").exists())
            result = subprocess.run(
                [sys.executable, "-B", str(SCRIPTS / "agent-hook.py"), "fingerprint",
                 "--project", str(root), "--request", "probe"], capture_output=True, text=True,
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIn("request fingerprint:", result.stdout)
            self.assertFalse((root / ".moru").exists())

    def test_lookup_scope_is_delivered_without_runtime_or_extra_reads(self) -> None:
        from workflow_route import LOOKUP_READING_GUIDANCE
        payload = {"route": {"command": "analysis", "reading_scope": {
            "mode": "lookup", "guidance": LOOKUP_READING_GUIDANCE}}}
        with patch.object(Path, "read_text", return_value=json.dumps(payload)) as read:
            summary = "\n".join(agent_hook._hook_summary_from_preflight(Path("manifest.json")))
        read.assert_called_once()
        self.assertIn(LOOKUP_READING_GUIDANCE, summary)
        self.assertIn("downstream document recommendations in lookup mode", summary)
        self.assertIn("preserve explicit required instructions", summary)

    def test_permission_evidence_reaches_codex_on_every_route(self) -> None:
        for runtime in ("codex", "claude", None):
            for command in ("task", "commit", "analysis"):
                with self.subTest(runtime=runtime, command=command):
                    payload = {"route": {"command": command},
                               "runtime_session": {"runtime": runtime}}
                    with patch.object(Path, "read_text", return_value=json.dumps(payload)) as read:
                        summary = "\n".join(agent_hook._hook_summary_from_preflight(Path("manifest.json")))
                    read.assert_called_once()
                    self.assertEqual(runtime == "codex", "Permission evidence:" in summary)
                    if runtime == "codex":
                        self.assertIn("DNS/name-resolution errors alone do not prove sandbox denial", summary)
                        self.assertIn("never instruct the user to approve an unconfirmed dialog", summary)

    def test_analysis_transition_and_checkpoint_limit_need_only_the_manifest(self) -> None:
        for command in ("analysis", "workflow-setup"):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as directory:
                evidence = Path(directory) / "preflight.json"
                evidence.write_text(json.dumps({"route": {
                    "command": command,
                    "required_docs": ["already-read.md"],
                    "reference_docs": ["not-needed.md"],
                }}), encoding="utf-8")
                original = Path.read_text
                reads = []

                def read_manifest(path, *args, **kwargs):
                    reads.append(path)
                    return original(path, *args, **kwargs)

                with patch.object(Path, "read_text", read_manifest):
                    summary = "\n".join(agent_hook._hook_summary_from_preflight(evidence))
                self.assertEqual([evidence], reads)
                self.assertIn(f"{agent_hook.MAX_TEXT} Unicode characters", summary)
                self.assertEqual(command == "analysis", "Analysis transition:" in summary)
                if command == "analysis":
                    self.assertIn("finish this read-only run before starting a writing route", summary)
                    self.assertIn("bound failure-repair lifecycle", summary)

    def test_structured_hints_explain_rejected_shapes_without_document_reads(self) -> None:
        with patch.object(Path, "read_text", side_effect=AssertionError("unexpected document read")):
            summary = "\n".join(agent_hook._structured_gate_field_lines(
                ["retrospective check", "work surface resolution"]
            ))
        self.assertIn("canonical skill slugs such as agent_operating_skill, not file paths", summary)
        self.assertIn("include a skill actually loaded by this run", summary)
        self.assertIn("literal -> separator from anchor to verified owner", summary)

    def test_unfielded_prerequisites_still_get_a_record_shape(self) -> None:
        unfielded = "\n".join(agent_hook._review_prerequisite_lines(
            ["request intake", "smoke check", "review hook", "commit readiness"]
        ))
        self.assertIn('gate-batch --gate-record shape: [{"gate":"smoke check"', unfielded)
        self.assertIn('"fields":{"evidence":"<observed evidence>"}', unfielded)
        self.assertNotIn("request intake", unfielded)
        # Start records request intake, so a commit route asks for nothing more.
        self.assertEqual([], agent_hook._review_prerequisite_lines(
            ["request intake", "review hook", "commit readiness"]
        ))
        # A fielded prerequisite already gets the shape from the field lines.
        task = "\n".join(agent_hook._review_prerequisite_lines(
            ["tests", "review hook", "retrospective check"]
        ))
        self.assertNotIn("gate-batch --gate-record shape", task)

    def test_commit_reuse_is_scoped_and_never_reads_candidate_documents(self) -> None:
        for command in ("commit", "git_commit", "feature"):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as directory:
                evidence = Path(directory) / "preflight.json"
                evidence.write_text(json.dumps({"route": {
                    "command": command,
                    "required_docs": ["missing-required.md"],
                    "reference_docs": ["unrelated-reference.md"],
                }}), encoding="utf-8")
                original = Path.read_text
                reads = []

                def read_only_manifest(path, *args, **kwargs):
                    reads.append(path)
                    return original(path, *args, **kwargs)

                with patch.object(Path, "read_text", read_only_manifest):
                    summary = "\n".join(agent_hook._hook_summary_from_preflight(evidence))
                self.assertEqual([evidence], reads)
                self.assertIn("missing-required.md", summary)
                self.assertNotIn("unrelated-reference.md", summary)
                self.assertIn("unchanged and available", summary)
                self.assertIn("rg --files", summary)
                self.assertEqual(command in {"commit", "git_commit"}, "Commit reuse:" in summary)
                self.assertEqual(command in {"commit", "git_commit"}, "Publication scope:" in summary)
                if command != "feature":
                    self.assertIn("Changed bytes or missing context", summary)
                    self.assertIn("prior approval does not authorize", summary)
                    self.assertIn("a failed check is not source-change authority", summary)
                    self.assertIn("do not switch to implementation", summary)
                    self.assertIn("approved identical pending action without reconfirming", summary)
                    self.assertIn("unless scope, target, risk or required approval freshness changed", summary)

    def test_commit_start_names_a_git_write_publication_ceiling_only_when_it_applies(self) -> None:
        for effect, warned in (("git_write", True), ("external_write", False), (None, False)):
            with self.subTest(effect=effect), tempfile.TemporaryDirectory() as directory:
                evidence = Path(directory) / "preflight.json"
                envelope = {"effective_effect": effect} if effect else {}
                evidence.write_text(json.dumps({"route": {
                    "command": "commit",
                    "request_classification": {"intent_envelope": envelope},
                }}), encoding="utf-8")
                summary = "\n".join(agent_hook._hook_summary_from_preflight(evidence))
                self.assertIn("Publication scope:", summary)
                self.assertEqual(warned, "Publication effect: this run admits git_write" in summary)
                if warned:
                    self.assertIn("--approved-effect external_write", summary)

    def test_release_followup_summary_reuses_evidence_without_reading_sources(self) -> None:
        for command in ("release", "ship", "commit", "analysis"):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as directory:
                evidence = Path(directory) / "preflight.json"
                evidence.write_text(json.dumps({"route": {
                    "command": command, "required_docs": ["not-read.md"],
                    "gates": ["tests", "retrospective check"],
                }}), encoding="utf-8")
                original = Path.read_text

                def only_manifest(path, *args, **kwargs):
                    self.assertEqual(evidence, path)
                    return original(path, *args, **kwargs)

                with patch.object(Path, "read_text", only_manifest):
                    summary = "\n".join(agent_hook._hook_summary_from_preflight(evidence))
                is_release = command in {"release", "ship"}
                self.assertEqual(is_release, "Release reuse:" in summary)
                self.assertIn("Work continuity:", summary)
                self.assertIn("--continue-from <previous run id>", summary)
                self.assertEqual(is_release, "Release authority:" in summary)
                if is_release:
                    self.assertIn("revoked or limited authority", summary)
                    self.assertIn("not automatically another user confirmation", summary)
                self.assertEqual(is_release, "Deployment monitoring:" in summary)
                if is_release:
                    for constraint in ("follow-up request is not verification invalidation",
                                       "embedded revision/signing/provenance metadata",
                                       "explicit rebuild request", "applicable approval",
                                       "cannot prove current CI", "Pending is not failure"):
                        self.assertIn(constraint, summary)
                self.assertIn('"fields":{"<listed field>":"<observed evidence>"}', summary)
                self.assertIn("tests: check, result", summary)
                self.assertIn("include efficiency_evidence", summary)

    def test_commit_summary_separates_reused_docs_and_prior_review_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            evidence = project / ".moru" / "runs" / ("a" * 32) / "preflight.json"
            evidence.parent.mkdir(parents=True)
            evidence.write_text(json.dumps({
                "project": str(project),
                "rules": str(project),
                "route": {
                    "command": "commit",
                    "required_docs": ["reused.md", "new.md"],
                },
            }), encoding="utf-8")
            with (
                patch.object(
                    agent_hook,
                    "required_doc_reuse",
                    return_value={"reused": ["reused.md"], "unread": ["new.md"]},
                ),
                patch.object(
                    agent_hook.ReviewReuse,
                    "publication_candidate",
                    return_value={"changed_paths": ["source.py"], "scope": "pathspec"},
                ),
            ):
                summary = "\n".join(agent_hook._hook_summary_from_preflight(evidence))

        self.assertIn("Matching completed same-session evidence", summary)
        self.assertIn("reused.md", summary)
        self.assertIn("Required knowledge (1", summary)
        self.assertIn("new.md", summary)
        self.assertIn("reuse retained readings", summary)
        self.assertIn("not proof of unread context", summary)
        self.assertIn("source.py", summary)
        self.assertIn("Do not search, reopen, or manually review", summary)
        self.assertIn("--structure-review-evidence", summary)
        self.assertIn("owner: ...; allowed imports: ...; forbidden imports: ...; callers/tests: ...; verification: ...", summary)
        self.assertIn("Review reuse does not waive invocation evidence", summary)
        self.assertIn("exit status 0", summary)
        self.assertIn("Do not invoke finish after a rejected, failed or pending review", summary)

    def test_summary_replays_takeaways_and_lists_project_route_docs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            evidence = project / ".moru" / "runs" / ("a" * 32) / "preflight.json"
            evidence.parent.mkdir(parents=True)
            evidence.write_text(json.dumps({
                "project": str(project),
                "rules": str(project),
                "route": {"command": "commit", "required_docs": ["reused.md"]},
                "project_route_docs": [
                    {"path": ".agents/commit/SKILL.md", "sha256": "e" * 64, "size_bytes": 9},
                    {"path": ".agents/pr/SKILL.md", "sha256": "f" * 64, "size_bytes": 9},
                ],
            }), encoding="utf-8")
            with (
                patch.object(agent_hook, "required_doc_reuse", return_value={
                    "reused": ["reused.md"], "unread": [],
                    "takeaways": ["stage before review"],
                }),
                patch.object(agent_hook, "project_route_doc_reuse", return_value={
                    "reused": [".agents/commit/SKILL.md"], "unread": [".agents/pr/SKILL.md"],
                }),
            ):
                summary = "\n".join(agent_hook._hook_summary_from_preflight(evidence))

        self.assertIn("Recorded takeaways from those readings", summary)
        self.assertIn("  stage before review", summary)
        self.assertIn("Project route docs (1 unchanged", summary)
        self.assertIn("  .agents/commit/SKILL.md", summary)
        self.assertIn("Project route docs (1 declared by the project", summary)
        self.assertIn("  .agents/pr/SKILL.md", summary)

    def test_project_doc_takeaways_are_not_repeated_after_required_doc_takeaways(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            evidence = project / ".moru" / "runs" / ("a" * 32) / "preflight.json"
            evidence.parent.mkdir(parents=True)
            evidence.write_text(json.dumps({
                "project": str(project),
                "rules": str(project),
                "route": {"command": "commit", "required_docs": ["reused.md"],
                          "gates": ["request intake", "review hook", "commit readiness"]},
                "project_route_docs": [
                    {"path": ".agents/commit/SKILL.md", "sha256": "e" * 64, "size_bytes": 9},
                ],
            }), encoding="utf-8")
            with (
                patch.object(agent_hook, "required_doc_reuse", return_value={
                    "reused": ["reused.md"], "unread": [], "takeaways": ["shared rule"],
                }),
                patch.object(agent_hook, "project_route_doc_reuse", return_value={
                    "reused": [".agents/commit/SKILL.md"], "unread": [],
                    "takeaways": ["shared rule", "push with a literal branch"],
                }),
            ):
                summary = "\n".join(agent_hook._hook_summary_from_preflight(evidence))

        self.assertEqual(1, summary.count("  shared rule"))
        self.assertIn("  push with a literal branch", summary)
        self.assertIn("review --doc-takeaway", summary)

    def test_doc_takeaway_prompt_only_where_no_source_docs_gate_records_one(self) -> None:
        self.assertEqual([], agent_hook._doc_takeaway_prompt_lines(
            {"gates": ["source docs", "review hook"]}))
        self.assertEqual([], agent_hook._doc_takeaway_prompt_lines({"gates": ["tests"]}))
        self.assertTrue(agent_hook._doc_takeaway_prompt_lines(
            {"gates": ["request intake", "review hook", "commit readiness"]}))

    def test_commit_summary_keeps_required_docs_when_reuse_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            evidence = project / ".moru" / "runs" / ("a" * 32) / "preflight.json"
            evidence.parent.mkdir(parents=True)
            evidence.write_text(json.dumps({
                "project": str(project),
                "rules": str(project),
                "route": {
                    "command": "commit",
                    "required_docs": ["first.md", "second.md"],
                },
            }), encoding="utf-8")
            with patch.object(
                agent_hook,
                "required_doc_reuse",
                return_value={"reused": [], "unread": []},
            ):
                summary = "\n".join(agent_hook._hook_summary_from_preflight(evidence))

        self.assertIn("Required knowledge (2 required docs;", summary)
        self.assertIn("first.md", summary)
        self.assertIn("second.md", summary)

    def test_scope_change_route_skips_intermediate_gate_instructions(self) -> None:
        payload = {
            "route": {
                "command": "task",
                "required_docs": [],
                "scope_change_policy": {
                    "mode": "on_material_change",
                    "unchanged": "no_intermediate_gate_or_checkpoint",
                    "action": "record_one_semantic_checkpoint",
                },
            }
        }
        with patch.object(Path, "read_text", return_value=json.dumps(payload)):
            summary = "\n".join(
                agent_hook._hook_summary_from_preflight(Path("manifest.json"))
            )

        self.assertIn("No intermediate gate", summary)
        self.assertIn("A expands to A+B", summary)
        self.assertIn("one semantic checkpoint", summary)

    def test_goal_iterations_retain_context_without_restarting_intake(self) -> None:
        for command in ("refactor", "bugfix", "task"):
            with self.subTest(command=command):
                summary = "\n".join(agent_hook._continuation_summary_lines(command))
                self.assertIn("iteration is not a new intake", summary)
                self.assertIn("retain guidance, decisions and verification plan", summary)
                self.assertIn("only changed, newly applicable or lost context", summary)
                self.assertIn("Keep changed-unit tests and required pre-commit review/finish", summary)
                self.assertIn("completed run is not writable", summary)
                self.assertIn("paused goals require explicit resume", summary)
                self.assertIn("does not grant authority", summary)

    def test_start_shows_required_manifest_without_expanding_reference_reading(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory) / "preflight.json"
            evidence.write_text(json.dumps({"route": {
                "required_docs": ["required/one.md", "required/two.md"],
                "reference_docs": ["unrelated/three.md"],
                "hooks": [{"hook": "review", "required": True}],
                "gates": ["handoff"],
            }}), encoding="utf-8")
            summary = "\n".join(agent_hook._hook_summary_from_preflight(evidence))
        self.assertIn("Required knowledge (2 required docs;", summary)
        self.assertIn("missing history proof does not require another read", summary)
        self.assertIn("required/one.md", summary)
        self.assertIn("required/two.md", summary)
        self.assertNotIn("unrelated/three.md", summary)
        self.assertIn("not a recursive reading queue", summary)
        self.assertIn("Required hooks:", summary)
        self.assertIn("Why these hooks:", summary)
        self.assertIn("Closeout gate reminder:", summary)

    def test_review_routes_advertise_monotonic_closeout_without_document_reads(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory) / "preflight.json"
            evidence.write_text(json.dumps({"route": {
                "command": "task",
                "required_docs": ["already-read.md"],
                "reference_docs": ["not-needed.md"],
                "hooks": [{"hook": "review", "required": True}],
                "gates": ["tests", "review hook"],
            }}), encoding="utf-8")
            original = Path.read_text
            reads = []

            def read_manifest(path, *args, **kwargs):
                reads.append(path)
                return original(path, *args, **kwargs)

            with patch.object(Path, "read_text", read_manifest):
                summary = "\n".join(agent_hook._hook_summary_from_preflight(evidence))

        self.assertEqual([evidence], reads)
        self.assertIn("Closeout reuse:", summary)
        self.assertIn("unchanged HEAD, worktree bytes, target, and external freshness", summary)
        self.assertIn("reproducer, impact, current-diff causality", summary)
        self.assertIn("Allow one repair", summary)
        self.assertIn("rerun only the affected check and incremental review", summary)
        self.assertIn("its VibeGuard result", summary)
        self.assertIn("use --help, dump the ledger", summary)
        self.assertIn("Status questions or complaints about repetition retain this action", summary)
        self.assertIn("continue only missing authorized work", summary)
        self.assertIn("unless requested or required by a concrete failure", summary)
        self.assertNotIn("not-needed.md", summary)

    def test_gate_batch_guidance_keeps_automatic_checkpoints_out_of_agent_work(self) -> None:
        summary = "\n".join(agent_hook._gate_batch_guidance_lines(
            ["tests", "review hook", "retrospective check"]
        ))
        self.assertIn("the hook writes its checkpoint automatically", summary)
        self.assertIn("do not add a manual checkpoint", summary)
        self.assertIn("remaining-gates snapshot replaces a ledger query", summary)

    def test_review_rejects_an_unwritable_output_parent_before_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as project_directory:
            project = Path(project_directory)
            output = project / ".moru" / "review.json"
            output.parent.mkdir()
            args = Namespace(project=project, output=output, hook="review")

            with patch.object(
                agent_hook.tempfile,
                "NamedTemporaryFile",
                side_effect=PermissionError("sandbox denied output"),
            ):
                failure = agent_hook._lifecycle_output_error(args)

        self.assertIn("--output parent is not writable (PermissionError)", failure)
        self.assertIn("writable primary workspace", failure)

    def test_start_rejects_preflight_evidence_outside_project_evidence_root(self) -> None:
        with tempfile.TemporaryDirectory() as project_directory:
            with tempfile.TemporaryDirectory() as external_directory:
                result = subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "scripts/agent-hook.py"),
                        "start",
                        "--project",
                        project_directory,
                        "--rules",
                        str(ROOT),
                        "--evidence",
                        str(Path(external_directory) / "preflight.json"),
                        "--request",
                        "verify lifecycle evidence paths",
                    ],
                    capture_output=True,
                    text=True,
                )

            self.assertNotEqual(0, result.returncode)
            self.assertIn(
                "start --evidence must be under the current project's state directory",
                result.stderr,
            )

    def test_start_rejects_output_named_preflight_without_evidence_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/agent-hook.py"),
                    "start",
                    "--project",
                    directory,
                    "--rules",
                    str(ROOT),
                    "--output",
                    str(Path(directory) / "preflight.json"),
                    "--request",
                    "verify lifecycle evidence paths",
                ],
                capture_output=True,
                text=True,
            )

            self.assertNotEqual(0, result.returncode)
            self.assertIn(
                "start --output stores the hook result, not preflight evidence",
                result.stderr,
            )
            self.assertIn("pass the preflight path with --evidence", result.stderr)

    def test_finish_rejects_start_output_as_preflight_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            start_output = Path(directory) / "start.json"
            start_output.write_text(
                json.dumps(
                    {
                        "hook": "start",
                        "status": "SUCCESS",
                        "preflight": {"returncode": 0},
                    }
                ),
                encoding="utf-8",
            )

            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/agent-hook.py"),
                    "finish",
                    "--project",
                    directory,
                    "--rules",
                    str(ROOT),
                    "--evidence",
                    str(start_output),
                ],
                capture_output=True,
                text=True,
            )

            self.assertNotEqual(0, result.returncode)
            self.assertIn(
                "--evidence must name the preflight evidence written by start --evidence",
                result.stderr,
            )
            self.assertIn("not the start hook result", result.stderr)

    def test_invalid_command_surfaces_the_real_argparse_error(self) -> None:
        # `implement` is now an alias of `build`, so it no longer stands for a
        # route that does not exist.
        for invalid_command in ("code-review", "drive"):
            with self.subTest(invalid_command=invalid_command):
                with tempfile.TemporaryDirectory() as directory:
                    result = subprocess.run(
                        [
                            sys.executable,
                            str(ROOT / "scripts/agent-hook.py"),
                            "start",
                            "--project",
                            directory,
                            "--rules",
                            str(ROOT),
                            "--command",
                            invalid_command,
                            "--request",
                            "review everything that is not committed yet",
                        ],
                        capture_output=True,
                        text=True,
                    )

                    self.assertNotEqual(0, result.returncode)
                    self.assertIn("FAIL start", result.stdout)
                    self.assertIn(
                        f"invalid choice: '{invalid_command}'", result.stdout
                    )

    def test_rejected_invocation_does_not_demand_an_impossible_repair_cycle(self) -> None:
        # A usage error happens before any gate runs, so nothing reaches the
        # ledger. Sending the caller into the repair cycle deadlocks them:
        # repair-verify builds its receipt from a recorded failed checkpoint,
        # and this failure never recorded one.
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/agent-hook.py"),
                    "start",
                    "--project",
                    directory,
                    "--rules",
                    str(ROOT),
                    "--command",
                    "drive",
                    "--request",
                    "anything",
                ],
                capture_output=True,
                text=True,
            )

            self.assertNotEqual(0, result.returncode)
            self.assertIn("invocation request:", result.stdout)
            self.assertIn("nothing to repair", result.stdout)
            self.assertNotIn("recovery request:", result.stdout)
            self.assertNotIn("--repair-cycle", result.stdout)

    def test_request_intake_rejection_does_not_demand_an_impossible_repair_cycle(self) -> None:
        # Clarification blocks happen before route creation, so there is no
        # route fingerprint or failed gate checkpoint for repair-verify to bind.
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/agent-hook.py"),
                    "start",
                    "--project",
                    directory,
                    "--rules",
                    str(ROOT),
                    "--command",
                    "build",
                    "--request",
                    "검증해줘",
                ],
                capture_output=True,
                text=True,
            )

            self.assertNotEqual(0, result.returncode)
            self.assertIn("session-bound intent envelope", result.stdout)
            self.assertIn("invocation request:", result.stdout)
            self.assertIn("nothing to repair", result.stdout)
            self.assertNotIn("recovery request:", result.stdout)
            self.assertNotIn("--repair-cycle", result.stdout)

    def test_malformed_intent_envelope_is_an_invocation_error(self) -> None:
        # Envelope schema errors also happen before route creation, so they
        # cannot produce the failed checkpoint required by repair-verify.
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/agent-hook.py"),
                    "start",
                    "--project",
                    directory,
                    "--rules",
                    str(ROOT),
                    "--command",
                    "bugfix",
                    "--request",
                    "repair a scoped workflow bug",
                    "--intent-envelope",
                    json.dumps(
                        {
                            "schema_version": 1,
                            "request_fingerprint": "0" * 64,
                            "runtime_session_id": "test-session",
                            "mode": "work",
                            "intent": "bugfix",
                            "bounded_target": "workflow routing",
                            "requested_effects": ["local_write"],
                            "prohibited_effects": ["external_write"],
                            "ambiguity": "resolved",
                        }
                    ),
                    "--runtime-session-id",
                    "test-session",
                ],
                capture_output=True,
                text=True,
            )

            self.assertNotEqual(0, result.returncode)
            self.assertIn("intent envelope has unknown fields", result.stdout)
            self.assertIn("target_summary", result.stdout)
            self.assertIn("invocation request:", result.stdout)
            self.assertIn("nothing to repair", result.stdout)
            self.assertNotIn("recovery request:", result.stdout)
            self.assertNotIn("--repair-cycle", result.stdout)

    def test_unrecorded_effect_approval_is_an_invocation_error(self) -> None:
        # Effect-policy refusal also precedes route creation. It may require a
        # caller-side approval repair, but there is still no gate checkpoint
        # from which repair-verify could create a receipt.
        request = "merge the reviewed change locally"
        fingerprint_result = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "from agent_route_state import request_fingerprint; "
                    f"print(request_fingerprint({{'request': {request!r}}}))"
                ),
            ],
            cwd=str(SCRIPTS),
            capture_output=True,
            text=True,
            check=True,
        )
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/agent-hook.py"),
                    "start",
                    "--project",
                    directory,
                    "--rules",
                    str(ROOT),
                    "--command",
                    "bugfix",
                    "--request",
                    request,
                    "--intent-envelope",
                    json.dumps(
                        {
                            "schema_version": 1,
                            "request_fingerprint": fingerprint_result.stdout.strip(),
                            "runtime_session_id": "test-session",
                            "mode": "work",
                            "intent": "bugfix",
                            "target_summary": "the local integration branch",
                            "requested_effects": ["git_write"],
                            "prohibited_effects": ["external_write", "destructive"],
                            "ambiguity": "resolved",
                        }
                    ),
                    "--runtime-session-id",
                    "test-session",
                ],
                capture_output=True,
                text=True,
            )

            self.assertNotEqual(0, result.returncode)
            self.assertIn("requires a recorded user approval", result.stdout)
            self.assertIn("invocation request:", result.stdout)
            self.assertIn("nothing to repair", result.stdout)
            self.assertNotIn("recovery request:", result.stdout)
            self.assertNotIn("--repair-cycle", result.stdout)

    def test_invalid_intent_effect_is_an_invocation_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            subprocess.run(
                ["git", "init", "-q", str(project)],
                check=True,
                capture_output=True,
                text=True,
            )
            request = "Publish the next release"
            envelope = {
                "schema_version": 1,
                "request_fingerprint": request_fingerprint({"request": request}),
                "runtime_session_id": "runtime-session-01",
                "mode": "work",
                "intent": "release",
                "target_summary": "the next repository release",
                "requested_effects": ["release"],
                "ambiguity": "resolved",
            }
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/agent-hook.py"),
                    "start",
                    "--project",
                    str(project),
                    "--rules",
                    str(ROOT),
                    "--command",
                    "release",
                    "--request",
                    request,
                    "--intent-envelope",
                    json.dumps(envelope),
                    "--runtime-session-id",
                    envelope["runtime_session_id"],
                ],
                capture_output=True,
                text=True,
            )

            self.assertNotEqual(0, result.returncode)
            self.assertIn("unknown effects", result.stdout)
            self.assertIn("invocation request:", result.stdout)
            self.assertIn("nothing to repair", result.stdout)
            self.assertNotIn("recovery request:", result.stdout)
            self.assertNotIn("--repair-cycle", result.stdout)

    def test_rejected_classification_evidence_is_an_invocation_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/agent-hook.py"),
                    "start",
                    "--project",
                    directory,
                    "--rules",
                    str(ROOT),
                    "--command",
                    "refactor",
                    "--request",
                    "simplify the WebView UI structure",
                    "--request-classified",
                    "--classification-evidence",
                    "scope was reviewed previously",
                ],
                capture_output=True,
                text=True,
            )

            self.assertNotEqual(0, result.returncode)
            self.assertIn("invocation request:", result.stdout)
            self.assertIn("nothing to repair", result.stdout)
            self.assertNotIn("recovery request:", result.stdout)
            self.assertNotIn("--repair-cycle", result.stdout)

    def test_rules_file_is_rejected_as_an_invocation_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            rules_file = Path(directory) / "AGENTS.md"
            rules_file.write_text("# rules\n", encoding="utf-8")

            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/agent-hook.py"),
                    "start",
                    "--project",
                    directory,
                    "--rules",
                    str(rules_file),
                    "--command",
                    "feature",
                    "--request",
                    "add a screen",
                ],
                capture_output=True,
                text=True,
            )

            self.assertNotEqual(0, result.returncode)
            self.assertIn("expected a directory", result.stderr)
            self.assertNotIn("recovery request:", result.stdout + result.stderr)

    def test_loop_efficiency_notice_appears_when_session_accumulates_many_commit_runs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            runs = project / ".moru" / "runs"
            for idx in range(3):
                run_file = runs / f"{idx:032x}" / "preflight.json"
                run_file.parent.mkdir(parents=True)
                run_file.write_text(
                    json.dumps({
                        "project": str(project),
                        "rules": str(project),
                        "runtime_session": {"runtime": "claude", "session_id": "loop-session-1"},
                        "route": {"command": "commit", "gates": ["review hook", "retrospective check"]},
                    }),
                    encoding="utf-8",
                )
            summary = "\n".join(agent_hook._hook_summary_from_preflight(runs / f"{2:032x}" / "preflight.json"))
            self.assertIn("Loop efficiency notice: this session has opened 3 Moru runs (3 commit runs).", summary)
            self.assertIn("Same-run local commit", summary)
            self.assertIn("cap handoffs at <=4 per run", summary)


if __name__ == "__main__":
    unittest.main()
