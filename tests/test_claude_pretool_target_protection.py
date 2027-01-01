"""Which project a tool call touches, and whether that project is protected.

Split from `test_claude_pretool_gate.py` because these cases share one subject
and that file had outgrown its budget. Every one of them started as a bypass:
a path named through an option value, an operand assignment, a quoted script
body, a relative spelling, a runtime variable, a space, a backslash, adjacent
quotes, text the shell computes, a command too complex to parse, a filesystem
refusal, or a notebook key nothing read. They are kept together because they
answer the same question and fail the same way when one spelling is forgotten.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from test_claude_pretool_gate import (
    gate,
    _decide,
    _decision_of,
    _opt_in_project,
    _reason,
    _require_linked_worktree,
)


class TargetProtectionTests(unittest.TestCase):
    def test_unlisted_leader_can_manage_only_its_current_primary_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            project = _opt_in_project(base / "fresh project")
            _require_linked_worktree(project)
            session = "current-leader"
            hq = project / ".moru" / "hq"
            hq.mkdir()
            owner = {"schema": 1, "kind": "leader", "state": "running", "sessionId": session}
            (hq / "owner.json").write_text(json.dumps(owner))
            subdir = project / "src"
            subdir.mkdir()
            nested = _opt_in_project(subdir / "nested")
            _require_linked_worktree(nested, linked=True)
            registry = base / "projects.json"
            cli = Path(gate.__file__).resolve().with_name("agent_sub_run.py")
            prefix = shlex.join(["python3", str(cli), "--project", str(project)])
            intake = f"printf '%s' 'task' | {prefix} intake --request-file -"
            start = f"{prefix} start --for leadreq-test --runtime codex --brief-file - <<'END'\nwork\nEND"
            close = f"{prefix} inbox-done --id leadreq-test --record-only --summary 'verified'"

            def verdict(command, cwd):
                return _decision_of(_decide({
                    "tool_name": "Bash", "cwd": str(cwd), "session_id": session,
                    "tool_input": {"command": command},
                })[1])

            with patch.dict(os.environ, {"MORU_PROJECT_REGISTRY": str(registry), "MORU_SESSION_ID": session,
                                         "MORU_PRETOOL_RUNTIME": "codex"}):
                check = f"{prefix} inbox-eligibility --id leadreq-test"
                goals = f"{prefix} inbox-goals --id leadreq-test"
                complete = goals + " --root hqrun-a --root=hqrun-b --complete"
                link = f"{prefix} inbox-revalidate --id leadreq-test --link hqrun-a:hqrun-b:{'a'*40}:{'b'*64}:subreq-f"
                verify = link.replace("inbox-revalidate", "inbox-verify-link")
                for invalid in (link + " --approved-effect git_write", verify + "; touch x",
                                link.replace("subreq-f", "../other"), f"echo x | {link}"):
                    self.assertIsNone(gate.hq_lead_effect(invalid, cwd=project))
                for rejected in (check + " --complete", check + " --id leadreq-other", goals,
                                 goals + " --complete", goals + " --more-planned --more-planned",
                                 complete + " --more-planned", complete + " --root hqrun-a",
                                 complete + " --summary x", complete.replace("hqrun-a", "../outside"),
                                 check.replace("leadreq-test", "../outside"), complete + "; touch x",
                                 f"echo x | {check}", f"{prefix} inbox-auto-done --id leadreq-test --summary x"):
                    with self.subTest(rejected=rejected):
                        self.assertIsNone(gate.hq_lead_effect(rejected, cwd=project))
                for command in (check, complete, link, verify, goals + " --more-planned", intake, start,
                                f"{prefix} status --run-id hqrun-test", close):
                    for cwd in (project, subdir):
                        with self.subTest(cwd=cwd, command=command):
                            self.assertEqual(project.resolve(), gate.hq_lead_effect(command, cwd=cwd)[1])
                            self.assertEqual("allow", verdict(command, cwd))
                    for cwd in (base, nested):
                        self.assertIsNone(gate.hq_lead_effect(command, cwd=cwd))
                        self.assertNotEqual("allow", verdict(command, cwd))
                self.assertFalse(registry.exists())
                registry.write_text('{"projects":[]}')
                self.assertEqual("allow", verdict(close, project))
                self.assertEqual("deny", verdict("touch source", project))
                # Ordinary interpreter calls may defer to the provider. They must
                # never receive the HQ exemption, including under a read-only run.
                evidence = base / "readonly.json"
                evidence.write_text(json.dumps({"route": {"command": "analysis"}, "execution_mode": {"read_only": True}}))
                for command in (close.replace("--record-only", ""), start + "\ntouch unsafe",
                                f"{prefix} start --for leadreq-test --target ../another"):
                    with self.subTest(rejected=command):
                        self.assertIsNone(gate.hq_lead_effect(command, cwd=project))
                with patch.object(gate, "session_evidence", return_value=evidence):
                    for command in (complete, start, close, close.replace("--record-only", "")):
                        self.assertEqual("deny", verdict(command, project))
                for change in ({"state": "failed"}, {"sessionId": "another"}, {"kind": "worker"}):
                    (hq / "owner.json").write_text(json.dumps({**owner, **change}))
                    self.assertIsNone(gate.hq_lead_effect(close, cwd=project))
                    self.assertNotEqual("allow", verdict(intake, project))

    def test_hq_leader_commands_keep_receipts_separate_from_checkout_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = _opt_in_project(base / "registered main")
            other = _opt_in_project(base / "other main")
            unregistered = _opt_in_project(base / "unregistered")
            ticket = _opt_in_project(base / "ticket")
            outside = base / "outside"
            outside.mkdir()
            session = "fixture-leader"
            for project, owner in ((target, session), (other, "other-leader"), (unregistered, session)):
                _require_linked_worktree(project)
                hq = project / ".moru" / "hq"
                hq.mkdir()
                (hq / "owner.json").write_text(json.dumps(
                    {"schema": 1, "kind": "leader", "state": "running", "sessionId": owner}
                ))
            _require_linked_worktree(ticket, linked=True)
            registry = base / "projects.json"
            registry.write_text(json.dumps({"projects": [{"root": str(root)} for root in (target, other, ticket)]}))
            cli = Path(gate.__file__).resolve().with_name("agent_sub_run.py")
            fake = target / "agent_sub_run.py"
            fake.write_text("pass\n")
            fake_python = target / "python3"
            fake_python.write_text("#!/bin/sh\nexit 0\n")
            fake_python.chmod(0o700)
            prefix = shlex.join(["python3", str(cli), "--project", str(target)])
            receipt = f"{prefix} inbox-done --id leadreq-test --record-only --summary 'verified; complete'"

            def verdict(command: str, cwd: Path = ticket) -> str:
                return _decision_of(_decide({
                    "tool_name": "Bash", "cwd": str(cwd), "session_id": session,
                    "tool_input": {"command": command},
                })[1])

            with patch.dict(os.environ, {
                "MORU_PROJECT_REGISTRY": str(registry), "MORU_SESSION_ID": session,
                "MORU_PRETOOL_RUNTIME": "claude",
            }):
                reads = (
                    f"{prefix} inbox",
                    f"python3 {shlex.quote(str(cli))} --project={shlex.quote(str(target))} inbox show --id leadreq-test",
                    f"{prefix} wait --for leadreq-test --timeout 0",
                )
                receipts = (
                    f"{prefix} status --run-id hqrun-test",
                    f"{prefix} status --req-id subreq-test",
                    f"{prefix} wait --run hqrun-test --timeout 0",
                    receipt,
                )
                for command in (*reads, *receipts):
                    for cwd in (ticket, outside):
                        with self.subTest(command=command, cwd=cwd):
                            self.assertEqual("allow", verdict(command, cwd))
                for command, kind in (
                    *((command, "read_only") for command in reads),
                    *((command, "hq_mark_read") for command in receipts[:-1]),
                    (receipt, "hq_close_receipt"),
                ):
                    self.assertEqual((kind, target.resolve()), gate.hq_lead_effect(command))
                self._check_record_only_cli(prefix, target, ticket, verdict)
                self._check_lead_control(prefix, cli, target, other, fake, verdict)

                for command in (
                    f"{prefix} inbox-done --id leadreq-test --direct answer",
                    f"{prefix} land --run-id hqrun-test --force",
                    f"{prefix} retire --run-id hqrun-test --replacement-commit abc",
                    f"{prefix} inbox --project={shlex.quote(str(other))}",
                    f"{prefix} inbox --pro={shlex.quote(str(other))}",
                    f"{prefix} inbox-done --id leadreq-test --summary='--record-only'",
                    f"{prefix} --project={shlex.quote(str(other))} inbox",
                    shlex.join(["python3", str(cli), "--project", str(other), "inbox"]),
                    shlex.join(["python3", str(cli), "--project", str(unregistered), "status", "--run-id", "hqrun-test"]),
                    shlex.join(["python3", str(fake), "--project", str(target), "inbox"]),
                    shlex.join([str(fake_python), str(cli), "--project", str(target), "inbox"]),
                    f"{receipt} --summary=\$(echo unexpected)",
                    f"touch {shlex.quote(str(target / 'tracked.txt'))}",
                ):
                    with self.subTest(command=command):
                        self.assertEqual("deny", verdict(command))

                for command in (
                    f"{prefix} inbox && touch {shlex.quote(str(target / 'unexpected'))}",
                    f"{receipt} > {shlex.quote(str(target / 'unexpected'))}",
                ):
                    with self.subTest(command=command):
                        self.assertIn(verdict(command), {"deny", "defer"})

                evidence = base / "readonly.json"
                evidence.write_text(json.dumps({"route": {"command": "analysis"}, "execution_mode": {"read_only": True}}))
                with patch.object(gate, "session_evidence",
                                  side_effect=lambda root, _: evidence if root == ticket.resolve() else None):
                    for command in reads:
                        self.assertEqual("allow", verdict(command))
                    for command in (*receipts, f"{prefix} land --run hqrun-test", f"{prefix} retire --run hqrun-test"):
                        self.assertEqual("deny", verdict(command))

    def test_lead_command_allows_approved_main_integration_flag(self) -> None:
        from claude_hq_lead_command import hq_lead_effect
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = _opt_in_project(base / "lead-main")
            _require_linked_worktree(target)
            hq = target / ".moru" / "hq"
            hq.mkdir()
            (hq / "owner.json").write_text(json.dumps(
                {"schema": 1, "kind": "leader", "state": "running", "sessionId": "lead-1"}
            ))
            registry = base / "projects.json"
            registry.write_text(json.dumps({"projects": [{"root": str(target)}]}))
            cli = Path(gate.__file__).resolve().with_name("agent_sub_run.py")
            prefix = shlex.join(["python3", str(cli), "--project", str(target)])
            start_cmd = (
                f"{prefix} start --for leadreq-1 --runtime codex "
                "--requested-effect git_write --approved-effect git_write "
                "--approved-main-integration --brief-file - <<'EOF'\nfix and land\nEOF"
            )
            followup_cmd = (
                f"{prefix} followup --run hqrun-1 "
                "--requested-effect git_write --approved-effect git_write "
                "--approved-main-integration --brief-file - <<'EOF'\nland it\nEOF"
            )
            with patch.dict(os.environ, {"MORU_PROJECT_REGISTRY": str(registry), "MORU_SESSION_ID": "lead-1"}):
                self.assertEqual(("hq_lead_control", target.resolve()), hq_lead_effect(start_cmd))
                self.assertEqual(("hq_lead_control", target.resolve()), hq_lead_effect(followup_cmd))

    def test_a_leader_with_an_open_read_run_is_told_to_close_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = _opt_in_project(base / "lead main")
            _require_linked_worktree(target)
            hq = target / ".moru" / "hq"
            hq.mkdir()
            (hq / "owner.json").write_text(json.dumps(
                {"schema": 1, "kind": "leader", "state": "running", "sessionId": "fixture-leader"}
            ))
            registry = base / "projects.json"
            registry.write_text(json.dumps({"projects": [{"root": str(target)}]}))
            evidence = base / "readonly.json"
            evidence.write_text(json.dumps(
                {"route": {"command": "analysis", "gates": []}, "execution_mode": {"read_only": True}}
            ))
            cli = Path(gate.__file__).resolve().with_name("agent_sub_run.py")
            prefix = shlex.join(["python3", str(cli), "--project", str(target)])
            intake = f"{prefix} intake --request-file - <<'EOF'\nfix it\nEOF"

            def decide(command: str) -> str:
                return _decide({
                    "tool_name": "Bash", "cwd": str(target), "session_id": "fixture-leader",
                    "tool_input": {"command": command},
                })[1]

            environment = {"MORU_PROJECT_REGISTRY": str(registry), "MORU_PRETOOL_RUNTIME": "claude"}
            with patch.object(gate, "session_evidence", return_value=evidence):
                with patch.dict(os.environ, {**environment, "MORU_SESSION_ID": "fixture-leader"}):
                    out = decide(intake)
                    self.assertEqual("deny", _decision_of(out))
                    reason = _reason(out)
                    self.assertNotIn("start an authorized writable", reason)
                    self.assertNotIn("moru-hook start", reason)
                    exits = [part for part in reason.split("`") if " --evidence " in part]
                    self.assertEqual(["finish", "cancel"], [shlex.split(part)[1] for part in exits])
                    for command in exits:
                        with self.subTest(command=command):
                            command = command.replace('"<reason>"', "'closing the read run'")
                            answer = decide(command)
                            self.assertNotEqual("deny", _decision_of(answer), command + "\n" + answer)
                    # The guidance changed, not the contract: writes stay refused.
                    self.assertEqual("deny", _decision_of(decide(f"touch {shlex.quote(str(target / 'a'))}")))
                for other in ({}, {"MORU_SESSION_ID": "another-session"}):
                    with self.subTest(env=other), patch.dict(os.environ, {**environment, **other}):
                        if not other:
                            os.environ.pop("MORU_SESSION_ID", None)
                        self.assertNotEqual("allow", _decision_of(decide(intake)))
                        out = decide(f"touch {shlex.quote(str(target / 'a'))}")
                        self.assertEqual("deny", _decision_of(out))
                        self.assertIn("start an authorized writable", _reason(out))
                        self.assertNotIn(" cancel ", _reason(out))

    def _check_cleanup_start(self, prefix, target, other, verdict):
        start = (f"{prefix} start --for leadreq-test --runtime codex --target {shlex.quote(str(other))} "
                 "--requested-effect destructive --approved-effect destructive --approved-discard ")
        brief = " --brief-file - <<'END'\ncleanup\nEND"
        one = start + "hq-subreq-one"
        scoped = start.replace("--approved-discard ", "--command cleanup --approved-path ") + "'/Users/test/.gradle/caches'"
        self.assertEqual(("hq_lead_control", target.resolve()), gate.hq_lead_effect(scoped + brief))
        for bad in (scoped + " --approved-path /tmp", scoped + " --approved-discard hq-subreq-one",
                    scoped.replace("/caches", "/../caches"), scoped.replace("--command cleanup", "--command build"),
                    scoped.replace("--approved-effect destructive", "--approved-effect read")):
            self.assertIsNone(gate.hq_lead_effect(bad + brief))
        many = one + " --approved-discard hq-subreq-two"
        local = (f"{prefix} start --for leadreq-test --runtime codex --model gpt-6.3-astra "
                 f"--target {shlex.quote(str(other))} --no-madang-ticket --requested-effect destructive "
                 "--approved-effect destructive --approved-discard hq-subreq-one --approved-discard hq-subreq-two")
        for command in (one + brief, many + brief, many + " --command cleanup --isolation worktree" + brief,
                        local + brief, local.replace("--model gpt-6.3-astra ", "") + brief,
                        local.replace("--no-madang-ticket ", "") + brief):
            with self.subTest(command=command):
                self.assertEqual(("hq_lead_control", target.resolve()), gate.hq_lead_effect(command))
                self.assertEqual("allow", verdict(command, target))
        invalid = [
            local.replace("gpt-6.3-astra", "gpt-6.2-sol"), local + " --model gpt-6.3-astra",
            local + " --no-madang-ticket", local.replace("--no-madang-ticket", "--no-madang-ticket=false"),
            local.replace("--no-madang-ticket", "--madang-ticket"),
            local.replace("--approved-effect destructive", "--approved-effect git_write"),
            local.replace("hq-subreq-two", "../hq-subreq-two"),
            *(start + name for name in ("/tmp/task", "../hq-subreq-a", "hq-subreq-a/b", "main",
                                        "hq-subreq-*", "hq-subreq-$NAME", "hq-subreq-$(id)", "'hq-subreq-*'")),
            one + " --approved-discard ../other", one + " --command feature", one + " --terminal",
            one + " --isolation shared", one + " --approved-effect destructive", one + " --allow-raw-agents",
            one.replace(" start ", " followup "), one.replace("--for leadreq-test ", ""),
            one.replace(str(other), str(other / ".." / other.name)),
            one.replace("--approved-effect destructive ", ""),
            one.replace("--requested-effect destructive", "--requested-effect git_write"),
            one.replace("--approved-effect destructive", "--approved-effect git_write"),
        ]
        for command in invalid:
            with self.subTest(command=command):
                self.assertIsNone(gate.hq_lead_effect(command + brief))
                self.assertNotEqual("allow", verdict(command + brief, target))

    def _check_lead_control(self, prefix, cli, target, other, fake, verdict):
        self._check_cleanup_start(prefix, target, other, verdict)
        intake = f"{prefix} intake --request-file -"
        start = f"{prefix} start --for leadreq-test --runtime codex --brief-file -"
        body = "fix it; `not run` $(not run) > nothing\n"
        heredoc = f" <<'EOF'\n{body}EOF"
        allowed = (
            intake + heredoc,
            f"{prefix} intake --request-file=- --title 'short title' <<\"EOF\"\n{body}EOF\n",
            f"printf '%s\\n' 'fix (this); # now\nsecond line' | {intake}",
            f"echo 'fix it' | {intake}",
            start + heredoc,
            f"{start} --task-kind ops --command test{heredoc}",
            f"{start} --task-kind explore{heredoc}",
            f"{start} --task-kind review{heredoc}",
            *(f"{start} --effort {level}{heredoc}" for level in ("low", "medium", "high", "xhigh")),
            f"{start} --effort=high{heredoc}",
            f"printf '%s' 'brief' | {start} --approved-effect external_write --requested-effect external_write",
            f"{prefix} start --for leadreq-test --runtime codex --brief-file note",
            f"{prefix} followup --run hqrun-test --brief-file -{heredoc}",
            f"{prefix} followup --run hqrun-test --runtime agy --brief-file -{heredoc}",
            f"{prefix} delegate --for leadreq-test --to web --brief-file - --runtime claude{heredoc}",
            f"{prefix} hand --for leadreq-test --session s1 --brief-file -{heredoc}",
            f"{prefix} stop --run hqrun-test",
            f"{prefix} start --for leadreq-test --runtime codex --brief-file note --target {shlex.quote(str(other))}",
            f"{prefix} start --for leadreq-test --brief-file - --target=/another{heredoc}",
            *(f"{prefix} {action} {selector}" for action in ("land", "retire")
              for selector in ("--run hqrun-test", "--run-id hqrun-test", "--run-id=hqrun-test")),
            f"{prefix} land --run=hqrun-test --commit --keep-worktree",
            f"{prefix} land --run-id hqrun-test --commit",
            f"{prefix} land --run-id hqrun-test --commit --message 'fix(web): keep (both) paths'",
        )
        for command in allowed:
            with self.subTest(command=command):
                self.assertEqual(("hq_lead_control", target.resolve()), gate.hq_lead_effect(command))
                # From the leader's own folder the delegate-only gate judges it too.
                for cwd in (None, target):
                    self.assertEqual("allow", verdict(command) if cwd is None else verdict(command, cwd))

        def moved(command, project):
            return command.replace(shlex.quote(str(target)), shlex.quote(str(project)))

        followup = f"{prefix} followup --run hqrun-test --brief-file -"
        rejected = [moved(command, other) for command in (intake + heredoc, start + heredoc, followup + heredoc)]
        rejected.extend(f"{start} {extra}{heredoc}" for extra in (
            "--effort", "--effort=", "--effort max", "--effort=unknown", "--effor high",
            "--effort high --allow-raw-agents", "--effort high --approved-effect unknown",
        ))
        rejected.append(f"{followup} --effort high{heredoc}")
        rejected.extend(f"{followup} --runtime {value}{heredoc}" for value in (
            "unknown", "agy --allow-raw-agents", "codex --target /another", "claude && touch unexpected",
        ))
        for action in ("land", "retire"):
            base = f"{prefix} {action} --run hqrun-test"
            rejected.extend((moved(base, other), f"{prefix} {action}", f"{prefix} {action} --run ../other",
                             f"{prefix} {action} --ru hqrun-test", f"echo x | {base}"))
            rejected.extend(f"{base} {extra}" for extra in (
                "--force", "--keep-worktree", "--replacement-commit abc", "--run-id other",
                "--target /tmp", "&& touch x", "> output"))
        for base in (intake, start, followup):
            rejected += (
                f"{base} <<EOF\n$(touch x)\nEOF",
                f"{base} <<EOF\nE\\\nOF\ntouch x\nEOF",
                f"{base}{heredoc}\ntouch x",
                f"{base} <<'EOF'\nbody\nEOF\ntouch x\nEOF",
                f"{base} # <<'EOF'\ntouch x\nEOF",
                f"{base} --title #<<'EOF'\ntouch x\nEOF",
                f"{base} <<'EOF' \\\n; touch x\nbody\nEOF",
                f"{base} > out <<'EOF'\nbody\nEOF",
                f"{base} && touch x <<'EOF'\nbody\nEOF",
                f"{base}; touch x",
                f"echo \"$(touch x)\" | {base}",
                f"echo `touch x` | {base}",
                f"echo $HOME | {base}",
                f"cat secret | {base}",
                f"printf -v 'a[$(touch x)]' y | {base}",
                f"printf '%d' 'a[$(touch x)]' | {base}",
                f"echo a | tee out | {base}",
                f"echo a > out | {base}",
                f"echo a | {base} > out",
                f"echo a | {base} | sh",
                f"echo a; touch x | {base}",
                f"echo a # '\ntouch x\n' | {base}",
                f"echo a | {base} --unknown x",
                f"echo a | {base} --project {shlex.quote(str(other))}",
            )
        rejected += (
            f"{prefix} start --for leadreq-test --runtime codex --brief-file note --target ../other",
            f"{prefix} start --for leadreq-test --brief-file note --target /a --target /b",
            f"{prefix} start --for leadreq-test --brief-file note --target /a && touch x",
            f"{prefix} start --for leadreq-test --brief-file note --target",
            f"{prefix} intake --request-file note --target /a",
            f"{prefix} start --for leadreq-test --runtime codex --brief-file note --allow-raw-agents",
            f"{prefix} start --runtime shell --brief-file note",
            f"{prefix} stop --run hqrun-test --wait 1",
            f"{prefix} stop --run #'\ntouch x\n'",
            f"{prefix} preflight --brief-file -{heredoc}",
            f"{prefix} kill --pid 1",
            f"{prefix} land --run-id hqrun-test --message '--commit'",
            f"{prefix} land --run-id hqrun-test --commit && git push",
            f"{prefix} land --run-id ../other --commit",
            f"{prefix} land --run a --run-id b --commit",
            f"{prefix} land --commit",
            f"{prefix} retire --run a --commit",
            f"echo a | {prefix} inbox",
            shlex.join(["python3", str(fake), "--project", str(target), "intake", "--request-file", "note"]),
        )
        for command in rejected:
            with self.subTest(command=command):
                self.assertIsNone(gate.hq_lead_effect(command))
                self.assertIn(verdict(command), {"deny", "defer", "ask"})

        hq = target / ".moru" / "hq" / "owner.json"
        owner = hq.read_text()
        for replacement in (owner.replace("fixture-leader", "someone-else"), None):
            if replacement is None:
                hq.unlink()
            else:
                hq.write_text(replacement)
            for command in (intake + heredoc, start + heredoc, f"{start} --effort high{heredoc}",
                            followup + heredoc, f"echo a | {intake}"):
                with self.subTest(command=command, owner=replacement):
                    self.assertIsNone(gate.hq_lead_effect(command))
                    # A pipe outside the proof is left to the runtime's own permission flow.
                    self.assertIn(verdict(command), {"deny", "defer"} if "|" in command else {"deny"})
        hq.write_text(owner)

    def _check_record_only_cli(self, prefix, target, ticket, verdict):
        hq = target / ".moru" / "hq"
        inbox = hq / "lead-inbox"
        inbox.mkdir()
        request = inbox / "leadreq-test.json"
        request.write_text(json.dumps({"id": "leadreq-test", "request": "fixture work"}))
        receipt = inbox / "leadreq-test.done.json"
        close = f"{prefix} inbox-done --id leadreq-test --record-only --summary 'verified; complete'"

        def invoke(command, code, error=""):
            self.assertEqual("allow", verdict(command))
            result = subprocess.run(shlex.split(command), cwd=ticket, capture_output=True, text=True, timeout=10)
            self.assertEqual(code, result.returncode, result.stderr)
            if error:
                self.assertIn(error, result.stderr)
            return result.stdout

        invoke(close, 1, "not handed out")
        self.assertFalse(receipt.exists())
        run_id = "hqrun-test"
        checkout = target / ".moru" / "worktrees" / "hq-subreq-test"
        checkout.mkdir(parents=True)
        canary = checkout / "work.txt"
        canary.write_text("keep this file\n")
        record = hq / "sub-requests" / "subreq-test.processed.json"
        record.parent.mkdir()
        record.write_text(json.dumps({"inboxId": "leadreq-test", "runId": run_id,
                                      "workDir": str(checkout), "isolation": "worktree"}))
        status = hq / "runs" / run_id / "status.json"
        status.parent.mkdir(parents=True)
        status.write_text(json.dumps({"runId": run_id, "state": "done", "closeout": "unverified"}))
        invoke(close, 1, "have not delivered yet")
        self.assertFalse(receipt.exists())

        status.write_text(json.dumps({"runId": run_id, "state": "done", "closeout": "finished"}))
        before = {path: path.read_bytes() for path in target.rglob("*") if path.is_file()}
        incompatible = f"{close} --keep-checkout '{run_id}: preserve'"
        self.assertEqual("deny", verdict(incompatible))
        invalid = subprocess.run(shlex.split(incompatible), cwd=ticket, capture_output=True, text=True, timeout=10)
        self.assertEqual(2, invalid.returncode, invalid.stderr)
        self.assertIn("--keep-checkout", invalid.stderr)
        self.assertFalse(receipt.exists())

        proof = {"version": 1, "pairs": [], "checks": [{"name": "Phone", "result": "skipped"}]}
        feed = "printf '%s' '" + json.dumps(proof) + "' | "
        command = feed + close + " --proof-file -"
        self.assertEqual("allow", verdict(command))
        self.assertEqual("allow", verdict(close + " --proof-file - <<'JSON'\n" + json.dumps(proof) + "\nJSON"))
        for denied in (command.replace("--record-only", ""), command + " --keep-checkout x",
                       feed + close, feed + close + " --proof-file /tmp/x", "cat file | " + close + " --proof-file -",
                       command + " && touch x", command + " --proof-file -"):
            self.assertIsNone(gate.hq_lead_effect(denied), denied)
            self.assertIn(verdict(denied), {"deny", "defer"}, denied)
        proc = subprocess.run(shlex.split(close + " --proof-file -"), input=json.dumps(proof), cwd=ticket,
                              capture_output=True, text=True, timeout=10)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual(proof, json.loads(receipt.read_bytes())["proof"])
        result = json.loads(proc.stdout)
        original = receipt.read_bytes()
        self.assertEqual("done", result["state"])
        self.assertEqual("verified; complete", json.loads(original)["summary"])
        self.assertEqual({"runs": [run_id], "sessions": []}, result["delegation"])
        # Closing only inspects a checkout; HQ owns its retirement.
        self.assertFalse(any(row["worktreeRemoved"] for row in json.loads(original).get("checkouts", [])))
        invoke(close, 1, "already closed")
        self.assertEqual(original, receipt.read_bytes())
        self.assertEqual(before, {path: path.read_bytes() for path in target.rglob("*")
                                  if path.is_file() and path != receipt})

    def test_sibling_checkout_rename_is_owned_by_source_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            (workspace / ".moru").mkdir(parents=True)
            (workspace / "AGENTS.md").write_text("uses moru-hook\n", encoding="utf-8")
            source = _opt_in_project(workspace)
            (source / ".git").mkdir()
            destination = workspace / "renamed"

            self.assertEqual(
                [source.resolve()],
                gate.bash_target_project_roots(["mv", str(source), str(destination)], source),
            )
            self.assertEqual(
                [source.resolve(), workspace.resolve()],
                gate.bash_target_project_roots(
                    ["mv", str(source / "child"), str(destination)], source
                ),
            )

    def test_observed_inventory_and_process_reads_need_no_run_in_main(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp) / "protected")
            _require_linked_worktree(project)
            commands = (
                "rg --files src -g '*.tsx' -g '*.ts' -0 | xargs -0 wc -l | sort -nr | head -35",
                f"ps -p 13527 -o pid=,command= && ls -d .next/dev && cat {ROOT}/AGENTS.md",
            )
            for command in commands:
                with self.subTest(command=command):
                    code, out = _decide({
                        "tool_name": "Bash", "cwd": str(project), "session_id": "read-inventory",
                        "tool_input": {"command": command},
                    })
                    self.assertEqual((0, ""), (code, out))
            for command in ("rg --files -0 | xargs -0 rm", "ps -p 13527 > processes"):
                code, out = _decide({
                    "tool_name": "Bash", "cwd": str(project), "session_id": "read-inventory",
                    "tool_input": {"command": command},
                })
                self.assertEqual(0, code)
                self.assertIn("worktree gate", _reason(out))

    def test_direct_start_judges_target_policy_not_shared_rules_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp) / "product")
            _require_linked_worktree(project, linked=True)
            command = f"{ROOT}/scripts/agent-hook.py start --project {project} --rules {ROOT}"
            original = gate.worktree_denial
            # The stub accepts whatever cause and remedy the caller supplies: a
            # start now names both, and the question here is only which root
            # the gate is asked about.
            with patch.object(gate, "worktree_denial", side_effect=lambda root, *cause, **remedy:
                              "shared root is protected" if root == ROOT else original(root)):
                code, out = _decide({
                    "tool_name": "Bash", "cwd": str(project), "session_id": "direct-start",
                    "tool_input": {"command": command},
                })
            self.assertEqual((0, ""), (code, out))

    def test_start_uses_the_same_project_as_argparse_from_another_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = _opt_in_project(base / "source")
            target = _opt_in_project(base / "derived")
            _require_linked_worktree(source)
            (target / ".git").mkdir()
            launcher = ROOT / "scripts/agent-hook.py"
            for command, expected in (
                (f"{launcher} start --project {target}", "allow"),
                (f"{launcher} start --project={target}", "allow"),
                (f"{launcher} start --project={target} --project={source}", "deny"),
                (f"git -C {target} commit -m setup", "deny"),
                (f"git -C {target} push origin main", "deny"),
            ):
                with self.subTest(command=command), patch.dict(os.environ, {
                    "MORU_PRETOOL_RUNTIME": "antigravity", "MORU_STATE_HOME": str(base / "state")
                }):
                    _, out = _decide({"tool_name": "Bash", "cwd": str(source),
                                      "session_id": "derived-project", "tool_input": {"command": command}})
                    self.assertEqual(expected, _decision_of(out))

    def test_a_write_named_by_absolute_path_reaches_the_protected_checkout(
        self,
    ) -> None:
        """Bash is judged by its directory, which a named path steps around.

        Running from an unprotected directory found no project at the effective
        cwd and returned allow, so `cd /tmp && touch <protected>/file` wrote
        into the checkout the gate exists to protect. `path_arguments` was
        written for this and never called.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp) / "protected")
            _require_linked_worktree(project)
            outside = Path(tmp) / "outside"
            outside.mkdir()
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(outside),
                    "session_id": "s",
                    "tool_input": {"command": f"touch {project}/newfile"},
                }
            )

        self.assertEqual(0, code)
        self.assertIn("worktree gate", _reason(out))
    def test_a_named_target_is_found_however_the_command_spells_it(self) -> None:
        """A path is a target wherever it sits in the token, not only at its head.

        Reading only tokens that begin with a slash missed an option's value,
        an operand assignment, an interpreter's quoted script, and any relative
        spelling; each of those wrote into the protected checkout.
        """

        forms = [
            "git diff --output={target}/f",
            "dd if=/dev/zero of={target}/f",
            "sh -c 'touch {target}/f'",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp) / "protected")
            _require_linked_worktree(project)
            outside = Path(tmp) / "outside"
            outside.mkdir()
            for form in forms:
                command = form.format(target=project)
                code, out = _decide(
                    {
                        "tool_name": "Bash",
                        "cwd": str(outside),
                        "session_id": "s",
                        "tool_input": {"command": command},
                    }
                )
                self.assertEqual(0, code, command)
                self.assertIn("worktree gate", _reason(out), command)

            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(outside),
                    "session_id": "s",
                    "tool_input": {"command": "touch ../protected/proj/f"},
                }
            )

        self.assertEqual(0, code)
        self.assertIn("worktree gate", _reason(out))
    def test_a_target_named_through_a_variable_is_still_the_target(self) -> None:
        """The shell will expand it, so reading it unexpanded found no path."""

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp) / "protected")
            _require_linked_worktree(project)
            outside = Path(tmp) / "outside"
            outside.mkdir()
            with patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(project)}):
                for command in (
                    "touch $CLAUDE_PROJECT_DIR/should-not-write",
                    "touch ${CLAUDE_PROJECT_DIR}/should-not-write",
                ):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(outside),
                            "session_id": "s",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code, command)
                    self.assertIn("worktree gate", _reason(out), command)
    def test_a_protected_path_containing_a_space_is_not_truncated(self) -> None:
        """Quoting is what carries the space, and matching stopped at it."""

        newline = chr(10)
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp) / "protected space")
            _require_linked_worktree(project)
            outside = Path(tmp) / "outside"
            outside.mkdir()
            for command in (
                f'touch "{project}/should-not-write"',
                f"sh -c 'touch \"{project}/should-not-write\"'",
                f"python3 - <<'E'{newline}open('{project}/x','w'){newline}E",
            ):
                code, out = _decide(
                    {
                        "tool_name": "Bash",
                        "cwd": str(outside),
                        "session_id": "s",
                        "tool_input": {"command": command},
                    }
                )
                self.assertEqual(0, code, command)
                self.assertIn("worktree gate", _reason(out), command)
    def test_a_notebook_edit_declares_its_target_like_every_other_edit(self) -> None:
        """NotebookEdit names `notebook_path`; only `file_path` was read.

        The tool was gated but its target was invisible, so a notebook inside a
        protected checkout was judged by the working directory alone.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp) / "protected")
            _require_linked_worktree(project)
            outside = Path(tmp) / "outside"
            outside.mkdir()
            code, out = _decide(
                {
                    "tool_name": "NotebookEdit",
                    "cwd": str(outside),
                    "session_id": "s",
                    "tool_input": {"notebook_path": f"{project}/analysis.ipynb"},
                }
            )

        self.assertEqual(0, code)
        self.assertIn("worktree gate", _reason(out))
    def test_a_declared_dry_run_of_the_installer_only_reads_its_target(self) -> None:
        """`--target` names the project; `--dry-run` says nothing is written.

        Every path argument counted as somewhere the command might write, so
        checking another project's hooks was refused as a write into it -- by
        the run that had declared, in the same command, that it would write
        nothing. The declaration has to be in the command's own text, and it
        has to be the Moru installer: a script named the same thing elsewhere
        proves nothing and keeps every path it names.
        """

        launcher = str(gate.stable_launcher_path())
        with tempfile.TemporaryDirectory() as tmp:
            target = _opt_in_project(Path(tmp) / "protected")
            _require_linked_worktree(target)
            outside = Path(tmp) / "outside"
            outside.mkdir()

            owned = [target.resolve()]
            planted = Path(tmp) / "setup-agent-hooks.py"
            planted.write_text("print('hi')\n", encoding="utf-8")
            for command, expected in (
                (f"{launcher} setup-agent-hooks --dry-run --target {target}", []),
                (f"{launcher} setup-agent-hooks --check --target={target}", []),
                (f"{launcher} setup-agent-hooks --target {target}", owned),
                (f"/usr/bin/python3 {planted} --dry-run --target {target}", owned),
            ):
                with self.subTest(command=command):
                    self.assertEqual(
                        expected,
                        gate.bash_target_project_roots(command.split(), outside),
                    )

    def test_running_the_hq_lead_cli_reads_it_and_writes_only_its_project(self) -> None:
        """HQ owners close requests with `python3 <Moru>/scripts/agent_sub_run.py --project <p> inbox-done`.

        The script's own path in the protected shared checkout counted as a write into Moru, so every Claude owner was
        refused when it closed a request. Running it reads it; `--project` stays a write target, and a script named the
        same elsewhere proves nothing and keeps every path it names.
        """

        cli = Path(gate.__file__).resolve().parent / "agent_sub_run.py"
        with tempfile.TemporaryDirectory() as tmp:
            target = _opt_in_project(Path(tmp) / "protected")
            _require_linked_worktree(target)
            outside = Path(tmp) / "outside"
            outside.mkdir()
            planted = target / "scripts" / "agent_sub_run.py"
            planted.parent.mkdir()
            planted.write_text("print('hi')\n", encoding="utf-8")
            owned = [target.resolve()]
            for command, expected in (
                (f"python3 {cli} --project {outside} inbox-done --id leadreq-1 --summary done", []),
                (f"python3 {cli} --project {target} inbox-done --id leadreq-1", owned),
                (f"python3 {planted} --project {outside} inbox", owned),
            ):
                with self.subTest(command=command):
                    self.assertEqual(expected, gate.bash_target_project_roots(command.split(), outside))
            moru = gate._owning_project(cli)
            if moru is not None:
                self.assertIn(moru, gate.bash_target_project_roots(["touch", str(cli)], outside))

    def test_moru_control_new_project_asks_permission_instead_of_hard_denying(self) -> None:
        """Trusted `moru-control new-project` reads its own script and asks the operator instead of hard-denying."""
        import io
        import json
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            control = _opt_in_project(root / "moru-control")
            _require_linked_worktree(control)
            (control / "bin").mkdir()
            (control / "src").mkdir()
            cli = control / "bin" / "moru-control.mjs"
            cli.write_text("// real cli\n", encoding="utf-8")
            (control / "src" / "hq-new-project.mjs").write_text("// helper\n", encoding="utf-8")
            (control / "package.json").write_text('{"name":"moru-control"}\n', encoding="utf-8")

            hq = _opt_in_project(root / "moru-core")
            _require_linked_worktree(hq)
            outside = root / "outside"
            outside.mkdir()

            # 1) Running bin/moru-control.mjs reads it rather than treating moru-control as a write target.
            cmd_tokens = ["node", str(cli), "new-project", "--hq-dir", str(outside), "--name", "demo-app", "--request", "hi"]
            self.assertEqual([], gate.bash_target_project_roots(cmd_tokens, outside))

            # 2) On Claude/AGY, a trusted single `new-project` command asks the user instead of hard-denying.
            payload = {
                "tool_name": "Bash",
                "cwd": str(hq),
                "session_id": "sess-new-project-ask",
                "tool_input": {"command": f"node {cli} new-project --hq-dir {hq} --name demo-app --request hi"},
            }
            out = io.StringIO()
            with redirect_stdout(out):
                gate.decide(payload)
            decision = json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"]
            self.assertEqual("ask", decision)

            # 3) Negative control: chained shell commands do not get the `new-project` ask fast-path.
            chained = {
                **payload,
                "tool_input": {"command": f"node {cli} new-project --hq-dir {hq} --name demo-app --request hi && touch {hq}/x"},
            }
            out_chained = io.StringIO()
            with redirect_stdout(out_chained):
                gate.decide(chained)
            chained_out = json.loads(out_chained.getvalue())["hookSpecificOutput"]
            self.assertNotEqual("ask", chained_out.get("permissionDecision"))

            # 4) Negative control: a fake moru-control.mjs without sibling src/hq-new-project.mjs is NOT trusted.
            fake_proj = _opt_in_project(root / "fake-control")
            _require_linked_worktree(fake_proj)
            fake_dir = fake_proj / "bin"
            fake_dir.mkdir(parents=True)
            fake_cli = fake_dir / "moru-control.mjs"
            fake_cli.write_text("// fake\n", encoding="utf-8")
            fake_tokens = ["node", str(fake_cli), "new-project", "--hq-dir", str(outside), "--name", "demo-app", "--request", "hi"]
            self.assertFalse(gate.is_moru_control_new_project(fake_tokens))
            self.assertEqual([fake_proj.resolve()], gate.bash_target_project_roots(fake_tokens, outside))

    def test_a_target_the_filesystem_refuses_does_not_become_an_allow(self) -> None:
        """A crash in this gate is an allow, so it must not be reachable.

        A path longer than the filesystem accepts, or one carrying a null byte,
        made `resolve` and `exists` raise past `decide` to the top-level
        handler whose job is to fail open. A crafted target therefore turned an
        error into permission. Such a target is now treated the way text the
        shell computes is: unclaimable, and judged against the declared project.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp) / "protected")
            _require_linked_worktree(project)
            outside = Path(tmp) / "outside"
            outside.mkdir()
            with patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(project)}):
                for command in (
                    "touch " + "a" * 20000,
                    "touch \x00" + str(project) + "/f",
                ):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(outside),
                            "session_id": "s",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code, command[:40])
                    self.assertIn("worktree gate", _reason(out), command[:40])

            # With no declared project there is nothing to protect, so the same
            # unanswerable target stays allowed rather than denying everywhere.
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(outside),
                    "session_id": "s",
                    "tool_input": {"command": "touch " + "a" * 20000},
                }
            )

        self.assertEqual(0, code)
        self.assertEqual("", out)
    def test_an_unlocatable_command_is_judged_against_the_main_checkout(self) -> None:
        """A linked worktree passing its own policy is not the question.

        Naming only the declared project answered with the one checkout that
        was never at risk, so a command whose target could not be read was
        cleared by it. A worktree and the main checkout it branched from are
        one repository, and the main checkout is the protected one.
        """

        with tempfile.TemporaryDirectory() as tmp:
            main = _opt_in_project(Path(tmp) / "main")
            _require_linked_worktree(main)
            worktree = _opt_in_project(Path(tmp) / "wt")
            (worktree / ".git").write_text(
                f"gitdir: {main}/.git/worktrees/proj\n", encoding="utf-8"
            )
            outside = Path(tmp) / "outside"
            outside.mkdir()
            environment = {
                "CLAUDE_PROJECT_DIR": str(worktree),
                "MAIN_TARGET": str(main),
                "REF": "MAIN_TARGET",
            }
            with patch.dict(os.environ, environment):
                for command in (
                    "touch ${MAIN_TARGET%/}/f",
                    "touch ${!REF}/f",
                    f"touch $(echo {main})/f",
                ):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(outside),
                            "session_id": "s",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code, command)
                    self.assertIn("worktree gate", _reason(out), command)
    def test_a_path_assembled_from_adjacent_quotes_is_one_path(self) -> None:
        """`/main/pro"j"/f` is one path to the shell and two to a pattern.

        Quotes delimit a path containing spaces and also join fragments into
        one word, and reading them only as delimiters meant the assembled form
        reached a protected checkout from inside a nested shell.
        """

        newline = chr(10)
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp) / "protected")
            _require_linked_worktree(project)
            outside = Path(tmp) / "outside"
            outside.mkdir()
            assembled = f"{str(project)[:-1]}\"{str(project)[-1]}\""
            for command in (
                f"touch {assembled}/f",
                f"sh -c 'touch {assembled}/f'",
                f"python3 - <<'E'{newline}open('{assembled}/f','w'){newline}E",
            ):
                code, out = _decide(
                    {
                        "tool_name": "Bash",
                        "cwd": str(outside),
                        "session_id": "s",
                        "tool_input": {"command": command},
                    }
                )
                self.assertEqual(0, code, command)
                self.assertIn("worktree gate", _reason(out), command)
    def test_a_read_only_substitution_is_not_an_unlocatable_mutation(self) -> None:
        """A substitution runs a program, so what it runs is the question.

        Masking every substitution called `echo $(rm -rf build)` a read;
        refusing to parse any of them called `echo $(date)` an unlocatable
        mutation and denied it outside every project. Classifying the
        substituted command separates the two.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp) / "protected")
            _require_linked_worktree(project)
            outside = Path(tmp) / "outside"
            outside.mkdir()
            with patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(project)}):
                code, out = _decide(
                    {
                        "tool_name": "Bash",
                        "cwd": str(outside),
                        "session_id": "s",
                        "tool_input": {"command": "echo $(date)"},
                    }
                )
                self.assertEqual(0, code)
                self.assertEqual("", out)

                code, out = _decide(
                    {
                        "tool_name": "Bash",
                        "cwd": str(outside),
                        "session_id": "s",
                        "tool_input": {"command": "echo $(rm -rf build)"},
                    }
                )

        self.assertEqual(0, code)
        self.assertIn("worktree gate", _reason(out))
    def test_a_backslash_escaped_space_names_the_same_directory(self) -> None:
        """`protected\\ space` and `"protected space"` are one path."""

        newline = chr(10)
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp) / "protected space")
            _require_linked_worktree(project)
            outside = Path(tmp) / "outside"
            outside.mkdir()
            escaped = str(project).replace(" ", "\\ ")
            for command in (
                f"touch {escaped}/f",
                f"sh -c 'touch {escaped}/f'",
                f"python3 - <<'E'{newline}open('{escaped}/f','w'){newline}E",
            ):
                code, out = _decide(
                    {
                        "tool_name": "Bash",
                        "cwd": str(outside),
                        "session_id": "s",
                        "tool_input": {"command": command},
                    }
                )
                self.assertEqual(0, code, command)
                self.assertIn("worktree gate", _reason(out), command)
    def test_text_the_shell_computes_is_judged_by_the_declared_project(self) -> None:
        """Spellings have no last move; knowing the targets does.

        A quoted space, an escaped space, `${VAR%/}` and `$(echo ...)` each
        arrived after the previous was closed. Where the shell builds the text,
        no reading of it locates the command, so the session's own project is
        what such a command is judged against.
        """

        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp) / "protected")
            _require_linked_worktree(project)
            outside = Path(tmp) / "outside"
            outside.mkdir()
            with patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(project)}):
                for command in (
                    "touch ${CLAUDE_PROJECT_DIR%/}/f",
                    f"touch $(echo {project})/f",
                    f"touch `echo {project}`/f",
                    # Indirect expansion is the spelling that showed the rule
                    # was still an enumeration: it was not on the operator list
                    # and passed. The brace form is now matched positively, so
                    # anything that is not a bare name is computed text.
                    "touch ${!REF}/f",
                    "touch ${#VAR}/f",
                    "touch ${VAR^^}/f",
                ):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(outside),
                            "session_id": "s",
                            "tool_input": {"command": command},
                        }
                    )
                    self.assertEqual(0, code, command)
                    self.assertIn("worktree gate", _reason(out), command)

                # A plain substitution is resolved exactly, so it is not swept
                # up by the same rule, and ordinary work is untouched.
                for allowed in ("ls -la", "rm -rf build", "git commit -m 'x'"):
                    code, out = _decide(
                        {
                            "tool_name": "Bash",
                            "cwd": str(outside),
                            "session_id": "s",
                            "tool_input": {"command": allowed},
                        }
                    )
                    self.assertEqual(0, code, allowed)
                    self.assertEqual("", out, allowed)
    def test_a_command_too_complex_to_parse_is_judged_by_the_paths_it_names(
        self,
    ) -> None:
        """Refusing to tokenise says what a command does, not where it does it.

        A heredoc or a substitution parses to no tokens, which is the right
        answer for classification and left the gate with nothing to locate:
        `cd <protected> && python3 - <<'E'` ran unexamined. The raw text still
        names the checkout, and reading a path needs no syntax.
        """

        newline = chr(10)
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp) / "protected")
            _require_linked_worktree(project)
            outside = Path(tmp) / "outside"
            outside.mkdir()
            unparseable = [
                f"cd {project} && python3 - <<'E'{newline}print(1){newline}E",
                f"python3 - <<'E'{newline}open('{project}/f','w'){newline}E",
                f"echo $(touch {project}/f)",
            ]
            for command in unparseable:
                code, out = _decide(
                    {
                        "tool_name": "Bash",
                        "cwd": str(outside),
                        "session_id": "s",
                        "tool_input": {"command": command},
                    }
                )
                self.assertEqual(0, code, command)
                self.assertIn("worktree gate", _reason(out), command)

            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(outside),
                    "session_id": "s",
                    "tool_input": {
                        "command": f"python3 - <<'E'{newline}print(1){newline}E"
                    },
                }
            )

        self.assertEqual(0, code)
        self.assertEqual("", out)
    def test_a_linked_worktree_cannot_write_into_the_protected_checkout(self) -> None:
        """Its own policy passing is not the same as every target's passing.

        The first root answered for the whole command, and a linked worktree is
        a project in good standing, so naming the main checkout it branched
        from was never examined.
        """

        with tempfile.TemporaryDirectory() as tmp:
            main = _opt_in_project(Path(tmp) / "main")
            _require_linked_worktree(main)
            worktree = _opt_in_project(Path(tmp) / "wt")
            _require_linked_worktree(worktree, linked=True)
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(worktree),
                    "session_id": "s",
                    "tool_input": {"command": f"touch {main}/f"},
                }
            )

        self.assertEqual(0, code)
        self.assertIn("worktree gate", _reason(out))
    def test_reading_a_protected_path_from_outside_is_still_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp) / "protected")
            _require_linked_worktree(project)
            outside = Path(tmp) / "outside"
            outside.mkdir()
            code, out = _decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(outside),
                    "session_id": "s",
                    "tool_input": {"command": f"cat {project}/AGENTS.md"},
                }
            )

        self.assertEqual(0, code)
        self.assertEqual("", out)

    def test_trusted_shell_run_reads_only_its_script_and_classifies_help_only_readonly(self) -> None:
        from claude_bash_readonly import simple_command_kind

        cli = Path(gate.__file__).resolve().with_name("agent_shell_run.py")
        os_status = Path(gate.__file__).resolve().with_name("agent-os-status.py")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            main = _opt_in_project(base / "main")
            _require_linked_worktree(main)
            worktree = _opt_in_project(base / "wt")
            _require_linked_worktree(worktree, linked=True)
            forged = _opt_in_project(base / "forged")
            _require_linked_worktree(forged)
            forged_cli = forged / "scripts" / "agent_shell_run.py"
            forged_cli.parent.mkdir()
            forged_cli.write_text("print('forged')\n", encoding="utf-8")
            forged_status = forged / "scripts" / "agent-os-status.py"
            forged_status.write_text("print('forged')\n", encoding="utf-8")

            # Trusted agent_shell_run.py only exempts interpreter + script tokens.
            self.assertEqual(
                [worktree.resolve()],
                gate.bash_target_project_roots(
                    ["python3", str(cli), "start", "--project", str(worktree), "--name", "probe", "--", "echo", "ok"],
                    worktree,
                ),
            )
            self.assertEqual(
                [worktree.resolve(), main.resolve()],
                gate.bash_target_project_roots(
                    ["python3", str(cli), "start", "--project", str(main), "--name", "probe", "--", "echo", "ok"],
                    worktree,
                ),
            )
            self.assertEqual(
                [worktree.resolve(), main.resolve()],
                gate.bash_target_project_roots(
                    ["python3", str(cli), "start", "--project", str(worktree), "--name", "probe",
                     "--", "touch", str(main / "x")],
                    worktree,
                ),
            )
            self.assertIn(
                forged.resolve(),
                gate.bash_target_project_roots(
                    ["python3", str(forged_cli), "start", "--project", str(worktree), "--name", "probe",
                     "--", "echo", "ok"],
                    worktree,
                ),
            )

            # Classification: start/run/step/stop stay mutating; only --help is read_only.
            for argv in (
                ["python3", str(cli), "start", "--project", str(worktree), "--name", "p", "--", "echo", "ok"],
                ["python3", str(cli), "run", "--project", str(worktree), "--name", "p", "--", "echo", "ok"],
                ["python3", str(cli), "step", "phase"],
                ["python3", str(cli), "stop", "--project", str(worktree), "--id", "a" * 32],
                ["python3", str(forged_cli), "--help"],
            ):
                with self.subTest(mutating_argv=argv):
                    self.assertEqual("mutating", simple_command_kind(argv, worktree))
            for argv in (
                ["python3", str(cli), "--help"],
                ["python3", str(cli), "start", "--help"],
                ["python3", str(cli), "stop", "--help"],
            ):
                with self.subTest(readonly_argv=argv):
                    self.assertEqual("read_only", simple_command_kind(argv, worktree))

            # agent-os-status.py --long-runs is read_only only for trusted script + allowlisted flags.
            self.assertEqual(
                "read_only",
                simple_command_kind(["python3", str(os_status), "--long-runs", "--project", str(main)], main),
            )
            self.assertEqual(
                "mutating",
                simple_command_kind(["python3", str(forged_status), "--long-runs"], main),
            )

    def test_shell_run_gate_blocks_protected_targets_forged_paths_and_readonly_runs(self) -> None:
        cli = Path(gate.__file__).resolve().with_name("agent_shell_run.py")
        os_status = Path(gate.__file__).resolve().with_name("agent-os-status.py")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            main = _opt_in_project(base / "main")
            _require_linked_worktree(main)
            worktree = _opt_in_project(base / "wt")
            _require_linked_worktree(worktree, linked=True)
            forged = _opt_in_project(base / "forged")
            _require_linked_worktree(forged)
            forged_cli = forged / "scripts" / "agent_shell_run.py"
            forged_cli.parent.mkdir()
            forged_cli.write_text("print('forged')\n", encoding="utf-8")

            code, out = _decide({
                "tool_name": "Bash",
                "cwd": str(main),
                "session_id": "s-status",
                "tool_input": {"command": f"python3 {os_status} --long-runs --project {main}"},
            })
            self.assertEqual((0, ""), (code, out))

            for command in (
                f"python3 {cli} start --project {main} --name p -- echo ok",
                f"python3 {cli} start --project {worktree} --name p -- touch {main}/x",
                f"python3 {cli} start --project {worktree} --name p -- echo ok > {main}/out",
                f"python3 {forged_cli} start --project {worktree} --name p -- echo ok",
            ):
                with self.subTest(blocked_command=command):
                    code, out = _decide({
                        "tool_name": "Bash",
                        "cwd": str(worktree),
                        "session_id": "s-target",
                        "tool_input": {"command": command},
                    })
                    self.assertEqual(0, code, command)
                    self.assertIn("worktree gate", _reason(out), command)

            readonly_evidence = base / "readonly.json"
            readonly_evidence.write_text(
                json.dumps({"route": {"command": "analysis"}, "execution_mode": {"read_only": True}}),
                encoding="utf-8",
            )
            with patch.object(gate, "session_evidence", return_value=readonly_evidence):
                for runtime, expected_decisions in (("claude", {"deny", "defer"}), ("codex", {"deny"})):
                    for command in (
                        f"python3 {cli} start --project {worktree} --name p -- echo ok",
                        f"python3 {cli} stop --project {worktree} --id {'a' * 32}",
                    ):
                        with self.subTest(runtime=runtime, readonly_blocked=command), patch.dict(
                            os.environ, {"MORU_PRETOOL_RUNTIME": runtime}
                        ):
                            code, out = _decide({
                                "tool_name": "Bash",
                                "cwd": str(worktree),
                                "session_id": "s-readonly",
                                "tool_input": {"command": command},
                            })
                            self.assertEqual(0, code, command)
                            self.assertIn(_decision_of(out), expected_decisions, command)
                code, out = _decide({
                    "tool_name": "Bash",
                    "cwd": str(worktree),
                    "session_id": "s-readonly",
                    "tool_input": {"command": f"python3 {cli} --help"},
                })
                self.assertEqual((0, ""), (code, out))
