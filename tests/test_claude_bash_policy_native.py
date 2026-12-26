"""Parity, security negative-control, and fail-closed fallback tests for Unit #20 Bash/Git/Syntax policy probes."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import claude_bash_compile_check as compile_check
import claude_bash_git as bash_git
import claude_bash_readonly as bash_readonly
import claude_bash_syntax as bash_syntax
from support import native_probe_transport
from support.native_probe_transport import NativeProbe

NEW_OPERATIONS = (
    "pretool-compile-paths",
    "pretool-bash-git-policy",
    "pretool-bash-readonly-policy",
    "pretool-bash-syntax-policy",
)


def _reference_git_policy(payload: dict) -> dict | None:
    kind = payload.get("kind")
    tokens = payload.get("tokens")
    if kind == "git_subcommand":
        with patch.object(NativeProbe, "request", return_value=None):
            sub, args = bash_git.git_subcommand(tokens)
        return {"subcommand": sub, "arguments": args}
    if kind == "git_command_kind":
        with patch.object(NativeProbe, "request", return_value=None):
            sub, args = bash_git.git_subcommand(tokens)
            if sub == "fetch" or (
                sub == "remote"
                and args[:1] == ["prune"]
                and [a for a in args[1:] if not a.startswith("-")]
                and not [a for a in args[1:] if a.startswith("-")]
            ):
                return {"kind": "needs_git_config"}
            return {"kind": bash_git.git_command_kind(tokens, cwd=None)}
    return None


def _reference_syntax_policy(payload: dict) -> dict | None:
    kind = payload.get("kind")
    with patch.object(NativeProbe, "request", return_value=None):
        if kind == "text_scan":
            cmd = payload["command"]
            return {
                "masked": bash_syntax.single_quote_masked(cmd),
                "computes_text": bash_syntax.computes_text(cmd),
                "has_unresolvable_expansion": bash_syntax.has_unresolvable_expansion(cmd),
                "starts_comment": bash_syntax.starts_comment(cmd),
            }
        if kind == "unmodelled_operator":
            return {"unmodelled": bash_syntax.unmodelled_operator(payload["tokens"])}
        if kind == "without_fd_duplications":
            return {"tokens": bash_syntax.without_fd_duplications(payload["tokens"])}
        if kind == "command_segments":
            return {"segments": bash_syntax.command_segments(payload["tokens"])}
        if kind == "shell_keyword_command":
            return {"command": bash_syntax.shell_keyword_command(payload["tokens"])}
        if kind == "command_behind_wrappers":
            return {"command": bash_syntax.command_behind_wrappers(payload["tokens"])}
        if kind == "shell_c_payload":
            p, r = bash_syntax.shell_c_payload(payload["tokens"], payload["index"])
            return {"payload": p, "readable": r}
    return None


def _reference_readonly_policy(payload: dict) -> dict | None:
    kind = payload.get("kind")
    with patch.object(NativeProbe, "request", return_value=None):
        if kind == "strip_env":
            mode = payload["mode"]
            tokens = payload["tokens"]
            if mode == "assignments":
                return {"command": bash_readonly.strip_env_assignments(tokens)}
            if mode == "wrapper":
                return {"command": bash_readonly.strip_env_wrapper(tokens)}
        if kind == "classify_builtin_command":
            exe = payload["executable"]
            args = payload["args"]
            if exe == "xargs":
                return {"kind": "read_only" if bash_readonly.xargs_runs_reader(args) else "mutating"}
            if exe == "find":
                return {"kind": "mutating" if bash_readonly.find_writes(args) else "read_only"}
            if exe == "sort":
                return {"kind": "mutating" if bash_readonly.sort_writes(args) else "read_only"}
            if exe == "gh":
                return {"kind": bash_readonly.gh_command_kind(args)}
            if exe in {"vibeguard", "npx", *bash_readonly.READ_ONLY_COMMANDS}:
                return {"kind": bash_readonly.simple_command_kind([exe, *args])}
            return {"kind": "unhandled"}
        if kind == "pending_publication_kind":
            return {"kind": bash_readonly._pending_publication_kind(payload["arguments"])}
        if kind == "message_value_indices":
            sub = payload["subcommand"]
            return {
                "indices": bash_readonly._message_value_indices(
                    payload["tokens"],
                    payload["offset"],
                    payload["start"],
                    bash_readonly.MESSAGE_SUBCOMMANDS[sub],
                    bash_readonly.MESSAGE_VALUE_OPTIONS[sub],
                )
            }
    return None


def _dispatch_reference(protocol: str, operation: str, payload: dict, **_kwargs) -> dict | None:
    if protocol != "--completion-probe":
        return None
    if operation == "pretool-bash-git-policy":
        return _reference_git_policy(payload)
    if operation == "pretool-bash-syntax-policy":
        return _reference_syntax_policy(payload)
    if operation == "pretool-bash-readonly-policy":
        return _reference_readonly_policy(payload)
    return None


class ClaudeBashPolicyNativeTests(unittest.TestCase):
    def test_compile_paths_preserve_every_locality_check(self):
        args = ["-fq", "-dout", "--workers", "2", "src", "--", "-x"]
        paths = ["out", "src", "-x"]
        for reply in ({"paths": paths}, None, {"paths": []}, {"paths": paths[::-1]},
                      {"paths": paths, "extra": True}, {"paths": False}, ["src"]):
            with self.subTest(reply=reply), patch.object(NativeProbe, "request", return_value=reply) as probe, \
                    patch.object(compile_check, "check_target_local", side_effect=[True, True, False]) as local:
                self.assertEqual(compile_check.compile_check_kind("compileall", args, None), "mutating")
                probe.assert_called_once_with("--completion-probe", "pretool-compile-paths",
                                              {"module": "compileall", "arguments": args})
                self.assertEqual([c.args[0] for c in local.call_args_list], paths)

    def test_compile_unknown_inputs_and_missing_binary(self):
        with patch.object(NativeProbe, "request", side_effect=FileNotFoundError) as probe:
            for args in (["-i", "list"], ["-"], ["-p"], ["--unknown"]):
                self.assertEqual(compile_check.compile_check_kind("compileall", args, None), "mutating")
            probe.assert_not_called()
            with patch.object(compile_check, "check_target_local", return_value=True) as local:
                self.assertEqual(compile_check.compile_check_kind("py_compile", ["-q", "a.py"], None), "read_only")
                local.assert_called_once_with("a.py", None)

    def test_compile_paths_environment(self):
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "fixture"}, clear=True):
            env = native_probe_transport._process_environment("--completion-probe", "pretool-compile-paths")
        self.assertEqual(set(env), {"HOME", "MORU_HOME"})

    def test_operations_registered_and_rust_sources_wired(self):
        isolated = native_probe_transport._ISOLATED_COMPLETION_OPERATIONS
        for op in NEW_OPERATIONS:
            with self.subTest(op=op):
                self.assertIn(op, isolated)
        completion = (ROOT / "native/checkout-identity/src/completion_process.rs").read_text(encoding="utf-8")
        for needle in (
            "mod pretool_bash_git_policy;",
            "mod pretool_bash_syntax_policy;",
            "mod pretool_bash_readonly_policy;",
            *NEW_OPERATIONS,
        ):
            self.assertIn(needle, completion)
        for rel in (
            "native/checkout-identity/src/claude_compile_paths.rs",
            "native/checkout-identity/src/pretool_bash_git_policy.rs",
            "native/checkout-identity/src/pretool_bash_git_rules.rs",
            "native/checkout-identity/src/pretool_bash_syntax_policy.rs",
            "native/checkout-identity/src/pretool_bash_wrapper_policy.rs",
            "native/checkout-identity/src/pretool_bash_readonly_policy.rs",
            "native/checkout-identity/src/pretool_bash_builtins_policy.rs",
            "native/checkout-identity/src/pretool_bash_gh_policy.rs",
        ):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("//! owner:", text)
            self.assertIn("//! forbidden imports:", text)

    def test_git_policy_parity_and_bypass_negative_controls(self):
        samples = [
            (["git", "--namespace", "ns", "branch", "-D", "main"], ("branch", ["-D", "main"]), "mutating"),
            (["git", "--mystery-opt", "status"], (None, []), "mutating"),
            (["git", "--version"], ("", []), "read_only"),
            (["git", "-C", "/repo", "status", "-s"], ("status", ["-s"]), "read_only"),
            (["git", "-c", "core.pager=evil", "status"], ("status", []), "mutating"),
            (["git", "diff", "--ext-dif"], ("diff", ["--ext-dif"]), "mutating"),
            (["git", "grep", "-Oless", "foo"], ("grep", ["-Oless", "foo"]), "mutating"),
            (["git", "branch", "-d", "merged"], ("branch", ["-d", "merged"]), "bootstrap"),
            (["git", "branch", "-av", "main"], ("branch", ["-av", "main"]), "read_only"),
            (["git", "branch", "new-branch"], ("branch", ["new-branch"]), "mutating"),
            (["git", "worktree", "add", "/tmp/wt", "-b", "t"], ("worktree", ["add", "/tmp/wt", "-b", "t"]), "bootstrap"),
            (["git", "worktree", "remove", "--force", "/tmp/wt"], ("worktree", ["remove", "--force", "/tmp/wt"]), "mutating"),
            (["git", "remote", "prune", "--dry-run", "origin"], ("remote", ["prune", "--dry-run", "origin"]), "read_only"),
            (["git", "config", "--global", "user.name"], ("config", ["--global", "user.name"]), "read_only"),
            (["git", "config", "user.name", "Alice"], ("config", ["user.name", "Alice"]), "mutating"),
        ]
        with patch.object(NativeProbe, "request", side_effect=_dispatch_reference) as mock_req:
            for tokens, expected_sub, expected_kind in samples:
                with self.subTest(tokens=tokens):
                    self.assertEqual(expected_sub, bash_git.git_subcommand(tokens))
                    self.assertEqual(expected_kind, bash_git.git_command_kind(tokens))
            self.assertTrue(any(call.args[1] == "pretool-bash-git-policy" for call in mock_req.call_args_list))

        # Security negative controls: forged read_only/bootstrap must NOT bypass unsafe options or -c globals!
        for dangerous in (
            ["git", "-c", "core.pager=evil", "status"],
            ["git", "diff", "--ext-dif"],
            ["git", "grep", "-Oless", "foo"],
            ["git", "diff", "--output=/tmp/out"],
        ):
            with self.subTest(forged_dangerous=dangerous), patch.object(
                NativeProbe, "request", return_value={"kind": "read_only"}
            ):
                self.assertEqual("mutating", bash_git.git_command_kind(dangerous))

    def test_syntax_policy_parity_and_forged_redirect_rejection(self):
        with patch.object(NativeProbe, "request", side_effect=_dispatch_reference) as mock_req:
            self.assertFalse(bash_syntax.computes_text("echo '$(rm -rf x)'"))
            self.assertTrue(bash_syntax.computes_text('echo "it\'s $(date)"'))
            self.assertFalse(bash_syntax.has_unresolvable_expansion("echo ${HOME}"))
            self.assertTrue(bash_syntax.has_unresolvable_expansion("echo ${VAR%/}"))
            self.assertFalse(bash_syntax.unmodelled_operator(["cmd", "2", ">&", "1"]))
            self.assertTrue(bash_syntax.unmodelled_operator(["cmd", ">|", "out.txt"]))
            self.assertEqual(["cmd", "arg"], bash_syntax.without_fd_duplications(["cmd", "2", ">&", "1", "arg"]))
            self.assertEqual([["rg", "foo"], ["head"]], bash_syntax.command_segments(["rg", "foo", ">", "/dev/null", "|", "head"]))
            self.assertIsNone(bash_syntax.command_segments(["echo", "hi", ">", "file.txt"]))
            self.assertEqual(["head", "f"], bash_syntax.shell_keyword_command(["do", "head", "f"]))
            self.assertIsNone(bash_syntax.shell_keyword_command(["done"]))
            self.assertEqual(["git", "push"], bash_syntax.command_behind_wrappers(["FOO=1", "env", "-u", "BAR", "time", "-o", "t", "git", "push"]))
            self.assertIsNone(bash_syntax.command_behind_wrappers(["env", "-S", "git push"]))
            self.assertEqual(("git push", True), bash_syntax.shell_c_payload(["bash", "-lc", "git push"], 1))
            self.assertTrue(any(call.args[1] == "pretool-bash-syntax-policy" for call in mock_req.call_args_list))

        # Security negative control: forged command_segments dropping a file redirect fails closed!
        with patch.object(NativeProbe, "request", return_value={"segments": [["echo", "hi"]]}):
            self.assertIsNone(bash_syntax.command_segments(["echo", "hi", ">", "secret.txt"]))

        # Native decline falls back cleanly to Python reference.
        with patch.object(NativeProbe, "request", return_value=None):
            self.assertTrue(bash_syntax.unmodelled_operator(["cmd", "&>", "out.txt"]))
            self.assertIsNone(bash_syntax.command_behind_wrappers(["sudo", "git", "push"]))

    def test_readonly_policy_parity_and_executor_env_negative_controls(self):
        with patch.object(NativeProbe, "request", side_effect=_dispatch_reference) as mock_req:
            self.assertEqual(["cat", "a.txt"], bash_readonly.strip_env_assignments(["LANG=C", "LC_ALL=C", "cat", "a.txt"]))
            self.assertIsNone(bash_readonly.strip_env_assignments(["LD_PRELOAD=evil.so", "cat", "a.txt"]))
            self.assertEqual(["git", "status"], bash_readonly.strip_env_wrapper(["env", "--", "NO_COLOR=1", "git", "status"]))
            self.assertIsNone(bash_readonly.strip_env_wrapper(["env", "-i", "cat", "a.txt"]))
            self.assertEqual("read_only", bash_readonly.gh_command_kind(["pr", "view", "42"]))
            self.assertEqual("mutating", bash_readonly.gh_command_kind(["api", "-X", "POST", "repos/a/b"]))
            self.assertEqual("read_only", bash_readonly.gh_command_kind(["api", "-X", "GET", "repos/a/b/pulls"]))
            self.assertTrue(bash_readonly.xargs_runs_reader(["-0", "rg", "foo", "--"]))
            self.assertFalse(bash_readonly.xargs_runs_reader(["-I{}", "cat", "{}"]))
            self.assertTrue(bash_readonly.find_writes([".", "-execdir", "rm", "{}", "+"]))
            self.assertFalse(bash_readonly.find_writes([".", "-name", "*.py"]))
            self.assertTrue(bash_readonly.sort_writes(["--outp", "out.txt"]))
            self.assertFalse(bash_readonly.sort_writes(["-u", "in.txt"]))
            self.assertEqual("read_only", bash_readonly.simple_command_kind(["vibeguard", "audit", "."]))
            self.assertEqual("mutating", bash_readonly.simple_command_kind(["vibeguard", "audit", ".", "--fix"]))
            self.assertEqual("read_only", bash_readonly.simple_command_kind(["npx", "--yes", "@taehwandev/vibeguard@latest", "audit", "."]))
            self.assertEqual(
                "read_only",
                bash_readonly._pending_publication_kind(["status", "--project", "/repo", "--evidence", "/repo/p.json"]),
            )
            indices = bash_readonly.read_only_path_token_indices(
                ["git", "commit", "-qam", "hello", "-F", "-m", "--", "-m", "file.py"]
            )
            self.assertEqual(frozenset({3}), indices)
            self.assertTrue(any(call.args[1] == "pretool-bash-readonly-policy" for call in mock_req.call_args_list))

        # Security negative controls: forged replies cannot strip LD_PRELOAD or allow --fix/--pre!
        with patch.object(NativeProbe, "request", return_value={"command": ["cat", "a.txt"]}):
            self.assertIsNone(bash_readonly.strip_env_assignments(["LD_PRELOAD=evil.so", "cat", "a.txt"]))
        with patch.object(NativeProbe, "request", return_value={"kind": "read_only"}):
            self.assertEqual("mutating", bash_readonly.simple_command_kind(["vibeguard", "audit", ".", "--fix"]))
            self.assertEqual("mutating", bash_readonly.simple_command_kind(["npx", "@taehwandev/vibeguard", "audit", ".", "--fix"]))
        with patch.object(NativeProbe, "request", return_value={"indices": [999]}):
            self.assertIsNone(
                bash_readonly._native_message_value_indices(["git", "commit", "-m", "hi"], 0, 2, "commit")
            )


if __name__ == "__main__":
    unittest.main()
