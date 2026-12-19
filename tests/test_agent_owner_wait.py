"""`inbox-wait` records one owner item per question, for open or closed requests."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import agent_sub_run as sub  # noqa: E402


class OwnerWaitTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        self.item = sub.intake(self.project, "Ship the settings page")["id"]

    def run_cli(self, *args: str) -> tuple[int, dict]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = sub.main(["--project", str(self.project), "inbox-wait", "--id", self.item, *args])
        return code, json.loads(out.getvalue()) if code == 0 else {}

    def waits(self) -> list[Path]:
        folder = self.project / ".moru" / "hq" / "owner-waits"
        return sorted(p for p in folder.glob("wait-*.json") if not p.name.endswith(".resolved.json"))

    def test_records_question_once_and_cancels(self) -> None:
        args = ("--question", "Which layout?", "--option", "List", "--option", "Grid", "--why", "Blocks the page")
        code, first = self.run_cli(*args)
        self.assertEqual(code, 0)
        record = json.loads(self.waits()[0].read_text())
        self.assertEqual((record["id"], record["requestId"], record["kind"]), (first["waitId"], self.item, "decision"))
        self.assertEqual(record["options"], ["List", "Grid"])
        self.assertTrue(self.run_cli(*args)[1]["alreadyWaiting"])
        self.assertEqual(len(self.waits()), 1)
        self.assertEqual(self.run_cli("--cancel")[1]["cancelled"], [first["waitId"]])

    def test_closed_request_can_still_wait_and_unknown_is_refused(self) -> None:
        sub.mark_inbox_done(self.project, self.item, direct="answered", record_only=True)
        code, result = self.run_cli("--question", "Connect the Pixel", "--kind", "action", "--issue", "251")
        self.assertEqual((code, result["kind"]), (0, "action"))
        self.item = "leadreq-00000000-0000-4000-8000-000000000000"
        self.assertEqual(self.run_cli("--question", "x")[0], 1)

    def test_resolve_one_wait_by_number_then_id(self) -> None:
        first = self.run_cli("--question", "Which layout?")[1]["waitId"]
        second = self.run_cli("--question", "Ship now?")[1]["waitId"]
        folder = self.waits()[0].parent
        (folder / "numbers.json").write_text(json.dumps({"4": first, "5": second}))
        self.assertTrue(self.run_cli("--resolve", "4", "--answer", "List")[1]["resolved"])
        self.assertEqual(json.loads((folder / f"{first}.resolved.json").read_text())["answer"], "List")
        self.assertFalse((folder / f"{second}.resolved.json").exists())
        self.assertTrue(self.run_cli("--resolve", first)[1]["alreadyResolved"])
        self.assertTrue(self.run_cli("--question", "Which layout?")[1]["alreadyResolved"])
        self.assertEqual(len(self.waits()), 2)
        self.assertTrue(self.run_cli("--resolve", second)[1]["resolved"])


if __name__ == "__main__":
    unittest.main()
