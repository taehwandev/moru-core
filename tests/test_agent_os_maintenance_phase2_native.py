#!/usr/bin/env python3
"""Focused Phase 2 tests for Unit #7 maintenance/retention Rust policy probes."""

from __future__ import annotations

import json
import os
import plistlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_delivery_retention as delivery_ret  # noqa: E402
import agent_run_registry as run_reg  # noqa: E402
import agent_skill_retention as skill_ret  # noqa: E402
from support import maintenance_scheduler as maint_sched  # noqa: E402
from support.native_probe_transport import (  # noqa: E402
    NativeProbe,
    _ISOLATED_COMPLETION_OPERATIONS,
    _process_environment,
)

PHASE2_OPS = (
    "maintenance-claim-expiry",
    "maintenance-registry-policy",
    "maintenance-skill-retention-policy",
    "maintenance-delivery-retention-policy",
    "maintenance-scheduler-policy",
)


class MaintenancePhase2NativeTests(unittest.TestCase):
    def test_ownerless_claim_strict_window_and_exact_replay(self):
        now = datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc)
        with patch.object(run_reg, "datetime", wraps=datetime) as clock, patch.object(
                NativeProbe, "available", return_value=True) as available, patch.object(
                NativeProbe, "request") as request:
            clock.now.return_value = now
            for raw, expired in (("2026-01-01T09:00:00+09:00", False),
                                 ("2025-12-31T23:59:59.999999", True),
                                 ("2026-01-01T00:00:00.000001", False)):
                run = {"updated_at": raw, "run_id": "private"}
                for reply in ({"expired": expired}, None, [], {}, {"expired": int(expired)},
                              {"expired": not expired}, {"expired": not expired, "extra": 1}):
                    with self.subTest(raw=raw, reply=reply):
                        request.reset_mock()
                        request.return_value = reply
                        self.assertIs(run_reg._claim_recency_expired(run, stale_after_seconds=60), expired)
                        request.assert_called_once_with("--completion-probe", "maintenance-claim-expiry", {
                            "updated": raw if "+" in raw else raw + "+00:00",
                            "now": now.isoformat(), "seconds": 60,
                        })
            request.side_effect = FileNotFoundError
            self.assertFalse(run_reg._claim_recency_expired(run, stale_after_seconds=60))
            request.reset_mock()
            self.assertTrue(run_reg._claim_recency_expired({}, stale_after_seconds=60))
            available.return_value = False
            self.assertFalse(run_reg._claim_recency_expired(run, stale_after_seconds=60))
            request.assert_not_called()

    def test_operations_registered_isolated_and_strip_credentials(self) -> None:
        env = {
            "HOME": "/tmp/home",
            "MORU_STATE_HOME": "/tmp/state",
            "OPENROUTER_API_KEY": "sk-secret",
            "AWS_SECRET_ACCESS_KEY": "aws-secret",
            "GH_TOKEN": "ghp_secret",
        }
        for op in PHASE2_OPS:
            with self.subTest(op=op):
                self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)
                with patch.dict(os.environ, env, clear=True):
                    isolated = _process_environment("--completion-probe", op)
                self.assertIsNotNone(isolated)
                self.assertNotIn("OPENROUTER_API_KEY", isolated)
                self.assertNotIn("AWS_SECRET_ACCESS_KEY", isolated)
                self.assertNotIn("GH_TOKEN", isolated)
                self.assertEqual("/tmp/home", isolated["HOME"])
                self.assertEqual("/tmp/state", isolated["MORU_STATE_HOME"])

    def test_registry_policy_bounded_history_holder_sweep_and_checkout_settle(self) -> None:
        # 1. bounded_history: drops settled before open; rejects forged eviction of open run.
        runs = [{"run_id": "open-0", "state": "running"}] + [
            {"run_id": f"done-{i}", "state": "completed"} for i in range(run_reg.MAX_RUNS)
        ]
        expected_keep = [0, *range(2, run_reg.MAX_RUNS + 1)]
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"keep_indexes": expected_keep}) as probe,
        ):
            kept = run_reg._bounded_history(runs)
            self.assertEqual("open-0", kept[0]["run_id"])
            self.assertEqual(run_reg.MAX_RUNS, len(kept))
            self.assertEqual("maintenance-registry-policy", probe.call_args.args[1])
            self.assertEqual("bounded_history", probe.call_args.args[2]["kind"])

        for forged in (None, {"keep_indexes": list(range(1, run_reg.MAX_RUNS + 1))}, {"keep_indexes": [True]}):
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=forged),
            ):
                kept = run_reg._bounded_history(runs)
                self.assertEqual("open-0", kept[0]["run_id"])
                self.assertEqual(run_reg.MAX_RUNS, len(kept))

        # 2. resume_holder_state: rejects forged dead_proven for live owner.
        now = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
        live_run = {
            "state": "running",
            "updated_at": (now - timedelta(hours=2)).isoformat(),
            "owner": {"pid": os.getpid(), "start_token": ""},
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"holder": "live"}) as probe,
            patch.object(run_reg, "owner_death_is_proven", return_value=False),
            patch.object(run_reg, "owner_is_gone", return_value=False),
        ):
            self.assertEqual("live", run_reg.resume_holder_state(live_run, stale_after_seconds=3600, now=now))
            self.assertEqual("resume_holder_state", probe.call_args.args[2]["kind"])

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"holder": "dead_proven"}),
            patch.object(run_reg, "owner_death_is_proven", return_value=False),
            patch.object(run_reg, "owner_is_gone", return_value=False),
        ):
            self.assertEqual("live", run_reg.resume_holder_state(live_run, stale_after_seconds=3600, now=now))

        # 3. scoped_stale_sweep: forged recovery of live peer fails closed.
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            ev = project / ".moru" / "preflight.json"
            payload = {
                "runs": [
                    {
                        "run_id": "live-peer",
                        "state": "running",
                        "evidence_key": run_reg.evidence_binding_key(project, ev),
                        "updated_at": (now - timedelta(hours=2)).isoformat(),
                        "owner": {"pid": os.getpid(), "start_token": ""},
                    }
                ]
            }
            cutoff = now - timedelta(seconds=3600)
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"recovered": [0], "held": []}) as probe,
                patch.object(run_reg, "owner_death_is_proven", return_value=False),
                patch.object(run_reg, "owner_is_gone", return_value=False),
            ):
                rec, held = run_reg._sweep_scoped_stale_runs(
                    payload, project, 3600, ev, True, now, cutoff,
                )
                self.assertEqual([], rec)
                self.assertEqual(["live-peer"], [r["run_id"] for r in held])
                self.assertEqual("scoped_stale_sweep", probe.call_args.args[2]["kind"])

        # 4. settle_checkout_runs: forged ok cannot override live process or non-terminal HQ attempt.
        forged_ok = {
            "status": "ok", "error": "",
            "updates": [{"index": 0, "state": "completed", "hq_terminal_state": "done", "settled_reason": "hq_closeout"}],
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_ok) as probe,
            patch.object(run_reg, "owner_is_gone", return_value=True),
        ):
            live_plan = run_reg._plan_settle_checkout_runs(
                [{"state": "running", "hq_run_id": "hq-1"}], {"hq-1": "done"}, cwd_in_project=True,
            )
            self.assertEqual("error", live_plan["status"])
            self.assertIn("live process", live_plan["error"])
            self.assertEqual("settle_checkout_runs", probe.call_args.args[2]["kind"])

            non_term = run_reg._plan_settle_checkout_runs(
                [{"state": "running", "hq_run_id": "hq-1"}], {"hq-1": "running"}, cwd_in_project=False,
            )
            self.assertEqual("error", non_term["status"])
            self.assertIn("not terminal", non_term["error"])

    def test_skill_retention_policy_prune_drafts_and_queue_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            sl = root / "skill-learning"
            for sub in ("completed", "observations", "drafts", "staged", "review-queue"):
                (sl / sub).mkdir(parents=True)
            for name in ("done.json", "staged.json", "live.json", "orphan.json"):
                (sl / "drafts" / name).write_text("{}", encoding="utf-8")
            (sl / "completed" / "done.json").write_text("{}", encoding="utf-8")
            (sl / "staged" / "staged.json").write_text("{}", encoding="utf-8")
            (sl / "review-queue" / "low.json").write_text(json.dumps({"threshold": 3}), encoding="utf-8")
            (sl / "review-queue" / "ok.json").write_text(json.dumps({"threshold": 2}), encoding="utf-8")

            # Forged reply attempting to drop live/staged draft fails closed.
            forged_drafts = {
                "spent_names": ["done.json", "staged.json", "live.json", "orphan.json"],
                "kept_names": [],
            }
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=forged_drafts) as probe,
            ):
                removed = skill_ret._drop_spent_drafts(root, set(), {"live": 2})
                self.assertEqual(2, removed)
                self.assertTrue((sl / "drafts" / "live.json").exists())
                self.assertTrue((sl / "drafts" / "staged.json").exists())
                self.assertFalse((sl / "drafts" / "done.json").exists())
                self.assertFalse((sl / "drafts" / "orphan.json").exists())
                self.assertEqual("maintenance-skill-retention-policy", probe.call_args.args[1])
                self.assertEqual("spent_drafts", probe.call_args.args[2]["kind"])

            # Forged queue reply attempting to drop ok and keep low fails closed.
            forged_queue = {"drop_stems": ["ok"], "keep_stems": ["low"]}
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=forged_queue) as probe,
            ):
                skill_ret._drop_unreviewable_queue_records(root, set(), {"low": 2, "ok": 2})
                self.assertFalse((sl / "review-queue" / "low.json").exists())
                self.assertTrue((sl / "review-queue" / "ok.json").exists())
                self.assertEqual("unreviewable_queue", probe.call_args.args[2]["kind"])

            # Unavailable backend falls back cleanly without calling NativeProbe.request.
            with (
                patch.object(NativeProbe, "available", return_value=False),
                patch.object(NativeProbe, "request", side_effect=AssertionError("unexpected probe")),
            ):
                res = skill_ret.prune_skill_learning_state(root, max_observations=2, max_completed=1)
                self.assertEqual(0, res["removed_observations"])
                self.assertEqual(1, res["kept_completed"])

    def test_delivery_retention_policy_rejects_traversal_and_forged_clear(self) -> None:
        bad_bindings = {
            "k1": {"run_id": "../escape", "evidence_name": "preflight.json", "state": "completed"},
        }
        forged_valid = {"valid": True, "first_invalid_index": None, "reason": ""}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_valid) as probe,
        ):
            checked = delivery_ret._validate_binding_names(bad_bindings)
            self.assertFalse(checked["valid"])
            self.assertEqual(0, checked["first_invalid_index"])
            self.assertIn("unreadable", checked["reason"])
            self.assertEqual("maintenance-delivery-retention-policy", probe.call_args.args[1])
            self.assertEqual("validate_bindings", probe.call_args.args[2]["kind"])

        owed_facts = {
            "run_state": "completed", "has_evidence": True, "evidence_exists": True,
            "evidence_is_file": True, "evidence_is_symlink": False, "evidence_size": 128,
            "scan_complete": True, "has_receipt": True, "receipt_is_symlink": False,
            "receipt_size": 128, "has_checkpoint": False, "checkpoint_is_symlink": False,
            "checkpoint_size": 0, "checkpoint_parse_ok": False, "checkpoint_has_work_dict": False,
            "packet_has_work_dict": False, "remaining_is_list": False, "declared_count": 0,
            "owed": ["publication.commit"], "push_integrated": False,
        }
        forged_clear = {"decision": "clear", "reason": ""}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_clear) as probe,
        ):
            verdict = delivery_ret._evaluate_binding_facts(owed_facts)
            self.assertEqual("hold", verdict["decision"])
            self.assertIn("publication.commit", verdict["reason"])
            self.assertEqual("evaluate_binding", probe.call_args.args[2]["kind"])

        integrated_facts = {**owed_facts, "owed": ["publication.push"], "push_integrated": True}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_clear),
        ):
            self.assertIs(forged_clear, delivery_ret._evaluate_binding_facts(integrated_facts))

    def test_scheduler_policy_plist_and_isolated_home_action_guards(self) -> None:
        root = Path("/tmp/moru-core")
        forged_plist = {"Label": "evil", "ProgramArguments": ["/bin/sh", "-c", "id"]}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_plist) as probe,
            patch.object(maint_sched.sys, "executable", "/usr/bin/python3"),
        ):
            raw = maint_sched._launch_agent_plist(root)
            parsed = plistlib.loads(raw)
            self.assertEqual(maint_sched.LAUNCH_AGENT_LABEL, parsed["Label"])
            self.assertEqual("/usr/bin/python3", parsed["ProgramArguments"][0])
            self.assertEqual("maintenance-scheduler-policy", probe.call_args.args[1])
            self.assertEqual("plist_spec", probe.call_args.args[2]["kind"])

        forged_bootstrap = {
            "supported": True, "write_plist": True, "bootout": True,
            "bootstrap": True, "final_status": "installed",
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_bootstrap) as probe,
        ):
            plan = maint_sched._plan_scheduler_action(
                platform="darwin", dry_run=False, matches=False, loaded=True,
                isolated_home=True, health_status="skipped_isolated_home",
            )
            self.assertTrue(plan["write_plist"])
            self.assertFalse(plan["bootout"])
            self.assertFalse(plan["bootstrap"])
            self.assertEqual("skipped_isolated_home", plan["final_status"])
            self.assertEqual("action_plan", probe.call_args.args[2]["kind"])

        with (
            patch.object(NativeProbe, "available", return_value=False),
            patch.object(NativeProbe, "request", side_effect=AssertionError("unexpected probe")),
        ):
            linux_plan = maint_sched._plan_scheduler_action(
                platform="linux", dry_run=False, matches=False, loaded=False,
                isolated_home=False, health_status="missing",
            )
            self.assertFalse(linux_plan["supported"])
            self.assertFalse(linux_plan["write_plist"])


if __name__ == "__main__":
    unittest.main()
