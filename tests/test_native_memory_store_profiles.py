"""Observe each command profile over a real native transport and compare the Python oracle."""

from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import agent_project_memory as memory
from native_pretool_support import environment, prepare
from support.native_probe_transport import NativeProbe


class MemoryStoreProfilesTests(unittest.TestCase):
    def test_six_profiles_and_legacy_fallback(self):
        with tempfile.TemporaryDirectory(prefix="memory-store-profiles-") as temporary:
            base = Path(temporary).resolve()
            launcher, project = prepare(base)
            self.assertTrue(launcher.with_name("moru-hook-native").is_file())
            with patch.dict(os.environ, environment(base), clear=True):
                self.check_profiles(project)

    def check_profiles(self, project):
        target = project / "evidence.txt"
        target.write_text("checked evidence\n", encoding="utf-8")
        subprocess.run(["git", "add", "evidence.txt"], cwd=project, check=True)
        subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "commit", "-qm", "fixture"], cwd=project, check=True)
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            old = memory._capture(project, body="한" * 165, source="source", scope="task", review_on="2099-12-31")
            new = memory._capture(project, body="new evidence", source="source", scope="task",
                                  review_on="2099-12-31", applies_when="condition", replaces=old["id"])
            expired = memory._capture(project, body="new evidence", source="source", scope="task",
                                      review_on="2099-12-31", not_when="exception")
            expired["review_on"] = "2000-01-01"
            expired["digest"] = memory._digest(expired)
            memory.atomic_write_json(memory._record_path(project, expired["id"]), expired)
            analysis = memory._capture(project, body="analysis evidence", source="checked", scope="analysis",
                                       review_on="2099-12-31", source_paths=("evidence.txt",),
                                       analysis_question="Which evidence?", analysis_context="Local fixture")
            store = memory.store_dir(project)
        (store / "broken.json").write_text("{")
        before = {path.name: path.read_bytes() for path in store.iterdir()}
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            expected_lines = memory.recall_lines(project, "task")
            expected_analysis = memory.recall_lines(project, "analysis")
        with patch.object(NativeProbe, "request", wraps=NativeProbe.request) as requested:
            self.assertEqual(expected_lines, memory.recall_lines(project, "task"))
        self.assertEqual(["store-context"], [call.args[1] for call in requested.call_args_list])
        self.assertEqual(expected_analysis, memory.recall_lines(project, "analysis"))
        self.assertIn("source_status", "".join(expected_analysis))
        profiles = [
            ("store-approve", ["approve", new["id"]]),
            ("store-history", ["history", old["id"]]),
            ("store-recall", ["recall", "--scope", "task", "--request", "evidence"]),
            ("store-analysis", ["recall", "--scope", "analysis", "--analysis-question",
                                "Which evidence?", "--analysis-context", "Local fixture"]),
            ("store-consolidate", ["consolidate", "--within-days", "30"]),
        ]
        for operation, args in profiles:
            with self.subTest(operation=operation):
                expected = self.cli(project, args, backend="python")
                observed = []
                request = NativeProbe.request

                def observe(protocol, name, payload):
                    result = request(protocol, name, payload)
                    if name == operation:
                        observed.append(result)
                    return result

                with patch.object(NativeProbe, "request", side_effect=observe):
                    self.assertEqual(expected, self.cli(project, args, backend="auto"))
                self.assertEqual(1, len(observed))
                self.assertIsNotNone(observed[0])
                with patch.object(NativeProbe, "request", side_effect=lambda protocol, name, packet:
                                  None if name == operation else request(protocol, name, packet)):
                    self.assertEqual(expected, self.cli(project, args, backend="auto"))
        self.assertIn(analysis["id"], self.cli(project, profiles[3][1], backend="auto"))
        target.write_text("changed evidence\n", encoding="utf-8")
        self.assertEqual("[]\n", self.cli(project, profiles[3][1], backend="auto"))
        records = [old, new]
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = memory._recall_lines_reference(project, "task", records=records)
        with patch.object(NativeProbe, "request", wraps=NativeProbe.request) as requested:
            self.assertEqual(expected, memory.recall_lines(project, "task", records=records))
        protocol, operation, packet = requested.call_args.args
        self.assertEqual("recall-context", operation)
        self.assertEqual({"lines": expected[1:]}, NativeProbe.request(protocol, operation, packet))
        self.assertEqual(before, {path.name: path.read_bytes() for path in store.iterdir()})

    def cli(self, project, args, *, backend):
        output = StringIO()
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": backend}), redirect_stdout(output):
            self.assertEqual(0, memory._main(["--project", str(project), *args]))
        return output.getvalue()
