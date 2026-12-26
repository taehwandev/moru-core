"""Stop history over real Python Stop gates and the isolated native launcher."""
from datetime import datetime
import hashlib
import itertools
import json
import shlex
import shutil
import subprocess
import sys
import unittest

import test_native_stop_active as active
from native_mailbox_support import snapshot
from native_pretool_support import encode, environment, result
from native_stop_support import markers
from agent_continuation_packet import canonical_packet_bytes, validate_continuation_packet

STATES = ("interrupted", "blocked", "paused", "resuming", "failed", "reconcile_required")
OUTSIDE_STOP = ("failed", "reconcile_required")


def save(registry, rows):
    registry.write_text(json.dumps(dict(schema_version=1, runs=rows), indent=2, sort_keys=True) + "\n")


def inactive_rows(case, count):
    """Distinct registry claims with no remaining preflight on disk."""
    rows = []
    for n in range(count):
        ident = f"{10000+n:032x}"
        key = hashlib.sha256(f".moru/runs/{ident}/preflight.json".encode()).hexdigest()
        rows.append(dict(case.run_data.run, run_id=ident, evidence_key=key, state=OUTSIDE_STOP[n % 2]))
    return rows


def historical(case, state, owner="foreign", generation=1, phase="acting", receipt=False,
               *, project=None, active_run=False, number=1):
    """Bind a distinct, canonical run without transitioning the current one."""
    root = project or case.project
    sid, runtime = "bound-session", case.runtime
    if owner == "foreign":
        sid = "other"
    elif owner == "runtime":
        runtime = "codex" if runtime == "claude" else "claude"
    elif owner == "cli":
        runtime = "cli"
    ident = f"{number:032x}"
    relative = f".moru/runs/{ident}/preflight.json"
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    row = dict(case.run_data.run, run_id=ident, state=state, resume_generation=generation,
               project_id=hashlib.sha256(str(root).encode()).hexdigest(),
               evidence_key=hashlib.sha256(relative.encode()).hexdigest())
    stamp = dict(runtime=runtime, session_id=sid, resume_generation=1)
    path.write_text(json.dumps(dict(case.run_data.binding, runtime_session=stamp, project=str(root))))
    packet = json.loads(case.packet.read_bytes())
    packet.update(run_id=ident, phase=phase)
    packet["binding"]["file_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    if phase == "acting":
        packet["work"]["remaining_work"] = [dict(checkpoint="verify", action="Check the remaining fixture")]
    if phase == "blocked":
        packet["work"]["blockers"] = ["Awaiting a decision"]
    assert not validate_continuation_packet(packet)
    checkpoint = path.with_name("continuation.json")
    checkpoint.write_bytes(canonical_packet_bytes(packet))
    checkpoint.chmod(0o600)
    debt = path.with_name("pending-publication.json")
    if receipt:
        debt.write_text(json.dumps(dict(schema_version=1, run_id=ident,
            evidence_sha256=packet["binding"]["file_sha256"], base_head="a"*40,
            items=[dict(checkpoint="publication.push", state="pending")])))
    else:
        debt.unlink(missing_ok=True)
    save(root / ".moru/run-registry.json", [row, case.run_data.run] if active_run else [row])
    return path


class StopHistoryTests(unittest.TestCase):
    def fixture(self, runtime):
        self.doCleanups()
        case = active.ActiveStopTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.start_run(runtime)
        self.assertTrue(case.launcher.with_name("moru-hook-native").is_file())
        return case

    def compare(self, c, native, *, peer=None, reminder=False, changes=False):
        def files():
            return snapshot(c.base, c.project) | (snapshot(c.base, peer) if peer else {})

        raw = b" \t" + encode(c.payload) + b"\r\n"
        before = files()
        c.calls.write_text("")
        trapped = c.call(trapped=True, data=raw)
        self.assertEqual(active.SILENT if native else (91, raw, b""), trapped)
        self.assertEqual([] if native else [c.runtime + "-stop-gate"], c.calls.read_text().splitlines())
        self.assertEqual(before, files())
        # Keep the same optional progress advisor in both executions.
        direct = subprocess.run([sys.executable, str(c.launcher), c.runtime + "-stop-gate"],
                                input=raw, capture_output=True, cwd=c.project,
                                env=environment(c.base), timeout=45)
        expected = result(direct)
        after = files()
        self.assertEqual((0, b""), (expected[0], expected[2]))
        if reminder:
            self.assertEqual("block", json.loads(expected[1])["decision"])
        else:
            self.assertEqual(active.SILENT, expected)
        if not changes:
            self.assertEqual(before, after)
        registry = str(c.registry.relative_to(c.base))
        for name in after.keys() - before.keys():
            self.assertEqual("file", after[name][0])
            (c.base / name).unlink()
        c.registry.write_bytes(before[registry][1])
        self.assertEqual(before, files())
        if not native:
            self.assertEqual(expected, c.call(data=raw))
            replay = files()
            if after[registry] != before[registry]:
                # Only the UTC sample varies between two Python subprocesses.
                old, new = [json.loads(s[registry][1])["runs"][0] for s in (after, replay)]
                self.assertEqual("blocked", old["state"])
                self.assertEqual(old, dict(new, updated_at=old["updated_at"]))
                datetime.fromisoformat(new["updated_at"])
                after[registry] = ("file", after[registry][1].replace(
                    old["updated_at"].encode(), new["updated_at"].encode()))
            self.assertEqual(after, replay)
            for name in replay.keys() - before.keys():
                (c.base / name).unlink()
            c.registry.write_bytes(before[registry][1])

    def test_state_owner_runtime_generation_phase_receipt(self):
        for runtime in active.RUNTIMES:
            c = self.fixture(runtime)
            for state, owner, gen, phase, receipt in itertools.product(
                    STATES, ("same", "foreign", "runtime"), (1, 2), ("acting", "blocked"), (False, True)):
                with self.subTest(runtime=runtime, state=state, owner=owner,
                                  generation=gen, phase=phase, receipt=receipt):
                    historical(c, state, owner, gen, phase, receipt)
                    held = state in ("paused", "resuming") and owner == "same" and gen == 1
                    native = state in OUTSIDE_STOP or (owner != "same" and gen == 1 and not receipt)
                    self.compare(c, native, reminder=held and phase == "acting", changes=held)

    def test_history_and_one_active_claim(self):
        for runtime in active.RUNTIMES:
            c = self.fixture(runtime)
            for state in STATES:
                with self.subTest(runtime=runtime, state=state):
                    historical(c, state, active_run=True)
                    c.assert_interrupted()
                    historical(c, state, owner="same", active_run=True)
                    if state in OUTSIDE_STOP:
                        c.assert_interrupted()
                    else:
                        c.assert_replays()
            historical(c, "interrupted", active_run=True)
            original = c.packet.read_bytes()
            packet = json.loads(original)
            packet["work"]["remaining_work"] = [{"checkpoint": "delivery", "action": "Finish work"}]
            c.packet.write_bytes(canonical_packet_bytes(packet))
            self.compare(c, False, reminder=True, changes=True)
            c.packet.write_bytes(original)
            markers(c.project, "bound-session", closed=False)
            self.compare(c, False, reminder=True, changes=True)

    def test_peer_history_and_local_reminders(self):
        for runtime in active.RUNTIMES:
            c = self.fixture(runtime)
            peer = c.project.parent / "peer"
            subprocess.run(["git", "-C", c.project, "worktree", "add", "-q", "--detach", peer],
                           check=True, capture_output=True, timeout=15)
            save(c.registry, [])
            (peer / ".moru").mkdir()
            for name in (".state.lock.lock", ".run-registry.json.lock"):
                (peer / ".moru" / name).touch()
            for state in STATES:
                with self.subTest(runtime=runtime, state=state):
                    historical(c, state, project=peer)
                    self.compare(c, True, peer=peer)
                    historical(c, state, owner="same", project=peer)
                    self.compare(c, state in OUTSIDE_STOP, peer=peer)
            historical(c, "blocked", project=peer)
            historical(c, "completed", owner="same", phase="done", receipt=True)
            self.compare(c, False, peer=peer, reminder=True)
            historical(c, "completed", owner="same", phase="done", receipt=True, project=peer)
            historical(c, "interrupted")
            self.compare(c, False, peer=peer, reminder=True)
            registry = peer / ".moru/run-registry.json"
            save(registry, inactive_rows(c, 299) + json.loads(registry.read_bytes())["runs"])
            self.compare(c, False, peer=peer, reminder=True)

    def test_absent_checkout_is_distinct_from_a_missing_git_file(self):
        for runtime in active.RUNTIMES:
            c = self.fixture(runtime)
            parent = c.project.parent / "retired"
            peer = parent / "linked"
            subprocess.run(["git", "-C", c.project, "worktree", "add", "-q", "--detach", peer],
                           check=True, capture_output=True, timeout=15)
            (peer / ".moru").mkdir()
            for name in (".state.lock.lock", ".run-registry.json.lock"):
                (peer / ".moru" / name).touch()
            historical(c, "completed", owner="same", phase="done", receipt=True, project=peer)
            historical(c, "blocked", phase="blocked")
            saved = parent.rename(c.project.parent / "parked")
            self.compare(c, True, peer=saved / peer.name)
            parent.symlink_to(c.base / "missing")
            c.assert_replays()
            parent.unlink()
            saved.rename(parent)
            (peer / ".git").rename(peer / "saved-marker")
            self.compare(c, False, peer=peer, reminder=True)
            (peer / "saved-marker").rename(peer / ".git")
            self.compare(c, False, peer=peer, reminder=True)

    def test_large_history_never_hides_a_reminder(self):
        for runtime in active.RUNTIMES:
            c = self.fixture(runtime)
            padding = inactive_rows(c, 1025)
            save(c.registry, padding[:1024])
            self.assertLess(c.registry.stat().st_size, 1024 * 1024)
            self.compare(c, True)
            save(c.registry, padding)
            self.assertLess(c.registry.stat().st_size, 1024 * 1024)
            c.assert_replays()
            historical(c, "completed", owner="same", phase="done", receipt=True)
            owing = json.loads(c.registry.read_bytes())["runs"][0]
            historical(c, "completed", owner="same", phase="done", number=2)
            newer = json.loads(c.registry.read_bytes())["runs"][0]
            for rows in ([owing, *padding[:998], newer], [newer, *padding[:998], owing]):
                save(c.registry, rows)
                self.compare(c, False, reminder=True)
            for field in ("run_id", "evidence_key"):
                save(c.registry, [newer, dict(padding[0], **{field: newer[field]})])
                c.assert_replays()
            historical(c, "paused", owner="same")
            save(c.registry, json.loads(c.registry.read_bytes())["runs"] + padding[:299])
            self.compare(c, False, reminder=True, changes=True)
            save(c.registry, padding[:299] + [c.run_data.run])
            c.assert_interrupted()

    def test_foreign_decisions_require_a_valid_packet(self):
        c = self.fixture("codex")
        path = historical(c, "blocked", phase="blocked").with_name("continuation.json")
        packet = json.loads(path.read_bytes())
        decision = dict(id="boundary-2", status="accepted", text="Keep existing behavior")
        packet["work"]["decisions"] = [decision]
        self.assertFalse(validate_continuation_packet(packet))
        path.write_bytes(canonical_packet_bytes(packet))
        self.compare(c, True)
        for invalid in (dict(id=".bad"), dict(status="unknown"), dict(extra=True), dict(text="x"*281)):
            packet["work"]["decisions"] = [dict(decision, **invalid)]
            self.assertTrue(validate_continuation_packet(packet))
            path.write_bytes(canonical_packet_bytes(packet))
            c.assert_replays()

    def test_registry_changes_between_candidate_and_locked_read(self):
        for runtime in active.RUNTIMES:
            c = self.fixture(runtime)
            historical(c, "blocked", phase="blocked")
            git = c.trap / "git"
            git.unlink()
            head, saved = c.project / ".git/HEAD", c.base / "head"
            raw = b" \n" + encode(c.payload) + b"\r\n"
            for change in (False, True):
                # Force mailbox identity through Git between the two observations.
                # Even a replacement with identical parsed JSON must replay.
                original = c.registry.read_bytes()
                git.write_text(
                    "#!/bin/sh\n"
                    f"if [ -f {shlex.quote(str(saved))} ]; then\n"
                    f"  /bin/mv {shlex.quote(str(saved))} {shlex.quote(str(head))} || exit 1\n"
                    + (f"  echo >> {shlex.quote(str(c.registry))}\n" if change else "")
                    + f"fi\nexec {shlex.quote(shutil.which('git'))} \"$@\"\n")
                git.chmod(0o700)
                head.rename(saved)
                c.calls.write_text("")
                self.assertEqual((91, raw, b"") if change else active.SILENT, c.call(trapped=True, data=raw))
                self.assertTrue(head.is_file())
                self.assertEqual(original + (b"\n" if change else b""), c.registry.read_bytes())
                self.assertEqual([runtime + "-stop-gate"] if change else [], c.calls.read_text().splitlines())

    def test_uncertainty_replays_before_any_effect(self):
        c = self.fixture("codex")
        for phase in ("scoped", "verifying", "reviewing", "reconcile_required"):
            historical(c, "interrupted", phase=phase)
            self.compare(c, True)
        historical(c, "interrupted", owner="cli")
        c.assert_replays()
        path = historical(c, "interrupted")
        packet = path.with_name("continuation.json")
        original = json.loads(packet.read_bytes())
        for value in [b"{", b" " * 24577, canonical_packet_bytes(dict(original, generation=-1)),
                      canonical_packet_bytes(dict(original, drift={})),
                      canonical_packet_bytes(dict(original, phase="unknown"))]:
            packet.write_bytes(value)
            c.assert_replays()
        path = historical(c, "blocked")
        row = json.loads(c.registry.read_bytes())["runs"][0]
        save(c.registry, [row, dict(row, state="cancelled")])
        c.assert_replays()
        save(c.registry, [row])
        path.write_bytes(path.read_bytes() + b" ")
        c.assert_replays()
        path.unlink()
        c.assert_replays()
        rows = []
        for i in range(129):
            historical(c, "interrupted", number=i+1)
            rows.append(json.loads(c.registry.read_bytes())["runs"][0])
        save(c.registry, rows[:64])
        self.compare(c, True)
        save(c.registry, rows[:128])
        self.compare(c, True)
        save(c.registry, rows)
        c.assert_replays()
        for row in rows[:4]:
            path = c.registry.parent / "runs" / row["run_id"] / "preflight.json"
            path.write_bytes(path.read_bytes().ljust(1024 * 1024, b" "))
            packet = path.with_name("continuation.json")
            data = json.loads(packet.read_bytes())
            data["binding"]["file_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            packet.write_bytes(canonical_packet_bytes(data))
        save(c.registry, rows[:5])
        c.assert_replays()
        save(c.registry, rows[:4])
        self.compare(c, True)
        save(c.registry, rows[3:4])
        self.compare(c, True)
        path.write_bytes(path.read_bytes() + b" ")
        data["binding"]["file_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        packet.write_bytes(canonical_packet_bytes(data))
        c.assert_replays()
