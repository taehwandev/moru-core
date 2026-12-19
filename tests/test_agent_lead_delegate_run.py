"""`delegate --runtime` carries a checked sub request; the brief-only form stays as it was."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_sub_run as sub  # noqa: E402


class DelegateRunTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        self.hq = self.project / ".moru" / "hq"
        (self.hq / "lead-inbox").mkdir(parents=True)
        (self.hq / "lead-inbox" / "leadreq-a.json").write_text(json.dumps({"id": "leadreq-a", "request": "x"}))

    def delegate(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with patch.dict("os.environ", {}, clear=True), patch("sys.stdin", io.StringIO("brief")), \
                redirect_stdout(out), redirect_stderr(err):
            code = sub.main(["--project", str(self.project), "delegate", "--for", "leadreq-a", "--to", "control",
                             "--brief-file", "-", "--wait", "0", *extra])
        return code, err.getvalue()

    def payload(self):
        [path] = (self.hq / "delegations").glob("delreq-*.json")
        return json.loads(path.read_text())

    def test_runtime_and_effects_travel_with_the_delegation(self):
        code, _ = self.delegate("--runtime", "claude", "--requested-effect", "git_write",
                                "--approved-effect", "git_write", "--model", "opus")
        self.assertEqual(0, code)
        run = self.payload()["run"]
        self.assertEqual(("claude", "git_write", "git_write", "opus", "worktree"),
                         (run["runtime"], run["requestedEffect"], run["approvedEffect"], run["model"],
                          run["isolation"]))
        self.assertNotIn("reqId", run)
        self.assertFalse((self.hq / "sub-requests").exists())

    def test_a_widened_effect_writes_nothing(self):
        code, err = self.delegate("--runtime", "claude", "--requested-effect", "local_write",
                                  "--approved-effect", "external_write")
        self.assertEqual(1, code, err)
        self.assertFalse((self.hq / "delegations").exists())

    def test_the_brief_only_form_carries_no_run(self):
        self.assertEqual(0, self.delegate()[0])
        self.assertNotIn("run", self.payload())
        self.assertEqual(1, self.delegate("--model", "opus")[0])


if __name__ == "__main__":
    unittest.main()
