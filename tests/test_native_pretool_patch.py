"""Whole Codex patch callbacks in a private checkout with a bound continuation."""

import fcntl
import hashlib
import json
import os
import shutil
import unittest
from unittest.mock import patch

import test_native_pretool_edits as edits
from agent_continuation_checkpoint import write_continuation_checkpoint
from agent_execution_capsule_state import PREFLIGHT_SNAPSHOT_SCHEMA_VERSION
from native_pretool_support import environment
from test_agent_continuation_checkpoint import initialize_git

BODY = "*** Begin Patch\n*** Update File: src/model.rs\n@@\n-before\n+after\n*** End Patch\n"
PAIR = BODY.replace("*** End Patch", "*** Update File: src/second.py\n@@\n-before\n+after\n*** End Patch")
ADD = "*** Begin Patch\n*** Add File: src/new.py\n+after\n*** End Patch\n"
MIXED = ADD.replace("*** End Patch\n", PAIR.removeprefix("*** Begin Patch\n"))


def event(case, body=BODY, *, tool="apply_patch", key="input"):
    request = case.event(transcript_path=str(case.transcript))
    return dict(request, tool_name=tool, tool_input={key: body} if key else body)


class PatchFixture(unittest.TestCase):
    def setUp(self):
        c = self.case = edits.NativePretoolEdits()
        self.addCleanup(c.doCleanups)
        c.setUp()
        c.required()
        c.admit("codex")
        c.data["rules"] = str(c.project)
        c.data["execution_snapshot"].update(schema_version=PREFLIGHT_SNAPSHOT_SCHEMA_VERSION, required_docs=[])
        edits.write(c.evidence, c.data)
        env = dict(environment(c.base), MORU_LAUNCHER_BACKEND="python")
        with patch.dict(os.environ, env, clear=True):
            initialize_git(c.project)
            write_continuation_checkpoint(
                project=c.project, rules=c.project, run_id=c.evidence.parent.name, kind="initial",
                binding_path=c.evidence, work={"objective": "Synthetic patch"},
            )
        self.packet = c.evidence.with_name("continuation.json")
        self.sidecar = c.evidence.with_name(".mutation-baseline.json")
        c.transcript.write_bytes(b'{"type":"assistant"}\n')


class CodexPatchGate(PatchFixture):
    def test_update_and_repeat(self):
        c = self.case
        before = self.packet.read_bytes(), c.registry.read_bytes()
        for tool in ("apply_patch", "ApplyPatch"):
            for key in ("input", "patch", "command", None):
                with self.subTest(tool=tool, key=key):
                    c.effects(event(c, tool=tool, key=key))
                    self.assertEqual(b"", c.edited.read_bytes())
                    self.assertEqual(f"{c.project}\n", c.index.read_text())
                    self.assertEqual(before, (self.packet.read_bytes(), c.registry.read_bytes()))
                    self.assertFalse(self.sidecar.exists() or c.budget.exists())
                    self.assertEqual(c.transcript.stat().st_size, json.loads(c.words.read_bytes())["offset"])

    def test_unproven_second_target(self):
        c = self.case
        other = "*** Update File: ../outside.py"
        for tool in ("apply_patch", "ApplyPatch"):
            for key in ("input", "patch", "command", None):
                for sep in ("\n", "\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"):
                    with self.subTest(tool=tool, key=key, sep=repr(sep)):
                        body = BODY.replace("+after", "+after" + sep + other)
                        c.check_path(event(c, body, tool=tool, key=key))

    def test_malformed_and_unsupported(self):
        c = self.case
        for change in ("*** Add File: new.py", "*** Delete File: model.rs", "*** Move to: x",
                       "*** Unknown", "+*** Update File: sibling.py", "*** End Patch"):
            c.check_path(event(c, BODY.replace("@@", change)))
        for text in ("", BODY[:-4], BODY.replace("@@", "garbage"), BODY.replace("-before\n+after", " context"),
                     BODY.replace("Update", "Add"), BODY.replace("before", "a\0b")):
            c.check_path(event(c, text))
        for fields in ({"input": BODY, "patch": BODY}, {"input": BODY, "file_path": "src/model.rs"},
                       {"command": BODY, "run_in_background": True}, {}, None, 3):
            c.check_path(dict(event(c), tool_input=fields))
        c.check_path(dict(event(c), hook_event_name="PostToolUse"))
        c.check_path(dict(event(c), agent_id="worker"))
        c.check_path(event(c), MORU_SCOPE_FIREWALL="1")
        c.alias = "claude-pretool-gate"
        c.check_path(event(c))

    def test_target_must_be_one_ordinary_file(self):
        c = self.case
        (c.project / "src/link.rs").symlink_to(c.source)
        for path in ("src/link.rs", "src/../src/model.rs", "src//model.rs", "src/secret.py",
                     "../outside.md", "/tmp/file.py", "src/new.rs", ".moru/runs.json"):
            c.check_path(event(c, BODY.replace("src/model.rs", path)))
        (c.source.parent / ".git").mkdir()
        c.check_path(event(c))

    def test_locked_or_stale_inputs(self):
        c = self.case
        for lock in (c.state / ".state.lock.lock", c.state / ".run-registry.json.lock",
                     c.evidence.with_name("required-docs-delivered.json.lock")):
            with lock.open() as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                c.check_path(event(c))
        for tail in (b'{"type":"compacted"}\n', b'{"type":"user"}\n', b'{}'):
            c.transcript.write_bytes(tail)
            c.check_path(event(c))
        c.transcript.write_bytes(b'{}\n')
        original = self.packet.read_bytes()
        self.packet.write_bytes(b"{")
        c.check_path(event(c))
        self.packet.write_bytes(original)
        c.evidence.write_bytes(c.evidence.read_bytes() + b"\n")
        c.check_path(event(c))

    def test_authority_and_denials(self):
        c = self.case
        request = event(c)
        c.transcript.write_bytes(b"{}\n")
        c.parity(dict(request, session_id="different"), deny=True, MORU_AUTO_WORK_START="0")
        c.head.write_text("ref: refs/heads/main\n")
        c.parity(request, deny=True)
        c.head.write_text("ref: refs/heads/topic/edit\n")
        os.utime(c.evidence, (1, 1))
        c.parity(request, deny=True)
        self.assertFalse(c.edited.exists() or c.index.exists())


class SeveralPatchUpdates(PatchFixture):
    def test_pair_and_repeat(self):
        c = self.case
        (c.project / "src/second.py").write_text("before\n")
        before = self.packet.read_bytes(), c.registry.read_bytes()
        for tool in ("apply_patch", "ApplyPatch"):
            for key in ("input", "patch", "command", None):
                with self.subTest(tool=tool, key=key):
                    c.effects(event(c, PAIR, tool=tool, key=key))
                    self.assertEqual(before, (self.packet.read_bytes(), c.registry.read_bytes()))
                    self.assertFalse(self.sidecar.exists() or c.budget.exists())
                    self.assertEqual(f"{c.project}\n", c.index.read_text())

    def test_limit_and_late_failure(self):
        c = self.case
        body = BODY
        for n in range(2, 10):
            path = f"src/other{n}.py"
            target = c.project / path
            body = body.replace("*** End Patch", f"*** Update File: {path}\n@@\n-a\n+b\n@@ more\n+c\n*** End Patch")
            if n == 8:
                c.check_path(event(c, body))
            target.write_text("a\n")
            if n == 8:
                c.effects(event(c, body.rstrip()))
        c.check_path(event(c, body))

    def test_second_owner_can_deny(self):
        c = self.case
        nested = c.project / "nested"
        (nested / ".git").mkdir(parents=True)
        (nested / ".git/HEAD").write_text("ref: refs/heads/main\n")
        (nested / "second.py").write_text("before\n")
        edits.write(nested / c.policy.relative_to(c.project), dict(c.policy_data, require_workflow_entry=True))
        (c.project / "src/second.py").symlink_to(nested / "second.py")
        for name in ("nested/second.py", "src/second.py"):
            c.parity(event(c, PAIR.replace("src/second.py", name)), deny=True, MORU_AUTO_WORK_START="0")
        self.assertFalse(c.edited.exists() or c.index.exists())

    def test_uncertain_second_section(self):
        c = self.case
        target = c.project / "src/second.py"
        c.check_path(event(c, PAIR))
        target.write_text("before\n")
        for name in ("src/model.rs", "src/MODEL.rs", "../second.py", "src/secret.py",
                     "src//second.py", str(target), "src/second.py ", ""):
            c.check_path(event(c, PAIR.replace("src/second.py", name)))
        for prefix in ("*** Move to: ", "*** Add File: ", "*** Delete File: ", "+*** Update File: "):
            c.check_path(event(c, PAIR.replace("*** Update File: src/second", prefix + "src/second")))
        for body in (PAIR.replace("@@\n-before", " text"), PAIR.replace("\n*** Update", "\r*** Update"),
                     PAIR.replace("+after\n*** End", "+*** Update File: x.py\n*** End"),
                     PAIR.replace("@@\n-before\n+after\n*** End", "@@\n context\n*** End")):
            c.check_path(event(c, body))
        c.check_path(event(c, PAIR), MORU_SCOPE_FIREWALL="1")
        os.link(target, c.base / "other")
        c.check_path(event(c, PAIR))


class SinglePatchAddition(PatchFixture):
    def test_missing_leaf_and_repeat_at_write_budget(self):
        c = self.case
        before = self.packet.read_bytes(), c.registry.read_bytes()
        budget = "".join(f"{c.project}/src/file{i}.py\n" for i in range(20))
        for tool in ("apply_patch", "ApplyPatch"):
            for key in ("input", "patch", "command", None):
                with self.subTest(tool=tool, key=key):
                    body = ADD.replace("+after", "+after\n+\n+한글").rstrip()
                    c.effects(event(c, body, tool=tool, key=key))
                    self.assertEqual(before, (self.packet.read_bytes(), c.registry.read_bytes()))
                    self.assertFalse(self.sidecar.exists() or (c.project / "src/new.py").exists())
                    if tool == "apply_patch":
                        self.assertFalse(c.budget.exists())
                    else:
                        self.assertEqual(budget, c.budget.read_text())
            c.budget.write_text(budget)

    def test_unsupported_paths_and_sections(self):
        c = self.case
        (c.project / "src/broken.py").symlink_to(c.base / "missing.py")
        (c.project / "linked").symlink_to(c.source.parent, target_is_directory=True)
        for name in ("src/model.rs", "src/broken.py", "linked/other.py", "src/key.py", "src/../other.py",
                     "missing/new.py", "src//new.py", "../new.py", "/tmp/new.py", ".moru/new.py", ""):
            c.check_path(event(c, ADD.replace("src/new.py", name)))
        for change in ("", "@@\n+after", "-removed", " context", "+*** Delete File: sibling.py",
                       "+x\n*** Add File: other.rs\n+new", "+x\n*** Update File: src/model.rs\n@@\n+new",
                       "+x\n*** Move to: here.py", "+x\r+after", "+x\x85*** Delete File: x.py",
                       "+x\u2028*** Update File: y.py", "+x\0y", "+" + "x" * (512 * 1024)):
            with self.subTest(length=len(change)):
                c.check_path(event(c, ADD.replace("+after", change)))
        c.check_path(dict(event(c, ADD), tool_input={"command": ADD, "input": ADD}))
        c.check_path(event(c, ADD), MORU_SCOPE_FIREWALL="1")
        (c.source.parent / ".git").mkdir()
        c.check_path(event(c, ADD))

    def test_denied_and_malformed(self):
        c = self.case
        c.head.write_text("ref: refs/heads/main\n")
        for body in (ADD, ADD.replace("src/new.py", ""), ADD.replace("*** End Patch", "*** Bad")):
            c.parity(event(c, body), deny=True)
        self.assertFalse(self.sidecar.exists() or c.edited.exists() or c.budget.exists() or c.index.exists())


class MixedPatchGate(PatchFixture):
    def setUp(self):
        super().setUp()
        self.second = self.case.project / "src/second.py"
        self.second.write_text("before\n")
        self.added = self.case.project / "src/new.py"
        section = ADD.removeprefix("*** Begin Patch\n").removesuffix("*** End Patch\n")
        self.orders = (MIXED, PAIR.replace("*** Update File: src/second", section + "*** Update File: src/second"),
                       PAIR.replace("*** End Patch", section + "*** End Patch"))

    def test_each_add_position_one_activity(self):
        c = self.case
        before = self.packet.read_bytes(), c.registry.read_bytes()
        for pos, body in enumerate(self.orders):
            for key in ("input", "patch", "command", None):
                with self.subTest(pos=pos, key=key):
                    c.effects(event(c, body, tool="ApplyPatch" if key else "apply_patch", key=key))
                    self.assertEqual(before, (self.packet.read_bytes(), c.registry.read_bytes()))
                    self.assertFalse(self.sidecar.exists() or c.budget.exists() or self.added.exists())
                    self.assertEqual(f"{c.project}\n", c.index.read_text())

    def test_failed_absence_and_late_link_replay(self):
        c = self.case
        self.added.write_text("already here\n")
        for body in self.orders:
            c.check_path(event(c, body))
        self.added.unlink()
        self.second.unlink()
        for body in self.orders:
            c.check_path(event(c, body))
        self.second.symlink_to(c.source)
        for body in self.orders:
            c.check_path(event(c, body))
        self.assertFalse(c.words.exists() or c.edited.exists() or self.added.exists())

    def test_uncertain_sections_replay(self):
        c = self.case
        for name in ("src/model.rs", "src/SECOND.py", "src/token.rs", "../new.py", "absent/new.py"):
            c.check_path(event(c, MIXED.replace("src/new.py", name)))
        for change in ("+after\n*** Add File: src/extra.py\n+new", "+*** Update File: x.py",
                       "+new\n*** Delete File: x.py", "+new\n*** Move to: x.py", " text", "+a\u2028+new"):
            c.check_path(event(c, MIXED.replace("+after", change, 1)))
        c.check_path(event(c, MIXED), MORU_SCOPE_FIREWALL="1")
        c.head.write_text("ref: refs/heads/main\n")
        for body in (*self.orders, MIXED.replace("src/second.py", "")):
            c.parity(event(c, body), deny=True)
        self.assertFalse(c.edited.exists() or c.budget.exists() or self.added.exists())


class CodexPatchParity(PatchFixture):
    def test_changed_source_replays_before_activity(self):
        c = self.case
        source = c.base / "rules"
        shutil.copytree(edits.PROJECT / "scripts", source / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("AGENTS.md", "index.md"):
            shutil.copyfile(edits.PROJECT / name, source / name)
        (c.launcher.parent.parent / "moru-root").write_text(str(source) + "\n")
        env = {"MORU_HOME": str(source)}
        c.effects(event(c), **env)
        owner = source / "scripts/claude_pretool_gate.py"
        content = owner.read_bytes()
        owner.write_bytes(content.replace(b"PATCH_TOOLS", b"PATCH_OTHER", 1))
        self.assertNotEqual(owner.read_bytes(), content)
        self.assertEqual(len(content), owner.stat().st_size)
        c.check_path(event(c), **env)

    def test_no_activity_for_read_only_bound_run(self):
        c = self.case
        c.data["execution_mode"]["read_only"] = True
        edits.write(c.evidence, c.data)
        packet = json.loads(self.packet.read_bytes())
        packet["binding"]["file_sha256"] = hashlib.sha256(c.evidence.read_bytes()).hexdigest()
        edits.write(self.packet, packet)
        for tool in ("apply_patch", "ApplyPatch"):
            for key in ("input", "patch", "command", None):
                with self.subTest(tool=tool, key=key):
                    c.parity(event(c, tool=tool, key=key), deny=True, MORU_AUTO_WORK_START="0")
        self.assertFalse(c.edited.exists() or c.index.exists())

    def test_ambiguous_or_changed_run(self):
        c = self.case
        original = c.registry.read_bytes()
        registry = json.loads(original)
        registry["runs"].append(dict(registry["runs"][0]))
        edits.write(c.registry, registry)
        c.check_path(event(c))
        c.registry.write_bytes(original)
        self.sidecar.write_bytes(b"{}")
        c.check_path(event(c))
        self.sidecar.rename(c.base / "prior")
        packet = json.loads(self.packet.read_bytes())
        packet["checkpoint"]["mutation_pending"] = {"paths": ["src/model.rs"]}
        edits.write(self.packet, packet)
        c.check_path(event(c))

    def test_malformed_patch_and_json_replay(self):
        c = self.case
        raw = b'{"tool_name":"apply_patch","tool_input":'
        # Seed the timestamped lesson. Codex sends its diagnostic to stderr.
        status, out, err = c.call(raw, backend="python")
        self.assertEqual((0, b""), (status, out))
        self.assertIn(b"JSONDecodeError", err)
        c.parity(raw)
        c.head.write_text("ref: refs/heads/main\n")
        for bad in (event(c, "invalid"), dict(event(c), tool_input=None),
                    event(c, BODY.replace("+after", "+after\n*** Delete File: src/model.rs"))):
            c.parity(bad, deny=True)
        self.assertFalse(c.edited.exists() or c.index.exists())

    def test_linked_checkout_and_multi_hunk(self):
        c = self.case
        common = c.base / "common"
        marker = c.project / ".git"
        marker.rename(common)
        git = common / "worktrees/topic"
        git.mkdir(parents=True)
        marker.write_text(f"gitdir: {git}\n")
        (git / "commondir").write_text("../..\n")
        (git / "gitdir").write_text(f"{marker}\n")
        (git / "HEAD").write_text("ref: refs/heads/topic/edit\n")
        c.required(require_linked_worktree=True)
        body = BODY.replace("+after", "+after\n@@ section\n same\n+한글").rstrip()
        c.effects(event(c, body))
        (git / "HEAD").write_text("ref: refs/heads/stable\n")
        c.parity(event(c, body), deny=True)
