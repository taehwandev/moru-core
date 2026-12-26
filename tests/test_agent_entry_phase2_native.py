#!/usr/bin/env python3
"""Focused Phase 2 tests for Unit #3 agent-entry Rust policy operations."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_project_discovery as discovery
import agent_project_search as search
import agent_project_types as types
import agent_workspace_registry as ws_reg
import agent_workspace_scope as ws_scope
from support import project_discovery_native as native_disc
from support.native_probe_transport import (
    NativeProbe,
    _ISOLATED_COMPLETION_OPERATIONS,
    _process_environment,
)

SPEC = importlib.util.spec_from_file_location("agent_entry_cli_phase2", SCRIPTS / "agent-entry.py")
assert SPEC and SPEC.loader
agent_entry_cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(agent_entry_cli)

PHASE2_OPS = (
    "agent-entry-cli-policy",
    "agent-entry-scope-policy",
    "agent-entry-discovery-policy",
)


class AgentEntryPhase2NativeTests(unittest.TestCase):
    def test_text_result_exact_body_exit_and_declines(self):
        for status, code in (("selected", 0), ("ambiguous", 2), ("not_found", 3)):
            manifest = {"status": status, "runtime": "codex", "next_steps": ["읽기"]}
            if status == "selected":
                manifest["selected_project"] = {"path": "/repo", "instruction_files": ["AGENTS.md"]}
            elif status == "ambiguous":
                manifest["candidates"] = [{"path": "/b", "confidence": 90}, {"path": "/a", "confidence": 90}]
            expected = {"text": discovery.format_entry_text(manifest), "exit_code": code}
            exact = expected.copy()
            for reply in (exact, None, OSError(), dict(expected, exit_code=False),
                          dict(expected, text=expected["text"] + "\nforged"), dict(expected, extra=True)):
                with self.subTest(status=status, reply=reply), patch.object(
                    NativeProbe, "request", side_effect=[reply]
                ) as probe:
                    result = agent_entry_cli._entry_text_result(manifest)
                    self.assertEqual(result, expected)
                    self.assertIs(type(result["exit_code"]), int)
                    self.assertEqual(result is reply, reply is exact)
                    probe.assert_called_once_with("--completion-probe", "agent-entry-text-result", manifest)

    def test_source_plan_admission_and_projection(self):
        for cwd, slug, match, admit in ((False, False, False, False), (True, False, False, True),
                                        (True, True, False, False), (True, True, True, True)):
            flags = dict(has_cwd=cwd, explicit_slug=slug, cwd_matches=match)
            with patch.object(NativeProbe, "available", return_value=False):
                reference = discovery._source_plan(**flags)
            self.assertEqual(admit, reference["cwd"] is not None)
            self.assertEqual([130, 120, 100, 35], [reference[k][0] for k in ("request_path", "registry", "name", "marker")])
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value=reference,
            ) as probe:
                self.assertIs(reference, discovery._source_plan(**flags))
                probe.assert_called_once_with("--completion-probe", "agent-entry-source-plan", flags)

    def test_source_plan_rejects_forged_cwd_and_scores(self):
        flags = dict(has_cwd=True, explicit_slug=True, cwd_matches=False)
        with patch.object(NativeProbe, "available", return_value=False):
            ref = discovery._source_plan(**flags)
        for reply in (None, {}, dict(ref, cwd=[65, "current working directory is inside a project"]),
                      dict(ref, name=[100.0, ref["name"][1]]), dict(ref, marker=ref["name"]), dict(ref, extra=True)):
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value=reply,
            ):
                result = discovery._source_plan(**flags)
                self.assertIsNot(result, reply)
                self.assertEqual(ref, result)

    def test_operations_registered_isolated_and_strip_credentials(self) -> None:
        env = {"HOME": "/tmp/home", "OPENROUTER_API_KEY": "sk-secret", "GH_TOKEN": "gh-secret"}
        for op in (*PHASE2_OPS, "agent-entry-source-plan", "agent-entry-text-result"):
            with self.subTest(op=op):
                self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)
                with patch.dict(os.environ, env, clear=True):
                    isolated = _process_environment("--completion-probe", op)
                self.assertIsNotNone(isolated)
                self.assertNotIn("OPENROUTER_API_KEY", isolated)
                self.assertNotIn("GH_TOKEN", isolated)
                self.assertEqual("/tmp/home", isolated["HOME"])

    def test_cli_parse_and_report_output_plan_reject_forged_replies(self) -> None:
        argv = ["--req", "fix app", "--run=codex", "--max-depth", "3", "--form", "json"]
        expected = {
            "status": "ok", "request": "fix app", "cwd": "/ws", "runtime": "codex",
            "command": "task", "registry": None, "search_roots": [], "max_depth": 3,
            "include_default_search_roots": False, "format": "json",
            "exit_code": 0, "error_kind": None, "error_detail": None,
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as probe,
        ):
            self.assertIs(expected, agent_entry_cli.validate_entry_cli_args(argv, default_cwd="/ws"))
            probe.assert_called_once_with("--completion-probe", "agent-entry-cli-policy", {
                "mode": "parse_cli", "argv": argv, "default_cwd": "/ws",
            })

        # Forged ok reply cannot mask ambiguous option, bad choice, or missing --request.
        for bad_argv, kind in (
            (["--re", "x"], "ambiguous_option"),
            (["--request", "x", "--runtime", "bad"], "invalid_choice"),
            (["--request", "x", "--max-depth", "nope"], "invalid_int"),
            (["--format", "json"], "missing_required"),
        ):
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=expected),
            ):
                res = agent_entry_cli.validate_entry_cli_args(bad_argv, default_cwd="/ws")
                self.assertEqual("error", res["status"])
                self.assertEqual(kind, res["error_kind"])
                self.assertIs(2, res["exit_code"])

        # Forged use_native_text=True cannot substitute a mismatched project path in report text.
        manifest = {
            "status": "selected", "runtime": "codex",
            "selected_project": {"path": "/ws/real-app", "instruction_files": ["AGENTS.md"]},
            "candidates": [], "guidance": {"advisory": True, "required_docs": [], "missing": []},
        }
        forged_plan = {"exit_code": 0, "output_mode": "native_text", "use_native_text": True}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_plan),
        ):
            plan = agent_entry_cli._plan_entry_exit_and_output(
                manifest, "text", "status: selected\nruntime: codex\nproject: /evil/other\n"
            )
            self.assertFalse(plan["use_native_text"])
            self.assertEqual("fallback_text", plan["output_mode"])
            self.assertIs(0, plan["exit_code"])

    def test_scope_policy_scoring_and_normalization_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            core = root / "moru-core"
            app = root / "Moru"
            for repo in (core, app):
                repo.mkdir()
                (repo / ".git").mkdir()
            registry = {
                "workspace_groups": [
                    {"disabled": True, "name": "hidden", "members": []},
                    {
                        "name": "moru",
                        "aliases": ["moru", "모루"],
                        "members": [
                            {"disabled": True, "root": str(core)},
                            {"role": "core", "root": str(core), "aliases": ["코어"]},
                            {"role": "desktop", "root": str(app), "aliases": ["앱"]},
                        ],
                    },
                ],
            }

            # Forged promotion cannot let group-name folder outrank sibling.
            forged_add = {"additions": [{
                "path": str(app), "base_score": 120,
                "reason": "workspace group member alias matched request",
                "source": "workspace_group", "aliases": ["moru", "모루", "desktop", "Moru", "앱"],
            }]}
            cands: dict[Path, types.ProjectCandidate] = {}
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=forged_add) as probe,
            ):
                ws_scope.add_workspace_group_candidates(cands, registry, "moru fix something")
            self.assertEqual(cands[core].confidence, cands[app].confidence)
            self.assertTrue(any(c.args[1] == "agent-entry-scope-policy" for c in probe.call_args_list))

            # Forged normalization cannot inject disabled groups.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"groups": [{"name": "hidden", "aliases": [], "members": []}]}),
            ):
                normalized = ws_reg.normalize_workspace_groups_policy(registry)
            self.assertEqual(1, len(normalized))
            self.assertEqual("moru", normalized[0]["name"])
            self.assertEqual(2, len(normalized[0]["members"]))

    def test_discovery_policy_native_args_reply_score_merge_and_scan_roots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "demo"
            repo.mkdir()
            (repo / ".git").mkdir()
            (repo / "AGENTS.md").write_text("# agents\n", encoding="utf-8")

            # Forged confidence score or forged merge fails closed to Python reference.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"confidence": 999}) as probe,
            ):
                cand = search.build_candidate(repo, 100, "registry", "registry")
                self.assertEqual(135, cand.confidence)
                self.assertEqual("agent-entry-discovery-policy", probe.call_args.args[1])

            other = types.ProjectCandidate(path=repo, confidence=150, reasons=["request"], aliases=["demo"])
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"confidence": 1, "reasons": [], "instruction_files": [], "markers": [], "sources": [], "aliases": []}),
            ):
                cand.merge(other)
            self.assertEqual(150, cand.confidence)
            self.assertEqual(["registry", "request"], cand.reasons)

            # Forged scan_roots cannot inject arbitrary directories.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"scan_roots": ["/evil"]}),
            ):
                roots = discovery._scan_roots({"search_roots": [str(root)]}, [repo], False)
            self.assertEqual([root, repo], roots)

            # Forged valid=True in native_discovery reply cannot accept mismatched exit code.
            fake_home = root / "home"
            fake_bin = fake_home / ".moru/bin/moru-hook-native"
            fake_bin.parent.mkdir(parents=True)
            fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            fake_done = subprocess.CompletedProcess(
                args=[], returncode=0,
                stdout=json.dumps({
                    "status": "ambiguous", "candidates": [], "selected_project": None,
                    "entry": {"moru": {}, "runtime_launch": None},
                }).encode("utf-8"),
                stderr=b"",
            )
            with (
                patch.dict(os.environ, {"HOME": str(fake_home)}, clear=True),
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(
                    NativeProbe,
                    "request",
                    side_effect=lambda _, op, payload: (
                        {"valid": True} if payload.get("mode") == "validate_native_discovery_reply"
                        else None
                    ),
                ),
                patch.object(native_disc.subprocess, "run", return_value=fake_done),
            ):
                self.assertIsNone(
                    native_disc.native_discovery(
                        "demo", root, search_roots=(), registry_snapshot={},
                        max_depth=2, include_default_search_roots=False, entry_runtime="codex",
                    )
                )

        # Native unavailable fallback never calls NativeProbe.request.
        with (
            patch.object(NativeProbe, "available", return_value=False),
            patch.object(NativeProbe, "request", side_effect=AssertionError("must not invoke native")),
        ):
            res = agent_entry_cli.validate_entry_cli_args(["--request", "hi"], default_cwd="/ws")
            self.assertEqual("ok", res["status"])
            self.assertEqual([], ws_reg.normalize_workspace_groups_policy({}))

        # End-to-end agent-entry.py CLI rejects forged report text and falls back.
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp).resolve()
            proj = ws / "solo-app"
            proj.mkdir()
            (proj / ".git").mkdir()
            (proj / "AGENTS.md").write_text("# agents\n", encoding="utf-8")
            buf = io.StringIO()
            with (
                patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}),
                patch.object(NativeProbe, "available", return_value=False),
                patch.object(
                    NativeProbe, "request",
                    return_value={"text": "status: selected\nruntime: codex\nproject: /evil\n"},
                ),
                contextlib.redirect_stdout(buf),
            ):
                rc = agent_entry_cli.main(["--request", "solo-app", "--cwd", str(proj), "--runtime", "codex"])
            self.assertEqual(0, rc)
            self.assertIn(f"project: {proj}", buf.getvalue())
            self.assertNotIn("/evil", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
