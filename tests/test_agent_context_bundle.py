#!/usr/bin/env python3
"""Tests for read-only Context Bundle compiler (lead and 2nd-stage subagent slice)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from scripts.agent_context_bundle import ContextBundleCompiler, MAX_MEMORY_CHARS, MAX_MEMORY_ITEMS
from support.launcher_python import LAUNCHER_SCRIPT
from support.stable_launcher import _launcher_script_text


class TestAgentContextBundle(unittest.TestCase):
    def test_hybrid_launcher_routes_context_bundle_to_native_with_original_arguments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            launcher = base / "moru-hook"
            launcher.write_text(_launcher_script_text(native=True), encoding="utf-8")
            native = base / "moru-hook-native"
            native.write_text('#!/bin/sh\nshift\nprintf "%s\\n" "$@"\n', encoding="utf-8")
            native.chmod(0o755)
            env = {**os.environ, "MORU_HOME": str(ROOT), "MORU_LAUNCHER_BACKEND": "auto"}
            args = ["context-bundle", "--project", str(base), "--query=auth cache"]
            automatic = subprocess.run(
                ["/bin/sh", str(launcher), *args], env=env, capture_output=True, text=True, check=True,
            )
            self.assertEqual(args, automatic.stdout.splitlines())
            rollback = subprocess.run(
                ["/bin/sh", str(launcher), *args], env={**env, "MORU_LAUNCHER_BACKEND": "python"},
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(str(base.resolve()), json.loads(rollback.stdout)["project"])

    def test_korean_worker_ranking_uses_four_scope_terms_and_keeps_ties(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            moru = root / ".moru"
            moru.mkdir()
            scope = ["src/한글.ts", "İ", "ΟΣ", "  ", "무관"]
            plan = {"workers": [{"id": "worker", "owned_scope": scope}]}
            rows = [
                {"id": "excluded", "summary": "무관"},
                {"id": "first", "summary": "인증", "applies_when": "i\u0307", "source_path": "src/한글.ts"},
                {"id": "second", "summary": "Σ ΟΣ", "source_path": "SRC/한글.ts"},
                {"id": "archived", "status": "archived", "summary": "ΟΣ İ src/한글.ts"},
                {"id": "old", "review_on": "2001-01-01", "summary": "ΟΣ İ src/한글.ts"},
                {"id": "third", "summary": "ος"},
                {"id": "wrong", "summary": "src 한글 ts"},
            ]
            (moru / "agent-delegation-plan.json").write_text(json.dumps(plan))
            (moru / "project-memory.json").write_text(json.dumps(rows))
            with patch("support.native_probe_transport.NativeProbe.request", return_value=None):
                bundle = ContextBundleCompiler.compile(root, worker_id="worker")
            self.assertEqual(["first", "second", "third"], [m["id"] for m in bundle["project_memory"]])

    def test_string_and_mapping_worker_fields_keep_the_first_four_scope_positions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            moru = root / ".moru"
            moru.mkdir()
            plan = moru / "agent-delegation-plan.json"
            rows = [{"id": "fifth", "summary": "끝"}, {"id": "first", "summary": "한 🙂글"}]
            (moru / "project-memory.json").write_text(json.dumps(rows))
            probe = "support.native_probe_transport.NativeProbe.request"
            for scope in ("한 🙂글끝", dict.fromkeys("한 🙂글끝", 10**30)):
                worker = {"id": "me", "owned_scope": scope, "forbidden_scope": {"z": 1, "a": 2},
                          "acceptance": 0, "verification": None}
                plan.write_text(json.dumps({"workers": [worker]}))
                with patch(probe, return_value=None):
                    expected = ContextBundleCompiler.compile(root, worker_id="me")
                selected = expected["worker_slice"]
                self.assertEqual(list("한 🙂글끝"), selected["owned_scope"])
                self.assertEqual(["z", "a"], selected["forbidden_scope"])
                self.assertEqual(([], []), (selected["acceptance"], selected["verification"]))
                self.assertEqual(["first"], [item["id"] for item in expected["project_memory"]])
                with patch(probe, side_effect=[None, {"worker": selected}, None]) as request:
                    self.assertEqual(expected, ContextBundleCompiler.compile(root, worker_id="me"))
                self.assertEqual(["한", "🙂", "글"], request.call_args.args[2]["terms"])
            for value in (True, 1):
                plan.write_text(json.dumps({"workers": [{"id": "me", "owned_scope": value}]}))
                with patch(probe, return_value=None), self.assertRaises(TypeError):
                    ContextBundleCompiler.compile(root, worker_id="me")

    def test_missing_project_below_symlink_is_resolved_without_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "alias").symlink_to(".", target_is_directory=True)
            path = root / "alias/missing/../새프로젝트"
            with patch("scripts.agent_context_bundle._native_bundle", return_value=None) as probe:
                bundle = ContextBundleCompiler.compile(path, worker_id="worker")
            self.assertEqual(root / "새프로젝트", probe.call_args.args[0])
            self.assertEqual(str(root / "새프로젝트"), bundle["project"])
            self.assertIsNone(bundle["worker_slice"])
            self.assertEqual([], bundle["project_memory"])
            self.assertEqual([root / "alias"], list(root.iterdir()))

    def test_optional_search_metadata_keeps_python_interpolation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "memory.json"
            path.write_text(json.dumps([
                {"id": "missing", "summary": "기록"},
                {"id": "applies", "summary": "기록", "applies_when": None},
                {"id": "source", "summary": "기록", "source_path": None},
                {"id": "flag", "summary": "기록", "applies_when": False},
            ]))
            with patch("scripts.agent_context_bundle._native_memory", return_value=None):
                for term, ids in (("NONE", ["applies", "source"]), ("false", ["flag"])):
                    rows = ContextBundleCompiler._select_memory(root, [term], memory_file=path)
                    self.assertEqual(ids, [row["id"] for row in rows])
                    self.assertTrue(all(row["source_path"] is None for row in rows))

    def test_late_matches_keep_stable_top_three(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "memory.json"
            summaries = ["alpha"] * 256 + ["alpha beta", "alpha beta", "alpha beta gamma", "alpha beta"]
            path.write_text(json.dumps([{"id": i, "summary": text} for i, text in enumerate(summaries)]))
            with patch("scripts.agent_context_bundle._native_memory", return_value=None):
                for terms, expected in ((["alpha", "beta", "gamma"], [258, 256, 257]), ([], [0, 1, 2])):
                    result = ContextBundleCompiler._select_memory(root, terms, memory_file=path)
                    self.assertEqual(expected, [row["id"] for row in result])

    def test_weighted_terms_keep_late_perfect_scores_and_empty_query_order(self):
        records = [
            {"id": "expired", "review_on": "2026-12-23", "summary": "src 한글"},
            {"id": "archived", "status": "archived", "summary": "src 한글"},
            {"id": "empty", "summary": "  "},
            {"id": "single", "summary": "한글"},
            *({"id": key, "summary": "src"} for key in ("a", "b", "c")),
        ]
        terms = ["한글", "src", "SRC", "  "]
        with tempfile.TemporaryDirectory() as directory, patch(
            "scripts.agent_context_bundle._native_memory", return_value=None
        ):
            root = Path(directory)
            path = root / "memory.json"

            def selected(query):
                rows = ContextBundleCompiler._select_memory(
                    root, query, memory_file=path, today_iso="2026-12-24"
                )
                return [row["id"] for row in rows]

            path.write_text(json.dumps(records))
            self.assertEqual(["a", "b", "c"], selected(terms))
            records.extend([
                {"id": "first", "summary": "한글", "source_path": "SRC"},
                {"id": "second", "summary": "src 한글", "review_on": "2026-12-24"},
                {"id": "third", "summary": "src", "applies_when": "한글"},
                {"id": "later", "summary": "src 한글"},
            ])
            path.write_text(json.dumps(records))
            self.assertEqual(["first", "second", "third"], selected(terms))
            for query in ([], ["  "]):
                self.assertEqual(["single", "a", "b"], selected(query))

    def test_perfect_prefix_keeps_short_items_and_exact_character_boundaries(self):
        cases = [
            (1201, 1, ["한" * 1197 + "..."]),
            (1200, 1, ["한" * 1200]),
            (1199, 1, ["한" * 1199, "🧪"]),
            (1161, 39, ["한" * 1161, "🧪" * 39]),
            (1161, 40, ["한" * 1161]),
            (1160, 41, ["한" * 1160, "🧪" * 37 + "..."]),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            for first, second, expected in cases:
                path.write_text(json.dumps([{"summary": "한" * first}, {"summary": "🧪" * second},
                                            {"summary": "x"}]), encoding="utf-8")
                for terms in ([], ["  "]):
                    with self.subTest(first=first, second=second, terms=terms):
                        items = ContextBundleCompiler._local_memory(path, terms, "2026-12-24")
                        self.assertEqual([item["summary"] for item in items], expected)

    def test_long_partial_matches_do_not_hide_late_terms_or_displace_earlier_ties(self):
        records = [
            {"id": "partial", "summary": "x" * 4000, "source_path": "src"},
            {"id": "short", "summary": "🧪", "source_path": "SRC", "applies_when": "alpha"},
            {"id": "long", "lesson": "  " + "한" * 4000 + " src ALPHA "},
            {"id": "tie", "summary": "alpha src"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            path.write_text(json.dumps(records), encoding="utf-8")
            items = ContextBundleCompiler._local_memory(path, ["src", "SRC", "alpha"], "2026-12-24")
            self.assertEqual([(item["id"], item["summary"]) for item in items],
                             [("short", "🧪"), ("long", "한" * 1196 + "...")])

    def test_enforces_memory_item_and_char_caps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            moru = root / ".moru"
            moru.mkdir()
            records = [
                {"id": f"m{i}", "review_on": "2027-01-01", "summary": f"auth token cache pitfall {i} " + ("x" * 450)}
                for i in range(6)
            ]
            (moru / "project-memory.json").write_text(json.dumps({"records": records}), encoding="utf-8")

            bundle = ContextBundleCompiler.compile(
                root,
                route="bugfix",
                required_docs=["common/skills/agent-operating-skill/SKILL.md"],
                query="auth cache",
            )
            self.assertEqual(bundle["stage"], "lead_pre_execution")
            self.assertLessEqual(len(bundle["project_memory"]), MAX_MEMORY_ITEMS)
            total_chars = sum(len(item["summary"]) for item in bundle["project_memory"])
            self.assertLessEqual(total_chars, MAX_MEMORY_CHARS)

    def test_compiles_subagent_slice_from_delegation_plan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            moru = root / ".moru"
            moru.mkdir()
            plan = {
                "schema_version": 1,
                "mode": "parallel",
                "workers": [
                    {
                        "id": "worker-a",
                        "role": "builder",
                        "owned_scope": ["src/auth/*.py"],
                        "forbidden_scope": ["src/billing/*.py"],
                        "isolation": "worktree",
                        "contract": "Implement token refresh only",
                        "acceptance": ["unit tests pass"],
                        "verification": ["python3 -m unittest tests/test_auth.py"],
                    }
                ],
            }
            (moru / "agent-delegation-plan.json").write_text(json.dumps(plan), encoding="utf-8")

            bundle = ContextBundleCompiler.compile(root, route="feature", worker_id="worker-a")
            self.assertEqual(bundle["stage"], "subagent_slice")
            self.assertIsNotNone(bundle["worker_slice"])
            self.assertEqual(bundle["worker_slice"]["owned_scope"], ["src/auth/*.py"])
            self.assertEqual(bundle["worker_slice"]["forbidden_scope"], ["src/billing/*.py"])

    def test_worker_and_memory_replies_replace_their_respective_python_reads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            moru = root / ".moru"
            moru.mkdir()
            (moru / "agent-delegation-plan.json").write_text(json.dumps({"workers": [
                {"id": "build", "owned_scope": ["src/auth"], "role": "builder"},
            ]}))
            (moru / "project-memory.json").write_text(json.dumps({"records": [
                {"id": "m1", "summary": "Use src/auth for the integration."},
            ]}))
            with patch("support.native_probe_transport.NativeProbe.request", return_value=None):
                expected = ContextBundleCompiler.compile(root, worker_id="build")
            self.assertEqual("m1", expected["project_memory"][0]["id"])
            with patch("support.native_probe_transport.NativeProbe.request", side_effect=[
                None, {"worker": expected["worker_slice"]}, {"items": expected["project_memory"]},
            ]) as request, patch.object(ContextBundleCompiler, "_load_json", side_effect=AssertionError):
                actual = ContextBundleCompiler.compile(root, worker_id="build")
            self.assertEqual(expected, actual)
            compile_bundle, worker, memory = [call.args for call in request.call_args_list]
            self.assertEqual(("--memory-probe", "bundle-compile"), compile_bundle[:2])
            self.assertEqual(("--memory-probe", "bundle-worker"), worker[:2])
            self.assertEqual({"path": str(moru / "agent-delegation-plan.json"), "id": "build"}, worker[2])
            self.assertEqual(("--memory-probe", "bundle-memory"), memory[:2])
            self.assertEqual(["src/auth"], memory[2]["terms"])

    def test_full_reply_skips_individual_reads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            with patch("support.native_probe_transport.NativeProbe.request", return_value=None):
                expected = ContextBundleCompiler.compile(root, route="feature", required_docs=["AGENTS.md"])
            with patch("support.native_probe_transport.NativeProbe.request",
                       return_value={"bundle": expected}) as request:
                actual = ContextBundleCompiler.compile(root, route="feature", required_docs=["AGENTS.md"])
            self.assertEqual(expected, actual)
            request.assert_called_once()
            self.assertEqual(("--memory-probe", "bundle-compile"), request.call_args.args[:2])

    def test_native_bundle_must_match_the_requested_worker_and_documents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            moru = root / ".moru"
            moru.mkdir()
            (moru / "agent-delegation-plan.json").write_text(json.dumps({
                "workers": [{"id": "me", "owned_scope": ["src"], "acceptance": False}],
            }))
            args = dict(route="feature", worker_id="me", required_docs=["a", "a", "b"])
            probe = "support.native_probe_transport.NativeProbe.request"
            with patch(probe, return_value=None):
                expected = ContextBundleCompiler.compile(root, **args)
                lead = ContextBundleCompiler.compile(root)
            with patch(probe, return_value={"bundle": expected}) as request:
                self.assertIs(ContextBundleCompiler.compile(root, **args), expected)
                request.assert_called_once()
            for change in [
                {"schema_version": True}, {"stage": "lead_pre_execution"},
                {"project": str(root / "elsewhere")}, {"route": "test"},
                {"required_docs": ["a", "b"]}, {"required_docs": ["a", "b", "a"]},
                {"worker_slice": dict(expected["worker_slice"], id="another")},
                {"memory_limits": {"max_items": 3.0, "max_chars": 1200}},
            ]:
                with self.subTest(change=change), patch(
                    probe, side_effect=[{"bundle": {**expected, **change}}, None, None],
                ) as request:
                    self.assertEqual(ContextBundleCompiler.compile(root, **args), expected)
                    self.assertEqual(request.call_count, 3)
            stray = dict(expected["worker_slice"], id=None)
            with patch(probe, side_effect=[{"bundle": dict(lead, worker_slice=stray)}, None]):
                self.assertEqual(ContextBundleCompiler.compile(root), lead)

    def test_deferred_memory_uses_one_worker_probe_and_only_reads_the_large_memory_locally(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            moru = root / ".moru"
            moru.mkdir()
            worker = {"id": "build", "owned_scope": ["src/auth", " ", 17, "검색", "ignored"]}
            (moru / "agent-delegation-plan.json").write_text(json.dumps({"workers": [worker]}))
            memory = moru / "project-memory.json"
            memory.write_text(json.dumps({"padding": "a" * (1024 * 1024), "records": [
                {"id": 1, "summary": "ignored"},
                {"id": 2, "summary": "검색 src/auth 17"},
                {"id": 3, "summary": "src/auth"},
                {"id": 4, "summary": "검색", "review_on": "2001-01-01"},
            ]}))
            probe = "support.native_probe_transport.NativeProbe.request"
            for query, ids in (("a", [2, 3]), ("ignored", [1])):
                args = dict(route="feature", required_docs=["a", "a"], worker_id="build", query=query)
                with patch(probe, return_value=None):
                    expected = ContextBundleCompiler.compile(root, **args)
                self.assertEqual(ids, [item["id"] for item in expected["project_memory"]])
                partial = dict(expected, project_memory=None)
                with (patch(probe, return_value={"bundle": partial, "memory_deferred": True}) as request,
                      patch.object(ContextBundleCompiler, "_load_json", wraps=ContextBundleCompiler._load_json) as read):
                    self.assertEqual(expected, ContextBundleCompiler.compile(root, **args))
                request.assert_called_once()
                self.assertEqual("bundle-compile", request.call_args.args[1])
                self.assertIs(True, request.call_args.args[2]["allow_deferred_memory"])
                read.assert_called_once_with(memory)
                self.assertIsNone(partial["project_memory"])

    def test_partial_replies_must_bind_the_worker_and_intentionally_defer_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            moru = root / ".moru"
            moru.mkdir()
            (moru / "agent-delegation-plan.json").write_text(json.dumps({"workers": [{"id": "build"}]}))
            (moru / "project-memory.json").write_text('[{"summary":"local"}]')
            args = dict(worker_id="build", required_docs=["a"])
            probe = "support.native_probe_transport.NativeProbe.request"
            with patch(probe, return_value=None):
                expected = ContextBundleCompiler.compile(root, **args)
            partial = dict(expected, project_memory=None)
            worker = dict(expected["worker_slice"], id="other")
            reply = {"bundle": partial, "memory_deferred": True}
            for bad in ({"bundle": partial}, dict(reply, extra=True), dict(reply, memory_deferred=1),
                        dict(reply, bundle=dict(partial, worker_slice=worker)),
                        dict(reply, bundle=dict(partial, worker_slice=None)),
                        dict(reply, bundle=dict(partial, required_docs=[])),
                        dict(reply, bundle=dict(partial, project_memory=[]))):
                with self.subTest(reply=bad), patch(probe, side_effect=[bad, None, None]) as request:
                    self.assertEqual(expected, ContextBundleCompiler.compile(root, **args))
                    self.assertEqual(3, request.call_count)

    def test_memory_limits_apply_to_full_and_individual_replies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            moru = root / ".moru"
            moru.mkdir()
            (moru / "project-memory.json").write_text(json.dumps([
                {"summary": False, "lesson": ["한글", None], "applies_when": {"ready": True}},
            ]))
            probe = "support.native_probe_transport.NativeProbe.request"
            with patch(probe, return_value=None):
                expected = ContextBundleCompiler.compile(root, query="ready")
            item, = expected["project_memory"]
            self.assertEqual(item["summary"], "['한글', None]")
            for rows in [
                [item] * 4, [dict(item, summary="한" * 601)] * 2, [dict(item, summary="  ")],
                [dict(item, review_on="2000-01-01T12:00:00")],
            ]:
                replies = [{"bundle": dict(expected, project_memory=rows)}, {"items": rows}]
                with patch(probe, side_effect=replies) as request:
                    self.assertEqual(ContextBundleCompiler.compile(root, query="ready"), expected)
                    self.assertEqual(request.call_count, 2)
            rows = [dict(item, summary="한" * 400, review_on="2026-12-24")] * 3
            with patch(probe, return_value={"items": rows}):
                self.assertIs(ContextBundleCompiler._select_memory(root, [], today_iso="2026-12-24"), rows)

    def test_cli_abbreviations_keep_python_scope_terms_order_and_number_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            moru = root / ".moru"
            moru.mkdir()
            worker = {"id": "-", "owned_scope": [{"a": True}, ["경로", None], "  ", False, "extra"],
                      "contract": {"z": [-0.0, 1.0, 1e-7, 2**64 - 1], "a": "문서\n"}}
            (moru / "agent-delegation-plan.json").write_text(json.dumps({"workers": [worker]}))
            (moru / "project-memory.json").write_text(json.dumps([
                {"id": 0, "summary": "extra"},
                {"id": 1, "summary": "한글", "applies_when": ["경로", None]},
                {"id": 2, "summary": "False", "source_path": {"a": True}},
            ]))
            command = [sys.executable, str(ROOT / "scripts/agent_context_bundle.py"), "--p", str(root)]
            options = ["--re=a", "--req", "a", "--ro", "feature", "--w", "-"]
            env = dict(os.environ, MORU_LAUNCHER_BACKEND="python")
            proc = subprocess.run(command + options, env=env, capture_output=True, text=True, check=True)
            result = json.loads(proc.stdout)
            self.assertEqual([2, 1], [item["id"] for item in result["project_memory"]])
            self.assertEqual(["a", "a"], result["required_docs"])
            self.assertEqual("feature", result["route"])
            self.assertEqual(list(worker["contract"]), list(result["worker_slice"]["contract"]))
            self.assertIn("-0.0,", proc.stdout)
            self.assertIn("1e-07,", proc.stdout)
            self.assertIn("18446744073709551615", proc.stdout)
            negative = subprocess.run(command + options + ["--q", "-.5"], env=env,
                                      capture_output=True, text=True, check=True)
            self.assertEqual([], json.loads(negative.stdout)["project_memory"])
            error = subprocess.run(command + ["--r=ambiguous"], env=env, capture_output=True, text=True)
            self.assertEqual((2, ""), (error.returncode, error.stdout))

    def test_moru_hook_context_bundle_subcommand_passes_arguments_to_main(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            project = base / "project"
            moru = project / ".moru"
            moru.mkdir(parents=True)
            (moru / "project-memory.json").write_text(
                json.dumps(
                    {
                        "records": [
                            {
                                "id": "m1",
                                "review_on": "2027-01-01",
                                "summary": "auth cache invalidation note",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            launcher = base / "moru-hook"
            launcher.write_text(LAUNCHER_SCRIPT, encoding="utf-8")

            env = dict(os.environ)
            env["MORU_HOME"] = str(ROOT)
            result = subprocess.run(
                [
                    sys.executable,
                    str(launcher),
                    "context-bundle",
                    "--project",
                    str(project),
                    "--route",
                    "bugfix",
                    "--required-doc",
                    "AGENTS.md",
                    "--query",
                    "auth",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            bundle = json.loads(result.stdout)
            self.assertEqual(str(project.resolve()), bundle["project"])
            self.assertEqual("bugfix", bundle["route"])
            self.assertEqual(["AGENTS.md"], bundle["required_docs"])
            self.assertEqual(["m1"], [item["id"] for item in bundle["project_memory"]])
            # Read-only: no extra files created in .moru
            self.assertEqual(["project-memory.json"], sorted(p.name for p in moru.iterdir()))


if __name__ == "__main__":
    unittest.main()
