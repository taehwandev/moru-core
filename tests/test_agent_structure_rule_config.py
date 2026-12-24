from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from agent_structure_rule_config import load_structure_rule_configs


class StructureRuleConfigTests(unittest.TestCase):
    def test_multiple_rules_share_reads_and_preserve_interleaved_diagnostics(self):
        import agent_structure_rules as rules

        paths = [Path("src/a.ts"), Path("src/b.ts"), Path("unrelated/c.ts")]
        policy = {"name": "first", "paths": ["src"], "forbidden_imports": ["./bad"]}
        config = {"path": "cfg", "payload": {"rules": [
            policy, 42, dict(policy, name="second", paths=["src/a.ts"]),
            dict(policy, name="third", paths=["src/[b].ts"])]}}
        with patch.object(rules, "imports_for_path", return_value=["./bad"]) as read, patch.object(
            rules, "NativeProbe"
        ) as probe:
            def failures(groups):
                probe.request.reset_mock()
                read.reset_mock()
                probe.request.return_value = {"import_groups": groups}
                result = {"failures": [], "checked_paths": []}
                rules.apply_config(ROOT, paths, {}, lambda *_: True, lambda _: False, config, result)
                self.assertEqual([ROOT / p for p in paths[:2]], [call.args[0] for call in read.call_args_list])
                probe.request.assert_called_once()
                self.assertEqual(2, len(probe.request.call_args.args[2]["import_rows"]))
                return result["failures"]

            expected = failures(None)
            self.assertEqual(5, len(expected))
            self.assertIn("rule #2", expected[2])
            first = {"index": 0, "blocked": [0], "denied": False}
            second = dict(first, index=1)
            with patch.object(rules, "_local_decisions", wraps=rules._local_decisions) as local:
                self.assertEqual(expected, failures([[first, second], [first], None]))
                local.assert_called_once()
            for bad in ([second, first], [], [dict(first, index=False), second], [dict(first, blocked=[]), second]):
                self.assertEqual(expected, failures([bad, [first], None]))

    def test_grouped_classes_validate_bans_allowlist_and_independent_fallback(self):
        import agent_structure_rules as rules

        paths = [Path("src/a.ts"), Path("src/b.ts"), Path("src/c.ts")]
        policy = {"name": "classes", "paths": ["/src/[ab].ts/"],
                  "project_import_prefixes": ["p[kl]g/*"], "allowed_imports": ["pkg/[!ab]?"],
                  "forbidden_imports": ["pkg/[b][0-9]", "pkg/[b][0-9]"]}
        config = {"path": "cfg", "payload": {"rules": [
            policy,
            {"name": "hyphen", "paths": ["src/[a].ts"], "forbidden_imports": ["pkg/[b-]7"]},
            {"name": "unclosed", "paths": ["src/[b].ts"], "forbidden_imports": ["bad/[x"]},
        ]}}
        imports = {ROOT / paths[0]: ["pkg/b7"], ROOT / paths[1]: ["pkg/c8", "other/d2", "bad/[x"]}

        def failures(group):
            with patch.object(rules, "imports_for_path", side_effect=imports.__getitem__) as read, \
                 patch.object(rules, "NativeProbe") as probe:
                probe.request.return_value = {"import_groups": [group, None, None]}
                result = {"failures": [], "checked_paths": []}
                rules.apply_config(ROOT, paths, {}, lambda *_: True, lambda _: False, config, result)
                self.assertEqual(2, read.call_count)
                probe.request.assert_called_once()
                self.assertEqual(4, len(probe.request.call_args.args[2]["import_rows"]))
                return result["failures"]

        expected = failures(None)
        self.assertEqual(5, len(expected))
        first = {"index": 0, "blocked": [0, 1], "denied": True}
        rest = [{"index": i, "blocked": [], "denied": False} for i in (1, 2, 3)]
        with patch.object(rules, "_local_decisions", wraps=rules._local_decisions) as local:
            self.assertEqual(expected, failures([first, *rest]))
            self.assertEqual(2, local.call_count)
        for bad in (dict(first, blocked=[0]), dict(first, denied=False), dict(first, index=1)):
            self.assertEqual(expected, failures([bad, *rest]))
        self.assertEqual(expected, failures([first, dict(rest[0], denied=True), *rest[1:]]))

    def test_new_source_path_batch_preserves_duplicates_and_metadata_filter(self):
        from agent_structure_rules import check_new_path_rules

        paths = [Path(name) for name in ("bad/a.py", "ok/b.py", "bad/c.py", "ignored.py")]
        metadata = {str(path): {"status": status} for path, status in zip(paths, "ARCM")}
        with patch("agent_structure_rules.NativeProbe") as probe:
            def failures(reply):
                probe.request.return_value = reply
                result = {"failures": []}
                check_new_path_rules(paths, metadata, ["bad", "bad"], ["ok"], {"path": "rules"}, result)
                return result["failures"]

            expected = failures(None)
            self.assertEqual(6, len(expected))
            rule = probe.request.call_args.args[2]["import_rule"]
            self.assertFalse(rule["external"])
            self.assertEqual([p.as_posix() for p in paths[:3]], [r["spec"] for r in rule["rows"]])
            replies = [{**row, "blocked": [0, 1] if denied else [], "denied": denied}
                       for row, denied in zip(rule["rows"], [True, False, True])]
            with patch("agent_structure_rules.matches_one", side_effect=AssertionError):
                self.assertEqual(expected, failures({"import_results": replies}))
            for override in ({"blocked": []}, {"blocked": [0]}, {"denied": False},
                             {"blocked": [], "denied": False}):
                corrupted = [{**replies[0], **override}, *replies[1:]]
                self.assertEqual(expected, failures({"import_results": corrupted}))
            self.assertEqual(expected, failures({"import_results": replies[::-1]}))
            self.assertEqual(expected, failures({"import_results": replies[:1]}))
            probe.request.reset_mock()
            check_new_path_rules(paths, metadata, [], [], {"path": "rules"}, {"failures": []})
            probe.request.assert_not_called()

    def test_import_batch_matches_fallback_and_rejects_bad_indices(self) -> None:
        from agent_structure_rules import check_import_rule

        rule = {"forbidden_imports": ["Bad", "Bad/**"], "allowed_imports": ["Good"],
                "project_import_prefixes": ["Bad"]}
        with tempfile.TemporaryDirectory() as directory, patch("agent_structure_rules.NativeProbe") as probe:
            root = Path(directory)
            path = Path("Screen.swift")
            (root / path).write_text("import struct Bad.Item\nimport Foundation\n")

            def failures(reply):
                probe.request.return_value = reply
                result = {"failures": []}
                check_import_rule(root, [path], rule, {"path": "rules"}, result)
                return result["failures"]

            expected = failures(None)
            self.assertEqual(3, len(expected))
            rows = [{"spec": "Bad.Item", "blocked": [0, 1], "denied": True},
                    {"spec": "Foundation", "blocked": [], "denied": False}]
            for row, source in zip(rows, probe.request.call_args.args[2]["import_rule"]["rows"]):
                row["candidates"] = source["candidates"]
            with patch("agent_structure_rules.matches_one", side_effect=AssertionError):
                self.assertEqual(expected, failures({"import_results": rows}))
            self.assertIn("Bad", probe.request.call_args.args[2]["import_rule"]["rows"][0]["candidates"])
            rows[0]["denied"] = False
            self.assertEqual(expected, failures({"import_results": rows}))
            rows[0]["denied"] = True
            for ids in ([], [0], [True], [-1], [2], [1, 0], [1, 1]):
                rows[0]["blocked"] = ids
                self.assertEqual(expected, failures({"import_results": rows}))
            self.assertEqual(expected, failures({"import_results": []}))

    def test_reordered_relative_imports_fall_back_to_resolved_candidates(self):
        from agent_structure_rules import _import_decisions

        rows = [("src/a.ts", "./private", {"src/private"}), ("tools/b.ts", "./private", {"tools/private"})]
        with patch("agent_structure_rules.NativeProbe") as probe:
            probe.request.return_value = {"import_results": [
                {"spec": "./private", "candidates": ["tools/private"], "blocked": [], "denied": False},
                {"spec": "./private", "candidates": ["src/private"], "blocked": [0], "denied": False},
            ]}
            self.assertEqual([([0], False), ([], False)], _import_decisions(rows, ["src/private"], [], [], True))

    def test_project_state_rules_are_read_from_moru(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            "os.environ", {"MORU_STRUCTURE_RULES": ""}
        ):
            project = Path(directory).resolve()
            rules = project / ".moru" / "structure-rules.json"
            rules.parent.mkdir()
            rules.write_text(json.dumps({"source": "moru"}), encoding="utf-8")

            configs, failures = load_structure_rule_configs(project)

            self.assertEqual([], failures)
            self.assertEqual([{"path": ".moru/structure-rules.json", "payload": {"source": "moru"}}], configs)

    def test_an_explicit_override_is_read_first(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            override = project / "override.json"
            override.write_text("{}", encoding="utf-8")
            with patch.dict("os.environ", {"MORU_STRUCTURE_RULES": str(override)}):
                configs, failures = load_structure_rule_configs(project)
            self.assertEqual([], failures)
            self.assertEqual([{"path": "override.json", "payload": {}}], configs)


if __name__ == "__main__":
    unittest.main()
