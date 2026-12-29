"""Real native policy connected to existing checkpoint, gate, finish and Stop."""
import json
import os
import fcntl
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

import agent_hook_gate_records as hooks
from agent_completion_checks import progress_note, quality_notes
from agent_continuation_checkpoint import write_continuation_checkpoint
from agent_continuation_packet import validate_continuation_packet
from agent_gate_evidence import record_gate_evidence
from agent_work_completion import work_completion_failures
from native_pretool_support import PROJECT, environment, prepare
from test_agent_run_interruption import Run
from test_native_completion import contract


class CompletionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="completion-wiring-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        prepare(self.base)
        scope = patch.dict(os.environ, environment(self.base), clear=True)
        scope.start()
        self.addCleanup(scope.stop)
        (self.base / "run").mkdir()
        self.run = Run(str(self.base / "run"), packet=True, writable=True)
        self.checkpoint(work={"objective": "Deliver requirements", "remaining_work": []}, kind="initial")

    def checkpoint(self, work, kind="decision"):
        return write_continuation_checkpoint(project=self.run.project, rules=self.run.project,
            run_id=self.run.run["run_id"], binding_path=self.run.evidence, kind=kind, phase="acting", work=work)

    def test_opt_in_requirements_block_finish_until_gate_and_file_are_observed(self):
        required = contract(gate="verify")
        self.checkpoint({"requirements": required})
        self.assertTrue(work_completion_failures(self.run.project, self.run.evidence))
        record_gate_evidence(evidence_path=self.run.evidence, preflight=self.run.binding,
            gate="verify", status="SUCCESS", evidence="Observed fixture verification")
        self.assertTrue(work_completion_failures(self.run.project, self.run.evidence))
        (self.run.project / "plan.md").write_text("Delivered\n")
        self.assertEqual([], work_completion_failures(self.run.project, self.run.evidence))
        (self.run.project / "plan.md").unlink()
        self.assertTrue(work_completion_failures(self.run.project, self.run.evidence))

    def test_resume_exposes_requirement_only_contract_without_claiming_verification(self):
        from agent_continuation_resume import resume_references

        required = contract(gate="verify")
        self.checkpoint({"requirements": required})
        before = (self.run.evidence.parent / "continuation.json").read_bytes()
        result = resume_references(self.run.project, self.run.run["run_id"])
        self.assertEqual("ok", result["result"])
        self.assertEqual(required, result["work_contract"].get("requirements"))
        self.assertEqual("recorded", result["requirements_status"])
        self.assertFalse(result["verification_reuse"])
        self.assertEqual("reference_only", result["authority"])
        self.assertEqual(before, (self.run.evidence.parent / "continuation.json").read_bytes())

    def test_missing_recorded_artifact_is_observed_at_ordinary_codex_stop(self):
        import io
        import codex_stop_gate
        from contextlib import redirect_stdout

        self.checkpoint({"requirements": contract(gate="verify"), "remaining_work": []})
        record_gate_evidence(evidence_path=self.run.evidence, preflight=self.run.binding,
            gate="verify", status="SUCCESS", evidence="Observed fixture check")
        payload = {"session_id": "bound-session", "cwd": str(self.run.project)}
        def stop(**flags):
            with patch("codex_stop_gate.resolve_runtime_evidence", return_value=self.run.evidence), \
                    patch("agent_run_interruption.record_turn_boundary", return_value=True), \
                    redirect_stdout(io.StringIO()) as output:
                codex_stop_gate.decide({**payload, **flags})
            return output.getvalue()
        self.assertIn('"decision": "block"', stop())
        self.assertEqual("", stop(stop_hook_active=True))
        self.assertEqual("", stop(approval_pending=True))
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            self.assertEqual("", stop())
            self.assertIn("unavailable", work_completion_failures(self.run.project, self.run.evidence)[0])
        (self.run.project / "plan.md").write_text("Observed fixture result\n")
        self.assertEqual("", stop())

    def test_continued_requirements_still_need_current_action_gate_and_artifact(self):
        from agent_hook_continuation import start_checkpoint
        from test_agent_work_continuity import RetainedWorkSummaryTests

        fixture = RetainedWorkSummaryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        required = contract(gate="prior-only")
        fixture.source.checkpoint("decision", work={"requirements": required})
        target = fixture.target
        target.preflight["route"] = {**target.preflight["route"], "lifecycle_version": 2}
        fixture.write_preflight(target)
        args = SimpleNamespace(project=target.project, command="task")
        with patch("agent_hook_continuation.run_binding_path", return_value=target.binding_path):
            kind, work = start_checkpoint(args)
        target.checkpoint(kind, work=work)
        self.assertEqual(required, target.packet()["work"].get("requirements"))
        self.assertTrue(work_completion_failures(target.project, target.binding_path))
        (target.project / "plan.md").write_text("Observed fixture plan\n")
        self.assertTrue(work_completion_failures(target.project, target.binding_path))
        # A route change keeps the requirement but permits explicit revision
        # to a current observing gate, without losing its stable ID.
        target.checkpoint("decision", work={"requirements": contract(2, gate="verify")})
        self.assertEqual(required, fixture.source.packet()["work"]["requirements"])
        self.assertTrue(work_completion_failures(target.project, target.binding_path))
        record_gate_evidence(evidence_path=target.binding_path, preflight=target.preflight,
            gate="verify", status="SUCCESS", evidence="Observed current action fixture plan")
        self.assertEqual([], work_completion_failures(target.project, target.binding_path))

    def test_revision_changes_preserve_ids_and_atomic_prior_checkpoint(self):
        self.checkpoint({"requirements": contract(gate="verify")})
        path = self.run.evidence.parent / "continuation.json"
        original = path.read_bytes()
        for changed in (contract(gate="verify", owner="changed"), contract(2, id="r2", gate="verify")):
            with self.assertRaises(ValueError): self.checkpoint({"requirements": changed})
            self.assertEqual(original, path.read_bytes())
        self.checkpoint({"requirements": contract(2, owner="changed", gate="verify")})
        self.assertEqual(2, json.loads(path.read_text())["work"]["requirements"]["revision"])

    def test_long_history_projects_metadata_without_hiding_latest_failures(self):
        self.checkpoint({"requirements": contract(gate="verify")})
        (self.run.project / "plan.md").write_text("Delivered\n")
        for _ in range(129):
            record_gate_evidence(evidence_path=self.run.evidence, preflight=self.run.binding,
                gate="verify", status="SUCCESS", evidence="Observed valid artifact verification")
        self.assertEqual([], work_completion_failures(self.run.project, self.run.evidence))
        rows = [{"gate": "verify", "status": "SUCCESS", "evidence": "x" * 16384} for _ in range(129)]
        self.assertGreater(len(json.dumps(rows)), 1024 * 1024)
        with patch("agent_gate_evidence.read_gate_evidence_ledger", return_value={"entries": rows}):
            self.assertEqual([], work_completion_failures(self.run.project, self.run.evidence))
            rows.append({"gate": "verify", "status": "FAIL"})
            self.assertIn("observing gate", work_completion_failures(self.run.project, self.run.evidence)[0])
            rows[-1] = None
            self.assertIn("unavailable", work_completion_failures(self.run.project, self.run.evidence)[0])

    def test_empty_artifact_outcome_and_oversized_diagnostic_end_to_end(self):
        self.checkpoint({"requirements": contract(gate="verify", artifacts=[])})
        record_gate_evidence(evidence_path=self.run.evidence, preflight=self.run.binding,
            gate="verify", status="SUCCESS", evidence="Observed non-file outcome verification")
        self.assertEqual([], work_completion_failures(self.run.project, self.run.evidence))
        paths = ["one.bin", "two.bin", "three.bin"]
        for name in paths:
            with (self.run.project / name).open("wb") as stream:
                stream.truncate(11 * 1024 * 1024)
        self.checkpoint({"requirements": contract(2, gate="verify", artifacts=paths)})
        self.assertIn("32 MiB total limit", work_completion_failures(self.run.project, self.run.evidence)[0])

    def test_real_finish_cli_cannot_close_a_missing_requirement_artifact(self):
        self.checkpoint({"requirements": contract(gate="verify")})
        result = subprocess.run([sys.executable, "-B", str(PROJECT / "scripts/agent-hook.py"), "finish",
            "--project", str(self.run.project), "--rules", str(self.run.project), "--evidence", str(self.run.evidence)],
            env={**os.environ, "CODEX_THREAD_ID": "bound-session"}, capture_output=True, text=True, timeout=10)
        self.assertEqual(3, result.returncode, result.stdout + result.stderr)
        self.assertIn("delivery is still pending", result.stdout)
        self.assertIn("requirement r1", result.stdout)
        self.assertNotEqual("completed", self.run.state())
        self.assertFalse(list(self.run.evidence.parent.glob("finish.json")))

    def test_checkpoint_cli_records_requirements(self):
        command = [sys.executable, "-B", str(PROJECT / "scripts/agent-hook.py"), "checkpoint",
            "--project", str(self.run.project), "--rules", str(self.run.project), "--evidence", str(self.run.evidence),
            "--checkpoint-kind", "decision", "--phase", "acting",
            "--work-json", json.dumps({"requirements": contract(gate="verify")})]
        for backend, code in (("python", 1), ("auto", 0)):
            with self.subTest(backend=backend):
                result = subprocess.run(command, env={**os.environ, "CODEX_THREAD_ID": "bound-session",
                    "MORU_LAUNCHER_BACKEND": backend}, capture_output=True, text=True, timeout=20)
                self.assertEqual(bool(code), bool(result.returncode), result.stdout + result.stderr)
                work = json.loads((self.run.evidence.parent / "continuation.json").read_text())["work"]
                self.assertEqual(not code, "requirements" in work)

    def test_python_scopes_keep_decisions_without_a_python_owner(self):
        from support.lifecycle_probes import LifecycleProbe
        from support.native_probe_transport import NativeProbe

        entry = {"gate": "tests", "status": "SUCCESS", "fields": {"check": "echo passed", "result": "1 test passed"}}
        for command in ("gate", "gate-batch", "finish"):
            with self.subTest(command=command), LifecycleProbe.scope(command):
                self.assertEqual(1, len(quality_notes([entry])))
                self.assertTrue(NativeProbe.suppressed())
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            self.assertEqual([], quality_notes([entry]))

    def test_legacy_contract_and_native_unavailable_remain_honest(self):
        self.assertEqual([], work_completion_failures(self.run.project, self.run.evidence))
        self.checkpoint({"requirements": contract(gate="verify")})
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            self.assertIn("unavailable", work_completion_failures(self.run.project, self.run.evidence)[0])
            with self.assertRaises(ValueError): self.checkpoint({"requirements": contract(2, gate="verify")})

    def test_closed_contract_depth_does_not_relax_other_packet_fields(self):
        path = self.run.evidence.parent / "continuation.json"
        packet = json.loads(path.read_text())
        packet["work"]["requirements"] = contract(gate="verify")
        self.assertEqual([], validate_continuation_packet(packet))
        packet["work"]["objective"] = [[[[["too deep"]]]]]
        self.assertIn("depth_exceeded", [v["rule"] for v in validate_continuation_packet(packet)])

    def test_gate_and_batch_surface_native_warnings_without_an_extra_gate(self):
        entry = {"gate": "tests", "status": "SUCCESS", "fields": {"check": "echo passed", "result": "1 test passed"}}
        warning, = quality_notes([entry])
        self.assertIn("fixed-output", warning)
        self.assertIn("quality warning", warning)
        self.assertNotIn("echo passed", warning)
        observed = {**entry, "fields": {"check": "python3 -m unittest test_example", "result": "1 test passed"}}
        self.assertEqual([], quality_notes([observed]))
        args = SimpleNamespace(field=["check=echo passed", "result=1 test passed"],
                               gate_record=[json.dumps(entry)], gate_json=None,
                               gate_name="tests", gate_evidence="", source="runtime", status="SUCCESS",
                               output=None, repair_cycle=0, project=self.run.project,
                               evidence=self.run.evidence)

        # Exercise both real argument parsers up to the ledger write.
        def recorded(args, records, **kwargs):
            return records

        for hook in (hooks.gate_hook, hooks.gate_batch_hook):
            with self.subTest(hook=hook.__name__), \
                 patch.object(hooks, "record_hook_gate_batch", side_effect=recorded) as record, \
                 patch.object(hooks, "_auto_bridge_retrospective_if_needed", return_value=[]), \
                 patch.object(hooks, "finish_with_result", return_value=0) as finish:
                self.assertEqual(0, hook(args))
                record.assert_called_once()
                self.assertEqual(["tests"], [row["gate"] for row in record.call_args.args[1]])
                self.assertTrue(finish.call_args.args[1])
                self.assertEqual(1, finish.call_args.args[2].count(warning))

    def test_progress_is_session_bound_and_does_not_grant_more_continuations(self):
        from agent_stop_continuation import continuation_reason
        self.checkpoint({"remaining_work": [{"checkpoint": "verify", "action": "Check the result"}]})
        payload = {"session_id": "bound-session"}
        for _ in range(2):
            self.assertNotIn("three Stop", continuation_reason(payload, "codex", self.run.project, self.run.evidence))
        reason = continuation_reason(payload, "codex", self.run.project, self.run.evidence)
        self.assertIn("three Stop", reason)
        self.assertIn("one per turn", reason)
        self.assertIsNone(continuation_reason({**payload, "stop_hook_active": True}, "codex", self.run.project, self.run.evidence))
        work = json.loads((self.run.evidence.parent / "continuation.json").read_text())["work"]
        self.assertEqual("", progress_note(self.run.project, self.run.evidence, work, {"runtime": "codex", "session_id": "other"}))
        self.assertNotEqual("completed", self.run.state())

    def test_progress_lock_contention_and_symlinks_never_hold_stop_or_change_data(self):
        work = {"remaining_work": [{"checkpoint": "verify", "action": "Check"}], "blockers": []}
        identity = {"runtime": "codex", "session_id": "bound-session"}
        self.assertEqual("", progress_note(self.run.project, self.run.evidence, work, identity))
        path = next(self.run.evidence.parent.glob("completion-progress-*.json"))
        original = path.read_bytes()
        lock = path.with_name("." + path.name + ".lock")
        code = ("import json,sys; from pathlib import Path; from agent_completion_checks import progress_note; "
                "v=json.load(sys.stdin); print(progress_note(Path(v['project']),Path(v['evidence']),v['work'],v['identity']))")
        payload = {"project": str(self.run.project), "evidence": str(self.run.evidence), "work": work, "identity": identity}
        with lock.open("a+b") as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = subprocess.run([sys.executable, "-B", "-c", code], input=json.dumps(payload).encode(),
                cwd=PROJECT, env={**os.environ, "PYTHONPATH": "scripts"}, capture_output=True, timeout=3)
        self.assertEqual((0, b"\n", b""), (result.returncode, result.stdout, result.stderr))
        self.assertEqual(original, path.read_bytes())
        lock.unlink()
        target = self.base / "outside-lock"
        target.write_text("unchanged")
        lock.symlink_to(target)
        self.assertEqual("", progress_note(self.run.project, self.run.evidence, work, identity))
        self.assertEqual("unchanged", target.read_text())
        self.assertEqual(original, path.read_bytes())

    def test_progress_state_special_files_and_invalid_bytes_never_hold_stop(self):
        work = {"remaining_work": [{"checkpoint": "verify", "action": "Check"}], "blockers": []}
        identity = {"runtime": "codex", "session_id": "bound-session"}
        progress_note(self.run.project, self.run.evidence, work, identity)
        path = next(self.run.evidence.parent.glob("completion-progress-*.json"))
        path.unlink()
        target = self.base / "outside-state"
        target.write_text("unchanged")
        code = ("import json,sys; from pathlib import Path; from agent_completion_checks import progress_note; "
                "v=json.load(sys.stdin); print(progress_note(Path(v['project']),Path(v['evidence']),v['work'],v['identity']))")
        payload = {"project": str(self.run.project), "evidence": str(self.run.evidence), "work": work, "identity": identity}
        for kind in ("fifo", "directory", "symlink", "oversized", "invalid_json"):
            with self.subTest(kind=kind):
                if kind == "fifo": os.mkfifo(path)
                elif kind == "directory": path.mkdir()
                elif kind == "symlink": path.symlink_to(target)
                else: path.write_bytes(b"x" * 4097 if kind == "oversized" else b"{broken")
                result = subprocess.run([sys.executable, "-B", "-c", code], input=json.dumps(payload).encode(),
                    cwd=PROJECT, env={**os.environ, "PYTHONPATH": "scripts"}, capture_output=True, timeout=3)
                self.assertEqual((0, b"\n", b""), (result.returncode, result.stdout, result.stderr))
                self.assertEqual("unchanged", target.read_text())
                if kind == "directory": path.rmdir()
                else: path.unlink()


if __name__ == "__main__":
    unittest.main()
