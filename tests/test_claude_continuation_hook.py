from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import claude_continuation_hook
import claude_pretool_gate as gate
from claude_continuation_hook import ClaudeContinuationAdapter
from agent_continuation_checkpoint import write_continuation_checkpoint
from agent_run_registry import register_run, registry_path
from agent_runtime_session import resolve_runtime_evidence
from test_agent_runtime_session import INTAKE, ROUTE
from support.claude_continuation_setup import (
    CONTINUATION_ALIAS,
    SESSION_START_MATCHER,
    configure_claude_continuation,
)
from support.setup_config_files import read_json
from support.native_launcher_install import native_launcher_header
from test_agent_runtime_session import RuntimeFixture
from test_agent_continuation_checkpoint import initialize_git


def _payload(
    fixture: RuntimeFixture,
    *,
    event: str,
    session_id: str = "old-session",
) -> dict:
    return {
        "hook_event_name": event,
        "tool_name": "Write",
        "tool_use_id": "toolu_fixture",
        "cwd": str(fixture.project),
        "session_id": session_id,
        "tool_input": {"file_path": str(fixture.project / "src" / "module.py")},
    }


def _dead_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", ""])
    process.wait()
    return process.pid


def _kill_owner(fixture: RuntimeFixture, run_id: str = "") -> None:
    path = registry_path(fixture.project)
    payload = json.loads(path.read_text(encoding="utf-8"))
    for run in payload["runs"]:
        if run["run_id"] == (run_id or fixture.run_id):
            run["owner"] = {"pid": _dead_pid(), "start_token": "recorded"}
    path.write_text(json.dumps(payload), encoding="utf-8")


def _second_session_run(
    fixture: RuntimeFixture,
    *,
    objective: str,
    session_id: str,
) -> str:
    """Add another session's unfinished run to the same checkout.

    Ten sessions sharing one project is the case this adapter has to survive,
    and one `RuntimeFixture` per checkout cannot express it.
    """

    run_id = uuid.uuid4().hex
    evidence = fixture.project / ".moru" / "runs" / run_id / "preflight.json"
    evidence.parent.mkdir(parents=True)
    if register_run(fixture.project, evidence, ROUTE, INTAKE)["run_id"] != run_id:
        raise AssertionError("fixture run id was not adopted")
    evidence.write_text(
        json.dumps(
            {
                **fixture.preflight,
                "runtime_session": {"runtime": "claude", "session_id": session_id},
            }
        ),
        encoding="utf-8",
    )
    write_continuation_checkpoint(
        project=fixture.project,
        rules=fixture.rules,
        run_id=run_id,
        kind="initial",
        binding_path=evidence,
        work={"objective": objective},
    )
    _kill_owner(fixture, run_id)
    return run_id


class ClaudeMutationAdapterTests(unittest.TestCase):
    def test_cross_project_alias_closes_only_the_admitted_edit(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            "os.environ", {"MORU_CLAUDE_GATE": "1"}, clear=True
        ):
            parent = Path(directory).resolve()
            fixture = RuntimeFixture(str(parent))
            leader = RuntimeFixture(str(parent / "leader"), session_id="leader-session")
            target = fixture.project / "src" / "module.py"
            alias = parent / "alias.py"
            alias.symlink_to(target)
            payload = {
                **_payload(fixture, event="PreToolUse"),
                "cwd": str(leader.project),
                "tool_input": {"file_path": str(alias)},
            }

            with patch("sys.stdout", new_callable=io.StringIO) as output:
                gate.decide({**payload, "session_id": "leader-session"})
            self.assertIn('"permissionDecision": "deny"', output.getvalue())
            self.assertIsNone(fixture.packet()["checkpoint"]["mutation_pending"])
            self.assertIsNone(leader.packet()["checkpoint"]["mutation_pending"])

            with patch("sys.stdout", new_callable=io.StringIO):
                gate.decide(payload)
            self.assertEqual(["src/module.py"], fixture.packet()["checkpoint"]["mutation_pending"]["paths"])
            post = {**payload, "hook_event_name": "PostToolUse"}
            target.write_text("value = 2\n", encoding="utf-8")

            for invalid in (
                {"tool_use_id": "unknown-tool"},
                {"tool_use_id": None},
                {"session_id": "leader-session"},
            ):
                with self.subTest(invalid=invalid):
                    ClaudeContinuationAdapter.run({**post, **invalid})
                    self.assertIsNotNone(fixture.packet()["checkpoint"]["mutation_pending"])

            with patch("sys.stdin", io.StringIO(json.dumps(post))), \
                    patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(0, claude_continuation_hook._main())
            self.assertEqual("", output.getvalue())
            self.assertIsNone(fixture.packet()["checkpoint"]["mutation_pending"])
            self.assertEqual([{"path": "src/module.py", "role": "modified"}],
                             fixture.packet()["work"]["changed_scope"])
            generation = fixture.packet()["generation"]
            ClaudeContinuationAdapter.run(post)
            self.assertEqual(generation, fixture.packet()["generation"])
            self.assertIsNone(leader.packet()["checkpoint"]["mutation_pending"])
            self.assertEqual([], leader.packet()["work"]["changed_scope"])

    def test_post_receipt_for_a_different_path_leaves_the_operation_pending(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = RuntimeFixture(directory)
            payload = _payload(fixture, event="PreToolUse")
            self.assertIsNone(ClaudeContinuationAdapter.pre_mutation(
                payload, root=fixture.project, cwd=fixture.project, session_id="old-session"))
            target = Path(payload["tool_input"]["file_path"])
            target.write_text("value = 2\n", encoding="utf-8")
            post = {**payload, "hook_event_name": "PostToolUse"}
            ClaudeContinuationAdapter.run({
                **post, "tool_input": {"file_path": str(target.with_name("other.py"))},
            })
            self.assertIsNotNone(fixture.packet()["checkpoint"]["mutation_pending"])
            ClaudeContinuationAdapter.run(post)
            self.assertIsNone(fixture.packet()["checkpoint"]["mutation_pending"])

    def test_moru_project_opts_in_and_protects_state_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            state = project / ".moru"
            state.mkdir()
            (state / "state-ready").write_text("ready\n")
            self.assertTrue(claude_continuation_hook._opts_in(project))
            self.assertFalse(claude_continuation_hook._is_own_sprawl_ack(
                state / "runs" / "foreign.json", project, "session"))

    def test_custom_evidence_post_hook_skips_unreachable_continuation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "project"
            target = project / "src" / "module.py"
            target.parent.mkdir(parents=True)
            target.write_text("value = 1\n", encoding="utf-8")
            evidence = project / ".moru" / "custom" / "preflight-hotfix.json"
            evidence.parent.mkdir(parents=True)
            route = {"command": "task", "gates": [], "required_docs": []}
            intake = {"request": "custom evidence test"}
            register_run(project, evidence, route, intake)
            evidence.write_text(
                json.dumps(
                    {
                        "runtime_session": {
                            "runtime": "claude",
                            "session_id": "custom-session",
                        }
                    }
                ),
                encoding="utf-8",
            )
            payload = {
                "hook_event_name": "PostToolUse",
                "tool_name": "Write",
                "cwd": str(project),
                "session_id": "custom-session",
                "tool_input": {"file_path": str(target)},
            }

            with patch.object(
                claude_continuation_hook,
                "_checkpoint",
                side_effect=AssertionError(
                    "custom evidence cannot own a continuation packet"
                ),
            ):
                post = ClaudeContinuationAdapter.post_mutation(payload)

            self.assertIsNone(post)

    def test_successful_file_tool_is_bracketed_and_records_actual_changed_scope(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = RuntimeFixture(directory)
            payload = _payload(fixture, event="PreToolUse")

            pre = ClaudeContinuationAdapter.pre_mutation(
                payload,
                root=fixture.project,
                cwd=fixture.project,
                session_id="old-session",
            )
            (fixture.project / "src" / "module.py").write_text(
                "value = 2\n", encoding="utf-8"
            )
            post = ClaudeContinuationAdapter.post_mutation(
                {**payload, "hook_event_name": "PostToolUse"}
            )

            self.assertIsNone(pre)
            self.assertIsNone(post)
            self.assertIsNone(fixture.packet()["checkpoint"]["mutation_pending"])
            self.assertEqual(
                [{"path": "src/module.py", "role": "modified"}],
                fixture.packet()["work"]["changed_scope"],
            )

    def test_a_new_file_under_an_opted_in_subdirectory_closes_in_the_repository_root(self) -> None:
        # A leader session in another checkout created a file in a new folder
        # of a writing workspace that carries its own AGENTS.md and .moru,
        # inside the repository holding the run. The pre-tool gate prefers the
        # Git root and opened the bracket there; the close resolved the nearest
        # opt-in instead, found no run, and the pending never cleared.
        with tempfile.TemporaryDirectory() as directory:
            fixture = RuntimeFixture(directory)
            initialize_git(fixture.project)
            nested = fixture.project / "writing"
            (nested / ".moru").mkdir(parents=True)
            (nested / "AGENTS.md").write_text("Use Moru here.\n", encoding="utf-8")
            target = nested / "scripts" / "assets.py"
            elsewhere = Path(directory) / "leader-cwd"
            elsewhere.mkdir()
            payload = {
                "tool_name": "Write",
                "tool_use_id": "toolu_nested",
                "cwd": str(elsewhere),
                "session_id": "old-session",
                "tool_input": {"file_path": str(target)},
            }
            self.assertEqual(
                fixture.project.resolve(),
                claude_continuation_hook._event_project(payload).resolve(),
            )
            self.assertIsNone(ClaudeContinuationAdapter.pre_mutation(
                {**payload, "hook_event_name": "PreToolUse"},
                root=fixture.project, cwd=elsewhere, session_id="old-session"))
            pending = fixture.packet()["checkpoint"]["mutation_pending"]
            self.assertEqual(["writing/scripts/assets.py"], pending["paths"])
            target.parent.mkdir()
            target.write_text("value = 1\n", encoding="utf-8")

            # Negative control: another session's close cannot settle this edit.
            ClaudeContinuationAdapter.post_mutation(
                {**payload, "hook_event_name": "PostToolUse", "session_id": "other-session"})
            self.assertIsNotNone(fixture.packet()["checkpoint"]["mutation_pending"])

            ClaudeContinuationAdapter.post_mutation({**payload, "hook_event_name": "PostToolUse"})
            self.assertIsNone(fixture.packet()["checkpoint"]["mutation_pending"])

    def test_an_opted_in_directory_outside_any_repository_still_stands(self) -> None:
        # Without a Git root the nearest opt-in remains the project, as in the
        # pre-tool gate: preferring the repository must not climb past it.
        with tempfile.TemporaryDirectory() as directory:
            outer = Path(directory) / "outer"
            nested = outer / "writing"
            (nested / ".moru").mkdir(parents=True)
            (outer / ".moru").mkdir()
            (nested / "AGENTS.md").write_text("Use Moru here.\n", encoding="utf-8")
            (outer / "AGENTS.md").write_text("Use Moru here.\n", encoding="utf-8")
            payload = {"cwd": str(directory),
                       "tool_input": {"file_path": str(nested / "note.md")}}
            self.assertEqual(nested.resolve(), claude_continuation_hook._event_project(payload).resolve())

    def test_the_documented_delegation_plan_may_be_written_but_other_state_may_not(self) -> None:
        # multi-agent-collaboration tells the parent to write this exact file before
        # workers start; refusing it left the split-decision gate unrecordable.
        with tempfile.TemporaryDirectory() as directory:
            fixture = RuntimeFixture(directory)
            payload = _payload(fixture, event="PreToolUse")

            def write_to(path: Path) -> str | None:
                return ClaudeContinuationAdapter.pre_mutation(
                    {**payload, "tool_input": {"file_path": str(path)}},
                    root=fixture.project,
                    cwd=fixture.project,
                    session_id="old-session",
                )

            state = fixture.project / ".moru"
            self.assertIsNone(write_to(state / "agent-delegation-plan.json"))
            self.assertIsNotNone(write_to(state / "runs" / "agent-delegation-plan.json"))
            self.assertIsNotNone(write_to(state / "agent-delegation-plan.json.bak"))
            self.assertIsNotNone(write_to(state / "gate-ledger.json"))
            for protected_state in (
                state / "server-3040-demo" / "receipt.json",
                state / "shell-runs" / ("a" * 32) / "status.json",
                state / "shell-runs" / ("a" * 32) / "control.json",
            ):
                with self.subTest(protected_state=protected_state):
                    reason = write_to(protected_state)
                    self.assertIsNotNone(reason)
                    self.assertIn("refuses mutations inside project state", reason or "")
                    with patch.dict("os.environ", {"MORU_CLAUDE_GATE": "1"}, clear=True), \
                            patch("sys.stdout", new_callable=io.StringIO) as output:
                        gate.decide({**payload, "tool_input": {"file_path": str(protected_state)}})
                    self.assertIn('"permissionDecision": "deny"', output.getvalue())

    def test_failed_noop_tool_clears_pending_without_claiming_a_changed_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = RuntimeFixture(directory)
            payload = _payload(fixture, event="PreToolUse")
            self.assertIsNone(
                ClaudeContinuationAdapter.pre_mutation(
                    payload,
                    root=fixture.project,
                    cwd=fixture.project,
                    session_id="old-session",
                )
            )

            post = ClaudeContinuationAdapter.post_mutation(
                {**payload, "hook_event_name": "PostToolUseFailure"}
            )

            self.assertIsNone(post)
            self.assertIsNone(fixture.packet()["checkpoint"]["mutation_pending"])
            self.assertEqual([], fixture.packet()["work"]["changed_scope"])

    def test_an_open_pending_is_refused_only_once_its_tool_wrote(self) -> None:
        # An open pending means "a mutation was announced and never closed".
        # Whether that must refuse the next one depends on what the announced
        # tool actually did, because only PostToolUse clears the record: a
        # declined permission prompt leaves it open just as an interrupted write
        # does. Refusing on the record alone made one declined prompt end the
        # session's ability to edit, so the pending's own recorded state decides
        # -- unchanged bytes mean the tool never ran and the pending describes
        # nothing, while changed bytes are the interrupted write that genuinely
        # needs reconciling.
        with tempfile.TemporaryDirectory() as directory:
            fixture = RuntimeFixture(directory)
            payload = _payload(fixture, event="PreToolUse")

            def announce() -> str | None:
                return ClaudeContinuationAdapter.pre_mutation(
                    {key: value for key, value in payload.items() if key != "tool_use_id"},
                    root=fixture.project,
                    cwd=fixture.project,
                    session_id="old-session",
                )

            self.assertIsNone(announce())
            self.assertIsNone(announce(), "an unwritten pending must be superseded")

            (fixture.project / "src" / "module.py").write_text(
                "value = 2\n", encoding="utf-8"
            )
            # Within the parallel window a written pending is a sibling tool
            # call still running; past it, it is the interrupted write.
            import agent_continuation_checkpoint

            with patch.object(agent_continuation_checkpoint, "PARALLEL_MUTATION_WINDOW_SECONDS", -1):
                self.assertIn("mutation_already_pending", announce() or "")


class ClaudeSessionResumeTests(unittest.TestCase):
    def test_session_start_takes_over_a_dead_owner_and_injects_the_bounded_brief(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = RuntimeFixture(directory)
            _kill_owner(fixture)

            output = ClaudeContinuationAdapter.session_start(
                {
                    "hook_event_name": "SessionStart",
                    "source": "startup",
                    "cwd": str(fixture.project),
                    "session_id": "new-session",
                }
            )

            context = output["hookSpecificOutput"]["additionalContext"]
            self.assertIn("resume safe work", context)
            self.assertNotIn("runtime fixture request", context)
            self.assertIn("Reuse [reuse_unchanged_evidence]", context)
            self.assertIn("do not rerun identical checks", context)
            self.assertIsNotNone(
                resolve_runtime_evidence(
                    fixture.project,
                    {"runtime": "claude", "session_id": "new-session"},
                )
            )

    def test_session_start_resumes_this_session_s_run_not_the_newest(self) -> None:
        """Ten sessions on one checkout: the newest slot is not mine.

        Automatic resume reached `resume_last` with no target, so a restarting
        session took whichever run was written last. The owner check does not
        catch it: it refuses a live owner, and sessions that both stopped leave
        two free packets.
        """

        with tempfile.TemporaryDirectory() as directory:
            mine = RuntimeFixture(directory, session_id="my-session")
            _kill_owner(mine)
            other = _second_session_run(
                mine, objective="another session's task", session_id="other-session"
            )

            output = ClaudeContinuationAdapter.session_start(
                {
                    "hook_event_name": "SessionStart",
                    "source": "resume",
                    "cwd": str(mine.project),
                    "session_id": "my-session",
                }
            )

            context = output["hookSpecificOutput"]["additionalContext"]
            self.assertIn("resume safe work", context)
            self.assertNotIn("another session's task", context)
            self.assertNotIn(other, context)
            self.assertEqual(
                0,
                json.loads(
                    (mine.project / ".moru" / "runs" / other / "continuation.json").read_text(
                        encoding="utf-8"
                    )
                )["generation"],
                "another session's packet must not be claimed",
            )

    def test_compaction_does_not_resume_or_eagerly_replay_required_docs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            first = RuntimeFixture(directory, session_id="first-session")
            payload = {
                "hook_event_name": "SessionStart",
                "source": "compact",
                "cwd": str(first.project),
                "session_id": "first-session",
            }
            with patch("claude_continuation_hook.resume_last") as resumed, \
                    patch("agent_required_doc_delivery.delivery_text") as delivery:
                self.assertIsNone(ClaudeContinuationAdapter.session_start(payload))
            resumed.assert_not_called()
            delivery.assert_not_called()

    def test_session_start_claims_nothing_when_no_run_is_bound_to_this_session(self) -> None:
        """A new session in a busy checkout has no run of its own to resume."""

        with tempfile.TemporaryDirectory() as directory:
            first = RuntimeFixture(directory, session_id="first-session")
            _kill_owner(first)
            second = _second_session_run(
                first, objective="the newest session's task", session_id="second-session"
            )
            before = registry_path(first.project).read_bytes()

            output = ClaudeContinuationAdapter.session_start(
                {
                    "hook_event_name": "SessionStart",
                    "source": "startup",
                    "cwd": str(first.project),
                    "session_id": "a-session-with-no-run",
                }
            )

            context = output["hookSpecificOutput"]["additionalContext"]
            self.assertIn("none was resumed", context)
            self.assertIn("--run-id", context)
            self.assertIn(second, context)
            self.assertIn(first.run_id, context)
            self.assertNotIn("resume safe work", context)
            self.assertNotIn("the newest session's task", context)
            self.assertEqual(before, registry_path(first.project).read_bytes())

    def test_session_start_does_not_deep_list_a_busy_checkout(self) -> None:
        """Startup names registry candidates without validating every packet."""

        with tempfile.TemporaryDirectory() as directory:
            first = RuntimeFixture(directory, session_id="first-session")
            _kill_owner(first)
            _second_session_run(
                first, objective="another session's task", session_id="second-session"
            )
            with patch.object(
                claude_continuation_hook,
                "resume_last",
                side_effect=AssertionError("ambiguous startup must not validate a packet"),
            ):
                ClaudeContinuationAdapter.session_start(
                    {
                        "hook_event_name": "SessionStart",
                        "cwd": str(first.project),
                        "session_id": "a-session-with-no-run",
                    }
                )

    def test_a_truncated_report_says_how_many_runs_it_left_out(self) -> None:
        """A cap that does not announce itself reads as the whole set."""

        entries = [
            {"run_id": f"{index:032x}", "route_command": "task"} for index in range(11)
        ]

        context = claude_continuation_hook._unresumed_context(entries)[
            "hookSpecificOutput"
        ]["additionalContext"]

        self.assertIn("found 11 unfinished runs", context)
        self.assertIn("3 more", context)
        self.assertIn(entries[7]["run_id"], context)
        self.assertNotIn(entries[8]["run_id"], context)

    def test_week_old_runs_are_counted_not_named(self) -> None:
        from datetime import datetime, timedelta, timezone

        now = datetime.now(timezone.utc)
        recent = {"run_id": "a" * 32, "route_command": "task",
                  "updated_at": (now - timedelta(days=1)).isoformat()}
        old = {"run_id": "b" * 32, "route_command": "bugfix",
               "updated_at": (now - timedelta(days=14)).isoformat()}

        def context(entries):
            return claude_continuation_hook._unresumed_context(entries)[
                "hookSpecificOutput"]["additionalContext"]

        mixed = context([recent, old])
        self.assertIn(recent["run_id"], mixed)
        self.assertNotIn(old["run_id"], mixed)
        self.assertIn("1 older than 7 days", mixed)
        only_old = context([old])
        self.assertNotIn(old["run_id"], only_old)
        self.assertIn("all older than 7 days", only_old)

    def test_ready_context_reuses_bounded_analysis_and_successful_checks(self) -> None:
        result = {
            "checkpoint": "review",
            "work": {
                "objective": "resume safe work",
                "decisions": [
                    {"id": "keep_boundary", "status": "accepted", "text": "Keep the boundary."}
                ],
                "remaining_work": [],
                "blockers": [],
                "inspected_scope": [
                    {"path": "src/module.py", "role": "inspected"}
                ],
            },
            "reuse": {
                "decision": "reuse_unchanged_evidence",
                "required_docs": "reuse",
                "inspected_scope_count": 1,
                "accepted_decisions": [
                    {"id": "keep_boundary", "status": "accepted"}
                ],
                "successful_verification": [
                    {"id": "focused-unit", "kind": "unit"}
                ],
                "rerun_when": [
                    "state_changed",
                    "external_freshness_required",
                    "different_acceptance_boundary",
                ],
            },
        }

        context = claude_continuation_hook._resume_brief(result)

        self.assertIn("Reuse [reuse_unchanged_evidence]", context)
        self.assertIn("accepted_decisions=1; successful_checks=1", context)
        self.assertIn("Recorded analysis, accepted decisions", context)
        self.assertIn("Unchanged required docs are reusable", context)
        self.assertIn("do not rerun identical checks", context)
        self.assertIn("state changed", context)
        self.assertIn("external freshness required", context)
        self.assertIn("different acceptance boundary", context)
        self.assertIn("Accepted [accepted]: keep_boundary", context)
        self.assertIn("Inspected [inspected]: src/module.py", context)
        self.assertIn("Verified [unit]: focused-unit", context)

    def test_ready_context_does_not_claim_unrecorded_doc_reading(self) -> None:
        result = {
            "checkpoint": "source docs",
            "work": {"objective": "resume safely"},
            "reuse": {
                "decision": "reuse_unchanged_evidence",
                "required_docs": "not_recorded",
                "inspected_scope_count": 0,
                "accepted_decisions": [],
                "successful_verification": [],
                "rerun_when": ["state_changed"],
            },
        }

        context = claude_continuation_hook._resume_brief(result)

        self.assertIn("Required-doc reading is not recorded reusable", context)
        self.assertNotIn("Unchanged required docs are reusable", context)

    def test_session_start_refuses_drift_without_rendering_saved_work(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = RuntimeFixture(directory)
            (fixture.project / "src" / "module.py").write_text(
                "drifted = True\n", encoding="utf-8"
            )
            _kill_owner(fixture)

            output = ClaudeContinuationAdapter.session_start(
                {
                    "hook_event_name": "SessionStart",
                    "source": "startup",
                    "cwd": str(fixture.project),
                    "session_id": "new-session",
                }
            )

            context = output["hookSpecificOutput"]["additionalContext"]
            self.assertIn("drift_refused", context)
            self.assertNotIn("resume safe work", context)
            self.assertNotIn("Unchanged required docs", context)
            self.assertNotIn("do not rerun identical checks", context)
            self.assertNotIn("reuse", context.lower())

    def test_binding_refusal_renders_neither_saved_work_nor_reuse_advice(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = RuntimeFixture(directory)
            ready = {
                "result": "ready",
                "evidence_path": str(fixture.evidence),
                "run_id": fixture.run_id,
                "resume_generation": 1,
                "work": {"objective": "must stay hidden"},
                "reuse": {"decision": "reuse_unchanged_evidence"},
                "checkpoint": "review",
            }
            with patch.object(
                claude_continuation_hook, "resume_last", return_value=ready
            ), patch.object(
                claude_continuation_hook,
                "bind_resumed_runtime_session",
                side_effect=RuntimeError("binding refused"),
            ):
                output = ClaudeContinuationAdapter.session_start(
                    {
                        "hook_event_name": "SessionStart",
                        "cwd": str(fixture.project),
                        "session_id": "new-session",
                    }
                )

            context = output["hookSpecificOutput"]["additionalContext"]
            self.assertNotIn("must stay hidden", context)
            self.assertNotIn("reuse", context.lower())

    def test_every_common_refusal_omits_saved_work_and_reuse_advice(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = RuntimeFixture(directory)
            for code in (
                "live_owner_refused",
                "owner_unproven_wait",
                "drift_refused",
                "invalid_packet",
                "local_boundary_failed",
                "claim_lost",
            ):
                with self.subTest(code=code), patch.object(
                    claude_continuation_hook,
                    "resume_last",
                    return_value={
                        "result": code,
                        "work": {"objective": "must stay hidden"},
                        "reuse": {"decision": "reuse_unchanged_evidence"},
                    },
                ):
                    output = ClaudeContinuationAdapter.session_start(
                        {
                            "hook_event_name": "SessionStart",
                            "cwd": str(fixture.project),
                            "session_id": "new-session",
                        }
                    )
                context = output["hookSpecificOutput"]["additionalContext"]
                self.assertNotIn("must stay hidden", context)
                self.assertNotIn("reuse", context.lower())


class ClaudeContinuationSetupTests(unittest.TestCase):
    def test_auto_dispatch_for_post_and_session_start_preserves_python_rollback(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            launcher = base / "moru-hook"
            launcher.write_text(native_launcher_header())
            launcher.chmod(0o755)
            for name in ("moru-hook-native", "python3"):
                stub = base / name
                stub.write_text(f"#!/bin/sh\necho {name}\n")
                stub.chmod(0o755)
            for args, backend, expected in (
                (["session-start"], "auto", "moru-hook-native"),
                (["session-start"], "python", "python3"),
                (["session-start", "extra"], "auto", "python3"),
                ([], "auto", "moru-hook-native"),
                ([], "python", "python3"),
                (["unexpected"], "auto", "python3"),
            ):
                result = subprocess.run(
                    [str(launcher), CONTINUATION_ALIAS, *args], check=True,
                    env={"PATH": directory, "MORU_LAUNCHER_BACKEND": backend},
                    capture_output=True, text=True,
                )
                self.assertEqual(expected + "\n", result.stdout)

    def test_setup_installs_session_and_both_post_tool_events_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "settings.json"
            launcher = Path(directory) / "moru-hook"

            first = configure_claude_continuation(
                target,
                dry_run=False,
                launcher_path=launcher,
                matcher="Edit|Write",
            )
            before = target.read_bytes()
            second = configure_claude_continuation(
                target,
                dry_run=False,
                launcher_path=launcher,
                matcher="Edit|Write",
            )

            config = read_json(target)
            self.assertTrue(all(item["status"] == "installed" for item in first))
            self.assertTrue(all(item["status"] == "ok" for item in second))
            self.assertEqual(before, target.read_bytes())
            self.assertEqual(
                SESSION_START_MATCHER,
                config["hooks"]["SessionStart"][0]["matcher"],
            )
            for event in ("SessionStart", "PostToolUse", "PostToolUseFailure"):
                command = config["hooks"][event][0]["hooks"][0]["command"]
                self.assertIn(CONTINUATION_ALIAS, command)
                self.assertEqual(event == "SessionStart", command.endswith(" session-start"))

            # An older install must not leave a second managed session hook.
            group = config["hooks"]["SessionStart"][0]
            old_command = config["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
            group["hooks"][0]["command"] = old_command
            user_commands = [
                "local-hook", "python3 ~/tools/claude-continuation-hook-helper.py",
                old_command + " && local-hook", "echo 'claude-continuation-hook",
            ]
            group["hooks"].extend({"type": "command", "command": cmd} for cmd in user_commands)
            group["hooks"].append({
                "type": "command",
                "command": f"TAO_HOOK_SOFT_FAIL=1 '/old bin/tao-hook' {CONTINUATION_ALIAS}",
            })
            target.write_text(json.dumps(config))
            updates = configure_claude_continuation(
                target, dry_run=False, launcher_path=launcher, matcher="Edit|Write",
            )
            self.assertEqual(["installed", "ok", "ok"], [item["status"] for item in updates])
            groups = read_json(target)["hooks"]["SessionStart"]
            self.assertEqual([*user_commands, old_command + " session-start"],
                             [hook["command"] for group in groups for hook in group["hooks"]])


if __name__ == "__main__":
    unittest.main()
