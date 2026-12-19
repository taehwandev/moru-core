import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from agent_goal_usage import goal_usage


def event(ordinal, kind, **fields):
    return json.dumps({"type": "event_msg", "ordinal": ordinal, "payload": {"type": kind, **fields}})


def start(ordinal, turn, trigger):
    return event(ordinal, "task_started", turn_id=turn, turn_attribution={"turn_id": turn, "turn_trigger": trigger})


def usage(ordinal, total, input_tokens=10, cached=8, output=2):
    return event(ordinal, "token_count", info={
        "last_token_usage": {
            "input_tokens": input_tokens, "cached_input_tokens": cached,
            "output_tokens": output, "cache_write_input_tokens": 1, "reasoning_output_tokens": 1,
        },
        "total_token_usage": {"total_tokens": total},
    })


class GoalUsageTests(unittest.TestCase):
    def test_cumulative_total_is_an_exact_key_even_beyond_output_limits(self):
        wide = 10**100
        rows = [start(1, "t", "goal")]
        rows.extend(usage(i, total, 5, wide, 0)
                    for i, total in enumerate((wide, 0, -1, wide, wide + 1), start=2))
        report = goal_usage(rows)
        self.assertEqual(1, report["coverage"]["duplicateRecords"])
        self.assertEqual(2, report["coverage"]["usageWithoutTotals"])
        self.assertEqual(20, report["goal"]["cachedInput"])
        self.assertEqual(0, report["goal"]["freshInput"])

    def test_excluded_records_and_split_columns_can_exceed_machine_input_width(self):
        rows = [usage(1, 1, 2**150), start(2, "manual", "user"), usage(3, 2, 0, 0, 2**150),
                start(4, "goal", "goal"), usage(5, 2, 2**150), usage(6, 3, 2**64, 1, 0)]
        report = goal_usage(rows)
        for key in ("orphanUsageRecords", "manualUsageRecords", "duplicateRecords"):
            self.assertEqual(1, report["coverage"][key])
        self.assertEqual(2**64 - 1, report["goal"]["freshInput"])
        self.assertEqual(1, report["goal"]["cachedInput"])

    def test_independent_token_totals_do_not_include_manual_costs(self):
        limit = 2**64 - 1
        rows = [
            start(1, "manual", "user"), usage(2, 1, limit, 0, 0), usage(3, 2, 1, 0, 0),
            start(4, "goal", "goal"), usage(5, 3, limit, 0, 0), usage(6, 4, limit, limit, 0),
        ]
        report = goal_usage(rows)
        self.assertEqual(2, report["coverage"]["manualUsageRecords"])
        self.assertEqual(limit, report["goal"]["freshInput"])
        self.assertEqual(limit, report["goal"]["cachedInput"])
        self.assertEqual(1.0, report["goal"]["topDecileTokenShare"])
        split = rows + [start(7, "empty", "goal")]
        self.assertEqual(1, goal_usage(split)["goal"]["zeroUsageRecordTurns"])
        split.append(usage(8, 5, 0, 0, 1))
        self.assertEqual(limit, goal_usage(split)["goal"]["freshInputPlusOutputP90"])
        rows.append(usage(7, 5, 0, 0, 1))
        self.assertEqual(limit + 1, goal_usage(rows)["goal"]["freshInputPlusOutputP90"])

    def test_counts_goal_usage_only_and_reports_uncertain_coverage(self):
        rows = [
            usage(1, 12),
            start(2, "private-user-turn", "user"),
            usage(3, 24),
            start(4, "private-goal-turn", "goal"),
            event(5, "task_complete", turn_id="private-user-turn"),
            usage(6, 36), usage(6, 36), usage(7, 36),
            usage(8, 48), usage(None, 60),
            event(9, "task_complete", turn_id="private-goal-turn", last_agent_message="/private/command"),
            start(10, "another-goal", "goal"),
            event(11, "task_complete", turn_id="another-goal"),
            start(12, "unknown", "guardian_review"), usage(13, 60),
        ]
        report = goal_usage(rows, work_type="fix")
        self.assertEqual(report, goal_usage(rows, work_type="fix"))
        self.assertEqual({
            "turns": 2, "zeroUsageRecordTurns": 1, "usageRecords": 2,
            "freshInput": 4, "cachedInput": 16, "cacheWriteInput": 2, "output": 4,
            "freshInputPlusOutputMedian": 4, "freshInputPlusOutputP90": 8,
            "usageRecordsMedian": 1, "usageRecordsP90": 2, "topDecileTokenShare": 1,
        }, report["goal"])
        self.assertEqual({
            "invalidLines": 0, "duplicateRecords": 2, "orphanUsageRecords": 1, "unkeyedUsageRecords": 1,
            "usageWithoutTotals": 0, "supersededTurns": 1, "openTurns": 1,
            "manualTurns": 1, "manualUsageRecords": 1, "unknownTurns": 1, "unknownUsageRecords": 1,
        }, report["coverage"])
        self.assertNotIn("private", json.dumps(report))

    def test_tied_costs_at_decile_boundaries(self):
        import statistics

        for n in (1, 2, 9, 10, 11, 19, 20, 21, 128):
            costs = [(i * 17) % 23 for i in range(n)]
            rows = []
            for i, cost in enumerate(costs):
                rows.extend([start(i * 2, str(i), "goal"), usage(i * 2 + 1, i + 1, cost, 0, 0)])
            goal = goal_usage(rows)["goal"]
            ordered = sorted(costs)
            self.assertEqual(statistics.median(costs), goal["freshInputPlusOutputMedian"])
            self.assertEqual(ordered[(n * 9 + 9) // 10 - 1], goal["freshInputPlusOutputP90"])
            share = sum(ordered[-((n + 9) // 10):]) / sum(costs) if sum(costs) else None
            self.assertEqual(share, goal["topDecileTokenShare"])

    def test_large_top_decile_share_rounds_after_integer_division(self):
        high = 2**53 + 1
        rows = [start(1, "first", "goal"), usage(2, high, high, 0, 0),
                start(3, "second", "goal"), usage(4, high + 1, 0, 0, 1)]
        share = goal_usage(rows)["goal"]["topDecileTokenShare"]
        self.assertEqual(0.9999999999999999, share)
        self.assertNotEqual(float(high) / float(high + 1), share)
        self.assertIsNone(goal_usage([start(1, "empty", "goal")])["goal"]["topDecileTokenShare"])

    def test_repeated_start_does_not_redirect_usage(self):
        rows = [start(1, "a", "user"), start(2, "b", "goal"), start(3, "a", "user"),
                usage(4, 12), event(5, "task_complete", turn_id="a"), usage(6, 24),
                event(7, "turn_aborted", turn_id="b"), start(8, "b", "goal"), usage(9, 36)]
        result = goal_usage(rows, work_type="validation")
        self.assertEqual(2, result["goal"]["usageRecords"])
        self.assertEqual(0, result["coverage"]["manualUsageRecords"])
        self.assertEqual(1, result["coverage"]["supersededTurns"])
        self.assertEqual(1, result["coverage"]["orphanUsageRecords"])

    def test_exact_ordinal_keys_and_float_exclusion(self):
        zero = usage(0, 12).replace('"ordinal": 0', '"ordinal": -0')
        rows = [start(1, "a", "goal"), zero, usage(0, 24), usage(-0.0, 36),
                usage(-(2**63)-1, 48), usage(2**64, 60), usage(2**64+1, 72),
                usage(2**64, 84), usage(1e25, 96),
                usage(10**640-1, 12), usage(10**640-1, 24),
                usage(1-10**640, 36), usage(10**640-2, 48)]
        expected = goal_usage(rows, work_type="validation")
        self.assertEqual(7, expected["goal"]["usageRecords"])
        self.assertEqual(3, expected["coverage"]["duplicateRecords"])
        self.assertEqual(2, expected["coverage"]["unkeyedUsageRecords"])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rollout.jsonl"
            path.write_text("\n".join(rows), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SCRIPTS / "agent-os-status.py"), "--goal-usage",
                 str(path), "--work-type", "validation"], capture_output=True, check=True,
            )
            self.assertEqual(expected, json.loads(result.stdout))

    def test_nonfinite_metadata_retains_turn_but_corruption_clears_it(self):
        rows = [start(1, "a", "goal"), '{"extra":NaN,"more":Infinity}',
                usage(2, 12, input_tokens=float("inf"), cached=True),
                usage(3, 18, input_tokens=-1, output=2.0), '{"extra":NaN', usage(4, 24)]
        report = goal_usage(rows, work_type="validation")
        self.assertEqual(1, report["goal"]["usageRecords"])
        self.assertEqual(0, report["goal"]["freshInput"])
        self.assertEqual(2, report["goal"]["output"])
        self.assertEqual(1, report["coverage"]["invalidLines"])
        self.assertEqual(1, report["coverage"]["orphanUsageRecords"])

    def test_corrupt_boundary_loses_attribution_until_next_start(self):
        report = goal_usage([start(1, "goal", "goal"), "{partial", usage(2, 12)])
        self.assertEqual(1, report["coverage"]["invalidLines"])
        self.assertEqual(1, report["coverage"]["orphanUsageRecords"])
        self.assertEqual(0, report["goal"]["usageRecords"])

    def test_mixed_newlines_keep_blank_record_attribution_boundary(self):
        rows = [start(1, "goal", "goal"), usage(2, 12) + " " * 16385, "", usage(3, 24)]
        expected = goal_usage(rows, work_type="validation")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rollout.jsonl"
            for endings in (("\r",) * 4, ("\r\n", "\r", "\r\n", ""), ("\n",) * 4):
                path.write_bytes("".join(row + end for row, end in zip(rows, endings)).encode())
                result = subprocess.run(
                    [sys.executable, str(SCRIPTS / "agent-os-status.py"), "--goal-usage",
                     str(path), "--work-type", "validation"], capture_output=True, check=True,
                )
                self.assertEqual(expected, json.loads(result.stdout))
        self.assertEqual(1, expected["coverage"]["orphanUsageRecords"])

    def test_work_type_is_validated_but_ignored_for_long_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            cmd = [sys.executable, str(SCRIPTS / "agent-os-status.py"), "--project", folder, "--long-runs"]
            baseline = subprocess.run(cmd, capture_output=True, check=True)
            accepted = subprocess.run([*cmd, "--work-t=fix", "--work-type", "review"],
                                      capture_output=True, check=True)
            self.assertEqual(baseline.stdout, accepted.stdout)
            for flag in ("--work-type=bad", "--w=fix"):
                rejected = subprocess.run([*cmd, flag, "--work-type=fix"], capture_output=True)
                self.assertEqual((2, b""), (rejected.returncode, rejected.stdout))

    def test_status_cli_sorted_output_and_argument_refusals(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rollout.jsonl"
            rows = [start(1, "private한", "goal"), usage(2, 12), usage(3, 24),
                    start(4, "second", "goal"), usage(5, 36, input_tokens=2**53+15)]
            path.write_text("\r".join(rows), encoding="utf-8")
            command = [sys.executable, str(SCRIPTS / "agent-os-status.py"), f"--goal-u={path}"]
            done = subprocess.run([*command, "--work-type=fix"], capture_output=True, check=True)
            expected = json.dumps(goal_usage(rows, work_type="fix"), sort_keys=True) + "\n"
            self.assertEqual(expected.encode(), done.stdout)
            self.assertNotIn(b"private", done.stdout)
            self.assertEqual(1.5, json.loads(done.stdout)["goal"]["usageRecordsMedian"])
            for flag in ("--long-runs", "--efficiency-trends", "--work-type=bad", "--w=fix"):
                rejected = subprocess.run([*command, flag], capture_output=True)
                self.assertEqual((2, b""), (rejected.returncode, rejected.stdout))

    def test_status_cli_reads_rollout_without_emitting_content(self):
        with tempfile.TemporaryDirectory() as folder:
            rollout = Path(folder) / "private-rollout.jsonl"
            rollout.write_text("\n".join([start(1, "goal", "goal"), usage(2, 12)]), encoding="utf-8")
            result = subprocess.run([sys.executable, str(SCRIPTS / "agent-os-status.py"), "--goal-usage",
                                     str(rollout), "--work-type", "validation"], capture_output=True, check=True, text=True)
        report = json.loads(result.stdout)
        self.assertEqual("validation", report["workType"])
        self.assertEqual(1, report["goal"]["usageRecords"])
        self.assertNotIn("private", result.stdout)
