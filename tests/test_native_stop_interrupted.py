"""Stop must prove a different interrupted owner before ignoring its checkpoint."""
import fcntl
import hashlib
import json
import shlex
import shutil
import sys
import unittest
from unittest.mock import patch

import test_native_stop_history as history
from native_mailbox_support import snapshot
from native_session_profiles import profile
from native_stop_support import invoke


def interrupted(case, kind, *, active=False):
    path = history.historical(case, "interrupted", active_run=active, number=2)
    binding = json.loads(path.read_bytes())
    binding["agent_run_id"] = path.parent.name
    path.write_text(json.dumps(binding))
    checkpoint = path.with_name("continuation.json")
    if kind == "missing":
        checkpoint.unlink()
        return path
    packet = json.loads(checkpoint.read_bytes())
    packet["work"]["objective"] = "다른 세션에서 진행한 검증"
    if kind != "stale":
        packet["binding"]["file_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    if kind == "scope":
        packet["work"]["changed_scope"] = [{"role": "modified", "path": "source.txt"}]
    if kind == "pending":
        packet["checkpoint"]["mutation_pending"] = dict(
            kind="update", paths=["source.txt"], started_at=packet["updated_at"],
            project=packet["drift"]["project"], rules=packet["drift"]["rules"])
    case.assertFalse(history.validate_continuation_packet(packet))
    checkpoint.write_bytes(history.canonical_packet_bytes(packet))
    return path


class InterruptedOwnerTests(unittest.TestCase):
    fixture = history.StopHistoryTests.fixture

    def test_replay_discovery_stops_at_the_nearest_git_root(self):
        import claude_stop_gate as claude
        import codex_stop_gate as codex

        case = self.fixture("codex")
        nested = case.project / "docs"
        nested.mkdir()
        (nested / "AGENTS.md").write_text("Moru")
        with patch.object(claude, "is_project_state_dir", wraps=claude.is_project_state_dir) as state:
            self.assertEqual(case.project, claude.find_project_root(nested))
            self.assertEqual([nested / ".moru", case.project / ".moru"], [c.args[0] for c in state.call_args_list])
        with patch.dict(sys.modules, {"agent_project_search": None}):
            self.assertEqual(case.project, codex.find_project_root(nested))
        (case.project / ".git").rename(case.project / "saved")
        self.assertEqual(nested, codex.find_project_root(nested))
        self.assertEqual(nested, claude.find_project_root(nested))

    def compare(self, case, terminal, native):
        raw = b" \t" + history.encode(dict(case.payload, last_assistant_message="검증 완료")) + b"\r\n"
        options = profile(f"{case.runtime}-hook-{terminal}", case.project, "bound-session")

        def call(**settings):
            return history.result(invoke(case.launcher, case.base, case.project, case.runtime,
                                         payload=raw, **options, **settings))

        before = snapshot(case.base, case.project)
        expected = call(backend="python")
        self.assertEqual(history.active.SILENT, expected)
        self.assertEqual(before, snapshot(case.base, case.project))
        case.calls.write_text("")
        trapped = call(PATH=str(case.trap))
        # Soft fail can mask the trap exit. Check the invocation and the original stdin too.
        self.assertEqual([] if native else [case.runtime + "-stop-gate"], case.calls.read_text().splitlines())
        self.assertEqual(expected if native else (0, raw, b""), trapped)
        self.assertEqual(before, snapshot(case.base, case.project))
        if not native:
            self.assertEqual(expected, call())
            self.assertEqual(before, snapshot(case.base, case.project))

    def test_only_a_different_session_skips_checkpoint(self):
        for runtime in history.active.RUNTIMES:
            case = self.fixture(runtime)
            for kind in ("missing", "stale", "scope", "pending"):
                for terminal in ("outside", "app"):
                    with self.subTest(runtime=runtime, kind=kind, terminal=terminal):
                        path = interrupted(case, kind)
                        self.compare(case, terminal, True)
                        binding = json.loads(path.read_bytes())
                        binding["runtime_session"]["session_id"] = "bound-session"
                        path.write_text(json.dumps(binding))
                        self.compare(case, terminal, False)

    def test_lock_receipt_and_identity_guards(self):
        for runtime in history.active.RUNTIMES:
            case = self.fixture(runtime)
            path = interrupted(case, "missing", active=True)
            case.assert_interrupted()
            for lock in (case.registry.with_name(".state.lock.lock"),
                         case.registry.with_name(".run-registry.json.lock"),
                         case.packet.with_name(".checkpoint-transaction.lock")):
                with lock.open() as held:
                    fcntl.flock(held, fcntl.LOCK_EX)
                    case.assert_replays()
            for name in ("pending-publication.json", "publication.json", "publication-blocked.json"):
                receipt = path.with_name(name)
                receipt.write_text("{}")
                case.assert_replays()
                receipt.unlink()
            link = path.with_name("continuation.json")
            link.symlink_to(case.packet)
            case.assert_replays()
            link.unlink()
            binding = json.loads(path.read_bytes())
            for fields in (dict(agent_run_id="e" * 32), dict(project="other"),
                           dict(runtime_session=dict(binding["runtime_session"], resume_generation=2))):
                path.write_text(json.dumps(dict(binding, **fields)))
                case.assert_replays()

    def test_peer_changes_before_locked_read(self):
        for runtime in history.active.RUNTIMES:
            case = self.fixture(runtime)
            interrupted(case, "missing", active=True)
            original = case.registry.read_bytes()
            head, saved = case.project / ".git/HEAD", case.base / "head"
            next_registry = case.base / "next"
            git = case.trap / "git"
            git.unlink()
            git.write_text(
                "#!/bin/sh\nset -e\n"
                f"if [ -f {shlex.quote(str(saved))} ]; then\n"
                f"  /bin/mv {shlex.quote(str(saved))} {shlex.quote(str(head))}\n"
                f"  /bin/mv {shlex.quote(str(next_registry))} {shlex.quote(str(case.registry))}\n"
                f"fi\nexec {shlex.quote(shutil.which('git'))} \"$@\"\n")
            git.chmod(0o700)
            for state in ("completed", "claiming"):
                case.registry.write_bytes(original)
                rows = json.loads(original)["runs"]
                rows[0]["state"] = state
                history.save(next_registry, rows)
                peer_bytes = next_registry.read_bytes()
                head.rename(saved)
                case.calls.write_text("")
                before = snapshot(case.base, case.project)
                raw = history.encode(case.payload)
                self.assertEqual((91, raw, b""), case.call(trapped=True, data=raw))
                self.assertEqual([runtime + "-stop-gate"], case.calls.read_text().splitlines())
                self.assertTrue(head.is_file())
                before[str(case.registry.relative_to(case.base))] = ("file", peer_bytes)
                self.assertEqual(before, snapshot(case.base, case.project))
