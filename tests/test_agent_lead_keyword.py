from __future__ import annotations

import io
import json
import os
import shlex
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import agent_lead_keyword as lead  # noqa: E402
import agent_mailbox_hook as mailbox_hook  # noqa: E402
import agent_sub_run as sub  # noqa: E402
import agy_hook_adapter as agy_adapter  # noqa: E402
import agy_hook_state  # noqa: E402
import grok_hook_adapter as grok_adapter  # noqa: E402
import moru_project_leader as leader_gate  # noqa: E402
import workflow  # noqa: E402
from agent_mailbox_delivery import SessionDelivery  # noqa: E402
from workflow_route import resolve_docs  # noqa: E402


class LeadKeywordContractTests(unittest.TestCase):
    def test_format_and_parse_single_and_multiple_ids(self) -> None:
        single = lead.format_keyword("keyflow", "leadreq-abc")
        self.assertEqual("[moru:lead keyflow] leadreq-abc", single)
        self.assertEqual(lead.LeadKeyword("keyflow", "leadreq-abc", 0), lead.parse_keyword(single))

        multi = lead.format_keyword("keyflow", ["leadreq-1", "leadreq-2", "leadreq-3"])
        self.assertEqual("[moru:lead keyflow] leadreq-1 +2", multi)
        self.assertEqual(lead.LeadKeyword("keyflow", "leadreq-1", 2), lead.parse_keyword(multi))

    def test_non_keyword_returns_none_and_invalid_format_raises(self) -> None:
        self.assertIsNone(lead.parse_keyword("Fix the login bug"))
        self.assertIsNone(lead.parse_keyword(""))
        with self.assertRaises(ValueError):
            lead.format_keyword("bad id", "leadreq-1")
        with self.assertRaises(ValueError):
            lead.format_keyword("keyflow", [])


class LeadGuidanceDeliveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.project = self.root / "keyflow"
        (self.project / ".moru" / "hq").mkdir(parents=True)
        (self.project / ".git").mkdir()
        self.env = patch.dict(os.environ, {
            "MORU_STATE_HOME": str(self.root / "state"),
            "MORU_PROJECTS_REGISTRY": str(self.root / "projects.json"),
            "HOME": str(self.root / "home"),
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_first_full_then_silent_then_redeliver_on_context_change(self) -> None:
        ctx = self.project / ".moru" / "hq" / "lead-context.json"
        ctx.write_text(json.dumps({"schema": 1, "groupBrief": '그룹 "keyflow" 멤버: core=keyflow(베이스), cli=keyflow-cli'}),
                       encoding="utf-8")

        first = lead.deliver_lead_guidance(self.project, "sess-1", "[moru:lead keyflow] leadreq-1")
        self.assertIn("# Project Lead Playbook", first)
        self.assertIn('그룹 "keyflow" 멤버: core=keyflow(베이스), cli=keyflow-cli', first)
        self.assertIn("Open request: leadreq-1", first)
        self.assertIn("inbox show --id leadreq-1", first, "the wake names the one request to read")
        self.assertIn(f"--project {self.project} inbox", first)
        self.assertNotIn("## Verification", first)
        self.assertNotIn("<MORU_ROOT>", first)

        second = lead.deliver_lead_guidance(self.project, "sess-1", "[moru:lead keyflow] leadreq-2 +1")
        self.assertEqual("", second)

        # Updating lead-context.json changes the digest -> full guidance delivered again.
        ctx.write_text(json.dumps({"schema": 1, "groupBrief": '그룹 "keyflow" 멤버: core=keyflow(베이스), cli=keyflow-cli, web=keyflow-web'}),
                       encoding="utf-8")
        third = lead.deliver_lead_guidance(self.project, "sess-1", "[moru:lead keyflow] leadreq-3")
        self.assertIn("# Project Lead Playbook", third)
        self.assertIn("web=keyflow-web", third)

        # Non-keyword prompt gets nothing.
        self.assertEqual("", lead.deliver_lead_guidance(self.project, "sess-1", "normal prompt"))

    def test_registry_fallback_reads_group_members_without_lead_context_file(self) -> None:
        cli_repo = self.root / "keyflow-cli"
        cli_repo.mkdir()
        (self.root / "projects.json").write_text(json.dumps({
            "workspace_groups": [{
                "id": "keyflow",
                "lead_role": "core",
                "members": [
                    {"role": "core", "root": str(self.project)},
                    {"role": "cli", "root": str(cli_repo)},
                ],
            }]
        }), encoding="utf-8")
        first = lead.deliver_lead_guidance(self.project, "sess-reg", "[moru:lead keyflow] leadreq-9")
        self.assertIn('그룹 "keyflow" 멤버: core=keyflow(베이스), cli=keyflow-cli', first)


    def _owner(self, **overrides: object) -> None:
        owner = {"schema": 1, "kind": "leader", "state": "running", "sessionId": "leader-1", **overrides}
        (self.project / ".moru" / "hq" / "owner.json").write_text(json.dumps(owner), encoding="utf-8")

    def _direct(self, session_id: str = "rt-1", env_session: str = "leader-1") -> str:
        with patch.dict(os.environ, {"MORU_SESSION_ID": env_session}):
            return lead.deliver_lead_guidance(self.project, session_id, "응 진행해야지 당연히")

    def test_running_leader_gets_playbook_once_for_a_direct_instruction(self) -> None:
        self._owner()
        (self.project / ".moru" / "hq" / "lead-context.json").write_text(
            json.dumps({"schema": 1, "serviceId": "workshop-svc"}), encoding="utf-8")
        first = self._direct()
        self.assertIn("# Project Lead Playbook", first)
        self.assertIn("for `workshop-svc`", first)
        self.assertIn("intake --request-file -", first)
        self.assertIn("start --for <ID>", first)
        self.assertIn("do not ask again", first)
        self.assertNotIn("Open request:", first)
        self.assertEqual("", self._direct())

    def test_unified_hook_retries_lead_guidance_after_failed_output(self) -> None:
        import claude_prompt_hook

        self._owner()

        def route(_script, _args, raw, *_rest):
            return lead.deliver_lead_guidance(self.project, workflow.hook_session_id(raw), lead.hook_prompt(raw))

        def submit(prompt, output):
            raw = json.dumps({"cwd": str(self.project), "session_id": "rt-1", "prompt": prompt})
            with patch.object(sys, "stdin", io.StringIO(raw)), redirect_stdout(output):
                self.assertEqual(0, claude_prompt_hook.main())
            return output.getvalue()

        with patch.dict(os.environ, {"MORU_SESSION_ID": "leader-1"}), \
                patch("agent_inprocess.run_hook_script_inprocess", side_effect=route), \
                patch.object(claude_prompt_hook, "_mailbox_context", return_value=""):
            for prompt, failure, marker in (
                ("[moru:lead other] leadreq-1", "write", "Open request: leadreq-1"),
                ("응 진행해야지 당연히", "flush", "Direct instruction to this leader"),
            ):
                broken = io.StringIO()
                with patch.object(broken, failure, side_effect=OSError("closed")), self.assertRaises(OSError):
                    submit(prompt, broken)
                retry = submit(prompt, io.StringIO())
                self.assertIn(marker, retry)
                if failure == "flush":
                    self.assertNotIn("Project Lead Playbook", retry)
                self.assertEqual("", submit(prompt, io.StringIO()))

    def test_first_direct_instruction_after_hq_gets_only_the_scoped_note(self) -> None:
        self._owner()
        keyword = "[moru:lead other] leadreq-1"
        self.assertTrue(lead.deliver_lead_guidance(self.project, "rt-1", keyword))
        with patch.object(lead, "render_guidance", side_effect=AssertionError("already sent")):
            note = self._direct()
        self.assertIn("do not ask again", note)
        self.assertIn("intake --request-file -", note)
        self.assertIn("followup --run", note)
        self.assertIn("--requested-effect git_write --approved-effect git_write", note)
        self.assertIn("--no-madang-ticket", note)
        self.assertIn("paid", note)
        self.assertNotIn("Project Lead Playbook", note)
        self.assertNotIn("leadreq-1", note)
        self.assertEqual("", self._direct())
        self.assertEqual("", lead.deliver_lead_guidance(self.project, "rt-1", keyword))
        self.assertTrue(lead.deliver_lead_guidance(self.project, "rt-1", "[moru:lead changed] leadreq-2"))
        self.assertEqual("", self._direct(), "a playbook update must preserve the direct note marker")

    def test_hq_notices_do_not_consume_direct_guidance(self) -> None:
        self._owner()
        with patch.dict(os.environ, {"MORU_SESSION_ID": "leader-1"}):
            for prompt in ("[moru:result] read results", "HQ: 요청 leadreq-123 가 아직 열려 있어요."):
                notice = lead.deliver_lead_guidance(self.project, "rt-1", prompt)
                self.assertNotIn("Direct instruction to this leader", notice)
        self.assertIn("Direct instruction to this leader", self._direct())
        self.assertEqual("", self._direct())

    def test_local_commit_handoff_queues_one_scoped_request_and_keeps_leader_read_only(self) -> None:
        self._owner()
        env = {"MORU_SESSION_ID": "leader-1"}
        for cmd in ("git clone /example/source copy", "git commit --allow-empty -m init", "git push"):
            self.assertIsNotNone(leader_gate.denial("Bash", {"command": cmd}, env, self.project))
        note = lead._direct_instruction_note(self.project, ROOT)
        examples = note.split("`")[1::2]

        def queue(command: str, text: str) -> dict:
            self.assertIsNone(leader_gate.denial("Bash", {"command": command}, env, self.project))
            with patch.dict(os.environ, env), patch("sys.stdin", io.StringIO(text)), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(0, sub.main(shlex.split(command)[2:]))
            return json.loads(out.getvalue())

        item = queue(next(c for c in examples if " intake " in c), "Make a local empty commit. I will push.")
        start = next(c for c in examples if " start " in c).replace("<ID>", item["id"])
        flags = " ".join(c for c in examples if c.startswith("--"))
        queue(start.replace("<claude|codex|agy|grok>", "codex") + f" {flags} --wait 0", "Local commit only")
        record, = (self.project / ".moru/hq/sub-requests").glob("*.json")
        request = json.loads(record.read_text())
        self.assertEqual(item["id"], request["inboxId"])
        self.assertEqual(("git_write", "git_write"), (request["requestedEffect"], request["approvedEffect"]))
        self.assertIs(request["madangTicket"], False)
        self.assertFalse(request.get("allowRawAgents"))

    def test_non_leader_sessions_get_no_playbook_for_a_direct_instruction(self) -> None:
        self.assertEqual("", self._direct(), "no owner.json")
        self._owner()
        self.assertEqual("", self._direct(env_session="someone-else"))
        self.assertEqual("", self._direct(env_session=""))
        self._owner(state="stopped")
        self.assertEqual("", self._direct())


class RuntimeHookAdapterLeadInjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.project = self.root / "keyflow"
        (self.project / ".moru" / "hq").mkdir(parents=True)
        (self.project / ".git").mkdir()
        self.env = patch.dict(os.environ, {
            "MORU_STATE_HOME": str(self.root / "state"),
            "MORU_PROJECTS_REGISTRY": str(self.root / "projects.json"),
            "HOME": str(self.root / "home"),
            "MORU_LEAD_GUIDANCE_BY_ADAPTER": "",
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_claude_workflow_hook_injects_once_then_stays_silent_and_skips_non_keyword(self) -> None:
        route = resolve_docs("triage", None, [], advisory=True)

        def run_claude(prompt: str, session_id: str = "claude-s1") -> str:
            payload = json.dumps({"session_id": session_id, "cwd": str(self.project), "prompt": prompt})
            buf = io.StringIO()
            with redirect_stdout(buf):
                workflow._print_advisory_once(route, self.project, payload)
            return buf.getvalue()

        first = run_claude("[moru:lead keyflow] leadreq-c1")
        self.assertIn("# Project Lead Playbook", first)
        self.assertIn("leadreq-c1", first)

        second = run_claude("[moru:lead keyflow] leadreq-c2")
        self.assertEqual("", second)

        plain = run_claude("Explain this function", session_id="claude-s2")
        self.assertNotIn("Project Lead Playbook", plain)
        self.assertNotIn("Moru project-lead:", plain)

    def test_agy_adapter_injects_once_then_stays_silent_even_when_route_unchanged(self) -> None:
        marker_dir = self.root / "agy-markers"
        calls = {"route": 0}

        def fake_run(name, args, stdin, cwd, env=None):
            if name == "workflow.py":
                calls["route"] += 1
                self.assertEqual("1", (env or {}).get("MORU_LEAD_GUIDANCE_BY_ADAPTER"))
                if calls["route"] == 1:
                    return "# Moru Core Workflow Route\nCommand: `triage`"
                return "Moru workflow route `triage`: unchanged since this session already received it (digest abcdef123456)."
            return ""

        with patch.object(agy_hook_state, "MARKER_DIR", marker_dir), \
                patch.object(agy_adapter, "run_script", fake_run), \
                patch.object(agy_adapter, "_required_docs_steps", return_value=[]):
            first = agy_adapter.pre_invocation({
                "conversationId": "agy-s1", "workspacePaths": [str(self.project)],
                "lastUserInput": "[moru:lead keyflow] leadreq-a1",
            })
            first_msg = first["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("# Project Lead Playbook", first_msg)
            self.assertIn("leadreq-a1", first_msg)

            second = agy_adapter.pre_invocation({
                "conversationId": "agy-s1", "workspacePaths": [str(self.project)],
                "lastUserInput": "[moru:lead keyflow] leadreq-a2",
            })
            self.assertEqual({}, second)

            plain = agy_adapter.pre_invocation({
                "conversationId": "agy-s2", "workspacePaths": [str(self.project)],
                "lastUserInput": "Just explain README",
            })
            plain_msg = plain["injectSteps"][0]["systemMessage"]["systemMessage"] if plain.get("injectSteps") else ""
            self.assertNotIn("Project Lead Playbook", plain_msg)
            self.assertNotIn("Moru project-lead:", plain_msg)

    def test_grok_adapter_injects_once_then_stays_silent_even_when_route_unchanged(self) -> None:
        calls = {"route": 0}

        def fake_run(name, args, stdin, cwd, env=None):
            if name == "workflow.py":
                calls["route"] += 1
                self.assertEqual("1", (env or {}).get("MORU_LEAD_GUIDANCE_BY_ADAPTER"))
                if calls["route"] == 1:
                    return "# Moru Core Workflow Route\nCommand: `triage`"
                return "Moru workflow route `triage`: unchanged since this session already received it (digest abcdef123456)."
            return ""

        with patch.object(grok_adapter, "run_script", fake_run):
            grok_adapter.user_prompt_submit({
                "sessionId": "grok-s1", "cwd": str(self.project), "workspaceRoot": str(self.project),
                "prompt": "[moru:lead keyflow] leadreq-g1",
            })
            first_ctx = grok_adapter.pre_tool({
                "sessionId": "grok-s1", "cwd": str(self.project), "toolName": "read_file", "toolInput": {},
            })["hookSpecificOutput"]["additionalContext"]
            self.assertIn("# Project Lead Playbook", first_ctx)
            self.assertIn("leadreq-g1", first_ctx)

            grok_adapter.user_prompt_submit({
                "sessionId": "grok-s1", "cwd": str(self.project), "workspaceRoot": str(self.project),
                "prompt": "[moru:lead keyflow] leadreq-g2",
            })
            second_out = grok_adapter.pre_tool({
                "sessionId": "grok-s1", "cwd": str(self.project), "toolName": "read_file", "toolInput": {},
            })
            self.assertNotIn("hookSpecificOutput", second_out)

            grok_adapter.user_prompt_submit({
                "sessionId": "grok-s2", "cwd": str(self.project), "workspaceRoot": str(self.project),
                "prompt": "Just explain README",
            })
            plain_out = grok_adapter.pre_tool({
                "sessionId": "grok-s2", "cwd": str(self.project), "toolName": "read_file", "toolInput": {},
            })
            plain_ctx = plain_out.get("hookSpecificOutput", {}).get("additionalContext", "")
            self.assertNotIn("Project Lead Playbook", plain_ctx)
            self.assertNotIn("Moru project-lead:", plain_ctx)

    def test_codex_mailbox_hook_injects_once_then_stays_silent_and_claude_does_not_duplicate(self) -> None:
        guidance_file = self.root / "empty-guidance.md"
        guidance_file.write_text("# No continuity heading\n", encoding="utf-8")

        def run_mailbox(runtime: str, session_id: str, prompt: str) -> str:
            payload = {"session_id": session_id, "cwd": str(self.project), "prompt": prompt}
            buf = io.StringIO()
            with redirect_stdout(buf), \
                    patch.object(mailbox_hook, "_CONTINUITY_SOURCE", guidance_file, create=True), \
                    patch.object(mailbox_hook, "_delivery",
                                 lambda p, rt: SessionDelivery(self.project, rt, p["session_id"])):
                mailbox_hook.deliver(payload, runtime)
            return buf.getvalue()

        first = json.loads(run_mailbox("codex", "codex-s1", "[moru:lead keyflow] leadreq-x1"))
        first_ctx = first["hookSpecificOutput"]["additionalContext"]
        self.assertIn("# Project Lead Playbook", first_ctx)
        self.assertIn("leadreq-x1", first_ctx)

        self.assertEqual("", run_mailbox("codex", "codex-s1", "[moru:lead keyflow] leadreq-x2"))

        (self.project / ".moru" / "hq" / "owner.json").write_text(json.dumps({
            "schema": 1, "kind": "leader", "state": "running", "sessionId": "lead-session",
        }))
        with patch.dict(os.environ, {"MORU_SESSION_ID": "lead-session"}):
            direct = json.loads(run_mailbox("codex", "codex-s1", "Clone locally and commit. I'll push."))
            ctx = direct["hookSpecificOutput"]["additionalContext"]
            self.assertIn("do not ask again", ctx)
            self.assertIn("start --for <ID>", ctx)
            self.assertNotIn("# Project Lead Playbook", ctx)
            self.assertEqual("", run_mailbox("codex", "codex-s1", "continue"))

        self.assertEqual("", run_mailbox("codex", "codex-s2", "normal prompt"))
        self.assertEqual("", run_mailbox("claude", "claude-s3", "[moru:lead keyflow] leadreq-x3"))


if __name__ == "__main__":
    unittest.main()
