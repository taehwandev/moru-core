"""Read-only mailbox status parity through generated native ingress."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agent_mailbox_reference import ReferenceMailboxStore
from native_mailbox_support import snapshot
from native_pretool_support import PROJECT, environment, prepare, result


BOUND_IDS = dict(CLAUDE_CODE_SESSION_ID="fixture-claude", CODEX_THREAD_ID="fixture-codex",
                 ANTIGRAVITY_CONVERSATION_ID="fixture-agy", GROK_SESSION_ID="fixture-grok",
                 MUSE_SESSION_ID="", MUSE_THREAD_ID="")
BOUND_TOOLS = ((" claude ", "claude"), ("codex", "codex"), ("AGY", "antigravity"),
               ("antigravity", "antigravity"), ("grok", "grok"))


def result_packet(repository):
    return dict(schema_version=2, message_id="a"*32, repository_id=repository,
                recipient="claude", sender="codex", kind="result", body="Synthetic fixture",
                created_at="2000-01-01T00:00:00+00:00", expires_at="2000-01-02T00:00:00+00:00",
                moru_session_id="session.A-1", dedupe_key="result:1")


def run_packet(project, run_id, *, message_id="a"*32, pending=False):
    packet = result_packet("unused")
    del packet["repository_id"]
    packet.update(schema_version=1, message_id=message_id, source_run_id=run_id,
                  project_fingerprint=hashlib.sha256(str(project.resolve()).encode()).hexdigest(),
                  evidence_fingerprint="f"*64)
    if pending:
        packet.update(created_at="2099-01-01T09:00:00.123456+09:00",
                      expires_at="2099-01-08T00:00:00.123456+00:00")
    return packet


def store_packet(root, packet):
    path = root / "inbox" / packet["recipient"] / (packet["message_id"] + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(packet))
    return path


def store_orphan_leases(root):
    leases = root / "leases" / "claude"
    leases.mkdir(parents=True)
    (leases / ("c" * 32 + ".json")).write_text("{")
    (leases / ("d" * 32 + ".json")).write_text(json.dumps(
        {"session_id": "session.A-1", "state": "delivered", "expires_at": "2000-01-02T00:00:00+00:00"}))


def store_boundary_packets(root, packet):
    limit = 32 * 1024 + 4096
    # Whitespace after the JSON object is valid. Only the extra byte
    # distinguishes the oversized packet from the admitted one.
    for letter, size in (("a", limit), ("b", limit + 1)):
        data = dict(packet, message_id=letter * 32, body="한글\uFFFD")
        path = store_packet(root, data)
        path.write_bytes(json.dumps(data, ensure_ascii=False).encode().ljust(size))
    store_packet(root, dict(packet, message_id="c"*32)).write_bytes(b'{"body":"\xe2\x82')
    store_packet(root, dict(packet, recipient="codex")).write_bytes(b"\xff")


def invalid_run_fields():
    return (
        dict(project_fingerprint="0"*64), dict(source_run_id="0"*32), dict(evidence_fingerprint="F"*64),
        dict(schema_version=2), dict(message_id="0"*32), dict(recipient="codex"), dict(sender="unknown"),
        dict(kind="unsupported"), dict(body="\x1c"), dict(moru_session_id="bad:id"), dict(dedupe_key="/"*5),
        dict(repository_id="unexpected"), dict(expires_at="2000-01-01T00:00:00+00:00"),
    )


class MailboxStatusOracleTests(unittest.TestCase):
    def test_invalid_bytes_and_packet_size_reject_before_sampling_clocks(self):
        from agent_mailbox_store import MailboxStore
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            project = base / "project"
            project.mkdir()
            with patch.dict(os.environ, environment(base), clear=True):
                local = MailboxStore(project)
                reference = ReferenceMailboxStore(project)
                run = "1"*32
                store_boundary_packets(local.root / "runs" / run, run_packet(project, run, pending=True))
                store_boundary_packets(reference.root, result_packet(reference.repository_id))
                before = snapshot(base, project)
                for store, pending, reads in ((local, 1, 2), (reference, 0, 1)):
                    with self.subTest(store=store), patch.object(store, "_clock", wraps=store._clock) as clock:
                        self.assertEqual(store.status("claude"), dict(
                            runtime="claude", pending=pending, expired=1-pending, acked=0, rejected=2))
                        self.assertEqual(reads, clock.call_count)
                        self.assertEqual(store.status("codex"), dict(
                            runtime="codex", pending=0, expired=0, acked=0, rejected=1))
                        self.assertEqual(reads, clock.call_count)
                self.assertEqual(before, snapshot(base, project))

    def test_ack_counts_match_names_without_parsing_receipts(self):
        from agent_mailbox_store import MailboxStore
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            project = base / "project"
            project.mkdir()
            with patch.dict(os.environ, environment(base), clear=True):
                reference = ReferenceMailboxStore(project)
                local = MailboxStore(project)
                run = local.root / "runs" / ("a" * 32)
                for store, root in ((reference, reference.root), (local, run)):
                    with self.subTest(root=root):
                        acked = root / "acked/claude"
                        acked.mkdir(parents=True)
                        (acked / "directory.json").mkdir()
                        (acked / ".hidden.json").write_bytes(b"\xff")
                        (acked / ".json").touch()
                        (acked / "ignored.JSON").touch()
                        (acked / "ignored.link").symlink_to(base / "missing")
                        self.assertEqual(2, store.status("claude")["acked"])
                        link = acked / "linked.json"
                        link.symlink_to(base / "missing")
                        with self.assertRaisesRegex(OSError, "symbolic links"):
                            store.status("claude")
                        link.unlink()
                        for i in range(126):
                            (acked / f"{i}.json").write_text("not JSON")
                        before = snapshot(base, project)
                        self.assertEqual(128, store.status("claude")["acked"])
                        self.assertEqual(before, snapshot(base, project))
                        (acked / "overflow.json").touch()
                        with self.assertRaisesRegex(RuntimeError, "scan limit is 128"):
                            store.status("claude")

    def test_targeted_status_uses_metadata_when_git_executable_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            project = base / "project"
            env = environment(base)
            subprocess.run(["git", "init", "-q", str(project)], check=True, env=env)
            with patch.dict(os.environ, env, clear=True):
                store = ReferenceMailboxStore(project)
                store.enqueue(sender="hq", recipient="claude", kind="task", body="Result",
                              ttl_seconds=3600, moru_session_id="session", dedupe_key="hq:run:hqrun-2:done")
            git = base / "git"
            git.write_text("#!/bin/sh\nexit 1\n")
            git.chmod(0o755)
            command = [sys.executable, str(PROJECT / "scripts/agent-mailbox.py"), "status",
                       "--project", str(project), "--runtime=claude", "--to-moru-session=session"]
            self.assertEqual(b'["hq:run:hqrun-2:done"]\n',
                             subprocess.check_output(command, env={**env, "PATH": str(base)}))

    def test_targeted_status_is_always_a_list_and_does_not_claim_results(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            project = base / "repo"
            env = environment(base)
            subprocess.run(["git", "init", "-q", str(project)], check=True, env=env)
            command = [sys.executable, str(PROJECT / "scripts/agent-mailbox.py"),
                       "status", f"--project={project}", "--runtime=claude"]
            target = ["--to-moru-session", "session.A-1"]
            before = snapshot(base, project)
            self.assertEqual(b"[]\n", subprocess.check_output([*command, *target], env=env))
            self.assertEqual(before, snapshot(base, project))
            with patch.dict(os.environ, env, clear=True):
                store = ReferenceMailboxStore(project)
                store.enqueue(sender="hq", recipient="claude", kind="task", body="Result",
                              ttl_seconds=3600, moru_session_id="session.A-1", dedupe_key="hq:run:hqrun-1:done")
            before = snapshot(base, project)
            for args, expected in ((target, b'["hq:run:hqrun-1:done"]\n'),
                                   (["--json", "--to-moru-session=SESSION.a-1"], b'["hq:run:hqrun-1:done"]\n'),
                                   (["--to-moru-session=other"], b"[]\n")):
                self.assertEqual(expected, subprocess.check_output([*command, *args], env=env))
            self.assertEqual(before, snapshot(base, project))

    def test_empty_targeted_status_does_not_read_or_clean_orphan_leases(self):
        from agent_mailbox_delivery import pending_hq_results

        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            project = base / "repo"
            env = environment(base)
            subprocess.run(["git", "init", "-q", str(project)], check=True, env=env)
            with patch.dict(os.environ, env, clear=True):
                for root in (project / ".moru/agent-mailbox", ReferenceMailboxStore(project).root):
                    store_orphan_leases(root)
                    (root / ".mailbox.lock").touch()
                before = snapshot(base, project)
                with patch("agent_mailbox_delivery._read_lease", side_effect=AssertionError):
                    self.assertEqual([], pending_hq_results(project, "claude", "session.A-1"))
                self.assertEqual(before, snapshot(base, project))

    def test_bound_tool_precedes_inherited_ids_and_explicit_runtime_wins(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            project = base / "project"
            env = {**environment(base), **BOUND_IDS}
            subprocess.run(["git", "init", "-q", str(project)], check=True, env=env)
            before = snapshot(base, project)
            command = [sys.executable, str(PROJECT / "scripts/agent-mailbox.py"),
                       "status", "--project", str(project), "--json"]
            for tool, runtime in BOUND_TOOLS:
                with self.subTest(tool=tool):
                    output = subprocess.check_output(command, env={**env, "MORU_AI_TOOL": tool})
                    self.assertEqual(json.loads(output)["runtime"], runtime)
            output = subprocess.check_output([*command, "--runtime", "codex"], env={**env, "MORU_AI_TOOL": "grok"})
            self.assertEqual(json.loads(output)["runtime"], "codex")
            self.assertEqual(before, snapshot(base, project))

    def test_project_option_does_not_consume_json_flag_even_when_directory_exists(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            env = {**environment(base), **BOUND_IDS, "MORU_AI_TOOL": "codex"}
            project = base / "--json"
            subprocess.run(["git", "init", "-q", str(project)], check=True, env=env)
            command = [sys.executable, str(PROJECT / "scripts/agent-mailbox.py"), "status"]
            invalid = subprocess.run([*command, "--project", "--json"], cwd=base, env=env, capture_output=True)
            self.assertEqual((invalid.returncode, invalid.stdout), (2, b""))
            output = subprocess.check_output([*command, "--project=--json", "--json"], cwd=base, env=env)
            self.assertEqual(json.loads(output)["runtime"], "codex")

    def test_run_packet_status_validates_bindings_and_remains_read_only(self):
        from agent_mailbox_store import MailboxStore
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            project = base / "프로젝트"
            store = MailboxStore(project)
            run_a, run_b = "1"*32, "2"*32
            packet = run_packet(project, run_a)
            path = store_packet(store.root / "runs" / run_a, packet)
            store_packet(store.root / "runs" / run_b, run_packet(project, run_b, pending=True))
            before = snapshot(base, project)
            self.assertEqual(store.status("claude"), dict(runtime="claude", pending=1, expired=1, acked=0, rejected=0))
            self.assertEqual(before, snapshot(base, project))
            for changes in invalid_run_fields():
                with self.subTest(changes=changes):
                    path.write_text(json.dumps({**packet, **changes}))
                    self.assertEqual(store.status("claude"),
                                     dict(runtime="claude", pending=1, expired=0, acked=0, rejected=1))

    def test_reference_result_metadata_validation(self):
        from agent_mailbox_reference import _read_reference_packet
        with tempfile.TemporaryDirectory() as temp:
            packet = result_packet("synthetic")
            path = Path(temp) / (packet["message_id"] + ".json")
            for session, key in [("s"*128, "k"*160), ("a-b.c_1", "result:1")]:
                valid = dict(packet, moru_session_id=session, dedupe_key=key)
                path.write_text(json.dumps(valid))
                self.assertEqual(valid, _read_reference_packet(path, "synthetic", "claude"))
            for invalid in (dict(moru_session_id="bad:id"), dict(dedupe_key="a"*161),
                            dict(moru_session_id="a"*129), dict(dedupe_key=False), dict(extra="x")):
                path.write_text(json.dumps({**packet, **invalid}))
                with self.assertRaises(ValueError):
                    _read_reference_packet(path, "synthetic", "claude")

    def test_offset_packet_lifetime_and_sender_oracle(self):
        from agent_mailbox_reference import _read_reference_packet
        with tempfile.TemporaryDirectory() as temp:
            packet = dict(result_packet("synthetic"), sender="hq",
                          created_at="2026-01-01T00:00:00.123+05:30",
                          expires_at="2025-12-31T15:00:00.123001-03:30")
            path = Path(temp) / (packet["message_id"] + ".json")
            for sender in ("hq", "agy"):
                packet["sender"] = sender
                path.write_text(json.dumps(packet))
                self.assertEqual(packet, _read_reference_packet(path, "synthetic", "claude"))
            for invalid in (dict(sender="foreign"), dict(expires_at="2025-12-31T15:00:00.123-03:30"),
                            dict(expires_at="2026-01-01T00:00:00+24:00")):
                path.write_text(json.dumps({**packet, **invalid}))
                with self.assertRaises(ValueError):
                    _read_reference_packet(path, "synthetic", "claude")

    def test_explicit_grok_and_inline_options_are_read_only(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            project = base / "a=b 한글"
            env = environment(base)
            subprocess.run(["git", "init", "-q", str(project)], check=True, env=env)
            root = project / ".moru/agent-mailbox/runs" / ("a" * 32) / "acked"
            for runtime in ("grok", "claude"):
                (root / runtime).mkdir(parents=True)
                (root / runtime / ("b" * 32 + ".json")).write_text("{}")
            before = snapshot(base, project)
            command = [sys.executable, str(PROJECT / "scripts/agent-mailbox.py"), "status",
                       f"--project={project}", "--json"]
            for options in (["--runtime=grok"], ["--runtime", "grok"]):
                output = subprocess.check_output(command + options, env=env)
                self.assertEqual(json.loads(output), dict(runtime="grok", pending=0,
                    expired=0, acked=1, rejected=0))
            invalid = subprocess.run(command + ["--runtime=GROK"], capture_output=True, env=env)
            self.assertNotEqual(0, invalid.returncode)
            self.assertEqual(before, snapshot(base, project))


class NativeMailboxStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="native-mailbox-status-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.entry, self.project = prepare(self.base)
        self.env = environment(self.base)
        self.git_only = self.base / "git-only"
        self.git_only.mkdir()
        (self.git_only / "git").symlink_to(shutil.which("git"))
        self.empty = self.base / "empty-path"
        self.empty.mkdir()
        with patch.dict(os.environ, self.env, clear=True):
            self.store = ReferenceMailboxStore(self.project)
        self.local = self.project / ".moru/agent-mailbox"

    def args(self, runtime="claude", json_output=True):
        return ["status", "--project", str(self.project), "--runtime", runtime, *(["--json"] if json_output else [])]

    def call(self, args=None, *, backend="auto", cwd=None, data=None, **overrides):
        return subprocess.run([str(self.entry), "agent-mailbox", *(args if args is not None else self.args())],
            cwd=cwd or self.project, input=data, capture_output=True, timeout=10,
            env={**self.env, "MORU_LAUNCHER_BACKEND": backend, **overrides})

    def parity(self, args=None, **env):
        before = snapshot(self.base, self.project)
        expected = self.call(args, backend="python", **env)
        self.assertEqual(0, expected.returncode, expected.stderr)
        self.assertFalse(expected.stderr)
        self.assertEqual(result(expected), result(self.call(args, **env)))
        self.assertEqual(result(expected), result(self.call(args, PATH=str(self.git_only), **env)))
        self.assertEqual(before, snapshot(self.base, self.project))
        return json.loads(expected.stdout) if "--json" in (args if args is not None else self.args()) else expected.stdout

    def receipts(self, root, count, runtime="claude"):
        directory = root / "acked" / runtime
        directory.mkdir(parents=True, exist_ok=True)
        for index in range(count):
            (directory / f"{index:032x}.json").write_text("not parsed by status")
        return directory

    def fallback(self, args=None, **env):
        before = snapshot(self.base, self.project)
        expected = self.call(args, backend="python", **env)
        self.assertEqual(result(expected), result(self.call(args, **env)))
        self.assertEqual(127, self.call(args, PATH=str(self.git_only), **env).returncode)
        self.assertEqual(before, snapshot(self.base, self.project))
        return expected

    def test_missing_empty_status_aliases_and_formats_create_nothing(self):
        for runtime in ("claude", "codex", "agy", "antigravity"):
            for json_output in (True, False):
                with self.subTest(runtime=runtime, json=json_output):
                    self.parity(self.args(runtime, json_output))
        self.assertFalse(self.local.exists())
        self.assertFalse(self.store.root.exists())
        done = self.call(PATH=str(self.empty))
        self.assertEqual((0, b'{"acked": 0, "expired": 0, "pending": 0, "rejected": 0, "runtime": "claude"}\n', b""), result(done))

    def test_both_stores_and_all_runs_contribute_ack_counts_with_runtime_isolation(self):
        self.receipts(self.store.root, 3)
        self.receipts(self.local / "runs" / ("a" * 32), 2)
        self.receipts(self.local / "runs" / ("b" * 32), 4)
        self.receipts(self.store.root, 7, "codex")
        self.receipts(self.store.root, 1, "antigravity")
        self.assertEqual(9, self.parity()["acked"])
        self.assertEqual(7, self.parity(self.args("codex"))["acked"])
        self.assertEqual(1, self.parity(self.args("agy"))["acked"])
        self.assertEqual(b"claude: pending=0 expired=0 acked=9 rejected=0\n", self.parity(self.args(json_output=False)))

    def test_grok_and_inline_status_options(self):
        self.receipts(self.store.root, 2, "grok")
        self.receipts(self.local / "runs" / ("a" * 32), 1, "grok")
        self.receipts(self.store.root, 4, "codex")
        self.assertEqual(3, self.parity(self.args("grok"))["acked"])
        self.assertEqual(3, self.parity(["status", "--runtime=grok", "--json",
                                        f"--project={self.project}"])["acked"])

    def test_bound_status_selects_only_the_explicit_tools_mailbox(self):
        counts = {"claude": 1, "codex": 2, "antigravity": 3, "grok": 4}
        for runtime, count in counts.items():
            self.receipts(self.store.root, count, runtime)
        for tool, runtime in BOUND_TOOLS:
            with self.subTest(tool=tool):
                data = self.parity(["status", "--project", str(self.project), "--json"],
                                   MORU_AI_TOOL=tool, **BOUND_IDS)
                self.assertEqual((runtime, counts[runtime]), (data["runtime"], data["acked"]))
        self.assertEqual(b"codex: pending=0 expired=0 acked=2 rejected=0\n",
                         self.parity(["status"], MORU_AI_TOOL="codex", **BOUND_IDS))
        self.assertEqual(1, self.parity(self.args("claude"), MORU_AI_TOOL="grok", **BOUND_IDS)["acked"])

    def test_bound_status_defers_unpaired_tools_and_ambiguous_arguments(self):
        args = ["status", "--json"]
        for overrides in ({"MORU_AI_TOOL": "grok", "GROK_SESSION_ID": " "},
                          {"MORU_AI_TOOL": "muse", "MUSE_SESSION_ID": "fixture"},
                          {"MORU_AI_TOOL": "unknown"}, {"MORU_AI_TOOL": ""}):
            self.fallback(args, **{**BOUND_IDS, **overrides})
        self.fallback([*args, "--to-moru-session="], MORU_AI_TOOL="codex", **BOUND_IDS)
        project = self.project / "--json"
        subprocess.run(["git", "init", "-q", str(project)], check=True, env=self.env)
        for options in ([], ["--runtime=codex"]):
            done = self.fallback(["status", *options, "--project", "--json"], MORU_AI_TOOL="codex", **BOUND_IDS)
            self.assertEqual(2, done.returncode)
        self.parity(["status", "--project=--json", "--json"], MORU_AI_TOOL="codex", **BOUND_IDS)

    def test_targeted_status_only_skips_python_for_quiet_stores(self):
        args = [*self.args(json_output=False), "--to-moru-session", "session.A-1"]
        self.assertEqual(b"[]\n", self.parity(args))
        self.assertEqual([], self.parity(["status", "--to-moru-session=x", "--json"],
                                         MORU_AI_TOOL="codex", **BOUND_IDS))
        for root in (self.local, self.store.root):
            root.mkdir(parents=True)
            # Python must create a missing lock, so the native reader must defer.
            self.assertEqual(127, self.call(args, PATH=str(self.git_only)).returncode)
            lock = root / ".mailbox.lock"
            self.assertFalse(lock.exists())
            lock.touch()
            self.assertEqual(b"[]\n", self.parity(args))
            store_orphan_leases(root)
            self.assertEqual(b"[]\n", self.parity(args))
        for extra in (["--to-moru-session=other"], ["--to-moru-session", "--json"]):
            self.fallback([*args, *extra])
        run_id = "b" * 32
        packet = run_packet(self.project, run_id, pending=True)
        path = store_packet(self.local / "runs" / run_id, packet)
        self.assertEqual(b"[]\n", self.fallback(args).stdout)
        path.unlink()
        with patch.dict(os.environ, self.env, clear=True):
            self.store.enqueue(sender="hq", recipient="claude", kind="task", body="Result",
                               ttl_seconds=3600, moru_session_id="session.A-1", dedupe_key="hq:run:hqrun-1:done")
        self.assertEqual(b'["hq:run:hqrun-1:done"]\n', self.fallback(args).stdout)

    def test_orphan_leases_do_not_hide_packets_needing_quarantine_or_expiry(self):
        args = [*self.args(), "--to-moru-session=session.A-1"]
        for root in (self.local, self.store.root):
            store_orphan_leases(root)
            (root / ".mailbox.lock").touch()
        run_id = "b" * 32
        for root in (self.local, self.store.root, self.local / "runs" / run_id):
            packet = (result_packet(self.store.repository_id) if root == self.store.root
                      else run_packet(self.project, run_id))
            path = store_packet(root, packet)
            for content in (path.read_bytes(), b"{"):
                path.write_bytes(content)
                before = snapshot(self.base, self.project)
                self.assertEqual(127, self.call(args, PATH=str(self.git_only)).returncode)
                self.assertEqual(before, snapshot(self.base, self.project))
            path.unlink()

    def test_targeted_status_defers_failed_git_and_redirected_lock(self):
        args = [*self.args(), "--to-moru-session=session"]
        self.local.mkdir(parents=True)
        (self.local / ".mailbox.lock").touch()
        (self.local / ".mailbox").symlink_to("alternate")
        (self.local / ".alternate.lock").touch()
        self.assertEqual(b"[]\n", self.fallback(args).stdout)
        (self.local / ".mailbox").unlink()
        with patch.dict(os.environ, self.env, clear=True):
            self.store.enqueue(sender="hq", recipient="claude", kind="task", body="Result",
                               ttl_seconds=3600, moru_session_id="session", dedupe_key="hq:run:hqrun-2:done")
        failed = self.base / "failed-git"
        failed.mkdir()
        git = failed / "git"
        git.write_text("#!/bin/sh\nexit 1\n")
        git.chmod(0o755)
        self.assertEqual(127, self.call(args, PATH=str(failed)).returncode)
        (failed / "python3").symlink_to(sys.executable)
        self.assertEqual((0, b'["hq:run:hqrun-2:done"]\n', b""), result(self.call(args, PATH=str(failed))))

    def test_ack_suffixes_directories_and_ignored_state_match_python(self):
        for root in (self.store.root, self.local / "runs" / ("a" * 32)):
            acked = self.receipts(root, 1)
            (acked / "directory.json").mkdir()
            (acked / ".hidden.json").write_bytes(b"\xff")
            (acked / ".json").touch()
            (acked / "ignored.JSON").touch()
            (acked / "ignored.link").symlink_to(self.base / "absent")
        for category in ("leases", "rejected", "task-continuation"):
            folder = self.local / category / "claude"
            folder.mkdir(parents=True)
            (folder / "ignored.json").write_text("ignored")
        self.assertEqual(6, self.parity()["acked"])

    def test_explicit_relative_home_and_default_nearest_repo_selection(self):
        self.receipts(self.store.root, 2)
        nested = self.project / "nested"
        nested.mkdir()
        for args, cwd in ((["status", "--runtime", "claude", "--json"], nested),
                          (["status", "--runtime", "claude", "--project", "..", "--json"], nested),
                          (["status", "--json", "--runtime", "claude", "--project", "."], self.project)):
            self.assertEqual(2, self.parity(args, cwd=cwd)["acked"])
        home_project = self.base / "home/plain"
        home_project.mkdir()
        self.assertEqual(0, self.parity(["status", "--project", "~/plain", "--runtime", "claude", "--json"])["acked"])

    def test_state_home_relative_current_home_and_default_expansion(self):
        repo = self.store.root.name
        cases = [("relative-state", self.project / "relative-state"),
                 ("~/alt-state", self.base / "home/alt-state"),
                 ("", self.base / "home/.moru"),
                 ("\x1c" + str(self.base / "whitespace-state") + "\x1f", self.base / "whitespace-state")]
        for raw, path in cases:
            with self.subTest(raw=raw):
                self.receipts(path / "agent-mailbox" / repo, 1)
                # The shared native environment guard deliberately delegates
                # relative and tilde state overrides to Python for every alias.
                if raw in ("relative-state", "~/alt-state"):
                    self.assertEqual(1, json.loads(self.fallback(MORU_STATE_HOME=raw).stdout)["acked"])
                else:
                    self.assertEqual(1, self.parity(MORU_STATE_HOME=raw)["acked"])

    def test_linked_worktrees_share_reference_but_not_legacy_ack_counts(self):
        subprocess.run(["git", "-C", str(self.project), "-c", "user.email=fixture@example.invalid",
            "-c", "user.name=fixture", "commit", "--allow-empty", "-qm", "fixture"], env=self.env, check=True)
        linked = self.base / "linked"
        subprocess.run(["git", "-C", str(self.project), "worktree", "add", "-q", "-b", "mailbox-linked", str(linked)],
            env=self.env, check=True)
        self.receipts(self.store.root, 2)
        self.receipts(self.local / "runs" / ("a" * 32), 3)
        self.assertEqual(5, self.parity()["acked"])
        self.assertEqual(2, self.parity(["status", "--project", str(linked), "--runtime", "claude", "--json"])["acked"])

    def test_missing_git_retains_python_project_identity_fallback(self):
        key = hashlib.sha256(str(self.project).encode()).hexdigest()[:24]
        self.receipts(self.base / "state/agent-mailbox" / key, 4)
        args = self.args()
        expected = subprocess.run([sys.executable, str(PROJECT / "scripts/agent-mailbox.py"), *args],
            env={**self.env, "PATH": str(self.empty)}, cwd=self.project, capture_output=True, timeout=10)
        self.assertEqual(0, expected.returncode, expected.stderr)
        self.assertEqual(4, json.loads(expected.stdout)["acked"])
        self.assertEqual(result(expected), result(self.call(PATH=str(self.empty))))

    def test_definite_rejections_count_in_both_stores_and_preserve_fallback(self):
        run = "1"*32
        root = self.local / "runs" / run
        packet = run_packet(self.project, run, pending=True)
        store_boundary_packets(root, packet)
        store_boundary_packets(self.store.root, result_packet(self.store.repository_id))
        self.receipts(root, 1)
        self.assertEqual(self.parity(), dict(runtime="claude", pending=1, expired=1, acked=1, rejected=4))
        self.assertEqual(self.parity(self.args(json_output=False)),
                         b"claude: pending=1 expired=1 acked=1 rejected=4\n")
        self.assertEqual(self.parity(self.args("codex")),
                         dict(runtime="codex", pending=0, expired=0, acked=0, rejected=2))
        # Malformed JSON in a valid UTF-8 file still requires Python.
        path = store_packet(root, dict(packet, message_id="d"*32))
        path.write_bytes(b"{broken")
        self.assertEqual(5, json.loads(self.fallback().stdout)["rejected"])
        path.unlink()
        path.symlink_to("c"*32 + ".json")
        self.assertEqual(1, self.fallback().returncode)

    def test_reference_packets_count_natively_and_malformed_replays_without_changes(self):
        from datetime import datetime, timezone
        for mode in ("pending", "expired", "malformed"):
            if mode == "expired": self.store._clock = lambda: datetime(2000, 1, 1, tzinfo=timezone.utc)
            with patch.dict(os.environ, self.env, clear=True):
                packet = self.store.enqueue(sender="codex", recipient="claude", kind="review", body="Synthetic fixture.", ttl_seconds=60)
            path = self.store.root / "inbox/claude" / (packet["message_id"] + ".json")
            if mode == "malformed": path.write_text("{broken")
            if mode == "malformed":
                self.assertEqual(1, json.loads(self.fallback().stdout)["rejected"])
            else:
                self.assertEqual(1, self.parity()[mode])
                self.parity(self.args(json_output=False))
            path.unlink()

    def test_hq_result_offset_status(self):
        packet = dict(result_packet(self.store.repository_id), sender="hq",
                      created_at="2000-01-01T09:00:00.123+09:00",
                      expires_at="1999-12-31T19:00:01.123-05:00")
        path = self.store.root / "inbox/claude" / (packet["message_id"] + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(packet))
        self.assertEqual(1, self.parity()["expired"])

    def test_result_status_with_optional_metadata(self):
        packet = result_packet(self.store.repository_id)
        path = self.store.root / "inbox/claude" / (packet["message_id"] + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        for omitted in (None, "dedupe_key", "moru_session_id"):
            path.write_text(json.dumps({k:v for k,v in packet.items() if k != omitted}))
            self.assertEqual(1, self.parity()["expired"])
        path.write_text(json.dumps(dict(packet, moru_session_id="bad:id")))
        self.assertEqual(1, json.loads(self.fallback().stdout)["rejected"])

    def test_valid_run_packets_contribute_to_combined_status_without_delivery(self):
        run_a, run_b = "1"*32, "2"*32
        root = self.local / "runs" / run_a
        packet = run_packet(self.project, run_a)
        store_packet(root, packet)
        later = run_packet(self.project, run_b, pending=True)
        del later["dedupe_key"], later["moru_session_id"]
        store_packet(self.local / "runs" / run_b, later)
        store_packet(root, {**packet, "recipient": "codex"})
        store_packet(self.store.root, result_packet(self.store.repository_id))
        self.receipts(root, 2)
        self.receipts(self.store.root, 1)
        self.assertEqual(self.parity(), dict(runtime="claude", pending=1, expired=2, acked=3, rejected=0))
        self.assertEqual(self.parity(self.args("codex"))["expired"], 1)
        self.parity(self.args(json_output=False))

    def test_uncertain_run_packet_defers_whole_status_to_python(self):
        run = "1"*32
        packet = run_packet(self.project, run)
        root = self.local / "runs" / run
        path = store_packet(root, packet)
        store_packet(root, run_packet(self.project, run, message_id="b"*32, pending=True))
        for changes in invalid_run_fields():
            with self.subTest(changes=changes):
                path.write_text(json.dumps({**packet, **changes}))
                self.assertEqual(json.loads(self.fallback().stdout),
                                 dict(runtime="claude", pending=1, expired=0, acked=0, rejected=1))
        path.unlink()
        path.symlink_to("b"*32 + ".json")
        self.assertEqual(self.fallback().returncode, 1)

    def test_run_inbox_limit_is_aggregate_and_independent_of_acks(self):
        for run in ("1"*32, "2"*32):
            root = self.local / "runs" / run
            self.receipts(root, 64)
            for index in range(64):
                store_packet(root, run_packet(self.project, run, message_id=f"{index:032x}"))
        self.assertEqual(self.parity(), dict(runtime="claude", pending=0, expired=128, acked=128, rejected=0))
        store_packet(root, run_packet(self.project, run))
        self.assertEqual(self.fallback().returncode, 1)

    def test_legacy_inbox_any_json_replays_canonical_rejection(self):
        inbox = self.local / "runs" / ("a" * 32) / "inbox/claude"
        inbox.mkdir(parents=True)
        (inbox / "invalid.json").write_text("{}")
        self.assertEqual(1, json.loads(self.fallback().stdout)["rejected"])

    def test_exact_file_and_run_limits_and_error_fallback(self):
        directory = self.receipts(self.store.root, 128)
        local = self.receipts(self.local / "runs" / ("a" * 32), 64)
        self.receipts(self.local / "runs" / ("b" * 32), 64)
        self.assertEqual(256, self.parity()["acked"])
        (local / "extra.json").touch()
        self.assertEqual(1, self.fallback().returncode)
        (local / "extra.json").unlink()
        (directory / "extra.json").touch()
        self.assertEqual(1, self.fallback().returncode)
        (directory / "extra.json").unlink()
        bad = self.local / "runs/invalid"
        bad.mkdir()
        self.assertEqual(1, self.fallback().returncode)
        bad.rmdir()
        for index in range(2, 65): (self.local / "runs" / f"{index:032x}").mkdir()
        self.assertEqual(1, self.fallback().returncode)

    def test_symlinked_store_or_receipt_keeps_python_errors_and_no_external_writes(self):
        directory = self.receipts(self.store.root, 1)
        target = self.base / "external.json"
        target.write_text("untouched")
        link = directory / "linked.json"
        link.symlink_to(target)
        self.assertEqual(1, self.fallback().returncode)
        self.assertEqual("untouched", target.read_text())
        link.unlink()
        original = self.store.root
        moved = original.with_name("moved")
        original.rename(moved)
        original.symlink_to(moved, target_is_directory=True)
        self.assertEqual(1, self.fallback().returncode)

    def test_unsupported_commands_flags_and_session_inference_remain_python(self):
        cases = [["--help"], ["status"], ["status", "--runtime", "CLAUDE"],
                 [*self.args(), "--json"], [*self.args(), "--unknown"],
                 ["receive", "--project", str(self.project), "--runtime", "claude", "--json"],
                 ["status", "--project", str(self.base / "absent"), "--runtime", "claude"]]
        for args in cases:
            with self.subTest(args=args): self.fallback(args)
        self.fallback(["status", "--project", str(self.project), "--json"], CODEX_THREAD_ID="synthetic-status")
        self.assertEqual(127, self.call(PATH=str(self.git_only), PYTHONVERBOSE="1").returncode)


if __name__ == "__main__":
    unittest.main()
