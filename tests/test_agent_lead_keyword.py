from __future__ import annotations

import io
import json
import os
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
import agy_hook_adapter as agy_adapter  # noqa: E402
import agy_hook_state  # noqa: E402
import grok_hook_adapter as grok_adapter  # noqa: E402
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

    def test_first_full_then_short_repeat_then_redeliver_on_context_change(self) -> None:
        ctx = self.project / ".moru" / "hq" / "lead-context.json"
        ctx.write_text(json.dumps({"schema": 1, "groupBrief": '그룹 "keyflow" 멤버: core=keyflow(베이스), cli=keyflow-cli'}),
                       encoding="utf-8")

        first = lead.deliver_lead_guidance(self.project, "sess-1", "[moru:lead keyflow] leadreq-1")
        self.assertIn("# Project Lead Playbook", first)
        self.assertIn('그룹 "keyflow" 멤버: core=keyflow(베이스), cli=keyflow-cli', first)
        self.assertIn("Open request: leadreq-1", first)
        self.assertIn(f"--project {self.project} inbox", first)
        self.assertNotIn("## Verification", first)
        self.assertNotIn("<MORU_ROOT>", first)

        second = lead.deliver_lead_guidance(self.project, "sess-1", "[moru:lead keyflow] leadreq-2 +1")
        self.assertNotIn("# Project Lead Playbook", second)
        self.assertIn("Moru project-lead: unchanged since this session already received it (digest ", second)
        self.assertIn("leadreq-2 (+1 more)", second)
        self.assertIn(f"--project {self.project} inbox", second)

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

    def test_claude_workflow_hook_injects_once_then_short_line_and_skips_non_keyword(self) -> None:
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
        self.assertNotIn("# Project Lead Playbook", second)
        self.assertIn("Moru project-lead: unchanged since this session already received it (digest ", second)
        self.assertIn("leadreq-c2", second)
        self.assertIn(f"--project {self.project} inbox", second)

        plain = run_claude("Explain this function", session_id="claude-s2")
        self.assertNotIn("Project Lead Playbook", plain)
        self.assertNotIn("Moru project-lead:", plain)

    def test_agy_adapter_injects_once_then_short_line_even_when_route_unchanged(self) -> None:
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
            second_msg = second["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertNotIn("# Project Lead Playbook", second_msg)
            self.assertIn("Moru project-lead: unchanged since this session already received it (digest ", second_msg)
            self.assertIn("leadreq-a2", second_msg)
            self.assertIn(f"--project {self.project} inbox", second_msg)

            plain = agy_adapter.pre_invocation({
                "conversationId": "agy-s2", "workspacePaths": [str(self.project)],
                "lastUserInput": "Just explain README",
            })
            plain_msg = plain["injectSteps"][0]["systemMessage"]["systemMessage"] if plain.get("injectSteps") else ""
            self.assertNotIn("Project Lead Playbook", plain_msg)
            self.assertNotIn("Moru project-lead:", plain_msg)

    def test_grok_adapter_injects_once_then_short_line_even_when_route_unchanged(self) -> None:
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
            second_ctx = grok_adapter.pre_tool({
                "sessionId": "grok-s1", "cwd": str(self.project), "toolName": "read_file", "toolInput": {},
            })["hookSpecificOutput"]["additionalContext"]
            self.assertNotIn("# Project Lead Playbook", second_ctx)
            self.assertIn("Moru project-lead: unchanged since this session already received it (digest ", second_ctx)
            self.assertIn("leadreq-g2", second_ctx)
            self.assertIn(f"--project {self.project} inbox", second_ctx)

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

    def test_codex_mailbox_hook_injects_once_then_short_line_and_claude_does_not_duplicate(self) -> None:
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

        second = json.loads(run_mailbox("codex", "codex-s1", "[moru:lead keyflow] leadreq-x2"))
        second_ctx = second["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("# Project Lead Playbook", second_ctx)
        self.assertIn("Moru project-lead: unchanged since this session already received it (digest ", second_ctx)
        self.assertIn("leadreq-x2", second_ctx)
        self.assertIn(f"--project {self.project} inbox", second_ctx)

        self.assertEqual("", run_mailbox("codex", "codex-s2", "normal prompt"))
        self.assertEqual("", run_mailbox("claude", "claude-s3", "[moru:lead keyflow] leadreq-x3"))


if __name__ == "__main__":
    unittest.main()
