"""owner: mailbox delivery races; allowed imports: stdlib, shared mailbox receiver and stores;
forbidden imports: user configuration, native builds; callers/tests: unittest;
verification: separate receivers, real lease files and receipt counts in temporary homes.
"""
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
import multiprocessing
import os
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_mailbox_hook as hook
from agent_mailbox_delivery import LEASE_SECONDS, SessionDelivery
from agent_mailbox_reference import ReferenceMailboxStore

RUNTIMES = ("claude", "codex", "antigravity", "grok")
SPAWN = multiprocessing.get_context("spawn")


def receive(project, runtime, barrier, output):
    original = SessionDelivery.claim

    def claim(delivery, **kwargs):
        packets = original(delivery, **kwargs)
        barrier.wait(timeout=15)
        return packets

    payload = {"session_id": "same", "cwd": str(project)}
    with patch.object(SessionDelivery, "claim", claim), redirect_stdout(io.StringIO()) as text:
        if runtime in ("antigravity", "grok"):
            print(hook.deliver_mailbox_text(project, runtime, "same"))
        elif hook.deliver(payload, runtime) != 0:
            raise RuntimeError("prompt delivery failed")
        output.send(text.getvalue())


STEPS = ("begin", "claim", "render", "output", "mark", "ack")


def controlled_receiver(project, channel):
    while True:
        step, runtime = channel.recv()
        result = []
        if step == "stop":
            return
        if step == "begin":
            delivery = SessionDelivery(project, runtime, "same")
            result = delivery.acknowledge()
        elif step == "claim":
            packets = delivery.claim()
            ids = [packet["message_id"] for packet in packets]
        elif step == "render":
            text = hook._context(packets, project) if packets else ""
        elif step == "output":
            result = text
        elif step == "mark":
            delivery.mark_delivered(ids)
        elif step == "ack":
            result = delivery.acknowledge()
        channel.send(result)


@contextmanager
def receiver(project):
    parent, child = SPAWN.Pipe()
    proc = SPAWN.Process(target=controlled_receiver, args=(project, child))
    proc.start()
    child.close()

    def step(name, runtime):
        parent.send((name, runtime))
        if not parent.poll(15):
            raise TimeoutError(name)
        return parent.recv()

    try:
        yield proc, step
    finally:
        if proc.is_alive():
            parent.send(("stop", None))
        parent.close()
        proc.join(10)
        if proc.is_alive():
            proc.kill()
            proc.join()


class MailboxOverlap(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        (self.project / ".git").mkdir()
        env = patch.dict(os.environ, HOME=str(self.project), MORU_STATE_HOME=str(self.project / "state"),
                         MORU_LAUNCHER_BACKEND="python", MORU_SESSION_ID="", MORU_PROJECTS_JSON="")
        env.start()
        self.addCleanup(env.stop)
        self.store = ReferenceMailboxStore(self.project)

    def send(self, runtime, **options):
        packet = self.store.enqueue(sender="hq", recipient=runtime, kind="result",
                                    body="One packet", ttl_seconds=7200, **options)
        return packet["message_id"]

    def test_overlap_after_claim(self):
        for runtime in RUNTIMES:
            with self.subTest(runtime=runtime):
                mid = self.send(runtime)
                barrier = SPAWN.Barrier(2)
                readers = []
                for _ in range(2):
                    rx, tx = SPAWN.Pipe(duplex=False)
                    proc = SPAWN.Process(target=receive, args=(self.project, runtime, barrier, tx))
                    proc.start()
                    tx.close()
                    readers.append((proc, rx))
                copies = 0
                for proc, rx in readers:
                    with rx:
                        self.assertTrue(rx.poll(25))
                        copies += rx.recv().count(mid)
                    proc.join(10)
                    self.assertEqual(0, proc.exitcode)
                self.assertEqual([mid], SessionDelivery(self.project, runtime, "same").acknowledge())
                self.assertEqual(1, copies)

    def test_each_delivery_boundary(self):
        with receiver(self.project) as (_, first), receiver(self.project) as (_, second):
            for runtime in RUNTIMES:
                for cut in range(1, len(STEPS) + 1):
                    with self.subTest(runtime=runtime, after=STEPS[cut - 1]):
                        mid = self.send(runtime)
                        events = [first(s, runtime) for s in STEPS[:cut]]
                        events.extend(second(s, runtime) for s in STEPS)
                        events.extend(first(s, runtime) for s in STEPS[cut:])
                        self.check_events(events, [mid])

    def check_events(self, events, expected):
        texts = [s for s in events if isinstance(s, str)]
        self.assertEqual(len(expected), sum(s.count("message_id=") for s in texts))
        for mid in expected:
            self.assertEqual(1, sum(s.count(mid) for s in texts))
        self.assertCountEqual(expected, [mid for event in events if isinstance(event, list) for mid in event])

    def test_random_interleavings(self):
        rng = random.Random(9837)
        with receiver(self.project) as (_, first), receiver(self.project) as (_, second):
            for case in range(200):
                runtime = RUNTIMES[case % len(RUNTIMES)]
                schedule = [first, second] * len(STEPS)
                rng.shuffle(schedule)
                expected = [self.send(runtime) for _ in range(rng.randint(1, 3))]
                progress = {first: 0, second: 0}
                events = []
                with self.subTest(case=case, runtime=runtime):
                    for run in schedule:
                        name = STEPS[progress[run]]
                        events.append(run(name, runtime))
                        progress[run] += 1
                        if name == "claim" and min(progress.values()) < 2:
                            expected.append(self.send(runtime))
                    self.check_events(events, expected)
                    self.assertEqual(0, self.store.status(runtime)["pending"])

    def test_killed_receiver(self):
        for runtime in RUNTIMES:
            for cut in range(1, len(STEPS) + 1):
                with self.subTest(runtime=runtime, after=STEPS[cut - 1]):
                    mid = self.send(runtime)
                    with receiver(self.project) as (holder, run):
                        events = [run(s, runtime) for s in STEPS[:cut]]
                        holder.kill()
                        holder.join(10)
                        self.assertLess(holder.exitcode, 0)
                    retry = SessionDelivery(self.project, runtime, "same")
                    previous = retry.acknowledge()
                    ids = [p["message_id"] for p in retry.claim()]
                    # Output without a durable mark is ambiguous. Retry it.
                    self.assertEqual([mid] if cut < 5 else [], ids)
                    if ids:
                        retry.mark_delivered(ids)
                    receipts = [m for e in events if isinstance(e, list) for m in e]
                    self.assertEqual([mid], receipts + previous + retry.acknowledge())

    def test_expiry_and_stale_completion(self):
        mid = self.send("codex")
        now = datetime.now(timezone.utc)
        first = SessionDelivery(self.project, "codex", "same", clock=lambda: now)
        second = SessionDelivery(self.project, "codex", "same", clock=lambda: now)
        self.assertEqual(mid, first.claim()[0]["message_id"])
        now -= timedelta(hours=3)
        self.assertEqual([], second.claim())
        now += timedelta(hours=3, seconds=LEASE_SECONDS + 1)
        self.assertEqual(mid, second.claim()[0]["message_id"])
        first.mark_delivered([mid])
        self.assertEqual([], first.acknowledge())
        second.mark_delivered([mid])
        self.assertEqual([mid], second.acknowledge())

    def test_uncertain_and_legacy_leases(self):
        for owner in (None, "bad", {}, {"pid": -1}, {"pid": True}, {"pid": 2**64}):
            mid = self.send("codex")
            lease = self.store.lease_dir("codex") / (mid + ".json")
            lease.parent.mkdir(parents=True, exist_ok=True)
            future = datetime.now(timezone.utc) + timedelta(minutes=5)
            record = dict(session_id="same", state="claimed", expires_at=future.isoformat())
            if owner is not None:
                record["owner"] = owner
            lease.write_text(json.dumps(record))
            retry = SessionDelivery(self.project, "codex", "same")
            self.assertEqual(mid, retry.claim()[0]["message_id"])
            retry.mark_delivered([mid])
            self.assertNotIn("owner", json.loads(lease.read_bytes()))
            self.assertEqual([mid], retry.acknowledge())

    def test_wall_clock_rollback_cannot_extend_the_lease_forever(self):
        mid = self.send("codex")
        holder = SessionDelivery(self.project, "codex", "same")
        holder.claim()
        earlier = datetime.now(timezone.utc) - timedelta(days=1)
        retry = SessionDelivery(self.project, "codex", "same", clock=lambda: earlier)
        lease = self.store.lease_dir("codex") / (mid + ".json")
        start = json.loads(lease.read_bytes())["owner"]["monotonic_ns"]
        deadline = start + LEASE_SECONDS * 10**9
        with patch("agent_mailbox_delivery._ticks", return_value=deadline - 1):
            self.assertEqual([], retry.claim())
        with patch("agent_mailbox_delivery._ticks", return_value=deadline):
            self.assertEqual(mid, retry.claim()[0]["message_id"])

    def test_reused_pid_and_missing_liveness_evidence_allow_recovery(self):
        for start in ("different", ""):
            with receiver(self.project) as (_, run):
                mid = self.send("claude")
                run("begin", "claude")
                run("claim", "claude")
                retry = SessionDelivery(self.project, "claude", "same")
                self.assertEqual([], retry.claim())
                with patch("agent_run_owner._process_start_token", return_value=start):
                    self.assertEqual(mid, retry.claim()[0]["message_id"])
                run("mark", "claude")
                self.assertEqual([], run("ack", "claude"))
                retry.mark_delivered([mid])
                self.assertEqual([mid], retry.acknowledge())

    def test_partially_claimed_and_targeted_mail(self):
        leader = SessionDelivery(self.project, "claude", "same", moru_session_id="leader")
        child = SessionDelivery(self.project, "claude", "child", moru_session_id="child")
        held = self.send("claude", moru_session_id="leader")
        self.assertEqual(held, leader.claim(targeted_only=True)[0]["message_id"])
        extra = self.send("claude", moru_session_id="leader")
        other = self.send("claude", moru_session_id="child")
        peer = SessionDelivery(self.project, "claude", "same", moru_session_id="leader")
        self.assertEqual([extra], [p["message_id"] for p in peer.claim()])
        self.assertEqual([other], [p["message_id"] for p in child.claim()])
        peer.mark_delivered([extra, held])
        self.assertEqual([extra], peer.acknowledge())
        child.mark_delivered([other])
        self.assertEqual([other], child.acknowledge())
        leader.mark_delivered([held])
        self.assertEqual([held], leader.acknowledge())
