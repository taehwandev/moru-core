"""Typed node relations and the validation that keeps them routable.

Guidance nodes reach each other through `requires`, `refines` and
`verified_by` frontmatter. A route follows the first two for every command and
the third only for review work; validation rejects nodes a route cannot use.
"""

from __future__ import annotations

import json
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

from workflow_doc_graph import (
    clear_doc_graph_cache,
    expand_doc_matches,
    expand_required_doc_matches,
    graph_required_docs,
)
from workflow_doc_node_rules import node_graph_failures
from workflow_doc_resolution import resolve_guidance_docs
from workflow_route import VERIFICATION_NODE_COMMANDS


def _node(
    *,
    requires: str = "",
    refines: str = "",
    verified_by: str = "",
    use_when: str = "editing desktop windows",
    skip_when: str = "no desktop target",
    body: str = "# Node\n\n## Rules\n\n- One rule.\n\n## Verification\n\n- Run a check.\n",
) -> str:
    header = ["---", "keyflow_id: test_node", "status: draft", "type: ai-generated"]
    if use_when:
        header.append(f"use_when: {use_when}")
    if skip_when:
        header.append(f"skip_when: {skip_when}")
    for key, value in (("requires", requires), ("refines", refines), ("verified_by", verified_by)):
        if value:
            header.append(f"{key}:")
            header.extend(f"  - {item}" for item in value.split(","))
    header.append("---")
    return "\n".join(header) + "\n" + body


class NodeRelationExpansionTest(unittest.TestCase):
    def _project(self, directory: str) -> Path:
        root = Path(directory)
        nodes = root / "kmp" / "nodes"
        nodes.mkdir(parents=True)
        (root / "android" / "nodes").mkdir(parents=True)
        (nodes / "shell.md").write_text(
            _node(
                refines="android/nodes/base.md",
                requires="kmp/nodes/scope.md",
                verified_by="kmp/nodes/shell-review.md",
            ),
            encoding="utf-8",
        )
        (root / "android" / "nodes" / "base.md").write_text(_node(), encoding="utf-8")
        (nodes / "scope.md").write_text(_node(), encoding="utf-8")
        (nodes / "shell-review.md").write_text(_node(), encoding="utf-8")
        return root

    def test_refines_parent_is_promoted_with_requires(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._project(directory)
            matches = expand_required_doc_matches(root, ["kmp/nodes/shell.md"])

        relations = {match["path"]: match["relation"] for match in matches}
        self.assertEqual("frontmatter:refines", relations["android/nodes/base.md"])
        self.assertEqual("frontmatter:requires", relations["kmp/nodes/scope.md"])
        self.assertNotIn("kmp/nodes/shell-review.md", relations)
        self.assertEqual(
            {"android/nodes/base.md", "kmp/nodes/scope.md"},
            set(graph_required_docs(matches)),
        )

    def test_required_walk_batches_seeds_and_all_levels_without_python_reads(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._project(directory)
            shell, scope = "kmp/nodes/shell.md", "kmp/nodes/scope.md"
            base, review = "android/nodes/base.md", "kmp/nodes/shell-review.md"
            (root / scope).write_text(_node(requires="leaf.md," + shell), encoding="utf-8")
            (root / base).write_text(_node(refines="leaf.md"), encoding="utf-8")
            (root / "leaf.md").write_text(_node(), encoding="utf-8")
            seeds = [shell, shell, base]
            options = dict(max_depth=2, max_docs=3, include_verification=True)
            with patch("workflow_doc_graph.NativeProbe.request", return_value=None):
                expected = expand_required_doc_matches(root, seeds, **options)
            rows = [[0, "frontmatter:requires", scope], [0, "frontmatter:verified_by", review],
                    [1, "frontmatter:refines", "leaf.md"]]
            with patch("workflow_doc_graph.NativeProbe.request", return_value={"rows": rows}) as probe, \
                    patch.object(Path, "read_text", side_effect=AssertionError("walk ran twice")):
                self.assertEqual(expected, expand_required_doc_matches(root, iter(seeds), **options))
            probe.assert_called_once_with("--workflow-query-probe", "doc-graph-required-walk", {
                "root": str(root), "seeds": [shell, base], **options,
            })
            rows = [[0, "frontmatter:requires", scope], [0, "frontmatter:refines", base],
                    [1, "frontmatter:requires", "leaf.md"]]
            with patch("workflow_doc_graph.NativeProbe.request", return_value={"rows": rows}):
                matches = expand_required_doc_matches(root, [shell])
            self.assertEqual([1, 1, 2], [match["depth"] for match in matches])
            self.assertEqual(scope, matches[-1]["source"])

    def test_required_walk_declines_malformed_or_ineligible_edges_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._project(directory)
            seeds = ["kmp/nodes/shell.md"]
            edge = [0, "frontmatter:requires", "kmp/nodes/scope.md"]
            with patch("workflow_doc_graph.NativeProbe.request", return_value=None):
                expected = expand_required_doc_matches(root, seeds)
            for rows in (
                False, [None], [edge, edge], [[True, *edge[1:]]], [[1, *edge[1:]]],
                [[0, "frontmatter:verified_by", "kmp/nodes/shell-review.md"]],
                [[0, "frontmatter:related", edge[2]]], [[0, edge[1], seeds[0]]],
                [[0, edge[1], "../secret.md"]], [[0, edge[1], "missing.md"]],
            ):
                with self.subTest(rows=rows), patch(
                    "workflow_doc_graph.NativeProbe.request", return_value={"rows": rows}
                ):
                    self.assertEqual(expected, expand_required_doc_matches(root, seeds))
            with patch("workflow_doc_graph.NativeProbe.request") as probe:
                self.assertEqual([], expand_required_doc_matches(root, seeds, max_depth=0))
                self.assertEqual([], expand_required_doc_matches(root, [], max_docs=1))
                probe.assert_not_called()

    def test_required_projection_sends_only_admitted_relation_flags(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._project(directory)
            matches = expand_required_doc_matches(root, ["kmp/nodes/shell.md"])
        matches.insert(1, {"path": "advisory.md", "relation": "markdown:link"})
        matches.append(matches[0])
        with patch("workflow_doc_graph.NativeProbe.request", return_value=None):
            expected = graph_required_docs(matches)
        self.assertEqual(len(expected), 2)
        with patch("workflow_doc_graph.NativeProbe.request", return_value={"rows": [0, 2, 3]}) as probe:
            self.assertEqual(graph_required_docs(matches), expected)
        probe.assert_called_once_with("--workflow-query-probe", "doc-graph-required-rows", {
            "promoting": [True, False, True, True],
        })
        for rows in ([True], [0, 9], [2, 0], [0, 0]):
            with patch("workflow_doc_graph.NativeProbe.request", return_value={"rows": rows}):
                self.assertEqual(graph_required_docs(matches), expected)
        with patch("workflow_doc_graph.NativeProbe.request") as probe:
            self.assertEqual(graph_required_docs(iter(matches)), expected)
            probe.assert_not_called()

    def test_verification_node_is_promoted_only_for_review_work(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._project(directory)
            matches = expand_required_doc_matches(
                root, ["kmp/nodes/shell.md"], include_verification=True
            )

        self.assertIn("kmp/nodes/shell-review.md", graph_required_docs(matches))
        self.assertIn("review", VERIFICATION_NODE_COMMANDS)
        self.assertNotIn("feature", VERIFICATION_NODE_COMMANDS)

    def test_node_files_are_read_as_they_are(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._project(directory)
            resolved = resolve_guidance_docs(root, ["kmp/nodes/shell.md"])

        self.assertEqual(["kmp/nodes/shell.md"], resolved)

    def test_document_set_membership_alone_adds_no_graph_edge(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "docs").mkdir()
            (root / "docs" / "a.md").write_text("# A\n", encoding="utf-8")
            (root / "docs" / "b.md").write_text("# B\n", encoding="utf-8")
            (root / "workflow-doc-surfaces.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "doc_sets": {"pair": ["docs/a.md", "docs/b.md"]},
                        "request_intents": [],
                        "path_surfaces": [],
                    }
                ),
                encoding="utf-8",
            )

            clear_doc_graph_cache()
            matches = expand_doc_matches(root, ["docs/a.md"], max_depth=1)

        self.assertEqual([], matches)


class NodeValidationTest(unittest.TestCase):
    def _failures(self, files: dict[str, str], entries: tuple[str, ...] = ()) -> list[str]:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative, text in files.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            return node_graph_failures(root, files, entries)

    def test_empty_cycle_result_requires_a_complete_dependency_order(self):
        from workflow_doc_node_rules import _cycle_failures, _valid_postorder
        edges = {"a": ["b", "leaf"], "b": ["c", "c"], "c": []}
        self.assertTrue(_valid_postorder(edges, ["c", "b", "a"]))
        for order in (None, ["a", "b", "c"], ["c", "b"], ["c", "b", "b"], [[], "b", "a"]):
            self.assertFalse(_valid_postorder(edges, order))
        edges["c"].append("a")
        for reply in ({"cycles": []}, {"cycles": [], "postorder": ["c", "b", "a"]}):
            self.assertEqual(["frontmatter dependency cycle: a -> b -> c -> a"],
                             _cycle_failures(edges, reply))

    def test_combined_node_contract_orphans_and_cycles(self):
        a, b, c = [f"kmp/nodes/{name}.md" for name in "abc"]
        files = {a: _node(requires=b), b: _node(refines=a), c: _node(use_when="", body="line\n" * 121)}
        with patch("workflow_doc_node_rules.NativeProbe.request", return_value=None):
            expected = self._failures(files)
        self.assertIn("orphan node", expected[-2])
        self.assertIn("dependency cycle", expected[-1])
        for malformed in (False, True):
            calls = []

            def request(protocol, operation, payload):
                calls.append(operation)
                if operation == "guidance-node-orphans":
                    self.assertEqual(120, payload["line_limit"])
                    self.assertEqual({a: [b], b: [a]}, payload["edges"])
                    return {"orphans": [] if malformed else [2], "masks": [0, 0, 13],
                            "cycles": [[a, b]]}
                return None

            with patch("workflow_doc_node_rules.NativeProbe.request", side_effect=request):
                self.assertEqual(expected, self._failures(files))
            self.assertEqual(malformed, "guidance-node-cycles" in calls)

    def test_unicode_graph_rejects_byte_offsets_and_preserves_body_literals(self):
        import workflow_doc_node_rules as rules

        header = "---\nuse_when: 문서🙂\n---\n"
        text = header + "`guide.md`"
        texts = {"node": text, **{str(i): "plain" for i in range(15)}}
        refs = dict(inline=["guide.md"], relations=[], links=[])
        rows = [refs] + [dict(inline=[], relations=[], links=[])] * 15
        for offset in (len(header), len(header.encode())):
            row = [offset, rules._node_contract(text, None)[1], ["guide.md"]]
            with patch.object(rules.NativeProbe, "request", side_effect=[dict(rows=rows, nodes=[row]), None]):
                _, facts = rules._probe_raw_document_refs(texts, {"node"}, {})
            self.assertEqual(facts, {"node": row} if offset == len(header) else {})

    def test_unicode_batch_uses_character_offsets_and_rejects_byte_offsets(self):
        import workflow_doc_node_rules as rules

        header = "---\nuse_when: 한글🙂\nskip_when:\u3000\n---\n\n"
        text = header + "첫째\u2028둘째\r\n## Verification\u00a0\n"
        body, expected, _ = rules._node_contract(text, None)
        self.assertEqual(expected, dict(use_when=True, skip_when=False, body_lines=3, verification=True))
        for offset in (len(header), len(header.encode())):
            with patch.object(rules.NativeProbe, "request", return_value={"rows": [[offset, expected]]}) as probe:
                found = rules._probe_node_anatomy(["doc"], {"doc": text})
            self.assertEqual(probe.call_args.args[2], {"nodes": [text], "unicode": True})
            self.assertEqual("doc" in found, offset == len(header))
            self.assertEqual(rules._node_contract(text, found.get("doc")), (body, expected, None))

    def test_node_validator_uses_guarded_probe_contracts_with_fallback(self):
        a, b = "kmp/nodes/a.md", "kmp/nodes/b.md"
        files = {
            a: _node(requires=b, use_when="", skip_when="", body="# Node\n"),
            b: _node(refines=a),
        }
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = self._failures(files, (a,))
        self.assertTrue(any("## Verification" in failure for failure in expected))
        self.assertIn(f"frontmatter dependency cycle: {a} -> {b} -> {a}", expected)
        for mode in ("accepted", "deferred", "malformed"):
            with self.subTest(mode=mode):
                calls = []

                def invoke(protocol, operation, payload, *_args, **_kwargs):
                    if operation in {"guidance-node-orphans", "raw-document-refs"}:
                        return None
                    self.assertEqual("--workflow-query-probe", protocol)
                    calls.append(operation)
                    if operation == "guidance-node-anatomy-batch":
                        self.assertEqual({"nodes": [files[a], files[b]]}, payload)
                        result = {"rows": [
                            [files[a].index("# Node"), {"use_when": False, "skip_when": False,
                                                       "verification": False, "body_lines": 1}],
                            [files[b].index("# Node"), {"use_when": True, "skip_when": True,
                                                       "verification": True, "body_lines": 9}],
                        ]}
                    else:
                        self.assertEqual("guidance-node-cycles", operation)
                        self.assertEqual({"edges": {a: [b], b: [a]}}, payload)
                        result = {"cycles": [[a, b]]}
                    if mode == "deferred":
                        return None
                    if mode == "malformed":
                        if operation.endswith("cycles"):
                            result = {"cycles": [[a, a]]}
                        else:
                            result["rows"][0][0] = -1
                    output = json.dumps({"schema_version": 1, "result": result}).encode()
                    return subprocess.CompletedProcess([], 0, output, b"")

                with patch("workflow_doc_node_rules.NativeProbe._invoke", side_effect=invoke):
                    self.assertEqual(expected, self._failures(files, (a,)))
                self.assertEqual(["guidance-node-anatomy-batch", "guidance-node-cycles"], calls)

    def test_grouped_reference_rows_keep_duplicate_diagnostics_and_edges(self):
        import workflow_doc_node_rules as rules

        paths = [f"nodes/{i}.md" for i in range(16)]
        texts = dict.fromkeys(paths, "source")
        prepared = {doc: {"relations": [["frontmatter:requires", "./0.md"],
                                       ["frontmatter:verified_by", "./absent.md"],
                                       ["frontmatter:refines", "./0.md"],
                                       ["frontmatter:requires", "./absent.md"]],
                          "inline": ["./absent.md"], "links": ["./0.md"]} for doc in paths}
        row = [[0], [1, 3], [0, 0]]
        reply = {"resolved": [0, -1] * 15 + [None, -1],
                 "groups": [row] * 12 + [[[0], [1], [0, 0]], [[False], [1, 3], [0, 0]], None, row]}
        with patch.object(rules.NativeProbe, "available", return_value=True), patch.object(
            rules.NativeProbe, "request", return_value=reply
        ) as probe:
            grouped = {}
            resolve = rules._snapshot_resolver(ROOT, set(paths), texts, prepared, grouped=grouped)
            self.assertEqual([[0, 2], [1, 1], [0, 2], [1, 2], [1, 0], [0, 0]],
                             probe.call_args.args[2]["groups"][0])
            self.assertEqual(paths[:12], list(grouped))
            self.assertEqual(([paths[0]], [1, 3], [paths[0], paths[0]]), grouped[paths[0]])
            self.assertEqual(paths[0], resolve(paths[12], "./0.md"))
            self.assertEqual(paths[0], resolve(paths[-1], "./0.md"))

    def test_snapshot_resolver_defers_ambiguous_rows_and_caches_repeated_refs(self):
        import workflow_doc_node_rules as rules

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [f"nodes/{i}.md" for i in range(16)]
            texts = dict.fromkeys(paths, "source")
            prepared = {doc: {"relations": [["frontmatter:requires", "./0.md"]],
                              "inline": ["./0.md"], "links": []} for doc in paths}
            prepared[paths[0]]["links"] = ["missing.md"]
            for indices in ([0, -1, True, None, 16, 1, -1] + [0] * 10, [], None):
                with patch.object(rules.NativeProbe, "available", return_value=True), \
                        patch.object(rules.NativeProbe, "request", return_value={"resolved": indices}) as probe, \
                        patch.object(rules, "resolve_doc_ref", wraps=rules.resolve_doc_ref) as fallback:
                    resolve = rules._snapshot_resolver(root, set(paths), texts, prepared)
                    self.assertEqual(17, len(probe.call_args.args[2]["references"]))
                    for doc in paths:
                        self.assertEqual(paths[0], resolve(doc, "./0.md"))
                        self.assertEqual(paths[0], resolve(doc, "./0.md"))
                    self.assertEqual("", resolve(paths[0], "missing.md"))
                    self.assertEqual(5 if indices else 17, fallback.call_count)

    def test_raw_document_refs_batch_preserves_dangling_and_reachability_diagnostics(self):
        a, b = "kmp/nodes/a.md", "kmp/nodes/b.md"
        files = {
            a: _node(requires="gone.mdmore.md", body="# Node\n\n## Verification\n\n`bad``b.md`\n"),
            b: _node(),
        }
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = self._failures(files, (a,))
        self.assertEqual([
            f"{a}: requires target does not exist: gone.md",
            f"{a}: requires target does not exist: more.md",
        ], expected)
        rows = [{
            "relations": [["frontmatter:requires", "gone.md"], ["frontmatter:requires", "more.md"]],
            "inline": ["b.md"],
        }, {"relations": [], "inline": []}]
        for mode in ("accepted", "deferred", "malformed"):
            with self.subTest(mode=mode):
                calls = []

                def invoke(protocol, operation, payload, *_args, **_kwargs):
                    if operation != "raw-document-refs":
                        return None
                    calls.append((protocol, payload))
                    if mode == "deferred":
                        return None
                    results = rows if mode == "accepted" else [
                        {"relations": [["bad-relation", "gone.md"]], "inline": []}, rows[1],
                    ]
                    response = json.dumps({"schema_version": 1, "result": {"rows": results}}).encode()
                    return subprocess.CompletedProcess([], 0, response, b"")

                with patch("workflow_doc_node_rules.NativeProbe._invoke", side_effect=invoke):
                    self.assertEqual(expected, self._failures(files, (a,)))
                self.assertEqual([("--workflow-query-probe", {"texts": [files[a], files[b]]})], calls)

    def test_parenthesized_graph_links_follow_fragments_but_not_titles(self):
        a, b, c = ("kmp/nodes/a.md", "kmp/nodes/b.md", "kmp/nodes/c.md")
        files = {
            a: _node(body="# Node\n\n## Verification\n\n[reachable](b.md#any fragment) [title](c.md label)\n"),
            b: _node(),
            c: _node(),
        }
        expected = [f"{c}: orphan node; no route rule or document reaches it"]
        rows = [{"relations": [], "inline": [], "links": ["b.md"]},
                {"relations": [], "inline": [], "links": []},
                {"relations": [], "inline": [], "links": []}]
        for mode in ("accepted", "deferred", "old_reply", "malformed"):
            with self.subTest(mode=mode):
                calls = []

                def invoke(protocol, operation, payload, *_args, **_kwargs):
                    if operation != "raw-document-refs":
                        return None
                    calls.append((protocol, payload))
                    if mode == "deferred":
                        return None
                    result = [dict(row) for row in rows]
                    if mode == "old_reply":
                        for row in result:
                            del row["links"]
                    if mode == "malformed":
                        result[0]["links"] = [False]
                    raw = json.dumps({"schema_version": 1, "result": {"rows": result}}).encode()
                    return subprocess.CompletedProcess([], 0, raw, b"")

                with patch("workflow_doc_node_rules.NativeProbe._invoke", side_effect=invoke):
                    self.assertEqual(expected, self._failures(files, (a,)))
                self.assertEqual([("--workflow-query-probe", {"texts": list(files.values())})], calls)

    def test_reachable_well_formed_node_passes(self) -> None:
        failures = self._failures(
            {"kmp/nodes/a.md": _node(requires="kmp/nodes/b.md"), "kmp/nodes/b.md": _node()},
            entries=("kmp/nodes/a.md",),
        )

        self.assertEqual([], failures)

    def test_node_without_trigger_or_exclusion_fails(self) -> None:
        failures = self._failures(
            {"kmp/nodes/a.md": _node(use_when="", skip_when="")}, entries=("kmp/nodes/a.md",)
        )

        self.assertTrue(any("`use_when`" in item for item in failures))
        self.assertTrue(any("`skip_when`" in item for item in failures))

    def test_node_without_verification_section_fails(self) -> None:
        failures = self._failures(
            {"kmp/nodes/a.md": _node(body="# Node\n\n## Rules\n\n- One rule.\n")},
            entries=("kmp/nodes/a.md",),
        )

        self.assertTrue(any("## Verification" in item for item in failures))

    def test_oversized_node_fails(self) -> None:
        body = "# Node\n\n## Verification\n\n" + "- line\n" * 200
        failures = self._failures({"kmp/nodes/a.md": _node(body=body)}, entries=("kmp/nodes/a.md",))

        self.assertTrue(any("split it below" in item for item in failures))

    def test_unreachable_node_is_an_orphan(self) -> None:
        failures = self._failures({"kmp/nodes/a.md": _node()})

        self.assertEqual(["kmp/nodes/a.md: orphan node; no route rule or document reaches it"], failures)

    def test_dangling_relation_fails_for_any_document(self) -> None:
        failures = self._failures(
            {"common/skills/x/SKILL.md": _node(refines="common/skills/missing/SKILL.md")}
        )

        self.assertEqual(
            ["common/skills/x/SKILL.md: refines target does not exist: common/skills/missing/SKILL.md"],
            failures,
        )

    def test_missing_backtick_reference_in_node_fails(self) -> None:
        body = "# Node\n\nSee `kmp/nodes/gone.md`.\n\n## Verification\n\n- Check.\n"
        failures = self._failures({"kmp/nodes/a.md": _node(body=body)}, entries=("kmp/nodes/a.md",))

        self.assertEqual(["kmp/nodes/a.md: node references a missing document: kmp/nodes/gone.md"], failures)

    def test_git_ignored_copy_of_a_node_is_not_an_orphan(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            (root / ".gitignore").write_text("**/.claude/worktrees/\n", encoding="utf-8")
            files = {
                "kmp/nodes/a.md": _node(),
                ".claude/worktrees/copy/kmp/nodes/a.md": _node(),
            }
            for relative, text in files.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")

            failures = node_graph_failures(root, files, ("kmp/nodes/a.md",))

        self.assertEqual([], failures)

    def test_requires_and_refines_cycle_is_reported_once(self) -> None:
        failures = self._failures(
            {
                "kmp/nodes/a.md": _node(requires="kmp/nodes/b.md"),
                "kmp/nodes/b.md": _node(refines="kmp/nodes/a.md"),
            },
            entries=("kmp/nodes/a.md",),
        )

        self.assertEqual(
            ["frontmatter dependency cycle: kmp/nodes/a.md -> kmp/nodes/b.md -> kmp/nodes/a.md"],
            failures,
        )

    def test_verified_by_back_edge_is_not_a_cycle(self) -> None:
        failures = self._failures(
            {
                "kmp/nodes/a.md": _node(verified_by="kmp/nodes/b.md"),
                "kmp/nodes/b.md": _node(refines="kmp/nodes/a.md"),
            },
            entries=("kmp/nodes/a.md",),
        )

        self.assertEqual([], failures)


if __name__ == "__main__":
    unittest.main()
