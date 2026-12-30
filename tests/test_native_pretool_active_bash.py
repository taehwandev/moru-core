"""Compare active Bash calls via both generated launchers, including exact replay and state."""
import fcntl
import json
import os
import shutil
import unittest

import test_native_pretool_edits as edits
from native_pretool_support import request
from support.native_source_inputs import pretool_contract


COMMAND = "python3 scripts/report.py"


def checkout(case, runtime):
    gate = edits.NativePretoolEdits()
    case.addCleanup(gate.doCleanups)
    gate.setUp()
    gate.required()
    gate.admit(runtime)
    script = gate.project / "scripts/report.py"
    script.parent.mkdir()
    script.write_text("raise AssertionError('classification must not execute this file')\n")
    return gate


def bash(gate, command=COMMAND, **fields):
    return request(gate.project, command, hook_event_name="PreToolUse", **fields)


class ActiveBashTests(unittest.TestCase):
    def test_active_claude_creates_then_refreshes_records_without_python(self):
        gate = checkout(self, "claude")
        gate.effects(bash(gate))
        self.assertEqual(b"", gate.edited.read_bytes())
        self.assertEqual(str(gate.project) + "\n", gate.index.read_text())
        os.utime(gate.edited, (1, 1))
        gate.effects(bash(gate))
        self.assertGreater(gate.edited.stat().st_mtime, 1)
        self.assertFalse(gate.budget.exists())

    def test_codex_linked_worktree_and_exact_transcript(self):
        gate = checkout(self, "codex")
        marker = gate.project / ".git"
        common = gate.base / "common"
        marker.rename(common)
        git = common / "worktrees/topic"
        git.mkdir(parents=True)
        marker.write_text(f"gitdir: {git}\n")
        (git / "commondir").write_text("../..\n")
        (git / "gitdir").write_text(f"{marker}\n")
        (git / "HEAD").write_text("ref: refs/heads/topic/probe\n")
        gate.required(require_linked_worktree=True)
        event = bash(gate, transcript_path=str(gate.transcript))
        for workdir in (gate.project, gate.base):
            call = {"cmd": COMMAND, "workdir": str(workdir)}
            edits.write(gate.transcript, {"payload": {"type": "function_call", "arguments": json.dumps(call)}})
            if workdir == gate.project:
                gate.effects(event)
            else:
                gate.check_path(event)
        (git / "HEAD").write_text("ref: refs/heads/stable\n")
        gate.parity(bash(gate), deny=True)

    def test_read_only_stale_wrong_session_and_missing_evidence_deny(self):
        gate = checkout(self, "codex")
        gate.parity(bash(gate, session_id="another"), deny=True)
        gate.data["execution_mode"]["read_only"] = True
        edits.write(gate.evidence, gate.data)
        gate.parity(bash(gate), deny=True)
        gate.data["execution_mode"]["read_only"] = False
        edits.write(gate.evidence, gate.data)
        os.utime(gate.evidence, (1, 1))
        gate.parity(bash(gate), deny=True)
        gate.evidence.rename(gate.base / "missing")
        gate.parity(bash(gate), deny=True)

    def test_unproven_authority_and_locks_do_not_write(self):
        gate = checkout(self, "claude")
        for name in (".state.lock.lock", ".run-registry.json.lock"):
            with (gate.state / name).open() as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                gate.check_path(bash(gate))
        registry = json.loads(gate.registry.read_text())
        run = registry["runs"][0]
        for rows in ([], [run, run], [dict(run, state="paused")], [dict(run, resume_generation=1)],
                     [dict(run, project_id="foreign")], [dict(run, request_fingerprint="0" * 64)]):
            edits.write(gate.registry, dict(registry, runs=rows))
            gate.check_path(bash(gate))
        edits.write(gate.registry, registry)
        intent = gate.data["route"]["request_classification"]["intent_envelope"]
        intent["effective_effect"] = "read"
        edits.write(gate.evidence, gate.data)
        gate.check_path(bash(gate))

    def test_project_publication_and_leader_deny(self):
        gate = checkout(self, "claude")
        gate.required(publication_commands=[{"argv_prefix": COMMAND.split(), "publishes": True}])
        gate.parity(bash(gate), deny=True)
        gate.required()
        edits.write(gate.state / "hq/owner.json",
                    dict(schema=1, kind="leader", state="running", sessionId="synthetic-leader"))
        gate.parity(bash(gate), deny=True, MORU_SESSION_ID="synthetic-leader")
        gate.effects(bash(gate))
        gate.effects(bash(gate), MORU_SESSION_ID=edits.SESSION)

    def test_compound_and_malformed_commands(self):
        gate = checkout(self, "claude")
        gate.parity(b"{bad", warning=b"JSONDecodeError")
        for tail in (" && git push", " && killall demo", " && cargo build", " ; codex exec task"):
            gate.parity(bash(gate, COMMAND + tail), deny=True)
        for cmd in (COMMAND + " --verbose", COMMAND + "\n", "python3 -c 'pass'",
                    "python3 scripts/../report.py", "python3 'scripts/report.py'",
                    "python3 scripts/report.py > file", f"python3 {gate.base}/missing.py"):
            gate.effects(bash(gate, cmd))
        for cmd in ("python3 -m pytest", "python3 scripts/report.py\0",
                    "python3 scripts/$name.py", "python3 scripts/kill.py"):
            gate.check_path(bash(gate, cmd))
        for word in ("build", "secret", "worker", "rm", "HQ", "deploy", "agent", "publish"):
            (gate.project / f"scripts/{word}.py").touch()
            gate.effects(bash(gate, f"python3 scripts/{word}.py"))

    def test_unsupported_callers_and_redirected_paths_replay_once(self):
        gate = checkout(self, "codex")
        gate.effects(bash(gate), MORU_SCOPE_FIREWALL="1")
        for env in ({"MORU_CODEX_GATE_MAX_AGE_SECONDS": "0"},
                    {"MORU_WORKER_EVIDENCE": str(gate.evidence)}, {"MORU_SUB_RUN_EVIDENCE": "other"}):
            gate.check_path(bash(gate), **env)
        gate.check_path(bash(gate, agent_id="child"))
        gate.check_path(bash(gate, tool_input={"command": COMMAND, "run_in_background": True}))
        gate.check_path(bash(gate, tool_input={"command": COMMAND, "file_path": "extra"}))
        gate.effects(bash(gate, "python3 scripts/missing.py"))
        script = gate.project / "scripts/report.py"
        script.rename(gate.base / "other.py")
        script.symlink_to(gate.base / "other.py")
        gate.check_path(bash(gate))

    def test_nested_checkout_and_command_shadow(self):
        gate = checkout(self, "claude")
        (gate.project / "python3").symlink_to(gate.base)
        gate.check_path(bash(gate))
        (gate.project / "python3").rename(gate.base / "shadow")
        (gate.project / "scripts/.git").mkdir()
        gate.effects(bash(gate))
        (gate.project / "scripts/AGENTS.md").write_text("Moru\n")
        gate.check_path(bash(gate))


class ActiveBashBoundaries(unittest.TestCase):
    def test_same_size_source_drift_declines_before_recording(self):
        gate = checkout(self, "claude")
        copy = gate.base / "rules"
        sources, directories = pretool_contract(edits.PROJECT)
        for name in directories:
            (copy / name).mkdir(parents=True, exist_ok=True)
        for name in [*sources, "AGENTS.md", "index.md"]:
            shutil.copyfile(edits.PROJECT / name, copy / name)
        (gate.base / "home/.moru/moru-root").write_text(str(copy) + "\n")
        gate.effects(bash(gate), source=copy)
        owner = copy / "scripts/claude_pretool_gate.py"
        content = owner.read_bytes()
        changed = content.replace(b"24 * 60 * 60", b"23 * 60 * 60", 1)
        self.assertNotEqual(content, changed)
        owner.write_bytes(changed)
        gate.check_path(bash(gate), source=copy)

    def test_code_mode_cannot_borrow_authority_from_payload_cwd(self):
        gate = checkout(self, "codex")
        other = gate.base / "other"
        (other / ".git/objects").mkdir(parents=True)
        (other / ".git/HEAD").write_text("ref: refs/heads/main\n")
        edits.write(other / ".agents/shared/worktree-policy.json", dict(gate.policy_data, require_workflow_entry=True))
        call = json.dumps({"cmd": COMMAND, "workdir": str(other)})
        edits.write(gate.transcript, {"payload": {"type": "custom_tool_call",
                                                 "input": f"tools.exec_command({call})"}})
        event = bash(gate, transcript_path=str(gate.transcript))
        # On the main checkout Python defers this opaque command without
        # recording an edit. A topic checkout needs its own workflow entry.
        gate.parity(event)
        self.assertFalse(gate.edited.exists())
        (other / ".git/HEAD").write_text("ref: refs/heads/topic/other\n")
        gate.parity(event, deny=True)

    def test_read_route_even_with_write_envelope_and_matching_registry(self):
        gate = checkout(self, "claude")
        gate.data["route"]["command"] = "analysis"
        edits.write(gate.evidence, gate.data)
        registry = json.loads(gate.registry.read_text())
        registry["runs"][0]["command"] = "analysis"
        edits.write(gate.registry, registry)
        # Claude emits guidance for an unknown interpreter effect, unlike
        # the hard Codex refusal. Neither is a silent native result.
        gate.parity(bash(gate), warning=b"Moru policy note")

    def test_unreadable_evidence_and_conflicting_activity(self):
        gate = checkout(self, "codex")
        gate.evidence.write_bytes(b"{")
        gate.check_path(bash(gate))
        edits.write(gate.evidence, gate.data)
        gate.index.parent.mkdir(parents=True, exist_ok=True)
        gate.index.symlink_to(gate.evidence)
        gate.check_path(bash(gate))
        self.assertFalse(gate.edited.exists())
