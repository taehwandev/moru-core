"""Exercise the release ingress with a Python trap and isolated session metadata."""
import hashlib
import json
import sqlite3
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import test_native_agy_stop as agy
import test_native_gate_lifecycle as gate
from native_session_profiles import PROFILES, profile
import test_native_prompt_submit as submit
from native_stop_support import markers, seed_stop
from support.launcher_python import LAUNCHER_SCRIPT


def trap(directory):
    path = directory / "python3"
    path.write_text('#!/bin/sh\necho called >> "$HOME/calls"\nexit 91\n')
    path.chmod(0o700)


def cases(project, base):
    root = str(project)
    session = dict(cwd=root, session_id="synthetic-mailbox")
    bash = dict(session, tool_name="Bash", tool_input={"command": "git status --short"})
    for runtime in ("claude", "codex"):
        yield f"{runtime}-pretool-gate", bash
        yield f"{runtime}-stop-gate", dict(session, session_id="synthetic-stop")
        yield f"mailbox-hook deliver --runtime {runtime}", session
        yield f"mailbox-hook ack --runtime {runtime}", session
    yield "claude-continuation-hook", dict(bash, hook_event_name="PostToolUse")
    yield "claude-pretool-scope-firewall", bash
    yield "agy-hook pre-tool", {"toolCall": {"name": "view_file", "args": {"AbsolutePath": "a"}}}
    yield "grok-hook pre-tool", {"tool_name": "grep", "session_id": "sid"}
    yield "muse-hook pre-tool", dict(hook_event_name="PreToolUse", tool_name="Read", tool_input={"path":"a"})
    yield "agent-mailbox status --project . --runtime claude --json", {}
    yield "agent-os-status --project .", {}
    yield "agent-os-status --native-probe --project .", {}
    yield "project-discover --native-probe --request inspect --cwd . --format=json", {}
    yield "next --project . --format json", b""
    yield "--wikimap-search-probe update-v1", dict(root=root)
    yield "agent-finish-status --project .", {}
    for runtime in ("claude", "agy", "grok"):
        yield f"{runtime}-statusline", dict(model="Example", cwd=root)
    yield "--setup-probe codex-status-line-plan", {}
    yield "--shell-run-v1 run . profile 10 1 /usr/bin/true", {}
    yield "--unittest-admission /usr/bin/true", b"\x01"
    yield "--completion-probe finish-test-gate-validate", dict(evidence=gate.GATE[6],
        fields=dict(check="python3 -m unittest test_parser", result="4 tests passed"))
    yield "--completion-probe unittest-named-validate", dict(directory=root, selectors=["test_parser"],
        source_suffixes=[".py"], other_suffixes=[".pyc"])
    yield "--completion-probe hq-sub-run-inbox-show", dict(project=root, session="lead", itemId="a")
    for operation in ("handoffs", "runs-for"):
        yield f"--completion-probe hq-sub-run-{operation}", dict(project=root, itemId="leadreq-empty")
    yield "--completion-probe hq-sub-run-status", dict(project=root, kind="run", key="a", statusSchema=1)
    yield "--completion-probe hq-sub-run-inbox", dict(project=root, session="session")
    yield "--completion-probe hq-sub-run-keep-exclusions", dict(project=root, names=[f"r{i}.done.json" for i in range(64)])
    yield "--registry-read-probe active", dict(state_dir=str(project / ".moru"), states=["running"],
        legacy_key="legacy", evidence_key="key", legacy_default=False, evidence_name="preflight.json")
    yield "--cards-write-probe bootstrap", dict(values=[], foreign_keys=False)
    yield "--cards-probe list", dict(repo="a"*24, include_settled=False)
    yield "--overhead-probe format", dict(report_json="{}", format="json")
    yield "--review-packet-probe unified-diff", dict(old=["a"], new=["b"], before="a", after="b")
    yield "--decision-cache-probe cache-write-support", {}
    yield "--workflow-query-probe surface-rules-schema", dict(payload={}, groups=[])
    yield "--doc-transcript-probe reuse-current", dict(path=str(base / ".moru/runs" / ("a"*32) / "preflight.json"), project_docs=False)
    yield "--memory-probe blob", dict(root=root, tracked=False, path="AGENTS.md", stdin_eof=True,
                                      unicode=unicodedata.unidata_version, encoding="utf-8")
    yield "--finish-context-usage-probe rollout.jsonl", {}
    yield "--goal-rollout-usage-probe rollout.jsonl review", {}


@unittest.skipUnless(sys.platform == "darwin" and gate.BIN.is_file(), "needs macOS release launcher")
class Profiles(unittest.TestCase):
    def test_entries(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            home = base / "home"
            entry = home / ".moru/bin/moru-hook"
            entry.parent.mkdir(parents=True)
            entry.write_text(LAUNCHER_SCRIPT)
            entry.chmod(0o755)
            (home / ".moru/moru-root").write_text(str(gate.ROOT))
            project = base / "project"
            (project / ".moru").mkdir(parents=True)
            (project / "AGENTS.md").write_text("uses moru-hook\n")
            (project / "rollout.jsonl").write_text('{"type":"event_msg","payload":{"type":"task_started","turn_id":"a"}}\n')
            with patch.dict(os.environ, {"PATH": os.environ["PATH"], "HOME": str(home)}, clear=True):
                subprocess.run(["git", "init", "-q"], cwd=project, check=True)
                seed_stop(entry, base, project)
            markers(project)
            (project / ".git/info/exclude").write_text(".moru/\nAGENTS.md\nrollout.jsonl\ntest_parser.py\n")
            (project / ".moru/cache").mkdir(exist_ok=True)
            (project / "test_parser.py").touch()
            inbox = project / ".moru/hq/lead-inbox"
            inbox.mkdir(parents=True)
            (inbox / "a.json").write_text('{"id":"a","source":"direct","request":"test"}')
            (inbox / ".a.hq.json").write_text('{"sessionId":"lead"}')
            (base / "state/work-cards").mkdir(parents=True, exist_ok=True)
            sqlite3.connect(base / "state/work-cards/cards.sqlite3").close()
            evidence = base / ".moru/runs" / ("a"*32) / "preflight.json"
            evidence.parent.mkdir(parents=True)
            evidence.write_text(json.dumps(dict(project=str(base), runtime_session=dict(runtime="codex", session_id="a"))))
            status = project / ".moru/hq/runs/a/status.json"
            status.parent.mkdir(parents=True)
            status.write_text('{"runId":"a","state":"paused"}')
            tools = base / "tools"
            tools.mkdir()
            for tool in ("git", "ps"):
                (tools / tool).symlink_to(shutil.which(tool))
            trap(tools)
            env = dict(HOME=str(home), PATH=str(tools), MORU_STATE_HOME=str(base / "state"), PYTHONUTF8="1")
            for command, payload in cases(project, base):
                raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                for name in ["baseline", *PROFILES]:
                    extra = {} if name == "baseline" else profile(name, project, "synthetic-mailbox")
                    with self.subTest(command=command, profile=name):
                        if command in ("claude-statusline", "agy-statusline"):
                            extra["MORU_STATUSLINE"] = "1"
                        (home / "calls").unlink(missing_ok=True)
                        result = subprocess.run([gate.BIN, entry, *command.split()], cwd=project, input=raw,
                            capture_output=True, env={**env, **extra}, timeout=10)
                        self.assertEqual(0, result.returncode, result.stderr)
                        if command.startswith("--wikimap-search-probe"):
                            # Pinned upstream execution is required. A launcher
                            # fallback would exit 91 instead of wrapping the result.
                            self.assertEqual(91, json.loads(result.stdout)["code"])
                            self.assertEqual("called\n", (home / "calls").read_text())
                        else:
                            self.assertFalse((home / "calls").exists())

    def test_agy(self):
        with patch.dict(os.environ, {"PATH": os.environ["PATH"], "MORU_TEST_NATIVE_LAUNCHER": str(gate.BIN)}, clear=True):
            fixture = agy.AgyStopTests()
            self.addCleanup(fixture.doCleanups)
            fixture.setUp()
            case = fixture.case
            (case.agy / "sid.runtime_harness.digest").write_text(hashlib.sha256(b"fixture").hexdigest())
            for event, payload in (("pre-invocation", case.step), ("stop", fixture.args[2])):
                if event == "stop":
                    fixture.transcript(fixture.plan, fixture.task)
                for name in PROFILES:
                    with self.subTest(event=event, profile=name):
                        extra = profile(name, case.project, "sid")
                        result = case.invoke("agy-hook", event, payload, PATH=str(case.trap), **extra)
                        self.assertEqual((0, b"{}\n", b""), result)
                        self.assertFalse((case.base / "home/calls").exists())

    def test_prompts(self):
        with patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True):
            with patch.object(submit, "require_launcher_binary", return_value=gate.BIN):
                submit.PromptFixture.setUpClass()
            self.addCleanup(submit.PromptFixture.doClassCleanups)
            for runtime in ("claude", "codex"):
                fixture = submit.PromptFixture()
                self.addCleanup(fixture.doCleanups)
                fixture.setUp()
                fixture.warm(runtime)
                for name in ["baseline", *PROFILES]:
                    with self.subTest(runtime=runtime, profile=name):
                        extra = {} if name == "baseline" else profile(name, fixture.project, submit.SESSION)
                        with patch.dict(fixture.env, extra):
                            self.assertEqual((0, b"", b""), fixture.call(runtime, fixture.raw(), trap=True))
                        self.assertFalse((fixture.case / "calls").exists())

    def test_gate_parity(self):
        fixture = gate.NativeGate("test_claude_parity")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        trap(Path(fixture.path))
        other = fixture.project.parent / "other"
        other.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=other, env=fixture.env, check=True)
        for key in ("GIT_EDITOR", "MORU_CORE_ROOT", "MORU_HOOK_SOFT_FAIL",
                    "MORU_HQ_OWNER_APP_PID", "MORU_HQ_PREVIOUS_LEDGER_STATE"):
            for value in ("", str(other), "다른 편집기 😀"):
                with self.subTest(key=key, value=value), patch.dict(fixture.env, {key: value}):
                    fixture.restore()
                    fixture.compare(gate.GATE)
                    fixture.compare(gate.BATCH)
        for key in ("GIT_DIR", "GIT_CONFIG_COUNT", "MORU_UNKNOWN"):
            for args in (gate.GATE, gate.BATCH):
                with self.subTest(key=key, command=args[0]):
                    before = fixture.snapshot()
                    extra = profile("claude-shell-app", fixture.project, gate.SESSION)
                    extra[key] = "1"
                    result = fixture.native(args, **extra)
                    self.assertEqual((91, "", ""), (result.returncode, result.stdout, result.stderr))
                    self.assertEqual(before, fixture.snapshot())

    def test_gates(self):
        for runtime in ("claude", "codex", "agy"):
            fixture = gate.NativeGate("test_parity" if runtime == "codex" else f"test_{runtime}_parity")
            self.addCleanup(fixture.doCleanups)
            fixture.setUp()
            trap(Path(fixture.path))
            for name in PROFILES:
                if name.startswith(runtime):
                    for args in (gate.GATE, gate.BATCH):
                        with self.subTest(command=args[0], profile=name):
                            fixture.restore()
                            result = fixture.native(args, **profile(name, fixture.project, gate.SESSION))
                            self.assertEqual(0, result.returncode, result.stderr)


if __name__ == "__main__":
    unittest.main()
