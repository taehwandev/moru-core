"""Owner discovery batches already admitted current and baseline source."""

import os
from pathlib import Path
import unittest
from unittest.mock import patch

import agent_review_purpose as purpose
import agent_review_structure as structure
from agent_review_purpose import top_level_type_declarations
from support.native_probe_transport import _process_environment


class StructureDeclarationBatchTests(unittest.TestCase):
    def test_wide_baselines_only_reread_the_deferred_previous_path(self):
        root = Path(".").resolve()
        paths = [Path(name + ".py") for name in ("first", "renamed", "last", "absent")]
        metadata = {"renamed.py": {"previous_path": "original.py"}}
        large = "#" + "x" * (48 * 1024) + "\n"
        rows = [large + "class First: pass", None, large + "class Last: pass", False]
        with patch.object(purpose.NativeProbe, "request", return_value={"rows": rows}) as probe:
            baselines = purpose.native_review_baselines(root, "HEAD", paths, metadata)
        probe.assert_called_once_with("--completion-probe", "structure-review-baseline", {
            "project": str(root), "revision": "HEAD",
            "paths": ["first.py", "original.py", "last.py", "absent.py"],
        })
        calls = []

        def git(argv, project):
            calls.append((argv, project))
            return {"returncode": 0, "stdout": "class Middle: pass\n"}

        with patch.object(purpose.NativeProbe, "request", return_value=None):
            owners = [purpose.previous_top_level_type_declarations(
                root, path, metadata, git, baseline_text=baselines.get(path),
            ) for path in paths]
        self.assertEqual(calls, [(["git", "show", "HEAD:original.py"], root)])
        self.assertEqual([[row["name"] for row in group] for group in owners],
                         [["First"], ["Middle"], ["Last"], []])

    def test_source_batch_binds_names_and_does_not_grant_wrong_exemptions(self):
        names = ["src/a.py", "src/scenes/view.py", "tests/test_a.py"]
        reply = {"names": names, "creative": [True, True, 0],
                 "rows": [[["a"], True], [["b"], False], ["bad", False]]}
        with (patch.object(structure.NativeProbe, "available", return_value=True),
              patch.object(structure.NativeProbe, "request", return_value=dict(reply, creative=[False] * 3))):
            flags = {}
            structure._review_source_batch(
                Path("."), list(map(Path, names)), creative_paths=["src/scenes/**"], creative_flags=flags)
            self.assertNotIn(names[1], flags)
        for order in (names, names[::-1], None):
            flags = {}
            with (patch.object(structure.NativeProbe, "available", return_value=True),
                  patch.object(structure.NativeProbe, "request", return_value=dict(reply, names=order)) as probe):
                rows = structure._review_source_batch(
                    Path("."), list(map(Path, names)), creative_paths=["src/scenes/**"], creative_flags=flags)
            # Creative-path replay may separately validate glob policy.
            reads = [call for call in probe.call_args_list if call.args[1] == "structure-source-read"]
            self.assertEqual(len(reads), 1)
            self.assertEqual(reads[0].args[2]["creative_paths"], ["src/scenes/**"])
            self.assertTrue(all(call.args[1] in {"structure-source-read", "structure-glob-policy"}
                                for call in probe.call_args_list))
            if order == names:
                self.assertEqual(flags, {names[1]: True})
                self.assertEqual(rows, [(["a"], None), (["b"], False), (None, None)])
            else:
                self.assertEqual(rows, [(None, None)] * 3)
                self.assertEqual(flags, {})

    def test_wide_source_batch_keeps_declaration_order_and_rereads_only_deferred_file(self):
        names = ["first.py", "middle.py", "last.py"]
        paths = list(map(Path, names))
        first = ["class First: pass", "#" + "a" * 100_000]
        last = ["class Last: pass", "#" + "한" * 32_000]
        self.files = [{"suffix": ".py", "lines": lines} for lines in (first, last)]
        records = self.records()

        def request(_, operation, payload):
            self.calls.append(operation)
            if operation == "structure-source-read":
                return {"names": names, "rows": [[first, False], [None, False], [last, False]]}
            if operation == "structure-declaration-batch":
                self.assertEqual(payload["files"], self.files)
                return {"rows": records}
            if operation == "structure-declaration-records":
                self.assertEqual(payload["lines"], ["class Middle: pass"])
            return None

        outcome = {"failures": [], "warnings": [], "test_exempt_paths": [], "strict_checked_paths": []}
        with (patch.object(structure.NativeProbe, "available", return_value=True),
              patch.object(structure.NativeProbe, "request", side_effect=request),
              patch.object(Path, "read_text", autospec=True, return_value="class Middle: pass\r\n") as read):
            _, owners, _ = structure._collect_file_and_owner_checks(
                Path("."), Path("."), paths, {p: {"status": "A"} for p in names},
                self.fail, self.fail, None, outcome,
                {"max_file_lines": 500, "max_block_lines": 120, "max_added_lines": 300, "creative_paths": []},
            )
        read.assert_called_once_with(paths[1], encoding="utf-8")
        self.assertEqual(self.calls.count("structure-source-read"), 1)
        self.assertEqual(self.calls.count("structure-declaration-batch"), 1)
        self.assertEqual(self.calls.count("structure-declaration-records"), 1)
        self.assertEqual([row["declarations"][0]["name"] for row in owners], ["First", "Middle", "Last"])

    def test_exclusions_and_deletions_share_source_selection(self):
        paths = list(map(Path, ["scripts/agent_review_structure.py", "scene.glb", "tools/blender/a.py"]))
        discovery = {"path_metadata": {
            str(path): {"additions": 0, "deletions": structure.REVIEW_NET_DELETION_LIMIT} for path in paths}}
        for positions in ([0], [False], [], [1]):
            reply = {"positions": positions, "selected": [True] * len(positions),
                     "net_deletions": {"indices": [0, 1, 2]}}
            data = discovery.copy()
            with (patch.object(structure.NativeProbe, "available", return_value=True),
                  patch.object(structure.NativeProbe, "request", return_value=reply) as probe,
                  patch.object(structure, "_declares_generated", return_value=False),
                  patch.object(structure, "review_source_path", side_effect=lambda _, p, **kw: p == paths[0]) as local):
                selected = structure._review_sources(
                    Path("."), paths, data, exclude_paths=["**"], exclude_blender_scripts=True)
            self.assertEqual(selected, paths[:1])
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[1], "structure-source-paths")
            self.assertTrue(probe.call_args.args[2]["exclusions"]["exclude_blender_scripts"])
            if positions and type(positions[0]) is int and positions == [0]:
                local.assert_not_called()
                self.assertEqual([row["path"] for row in data["_net_deletions"]], [str(paths[0])])
            else:
                self.assertTrue(local.called)
                self.assertNotIn("_net_deletions", data)

    def setUp(self):
        self.source = {
            Path("widget.py"): (["class One:", "    pass", "class Two: pass"], False),
            Path("tests/test_sample.py"): (["class Skip: pass"], True),
            Path("bad.rs"): (False, False),
            Path("panel.tsx"): (["export type Props = {};", "export function Panel(p: Props) {}"], None),
            Path("empty.rs"): ([], False),
        }
        self.baselines = {Path("widget.py"): "class One:\r\n    pass\r\n", Path("empty.rs"): False}
        self.files = [
            {"suffix": ".py", "lines": self.source[Path("widget.py")][0]},
            {"suffix": ".py", "lines": ["class One:", "    pass"]},
            {"suffix": ".ts", "lines": self.source[Path("panel.tsx")][0]},
            {"suffix": ".rs", "lines": []},
        ]
        self.calls = []

    def collect(self, reply):
        def request(protocol, operation, payload):
            self.calls.append(operation)
            if operation == "structure-declaration-batch":
                self.assertEqual("--completion-probe", protocol)
                self.assertEqual(self.files, payload["files"])
                self.assertEqual("declarations", payload["mode"])
                self.assertIs(payload["compact_typescript"], True)
                return reply
            return None

        outcome = {"failures": [], "warnings": [], "test_exempt_paths": [], "strict_checked_paths": []}
        with patch.object(structure, "_review_source_batch", return_value=list(self.source.values())), \
                patch.object(structure, "native_review_baselines", return_value=self.baselines), \
                patch.object(structure.NativeProbe, "request", side_effect=request):
            _, owners, _ = structure._collect_file_and_owner_checks(
                Path("."), Path("."), list(self.source), {"panel.tsx": {"status": "A"}},
                structure.review_runtime_command, self.fail, None, outcome,
                {"max_file_lines": 500, "max_block_lines": 120, "max_added_lines": 300, "creative_paths": []},
            )
        return owners, outcome

    def records(self):
        rows = []
        with patch.object(structure.NativeProbe, "request", return_value=None):
            for file in self.files:
                records = top_level_type_declarations(Path("test" + file["suffix"]), file["lines"])
                row = {"records": records}
                if file["suffix"] == ".ts":
                    row["references"] = [sorted(record.pop("references")) for record in records]
                    row["lines"] = file["lines"]
                rows.append(row)
        return rows

    def test_one_probe_matches_scalar_owners_including_references_and_empty_rows(self):
        expected = self.collect(None)
        self.assertEqual(4, self.calls.count("structure-declaration-records"))
        self.calls.clear()
        self.assertEqual(expected, self.collect({"rows": self.records()}))
        self.assertEqual(["structure-declaration-batch"], self.calls)

    def test_declined_or_malformed_row_only_retries_that_source(self):
        expected = self.collect(None)
        for index, invalid in ((1, None), (0, {"records": [{}]}), (2, {"records": [], "lines": 0})):
            with self.subTest(index=index):
                self.calls.clear()
                rows = self.records()
                rows[index] = invalid
                self.assertEqual(expected, self.collect({"rows": rows}))
                self.assertEqual(1, self.calls.count("structure-declaration-records"))

    def test_compact_current_and_baseline_keep_references_and_masked_line_bounds(self):
        panel = Path("src/Panel.tsx")
        current = ["export type Props = {};", "export function Panel(p: Props) {}", "// end"]
        previous = ["// no owners"]
        self.source = {panel: (current, False)}
        self.baselines = {panel: previous[0]}
        self.files = [{"suffix": ".ts", "lines": lines} for lines in (current, previous)]
        expected = self.collect(None)
        rows = self.records()
        self.assertIn("Props", rows[0]["references"][1])
        for row, count in zip(rows, (2, 0)):
            del row["lines"]
            row["line_count"] = count
        self.calls.clear()
        self.assertEqual(expected, self.collect({"rows": rows}))
        self.assertEqual(["structure-declaration-batch"], self.calls)

    def test_invalid_compact_bounds_or_references_retry_only_one_row(self):
        expected = self.collect(None)
        for invalid in ({"line_count": True}, {"line_count": -1}, {"line_count": 3},
                        {"line_count": 1}, {"line_count": "2"}, {"lines": []},
                        {"references": None}, {"references": [[]]}, {"references": [[], [0]]},
                        {"records": [], "references": [], "line_count": 0}):
            with self.subTest(invalid=invalid):
                rows = self.records()
                del rows[2]["lines"]
                rows[2]["line_count"] = 2
                rows[2].update(invalid)
                self.calls.clear()
                self.assertEqual(expected, self.collect({"rows": rows}))
                self.assertEqual(1, self.calls.count("structure-declaration-records"))

    def test_truncated_reply_cannot_suppress_findings(self):
        expected = self.collect(None)
        self.calls.clear()
        self.assertEqual(expected, self.collect({"rows": self.records()[:-1]}))
        self.assertEqual(4, self.calls.count("structure-declaration-records"))

    def test_missing_typescript_references_rechecks_that_source(self):
        expected = self.collect(None)
        self.calls.clear()
        rows = self.records()
        del rows[2]["references"]
        self.assertEqual(expected, self.collect({"rows": rows}))
        self.assertEqual(1, self.calls.count("structure-declaration-records"))

    def test_single_scan_keeps_existing_route(self):
        self.source = {Path("empty.rs"): ([], False)}
        self.collect(None)
        self.assertEqual(["structure-declaration-records"], self.calls)

    def test_module_declarations_batch_both_revisions_without_changing_export_rules(self):
        module, common = Path("src/route.MJS"), Path("src/cart.CJS")
        self.source = {
            module: (["export const config = 42;", "export default class Cart {}",
                      "export const compute = x => x;", "export async function submit() {}"], False),
            common: (["'use strict';", "module.exports = {", "  create() {", "    class Nested {}",
                      "  }", "};", "exports.setup = function () {", "  function Hidden() {}",
                      "};", "class CartStore {}", "exports.cart=CartStore;"], False),
        }
        self.baselines = {module: "export default class Cart {}\r\n",
                          common: "module.exports = {};\nfunction Factory() {}\n"}
        self.files = [{"suffix": path.suffix.lower(), "lines": lines}
                      for path in self.source
                      for lines in (self.source[path][0], self.baselines[path].splitlines())]
        expected = self.collect(None)
        self.assertEqual(4, self.calls.count("structure-declaration-records"))
        owners, _ = expected
        self.assertTrue(all(not row["default_export"] and "javascript" not in row for row in owners))
        self.assertEqual([("Cart", "class"), ("compute", "type"), ("submit", "function")],
                         [(row["name"], row["kind"]) for row in owners[0]["declarations"]])
        self.assertTrue(all(row["exported"] for row in owners[0]["declarations"]))
        self.assertTrue(purpose._owner_input_findings(owners[0]))
        self.assertEqual([("CartStore", 10, False)], [(row["name"], row["line"], row["exported"])
                                                    for row in owners[1]["declarations"]])
        self.assertEqual("Factory", owners[1]["previous_declarations"][0]["name"])
        rows = self.records()
        self.calls.clear()
        with patch.object(purpose, "type_declaration", side_effect=AssertionError("Python rebuilt owners")):
            self.assertEqual(expected, self.collect({"rows": rows}))
        self.assertEqual(["structure-declaration-batch"], self.calls)
        rows[3] = None
        self.calls.clear()
        self.assertEqual(expected, self.collect({"rows": rows}))
        self.assertEqual(["structure-declaration-batch", "structure-declaration-records",
                          "structure-declaration-roles"], self.calls)

    def test_module_single_scan_keeps_suffix_and_recovers_from_an_old_or_invalid_reply(self):
        for suffix in (".mjs", ".cjs"):
            path = Path("src/cart" + suffix)
            lines = ["class First {}", "class Second {}"]
            with patch.object(structure.NativeProbe, "request", return_value=None):
                records = top_level_type_declarations(path, lines)
            with patch.object(structure.NativeProbe, "request", return_value={"records": records}) as probe:
                self.assertEqual(records, top_level_type_declarations(path, lines))
                probe.assert_called_once()
                self.assertEqual("structure-declaration-records", probe.call_args.args[1])
                self.assertNotIn("compact_typescript", probe.call_args.args[2])
                self.assertEqual(suffix, probe.call_args.args[2]["suffix"])
            for reply in (None, {"records": [dict(records[0], line=True)]}):
                with patch.object(structure.NativeProbe, "request", return_value=reply):
                    self.assertEqual(records, top_level_type_declarations(path, lines))

    def test_java_and_csharp_scan_current_and_previous_declarations_together(self):
        java, cs = Path("src/Checkout.JAVA"), Path("src/Cart.CS")
        self.source = {
            java: (["package shop.cart;", "@Deprecated public final class CheckoutController {",
                    "    private class Nested {}", "}", "interface CheckoutApi {}"], False),
            cs: (["namespace Shop.Cart;", "internal sealed class CartStore {}",
                  "public record Cart(int Count);"], False),
        }
        self.baselines = {java: "package shop.cart;\r\nclass CheckoutController {}\r\n",
                          cs: "namespace Shop.Cart;\npublic record Cart(int Count);\n"}
        self.files = [{"suffix": path.suffix.lower(), "lines": lines}
                      for path in self.source
                      for lines in (self.source[path][0], self.baselines[path].splitlines())]
        expected = self.collect(None)
        self.assertEqual(4, self.calls.count("structure-declaration-records"))
        owners, _ = expected
        self.assertEqual(["CheckoutController", "CheckoutApi"], [row["name"] for row in owners[0]["declarations"]])
        self.assertTrue(owners[1]["declarations"][0]["internal"])
        self.assertTrue(all(row["default_export"] for row in owners))
        self.calls.clear()
        rows = self.records()
        with patch.object(purpose, "type_declaration", side_effect=AssertionError("Python rebuilt owners")):
            self.assertEqual(expected, self.collect({"rows": rows}))
        self.assertEqual(["structure-declaration-batch"], self.calls)
        rows[1] = None
        self.calls.clear()
        self.assertEqual(expected, self.collect({"rows": rows}))
        self.assertEqual(["structure-declaration-batch", "structure-declaration-records",
                          "structure-declaration-roles"], self.calls)

    def test_java_and_csharp_single_scan_keeps_failures_on_invalid_records(self):
        for suffix in (".java", ".cs"):
            path = Path("src/Screen" + suffix)
            lines = ["public class Screen {}", "public interface Store {}"]
            with patch.object(structure.NativeProbe, "request", return_value=None):
                records = top_level_type_declarations(path, lines)
                self.assertTrue(purpose.top_level_declaration_failures(path, records))
            with patch.object(structure.NativeProbe, "request", return_value={"records": records}) as probe, (
                patch.object(purpose, "type_declaration", side_effect=AssertionError("Python rebuilt owners"))
            ):
                self.assertEqual(records, top_level_type_declarations(path, lines))
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[1], "structure-declaration-records")
            self.assertEqual(probe.call_args.args[2]["suffix"], suffix)
            for malformed in (None, {"records": [records[0], dict(records[1], line=True)]}):
                with patch.object(structure.NativeProbe, "request", return_value=malformed):
                    self.assertEqual(records, top_level_type_declarations(path, lines))

    def test_batch_transport_uses_isolated_environment(self):
        with patch.dict(os.environ, {"UNRELATED": "ignored"}, clear=True):
            env = _process_environment("--completion-probe", "structure-declaration-batch")
        self.assertIn("MORU_HOME", env)
        self.assertNotIn("UNRELATED", env)
