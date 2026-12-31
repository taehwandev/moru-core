from __future__ import annotations

import importlib.util
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch
from contextlib import ExitStack, redirect_stdout
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

_GATE_SPEC = importlib.util.spec_from_file_location(
    "claude_pretool_gate_under_test", ROOT / "scripts" / "claude_pretool_gate.py"
)
assert _GATE_SPEC and _GATE_SPEC.loader
gate = importlib.util.module_from_spec(_GATE_SPEC)
_GATE_SPEC.loader.exec_module(gate)

from support.claude_setup import (
    _EDIT_TOOL_MATCHER,
    _PRETOOL_GATE_ALIAS,
    _PRETOOL_GATE_MATCHER,
    _merge_claude_pre_tool_gate,
)
from support.global_state import STATE_HOME_ENV, UNDER_TEST_ENV
from codex_operator_review import OperatorReview
from support.setup_config_files import read_json
from agent_continuation_checkpoint import write_continuation_checkpoint
from agent_execution_capsule_state import PREFLIGHT_SNAPSHOT_SCHEMA_VERSION
from agent_route_state import request_fingerprint, route_fingerprint
from agent_run_registry import register_run, transition_run
from agent_runtime_session import resolve_runtime_evidence
import claude_worktree_gate as worktree_gate


class CodexRepairableApprovalTests(unittest.TestCase):
    """Repair a workflow boundary before asking for an exception to it."""

    def _project(self, base: Path, *, linked: bool = True) -> Path:
        project = _opt_in_project(base)
        (project / ".gitignore").write_text(".moru/\n")
        (project / "tools").mkdir()
        (project / "tools/check.py").write_text("print('checked')\n")
        policy = project / gate.WORKTREE_POLICY_PATH
        policy.parent.mkdir(parents=True)
        policy.write_text(json.dumps({"schema_version": 1, "require_linked_worktree": True,
                                     "require_workflow_entry": True,
                                     "protected_branches": ["main"]}))
        for args in (["init", "-q", "-b", "main"], ["add", "."],
                     ["-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                      "commit", "-qm", "fixture"]):
            subprocess.run(["git", "-C", str(project), *args], check=True, capture_output=True)
        if linked:
            target = base / "linked"
            subprocess.run(["git", "-C", str(project), "worktree", "add", "-qb", "task", str(target)],
                           check=True, capture_output=True)
            (target / ".moru").mkdir()
            return target
        return project

    def test_unknown_command_recovers_through_authorized_start_without_operator(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"MORU_PRETOOL_RUNTIME": "codex", STATE_HOME_ENV: tmp + "/state"}
        ):
            project = self._project(Path(tmp))
            payload = {"tool_name": "Bash", "cwd": str(project), "session_id": "recovery",
                       "tool_input": {"command": "python3 tools/check.py"}}
            _, before = _decide(payload)
            self.assertEqual("deny", _decision_of(before))
            self.assertIn("run the workflow start hook", _reason(before))
            self.assertIn("effect: unknown", _reason(before))
            self.assertNotIn("Moru operator decision required", _reason(before))
            self.assertFalse((Path(tmp) / "state/codex-operator-review").exists())

            _write_preflight(project, "recovery", runtime="codex")
            _, after = _decide(payload)
            self.assertEqual("allow", _decision_of(after))
            self.assertNotIn("Moru operator decision required", after)

    def test_unknown_in_read_only_run_stays_denied_without_useless_approval(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"MORU_PRETOOL_RUNTIME": "codex", STATE_HOME_ENV: tmp + "/state"}
        ):
            project = self._project(Path(tmp))
            _write_preflight(project, "lookup", command="analysis", read_only=True, runtime="codex")
            _, out = _decide({"tool_name": "Bash", "cwd": str(project), "session_id": "lookup",
                              "tool_input": {"command": "python3 tools/check.py"}})
            self.assertEqual("deny", _decision_of(out))
            self.assertIn("read-only", _reason(out))
            self.assertIn("effect: unknown", _reason(out))
            self.assertNotIn("Moru operator decision required", _reason(out))
            self.assertFalse((Path(tmp) / "state/codex-operator-review").exists())

    def test_default_checkout_runner_deferral_cannot_bypass_read_only_run(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"MORU_PRETOOL_RUNTIME": "codex", STATE_HOME_ENV: tmp + "/state"}
        ):
            project = self._project(Path(tmp), linked=False)
            (project / gate.WORKTREE_POLICY_PATH).unlink()
            _write_preflight(project, "lookup", command="analysis", read_only=True, runtime="codex")
            _, out = _decide({"tool_name": "Bash", "cwd": str(project), "session_id": "lookup",
                              "tool_input": {"command": "npm install"}})
            self.assertEqual("deny", _decision_of(out))
            self.assertIn("read-only", _reason(out))

    def test_unknown_in_protected_checkout_keeps_isolation_without_operator(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"MORU_PRETOOL_RUNTIME": "codex", STATE_HOME_ENV: tmp + "/state"}
        ):
            project = self._project(Path(tmp), linked=False)
            _, out = _decide({"tool_name": "Bash", "cwd": str(project), "session_id": "isolation",
                              "tool_input": {"command": "python3 tools/check.py && git status --short"}})
            self.assertEqual("deny", _decision_of(out))
            self.assertIn("worktree", _reason(out))
            self.assertNotIn("Moru operator decision required", _reason(out))
            self.assertFalse((Path(tmp) / "state/codex-operator-review").exists())

    def test_literal_env_unittest_glob_executes_without_extra_moru_permission(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"MORU_PRETOOL_RUNTIME": "codex", STATE_HOME_ENV: tmp + "/state"}
        ):
            project = self._project(Path(tmp))
            tests = project / "tests"
            tests.mkdir()
            (tests / "test_check_case.py").write_text(
                "import unittest\nclass Check(unittest.TestCase):\n"
                "    def test_result(self):\n        self.assertEqual(2, 1 + 1)\n"
            )
            command = (f"cd {shlex.quote(str(project))} && env PYTHONDONTWRITEBYTECODE=1 "
                       "python3 -m unittest discover -s tests -p 'test_check*.py'")
            payload = {"tool_name": "exec_command", "cwd": str(project), "session_id": "test-run",
                       "tool_input": {"cmd": command}}
            _, out = _decide(payload)
            self.assertEqual("allow", _decision_of(out), out)
            result = subprocess.run(command, shell=True, cwd=project, capture_output=True, text=True,
                                    env=os.environ, timeout=30)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertIn("Ran 1 test", result.stderr)
            self.assertFalse((project / ".moru/runs").exists())
            self.assertFalse((Path(tmp) / "state/codex-operator-review").exists())

    def test_finished_codex_unknown_keeps_conditional_recovery_without_operator(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"MORU_PRETOOL_RUNTIME": "codex", STATE_HOME_ENV: tmp + "/state"}
        ):
            project = self._project(Path(tmp))
            _write_preflight(project, "finished", runtime="codex")
            evidence = resolve_runtime_evidence(project, {"runtime": "codex", "session_id": "finished"})
            transition_run(project, evidence, "completed")
            _attest_finished_publication(project, evidence)
            _, out = _decide({"tool_name": "Bash", "cwd": str(project), "session_id": "finished",
                              "tool_input": {"command": "python3 tools/check.py"}})
            self.assertEqual("deny", _decision_of(out))
            self.assertIn("continue without another workflow start", _reason(out))
            self.assertNotIn("No exact registered preflight", _reason(out))
            self.assertNotIn("Moru operator decision required", _reason(out))
            self.assertFalse((Path(tmp) / "state/codex-operator-review").exists())


# `record_session_project` writes under the global state home, and these cases
# run it for real against temporary projects. With no override it wrote into
# the developer's own `~/.moru/claude-session-projects/`, where nothing removes
# it: one session id there had reached 465 KB of paths that stopped existing
# months ago, and the Stop gate walks every one of them. The cases that assert
# the override itself patch the same variable inside their own `with`, so they
# are unaffected.
_ENVIRONMENT = ExitStack()


def setUpModule() -> None:
    home = _ENVIRONMENT.enter_context(tempfile.TemporaryDirectory())
    # A caller already inside the build queue would suppress raw-build denials.
    # Runtime, session and policy overrides belong to individual cases only.
    _ENVIRONMENT.enter_context(patch.dict(os.environ, {
        "PATH": os.environ["PATH"], "HOME": home,
        STATE_HOME_ENV: str(Path(home) / ".moru"), UNDER_TEST_ENV: "1",
    }, clear=True))


def tearDownModule() -> None:
    _ENVIRONMENT.close()


def _isolated_env(**overrides: str) -> dict:
    """An environment cleared of every signal except where state is kept.

    Clearing `os.environ` is how a case proves the gate read one exact hint
    and nothing else. The state home is not one of those hints -- it only says
    which directory the session-project index lives in -- and clearing it sent
    that index straight back to the developer's own `~/.moru`.
    """

    kept = (
        {STATE_HOME_ENV: os.environ[STATE_HOME_ENV]}
        if STATE_HOME_ENV in os.environ
        else {}
    )
    return {**kept, **overrides}


def _decide(payload: dict) -> tuple[int, str]:
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        code = gate.decide(payload)
    return code, buffer.getvalue()


def _reason(out: str) -> str:
    # A deferred verdict carries its reason to the agent as additionalContext.
    output = json.loads(out)["hookSpecificOutput"]
    return output.get("permissionDecisionReason") or output.get("additionalContext", "")


def _decision_of(out: str) -> str:
    """The verdict a hook answer gives: silent and deferred answers have none."""

    if not out.strip():
        return "allow"
    return json.loads(out)["hookSpecificOutput"].get("permissionDecision", "defer")


def _opt_in_project(base: Path) -> Path:
    project = base / "proj"
    (project / ".moru").mkdir(parents=True)
    (project / "AGENTS.md").write_text("uses moru-hook\n", encoding="utf-8")
    return project


def _require_linked_worktree(project: Path, *, linked: bool = False) -> None:
    git_marker = project / ".git"
    if linked:
        git_marker.write_text("gitdir: ../common/worktrees/proj\n", encoding="utf-8")
    else:
        git_marker.mkdir()
    policy = project / gate.WORKTREE_POLICY_PATH
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "require_linked_worktree": True,
                "protected_branches": ["develop", "main"],
            }
        ),
        encoding="utf-8",
    )


def _write_preflight(
    project: Path, session_id: str | None = None, *,
    command: str = "task", read_only: bool = False, runtime: str = "claude",
) -> None:
    """Write preflight evidence the way `start` does, stamped with its session."""
    if session_id is None:
        (project / ".moru" / "preflight.json").write_text("{}", encoding="utf-8")
        return
    session = {"runtime": runtime, "session_id": session_id}
    if resolve_runtime_evidence(project, session) is not None:
        return
    route = {"command": command, "gates": ["finish"], "required_docs": []}
    intake = {"request": "test request", "request_classified": False}
    run_id = uuid.uuid4().hex
    evidence = project / ".moru" / "runs" / run_id / "preflight.json"
    evidence.parent.mkdir(parents=True)
    registered = register_run(project, evidence, route, intake)
    assert registered["run_id"] == run_id
    payload = {
        "project": str(project),
        "rules": str(project),
        "route": route,
        "request_intake": intake,
        "runtime_session": session,
        "execution_mode": {"read_only": read_only},
        "execution_snapshot": {
            "schema_version": PREFLIGHT_SNAPSHOT_SCHEMA_VERSION,
            "route_fingerprint": route_fingerprint(route),
            "request_fingerprint": request_fingerprint(intake),
            "required_docs": [],
        },
    }
    evidence.write_text(json.dumps(payload), encoding="utf-8")
    write_continuation_checkpoint(
        project=project,
        rules=project,
        run_id=run_id,
        kind="initial",
        binding_path=evidence,
        work={"objective": "task workflow"},
    )


def _write_custom_preflight(
    project: Path,
    session_id: str,
    relative_path: str = "preflight-hotfix.json",
) -> Path:
    """Write an explicit project-local evidence path accepted by ``start``."""
    session = {"runtime": "claude", "session_id": session_id}
    route = {"command": "task", "gates": ["finish"], "required_docs": []}
    intake = {"request": "test request", "request_classified": False}
    evidence = project / ".moru" / relative_path
    evidence.parent.mkdir(parents=True, exist_ok=True)
    register_run(project, evidence, route, intake)
    evidence.write_text(
        json.dumps(
            {
                "project": str(project),
                "rules": str(project),
                "route": route,
                "request_intake": intake,
                "runtime_session": session,
                "execution_snapshot": {
                    "schema_version": PREFLIGHT_SNAPSHOT_SCHEMA_VERSION,
                    "route_fingerprint": route_fingerprint(route),
                    "request_fingerprint": request_fingerprint(intake),
                    "required_docs": [],
                },
            }
        ),
        encoding="utf-8",
    )
    return evidence


def _age_preflight(
    project: Path, seconds: float, session_id: str | None = None
) -> None:
    preflight = (
        resolve_runtime_evidence(
            project, {"runtime": "claude", "session_id": session_id}
        )
        if session_id
        else None
    )
    candidates = list((project / ".moru").glob("runs/*/preflight.json"))
    preflight = preflight or (
        candidates[-1] if candidates else project / ".moru" / "preflight.json"
    )
    stamp = time.time() - seconds
    os.utime(preflight, (stamp, stamp))


# Gate 2 (sprawl) tests only need gate 1 satisfied; `start` stamping this
# session into the preflight is exactly what that means.
_satisfy_workflow_entry = _write_preflight


# Policy violations are deterministic refusals.  Returning ``ask`` here makes
# Claude turn every stopped Edit, Write, or Bash call into an operator prompt,
# even though the agent can repair workflow-entry failures itself.
STOP_DECISION = "deny"


class ClaudePreToolGateTests(unittest.TestCase):
    def test_retrospective_edits_allowed_unless_explicit_read_only(self) -> None:
        for read_only in (False, True):
            with self.subTest(read_only=read_only), tempfile.TemporaryDirectory() as tmp:
                project = _opt_in_project(Path(tmp))
                _write_preflight(project, "maintenance", command="retrospective", read_only=read_only)
                _, out = _decide({"tool_name": "Edit", "cwd": str(project),
                                  "tool_input": {"file_path": str(project / "AGENTS.md")},
                                  "session_id": "maintenance"})
                if read_only:
                    self.assertIn("read-only", _reason(out))
                else:
                    self.assertEqual("", out)

    def test_active_read_run_denies_edit_and_bash_even_with_worktree_waiver(self) -> None:
        from workflow_effect_policy import ROUTE_MINIMUM_EFFECT

        for command, effect in ROUTE_MINIMUM_EFFECT.items():
            if effect != "read":
                continue
            for linked in (False, True):
                with self.subTest(command=command, linked=linked), tempfile.TemporaryDirectory() as tmp:
                    project = _opt_in_project(Path(tmp))
                    _write_preflight(project, "read-session", command=command)
                    if linked:
                        _require_linked_worktree(project, linked=True)
                    for tool, tool_input in (
                        ("Edit", {"file_path": str(project / "source.py")}),
                        ("Write", {"file_path": str(project / "source.py")}),
                        ("Bash", {"command": "echo changed > source.py"}),
                    ):
                        _, out = _decide({"tool_name": tool, "tool_input": tool_input,
                                          "cwd": str(project), "session_id": "read-session"})
                        self.assertEqual("deny", json.loads(out)["hookSpecificOutput"]["permissionDecision"])
                        self.assertIn("authorized writable", _reason(out))
                    self.assertFalse((project / "source.py").exists())

    def test_explicit_read_only_task_also_denies_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project, "read-task", read_only=True)
            _, out = _decide({"tool_name": "Edit", "cwd": str(project), "session_id": "read-task"})
            self.assertIn("read-only", _reason(out))

    def test_read_run_can_start_writable_route_but_not_use_bootstrap_to_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project, "read-transition", command="review")
            base = {"tool_name": "Bash", "cwd": str(project), "session_id": "read-transition"}
            _, start_out = _decide({**base, "tool_input": {
                "command": f"{gate.stable_launcher_path()} start --project {project}"
            }})
            self.assertEqual("", start_out)
            _, write_out = _decide({**base, "tool_input": {"command": "git worktree add ../task"}})
            self.assertIn("authorized writable", _reason(write_out))

    def test_unreadable_active_evidence_does_not_allow_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            evidence = project / "broken.json"
            evidence.write_text("not json", encoding="utf-8")
            with patch.object(gate, "session_evidence", return_value=evidence):
                _, out = _decide({"tool_name": "Edit", "cwd": str(project), "session_id": "read"})
            self.assertEqual("deny", json.loads(out)["hookSpecificOutput"]["permissionDecision"])
            self.assertIn("cannot be read", _reason(out))

    def test_read_only_command_does_not_load_mutation_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            with patch.object(gate, "_read_run_mutation_denial", side_effect=AssertionError("not a mutation")):
                _, out = _decide({"tool_name": "Bash", "cwd": str(project),
                                  "tool_input": {"command": "git status --short"}, "session_id": "read"})
            self.assertEqual("", out)

    def test_http_reads_skip_write_entry_and_writes_follow_active_authority(self) -> None:
        for route in (None, "triage", "bugfix"):
            with self.subTest(route=route), tempfile.TemporaryDirectory() as tmp:
                project = _opt_in_project(Path(tmp))
                if route:
                    _write_preflight(project, "http-session", command=route)
                base = {"tool_name": "Bash", "cwd": str(project), "session_id": "http-session"}
                _, read_out = _decide({**base, "tool_input": {
                    "command": "curl -q -sS https://example.test/api/events | jq length"}})
                self.assertEqual("", read_out)
                _, write_out = _decide({**base, "tool_input": {
                    "command": "curl -q -X POST https://example.test/api/items -d '{}'"}})
                if route == "bugfix":
                    self.assertEqual("", write_out, "Writable evidence must not inherit a read-only veto")
                else:
                    self.assertIn("deny", write_out)

    def test_unverified_command_diagnostic_does_not_claim_a_proven_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project, "http-session", command="triage")
            _, out = _decide({"tool_name": "Bash", "cwd": str(project), "session_id": "http-session",
                              "tool_input": {"command": "curl https://example.test/"}})
            reason = _reason(out)
            self.assertIn("not proof it changes data", reason)
            self.assertIn("put -q first", reason)
            self.assertIn("effect: unknown", reason)
            self.assertIn("no duplicate user approval", reason)
            self.assertIn("do not request write authority just to run a lookup", reason)

    def test_bash_outside_moru_project_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, out = _decide({"tool_name": "Bash", "cwd": tmp, "session_id": "s"})
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_the_waiver_predicate_answers_for_itself(self) -> None:
        """Tested directly, because `decide` cannot tell these two apart.

        `decide` refuses the main checkout on the worktree rule before it ever
        reaches this predicate, so a mutant that made the predicate say "yes"
        for the main checkout survived every route through `decide`. The
        predicate still has to be right on its own: it answers whether this
        checkout proved its isolation, not whether some caller happened to
        check first.
        """

        with tempfile.TemporaryDirectory() as tmp:
            main = _opt_in_project(Path(tmp))
            _require_linked_worktree(main)
            linked = _opt_in_project(Path(tmp) / "wt")
            _require_linked_worktree(linked, linked=True)
            bare = _opt_in_project(Path(tmp) / "bare")

            self.assertFalse(gate.worktree_policy_satisfied(main))
            self.assertTrue(gate.worktree_policy_satisfied(linked))
            self.assertFalse(gate.worktree_policy_satisfied(bare))

    def test_the_main_checkout_may_create_the_worktree_it_is_sent_to(self) -> None:
        """The remedy the denial names has to work where the denial is read.

        `git worktree add` is bootstrap, so it was already allowed here, but
        nothing pinned that: the refusal tells the reader to go create a
        worktree, and if that one command ever stopped being allowed from the
        protected checkout the instruction would have no route at all. A reader
        who cannot run it stops and asks a human, which is the outcome this
        gate exists to avoid.
        """

        with tempfile.TemporaryDirectory() as tmp:
            main = _opt_in_project(Path(tmp))
            _require_linked_worktree(main)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(main),
                    "session_id": "no-evidence",
                    "tool_input": {
                        "command": f"git worktree add {tmp}/wt -b topic main"
                    },
                }
            )

        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_each_refusal_names_the_condition_that_caused_it(self) -> None:
        """Four conditions end at one refusal, and it described only one of them.

        The remedy it gave -- go work in a linked worktree -- fits a named
        target and an authoring Git command. A reader refused because their
        line was a pipeline was already in a worktree, so that remedy read as
        the gate blocking something else, and they went looking for the cause
        elsewhere. That happened twice in one session, to the agent maintaining
        this file, before the message was made to say which condition fired.
        """

        with tempfile.TemporaryDirectory() as tmp:
            main = _opt_in_project(Path(tmp))
            _require_linked_worktree(main)
            linked = Path(tmp) / "linked"
            (linked / ".moru").mkdir(parents=True)
            (linked / "AGENTS.md").write_text("uses moru-hook\n", encoding="utf-8")
            _require_linked_worktree(linked, linked=True)

            # Literal field extraction is a reader. Redirecting the output in
            # the awk program must still name the offending pipeline step.
            code, out = _decide({
                "tool_name": "Bash", "cwd": str(main), "session_id": "no-evidence",
                "tool_input": {"command": "grep x README.md | awk '{print $1}'"},
            })
            self.assertEqual((0, ""), (code, out))

            # Use a non-build script so the build queue does not take precedence.
            cases = {
                "Readers may pipe; `npm` is not one": (main, "npm run lint | tail -4"),
                "Readers may pipe; `awk` is not one": (main, """grep x README.md | awk '{print $1 > "out"}'"""),
                "Readers may pipe; `git apply` is not one": (main, "git diff | git apply --check"),
                "chains, pipes, and multiline": (main, "grep x README.md > found.txt"),
                "expand substitutions, backquotes, and variables": (main, "npm run lint $(ls tests)"),
                "Git command writes to the protected checkout": (main, "git commit -m wip"),
                "protected path named": (linked, f"python3 tool.py --project {main}"),
            }
            for expected, (cwd, command) in cases.items():
                with self.subTest(cause=expected):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(cwd),
                            "session_id": "no-evidence",
                            "tool_input": {"command": command},
                        }
                    )

                    self.assertEqual(0, code)
                    self.assertIn(expected, _reason(out))

    def test_codex_protected_command_diagnostics_keep_the_denial_and_name_the_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}):
            main = _opt_in_project(Path(tmp))
            _require_linked_worktree(main)
            linked = Path(tmp) / "linked"
            (linked / ".moru").mkdir(parents=True)
            (linked / "AGENTS.md").write_text("uses moru-hook\n", encoding="utf-8")
            _require_linked_worktree(linked, linked=True)
            cases = (
                (linked, f"python3 tool.py --project {main}", "without the wrapper"),
                (main, "npm run build | tail -4", "run that step alone"),
            )
            for cwd, command, hint in cases:
                with self.subTest(command=command):
                    _, output = _decide({
                        "tool_name": "Bash", "cwd": str(cwd), "session_id": "no-evidence",
                        "tool_input": {"command": command},
                    })
                    self.assertIn(hint, _reason(output))
                    self.assertEqual(STOP_DECISION, json.loads(output)["hookSpecificOutput"]["permissionDecision"])

    def test_a_named_cause_never_replaces_the_remedy(self) -> None:
        """The cause is added in front of the route out, not instead of it."""

        with tempfile.TemporaryDirectory() as tmp:
            main = _opt_in_project(Path(tmp))
            _require_linked_worktree(main)

            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(main),
                    "session_id": "no-evidence",
                    "tool_input": {"command": "npm run lint | tail -4"},
                }
            )

        self.assertEqual(0, code)
        reason = _reason(out)
        self.assertIn("git worktree add", reason)
        self.assertNotIn(worktree_gate.MAIN_CHECKOUT_OVERRIDE_ENV, reason)
        self.assertLess(reason.index("Cause:"), reason.index("Next:"))
        self.assertLess(len(reason), 400)

    def test_an_unnamed_cause_still_produces_the_refusal(self) -> None:
        """A cause it cannot name must never turn a denial into an allow."""

        with tempfile.TemporaryDirectory() as tmp:
            main = _opt_in_project(Path(tmp))
            _require_linked_worktree(main)

            reason = worktree_gate.worktree_deny_reason(main, "main", "no such cause")

        self.assertIn("worktree gate", reason)
        self.assertIn("Next:", reason)
        self.assertNotIn("Cause:", reason)

    def test_the_worktree_denial_is_concise_and_actionable(self) -> None:
        """A frequent refusal keeps the executable remedy without the essay."""

        with tempfile.TemporaryDirectory() as tmp:
            main = _opt_in_project(Path(tmp))
            _require_linked_worktree(main)
            reason = worktree_gate.worktree_deny_reason(main, "main")

        self.assertIn("git worktree add", reason)
        self.assertIn("run alone", reason)
        self.assertNotIn("missing parent directories", reason)
        self.assertNotIn("`mkdir`", reason)
        self.assertLess(len(reason), 400)

    def test_a_linked_worktree_may_edit_without_workflow_evidence(self) -> None:
        """The worktree is the isolation, so it is the thing worth requiring.

        Separating a task into its own linked worktree is what stops two tasks
        colliding in one checkout. Requiring a started run on top of that
        blocked the very move the policy asks for: a compliant worktree could
        not be written to until the agent had also produced preflight evidence,
        so the cheapest path was to turn the gate off and lose the protection
        with it.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)
            code, out = _decide(
                {
                    "tool_name": "Edit",
                    "cwd": str(project),
                    "session_id": "no-evidence",
                    "tool_input": {"file_path": str(project / "AGENTS.md")},
                }
            )

        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_a_linked_worktree_may_run_a_mutating_command(self) -> None:
        # Editing and running a build or a copy are the same work.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "no-evidence",
                    "tool_input": {"command": "cp ../main/AGENTS.md ."},
                }
            )

        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_a_linked_worktree_may_run_ordinary_git(self) -> None:
        """Committing on your own branch is the reason to have a worktree.

        The first cut of the shared-state rule excluded Git from the waiver
        wholesale, which denied `git commit` inside the agent's own worktree.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)
            for command in (
                "git commit -m x",
                "git checkout -b topic",
                "git stash",
                "git fetch origin",
                "git worktree add ../topic",
            ):
                with self.subTest(command=command):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(project),
                            "session_id": "no-evidence",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code)
                    decision = json.loads(out)["hookSpecificOutput"]
                    self.assertEqual("allow", decision["permissionDecision"])
                    self.assertIn("ordinary Git", decision["permissionDecisionReason"])

    def test_a_linked_worktree_restores_its_own_files_without_a_hook_ask(self) -> None:
        """Putting this worktree's own files back is native permission's call.

        A hook `ask` has no "don't ask again", so restoring the DTOs before
        each rerun of a conversion asked every time. Branch-moving spellings
        and the protected checkout still ask.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)

            def decision(command: str) -> str:
                code, out = _decide(
                    {
                        "tool_name": "Bash",
                        "cwd": str(project),
                        "session_id": "no-evidence",
                        "tool_input": {"command": command},
                    }
                )
                self.assertEqual(0, code)
                return _decision_of(out)

            for command in (
                "git checkout -- app/src/main/java/data/dto/",
                "git checkout HEAD -- src/a.kt src/b.kt",
                "git restore src/app.py",
                "git restore --source=HEAD~1 --worktree src/app.py",
            ):
                with self.subTest(command=command):
                    self.assertEqual("allow", decision(command))

            for command in (
                "git checkout -f main",
                "git checkout -B main origin/main",
                "git checkout -f -- src/app.py",
                "git -C ../other checkout -- src/app.py",
                "git reset --hard origin/main",
            ):
                with self.subTest(command=command):
                    self.assertEqual("ask", decision(command))

    def test_unclassified_git_keeps_claudes_normal_permission_flow(self) -> None:
        """A missing hazard entry must not become an unconditional approval."""

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)
            for command in ("git fsck --full", "git fast-import"):
                with self.subTest(command=command):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(project),
                            "session_id": "no-evidence",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code)
                    self.assertEqual("", out)

    def test_main_launched_session_may_target_the_linked_worktree(self) -> None:
        """The launch checkout is context, not a second mutation target."""

        with tempfile.TemporaryDirectory() as tmp:
            main = _opt_in_project(Path(tmp) / "main")
            _require_linked_worktree(main)
            worktree = _opt_in_project(Path(tmp) / "worktree")
            _require_linked_worktree(worktree, linked=True)

            for command in (
                f"cd {worktree} && git commit -m x",
                f"git -C {worktree} commit -m x",
            ):
                with self.subTest(command=command):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(main),
                            "session_id": "main-launched",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code)
                    self.assertEqual(
                        "allow",
                        json.loads(out)["hookSpecificOutput"]["permissionDecision"],
                    )

            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(main),
                    "session_id": "main-launched",
                    "tool_input": {"command": f"cd {worktree} && python3 build.py"},
                }
            )
            self.assertEqual((0, ""), (code, out))

            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(main),
                    "session_id": "main-launched",
                    "tool_input": {
                        "command": f"cd {worktree} && python3 {main / 'mutate.py'}"
                    },
                }
            )
            self.assertEqual(0, code)
            self.assertIn("worktree gate", _reason(out))

            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(main),
                    "session_id": "main-launched",
                    "tool_input": {"command": f"git -C {main} commit -m x"},
                }
            )
            self.assertEqual(0, code)
            self.assertIn("worktree gate", _reason(out))

    def test_compound_git_is_not_explicitly_approved(self) -> None:
        """An allow for Git must not absorb a second shell command."""

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "no-evidence",
                    "tool_input": {"command": "git status && rm -rf ../other"},
                }
            )

        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_a_shared_state_hazard_reaches_the_operator_as_a_question(self) -> None:
        """`ask`, not `deny`: force-pushing is a decision, not a mistake.

        Every worktree shares one Git directory, so these commands leave the
        isolation the waiver is granted for. They are also sometimes exactly
        what was meant, and only `ask` renders a prompt the operator can settle
        once with "don't ask again" -- a `deny` here would have no remedy the
        agent could apply, which is what `deny` is for.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)
            for command in (
                "git push --force origin main",
                "git branch -D main",
                "git branch -vD main",
                "git show --output=/tmp/leak HEAD",
                "git config --local core.hooksPath /tmp/hooks",
            ):
                with self.subTest(command=command):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(project),
                            "session_id": "no-evidence",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code)
                    if command in {"git branch -D main", "git branch -vD main"}:
                        self.assertEqual("", out)
                        continue
                    decision = json.loads(out)["hookSpecificOutput"]
                    self.assertEqual("ask", decision["permissionDecision"])
                    self.assertIn("worktree", decision["permissionDecisionReason"])

    def test_deleting_a_protected_remote_branch_from_a_worktree_asks(self) -> None:
        """QA: `git push origin --delete main` passed with no question at all."""

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)
            for command, expected in (("git push origin --delete main", "ask"),
                                      ("git push origin :develop", "ask"),
                                      ("git push origin --delete topic", None)):
                with self.subTest(command=command):
                    code, out = _decide({"tool_name": "Bash", "cwd": str(project),
                                         "session_id": "no-evidence", "tool_input": {"command": command}})
                    self.assertEqual(0, code)
                    decision = json.loads(out)["hookSpecificOutput"].get("permissionDecision") if out else None
                    if expected:
                        self.assertEqual(expected, decision)
                    else:
                        self.assertNotEqual("ask", decision)

    def test_ref_maintenance_is_a_question_not_a_dead_end(self) -> None:
        """Deleting a merged branch there had no route at all.

        The protected checkout was written as a short list of permitted
        commands, refusing everything else, and the list was never going to be
        complete. First it missed `merge` and `pull`, so work done in a
        worktree had no way home. Then it missed `branch -D`, so deleting two
        merged branches meant creating a throwaway worktree to delete them
        from -- ceremony standing in for a decision already made.

        None of these authors anything in the working tree, so none is refused.
        They were then all asked about, on the belief that Claude's prompt
        carries "don't ask again". It does not -- a hook's `ask` offers yes or
        no, every time -- so cleaning up a merged branch asked on the last step
        of every task, forever. The asking tier is now the same one a worktree
        uses, and ordinary reference work is approved outright.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)

            def decision(command: str) -> str:
                code, out = _decide(
                    {
                        "tool_name": "Bash",
                        "cwd": str(project),
                        "session_id": "no-evidence",
                        "tool_input": {"command": command},
                    }
                )
                self.assertEqual(0, code)
                if not out:
                    return "silent"
                return json.loads(out)["hookSpecificOutput"]["permissionDecision"]

            for command in (
                "git branch -D merged-topic",
                "git branch -d merged-topic",
                "git branch newtopic",
                "git push origin --delete topic",
            ):
                with self.subTest(command=command, tier="routine"):
                    self.assertEqual("allow", decision(command), command)

            for command in (
                "git branch -D main",
                "git push origin --delete main",
                "git push --force origin main",
                "git tag -d v1.0.0",
                "git remote remove origin",
                "git worktree remove --force ../old",
                "git update-ref -d refs/heads/x",
                "git reflog expire --all",
                "git gc --prune=now",
                "git stash drop",
            ):
                with self.subTest(command=command, tier="native deletion or forced push"):
                    # Deleting a protected branch on the remote is the one
                    # deletion still asked about (QA, 2026-10-02).
                    expected = ("ask" if command in {"git push --force origin main", "git push origin --delete main"}
                                else "silent")
                    self.assertEqual(expected, decision(command), command)

    def test_a_push_from_the_protected_checkout_needs_a_finished_run_or_the_user(self) -> None:
        """It was approved outright as reference maintenance, skipping even the native prompt."""

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)

            def decision(command: str) -> str:
                code, out = _decide({"tool_name": "Bash", "cwd": str(project),
                                     "session_id": "no-evidence", "tool_input": {"command": command}})
                self.assertEqual(0, code)
                return json.loads(out)["hookSpecificOutput"].get("permissionDecision", "note") if out else "silent"

            for command in ("git push", "git push origin main", "git push -u origin topic",
                            "git push origin HEAD:main", "git push --tags", f"git -C {project} push origin main"):
                with self.subTest(command=command):
                    self.assertEqual("ask", decision(command))
            with patch.object(gate, "publishes_finished_work", return_value=True):
                self.assertEqual("allow", decision("git push origin main"))
            # Local maintenance and topic cleanup keep their approval.
            for command in ("git branch newtopic", "git push origin --delete topic"):
                with self.subTest(command=command):
                    self.assertEqual("allow", decision(command))

    def test_deletion_defers_without_granting_permission(self) -> None:
        """An explicit deletion request must not face a second Moru ask."""
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            for command in (
                "git branch -D main",
                "git tag --delete v1.0",
                "git worktree remove --force ../old",
                "git clean -xfd",
                "rm -rf ./old-output",
            ):
                with self.subTest(command=command):
                    code, out = _decide({
                        "tool_name": "Bash", "cwd": str(project),
                        "session_id": "deletion-regression",
                        "tool_input": {"command": command},
                    })
                    self.assertEqual((0, ""), (code, out))
            # The exception: a protected branch removed from the remote.
            for command in ("git push origin :main", "git push origin --delete refs/heads/main", "git push -d origin develop"):
                with self.subTest(command=command):
                    code, out = _decide({
                        "tool_name": "Bash", "cwd": str(project),
                        "session_id": "deletion-regression",
                        "tool_input": {"command": command},
                    })
                    self.assertEqual("ask", json.loads(out)["hookSpecificOutput"]["permissionDecision"])

    def test_the_worktree_cycle_does_not_stop_to_ask(self) -> None:
        """Branch a worktree, work, remove it -- the loop this gate encourages.

        Git refuses to remove a worktree holding modified or untracked files,
        so the plain removal cannot lose work. Asking about it put a prompt on
        the step that closes every task, on top of a check git already makes.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)

            for command in (
                "git worktree add --detach /tmp/w main",
                "git worktree remove /tmp/w",
                "git worktree prune",
                "git worktree list",
            ):
                with self.subTest(command=command):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(project),
                            "session_id": "no-evidence",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code)
                    self.assertEqual("", out, command)

    def test_a_subcommand_nobody_read_still_asks(self) -> None:
        """Approving by default handed the unknown an outright approval.

        The protected checkout was written as "refuse authoring, approve the
        rest", and the rest turned out to include subcommands that rewrite this
        working tree: `sparse-checkout` removes files from it, `checkout-index`
        and `read-tree` overwrite them, `bisect` checks out other commits,
        `symbolic-ref` moves HEAD without moving the index, `replace` changes
        what a commit resolves to for the whole repository. None is authoring,
        so none was refused; none was named, so all were approved -- and an
        approval bypasses Claude's permission flow entirely.

        Everywhere else in this gate the unknown case asks. The approval list
        is positive for the same reason.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)

            def decision(command: str) -> str:
                code, out = _decide(
                    {
                        "tool_name": "Bash",
                        "cwd": str(project),
                        "session_id": "no-evidence",
                        "tool_input": {"command": command},
                    }
                )
                self.assertEqual(0, code)
                if not out:
                    return "silent"
                return json.loads(out)["hookSpecificOutput"]["permissionDecision"]

            for command in (
                "git sparse-checkout set src",
                "git sparse-checkout disable",
                "git checkout-index -a -f",
                "git read-tree -u HEAD",
                "git bisect start",
                "git bisect reset",
                "git submodule update --force",
                "git symbolic-ref HEAD refs/heads/other",
                "git replace HEAD abc123",
                "git notes add -m x",
                "git archive -o x.tar HEAD",
                "git worktree add --force ../w main",
                "git brand-new-verb thing",
            ):
                with self.subTest(command=command):
                    self.assertEqual("ask", decision(command), command)

            # And the routine list still is routine.
            for command in (
                "git branch -D topic",
                "git tag v2",
                "git remote add up git@e:x.git",
                "git switch main",
                "git gc",
                "git config user.email a@b.c",
            ):
                with self.subTest(command=command):
                    self.assertEqual("allow", decision(command), command)

    def test_authoring_there_is_what_stays_refused(self) -> None:
        """Authoring with Git here is refused; its remedy is deterministic.

        Writing new content into the protected working tree through Git is the
        one thing the policy is for, and the remedy is to do it in a worktree,
        which is what `deny` is for. Other programs are asked about instead --
        a session standing here has nowhere else to run them -- and a command
        line the gate cannot read as one thing stays refused.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)

            for command in (
                "git commit -m x",
                "git add -A",
                "git cherry-pick abc123",
                "git revert abc123",
                "git rebase main",
                "git apply patch.diff",
                "git am patch",
                "git mv a b",
                "git rm old.py",
                # A compound line cannot be read as one command, so the
                # operator is asked instead.
                "git branch -D x && rm -rf build",
                "npm install && rm -rf build",
            ):
                with self.subTest(command=command):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(project),
                            "session_id": "no-evidence",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code)
                    self.assertEqual(
                        "defer" if "&&" in command else STOP_DECISION,
                        _decision_of(out),
                        command,
                    )

    def test_shipping_from_the_protected_checkout_is_not_a_dead_end(self) -> None:
        """`gh` writes nothing into this working tree.

        Opening or merging a pull request talks to GitHub. Refusing it outright
        left the protected checkout unable to ship at all, with no prompt to
        answer. It is not this gate's business either way, so it gets the same
        answer here as inside a worktree: nothing, and Claude's own permission
        flow decides.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)

            for command in ("gh pr create --fill", "gh pr merge 75 --squash",
                            "gh release create v1"):
                with self.subTest(command=command):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(project),
                            "session_id": "no-evidence",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code)
                    self.assertEqual("", out, command)

    def test_reading_from_github_needs_no_decision_at_all(self) -> None:
        # Classified read-only, so it is allowed before the protected-checkout
        # question is ever reached.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)

            for command in ("gh pr view 75", "gh run list", "gh pr checks"):
                with self.subTest(command=command):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(project),
                            "session_id": "no-evidence",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code)
                    self.assertEqual("", out, command)

    def test_an_unreadable_git_option_asks_rather_than_passing(self) -> None:
        # The same fail-closed reading the hazard check uses: an option that
        # hides which subcommand runs is the dangerous case.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "no-evidence",
                    "tool_input": {"command": "git --unknown-global branch -D main"},
                }
            )
            self.assertEqual(0, code)
            self.assertEqual(
                "ask", json.loads(out)["hookSpecificOutput"]["permissionDecision"]
            )

    def test_finished_work_can_reach_the_protected_checkout(self) -> None:
        """A worktree you cannot land is a one-way street.

        The policy asks that new work be authored in a linked worktree and the
        original left alone. That is a workflow only if the original can still
        take the result, and it could not: `merge`, `pull`, `checkout` and
        `switch` were refused there along with everything else, so work had no
        way home and the only exit was turning the gate off -- the outcome the
        policy exists to prevent. It also locked the gate's own repair: main
        could not be updated without passing the very check the update fixes.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)  # the protected main checkout

            def decision(command: str) -> str:
                code, out = _decide(
                    {
                        "tool_name": "Bash",
                        "cwd": str(project),
                        "session_id": "no-evidence",
                        "tool_input": {"command": command},
                    }
                )
                self.assertEqual(0, code)
                if not out:
                    return "silent"
                return json.loads(out)["hookSpecificOutput"]["permissionDecision"]

            # A fast-forward moves a pointer onto commits already present. It
            # can neither create nor lose anything, so it needs no question.
            for command in ("git merge --ff-only topic", "git pull --ff-only"):
                with self.subTest(command=command):
                    self.assertEqual("allow", decision(command))

            # `switch` joins them: git refuses to change branches over
            # uncommitted changes, so it cannot lose any, and it is how you
            # move around a checkout at all.
            with self.subTest(command="git switch main"):
                self.assertEqual("allow", decision("git switch main"))

            # Unstaging joins them from the other direction. It changes what is
            # staged and nothing else -- the files keep their contents, no ref
            # moves -- so there is no work for the question to be about, and a
            # single stray index entry is the smallest thing there is to tidy.
            for command in (
                "git reset -- .claude/worktrees/gone",
                "git reset -q -- src/app.py",
                "git reset HEAD -- src/app.py",
                "git restore --staged src/app.py",
            ):
                with self.subTest(command=command):
                    self.assertEqual("allow", decision(command))

            # Merge authorization belongs to the native permission layer;
            # a hook ask would prompt again even after an explicit request.
            for command in (
                "git merge topic",
                "git merge --no-ff topic",
                "git merge --squash topic",
                "git merge --continue",
            ):
                with self.subTest(command=command):
                    self.assertEqual("silent", decision(command))

            # The rest write a commit or discard uncommitted work here, which
            # is a decision even though it authors nothing new.
            for command in (
                "git merge --abort",
                "git merge --quit",
                "git pull",
                "git checkout main",
                "git checkout -- .claude/settings.json",
                "git restore src/app.py",
                "git stash",
                "git reset --hard origin/main",
            ):
                with self.subTest(command=command):
                    self.assertEqual("ask", decision(command))

            # A reset that names no pathspec is not an unstage: it moves HEAD.
            # Nor is one that keeps `--hard`, or a restore that also writes the
            # working tree. `-S` is `--staged`, but this gate does not read the
            # short spelling, and an option it cannot read must not be the one
            # that opens the allowance.
            for command in (
                "git reset origin/main",
                "git reset --hard -- src/app.py",
                "git restore --staged --worktree src/app.py",
                "git restore -S src/app.py",
            ):
                with self.subTest(command=command):
                    self.assertEqual("ask", decision(command))

            # Authoring with Git is still refused outright. Two entries left
            # this list as the tiers were drawn: `push --force` writes nothing
            # into the working tree, so it is a decision about shared refs, and
            # a program that is not Git is asked about because a session
            # standing here has nowhere else to run it.
            for command in ("git commit -m x", "git cherry-pick abc123"):
                with self.subTest(command=command):
                    self.assertEqual(STOP_DECISION, decision(command))
            with self.subTest(command="git push --force origin main"):
                self.assertEqual("ask", decision("git push --force origin main"))
            # A program that is not Git is left to Claude's permission rules,
            # which already hold the operator's standing answers.
            for command in ("rm -rf build", "python3 build.py"):
                with self.subTest(command=command):
                    self.assertEqual("silent", decision(command))

    def test_landing_needs_a_simple_command_line(self) -> None:
        # The allowance reads one command. A compound line can carry anything
        # after the part that was read.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide(
                {
                    "tool_name": "Edit",
                    "cwd": str(project),
                    "session_id": "no-evidence",
                    "tool_input": {"command": "git merge --ff-only topic && rm -rf /"},
                }
            )
            self.assertEqual(0, code)
            self.assertEqual(
                STOP_DECISION,
                json.loads(out)["hookSpecificOutput"]["permissionDecision"],
            )

    def test_a_file_outside_every_project_is_not_the_gate_s_business(self) -> None:
        """Standing near a protected checkout is not being in one.

        A named target that belonged to no project fell through to the working
        directory, so with the shell in a protected checkout, writing a scratch
        note under `/tmp` was refused for being *near* that repository. Once a
        session's last worktree is removed the shell returns there, and the
        session could then write nowhere at all -- including the scratch files
        it needs to diagnose the refusal.

        An Edit or Write names exactly the one path it changes, so when that
        path is outside every governed project there is nothing here to protect.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)  # the protected checkout
            outside = Path(tmp) / "elsewhere"
            outside.mkdir()

            for tool in ("Edit", "Write"):
                with self.subTest(tool=tool):
                    code, out = _decide(
                        {
                            "tool_name": tool,
                            "cwd": str(project),  # the shell stands in it
                            "session_id": "no-evidence",
                            "tool_input": {"file_path": str(outside / "note.txt")},
                        }
                    )
                    self.assertEqual(0, code)
                    self.assertEqual("", out)

    def test_a_named_target_inside_the_checkout_is_still_refused(self) -> None:
        # The target answers for itself in both directions: naming a file in
        # the protected checkout is refused even from a compliant worktree.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            worktree = _opt_in_project(Path(tmp) / "wt")
            _require_linked_worktree(worktree, linked=True)

            code, out = _decide(
                {
                    "tool_name": "Edit",
                    "cwd": str(worktree),
                    "session_id": "no-evidence",
                    "tool_input": {"file_path": str(project / "AGENTS.md")},
                }
            )

            self.assertEqual(0, code)
            self.assertEqual(
                STOP_DECISION,
                json.loads(out)["hookSpecificOutput"]["permissionDecision"],
            )

    def test_the_refusal_names_the_path_it_found(self) -> None:
        """An edit's target, said back, so the reader is not left guessing."""

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            worktree = _opt_in_project(Path(tmp) / "wt")
            _require_linked_worktree(worktree, linked=True)
            target = project / "AGENTS.md"

            code, out = _decide(
                {
                    "tool_name": "Edit",
                    "cwd": str(worktree),
                    "session_id": "no-evidence",
                    "tool_input": {"file_path": str(target)},
                }
            )

            self.assertEqual(0, code)
            reason = json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]
            self.assertIn(str(target), reason)

    def test_the_refusal_names_a_path_found_inside_a_larger_token(self) -> None:
        """The case that misleads: the path is in an expression, not an operand.

        `sed -i 's|<protected>/x|y|' <scratch file>` writes to the scratch file
        and names the checkout only inside the substitution -- which is read as
        a target anyway, because `sh -c 'touch <protected>/x'` hides one the same
        way. The verdict is deliberate; without the path in the sentence the
        reader blames the operand instead, which is how the same denial was
        misdiagnosed three times in one session.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            worktree = _opt_in_project(Path(tmp) / "wt")
            _require_linked_worktree(worktree, linked=True)
            scratch = Path(tmp) / "outside.txt"

            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(worktree),
                    "session_id": "no-evidence",
                    "tool_input": {
                        "command": f"sed -i.bak 's|{project}/docs|X|' {scratch}"
                    },
                }
            )

            self.assertEqual(0, code)
            reason = json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]
            self.assertEqual(
                STOP_DECISION,
                json.loads(out)["hookSpecificOutput"]["permissionDecision"],
            )
            self.assertIn(f"{project}/docs", reason)
            self.assertNotIn(str(scratch), reason)

    def test_the_refusal_never_reports_the_command_word_as_the_path(self) -> None:
        """`python3 x.py <checkout>` names the checkout, not `<checkout>/python3`.

        A bare word is read as a possible relative target, which is right for
        finding roots -- `sed x note` may create `note`. But the word in slot
        zero is the program being run, and reporting it sent the reader looking
        for a file that does not exist.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            worktree = _opt_in_project(Path(tmp) / "wt")
            _require_linked_worktree(worktree, linked=True)

            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(worktree),
                    "session_id": "no-evidence",
                    "tool_input": {
                        "command": f"python3 {Path(tmp) / 'run.py'} {project}"
                    },
                }
            )

            self.assertEqual(0, code)
            reason = json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]
            self.assertEqual(
                STOP_DECISION,
                json.loads(out)["hookSpecificOutput"]["permissionDecision"],
            )
            self.assertIn(f"`{project}`", reason)
            self.assertNotIn("python3`", reason)

    def test_a_tool_that_names_no_path_still_answers_to_the_cwd(self) -> None:
        # The cwd fallback is what covers Bash, whose effects are not bounded by
        # its arguments, and it still resolves the checkout. What this gate does
        # with a non-Git command there is step aside: a hook's `ask` overrides
        # the permission rules, so answering here would re-ask about commands
        # the operator has already allowed.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)

            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "no-evidence",
                    "tool_input": {"command": "npm install"},
                }
            )

            self.assertEqual(0, code)
            self.assertEqual("", out)

    def test_running_a_command_here_is_a_question_not_a_wall(self) -> None:
        """A refusal with no remedy is what makes people switch a gate off.

        Refusing every non-Git command read as "authoring", and for a build or
        a test that is fair -- the remedy is deterministic, do it in a worktree.
        The same wall stood in front of commands with no such remedy: `vibeguard
        update` writes per-checkout state a worktree run cannot refresh here, so
        there was no route at all, only a hand-run command.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)

            for command in (
                "python3 scripts/agent-os-status.py",
                "vibeguard update .",
                "vibeguard audit . --fix",
                "npm install",
                "rm -rf build",
                "sed -i '' s/a/b/ AGENTS.md",
            ):
                with self.subTest(command=command):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(project),
                            "session_id": "no-evidence",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code)
                    self.assertEqual("", out, command)

    def test_raw_builds_and_suites_require_separate_approval_before_deferral(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            for command in ("python3 -m pytest tests -q", "npm test", "make build",
                            "npm run build | tail -4", "npm run build $(ls tests)"):
                with self.subTest(command=command):
                    code, out = _decide({
                        "tool_name": "Bash", "cwd": str(project), "session_id": "no-evidence",
                        "tool_input": {"command": command},
                    })
                    self.assertEqual(0, code)
                    self.assertEqual("deny", _decision_of(out))
                    retry = shlex.split(_reason(out).split("\n", 1)[1])
                    self.assertEqual("python3", retry[0])
                    self.assertEqual("agent_shell_run.py", Path(retry[1]).name)
                    self.assertEqual(["start", "--name", "check", "--"], retry[2:6])
                    self.assertEqual(["-c", command], retry[-2:])

    def test_a_command_the_gate_cannot_read_defers_to_the_runtime(self) -> None:
        """What the gate cannot read is its own limit, not a proven violation.

        A hard deny there leaves nothing to do and a hook `ask` overrides the
        operator's allow rules, so Claude defers to its own permission flow
        and the agent is told why; Codex keeps the deny because it turns `ask`
        into a silent allow.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)

            for command in (
                "eval $(echo rm -rf build)",
                "npm install && rm -rf build",
                "python3 build.py; rm -rf /",
            ):
                with self.subTest(command=command):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(project),
                            "session_id": "no-evidence",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code)
                    self.assertEqual("defer", _decision_of(out), command)
                    self.assertIn("Moru policy note", _reason(out), command)

    def test_reaching_into_the_protected_checkout_keeps_its_refusal(self) -> None:
        """Standing in it and reaching into it are different acts.

        A session with a worktree that names the protected checkout has another
        place to work, and the remedy is to work there -- which is what `deny`
        is for. Opening the first case must not open this one.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            worktree = _opt_in_project(Path(tmp) / "wt")
            _require_linked_worktree(worktree, linked=True)

            for command in (
                f"touch {project}/should-not-write",
                f"sed -i '' s/a/b/ {project}/AGENTS.md",
            ):
                with self.subTest(command=command):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(worktree),
                            "session_id": "no-evidence",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code)
                    self.assertEqual(
                        STOP_DECISION,
                        json.loads(out)["hookSpecificOutput"]["permissionDecision"],
                        command,
                    )

    def test_editing_the_protected_checkout_is_untouched_by_this(self) -> None:
        # The allowance is for Git integration only; file edits stay refused.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide(
                {
                    "tool_name": "Edit",
                    "cwd": str(project),
                    "session_id": "no-evidence",
                    "tool_input": {"file_path": str(project / "AGENTS.md")},
                }
            )
            self.assertEqual(0, code)
            self.assertEqual(
                STOP_DECISION,
                json.loads(out)["hookSpecificOutput"]["permissionDecision"],
            )

    def test_a_hazard_aimed_out_of_the_worktree_is_still_asked_about(self) -> None:
        """`-C <elsewhere>` moved the target out of every governed root.

        The command then met the "not a Moru project, never block ordinary
        editing" rule and passed in silence, while the same deletion spelled
        `--git-dir=<elsewhere>/.git` was asked about -- one act decided two ways
        by which flag named the repository. Destroying another repository is not
        ordinary editing.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)
            elsewhere = Path(tmp) / "unrelated"
            elsewhere.mkdir()
            for command in (
                f"git -C {elsewhere} branch -D main",
                f"git -C {elsewhere} push --force origin main",
                f"git --git-dir={elsewhere}/.git branch -D main",
            ):
                with self.subTest(command=command):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(project),
                            "session_id": "no-evidence",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code)
                    self.assertEqual(
                        "ask",
                        json.loads(out)["hookSpecificOutput"]["permissionDecision"],
                        command,
                    )

    def test_ordinary_work_aimed_elsewhere_stays_out_of_the_way(self) -> None:
        # Only hazards. Reaching another directory is not itself suspicious,
        # and a gate that questioned every outward command would be back to
        # asking about everything.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)
            elsewhere = Path(tmp) / "unrelated"
            elsewhere.mkdir()
            for command in (
                f"git -C {elsewhere} commit -m x",
                f"git -C {elsewhere} status",
                f"cp {elsewhere}/a .",
            ):
                with self.subTest(command=command):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(project),
                            "session_id": "no-evidence",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code)
                    self.assertNotIn('"ask"', out)
                    self.assertNotIn('"deny"', out)

    def test_a_session_outside_any_project_is_not_gated_at_all(self) -> None:
        # The outward-hazard check keys on the session's own root, so a session
        # that is not in a governed project keeps the gate out of its way.
        with tempfile.TemporaryDirectory() as tmp:
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": tmp,
                    "session_id": "s",
                    "tool_input": {"command": "git push --force origin main"},
                }
            )
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_a_bootstrap_git_command_is_read_before_it_is_approved(self) -> None:
        """Nothing bootstrap is destructive today; the ordering is the point.

        `fetch` and `worktree add` are the whole bootstrap set, so this changes
        no verdict now. Approving first and checking second means the day one
        more subcommand joins that set, it is approved without being read.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)

            with patch.object(gate, "shared_repository_hazard", return_value="eats refs"):
                code, out = _decide(
                    {
                        "tool_name": "Bash",
                        "cwd": str(project),
                        "session_id": "no-evidence",
                        "tool_input": {"command": "git fetch origin"},
                    }
                )

            # It falls through to Claude's normal permission flow instead of
            # carrying an explicit approval past it. Deferring is fine; it is
            # the bypass that must not be handed to an unread command.
            self.assertEqual(0, code)
            self.assertNotIn('"allow"', out)

    def test_the_main_checkout_is_still_refused_by_the_worktree_gate(self) -> None:
        # Waiving evidence inside a worktree must not waive the policy itself.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide(
                {
                    "tool_name": "Edit",
                    "cwd": str(project),
                    "session_id": "no-evidence",
                    "tool_input": {"file_path": str(project / "AGENTS.md")},
                }
            )

        self.assertEqual(0, code)
        self.assertIn("worktree gate", _reason(out))

    def test_the_main_checkout_remains_readable(self) -> None:
        """Isolation protects mutations; it must not hide source context."""

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide(
                {
                    "tool_name": "Read",
                    "cwd": str(project),
                    "session_id": "no-evidence",
                    "tool_input": {"file_path": str(project / "AGENTS.md")},
                }
            )

        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_without_a_policy_a_checkout_still_needs_evidence(self) -> None:
        """The waiver is earned by the policy, not granted by its absence.

        A repository that declares no worktree policy has proved no isolation,
        so nothing here loosens it.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            code, out = _decide(
                {
                    "tool_name": "Edit",
                    "cwd": str(project),
                    "session_id": "no-evidence",
                    "tool_input": {"file_path": str(project / "AGENTS.md")},
                }
            )

        self.assertEqual(0, code)
        self.assertEqual(STOP_DECISION, json.loads(out)["hookSpecificOutput"]["permissionDecision"])
        self.assertIn("workflow start hook", _reason(out))

    def test_read_only_bash_in_required_main_checkout_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            for command in (
                "git status -sb",
                "git branch --contains HEAD",
                "git branch --list 'topic-*'",
                "git config --global --get user.email",
            ):
                with self.subTest(command=command):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(project),
                            "session_id": "s",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code)
                    self.assertEqual("", out)

    def test_print_only_sed_is_allowed_in_required_main_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "sed-read",
                    "tool_input": {"command": "sed -n '1,420p' AGENTS.md"},
                }
            )
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_sed_write_program_is_denied_in_required_main_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "sed-write",
                    "tool_input": {"command": "sed -n '1w output.txt' AGENTS.md"},
                }
            )
        # The `w` program writes, so this is not the read `sed -n` looks like.
        # It reaches the operator rather than being refused, and what matters
        # here is that it is not mistaken for inspection and waved through.
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_vibeguard_audit_is_allowed_but_fix_is_denied_in_main_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            read_code, read_out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "audit-read",
                    "tool_input": {"command": "vibeguard audit ."},
                }
            )
            write_code, write_out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "audit-fix",
                    "tool_input": {"command": "vibeguard audit . --fix"},
                }
            )
        # Reading stays out of the way; writing is a question. `--fix` edits
        # files in the protected checkout, so it is exactly what the operator
        # should see before it runs -- but refusing it left no route at all,
        # which is what the question replaces.
        self.assertEqual(0, read_code)
        self.assertEqual("", read_out)
        self.assertEqual(0, write_code)
        self.assertEqual("", write_out)

    def test_npx_vibeguard_audit_is_allowed_but_fix_is_denied_in_main_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            read_code, read_out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "npx-audit-read",
                    "tool_input": {
                        "command": "npx --yes @taehwandev/vibeguard@latest audit ."
                    },
                }
            )
            write_code, write_out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "npx-audit-fix",
                    "tool_input": {
                        "command": "npx --yes @taehwandev/vibeguard@latest audit . --fix"
                    },
                }
            )
        # Reading stays out of the way; writing is a question. `--fix` edits
        # files in the protected checkout, so it is exactly what the operator
        # should see before it runs -- but refusing it left no route at all,
        # which is what the question replaces.
        self.assertEqual(0, read_code)
        self.assertEqual("", read_out)
        self.assertEqual(0, write_code)
        self.assertEqual("", write_out)

    def test_worktree_bootstrap_bash_is_allowed_in_main_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "s",
                    "tool_input": {"command": "git worktree add ../task origin/develop"},
                }
            )
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_exact_runtime_launcher_start_is_denied_in_main_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "s",
                    "tool_input": {
                        "command": f"{gate.stable_launcher_path()} start --project {project}"
                    },
                }
            )
        self.assertEqual(0, code)
        self.assertIn("worktree gate", _reason(out))

    def test_explicit_main_override_can_start_the_workflow_in_main_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "s",
                    "tool_input": {
                        "command": (
                            "MORU_ALLOW_MAIN_CHECKOUT_EDIT=1 "
                            f"{gate.stable_launcher_path()} start --project {project}"
                        )
                    },
                }
            )

        self.assertEqual(0, code)
        decision = json.loads(out)["hookSpecificOutput"]
        self.assertEqual("ask", decision["permissionDecision"])

    def test_exact_runtime_launcher_start_is_allowed_in_linked_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "s",
                    "tool_input": {
                        "command": f"{gate.stable_launcher_path()} start --project {project}"
                    },
                }
            )
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_start_targeting_the_linked_worktree_is_allowed_from_main_checkout(self) -> None:
        """The denial's own remedy must be runnable from where the session sits.

        A session launched in the protected main checkout is told to select the
        linked worktree and run start there, but the session cwd stayed in the
        governed roots, so the gate denied the exact relocation it demanded.
        The start hook claims only the project it names; its worktree policy is
        judged by that target, not by every checkout the session can see.
        """

        with tempfile.TemporaryDirectory() as tmp:
            main = _opt_in_project(Path(tmp))
            _require_linked_worktree(main)
            worktree = Path(tmp) / "wt"
            (worktree / ".moru").mkdir(parents=True)
            (worktree / "AGENTS.md").write_text("uses moru-hook\n", encoding="utf-8")
            (worktree / ".git").write_text("gitdir: ../proj/.git/worktrees/wt\n", encoding="utf-8")
            policy = worktree / gate.WORKTREE_POLICY_PATH
            policy.parent.mkdir(parents=True, exist_ok=True)
            policy.write_text(
                (main / gate.WORKTREE_POLICY_PATH).read_text(encoding="utf-8"),
                encoding="utf-8",
            )

            explicit_target = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(main),
                    "session_id": "s",
                    "tool_input": {
                        "command": f"{gate.stable_launcher_path()} start --project {worktree}"
                    },
                }
            )
            cd_prefix = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(main),
                    "session_id": "s",
                    "tool_input": {
                        "command": (
                            f"cd {worktree} && {gate.stable_launcher_path()} start --project ."
                        )
                    },
                }
            )
            main_target_from_worktree = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(worktree),
                    "session_id": "s",
                    "tool_input": {
                        "command": f"{gate.stable_launcher_path()} start --project {main}"
                    },
                }
            )

        self.assertEqual((0, ""), explicit_target)
        self.assertEqual((0, ""), cd_prefix)
        self.assertIn("worktree gate", _reason(main_target_from_worktree[1]))

    def test_runtime_cancel_remains_available_in_main_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "s",
                    "tool_input": {
                        "command": f"{gate.stable_launcher_path()} cancel --project {project}"
                    },
                }
            )
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_mutating_bash_is_denied_in_required_main_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "bash-main",
                    "tool_input": {"command": "python3 mutate.py"},
                }
            )
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_local_environment_can_bridge_policy_until_the_tracked_marker_arrives(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            (project / ".git").mkdir()
            with patch.dict(
                os.environ,
                {
                    gate.REQUIRE_LINKED_WORKTREE_ENV: "1",
                    "CLAUDE_PROJECT_DIR": str(project),
                },
            ):
                code, out = _decide(
                    {
                        "tool_name": "Bash",
                        "cwd": str(project),
                        "session_id": "local-policy",
                        "tool_input": {"command": "python3 mutate.py"},
                    }
                )
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_read_command_cannot_hide_mutation_in_a_shell_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "shell-chain",
                    "tool_input": {"command": "git status && python3 mutate.py"},
                }
            )
        self.assertEqual(0, code)
        self.assertIn("worktree gate", _reason(out))

    def test_read_command_cannot_hide_mutation_after_a_newline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "newline-chain",
                    "tool_input": {"command": "git status\npython3 mutate.py"},
                }
            )
        self.assertEqual(0, code)
        self.assertIn("worktree gate", _reason(out))

    def test_fake_runtime_launcher_name_is_not_a_bootstrap_bypass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "fake-launcher",
                    "tool_input": {"command": "./moru-hook start"},
                }
            )
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_malformed_tracked_policy_still_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            (project / ".git").mkdir()
            policy = project / gate.WORKTREE_POLICY_PATH
            policy.parent.mkdir(parents=True, exist_ok=True)
            policy.write_text("{}", encoding="utf-8")
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "bad-policy",
                    "tool_input": {"command": "python3 mutate.py"},
                }
            )
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_protected_branch_is_denied_even_in_a_linked_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)
            with patch.object(worktree_gate, "current_branch", return_value="develop"):
                code, out = _decide(
                    {
                        "tool_name": "Bash",
                        "cwd": str(project),
                        "session_id": "protected-branch",
                        "tool_input": {"command": "python3 mutate.py"},
                    }
                )
        self.assertEqual(0, code)
        self.assertIn("protected branch", _reason(out))

    def test_a_linked_worktree_does_not_also_need_its_own_start(self) -> None:
        """Asserted the opposite until the policy was actually switched on.

        Separating a task into its own worktree is the isolation this gate
        exists to protect. Requiring a started run on top of it meant a
        compliant worktree still could not be written to, so the cheapest way
        to get work done was to disable the gate -- losing the protection with
        it. The worktree is the proof; the run is not asked for twice.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "bash-linked",
                    "tool_input": {"command": "python3 mutate.py"},
                }
            )

        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_main_checkout_override_requires_the_explicit_environment_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            (project / "preflight.json").write_text(
                json.dumps({"route": {"command": "task"}}), encoding="utf-8"
            )
            with (
                patch.dict(os.environ, {gate.MAIN_CHECKOUT_OVERRIDE_ENV: "1"}),
                patch.object(gate, "workflow_entry_allows", return_value=True),
                patch.object(gate, "session_evidence", return_value=project / "preflight.json"),
                patch.object(gate, "is_run_local_continuation_evidence", return_value=False),
            ):
                code, out = _decide(
                    {
                        "tool_name": "Bash",
                        "cwd": str(project),
                        "session_id": "bash-override",
                        "tool_input": {"command": "python3 mutate.py"},
                    }
                )
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_main_checkout_override_prefix_defers_to_native_permission_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "bash-prefix-override",
                    "tool_input": {
                        "command": "MORU_ALLOW_MAIN_CHECKOUT_EDIT=1 python3 mutate.py"
                    },
                }
            )

        self.assertEqual(0, code)
        decision = json.loads(out)["hookSpecificOutput"]
        self.assertEqual("ask", decision["permissionDecision"])

    def test_main_checkout_override_prefix_requires_the_exact_value_and_position(self) -> None:
        self.assertFalse(
            gate._requests_main_checkout_override(
                ["MORU_ALLOW_MAIN_CHECKOUT_EDIT=0", "python3", "mutate.py"]
            )
        )
        self.assertFalse(
            gate._requests_main_checkout_override(
                ["python3", "mutate.py", "MORU_ALLOW_MAIN_CHECKOUT_EDIT=1"]
            )
        )

    def test_edit_outside_moru_project_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, out = _decide(
                {"tool_name": "Edit", "cwd": tmp, "session_id": "s"}
            )
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_edit_without_preflight_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            code, out = _decide(
                {"tool_name": "Edit", "cwd": str(project), "session_id": "s"}
            )
        self.assertEqual(0, code)
        decision = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(STOP_DECISION, decision["permissionDecision"])
        self.assertIn("start hook", decision["permissionDecisionReason"])
        self.assertNotIn("Approve to proceed", decision["permissionDecisionReason"])
        self.assertNotIn("MORU_CLAUDE_GATE=0", decision["permissionDecisionReason"])
        # An edit is what this reader did, so it is what the message names.
        # Asserted as the whole sentence: a fragment check passed while the
        # sentence around it read "this project in this project".
        self.assertIn(
            "run the workflow start hook before editing files in this project.",
            decision["permissionDecisionReason"],
        )
        self.assertIn("retry the edit", decision["permissionDecisionReason"])

    def test_a_stopped_command_is_not_described_as_a_file_edit(self) -> None:
        """The gate covered edits when this message was written.

        It has covered commands since, and kept telling whoever ran
        `git commit` to run start "before editing files" and then "retry the
        edit" -- naming a file they had not touched.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "tool_input": {"command": "git commit -m x"},
                    "cwd": str(project),
                    "session_id": "s",
                }
            )

        self.assertEqual(0, code)
        reason = _reason(out)
        # The whole sentence, not the phrase inside it. Asserting only
        # "running a command that changes this project" passed while the
        # sentence read "... changes this project in this project."
        self.assertIn(
            "run the workflow start hook before running a command "
            "not verified read-only for this project.",
            reason,
        )
        self.assertIn("retry the command", reason)
        self.assertNotIn("editing files", reason)
        self.assertNotIn("retry the edit", reason)
        self.assertNotIn("this project in this project", reason)
        self.assertIn("not proof of a write", reason)

    def test_start_then_edit_is_allowed_and_stays_allowed(self) -> None:
        # Regression: an ordering-based gate denied this, the *correct*, flow
        # outright -- evidence written before the first edit attempt can never
        # be newer than it, so a compliant session was permanently blocked.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project, "s5")
            target = project / "note.md"
            payload = {
                "tool_name": "Write",
                "cwd": str(project),
                "session_id": "s5",
                "tool_input": {"file_path": str(target)},
            }

            evidence = resolve_runtime_evidence(project, {"runtime": "claude", "session_id": "s5"})
            packet = evidence.with_name("continuation.json")
            for attempt in range(3):
                payload["tool_use_id"] = f"toolu_write_{attempt}"
                code, out = _decide(payload)
                self.assertEqual((0, ""), (code, out), attempt)
                target.write_text(f"attempt {attempt}\n", encoding="utf-8")
                post = {**payload, "hook_event_name": "PostToolUse"}
                gate.ClaudeContinuationAdapter.post_mutation({**post, "tool_use_id": "unrelated"})
                self.assertIsNotNone(json.loads(packet.read_text())["checkpoint"]["mutation_pending"])
                self.assertIsNone(gate.ClaudeContinuationAdapter.post_mutation(post))
                self.assertIsNone(json.loads(packet.read_text())["checkpoint"]["mutation_pending"])

    def test_project_local_custom_preflight_allows_its_exact_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_custom_preflight(project, "custom-session")

            with patch.object(
                gate.ClaudeContinuationAdapter,
                "pre_mutation",
                side_effect=AssertionError("custom evidence has no continuation packet"),
            ):
                code, out = _decide(
                    {
                        "tool_name": "Write",
                        "cwd": str(project),
                        "session_id": "custom-session",
                        "tool_input": {"file_path": str(project / "note.md")},
                    }
                )

            self.assertEqual(0, code)
            self.assertEqual("", out)

    def test_nested_project_local_preflight_allows_its_exact_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_custom_preflight(
                project,
                "nested-session",
                "custom/preflight-hotfix.json",
            )

            with patch.object(
                gate.ClaudeContinuationAdapter,
                "pre_mutation",
                side_effect=AssertionError(
                    "nested custom evidence has no continuation packet"
                ),
            ):
                code, out = _decide(
                    {
                        "tool_name": "Write",
                        "cwd": str(project),
                        "session_id": "nested-session",
                        "tool_input": {"file_path": str(project / "note.md")},
                    }
                )

            self.assertEqual(0, code)
            self.assertEqual("", out)

    def test_parent_and_isolated_worker_same_session_each_open_their_gate(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            session_id = "shared-session"
            parent = _write_custom_preflight(
                project,
                session_id,
                "custom/preflight-parent.json",
            )
            worker = _write_custom_preflight(
                project,
                session_id,
                "workers/0123456789abcdef/preflight.json",
            )
            payload = {
                "tool_name": "Write",
                "cwd": str(project),
                "session_id": session_id,
                "tool_input": {"file_path": str(project / "note.md")},
            }

            with patch.dict(os.environ, _isolated_env(), clear=True):
                self.assertEqual(
                    parent.resolve(),
                    gate.session_evidence(project, session_id),
                )
                code, out = _decide(payload)
                self.assertEqual((0, ""), (code, out))
            with patch.dict(
                os.environ,
                _isolated_env(MORU_WORKER_EVIDENCE=str(worker)),
                clear=True,
            ):
                self.assertEqual(
                    worker.resolve(),
                    gate.session_evidence(project, session_id),
                )
                code, out = _decide(payload)
                self.assertEqual((0, ""), (code, out))

    def test_invalid_worker_hint_denies_without_reusing_parent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            session_id = "shared-session"
            _write_custom_preflight(project, session_id)
            invalid = (
                project / ".moru" / "workers" / "too" / "deep" / "preflight.json"
            )

            with patch.dict(
                os.environ,
                _isolated_env(MORU_WORKER_EVIDENCE=str(invalid)),
                clear=True,
            ):
                code, out = _decide(
                    {
                        "tool_name": "Write",
                        "cwd": str(project),
                        "session_id": session_id,
                        "tool_input": {"file_path": str(project / "note.md")},
                    }
                )

            self.assertEqual(0, code)
            self.assertEqual(
                STOP_DECISION,
                json.loads(out)["hookSpecificOutput"]["permissionDecision"],
            )

    def test_claim_disappearing_before_mutation_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            evidence = _write_custom_preflight(project, "custom-session")

            with patch.object(
                gate,
                "session_evidence",
                side_effect=(evidence, None, None),
            ):
                code, out = _decide(
                    {
                        "tool_name": "Write",
                        "cwd": str(project),
                        "session_id": "custom-session",
                        "tool_input": {"file_path": str(project / "note.md")},
                    }
                )

            self.assertEqual(0, code)
            self.assertEqual(
                STOP_DECISION,
                json.loads(out)["hookSpecificOutput"]["permissionDecision"],
            )

    def test_preflight_from_another_session_does_not_open_the_gate(self) -> None:
        # Regression: preflight.json is shared across runtimes and outlives a
        # session, so freshness alone used to unlock an unrelated session.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project, "other-session")

            code, out = _decide(
                {"tool_name": "Write", "cwd": str(project), "session_id": "sX"}
            )

            self.assertEqual(0, code)
            self.assertEqual(STOP_DECISION, json.loads(out)["hookSpecificOutput"]["permissionDecision"])

    def test_preflight_without_a_recorded_session_is_denied(self) -> None:
        # Evidence from a runtime that records no session (or a pre-upgrade
        # file) proves nothing about the session now asking to edit.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project)

            code, out = _decide(
                {"tool_name": "Write", "cwd": str(project), "session_id": "sX"}
            )

            self.assertEqual(0, code)
            self.assertEqual(STOP_DECISION, json.loads(out)["hookSpecificOutput"]["permissionDecision"])

    def test_own_session_evidence_still_expires_without_asking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project, "s7")
            _age_preflight(project, gate.max_age_seconds() + 60, "s7")

            code, out = _decide(
                {"tool_name": "Write", "cwd": str(project), "session_id": "s7"}
            )

            self.assertEqual(0, code)
            self.assertEqual(
                STOP_DECISION,
                json.loads(out)["hookSpecificOutput"]["permissionDecision"],
            )

    def test_payload_without_a_session_id_is_denied(self) -> None:
        # Falling back to freshness here would reopen the original bypass for
        # any payload that omits the session.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project, "s1")

            code, out = _decide({"tool_name": "Write", "cwd": str(project), "session_id": ""})

            self.assertEqual(0, code)
            self.assertEqual(STOP_DECISION, json.loads(out)["hookSpecificOutput"]["permissionDecision"])

    def test_env_kill_switch_disables_the_gate(self) -> None:
        # Escape hatch for a Claude Code older than the release that put
        # CLAUDE_CODE_SESSION_ID in the Bash subprocess environment.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))

            with patch.dict("os.environ", {"MORU_CLAUDE_GATE": "0"}):
                code, out = _decide(
                    {"tool_name": "Write", "cwd": str(project), "session_id": "s1"}
                )

            self.assertEqual(0, code)
            self.assertEqual("", out)

    def test_edit_is_gated_by_the_project_that_owns_the_file(self) -> None:
        # Regression: the gate resolved the project from cwd, so a session
        # sitting in one project could edit another project's files on the first
        # project's start. Observed live on a writing workspace.
        with tempfile.TemporaryDirectory() as tmp:
            here = _opt_in_project(Path(tmp) / "here")
            there = _opt_in_project(Path(tmp) / "there")
            _write_preflight(here, "s1")  # start ran here, not there

            code, out = _decide({
                "tool_name": "Write",
                "cwd": str(here),
                "session_id": "s1",
                "tool_input": {"file_path": str(there / "draft.md")},
            })

            self.assertEqual(0, code)
            self.assertEqual(STOP_DECISION, json.loads(out)["hookSpecificOutput"]["permissionDecision"])

    def test_denied_gate_never_fabricates_a_continuation_packet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))

            _decide({"tool_name": "Write", "cwd": str(project), "session_id": "sX"})

            self.assertEqual(
                [], list((project / ".moru").glob("runs/*/continuation.json"))
            )

    def test_deny_reason_names_the_actual_cause(self) -> None:
        # Each cause has a different fix. Reporting "no fresh evidence" for a
        # preflight that is present and fresh sends the reader hunting for a
        # missing file instead of rerunning start.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            payload = {"tool_name": "Write", "cwd": str(project), "session_id": "s1"}

            _, missing = _decide(payload)
            self.assertIn("No exact registered preflight evidence", _reason(missing))

            _write_preflight(project)
            _, unstamped = _decide(payload)
            self.assertIn("default-path evidence", _reason(unstamped))

            _write_preflight(project, "another-session")
            _, foreign = _decide(payload)
            self.assertIn("another session is not reusable", _reason(foreign))

            _write_preflight(project, "s1")
            _age_preflight(project, gate.max_age_seconds() + 60, "s1")
            _, stale = _decide(payload)
            self.assertIn("older than the freshness window", _reason(stale))

    def test_a_run_paused_by_a_turn_boundary_is_resumed_not_restarted(self) -> None:
        """Observed: after a turn ended mid-task the edit was refused and told to
        `start`, and a new start supersedes the paused run and drops its gates.
        The run was only paused, and `resume` is what continues it."""

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            payload = {"tool_name": "Write", "cwd": str(project), "session_id": "s1"}
            _write_preflight(project, "s1")
            evidence = resolve_runtime_evidence(
                project, {"runtime": "claude", "session_id": "s1"}
            )
            run_id = evidence.parent.name

            transition_run(project, evidence, "interrupted")
            _, paused = _decide(payload)
            reason = _reason(paused)

        # This fixture has no continuation packet, so the automatic resume is
        # refused; the call defers to the runtime's prompt with the refusal named.
        self.assertEqual("defer", _decision_of(paused))
        self.assertIn("resuming it automatically was refused: invalid_packet", reason)
        self.assertIn(f"run {run_id} was paused", reason)
        self.assertIn(
            f"resume --last --run-id {run_id} --project {project.resolve()}", reason
        )
        self.assertIn("would supersede the paused run", reason)
        # Unrelated work still has its way in, and the freshness note is not
        # offered for a run that is not stale.
        self.assertIn("For unrelated new work", reason)
        self.assertNotIn("freshness window", reason)

    def test_another_sessions_paused_run_is_not_offered_for_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project, "someone-else")
            other = resolve_runtime_evidence(
                project, {"runtime": "claude", "session_id": "someone-else"}
            )
            transition_run(project, other, "interrupted")

            _, denied = _decide(
                {"tool_name": "Write", "cwd": str(project), "session_id": "s1"}
            )

        reason = _reason(denied)
        self.assertNotIn("resume --last", reason)
        self.assertIn("No exact registered preflight evidence", reason)

    def test_denial_start_command_carries_the_compact_authority_arguments(self) -> None:
        """A start given only --request opens a read-only route, so the command
        the denial suggests must name the arguments a work route needs."""
        with tempfile.TemporaryDirectory() as raw:
            reason = gate.deny_reason(Path(raw), "s1", "Write")

        self.assertIn("--intent <SAFE_SLUG>", reason)
        self.assertIn('--target-summary "<BOUNDED_TARGET>"', reason)
        self.assertIn("--approved-effect local_write", reason)

    def test_own_paused_run_is_resumed_by_the_next_edit(self) -> None:
        """The same session continuing its own task is not an interruption, so
        the next turn's first edit reclaims the run instead of being refused."""

        import agent_paused_run_resume

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project, "s1")
            evidence = resolve_runtime_evidence(
                project, {"runtime": "claude", "session_id": "s1"}
            )
            transition_run(project, evidence, "interrupted")
            claimed = []

            def resume(root, paused):
                claimed.append(paused.parent.name)
                transition_run(project, evidence, "running")
                return {"result": "ready"}

            with patch.object(agent_paused_run_resume, "resume_own_paused_run", resume):
                _, out = _decide({
                    "tool_name": "Write", "cwd": str(project), "session_id": "s1",
                    "tool_input": {"file_path": str(project / "notes.md")},
                })

        self.assertEqual([evidence.parent.name], claimed)
        self.assertNotIn("was paused", out)
        self.assertNotIn("No exact registered preflight evidence", out)

    def test_deny_reason_uses_resolved_absolute_launcher_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))

            _, out = _decide(
                {"tool_name": "Edit", "cwd": str(project), "session_id": "s"}
            )

            reason = json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]
            self.assertIn(str(gate.stable_launcher_path()), reason)
            self.assertNotIn("~/.moru", reason)

    def test_malformed_stdin_fails_open(self) -> None:
        with patch_stdin("not json{{"):
            code = gate.main()
        self.assertEqual(0, code)

    def test_nested_cwd_resolves_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            nested = project / "a" / "b"
            nested.mkdir(parents=True)
            code, out = _decide(
                {"tool_name": "Edit", "cwd": str(nested), "session_id": "s"}
            )
        self.assertEqual(0, code)
        self.assertEqual(STOP_DECISION, json.loads(out)["hookSpecificOutput"]["permissionDecision"])

    def _write_new_source(self, project: Path, session: str, relative: str) -> tuple[int, str]:
        # Gate 2 (sprawl) is what these tests exercise; put the session past
        # gate 1 explicitly rather than depending on preflight timing.
        _satisfy_workflow_entry(project, session)
        payload = {
            "tool_name": "Write",
            "cwd": str(project),
            "session_id": session,
            "tool_input": {"file_path": relative},
        }
        code, output = _decide(payload)
        if not output:
            target = project / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"{relative}\n", encoding="utf-8")
            post = gate.ClaudeContinuationAdapter.post_mutation(
                {**payload, "hook_event_name": "PostToolUse"}
            )
            if post:
                raise AssertionError(post)
        return code, output

    def test_new_source_files_up_to_budget_are_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project)
            for index in range(gate.DEFAULT_NEW_FILE_BUDGET):
                code, out = self._write_new_source(project, "sp", f"src/file{index}.py")
                self.assertEqual(0, code)
                self.assertEqual("", out, f"file{index} should be allowed")

    def test_gate_budget_matches_the_review_time_limit(self) -> None:
        from agent_review_structure import REVIEW_NEW_SOURCE_FILE_PRESSURE_LIMIT

        self.assertEqual(REVIEW_NEW_SOURCE_FILE_PRESSURE_LIMIT, gate.DEFAULT_NEW_FILE_BUDGET)

    def test_new_source_file_past_budget_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project)
            for index in range(gate.DEFAULT_NEW_FILE_BUDGET):
                self._write_new_source(project, "sp", f"src/file{index}.py")
            code, out = self._write_new_source(project, "sp", "src/one_too_many.py")
        self.assertEqual(0, code)
        decision = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(STOP_DECISION, decision["permissionDecision"])
        self.assertIn("proportionality gate", decision["permissionDecisionReason"])

    def _fill_budget_then_write_one_more(self, project: Path) -> tuple[int, str]:
        _write_preflight(project)
        for index in range(gate.DEFAULT_NEW_FILE_BUDGET):
            self._write_new_source(project, "sp", f"src/file{index}.py")
        return self._write_new_source(project, "sp", "src/one_too_many.py")

    def test_unborn_git_repo_is_an_initial_build_and_is_not_budgeted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=project, check=True, capture_output=True)
            (project / ".gitignore").write_text(".moru\n", encoding="utf-8")
            code, out = self._fill_budget_then_write_one_more(project)
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_git_repo_with_a_commit_keeps_the_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=project, check=True, capture_output=True)
            (project / ".gitignore").write_text(".moru\n", encoding="utf-8")
            subprocess.run(["git", "add", "AGENTS.md", ".gitignore"], cwd=project, check=True, capture_output=True)
            subprocess.run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "init"],
                cwd=project,
                check=True,
                capture_output=True,
            )
            code, out = self._fill_budget_then_write_one_more(project)
        self.assertEqual(0, code)
        self.assertIn("proportionality gate", json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"])

    def test_non_git_directory_is_not_an_initial_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(gate.is_initial_full_build(Path(tmp)))

    def test_ack_file_unlocks_further_new_source_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project)
            for index in range(gate.DEFAULT_NEW_FILE_BUDGET):
                self._write_new_source(project, "sp", f"src/file{index}.py")
            ack = project / ".moru" / "claude-pretool-gate" / "sp.sprawl-ack"
            ack.parent.mkdir(parents=True, exist_ok=True)
            ack.write_text("each file owns a distinct platform adapter\n", encoding="utf-8")
            code, out = self._write_new_source(project, "sp", "src/one_too_many.py")
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def _write_state_file(self, project: Path, session: str, path: Path) -> tuple[int, str]:
        payload = {
            "tool_name": "Write",
            "cwd": str(project),
            "session_id": session,
            "tool_input": {"file_path": str(path), "content": "justification\n"},
        }
        return _decide(payload)

    def test_denial_instruction_to_write_ack_is_itself_allowed(self) -> None:
        # The over-budget denial tells the agent to write the ack file with
        # Write. The continuation guard must not refuse that exact path.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project)
            for index in range(gate.DEFAULT_NEW_FILE_BUDGET):
                self._write_new_source(project, "sp", f"src/file{index}.py")
            code, out = self._write_new_source(project, "sp", "src/one_too_many.py")
            self.assertIn("proportionality gate", out)
            ack = gate.sprawl_ack_file(project, "sp")
            self.assertIn(str(ack), out)
            code, out = self._write_state_file(project, "sp", ack)
            self.assertEqual(0, code)
            self.assertEqual("", out)
            ack.parent.mkdir(parents=True, exist_ok=True)
            ack.write_text("each file owns a distinct platform adapter\n", encoding="utf-8")
            code, out = self._write_new_source(project, "sp", "src/one_too_many.py")
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_ack_exemption_does_not_open_other_project_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project)
            _satisfy_workflow_entry(project, "sp")
            state = project / ".moru"
            denied = (
                gate.sprawl_ack_file(project, "other-session"),
                state / "runs" / "abc" / "evidence.json",
                state / "claude-pretool-gate" / "sp.newfiles",
                state / "claude-pretool-gate" / "x" / ".." / "other.sprawl-ack",
            )
            for path in denied:
                code, out = self._write_state_file(project, "sp", path)
                self.assertIn("project state", out, str(path))

    def test_continuation_ack_path_matches_gate_ack_path(self) -> None:
        from claude_continuation_hook import _is_own_sprawl_ack

        root = Path("/project")
        for session in ("sp", "a/b..c", "", "uuid-1_2"):
            ack = gate.sprawl_ack_file(root, session)
            self.assertTrue(_is_own_sprawl_ack(ack, root, session), session)

    def test_non_source_new_files_are_never_counted(self) -> None:
        # Doc/content sprawl (e.g. a writing workspace) must not be blocked.
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project)
            for index in range(12):
                code, out = self._write_new_source(project, "sp", f"drafts/post{index}.md")
                self.assertEqual("", out, f"markdown draft {index} must be allowed")

    def test_overwriting_existing_source_file_is_not_counted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project)
            existing = project / "src" / "existing.py"
            existing.parent.mkdir(parents=True, exist_ok=True)
            existing.write_text("value = 1\n", encoding="utf-8")
            # Fill the budget with new files, then overwrite the existing one.
            for index in range(gate.DEFAULT_NEW_FILE_BUDGET):
                self._write_new_source(project, "sp", f"src/new{index}.py")
            code, out = self._write_new_source(project, "sp", "src/existing.py")
        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_new_file_budget_can_be_disabled_with_zero(self) -> None:
        import os as _os

        previous = _os.environ.get("MORU_CLAUDE_GATE_NEW_FILE_BUDGET")
        _os.environ["MORU_CLAUDE_GATE_NEW_FILE_BUDGET"] = "0"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                project = _opt_in_project(Path(tmp))
                _write_preflight(project)
                for index in range(gate.DEFAULT_NEW_FILE_BUDGET + 5):
                    code, out = self._write_new_source(project, "sp", f"src/file{index}.py")
                    self.assertEqual("", out)
        finally:
            if previous is None:
                _os.environ.pop("MORU_CLAUDE_GATE_NEW_FILE_BUDGET", None)
            else:
                _os.environ["MORU_CLAUDE_GATE_NEW_FILE_BUDGET"] = previous


class EveryGovernedProjectNeedsItsOwnEntryTests(unittest.TestCase):
    """Sitting in one project must not authorize a write into another.

    `bash_governed_roots` returns the project a command runs in *and* every
    project a path in it writes into, and says a command is governed by all of
    them. The workflow-entry check read only the first, so a session holding
    evidence for the directory it happened to sit in could write anywhere:
    `git clone <url> <other-project>/x` was allowed from a started project and
    denied from an unstarted one, for the same intended write.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.started = _opt_in_project(base / "a")
        self.other = _opt_in_project(base / "b")
        self.session = "session-governed-roots"
        _write_preflight(self.started, self.session)

    def _verdict(self, command: str, cwd: Path) -> dict:
        _, out = _decide({
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "cwd": str(cwd),
            "session_id": self.session,
        })
        # A silent allow writes nothing at all, which is itself the verdict.
        return json.loads(out)["hookSpecificOutput"] if out.strip() else {}

    def test_a_started_project_does_not_authorize_a_write_into_another(self):
        target = self.other / "clone"
        verdict = self._verdict(
            f"git clone https://example.invalid/r.git {target}", self.started
        )

        # Deferred, not approved: the runtime's own prompt decides, and the
        # agent is told which project lacks its entry.
        self.assertNotEqual("allow", verdict.get("permissionDecision", "defer"),
                            "the write into the unstarted project was approved")
        self.assertIn(str(self.other), verdict["additionalContext"])

    def test_the_denial_says_the_project_is_not_where_the_command_runs(self):
        target = self.other / "clone"
        verdict = self._verdict(
            f"git clone https://example.invalid/r.git {target}", self.started
        )
        reason = verdict.get("permissionDecisionReason") or verdict["additionalContext"]

        # The failure this replaces: the denial named a project the reader
        # never chose, with no hint that a path in the command put it there,
        # so it read as "the environment is blocking me".
        self.assertIn("is not where the command runs", reason)
        self.assertIn("the path does", reason)

    def test_removing_a_settled_sibling_checkout_needs_no_entry_of_its_own(self):
        # Deadlock this replaces: the removed checkout was governed as a write
        # target, so it demanded its own `start`; a run started there then made
        # the removal guard refuse it. The removal guard already decides whether
        # deleting the checkout loses work, so the target is not a write project.
        # A dangling .git marker cannot prove that the sibling is integrated.
        # Use only the disposable fixture repository, never the source checkout.
        sibling = self.other.parent / "topic"
        (self.started / ".gitignore").write_text(".moru/\n")
        for args in (["init", "-q", "-b", "main"], ["add", "AGENTS.md", ".gitignore"],
                     ["-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                      "commit", "-qm", "fixture"],
                     ["worktree", "add", "-qb", "topic", str(sibling)]):
            subprocess.run(["git", "-C", str(self.started), *args], check=True, capture_output=True)
        (sibling / ".moru").mkdir()
        command = f"git worktree remove {sibling} && git branch -D topic"
        verdict = self._verdict(command, self.started)
        self.assertNotEqual("deny", verdict.get("permissionDecision"), verdict)
        self.assertNotIn(str(sibling), verdict.get("additionalContext", ""))

        (sibling / "untracked.txt").write_text("pending work\n")
        blocked = self._verdict(command, self.started)
        self.assertEqual("deny", blocked["permissionDecision"])
        self.assertIn(str(sibling), blocked["permissionDecisionReason"])

    def test_a_removal_target_holding_an_open_run_is_still_refused(self):
        (self.other / ".git").write_text("gitdir: ../common/worktrees/b\n", encoding="utf-8")
        (self.other / ".moru" / "run-registry.json").write_text(
            json.dumps({"runs": [{"run_id": "r", "state": "running"}]}), encoding="utf-8")
        verdict = self._verdict(f"git worktree remove --force {self.other}", self.started)

        self.assertEqual("deny", verdict["permissionDecision"])
        self.assertIn("unsettled Moru run", verdict["permissionDecisionReason"])

    def test_a_write_inside_the_started_project_is_still_allowed(self):
        verdict = self._verdict("git commit -m subject", self.started)

        self.assertNotEqual("deny", verdict.get("permissionDecision"))

    def test_an_unstarted_cwd_still_names_itself_as_where_it_runs(self):
        verdict = self._verdict("git commit -m subject", self.other)

        self.assertEqual("deny", verdict["permissionDecision"])
        self.assertIn("is where the command runs",
                      verdict["permissionDecisionReason"])


class ProtectedCheckoutSpeaksOnlyForItselfTests(unittest.TestCase):
    """A question about the protected checkout cannot answer for another project.

    Standing in the protected checkout, `git clone <url> <other-project>/x`
    was resolved as a question about the checkout -- "this writes a commit
    into the protected checkout, allow it only if that is what you meant" --
    and the project the clone actually lands in was never asked for workflow
    entry. The identical write, run from that project's own directory, was
    denied. Two verdicts for one write, decided by where the shell sat, and
    the permissive one is the one a session keeps.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.checkout = _opt_in_project(base / "checkout")
        _require_linked_worktree(self.checkout)
        self.other = _opt_in_project(base / "other")
        self.session = "session-protected-checkout"
        self.command = (
            f"git clone https://example.invalid/r.git {self.other / 'clone'}"
        )

    def _verdict(self, command: str) -> dict:
        _, out = _decide({
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "cwd": str(self.checkout),
            "session_id": self.session,
        })
        return json.loads(out)["hookSpecificOutput"] if out.strip() else {}

    def test_a_write_into_an_unstarted_project_is_not_merely_asked_about(self):
        verdict = self._verdict(self.command)

        self.assertEqual("deny", verdict.get("permissionDecision"),
                         "the clone into the unstarted project was only asked about")
        self.assertIn(str(self.other), verdict["permissionDecisionReason"])

    def test_the_operator_is_not_asked_about_a_checkout_the_clone_never_touches(self):
        reason = self._verdict(self.command).get("permissionDecisionReason", "")

        self.assertNotIn("writes a commit into the protected checkout", reason)

    def test_starting_the_other_project_restores_the_checkout_question(self):
        _write_preflight(self.other, self.session)

        verdict = self._verdict(self.command)

        # The check adds a condition; it does not deny outright. Once the
        # project the clone lands in has its own run, the only question left
        # is the protected checkout's, and the operator gets it back.
        self.assertEqual("ask", verdict.get("permissionDecision"))


class ImportCostTests(unittest.TestCase):
    """This gate runs in its own process on every gated tool call.

    A session makes far more Bash calls than edits, and only an edit needs the
    continuation adapter. Importing its checkpoint, drift and
    worktree-fingerprint chain at module load put that cost on every call.
    Loading is what is pinned here, in a fresh interpreter, because this test
    module imports the same chain itself.
    """

    CHAIN = ("claude_continuation_hook", "agent_continuation_checkpoint")
    # The other chain an allowed Bash call never asks about: reading run
    # evidence pulls the run registry, the execution capsule and the worktree
    # fingerprints behind it, which measured 24.6ms of the gate's 53ms.
    EVIDENCE_CHAIN = ("agent_runtime_session", "agent_run_registry")

    def _loaded_chain(self, payload: dict, state_home: str, chain: tuple) -> list[str]:
        probe = "\n".join(
            [
                "import io, json, sys",
                f"sys.path.insert(0, {str(ROOT / 'scripts')!r})",
                "from contextlib import redirect_stdout",
                "import claude_pretool_gate as gate",
                f"payload = json.loads({json.dumps(json.dumps(payload))})",
                "with redirect_stdout(io.StringIO()):",
                "    gate.decide(payload)",
                f"loaded = [m for m in {chain!r} if m in sys.modules]",
                "print(json.dumps(loaded))",
            ]
        )
        # The gate records the session's project as it decides. Without its own
        # state home this probe writes into the real one, where another test is
        # entitled to find nothing.
        completed = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, STATE_HOME_ENV: state_home},
        )
        return json.loads(completed.stdout)

    def test_a_bash_call_does_not_load_the_continuation_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
            project = _opt_in_project(Path(tmp))

            loaded = self._loaded_chain(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "import-cost-session",
                    "tool_input": {"command": "git status --short"},
                },
                state,
                self.CHAIN,
            )

        self.assertEqual([], loaded)

    def test_an_edit_still_loads_the_adapter_it_needs(self) -> None:
        """Laziness that never loads is a feature quietly removed."""

        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project, "import-cost-session")

            loaded = self._loaded_chain(
                {
                    "tool_name": "Write",
                    "cwd": str(project),
                    "session_id": "import-cost-session",
                    "tool_input": {"file_path": str(project / "note.md")},
                },
                state,
                self.CHAIN,
            )

        self.assertEqual(sorted(self.CHAIN), sorted(loaded))

    def test_a_bash_call_does_not_load_the_run_evidence_chain(self) -> None:
        """A read-only command is classified from its own text, not from a run."""

        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
            project = _opt_in_project(Path(tmp))

            loaded = self._loaded_chain(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "import-cost-session",
                    "tool_input": {"command": "git status --short"},
                },
                state,
                self.EVIDENCE_CHAIN,
            )

        self.assertEqual([], loaded)

    def test_an_edit_still_reads_the_run_evidence(self) -> None:
        """The deferral must not turn the workflow-entry check into a no-op."""

        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project, "import-cost-session")

            loaded = self._loaded_chain(
                {
                    "tool_name": "Write",
                    "cwd": str(project),
                    "session_id": "import-cost-session",
                    "tool_input": {"file_path": str(project / "note.md")},
                },
                state,
                self.EVIDENCE_CHAIN,
            )

        self.assertEqual(sorted(self.EVIDENCE_CHAIN), sorted(loaded))


class ClaudePreToolGateSetupTests(unittest.TestCase):
    def test_bash_is_added_only_to_the_workflow_gate_matcher(self) -> None:
        self.assertIn("Bash", _PRETOOL_GATE_MATCHER.split("|"))
        self.assertNotIn("Bash", _EDIT_TOOL_MATCHER.split("|"))

    def test_merge_installs_pre_tool_use_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "settings.json"
            command = f"MORU_HOOK_SOFT_FAIL=1 launcher {_PRETOOL_GATE_ALIAS}"
            status = _merge_claude_pre_tool_gate(target, command, dry_run=False)
            self.assertEqual("installed", status)
            config = read_json(target)
            groups = config["hooks"]["PreToolUse"]
            group = next(g for g in groups if g.get("matcher") == _PRETOOL_GATE_MATCHER)
            self.assertEqual(command, group["hooks"][0]["command"])

    def test_merge_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "settings.json"
            command = f"MORU_HOOK_SOFT_FAIL=1 launcher {_PRETOOL_GATE_ALIAS}"
            _merge_claude_pre_tool_gate(target, command, dry_run=False)
            status = _merge_claude_pre_tool_gate(target, command, dry_run=False)
            self.assertEqual("ok", status)
            config = read_json(target)
            matching = [
                g
                for g in config["hooks"]["PreToolUse"]
                if g.get("matcher") == _PRETOOL_GATE_MATCHER
            ]
            self.assertEqual(1, len(matching))


class patch_stdin:
    def __init__(self, text: str) -> None:
        self.text = text
        self._old = None

    def __enter__(self) -> None:
        self._old = sys.stdin
        sys.stdin = io.StringIO(self.text)

    def __exit__(self, *exc: object) -> None:
        sys.stdin = self._old


def _load_stop_gate():
    """The stop gate must agree with the pretool gate on what a project is."""
    spec = importlib.util.spec_from_file_location(
        "claude_stop_gate_under_test", ROOT / "scripts" / "claude_stop_gate.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class IsolatedGlobalStateTestCase(unittest.TestCase):
    """Point the global state home at a temp directory for the whole test.

    The gate records every project a session edits into the global state home.
    Without this, running the suite appended these tests' temporary project paths
    to the real user's session index, which the Stop gate then walks.
    """

    def setUp(self) -> None:
        super().setUp()
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        patcher = patch.dict(os.environ, {STATE_HOME_ENV: state.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.state_home = Path(state.name)


class ProjectRootIsTheRepositoryTests(unittest.TestCase):
    """A repository's docs subdirectory carries its own `AGENTS.md`.

    Marker opt-in alone then read that subdirectory as a project and it shadowed
    the repository that owned the work, so three things resolved against the
    wrong root at once: run evidence landed outside the repository, the VibeGuard
    scan root was not a Git checkout, and the skill catalog looked for project
    skills one level too deep. A project root is a repository root.
    """

    def setUp(self) -> None:
        super().setUp()
        self._old_home = os.environ.get("HOME")

    def tearDown(self) -> None:
        if self._old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self._old_home

    @staticmethod
    def _repo(root: Path) -> None:
        (root / ".git").mkdir(parents=True)
        (root / "AGENTS.md").write_text("# moru-agent project\n")

    def test_docs_subdirectory_resolves_to_the_repository(self) -> None:
        stop_gate = _load_stop_gate()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            os.environ["HOME"] = str(home)

            repo = home / "git" / "project"
            self._repo(repo)
            docs = repo / ".agents"
            docs.mkdir()
            (docs / "AGENTS.md").write_text("# moru-agent shared docs\n")
            deep = docs / "shared" / "llm-skills" / "task"
            deep.mkdir(parents=True)

            for start in (deep, docs):
                with self.subTest(start=start.name):
                    self.assertEqual(repo, gate.find_project_root(start))
                    self.assertEqual(repo, stop_gate.find_project_root(start))

    def test_linked_worktree_is_its_own_project(self) -> None:
        # Nearest repository, not outermost: a worktree owns its own run.
        stop_gate = _load_stop_gate()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            os.environ["HOME"] = str(home)

            repo = home / "git" / "project"
            self._repo(repo)
            worktree = repo / ".moru" / "worktrees" / "TASK-1"
            worktree.mkdir(parents=True)
            # A linked worktree records .git as a file.
            (worktree / ".git").write_text("gitdir: ../../../.git/worktrees/TASK-1\n")
            (worktree / "AGENTS.md").write_text("# moru-agent project\n")
            inside = worktree / "app" / "src"
            inside.mkdir(parents=True)

            self.assertEqual(worktree, gate.find_project_root(inside))
            self.assertEqual(worktree, stop_gate.find_project_root(inside))

    def test_a_non_repository_marker_directory_still_opts_in(self) -> None:
        # The runtime checkout itself is not a Git repository here; a deliberate
        # marker must keep working when no candidate is a repository.
        stop_gate = _load_stop_gate()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            os.environ["HOME"] = str(home)

            plain = home / "tools" / "runtime"
            plain.mkdir(parents=True)
            (plain / "AGENTS.md").write_text("# moru-agent runtime\n")
            inside = plain / "scripts"
            inside.mkdir()

            self.assertEqual(plain, gate.find_project_root(inside))
            self.assertEqual(plain, stop_gate.find_project_root(inside))


class SessionProjectIndexFollowsStateHomeTests(unittest.TestCase):
    """The session project index belongs to the global state home, not to `$HOME`.

    Both call sites used to build this path from ``Path.home()`` directly, which
    made ``MORU_STATE_HOME`` a partial override: the suite wrote its temporary
    project paths into the real user's index, and the Stop gate then walked them.
    The writer and the reader must agree, so both are asserted here.
    """

    def test_index_path_follows_the_state_home_override(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            with patch.dict(os.environ, {STATE_HOME_ENV: state}):
                index = gate.session_projects_index("probe-session")
            self.assertEqual(
                Path(state) / "claude-session-projects" / "probe-session", index
            )

    def test_recording_a_project_writes_under_the_override(self) -> None:
        with tempfile.TemporaryDirectory() as state, tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "repo"
            project.mkdir()
            with patch.dict(os.environ, {STATE_HOME_ENV: state}):
                gate.record_session_project(project, "probe-session")
                recorded = gate.session_projects_index("probe-session").read_text()

            self.assertIn(str(project), recorded)
            # Nothing may appear beside the override.
            self.assertFalse(
                (Path.home() / ".moru" / "claude-session-projects" / "probe-session").exists()
            )

    def test_a_subagent_edit_stays_out_of_the_parent_session_index(self) -> None:
        """A worker's edit is not the parent's: the parent's Stop hook walks
        this index, and a worker's worktree in it had its run marked
        interrupted and a finish demanded of the parent."""

        for agent_id, indexed in (("worker-1", False), (None, True)):
            with self.subTest(agent_id=agent_id), tempfile.TemporaryDirectory() as state, \
                    tempfile.TemporaryDirectory() as tmp:
                project = _opt_in_project(Path(tmp))
                _write_preflight(project, "parent-session")
                payload = {
                    "tool_name": "Write",
                    "cwd": str(project),
                    "session_id": "parent-session",
                    "tool_input": {"file_path": str(project / "note.md")},
                }
                if agent_id:
                    payload["agent_id"] = agent_id
                    payload["agent_type"] = "general-purpose"
                with patch.dict(os.environ, {STATE_HOME_ENV: state}):
                    code, out = _decide(payload)
                    index = gate.session_projects_index("parent-session")
                    self.assertEqual((0, ""), (code, out))
                    self.assertEqual(indexed, index.exists() and str(project) in index.read_text())

    def test_stop_gate_reads_the_same_index_the_pretool_gate_writes(self) -> None:
        import claude_stop_gate as stop_gate

        with tempfile.TemporaryDirectory() as state, tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "repo"
            project.mkdir()
            with patch.dict(os.environ, {STATE_HOME_ENV: state}):
                gate.record_session_project(project, "probe-session")
                roots = stop_gate.session_projects("probe-session", None)

            self.assertIn(project, roots)


class DeclaredPolicyGovernsLinkedWorktreesTests(unittest.TestCase):
    """The tracked policy is the opt-in signal a linked worktree carries.

    The state directory is written by a run and the marker token depends on the
    runtime's product name surviving in prose, so a fresh worktree of a
    governed repository could be governed by neither.
    """

    def _worktree(self, base: Path) -> Path:
        """A linked worktree that declares the policy and nothing else.

        Deliberately no ``.moru`` and no opt-in token: those are the two signals
        this case exists because a worktree does not have.
        """

        project = base / "wt"
        project.mkdir(parents=True)
        _require_linked_worktree(project, linked=True)
        return project

    def test_declared_policy_alone_makes_a_worktree_a_governed_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._worktree(Path(tmp))

            self.assertFalse((project / ".moru").exists())
            self.assertFalse((project / "AGENTS.md").exists())
            self.assertTrue(gate.opts_in(project))
            self.assertEqual(project, gate.find_project_root(project))

    def test_compliant_worktree_keeps_the_preflight_waiver_by_default(self) -> None:
        """Absent the new key, behaviour is exactly what it was.

        The waiver is what keeps a compliant checkout writable without a run;
        turning it off for every repository at once is what makes an operator
        disable the gate instead.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = self._worktree(Path(tmp))
            self.assertFalse(worktree_gate.policy_requires_workflow_entry(project))
            code, out = _decide(
                {
                    "tool_name": "Edit",
                    "cwd": str(project),
                    "session_id": "waived",
                    "tool_input": {"file_path": str(project / "src.py")},
                }
            )

        self.assertEqual(0, code)
        self.assertEqual("", out)

    def _require_entry(self, project: Path) -> None:
        policy = project / gate.WORKTREE_POLICY_PATH
        declared = json.loads(policy.read_text(encoding="utf-8"))
        declared["require_workflow_entry"] = True
        policy.write_text(json.dumps(declared), encoding="utf-8")

    def test_declaring_the_requirement_denies_an_edit_with_no_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._worktree(Path(tmp))
            self._require_entry(project)
            self.assertTrue(worktree_gate.policy_requires_workflow_entry(project))
            code, out = _decide(
                {
                    "tool_name": "Edit",
                    "cwd": str(project),
                    "session_id": "no-run",
                    "tool_input": {"file_path": str(project / "src.py")},
                }
            )

        self.assertEqual(0, code)
        self.assertIn("preflight", _reason(out).lower())

    def test_an_unknown_policy_key_still_fails_closed(self) -> None:
        """An unrecognised key is malformed, not an ignored extra.

        Falling back to the default policy keeps isolation; it must not be a
        way to smuggle the requirement on or off.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = self._worktree(Path(tmp))
            policy = project / gate.WORKTREE_POLICY_PATH
            declared = json.loads(policy.read_text(encoding="utf-8"))
            declared["require_workflow_entry"] = True
            declared["invented_key"] = True
            policy.write_text(json.dumps(declared), encoding="utf-8")

            self.assertEqual(
                worktree_gate.default_worktree_policy(),
                worktree_gate.worktree_policy(project),
            )
            self.assertFalse(worktree_gate.policy_requires_workflow_entry(project))

    def test_a_non_boolean_requirement_is_malformed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._worktree(Path(tmp))
            policy = project / gate.WORKTREE_POLICY_PATH
            declared = json.loads(policy.read_text(encoding="utf-8"))
            declared["require_workflow_entry"] = "yes"
            policy.write_text(json.dumps(declared), encoding="utf-8")

            self.assertEqual(
                worktree_gate.default_worktree_policy(),
                worktree_gate.worktree_policy(project),
            )
            self.assertFalse(worktree_gate.policy_requires_workflow_entry(project))

    def test_the_requirement_still_lets_start_through(self) -> None:
        """The remedy the denial names has to remain reachable.

        A requirement that also blocks `start` leaves the session with no move
        that satisfies it.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = self._worktree(Path(tmp))
            self._require_entry(project)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "session_id": "starting",
                    "tool_input": {
                        "command": f"{gate.stable_launcher_path()} start --project {project}"
                    },
                }
            )

        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_the_requirement_keeps_the_shared_repository_prompt(self) -> None:
        """Workflow entry answers a different question than reach does."""

        with tempfile.TemporaryDirectory() as tmp:
            project = self._worktree(Path(tmp))
            self._require_entry(project)
            with patch.object(worktree_gate, "current_branch", return_value="feature"):
                code, out = _decide(
                    {
                        "tool_name": "Bash",
                        "cwd": str(project),
                        "session_id": "hazard",
                        "tool_input": {"command": "git push --force origin develop"},
                    }
                )

        self.assertEqual(0, code)
        self.assertIn("Allow it only if that is what you meant", _reason(out))


class TicketedProductBranchPolicyTests(unittest.TestCase):
    def _policy(self, project: Path) -> None:
        policy = project / gate.WORKTREE_POLICY_PATH
        policy.parent.mkdir(parents=True, exist_ok=True)
        policy.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "require_linked_worktree": True,
                    "protected_branches": ["develop", "main"],
                    "require_workflow_entry": True,
                    "require_ticketed_product_branch": True,
                    "ticket_key_pattern": "(?:CCE|CCQ)-[0-9]+",
                    "product_path_prefixes": ["app", "feature"],
                    "product_file_names": ["gradle.properties"],
                    "product_suffixes": [".gradle.kts"],
                }
            ),
            encoding="utf-8",
        )

    def test_product_edit_requires_a_ticket_key_in_the_branch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            self._policy(project)
            target = project / "feature/chat/Screen.kt"
            with patch.object(worktree_gate, "current_branch", return_value="taehwan/fix/chat"):
                reason = worktree_gate.ticketed_product_branch_denial(project, target)

        self.assertIn("ticketless branch", reason or "")

    def test_ticketed_branch_allows_product_edit_and_docs_stay_exempt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            self._policy(project)
            with patch.object(
                worktree_gate,
                "current_branch",
                return_value="taehwan/fix/CCE-1234_chat",
            ):
                product_reason = worktree_gate.ticketed_product_branch_denial(
                    project, project / "feature/chat/Screen.kt"
                )
            with patch.object(worktree_gate, "current_branch", return_value="docs/update"):
                docs_reason = worktree_gate.ticketed_product_branch_denial(
                    project, project / ".agents/shared/rule.md"
                )

        self.assertIsNone(product_reason)
        self.assertIsNone(docs_reason)

    def _verdict(self, code: str, runtime: str) -> dict:
        buffer = io.StringIO()
        with patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": runtime}), redirect_stdout(
            buffer
        ):
            gate.deny_or_ask("reason", code)
        return json.loads(buffer.getvalue())["hookSpecificOutput"]

    def test_ticketless_branch_defers_on_claude(self) -> None:
        # No decision: allow rules and "don't ask again" keep working, and the
        # agent still reads the policy reason.
        decision = self._verdict("ticketed_product_branch", "claude")

        self.assertNotIn("permissionDecision", decision)
        self.assertEqual("Moru policy note: reason", decision["additionalContext"])

    def test_ticketless_branch_pauses_on_codex_without_bound_request(self) -> None:
        # A question cannot be recorded without the pending invocation/session.
        decision = self._verdict("ticketed_product_branch", "codex")

        self.assertEqual("deny", decision["permissionDecision"])

    def test_unreadable_command_defers_on_claude(self) -> None:
        decision = self._verdict("unreadable_command_effect", "claude")

        self.assertNotIn("permissionDecision", decision)
        self.assertIn("reason", decision["additionalContext"])

    def test_unreadable_command_note_is_shown_once_per_session(self) -> None:
        def note(payload: dict) -> str:
            buffer = io.StringIO()
            with patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": "claude"}), redirect_stdout(
                buffer
            ):
                gate.deny_or_ask("reason", "unreadable_command_effect", payload)
            return buffer.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            first, second = Path(tmp) / "first.jsonl", Path(tmp) / "second.jsonl"
            first.touch()
            second.touch()
            self.assertIn("Moru policy note", note({"transcript_path": str(first)}))
            self.assertEqual("", note({"transcript_path": str(first)}))
            self.assertIn("Moru policy note", note({"transcript_path": str(second)}))
            # Without an existing transcript there is no session to remember.
            missing = {"transcript_path": str(Path(tmp) / "missing.jsonl")}
            self.assertIn("Moru policy note", note(missing))
            self.assertIn("Moru policy note", note(missing))

    def test_unreadable_command_pauses_on_codex_without_bound_request(self) -> None:
        decision = self._verdict("unreadable_command_effect", "codex")

        self.assertEqual("deny", decision["permissionDecision"])

    def test_agent_repairable_denial_stays_denied_on_claude(self) -> None:
        decision = self._verdict("workflow_entry_missing", "claude")

        self.assertEqual("deny", decision["permissionDecision"])


    def test_codex_operator_question_then_attested_answer_allows_once(self) -> None:
        payload = {"session_id": "operator-test", "cwd": "/project", "tool_name": "Bash",
                   "tool_input": {"command": "git status && git fetch"}}
        with patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}):
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                gate.deny_or_ask("reason", "unreadable_command_effect", payload)
            reason = json.loads(buffer.getvalue())["hookSpecificOutput"]["permissionDecisionReason"]
            self.assertIn("Ask the user", reason)
            import re
            request_id = re.search(r"--request-id ([a-f0-9]{64})", reason).group(1)
            OperatorReview.resolve(request_id, "approve", "operator-test")
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = gate.deny_or_ask("reason", "unreadable_command_effect", payload)
            self.assertEqual((0, ""), (code, buffer.getvalue()))
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                gate.deny_or_ask("reason", "unreadable_command_effect", payload)
            self.assertEqual("deny", json.loads(buffer.getvalue())["hookSpecificOutput"]["permissionDecision"])

    def test_codex_operator_approval_does_not_override_read_only_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}
        ), patch.object(gate, "_read_run_mutation_denial", return_value="read-only run"), patch.object(
            OperatorReview, "request", return_value=(True, "")
        ):
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)
            _, out = _decide({"tool_name": "Bash", "cwd": str(project), "session_id": "s",
                              "tool_input": {"command": "git status && git add file.py"}})
        self.assertEqual("deny", json.loads(out)["hookSpecificOutput"]["permissionDecision"])
        self.assertIn("read-only", _reason(out))

    def test_paused_entry_question_preserves_payload_and_consumes_explicit_answer(self) -> None:
        import re
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}
        ), patch.object(gate, "paused_session_evidence", return_value=Path(tmp) / "preflight.json"), patch.object(
            gate, "deny_reason", return_value="paused run refused"
        ), patch.object(gate, "ticketed_product_branch_denial", return_value=None), patch.object(
            gate, "sprawl_deny", return_value=None
        ), patch.object(gate, "session_evidence", return_value=None):
            project = _opt_in_project(Path(tmp))
            for entered in (False, True):
                payload = {"tool_name": "Write", "cwd": str(project), "session_id": "paused-operator",
                           "tool_input": {"file_path": str(project / "file.py"), "content": str(entered)}}
                with self.subTest(entered=entered), patch.object(gate, "workflow_entry_allows", return_value=entered):
                    with redirect_stdout(io.StringIO()) as output:
                        gate._isolated_checkout_verdict(payload, "Write", project, project)
                    reason = _reason(output.getvalue())
                    self.assertIn("Ask the user", reason)
                    request_id = re.search(r"--request-id ([a-f0-9]{64})", reason).group(1)
                    OperatorReview.resolve(request_id, "approve", "paused-operator")
                    with redirect_stdout(io.StringIO()) as output:
                        result = gate._isolated_checkout_verdict(payload, "Write", project, project)
                    self.assertEqual((0, ""), (result, output.getvalue()))
                    self.assertEqual("consumed", OperatorReview._read(OperatorReview._path(request_id))["status"])

    def test_approval_state_error_stays_blocked(self) -> None:
        with patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}), patch.object(
            OperatorReview, "request", side_effect=OSError("unavailable")
        ), redirect_stdout(io.StringIO()) as output:
            gate.deny_or_ask("reason", "unreadable_command_effect", {})
        self.assertEqual("deny", json.loads(output.getvalue())["hookSpecificOutput"]["permissionDecision"])

    def test_codex_ticket_exception_still_requires_workflow_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}
        ), patch.object(gate, "ticketed_product_branch_denial", return_value="ticketless"), patch.object(
            OperatorReview, "request", return_value=(True, "")
        ):
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)
            payload = {"tool_name": "Write", "cwd": str(project), "session_id": "s",
                       "tool_input": {"file_path": str(project / "file.py"), "content": "x"}}
            with patch.object(gate, "workflow_entry_allows", return_value=False), redirect_stdout(io.StringIO()) as output:
                gate._isolated_checkout_verdict(payload, "Write", project, project)
            out = output.getvalue()
        self.assertEqual("deny", json.loads(out)["hookSpecificOutput"]["permissionDecision"])
        self.assertIn("workflow", _reason(out).lower())


class CodexRuntimePreToolGateTests(unittest.TestCase):
    def test_codex_review_request_defers_to_native_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}
        ):
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            code, out = _decide({
                "tool_name": "Bash", "cwd": str(project), "session_id": "s",
                "tool_input": {"command": (
                    "MORU_ALLOW_MAIN_CHECKOUT_EDIT=1 "
                    f"{gate.stable_launcher_path()} start --project {project} --command task"
                )},
            })
        self.assertEqual(0, code)
        self.assertEqual("", out, "Codex must receive neither ask nor allow JSON")

    def test_administrative_start_does_not_require_main_edit_override(self) -> None:
        for runtime in ("claude", "codex"):
            for route in ("cleanup", "commit", "git_commit"):
                with self.subTest(runtime=runtime, route=route), tempfile.TemporaryDirectory() as tmp, patch.dict(
                    os.environ, {"MORU_PRETOOL_RUNTIME": runtime}
                ):
                    project = _opt_in_project(Path(tmp))
                    _require_linked_worktree(project)
                    code, out = _decide({
                        "tool_name": "Bash", "cwd": str(project), "session_id": "s",
                        "tool_input": {"command": (
                            f"{gate.stable_launcher_path()} start --project {project} "
                            f"--command {route} --request 'clean merged work and push main'"
                        )},
                    })
                    self.assertEqual((0, ""), (code, out))

    def test_administrative_name_does_not_allow_edit_routes_or_compound_writes(self) -> None:
        for suffix in (
            "--command task --request cleanup",
            "--command cleanup --command task",
            "--command=task --command cleanup",
            "--command cleanup && printf bad > source.ts",
        ):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as tmp:
                project = _opt_in_project(Path(tmp))
                _require_linked_worktree(project)
                _, out = _decide({
                    "tool_name": "Bash", "cwd": str(project), "session_id": "s",
                    "tool_input": {"command": f"{gate.stable_launcher_path()} start --project {project} {suffix}"},
                })
                self.assertEqual(
                    "defer" if "&&" in suffix else "deny",
                    _decision_of(out),
                )

    def test_active_administrative_run_does_not_allow_main_source_edits(self) -> None:
        for runtime in ("claude", "codex"):
            for route in ("cleanup", "commit"):
                with self.subTest(runtime=runtime, route=route), tempfile.TemporaryDirectory() as tmp, patch.dict(
                    os.environ, {"MORU_PRETOOL_RUNTIME": runtime}
                ):
                    project = _opt_in_project(Path(tmp))
                    _require_linked_worktree(project)
                    subprocess.run(["git", "init", "-q"], cwd=project, check=True, capture_output=True)
                    (project / ".gitignore").write_text(".moru/\n", encoding="utf-8")
                    _write_preflight(project, "s", command=route, runtime=runtime)
                    _, out = _decide({
                        "tool_name": "Write", "cwd": str(project), "session_id": "s",
                        "tool_input": {"file_path": str(project / "source.ts"), "content": "bad"},
                    })
                    self.assertEqual("deny", json.loads(out)["hookSpecificOutput"]["permissionDecision"])

    def test_codex_approval_defers_without_claude_allow_output(self) -> None:
        """Codex rejects Claude's explicit ``allow`` decision value.

        A successful hook with no output already means continue in Codex.  The
        shared policy may still emit explicit denials and review requests, but
        its fast path must defer instead of handing Codex a Claude-only value.
        """

        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}
        ):
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(project),
                    "tool_input": {"command": "git fetch origin"},
                }
            )

        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_codex_uses_codex_bound_run_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
            project = _opt_in_project(Path(tmp))
            session_id = "codex-pretool-session"
            with patch.dict(
                os.environ,
                {"MORU_PRETOOL_RUNTIME": "codex", STATE_HOME_ENV: state},
            ):
                _write_preflight(project, session_id, runtime="codex")
                code, out = _decide(
                    {
                        "tool_name": "Write",
                        "cwd": str(project),
                        "session_id": session_id,
                        "tool_input": {"file_path": str(project / "note.md")},
                    }
                )

        self.assertEqual(0, code)
        self.assertEqual("", out)


class FreshnessWindowIsTheSameForBothRuntimesTests(unittest.TestCase):
    """The variable name carries the runtime, so only one of them was set.

    `MORU_CLAUDE_GATE_MAX_AGE_SECONDS` was set to a day by hand and
    `MORU_CODEX_GATE_MAX_AGE_SECONDS` never was, so Codex ran on the default
    while Claude ran on a day -- and raising the variable that got named would
    have changed nothing for Codex.
    """

    def test_both_runtimes_read_the_same_default(self) -> None:
        for runtime in ("claude", "codex"):
            with self.subTest(runtime=runtime):
                with patch.dict(
                    os.environ, {"MORU_PRETOOL_RUNTIME": runtime}, clear=False
                ):
                    os.environ.pop("MORU_CLAUDE_GATE_MAX_AGE_SECONDS", None)
                    os.environ.pop("MORU_CODEX_GATE_MAX_AGE_SECONDS", None)
                    self.assertEqual(24 * 60 * 60, gate.max_age_seconds())

    def test_each_runtime_still_sets_its_own(self) -> None:
        """The per-runtime name stays, so one runtime cannot change the other."""

        with patch.dict(
            os.environ,
            {
                "MORU_PRETOOL_RUNTIME": "codex",
                "MORU_CLAUDE_GATE_MAX_AGE_SECONDS": "60",
                "MORU_CODEX_GATE_MAX_AGE_SECONDS": "120",
            },
            clear=False,
        ):
            self.assertEqual(120, gate.max_age_seconds())
            self.assertEqual(
                "MORU_CODEX_GATE_MAX_AGE_SECONDS",
                gate.runtime_setting("_MAX_AGE_SECONDS"),
            )

    def test_a_runtime_without_its_own_value_is_not_given_the_others(self) -> None:
        """Claude's day-long setting must not be what Codex is running on."""

        with patch.dict(
            os.environ,
            {
                "MORU_PRETOOL_RUNTIME": "codex",
                "MORU_CLAUDE_GATE_MAX_AGE_SECONDS": "60",
            },
            clear=False,
        ):
            os.environ.pop("MORU_CODEX_GATE_MAX_AGE_SECONDS", None)
            self.assertEqual(24 * 60 * 60, gate.max_age_seconds())


class PublicationWaitsForFinishTests(unittest.TestCase):
    """An open run has closed no gate ledger and carries no review attestation.

    The review hook printed "record every remaining route gate and run finish
    before commit, push, release, or handoff" and nothing enforced it, so a
    route published first and closed its gates afterwards.
    """

    SESSION = "open-run-session"

    def _open_project(self, base: Path) -> Path:
        project = _opt_in_project(base)
        _write_preflight(project, self.SESSION)
        _require_linked_worktree(project, linked=True)
        policy = project / gate.WORKTREE_POLICY_PATH
        declared = json.loads(policy.read_text(encoding="utf-8"))
        declared["require_workflow_entry"] = True
        policy.write_text(json.dumps(declared), encoding="utf-8")
        return project

    def _decide(self, project: Path, command: str) -> tuple[int, str]:
        return _decide(
            {
                "tool_name": "Bash",
                "cwd": str(project),
                "session_id": self.SESSION,
                "tool_input": {"command": command},
            }
        )

    def _declare_pr_command(self, project: Path) -> None:
        policy = project / gate.WORKTREE_POLICY_PATH
        declared = json.loads(policy.read_text(encoding="utf-8"))
        declared["publication_commands"] = [
            {
                "argv_prefix": ["python3", "tools/bitbucket_pr/create_pr.py", "--check"],
                "publishes": False,
            },
            {
                "argv_prefix": ["python3", "tools/bitbucket_pr/create_pr.py"],
                "publishes": True,
            },
        ]
        policy.write_text(json.dumps(declared), encoding="utf-8")

    def test_the_run_is_open(self) -> None:
        """The premise: workflow entry passes, which is why push used to."""

        with tempfile.TemporaryDirectory() as tmp:
            project = self._open_project(Path(tmp))

            self.assertTrue(gate.workflow_entry_allows(project, self.SESSION))
            self.assertIsNone(gate.finished_session_evidence(project, self.SESSION))

    def test_pushing_before_finish_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._open_project(Path(tmp))
            code, out = self._decide(project, "git push origin work")

        self.assertEqual(0, code)
        reason = _reason(out)
        self.assertIn("still open", reason)
        self.assertIn("finish", reason)

    def test_tagging_before_finish_is_refused(self) -> None:
        """A tag is published the same way a branch is."""

        with tempfile.TemporaryDirectory() as tmp:
            project = self._open_project(Path(tmp))
            code, out = self._decide(project, "git tag v2")

        self.assertEqual(0, code)
        self.assertIn("still open", _reason(out))

    def test_declared_project_pr_command_waits_for_finish(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._open_project(Path(tmp))
            self._declare_pr_command(project)

            code, out = self._decide(
                project,
                "python3 tools/bitbucket_pr/create_pr.py --source work --dest develop",
            )

        self.assertEqual(0, code)
        self.assertIn("still open", _reason(out))

    def test_gh_pr_creation_waits_for_finish_too(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._open_project(Path(tmp))

            code, out = self._decide(project, "gh pr create --fill --base develop")

        self.assertEqual(0, code)
        self.assertIn("still open", _reason(out))

    def test_declared_project_pr_check_is_not_mistaken_for_publication(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._open_project(Path(tmp))
            self._declare_pr_command(project)

            code, out = self._decide(
                project,
                "python3 tools/bitbucket_pr/create_pr.py --check --source work --dest develop",
            )

        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_a_local_commit_is_left_alone(self) -> None:
        """It can be amended or reset, and a task commits while it works.

        Widening this to the local steps would refuse ordinary mid-task work
        for a risk that only exists once the work leaves the machine.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = self._open_project(Path(tmp))

            for command in ("git add -u", "git commit -m subject"):
                with self.subTest(command=command):
                    _code, out = self._decide(project, command)
                    self.assertNotIn("still open", out)

    def test_reading_is_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._open_project(Path(tmp))

            for command in ("git status --short", "git log --oneline -3"):
                with self.subTest(command=command):
                    _code, out = self._decide(project, command)
                    self.assertNotIn("still open", out)

    def test_an_environment_prefix_does_not_hide_the_push(self) -> None:
        """A shell runs these exactly as it runs the bare spelling.

        The hold read the first token, so an assignment in front of `git` made
        the command something else entirely and it went through.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = self._open_project(Path(tmp))

            for command in (
                "env git push origin work",
                "env TZ=UTC git tag v3",
                "NO_COLOR=1 git push origin work",
                "/usr/bin/git push origin work",
            ):
                with self.subTest(command=command):
                    code, out = self._decide(project, command)
                    self.assertEqual(0, code)
                    self.assertIn("still open", _reason(out), command)

    def test_the_program_is_found_whatever_the_prefix_sets(self) -> None:
        """Which program runs is a different question from what it then does.

        `strip_env_assignments` refuses a prefix it cannot call inert, which is
        correct where it is asked. Here the shell executes git either way, so
        the assignment is stepped over for identification only.
        """
        from claude_pretool_gate import publishes_before_finish

        for tokens in (
            ["GIT_CONFIG_NOSYSTEM=1", "git", "push"],
            ["LD_PRELOAD=/tmp/x.so", "git", "push"],
            ["env", "-i", "git", "push"],
            ["env", "-u", "HOME", "git", "tag", "v3"],
            ["env", "--unset=HOME", "git", "push"],
            ["env", "GIT_CONFIG_NOSYSTEM=1", "git", "tag", "v3"],
            ["A=1", "env", "B=2", "/usr/bin/git", "push"],
        ):
            with self.subTest(tokens=tokens):
                self.assertTrue(publishes_before_finish(tokens), tokens)

    def test_a_hidden_program_is_held_rather_than_released(self) -> None:
        """This case used to assert the bypass it was written to prevent.

        `env -S` holds the command inside its own value, and reporting nothing
        for it read as "not a publication", so it went through -- the opposite
        of what the code comment beside it claimed. An option nobody has
        enumerated yet does the same, which is why an unknown one is held too.
        """
        from claude_pretool_gate import publishes_before_finish

        for tokens in (
            ["env", "-S", "git push origin work"],
            ["env", "--split-string=git push origin work"],
            ["env", "--block-signal=INT", "git", "push"],
        ):
            with self.subTest(tokens=tokens):
                self.assertEqual("unreadable", publishes_before_finish(tokens), tokens)

    def test_a_wrapper_that_runs_the_command_is_read_through(self) -> None:
        """`command` and `exec` run what follows them, options included.

        `env -P` is the same mistake in the other direction: macOS takes a
        value there, so the search path was read as the program.
        """
        from claude_pretool_gate import publishes_before_finish

        for tokens in (
            ["command", "git", "push", "origin", "work"],
            ["exec", "git", "push", "origin", "work"],
            ["command", "-p", "git", "push"],
            ["exec", "-a", "name", "git", "tag", "v3"],
            ["env", "-P", "/usr/bin", "git", "push"],
        ):
            with self.subTest(tokens=tokens):
                self.assertEqual("publishes", publishes_before_finish(tokens), tokens)

    def test_an_ordinary_command_is_not_held(self) -> None:
        """The hold is for publication, and a lookup is not one.

        `command -v git` resolves to `git` with no subcommand, which is how a
        fail-closed reader stays usable. `--` is the standard end-of-options
        marker: reading it as an unknown option refused commands that name
        their program as plainly as any other.
        """
        from claude_pretool_gate import publishes_before_finish

        for tokens in (
            ["git", "status"],
            ["NO_COLOR=1", "ls"],
            ["env", "TZ=UTC", "ls", "-la"],
            ["command", "-v", "git"],
            ["git", "commit", "-m", "x"],
            ["env", "--", "git", "status"],
            ["command", "--", "git", "status"],
            ["bash", "script.sh"],
        ):
            with self.subTest(tokens=tokens):
                self.assertEqual("", publishes_before_finish(tokens), tokens)

    def test_a_shell_payload_is_read_rather_than_refused(self) -> None:
        """Holding every `-c` string made the hold about shells, not publishing.

        `-c` is also not always its own token: `-lc` and `-ec` say the same
        thing, and matching the exact token let `bash -lc "git push"` past.
        """
        from claude_pretool_gate import publishes_before_finish

        for tokens, expected in (
            (["bash", "-c", "git push origin work"], "publishes"),
            (["bash", "-lc", "git push origin work"], "publishes"),
            (["sh", "-ec", "git tag v3"], "publishes"),
            (["bash", "-c", "env git push origin work"], "publishes"),
            # A substitution's body is judged too; the push around it still
            # publishes, and a computed program stays unreadable.
            (["bash", "-c", "git push $(cat ref)"], "publishes"),
            (["bash", "-c", "$(cat prog) push"], "unreadable"),
            (["bash", "-c", "echo ok"], ""),
            (["sh", "-lc", "ls -la"], ""),
            (["bash", "-c", "git status"], ""),
        ):
            with self.subTest(tokens=tokens):
                self.assertEqual(expected, publishes_before_finish(tokens), tokens)

    def test_a_chain_is_judged_segment_by_segment(self) -> None:
        """Calling every chain unreadable was wider than "hold publications".

        A chain answers the question perfectly well once each segment is asked
        it: one publishing segment holds the line, and a line of ordinary
        commands is left alone.
        """
        from claude_pretool_gate import publication_hold

        for command, expected in (
            ("git push origin work && echo done", "publishes"),
            ("echo hi; git push origin work", "publishes"),
            ("git status && git tag v3", "publishes"),
            ("echo hi; echo bye", ""),
            ("git status | tee log", ""),
            ("git add -A && git commit -m x", ""),
            ("unbalanced 'quote", "unreadable"),
            ("echo $(git push)", "publishes"),
        ):
            with self.subTest(command=command):
                self.assertEqual(expected, publication_hold(command), command)

    def test_a_shell_payload_chain_is_judged_the_same_way(self) -> None:
        """The payload is a command line, so it gets the same answer."""
        from claude_pretool_gate import publication_hold

        for command, expected in (
            ("bash -c 'git push && echo done'", "publishes"),
            ("sh -c 'echo hi; git push'", "publishes"),
            ("bash -c 'echo hi; echo bye'", ""),
            ("bash -c 'git status | tee log'", ""),
            ("bash -c \'unbalanced quote", "unreadable"),
        ):
            with self.subTest(command=command):
                self.assertEqual(expected, publication_hold(command), command)

    def test_wrappers_compose_in_any_order(self) -> None:
        """Prefixes were stripped outside the loop that read the rest.

        So `time git push` was held and `time -p git push`, `env time git
        push` and `NO_COLOR=1 time git push` were not. One loop reads them all,
        which closes the spellings nobody has written down yet as well.
        """
        from claude_pretool_gate import publication_hold

        for command in (
            "time -p git push origin work",
            "/usr/bin/time git push origin work",
            "env time git push origin work",
            "command time git push origin work",
            "NO_COLOR=1 time git push origin work",
            "GIT_CONFIG_NOSYSTEM=1 env command exec time git push origin work",
            "! time git push origin work",
            "time ! git push origin work",
            "env -i command -p /usr/bin/git push origin work",
            "nohup setsid git push origin work",
            "exec -a name env git tag v3",
            "env -- command -- git push origin work",
            "time -o out git push origin work",
        ):
            with self.subTest(command=command):
                self.assertEqual("publishes", publication_hold(command), command)

    def test_a_wrapper_with_arguments_this_does_not_model_is_held(self) -> None:
        """`nice -n 5 cmd` and `timeout 30 cmd` put a value where a program goes.

        Reading past it is how `env -P` was missed, so these are held instead.
        The cost is a conservative refusal while a run is open, and the refusal
        says how to clear it.
        """
        from claude_pretool_gate import publication_hold

        for command in (
            "nice git push origin work",
            "nice -n 5 git push origin work",
            "timeout 30 git push origin work",
            "sudo git push origin work",
            "xargs git push",
            "! (git push origin work)",
        ):
            with self.subTest(command=command):
                self.assertEqual("unreadable", publication_hold(command), command)

    def test_a_wrapper_around_something_ordinary_is_not_held(self) -> None:
        from claude_pretool_gate import publication_hold

        for command in (
            "time ls -la",
            "env time git status",
            "/usr/bin/time git log --oneline -3",
            "command time echo ok",
            "echo ok;# $(git push)",
        ):
            with self.subTest(command=command):
                self.assertEqual("", publication_hold(command), command)

    def test_shell_grammar_is_read_or_held_but_never_ignored(self) -> None:
        """Splitting on punctuation alone read a line as if it had no grammar.

        `!` and `time` stand in front of a command without changing which one
        it is, so they are stepped over. A construct this does not model is
        held instead of guessed at: `(git push)` and `if true; then git push;
        fi` both name git somewhere the earlier reader was not looking.
        """
        from claude_pretool_gate import publication_hold

        for command, expected in (
            ("! git push origin work", "publishes"),
            ("time git push origin work", "publishes"),
            ("nohup git push origin work", "publishes"),
            ("(git push origin work)", "unreadable"),
            ("{ git push origin work; }", "unreadable"),
            # Loop and conditional clauses are read: the body decides.
            ("if true; then git push; fi", "publishes"),
            ("for x in 1; do git push; done", "publishes"),
            ("while true; do git tag v3; done", "publishes"),
            ("for x in 1; do ls; done", ""),
            ("case x in x) git push;; esac", "unreadable"),
            ("! git status", ""),
            ("time ls -la", ""),
        ):
            with self.subTest(command=command):
                self.assertEqual(expected, publication_hold(command), command)

    def test_a_substitution_counts_where_the_shell_would_run_it(self) -> None:
        """Searching the raw text refused commands that run nothing.

        A single-quoted marker and one after a comment are text. Inside double
        quotes it is not: `"$(git push)"` runs, and reading a quoted run
        without looking at it missed exactly that.
        """
        from claude_pretool_gate import publication_hold

        for command, expected in (
            ("echo '$(git push)'", ""),
            ("echo ok # $(git push)", ""),
            ('echo "$(git push)"', "publishes"),
            ("echo `git push`", "unreadable"),
            ("echo $(git push)", "publishes"),
            ('echo "$(git status)"', ""),
            ("git log --pretty=format:%(refname) -1", ""),
        ):
            with self.subTest(command=command):
                self.assertEqual(expected, publication_hold(command), command)

    def test_the_gate_holds_grammar_that_publishes(self) -> None:
        """Through `_decide`, which is where the earlier bypass lived."""

        with tempfile.TemporaryDirectory() as tmp:
            project = self._open_project(Path(tmp))

            for command in (
                "! git push origin work",
                "time git push origin work",
                "(git push origin work)",
                "if true; then git push; fi",
            ):
                with self.subTest(command=command):
                    code, out = self._decide(project, command)
                    self.assertEqual(0, code)
                    self.assertIn("still open", _reason(out), command)

    def test_the_gate_leaves_quoted_and_commented_markers_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._open_project(Path(tmp))

            for command in ("echo '$(git push)'", "echo ok # $(git push)", "! git status"):
                with self.subTest(command=command):
                    _code, out = self._decide(project, command)
                    self.assertNotIn("still open", out, command)

    def test_the_gate_holds_a_chain_that_publishes(self) -> None:
        """Through `_decide`, because that is where the bypass lived.

        The hold sat behind `syntax_is_simple`, which a chain is not, and every
        case for it asked the helper directly. None of them could see the guard.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = self._open_project(Path(tmp))

            for command in (
                "git push origin work && echo done",
                "git push origin work 2>&1 | tail -15",
                "echo hi; git push origin work",
                "git status && git tag v3",
                "cd . && git push origin work",
            ):
                with self.subTest(command=command):
                    code, out = self._decide(project, command)
                    self.assertEqual(0, code)
                    self.assertIn("still open", _reason(out), command)

    def test_the_gate_leaves_an_ordinary_chain_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._open_project(Path(tmp))

            for command in (
                "echo hi; echo bye",
                "git status && git log --oneline -3",
                "bash -c 'echo hi; echo bye'",
            ):
                with self.subTest(command=command):
                    _code, out = self._decide(project, command)
                    self.assertNotIn("still open", out, command)

    def test_finishing_the_run_releases_the_push(self) -> None:
        """The refusal names a step, and taking that step has to be enough."""

        with tempfile.TemporaryDirectory() as tmp:
            project = self._open_project(Path(tmp))
            refused = _reason(self._decide(project, "git push origin work")[1])

            evidence = resolve_runtime_evidence(
                project, {"runtime": "claude", "session_id": self.SESSION}
            )
            assert evidence is not None
            transition_run(project, evidence, "completed")
            _attest_finished_publication(project, evidence)
            code, out = self._decide(project, "git push origin work")

        self.assertIn("still open", refused)
        self.assertEqual(0, code)
        self.assertIn("a successful finish", _reason(out))


def _attest_finished_publication(project: Path, evidence: Path, effect: str = 'external_write') -> None:
    """Give synthetic registry fixtures real Git bytes and an admitted effect."""
    from agent_publication_admission import PublicationAdmission

    marker = project / '.git'
    if marker.is_file():
        marker.unlink()
    subprocess.run(['git', 'init', '-q', str(project)], check=True)
    subprocess.run(['git', '-C', str(project), 'symbolic-ref', 'HEAD', 'refs/heads/work'], check=True)
    metadata = project.parent / ('publication-git-' + uuid.uuid4().hex)
    marker.rename(metadata)
    marker.write_text(f'gitdir: {metadata}\n')
    (project / '.gitignore').write_text('.moru/\n')
    payload = json.loads(evidence.read_text())
    payload['route']['request_classification'] = {'intent_envelope': {
        'authority': 'envelope', 'schema_valid': True, 'failures': [],
        'effective_effect': effect,
    }}
    evidence.write_text(json.dumps(payload))
    assert PublicationAdmission.record_finish(project, evidence)


class FinishAuthorizesItsOwnPublicationTests(unittest.TestCase):
    """The lifecycle orders finish before commit, and finish settles the run.

    Requiring workflow entry for the commit therefore refused the last step of
    the contract's own order, and the only way through was to open a second run
    for work the first had already attested.
    """

    SESSION = "finished-session"

    def _finished_project(
        self, base: Path, *, state: str = "completed", finishes: int = 1
    ) -> Path:
        project = _opt_in_project(base)
        # Earlier runs are opened and completed first, because the linked-worktree
        # marker below points `.git` at a path that does not exist and a new run's
        # continuation checkpoint cannot read git state through it.
        for _ in range(finishes - 1):
            _write_preflight(project, self.SESSION)
            earlier = resolve_runtime_evidence(
                project, {"runtime": "claude", "session_id": self.SESSION}
            )
            assert earlier is not None
            transition_run(project, earlier, "completed")
        _write_preflight(project, self.SESSION)
        _require_linked_worktree(project, linked=True)
        policy = project / gate.WORKTREE_POLICY_PATH
        declared = json.loads(policy.read_text(encoding="utf-8"))
        declared["require_workflow_entry"] = True
        policy.write_text(json.dumps(declared), encoding="utf-8")
        evidence = resolve_runtime_evidence(
            project, {"runtime": "claude", "session_id": self.SESSION}
        )
        assert evidence is not None
        transition_run(project, evidence, state)
        _attest_finished_publication(project, evidence)
        return project

    def _decide(self, project: Path, command: str) -> tuple[int, str]:
        return _decide(
            {
                "tool_name": "Bash",
                "cwd": str(project),
                "session_id": self.SESSION,
                "tool_input": {"command": command},
            }
        )

    def _declare_pr_command(self, project: Path) -> None:
        policy = project / gate.WORKTREE_POLICY_PATH
        declared = json.loads(policy.read_text(encoding="utf-8"))
        declared["publication_commands"] = [{
            "argv_prefix": ["python3", "tools/bitbucket_pr/create_pr.py"],
            "publishes": True,
        }]
        policy.write_text(json.dumps(declared), encoding="utf-8")

    def test_the_run_is_no_longer_bound_once_it_is_finished(self) -> None:
        """The premise: this is why the commit was refused at all."""

        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))

            self.assertFalse(gate.workflow_entry_allows(project, self.SESSION))
            self.assertIsNotNone(gate.finished_session_evidence(project, self.SESSION))

    def test_an_older_paused_run_is_not_reclaimed_over_a_newer_finished_one(self) -> None:
        """Reclaiming it re-opened the session and refused a push the finished run covered."""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paused = root / "paused" / "preflight.json"
            finished = root / "finished" / "preflight.json"
            for evidence in (paused, finished):
                evidence.parent.mkdir()
                evidence.write_text("{}", encoding="utf-8")
            os.utime(paused, (100, 100))
            receipt = finished.parent / "publication.json"
            receipt.write_text("{}", encoding="utf-8")
            for newer_finish, expected_reclaims in ((True, 0), (False, 1)):
                os.utime(receipt, (200, 200) if newer_finish else (50, 50))
                with self.subTest(newer_finish=newer_finish), patch.object(
                    gate, "session_evidence", return_value=None
                ), patch.object(gate, "paused_session_evidence", return_value=paused), patch.object(
                    gate, "finished_session_evidence", return_value=finished
                ), patch.object(gate, "resume_paused_run", return_value=False) as reclaim:
                    self.assertFalse(gate.workflow_entry_allows(root, self.SESSION))
                    self.assertEqual(expected_reclaims, reclaim.call_count)

    def test_finish_lets_its_own_commit_and_push_through(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))

            for command in ("git add -u", "git commit -m subject", "git push origin work"):
                with self.subTest(command=command):
                    code, out = self._decide(project, command)
                    self.assertEqual(0, code)
                    self.assertIn("a successful finish", _reason(out))

    def test_finish_lets_its_commit_take_the_message_from_a_quoted_heredoc(self) -> None:
        """`git commit -F - <<'EOF'` was refused as "not a lone publication".

        The heredoc is a redirection, so the whole line went unread; 30 of 38
        post-finish publication refusals in a week were this spelling.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))
            for command in (
                "git commit -q -F - <<'EOF'\nfix: subject\n\n- body line with $(not run)\nEOF",
                'git commit -F - <<"MSG"\nsubject\nMSG\n',
                "git commit -F - <<EOF\nplain subject\nEOF",
            ):
                with self.subTest(command=command):
                    code, out = self._decide(project, command)
                    self.assertEqual(0, code)
                    self.assertIn("a successful finish", _reason(out))

    def test_an_expanding_heredoc_is_not_read_as_a_commit_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))
            for command in (
                "git commit -F - <<EOF\nsubject $(touch x)\nEOF",
                "git commit -m s <<'EOF'\nbody\nEOF",
                "git push origin work <<'EOF'\nx\nEOF",
            ):
                with self.subTest(command=command):
                    _code, out = self._decide(project, command)
                    self.assertNotIn("a successful finish", _reason(out))

    def test_finish_allows_a_publication_chain_with_read_only_followup(self) -> None:
        """Finishing must release the common chained spelling of the same push."""

        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))

            code, out = self._decide(project, "git push origin work && git status --short")

        self.assertEqual(0, code)
        self.assertIn("a successful finish", _reason(out))

    def test_finish_does_not_let_a_publication_chain_edit_afterward(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))

            code, out = self._decide(project, "git push origin work && touch changed.txt")

        self.assertEqual(0, code)
        self.assertNotEqual("", out)
        self.assertNotIn("a successful finish", _reason(out))

    def test_finish_does_not_treat_redirect_targets_as_read_only_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))
            for command in (
                "git push origin work > git status",
                "git push origin work && echo ok > git status",
                "git push origin work >> git status",
                "git push origin work 2> git status",
                "git push origin work &> git status",
                "git push origin work < git status",
            ):
                with self.subTest(command=command):
                    code, out = self._decide(project, command)
                    self.assertEqual(0, code)
                    self.assertNotIn("a successful finish", _reason(out))
                    self.assertIn('"permissionDecision": "deny"', out)

    def test_finished_publication_preserves_shell_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))
            cases = (
                ("git push origin work\ntouch changed.txt", False),
                ("git push origin work # comment\ntouch changed.txt", False),
                ("git push origin work \\ # ; touch changed.txt", False),
                ("git push origin work\ngit status --short", True),
                ('git push origin work && echo ">"', True),
                ("git push origin work && echo '>'", True),
                ("git push origin work && echo \\>", True),
                ('git push origin work && echo "hello\nworld"', True),
                ("git push origin work && echo ok # comment\ntouch changed.txt", False),
                ("git push origin work # comment\necho $(touch changed.txt)", False),
                ("git push origin work && \\\ngit status --short", True),
            )
            for command, allowed in cases:
                with self.subTest(command=command):
                    code, out = self._decide(project, command)
                    self.assertEqual(0, code)
                    decision = "allow" if allowed else "deny"
                    self.assertIn(f'"permissionDecision": "{decision}"', out)

    def test_finished_push_accepts_standard_stream_duplication(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))
            for suffix in ("2>&1 | tail -15", "1>&2", ">&2", "2>&1|tail -15"):
                with self.subTest(suffix=suffix):
                    _, out = self._decide(project, f"git push origin HEAD:work {suffix}")
                    self.assertIn('"permissionDecision": "allow"', out)

    def test_finished_push_rejects_file_writes_without_reopening_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))
            for suffix in (
                "2> errors.log", "2>&3", "2>&1 > git status",
                "2>&1 && touch changed.txt", "2>&1\ntouch changed.txt",
                "2>&1file", "2>&1$(touch changed.txt)",
            ):
                with self.subTest(suffix=suffix):
                    _, out = self._decide(project, f"git push origin work {suffix}")
                    self.assertIn('"permissionDecision": "deny"', out)
                    self.assertIn("a completed run exists", _reason(out))
                    self.assertNotIn("No exact registered preflight", out)

    def test_finish_does_not_reopen_editing(self) -> None:
        """Finish attested one diff; moving the tree would outdate it."""

        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))
            code, out = _decide(
                {
                    "tool_name": "Edit",
                    "cwd": str(project),
                    "session_id": self.SESSION,
                    "tool_input": {"file_path": str(project / "src.py")},
                }
            )

        self.assertEqual(0, code)
        self.assertIn("preflight", _reason(out).lower())

    def test_finish_does_not_authorize_rewriting_or_destroying_the_tree(self) -> None:
        """Publishing the attested diff is not the same as changing it.

        Each of these stops for its own reason -- the destructive ones are
        caught by the shared-repository prompt before workflow entry is even
        asked. What matters here is the one thing they must never be: silently
        approved as this session's publication.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))

            for command in ("git clean -xfd", "git reset --hard HEAD~1", "git rm -r ."):
                with self.subTest(command=command):
                    code, out = self._decide(project, command)
                    self.assertEqual(0, code)
                    if command == "git clean -xfd" and not out:
                        continue  # Native permissions decide; this is not an explicit allow.
                    self.assertNotEqual("", out, "the call must not pass unremarked")
                    self.assertNotIn("a successful finish", _reason(out))

    def test_a_run_that_did_not_finish_still_refuses_the_commit(self) -> None:
        """Only `completed` proves a finish passed; `failed` is the same hook losing.

        A failed finish's run is now offered back for repair, but when that
        resume is refused the commit stays a hard refusal -- never an operator
        note that allow rules would let through.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp), state="failed")
            code, out = self._decide(project, "git commit -m subject")

        self.assertEqual(0, code)
        self.assertEqual("deny", json.loads(out)["hookSpecificOutput"]["permissionDecision"])
        self.assertNotIn("a successful finish", _reason(out))

    def test_a_session_that_finished_twice_can_still_publish(self) -> None:
        """One session finishes several runs in a repository over a day's work.

        The allowance asked the resolver for the session's completed run, and
        that resolver answers only when exactly one run matches, because for an
        active claim "which run am I under" must never be guessed. A second
        finish therefore made the answer ambiguous and silently withdrew the
        allowance: the first publication of the day went through and every one
        after it was refused, which reads as the gate breaking at random.

        Which completed run is irrelevant here. The question is whether this
        session finished work in this project, and a second attested finish is
        more evidence of that, not less.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp), finishes=2)

            code, out = self._decide(project, "git push origin work")

        self.assertEqual(0, code)
        self.assertIn("a successful finish", _reason(out))

    def test_codex_publishes_on_its_own_finish_too(self) -> None:
        """codex_pretool_gate.py runs this module, so the fix is one fix.

        The runtime is part of the binding, so a Codex session resolves its own
        completed runs and not a Claude session's. What must not differ is the
        rule: finishing twice cannot withdraw the allowance in either runtime.
        """

        with patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}):
            with tempfile.TemporaryDirectory() as tmp:
                project = _opt_in_project(Path(tmp))
                session = {"runtime": "codex", "session_id": self.SESSION}
                for _ in range(2):
                    _write_preflight(project, self.SESSION, runtime="codex")
                    evidence = resolve_runtime_evidence(project, session)
                    assert evidence is not None
                    transition_run(project, evidence, "completed")
                _require_linked_worktree(project, linked=True)
                policy = project / gate.WORKTREE_POLICY_PATH
                declared = json.loads(policy.read_text(encoding="utf-8"))
                declared["require_workflow_entry"] = True
                policy.write_text(json.dumps(declared), encoding="utf-8")

                _attest_finished_publication(project, evidence)
                code, out = self._decide(project, "git push origin work")

        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_finish_covers_explicit_draft_publication_without_other_release_edits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))
            command = "gh release edit v26.44.0 --repo owner/repo --draft=false --latest"
            code, out = self._decide(project, command)
            self.assertEqual(0, code)
            self.assertIn("a successful finish", _reason(out))
            for changed in (
                command.replace("--draft=false", "--draft=true"),
                command + " --tag other",
                command.replace(" --repo owner/repo", ""),
            ):
                with self.subTest(command=changed):
                    code, out = self._decide(project, changed)
                    self.assertEqual(0, code)
                    self.assertIn("unknown", _reason(out))

    def test_finish_opens_the_pull_request_for_the_branch_it_attested(self) -> None:
        """Only `git` counted, so the PR needed a whole second `start`.

        The push and the pull request publish one attested branch; refusing the
        second half sent a session back through start, route, gates, review and
        finish for work the first run had already attested -- the detour this
        allowance exists to remove.

        Reading the result needs nothing from the allowance: `gh pr view` is
        already classified read-only and takes the fast path, which is why it
        is not in the publication set.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))

            code, out = self._decide(project, "gh pr create --fill --base main")
            read_code, read_out = self._decide(project, "gh pr view 166")

        self.assertEqual(0, code)
        self.assertIn("a successful finish", _reason(out))
        self.assertEqual(0, read_code)
        self.assertEqual("", read_out)

    def test_finish_opens_a_pr_through_the_declared_project_tool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))
            self._declare_pr_command(project)
            _attest_finished_publication(project, gate.finished_session_evidence(project, self.SESSION))

            code, out = self._decide(
                project,
                "python3 tools/bitbucket_pr/create_pr.py --source work --dest develop",
            )

        self.assertEqual(0, code)
        self.assertIn("a successful finish", _reason(out))

    def test_finish_allows_push_and_declared_pr_as_one_publication_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))
            self._declare_pr_command(project)
            _attest_finished_publication(project, gate.finished_session_evidence(project, self.SESSION))

            code, out = self._decide(
                project,
                "git push origin work && python3 tools/bitbucket_pr/create_pr.py "
                "--source work --dest develop",
            )

        self.assertEqual(0, code)
        self.assertIn("a successful finish", _reason(out))

    def test_declared_pr_check_after_finish_is_admitted_by_that_finish(self) -> None:
        """Observed refused as an unknown effect after finish, so the agent
        hand-wrote the provider API call instead of using the project script."""

        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))
            policy = project / gate.WORKTREE_POLICY_PATH
            declared = json.loads(policy.read_text(encoding="utf-8"))
            declared["publication_commands"] = [
                {"argv_prefix": ["python3", "tools/bitbucket_pr/create_pr.py"],
                 "publishes": True},
                {"argv_prefix": ["python3", "tools/bitbucket_pr/create_pr.py", "--check"],
                 "publishes": False},
            ]
            policy.write_text(json.dumps(declared), encoding="utf-8")
            _attest_finished_publication(
                project, gate.finished_session_evidence(project, self.SESSION),
            )

            code, out = self._decide(project, "python3 tools/bitbucket_pr/create_pr.py --check")

        self.assertEqual(0, code)
        decision = json.loads(out)["hookSpecificOutput"]
        self.assertEqual("allow", decision["permissionDecision"])
        self.assertIn("a successful finish", decision["permissionDecisionReason"])

    def test_declared_pr_check_after_finish_still_needs_its_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))
            self._declare_pr_command(project)

            code, out = self._decide(project, "python3 tools/bitbucket_pr/create_pr.py --check")

        self.assertEqual(0, code)
        self.assertNotEqual("", out)

    def test_unknown_effect_without_a_finished_run_keeps_the_route_remedy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))

            code, out = self._decide(project, "python3 tools/bitbucket_pr/create_pr.py --check")

        self.assertEqual(0, code)
        self.assertIn("Moru command effect: unknown", _reason(out))
        self.assertNotIn("without another workflow start", _reason(out))
        self.assertIn("Enter its scoped writable route once", _reason(out))

    def test_adb_install_after_finish_requires_a_new_verification_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))

            code, out = self._decide(project, "adb -s device-serial install -r app.apk")

        self.assertEqual(0, code)
        self.assertIn("run the workflow start hook", _reason(out))
        self.assertNotIn("Moru command effect: unknown", _reason(out))

    def test_finish_does_not_authorize_an_undeclared_python_tool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))

            code, out = self._decide(project, "python3 tools/custom_publish.py")

        self.assertEqual(0, code)
        self.assertNotEqual("", out)
        self.assertNotIn("a successful finish", _reason(out))

    def test_finish_does_not_authorize_deleting_or_unrelated_api_writes(self) -> None:
        """Publication authority is not arbitrary mutation.

        Each of these is a separate authority the lifecycle names separately,
        and none of them is the publication of the diff a finish attested.
        An admitted `gh pr merge` is (test_claude_pretool_merge_and_loops);
        `--admin` is not.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))

            for command in (
                "gh pr merge 166 --squash --admin",
                "gh release delete v26.09.1",
                "gh api -X POST repos/x/y/issues",
                "gh repo delete x/y",
            ):
                with self.subTest(command=command):
                    code, out = self._decide(project, command)
                    self.assertEqual(0, code)
                    self.assertNotEqual("", out, "the call must not pass unremarked")
                    self.assertNotIn("a successful finish", _reason(out))

    def test_a_pull_request_body_file_is_read_not_written(self) -> None:
        """`--body-file` names the file the body is read *from*.

        Every path argument counted as a place the command might write, so
        writing the PR body inside the worktree being published -- the obvious
        place to put it -- made the publication look like a write into that
        project and it was refused.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))

            code, out = self._decide(
                project, f"gh pr create --base main --body-file {project}/.moru/policy-pr.md"
            )

        self.assertEqual(0, code)
        self.assertIn("a successful finish", _reason(out))

    def test_a_stale_finish_does_not_publish(self) -> None:
        """An abandoned session cannot come back days later on its old finish."""

        with tempfile.TemporaryDirectory() as tmp:
            project = self._finished_project(Path(tmp))
            with patch.object(gate, "max_age_seconds", return_value=0):
                code, out = self._decide(project, "git commit -m subject")

        self.assertEqual(0, code)
        self.assertIn("preflight", _reason(out).lower())


class ReadOnlyRunCanStillEndItselfTests(unittest.TestCase):
    """A read contract must not also remove the way out of the run.

    The read denial is consulted before the bootstrap branch and exempted only
    `start`, so every other lifecycle hook was refused while a read-only run
    was active. Each of those is how such a run ends or escalates: `finish` and
    `cancel` close it, `gate` records what it found, and `fingerprint` is what
    an escalation needs before `start` will accept an intent envelope. The
    remedy the denial named therefore required commands the same denial
    refused, and the run could not be closed at all.
    """

    SESSION = "read-run"

    def _read_run(self, base: Path, command: str = "triage") -> Path:
        project = _opt_in_project(base)
        _write_preflight(project, self.SESSION, command=command)
        return project

    def _bash(self, project: Path, command: str) -> tuple[int, str]:
        return _decide(
            {
                "tool_name": "Bash",
                "cwd": str(project),
                "session_id": self.SESSION,
                "tool_input": {"command": command},
            }
        )

    def test_every_lifecycle_hook_stays_available_to_a_read_only_run(self) -> None:
        launcher = gate.stable_launcher_path()
        hooks = (
            "finish", "cancel", "gate", "gate-batch", "fingerprint",
            "checkpoint", "review", "handoff", "resume", "repair-verify",
        )
        with tempfile.TemporaryDirectory() as tmp:
            project = self._read_run(Path(tmp))

            for hook in hooks:
                with self.subTest(hook=hook):
                    code, out = self._bash(project, f"{launcher} {hook} --project {project}")
                    self.assertEqual(0, code)
                    self.assertEqual("", out, f"{hook} must not be refused by the read contract")

    def test_mailbox_exchange_precedes_start(self) -> None:
        launcher = gate.stable_launcher_path()
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project)
            command = f"{launcher} agent-mailbox receive --runtime codex --project {project}"
            self.assertEqual((0, ""), self._bash(project, command))
            self.assertEqual((0, ""), self._bash(project,
                f"{launcher} agent-mailbox send --to claude --project {project}"))
            self.assertFalse((project / ".moru/runs").exists())
            for forbidden in (
                command + " && touch changed", command + " > output",
            ):
                with self.subTest(command=forbidden), patch.dict(os.environ, _isolated_env(), clear=True):
                    self.assertEqual("defer", _decision_of(self._bash(project, forbidden)[1]))
        with tempfile.TemporaryDirectory() as tmp:
            project = self._read_run(Path(tmp))
            command = f"{launcher} agent-mailbox receive --runtime codex --project {project}"
            self.assertEqual((0, ""), self._bash(project, command))
            _, out = self._bash(project, f"{launcher} agent-mailbox send --to claude --project {project}")
            self.assertEqual("", out)

    def test_the_escalation_the_denial_names_is_reachable(self) -> None:
        """fingerprint then start is the whole escape route; both must pass."""

        launcher = gate.stable_launcher_path()
        with tempfile.TemporaryDirectory() as tmp:
            project = self._read_run(Path(tmp))

            for hook in ("fingerprint", "start"):
                with self.subTest(hook=hook):
                    code, out = self._bash(project, f"{launcher} {hook} --project {project}")
                    self.assertEqual(0, code)
                    self.assertEqual("", out)

    def test_a_read_only_run_still_refuses_an_ordinary_mutation(self) -> None:
        """The contract itself is unchanged; only its escape hatch is restored."""

        with tempfile.TemporaryDirectory() as tmp:
            project = self._read_run(Path(tmp))

            _, bash_out = self._bash(project, "echo changed > source.py")
            self.assertIn("read-only", _reason(bash_out))

            _, edit_out = _decide(
                {
                    "tool_name": "Edit",
                    "cwd": str(project),
                    "session_id": self.SESSION,
                    "tool_input": {"file_path": str(project / "source.py")},
                }
            )
            self.assertIn("read-only", _reason(edit_out))
            self.assertFalse((project / "source.py").exists())

            for command in ("git switch -c owner/task", "git checkout -b owner/task",
                            "git branch owner/task", "git branch -D main"):
                with self.subTest(command=command):
                    _, out = self._bash(project, command)
                    self.assertIn("read-only", _reason(out))


    def test_lifecycle_hook_cannot_hide_bootstrap_or_source_mutation(self) -> None:
        launcher = gate.stable_launcher_path()
        with tempfile.TemporaryDirectory() as tmp:
            project = self._read_run(Path(tmp))
            for hook in ("fingerprint", "finish", "start"):
                for separator in (";", "&&", "|", "||"):
                    for reverse in (False, True):
                        parts = [f"{launcher} {hook} --project {project}", "git worktree add ../new"]
                        if reverse:
                            parts.reverse()
                        with self.subTest(hook=hook, separator=separator, reverse=reverse):
                            _, out = self._bash(project, f" {separator} ".join(parts))
                            self.assertIn("read-only", _reason(out))
            for hook in ("skill-curate", "skill-draft", "skill-feedback", "skill-maintenance", "skill-review"):
                with self.subTest(hook=hook):
                    _, out = self._bash(project, f"{launcher} {hook} --project {project}")
                    self.assertIn("read-only", _reason(out))

    def test_direct_python_fingerprint_and_read_only_pipe_remain_available(self) -> None:
        script = Path(gate.__file__).with_name("agent-hook.py")
        launcher = gate.stable_launcher_path()
        with tempfile.TemporaryDirectory() as tmp:
            project = self._read_run(Path(tmp))
            for command in (
                f"python3 {script} fingerprint --project {project}",
                f"{launcher} fingerprint --project {project} | tail -5",
                f"{launcher} fingerprint --project {project} && {launcher} start --project {project}",
            ):
                with self.subTest(command=command):
                    _, out = self._bash(project, command)
                    self.assertEqual("", out)


    def test_output_options_never_inherit_read_run_exemption(self) -> None:
        launcher = gate.stable_launcher_path()
        script = Path(gate.__file__).with_name("agent-hook.py")
        with tempfile.TemporaryDirectory() as tmp:
            project = self._read_run(Path(tmp))
            for prefix in (str(launcher), f"python3 -B {script}"):
                for hook in ("fingerprint", "finish", "start"):
                    for output in ("--output source.py", "--output=source.py", "--out source.py"):
                        with self.subTest(prefix=prefix, hook=hook, output=output):
                            _, out = self._bash(project, f"{prefix} {hook} --project {project} {output}")
                            self.assertIn("read-only", _reason(out))
            for hook in ("fingerprint", "start"):
                _, out = self._bash(project, f"python3 -B {script} {hook} --project {project}")
                self.assertEqual("", out)
            for option in ("-c", "-m", "-i"):
                _, out = self._bash(project, f"python3 {option} {script} fingerprint --project {project}")
                self.assertIn("read-only", _reason(out))


class ProjectMemoryIsAgentWrittenTests(unittest.TestCase):
    """Local reference writes do not require a development lifecycle."""

    def _decide(self, project: Path, command: str) -> tuple[int, str]:
        return _decide({"tool_name": "Bash", "cwd": str(project), "session_id": "memory-session",
                        "tool_input": {"command": command}})

    def test_memory_writes_on_protected_main_need_no_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            launcher = gate.stable_launcher_path()
            _require_linked_worktree(project)
            for command in (
                f"{launcher} project-memory --project {project} approve 0123456789abcdef --digest d",
                f"{launcher} project-memory --project {project} capture --source note --review-on 2999-01-01",
                f"{launcher} project-memory --project {project} capture --source note "
                "--review-on 2999-01-01 --replaces 0123456789abcdef",
                f"{launcher} project-memory --project {project} retire 0123456789abcdef",
            ):
                with self.subTest(command=command):
                    code, out = self._decide(project, command)
                    self.assertEqual(0, code)
                    self.assertEqual("", out)
                    chained = self._decide(project, command + " && touch changed")[1]
                    self.assertEqual("defer", _decision_of(chained))
            self.assertFalse((project / ".moru/runs").exists())
            self.assertEqual("", self._decide(
                project, f"{launcher} project-memory --project {project} recall --scope task")[1])


if __name__ == "__main__":
    unittest.main()
