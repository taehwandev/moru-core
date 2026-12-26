from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import agent_exhaustive_record as recorder
import agent_exhaustive_scope as scope
from agent_exhaustive_scope import create_manifest, exhaustive_completion_failures, load_manifest


class ExhaustiveRecordTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        run = self.root / "run-1"
        run.mkdir()
        self.evidence = run / "preflight.json"
        self.evidence.write_text(json.dumps({"project": str(self.root)}), encoding="utf-8")
        create_manifest(self.evidence, kind="explicit", items=["wt-1", "wt-2", "wt-3", "wt-4"], batch_size=4)

    def cli(self, *args: str) -> tuple[int, str]:
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = recorder.main(["--evidence", str(self.evidence), *args])
        return code, out.getvalue() or err.getvalue()

    def test_finish_failure_names_the_command_and_the_command_resolves_every_item(self) -> None:
        failure = exhaustive_completion_failures(self.root, self.evidence)[0]
        self.assertIn(str(recorder.SCRIPT), failure)
        self.assertIn(f"--evidence {self.evidence}", failure)

        code, text = self.cli("--item", "wt-1", "--item", "wt-2", "--status", "verified_done")
        self.assertEqual(0, code)
        self.assertEqual({"recorded": 2, "counts": {"verified_done": 2, "unexamined": 2}}, json.loads(text))
        code, text = self.cli("--remaining", "preserved", "--reason", "another repo's worktree, outside this request")
        self.assertEqual(0, code)
        self.assertEqual({"verified_done": 2, "preserved": 2}, json.loads(text)["counts"])
        self.assertEqual("another repo's worktree, outside this request",
                         load_manifest(self.evidence)["items"]["wt-4"]["reason"])
        self.assertEqual([], exhaustive_completion_failures(self.root, self.evidence))

    def test_remaining_keeps_explicit_order_duplicates_and_all_unexamined_items(self) -> None:
        ids = ["z", "held", "a", "done", "y", "x"]
        create_manifest(self.evidence, kind="explicit", items=ids, batch_size=1)
        scope.record_item_status(self.evidence, "done", "verified_done")
        scope.record_item_status(self.evidence, "held", "blocked", "private reason")
        with (patch.object(scope, "load_manifest", wraps=load_manifest) as reloads,
              patch.object(recorder, "record_item_status", wraps=scope.record_item_status) as write):
            code, output = self.cli("--item", "y", "--item", "a", "--item", "y",
                                    "--status", "verified_done", "--remaining", "preserved",
                                    "--reason", "outside this request")
        self.assertEqual(0, code, output)
        self.assertEqual({"recorded": 5, "counts": {"verified_done": 3, "blocked": 1, "preserved": 2}},
                         json.loads(output))
        self.assertEqual([call.args[1] for call in write.call_args_list], ["y", "a", "y", "z", "x"])
        self.assertEqual(reloads.call_count, write.call_count)
        self.assertEqual("private reason", load_manifest(self.evidence)["items"]["held"]["reason"])

    def test_small_remaining_and_explicit_only_calls(self) -> None:
        self.assertEqual(0, self.cli("--remaining", "blocked", "--reason", "waiting")[0])
        create_manifest(self.evidence, kind="explicit", items=list("abcdef"))
        self.assertEqual(0, self.cli("--item", "b", "--status", "verified_done")[0])

    def test_refuses_unknown_items_reasonless_preservation_and_empty_calls(self) -> None:
        for args in (("--item", "wt-9", "--status", "verified_done"), ("--remaining", "preserved"),
                     ("--item", "wt-1", "--status", "preserved"), ()):
            with self.subTest(args=args):
                self.assertEqual(1, self.cli(*args)[0])
        self.assertEqual("unexamined", load_manifest(self.evidence)["items"]["wt-1"]["status"])
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            recorder.main(["--evidence", str(self.evidence), "--item", "wt-1"])


if __name__ == "__main__":
    unittest.main()
