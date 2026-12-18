import hashlib
import json
import os
import runpy
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "schemas/hq-contract"
sys.path.insert(0, str(ROOT / "scripts"))
from agent_finish_evidence import core_version, write_run_finish
from agent_hq_report import emit_hq_report_for_finish
from support.stable_launcher import _launcher_script_text


class Contract(unittest.TestCase):
    def check(self, value, schema):
        if isinstance(schema, str):
            schema = json.loads((CONTRACT / (schema + ".schema.json")).read_text())
        types = {dict: "object", list: "array", str: "string", int: "integer",
                 bool: "boolean", type(None): "null"}
        if "type" in schema:
            self.assertIn(types[type(value)], schema["type"])
        if "const" in schema:
            self.assertIs(type(value), type(schema["const"]))
            self.assertEqual(value, schema["const"])
        if "enum" in schema:
            self.assertIn(value, schema["enum"])
        if isinstance(value, dict):
            self.assertFalse(set(schema.get("required", [])) - value.keys())
            props = schema.get("properties", {})
            if schema.get("additionalProperties") is False:
                self.assertFalse(value.keys() - props.keys())
            for key in value.keys() & props.keys():
                self.check(value[key], props[key])
        elif isinstance(value, list):
            self.assertLessEqual(len(value), schema.get("maxItems", len(value)))
            for item in value:
                self.check(item, schema["items"])
        elif isinstance(value, str):
            if "pattern" in schema:
                self.assertRegex(value, schema["pattern"])
            self.assertGreaterEqual(len(value), schema.get("minLength", 0))
            self.assertLessEqual(len(value), schema.get("maxLength", len(value)))
        elif type(value) is int:
            self.assertGreaterEqual(value, schema.get("minimum", value))

    def test_golden(self):
        folder = CONTRACT / "fixtures"
        expected = (folder / "SHA256SUMS").read_text().splitlines()
        files = sorted(folder.glob("*.json"))
        self.assertEqual(expected, [hashlib.sha256(p.read_bytes()).hexdigest() + "  " + p.name for p in files])
        for path in files:
            self.check(json.loads(path.read_bytes()), path.name.split(".")[0])

    @patch.dict(os.environ, {}, clear=True)
    def test_retry(self):
        with tempfile.TemporaryDirectory(dir=ROOT / ".moru") as tmp:
            project = Path(tmp)
            run = "abc12345"
            pre = {"agent_run_id": run}
            path = project / ".moru/runs" / run / "finish.json"
            report = project / ".moru/hq/reports/run.json"
            write_run_finish(lambda *_: None, None, project, pre, {}, [])
            self.assertIsNone(json.loads(path.read_bytes())["hq_run_id"])
            os.environ["MORU_HQ_ATTEMPT_RUN_ID"] = "run"
            for verdict in ("failed", "passed"):
                write_run_finish(lambda *_: None, None, project, pre, {"extra": 42}, ["missing"] if verdict == "failed" else [])
                data = json.loads(path.read_bytes())
                self.check(data, "finish-evidence")
                self.assertEqual((data["extra"], data["verdict"], data["hq_run_id"], data["core_version"]),
                                 (42, verdict, "run", core_version()))
                if verdict == "passed":
                    emit_hq_report_for_finish(project, pre, [])
                record = json.loads(report.read_bytes())
                self.check(record, "hq-report")
                self.assertEqual(record["status"], "finished" if verdict == "passed" else "failed")
                self.assertGreater(record["finishedAt"], 10**12)
                if verdict == "failed":
                    record["status"] = "decision_needed"
                    report.write_text(json.dumps(record))
                    write_run_finish(lambda *_: None, None, project, pre, {}, ["missing"])
                    self.assertEqual(json.loads(report.read_bytes()), record)

    @patch.dict(os.environ, {}, clear=True)
    def test_finish_without_dispatch_env_uses_the_registered_hq_run(self):
        with tempfile.TemporaryDirectory(dir=ROOT / ".moru") as tmp:
            project = Path(tmp)
            (project / ".moru").mkdir()
            (project / ".moru/run-registry.json").write_text(json.dumps({"runs": [
                {"run_id": "abc12345", "hq_run_id": "hqrun-mine"},
                {"run_id": "def12345", "hq_run_id": None},
                {"run_id": "bad12345", "hq_run_id": "../escape"},
            ]}))
            # Only the run's own safe record counts; another run's id is never borrowed.
            for run, expected in (("abc12345", "hqrun-mine"), ("def12345", None),
                                  ("bad12345", None), ("fff12345", None)):
                write_run_finish(lambda *_: None, None, project, {"agent_run_id": run}, {}, [])
                data = json.loads((project / ".moru/runs" / run / "finish.json").read_bytes())
                self.assertEqual(data["hq_run_id"], expected, run)

    @patch.dict(os.environ, {}, clear=True)
    def test_finish_check_writes_both_files(self):
        main = runpy.run_path(str(ROOT / "scripts/agent-finish-check.py"))["main"]
        with tempfile.TemporaryDirectory(dir=ROOT / ".moru") as tmp:
            project = Path(tmp)
            run = "12345678"
            folder = project / ".moru/runs" / run
            folder.mkdir(parents=True)
            evidence = folder / "preflight.json"
            pre = {"agent_run_id": run, "hq_run_id": "attempt"}
            evidence.write_text(json.dumps(pre))
            argv = ["finish", "--project", tmp, "--rules", tmp, "--evidence", str(evidence)]
            for errors in (["missing gate"], []):
                def gates(**kwargs):
                    kwargs["failures"].extend(errors)
                    return {}, {}, [], [], [], [], False

                def skip(*args, **kwargs):
                    return None

                # Isolate gate execution and session side effects, keeping both writers real.
                overrides = dict.fromkeys([
                    "_apply_worker_evidence_boundary", "check_preflight_vibeguard",
                    "check_read_only_execution", "_revalidate_review_attestation_after_final_checks",
                    "revalidate_project_memory_closeout", "record_session_finished",
                    "print_result", "resolve_fixed_lesson",
                ], skip)
                overrides.update(
                    _evaluate_route_gates=gates, read_preflight=lambda *a, **kw: pre,
                    run_final_checks=lambda *a, **kw: ({}, {}, {}, "Ready"),
                    process_closeout_learning=lambda **kw: (False, {}, []),
                    _report_finish_failures=lambda **kw: int(bool(kw["failures"])),
                )
                with patch.object(sys, "argv", argv), patch.dict(main.__globals__, overrides):
                    self.assertEqual(main(), int(bool(errors)))
                legacy = json.loads((project / ".moru/finish.json").read_bytes())
                data = json.loads((folder / "finish.json").read_bytes())
                self.check(data, "finish-evidence")
                self.assertEqual(legacy["failures"], errors)
                self.assertNotIn("verdict", legacy)
                self.assertEqual({k: data[k] for k in legacy}, legacy)
                report = json.loads((project / ".moru/hq/reports/attempt.json").read_bytes())
                self.check(report, "hq-report")
                self.assertEqual(report["status"], "failed" if errors else "finished")

    def test_version(self):
        with tempfile.TemporaryDirectory(dir=ROOT / ".moru") as tmp:
            launcher = Path(tmp) / "moru-hook"
            launcher.write_text(_launcher_script_text())
            launcher.chmod(0o700)
            for cmd in ([launcher], [sys.executable, ROOT / "scripts/agent-hook.py"]):
                version = subprocess.check_output([*cmd, "--version"], text=True,
                                                  env=dict(os.environ, MORU_HOME=str(ROOT)))
                self.assertEqual(version.strip(), core_version())
                print(cmd[-1].name, "--version", version.strip())
        with patch("subprocess.check_output", return_value="v26.50.0\n26.51.1\n26.51.10\nother"):
            self.assertEqual(core_version(), "26.51.10")
