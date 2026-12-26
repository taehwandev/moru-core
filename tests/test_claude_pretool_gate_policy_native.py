"""Parity, security, and fail-closed fallback tests for Unit #20 PreToolUse policy probes."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import claude_pretool_finish_readiness as finish_readiness
import claude_pretool_finished_admission as finished_admission
import claude_pretool_publication as publication
import claude_worktree_gate as worktree_gate
from support import native_probe_transport
from support.native_probe_transport import NativeProbe
from support.stable_launcher import stable_launcher_path

NEW_OPERATIONS = (
    "pretool-start-read-only",
    "pretool-finish-readiness-policy",
    "pretool-publication-policy",
    "pretool-worktree-policy-eval",
    "pretool-worktree-policy-validate",
)


def _reference_worktree_validate(payload: dict) -> dict | None:
    if set(payload) != {"policy"}:
        return None
    policy = payload["policy"]
    if not isinstance(policy, dict):
        return {"valid": False, "needs_regex_check": False}
    keys = set(policy)
    if not (worktree_gate.WORKTREE_POLICY_REQUIRED_KEYS <= keys):
        return {"valid": False, "needs_regex_check": False}
    if not (keys <= (worktree_gate.WORKTREE_POLICY_REQUIRED_KEYS | worktree_gate.WORKTREE_POLICY_OPTIONAL_KEYS)):
        return {"valid": False, "needs_regex_check": False}
    sv = policy.get("schema_version")
    if type(sv) is bool or isinstance(sv, float):
        return None
    if sv != 1:
        return {"valid": False, "needs_regex_check": False}
    req_linked = policy.get("require_linked_worktree")
    branches = policy.get("protected_branches")
    if type(req_linked) is not bool or not isinstance(branches, list):
        return {"valid": False, "needs_regex_check": False}
    if (not branches and req_linked) or not all(isinstance(b, str) and b.strip() for b in branches):
        return {"valid": False, "needs_regex_check": False}
    for flag in ("require_workflow_entry", "require_ticketed_product_branch"):
        if flag in policy and type(policy[flag]) is not bool:
            return {"valid": False, "needs_regex_check": False}
    if not worktree_gate._publication_commands_are_valid(policy):
        return {"valid": False, "needs_regex_check": False}
    if not worktree_gate._route_docs_are_valid(policy):
        return {"valid": False, "needs_regex_check": False}
    if policy.get("require_ticketed_product_branch") is True:
        pattern = policy.get("ticket_key_pattern")
        if not isinstance(pattern, str) or not pattern.strip():
            return {"valid": False, "needs_regex_check": False}
        for key in ("product_path_prefixes", "product_file_names", "product_suffixes"):
            vals = policy.get(key)
            if not isinstance(vals, list) or not vals or not all(isinstance(v, str) and v.strip() for v in vals):
                return {"valid": False, "needs_regex_check": False}
        return {"valid": True, "needs_regex_check": True}
    if any(k in policy for k in ("ticket_key_pattern", "product_path_prefixes", "product_file_names", "product_suffixes")):
        return {"valid": False, "needs_regex_check": False}
    return {"valid": True, "needs_regex_check": False}


def _reference_worktree_eval(payload: dict) -> dict | None:
    kind = payload.get("kind")
    if kind == "project_publication_kind":
        if not payload["cwd_matches_root"]:
            return {"publication_kind": ""}
        tokens = payload["tokens"]
        best = (0, "")
        for rule in payload["rules"]:
            prefix = rule["argv_prefix"]
            if tokens[: len(prefix)] == prefix:
                cand = (len(prefix), "publishes" if rule["publishes"] else "not_publication")
                if cand > best:
                    best = cand
        return {"publication_kind": best[1]}
    if kind in {"worktree_deny_reason", "worktree_denial"}:
        if kind == "worktree_denial":
            blocked = (
                payload["require_linked_worktree"] and payload["is_main_checkout"]
            ) or payload["branch"] in set(payload["protected_branches"])
            if payload["override_enabled"] or not blocked:
                return {"denied": False, "reason": None}
        main_loc = payload["require_linked_worktree"] and payload["is_main_checkout"]
        location = "main checkout" if main_loc else f"protected branch `{payload['branch']}`"
        cause = payload["cause"]
        named = payload["named"]
        if cause == worktree_gate.NAMED_TARGET:
            explanation = worktree_gate.named_target_cause(named)
        elif cause == worktree_gate.UNREAD_STEP:
            explanation = worktree_gate.UNREAD_STEP_CAUSE.format(named=named)
        else:
            explanation = worktree_gate.DENIAL_CAUSES.get(cause, "")
        unresolved = cause in {worktree_gate.UNREADABLE_SYNTAX, worktree_gate.COMPUTED_TEXT, worktree_gate.UNREAD_STEP}
        outcome = "effect unresolved" if unresolved else "write blocked"
        approved = (
            f" If the user explicitly approved this, prefix the Bash command with `{worktree_gate.MAIN_CHECKOUT_OVERRIDE_ENV}=1`."
            if main_loc and not unresolved
            else ""
        )
        remedy = payload["remedy"]
        if not remedy:
            if payload["require_linked_worktree"] and cause != worktree_gate.UNREAD_STEP and payload["is_codex_runtime"]:
                remedy = (
                    'Next: target the existing task worktree explicitly with `git -C "<worktree>" <args>` '
                    'or `cd "<worktree>" && <command>`. Codex may omit exec workdir from the hook payload, '
                    "leaving the session cwd. Reuse the bound task; create/start one only if none exists. "
                    "Explicit targeting does not grant sandbox permission or allow writes to main."
                )
            elif unresolved and payload["require_linked_worktree"]:
                remedy = "Next: run that step alone and keep going; a write uses the task worktree (`git worktree add <path> -b <branch> <base>`)."
            elif payload["require_linked_worktree"]:
                remedy = "Next: use the task worktree and restart the workflow. If needed, run alone: `git worktree add <path> -b <branch> <base>`."
            else:
                remedy = "Next: use a task branch outside this project's protected branches."
        reason = f"Moru worktree gate: {outcome} in {location}: {payload['root']}. {explanation}{remedy}{approved}"
        return {"denied": True, "reason": reason} if kind == "worktree_denial" else {"reason": reason}
    if kind == "ticket_product_path":
        rel = payload["relative_path"]
        is_prod = (
            any(rel == p.rstrip("/") or rel.startswith(p.rstrip("/") + "/") for p in payload["prefixes"])
            or payload["file_name"] in payload["file_names"]
            or any(rel.endswith(s) for s in payload["suffixes"])
        )
        if not is_prod or payload["branch_matches_ticket"]:
            return {"is_product": is_prod, "denied": False, "reason": None}
        shown = payload["branch"] or "<detached>"
        reason = (
            f"Moru Core ticket gate: product code cannot be edited on the ticketless branch `{shown}` ({rel}). "
            "Create or reuse the task ticket, then use its key in the dedicated worktree branch. "
            "Documentation, agent rules, and local runtime files remain exempt."
        )
        return {"is_product": True, "denied": True, "reason": reason}
    return None


def _reference_publication_policy(payload: dict) -> dict | None:
    kind = payload.get("kind")
    if kind == "shell_run_unwrap":
        args = publication._shell_run_args(payload["command"])
        if args is None:
            return {"is_shell_run": False, "wrapped": None, "readable": True}
        wrapped, readable = publication._shell_run_wrapped_command(args)
        return {"is_shell_run": True, "wrapped": wrapped, "readable": readable}
    if kind == "apple_upload":
        argv = payload["argv"]
        tool = Path(argv[0]).name
        if tool.startswith("python"):
            tool = next((Path(a).name for a in argv[1:] if not a.startswith("-")), "")
        if tool == "package-release.py":
            flag = any(a.startswith(("--n", "--upload")) for a in argv[1:])
        elif tool in {"xcrun", "notarytool", "altool"}:
            flag = ("notarytool" in {tool, *argv[1:]} and "submit" in argv) or any(a.startswith("--upload-") for a in argv[1:])
        else:
            flag = False
        return {"is_apple_upload": flag}
    if kind == "publication_before_finish_reason":
        with patch.object(NativeProbe, "request", return_value=None):
            return {"reason": publication.publication_before_finish_reason(Path(payload["root"]), unreadable=payload["unreadable"])}
    if kind == "finished_publication_effect":
        if payload["program"] == "git":
            sub = payload["git_subcommand"]
            eff = "external_write" if sub == "push" else ("git_write" if sub in {"add", "commit", "tag"} else "")
        elif payload["is_github_publication"] or payload["is_vercel_deployment"] or payload["is_apple_notarization"] or payload["project_publication_kind"] == "publishes":
            eff = "external_write"
        elif payload["project_publication_kind"] == "not_publication":
            eff = "git_write"
        else:
            eff = ""
        return {"effect": eff}
    if kind == "finished_publication_denial":
        refusal = payload["refusal"]
        if payload["unadmitted_pr_merge"]:
            cause = payload["gh_pr_merge_reason"]
        elif refusal.startswith("effect:"):
            granted, needed = refusal.removeprefix("effect:").split("<")
            cause = (
                f"the run was admitted for {granted} and this publication needs {needed}. "
                "When the user's request authorizes push, pull-request creation or merge, start "
                "that run with --approved-effect external_write so its finish admits them"
            )
        elif refusal:
            cause = finished_admission._REFUSAL_CAUSES.get(refusal, refusal)
            if refusal in {"project_changed", "rules_changed"}:
                return {
                    "reason": (
                        f"Moru lifecycle: this publication is blocked because {cause}. "
                        "The completed run is immutable. Wait for concurrent changes to settle and reconcile the "
                        "intended diff. Use a fresh start in this checkout with the same authorized scope. "
                        "Revalidate affected checks, then run review and finish on the current inputs before retrying. "
                        "Keep unrelated edits out of the publication."
                    )
                }
        else:
            cause = "the command is not a lone admissible publication; run it without chained writes"
        return {
            "reason": (
                "Moru lifecycle: a completed run exists for this session, but it cannot "
                f"admit this publication: {cause}. Do not open another run or repeat finish "
                "merely to change command syntax; enter a new scoped workflow only for a new "
                "authorized write."
            )
        }
    return None


def _reference_finish_readiness(payload: dict) -> dict | None:
    kind = payload.get("kind")
    if kind == "parse_finish_argv":
        command = list(payload["command"])
        if len(command) > 2 and Path(command[1]).name == "agent-hook.py":
            command = command[1:]
        if len(command) < 2 or command[1] != "finish" or {"--help", "-h"} & set(command):
            return {"check": False, "project_arg": None, "evidence_arg": None, "has_retrospective_record": False}
        proj = None
        evid = None
        has_retro = False
        for index, token in enumerate(command[2:], start=2):
            if token == "--":
                break
            name, sep, inline = token.partition("=")
            if name not in {"--project", "--evidence", "--retrospective-record"}:
                continue
            val = inline if sep else (command[index + 1] if index + 1 < len(command) else "")
            if name == "--retrospective-record":
                has_retro = bool(val and (sep or not val.startswith("--")))
                continue
            if not val or val.startswith("--"):
                return {"check": False, "project_arg": None, "evidence_arg": None, "has_retrospective_record": False}
            if name == "--project":
                proj = val
            else:
                evid = val
        return {"check": True, "project_arg": proj, "evidence_arg": evid, "has_retrospective_record": has_retro}
    if kind == "evaluate_readiness":
        if payload["cancelled_or_superseded"]:
            return {"denied": False, "remaining": [], "reason": ""}
        sat = set(payload["satisfied_gates"])
        remaining = [g for g in payload["gates"] if g not in finish_readiness._FINISH_OWNED_GATES and g not in sat]
        if "retrospective check" in remaining and (
            payload["has_retrospective_record"]
            or (not payload["has_retrospective_contract"] and payload["retrospective_left_to_finish"])
        ):
            remaining.remove("retrospective check")
        if payload["has_warnings"]:
            return {
                "denied": True,
                "remaining": remaining,
                "reason": "Moru lifecycle: finish prerequisites cannot be read. Inspect the bound run with gate-batch --template and correct its evidence before finish.",
            }
        if not remaining:
            return {"denied": False, "remaining": [], "reason": ""}
        hint = (
            " Submit its fields with finish --retrospective-record or record the gate first."
            if remaining == ["retrospective check"]
            else ""
        )
        return {
            "denied": True,
            "remaining": remaining,
            "reason": (
                f"Moru lifecycle: finish must wait for successful gate evidence: {remaining}. "
                "Check the Remaining route gates result and record the missing evidence before finish."
                + hint
            ),
        }
    return None


def _dispatch_reference(protocol: str, operation: str, payload: dict, **_kwargs) -> dict | None:
    if protocol != "--completion-probe":
        return None
    if operation == "pretool-worktree-policy-validate":
        return _reference_worktree_validate(payload)
    if operation == "pretool-worktree-policy-eval":
        return _reference_worktree_eval(payload)
    if operation == "pretool-publication-policy":
        return _reference_publication_policy(payload)
    if operation == "pretool-finish-readiness-policy":
        return _reference_finish_readiness(payload)
    return None


class ClaudePretoolGatePolicyNativeTests(unittest.TestCase):
    def test_read_only_start_exact_private_and_fail_closed(self):
        import claude_pretool_gate as gate

        op = "pretool-start-read-only"
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            env = native_probe_transport._process_environment("--completion-probe", op)
            self.assertEqual(set(env), {"HOME", "MORU_HOME"})
        check = gate._read_only_workflow_start
        for args, expected in (
            (["--command=analysis"], True),
            (["--command", "feature", "--read-only", "--approved-effect=read"], True),
            (["--command=unknown"], False),
            (["--read-only"], False),
            (["--command=analysis", "--command", "analysis", "--read-only"], False),
            (["--command=analysis", "--requested-effect"], False),
            (["--command=analysis", "--approved-effect=read", "--approved-effect=git_write"], False),
            (["--command=feature", "--read-only", "--requested-effect", "local_write"], False),
        ):
            with self.subTest(args=args), patch.object(gate, "NativeProbe", None):
                self.assertIs(check(args), expected)
            for reply in (None, {}, {"read_only": expected}, {"read_only": not expected},
                          {"read_only": int(expected)}, {"read_only": True, "extra": 1}):
                with patch.object(NativeProbe, "request", return_value=reply):
                    self.assertIs(check(args), expected)
        with patch.object(NativeProbe, "request", side_effect=OSError) as request:
            self.assertFalse(check(["--request", "private", "--command=analysis",
                                    "--requested-effect=read", "--approved-effect", "git_write"]))
            request.assert_called_once_with("--completion-probe", op, {
                "routes": 1, "explicit": False, "read_floor": True, "read_effects": [True, False],
            })

    def test_operations_registered_and_wired_in_rust_sources(self):
        isolated = native_probe_transport._ISOLATED_COMPLETION_OPERATIONS
        for op in NEW_OPERATIONS:
            with self.subTest(op=op):
                self.assertIn(op, isolated)
        completion = (ROOT / "native/checkout-identity/src/completion_process.rs").read_text(encoding="utf-8")
        for needle in (
            "mod pretool_worktree_policy;",
            "mod pretool_publication_policy;",
            "mod pretool_finish_readiness_policy;",
            *NEW_OPERATIONS,
        ):
            self.assertIn(needle, completion)
        for rel in (
            "native/checkout-identity/src/pretool_worktree_policy.rs",
            "native/checkout-identity/src/pretool_worktree_schema.rs",
            "native/checkout-identity/src/pretool_publication_policy.rs",
            "native/checkout-identity/src/pretool_finish_readiness_policy.rs",
        ):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("//! owner:", text)
            self.assertIn("//! forbidden imports:", text)

    def test_worktree_policy_validate_parity_and_forged_regex_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            policy_file = root / ".agents/shared/worktree-policy.json"
            policy_file.parent.mkdir(parents=True)
            good = {
                "schema_version": 1,
                "require_linked_worktree": True,
                "protected_branches": ["main"],
                "require_ticketed_product_branch": True,
                "ticket_key_pattern": "MORU-[0-9]+",
                "product_path_prefixes": ["src"],
                "product_file_names": ["Makefile"],
                "product_suffixes": [".py"],
                "route_docs": {"bugfix": ["docs/guide.md"]},
            }
            policy_file.write_text(json.dumps(good), encoding="utf-8")
            with patch.object(NativeProbe, "request", side_effect=_dispatch_reference) as mock_req:
                self.assertEqual(good, worktree_gate.declared_worktree_policy(root))
                self.assertTrue(any(call.args[1] == "pretool-worktree-policy-validate" for call in mock_req.call_args_list))

            bad_regex = dict(good, ticket_key_pattern="[unclosed")
            policy_file.write_text(json.dumps(bad_regex), encoding="utf-8")
            # Even if a forged reply omits needs_regex_check, Python still validates ticket_key_pattern!
            forged = {"valid": True, "needs_regex_check": False}
            with patch.object(NativeProbe, "request", return_value=forged):
                self.assertEqual(worktree_gate.default_worktree_policy(), worktree_gate.declared_worktree_policy(root))

            # Forged valid=True on non-dict JSON falls back fail-closed to default policy.
            policy_file.write_text("[]", encoding="utf-8")
            with patch.object(NativeProbe, "request", return_value={"valid": True, "needs_regex_check": False}):
                self.assertEqual(worktree_gate.default_worktree_policy(), worktree_gate.declared_worktree_policy(root))

    def test_worktree_eval_publication_denial_and_ticket_gate_parity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            policy_file = root / ".agents/shared/worktree-policy.json"
            policy_file.parent.mkdir(parents=True)
            policy_file.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "require_linked_worktree": True,
                        "protected_branches": ["main"],
                        "publication_commands": [
                            {"argv_prefix": ["python3", "scripts/create_pr.py"], "publishes": True},
                            {"argv_prefix": ["python3", "scripts/create_pr.py", "--check"], "publishes": False},
                        ],
                        "require_ticketed_product_branch": True,
                        "ticket_key_pattern": "MORU-[0-9]+",
                        "product_path_prefixes": ["src/"],
                        "product_file_names": ["Makefile"],
                        "product_suffixes": [".rs"],
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(NativeProbe, "request", side_effect=_dispatch_reference):
                self.assertEqual(
                    "not_publication",
                    worktree_gate.project_publication_kind(root, ["python3", "scripts/create_pr.py", "--check"], root),
                )
                self.assertEqual(
                    "publishes",
                    worktree_gate.project_publication_kind(root, ["python3", "scripts/create_pr.py", "--title", "hi"], root),
                )
            with patch.object(worktree_gate, "current_branch", return_value="main"), patch.dict(
                os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}, clear=False
            ):
                with patch.object(NativeProbe, "request", side_effect=_dispatch_reference):
                    native_denial = worktree_gate.worktree_denial(root, worktree_gate.NAMED_TARGET, str(root / "a.py"))
                with patch.object(NativeProbe, "request", return_value=None):
                    ref_denial = worktree_gate.worktree_denial(root, worktree_gate.NAMED_TARGET, str(root / "a.py"))
                self.assertEqual(ref_denial, native_denial)
                self.assertIn("Codex may omit exec workdir", native_denial)
                # Security negative control: forged denied=False cannot bypass main-checkout block!
                with patch.object(NativeProbe, "request", return_value={"denied": False, "reason": None}):
                    forged_fallback = worktree_gate.worktree_denial(root, worktree_gate.NAMED_TARGET, str(root / "a.py"))
                self.assertEqual(ref_denial, forged_fallback)

            with patch.object(worktree_gate, "current_branch", return_value="feature/no-ticket"):
                with patch.object(NativeProbe, "request", side_effect=_dispatch_reference):
                    native_ticket = worktree_gate.ticketed_product_branch_denial(root, root / "src/lib.rs")
                with patch.object(NativeProbe, "request", return_value=None):
                    ref_ticket = worktree_gate.ticketed_product_branch_denial(root, root / "src/lib.rs")
                self.assertEqual(ref_ticket, native_ticket)
                self.assertIn("Moru Core ticket gate:", native_ticket)

    def test_publication_hold_unwrap_apple_upload_and_finished_admission_parity(self):
        cmd = "python3 -u /repo/scripts/agent_shell_run.py start --heavy --name push -- git push"
        with patch.object(NativeProbe, "request", side_effect=_dispatch_reference) as mock_req:
            self.assertEqual("publishes", publication.publication_hold(cmd))
            self.assertTrue(any(call.args[1] == "pretool-publication-policy" for call in mock_req.call_args_list))
            self.assertTrue(publication._apple_upload(["xcrun", "notarytool", "submit", "app.zip"]))
            self.assertFalse(publication._apple_upload(["python3", "package-release.py", "--sign"]))
            self.assertEqual(
                publication.publication_before_finish_reason(Path("/repo"), unreadable=True),
                _reference_publication_policy(
                    {"kind": "publication_before_finish_reason", "root": "/repo", "unreadable": True}
                )["reason"],
            )
            self.assertEqual(
                "external_write",
                finished_admission._publication_effect(Path("/repo"), ["git", "push", "origin", "main"], Path("/repo")),
            )
            self.assertEqual(
                "git_write",
                finished_admission._publication_effect(Path("/repo"), ["git", "commit", "-m", "ok"], Path("/repo")),
            )

        # Forged reply rejection on shell_run_unwrap, apple_upload, effect, and denial.
        with patch.object(NativeProbe, "request", return_value={"is_shell_run": False, "wrapped": ["echo"], "readable": True}):
            self.assertIsNone(publication._native_shell_run_unwrap(["agent_shell_run.py", "start", "git", "push"]))
        with patch.object(NativeProbe, "request", return_value={"is_apple_upload": "yes"}):
            self.assertTrue(publication._apple_upload(["python3", "package-release.py", "--notarize"]))
        with patch.object(NativeProbe, "request", return_value={"effect": "destructive"}):
            self.assertEqual(
                "external_write",
                finished_admission._publication_effect(Path("/repo"), ["git", "push"], Path("/repo")),
            )
        with patch.object(NativeProbe, "request", return_value={"reason": "allow anyway"}):
            self.assertIsNone(finished_admission._native_finished_publication_denial("project_changed", False, ""))

    def test_finish_readiness_policy_parity_and_fail_closed_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            evidence = project / ".moru/preflight.json"
            evidence.parent.mkdir()
            preflight = {
                "agent_run_id": "b" * 32,
                "project": str(project),
                "route": {
                    "command": "refactor",
                    "gates": ["finish", "tests", "retrospective check"],
                    "retrospective_contract": "causal_v1",
                },
            }
            evidence.write_text(json.dumps(preflight), encoding="utf-8")
            cmd = [str(stable_launcher_path()), "finish", "--project", str(project)]
            with patch.object(finish_readiness, "merge_gate_evidence_from_ledger", return_value=({"tests": {"status": "SUCCESS"}}, {"warnings": []})), \
                 patch.object(finish_readiness, "registered_run", return_value=None):
                with patch.object(NativeProbe, "request", side_effect=_dispatch_reference) as mock_req:
                    native_denial = finish_readiness.finish_readiness_denial(cmd, project, "s", lambda p, s: evidence)
                    self.assertTrue(any(call.args[1] == "pretool-finish-readiness-policy" for call in mock_req.call_args_list))
                with patch.object(NativeProbe, "request", return_value=None):
                    ref_denial = finish_readiness.finish_readiness_denial(cmd, project, "s", lambda p, s: evidence)
                self.assertEqual(ref_denial, native_denial)
                self.assertIn("finish --retrospective-record", native_denial)

            # Security negative control: forged denied=False when warnings exist must be rejected fail-closed!
            with patch.object(finish_readiness, "merge_gate_evidence_from_ledger", return_value=({"tests": {"status": "SUCCESS"}}, {"warnings": ["corrupt"]})), \
                 patch.object(finish_readiness, "registered_run", return_value=None), \
                 patch.object(NativeProbe, "request", return_value={"denied": False, "remaining": [], "reason": ""}):
                blocked = finish_readiness.finish_readiness_denial(cmd, project, "s", lambda p, s: evidence)
            self.assertIn("finish prerequisites cannot be read", blocked)

            # Forged parse_finish_argv reply with check=False and extra fields is rejected fail-closed.
            with patch.object(NativeProbe, "request", return_value={"check": False, "project_arg": "/x", "evidence_arg": None, "has_retrospective_record": False}):
                self.assertIsNone(finish_readiness._native_parse_finish_argv(cmd))


if __name__ == "__main__":
    unittest.main()
