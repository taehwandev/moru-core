"""Required reading growth must fail the validator used by review, not just tests."""

from pathlib import Path
from contextlib import redirect_stderr
import io
import json
import subprocess
import tempfile
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import workflow_validate
import workflow_spill


class ReadingBudgetTests(unittest.TestCase):
    def _check_shared_docs(self, budget, sizes=(12_500, 50_000, 25_000)):
        commands = ["task", "test", "analysis"]
        shared, large, tail = "private.md", "large.md", "tail.md"
        docs = {shared: sizes[0], large: sizes[1], tail: sizes[2]}
        selections = [[shared, large], [tail, shared], ["excluded.md"]]
        original = workflow_validate.resolve_docs
        routes = {command: {**original(command, None, [], request_classified=True), "required_docs": selection}
                  for command, selection in zip(commands, selections)}
        requests = []

        def probe(protocol, operation, payload):
            if operation != "route-initial-contracts":
                self.assertNotEqual(operation, "doc-reading-budget")
                return None
            requests.append(payload)
            self.assertEqual(protocol, "--workflow-query-probe")
            self.assertNotIn(shared, json.dumps(payload["budget"]))
            self.assertEqual(payload["budget"], {"sizes": list(sizes), "uses": [0, 1, 2, 0]})
            results = []
            for row in payload["routes"]:
                result = {"gates_match": True, "hooks": [True] * 4, "ledger": [0] * len(row["gates"])}
                if "retrospective" in row:
                    result["retrospective"] = []
                results.append(result)
            if budget == "decline":
                return None
            return {"routes": results, **({} if budget == "legacy" else {"budget": budget})}

        with (
            patch.object(workflow_validate, "COMMANDS", {k: workflow_validate.COMMANDS[k] for k in commands}),
            patch.object(workflow_validate, "SCOPE_CHANGE_LIFECYCLE_COMMANDS", {"task", "test"}),
            patch.object(workflow_validate, "resolve_docs", side_effect=lambda command, *a, **k: routes[command]),
            patch.object(workflow_validate, "validate_spill_label_contracts", return_value=[]),
            patch.object(workflow_validate, "doc_size", side_effect=lambda root, doc: docs[doc]) as size,
            patch.object(workflow_validate.NativeProbe, "available", return_value=True),
            patch.object(workflow_validate.NativeProbe, "request", side_effect=probe),
        ):
            failures = workflow_validate.validate_route_contracts()
        self.assertEqual(len(requests), 1)
        self.assertEqual([call.args[1] for call in size.call_args_list], list(docs))
        return failures

    def test_shared_budget_preserves_occurrences_and_ties_in_one_batch(self):
        for reply in ({"total": 100_000, "order": [1, 0, 2]}, "legacy", "decline",
                      {"total": 99_999, "order": []}, {"total": 100_000, "order": [1, 2, 0]},
                      {"total": 100_000, "order": [1, False, 2]}):
            with self.subTest(reply=reply):
                failures = self._check_shared_docs(reply)
                self.assertEqual(len(failures), 1, failures)
                self.assertIn("100000 bytes must be < 100000", failures[0])
                self.assertTrue(failures[0].endswith(
                    "large.md: 50000 bytes; private.md: 25000 bytes; tail.md: 25000 bytes"
                ))

    def test_shared_budget_below_limit_is_not_rejected_by_a_bad_reply(self):
        sizes = (12_500, 49_999, 25_000)
        with patch.object(workflow_validate, "_budget_diagnostic", side_effect=AssertionError("recount")):
            self.assertEqual([], self._check_shared_docs({"total": 99_999, "order": []}, sizes))
        self.assertEqual([], self._check_shared_docs({"total": 100_000, "order": [1, 0, 2]}, sizes))

    def test_review_validator_rejects_required_reading_growth(self):
        # A shared mandatory card grows; the real review validator must reject it.
        with patch("workflow_validate.doc_size", return_value=100_000):
            failures = workflow_validate.validate_route_contracts()
        self.assertTrue(any("required reading budget" in item for item in failures))
        self.assertTrue(any("agent-operating-skill" in item for item in failures))

    def test_budget_boundary_is_strict_and_reports_contributors(self):
        for size, rejected in ((99_999, False), (100_000, True), (100_001, True)):
            with self.subTest(size=size):
                failures = workflow_validate.reading_budget_failures({"card.md": size})
                self.assertEqual(rejected, bool(failures))
                if rejected:
                    self.assertIn("card.md", failures[0])


class DocValidationTransportTests(unittest.TestCase):
    def test_surface_inventory_cannot_drop_a_document_or_unknown_set(self):
        rules = {
            "doc_sets": {"known": ["a.md", "a.md", " ", "missing.md"]},
            "request_intents": [None, {"docs": ["a.md", "b.md"], "doc_sets": ["bad", "known", "bad"]}],
        }
        docs = [[0, 0, 0], [0, 0, 3], [1, 1, 1]]
        unknown = [[1, 1, 0], [1, 1, 2]]
        with patch.object(workflow_validate.NativeProbe, "request") as probe:
            self.assertEqual(workflow_validate._surface_inventory(rules, {"docs": docs, "unknown": unknown}),
                             (["a.md", "missing.md", "b.md"], ["request_intents references unknown doc_set `bad`"] * 2))
            for positions, errors in (
                (docs[:1] + docs[2:], unknown), (docs[:-1], unknown), (docs, []),
                (docs, unknown[:1]), ([[0, 0, 1], *docs[1:]], unknown), ([[False, 0, 0], *docs[1:]], unknown),
            ):
                with self.subTest(docs=positions, unknown=errors):
                    self.assertIsNone(workflow_validate._surface_inventory(
                        rules, {"docs": positions, "unknown": errors}))
            probe.assert_not_called()

    def test_markdown_reference_reuse_requires_exact_header_relations(self):
        text = "---\nrequired_docs: gone.md\n - x.md\nrefines: gone.md\n---\nBody mentions y.md"
        relations = [["frontmatter:requires", "gone.md"], ["frontmatter:requires", "x.md"],
                     ["frontmatter:refines", "gone.md"]]
        path = workflow_validate.ROOT / "guide.md"
        with patch.object(workflow_validate.NativeProbe, "request") as probe:
            for supplied in (relations, [], relations[:-1], [["frontmatter:related", "gone.md"], *relations[1:]],
                             [*relations, ["frontmatter:verified_by", "y.md"]]):
                with self.subTest(relations=supplied):
                    row = {"relations": supplied, "inline": [], "links": []}
                    saved = {}
                    workflow_validate._remember_references(saved, [path], {0: text}, [row])
                    self.assertEqual(saved, {("guide.md", text): row} if supplied == relations else {})
            probe.assert_not_called()

    def test_combined_node_tail_requires_prior_support_and_validates_its_own_offsets(self):
        from workflow_doc_node_rules import _probe_raw_document_refs

        docs = {f"{i}.md": "한글" for i in range(18)}
        selected = {"0.md", "17.md"}
        refs = {"relations": [], "inline": [], "links": []}
        anatomy = {"use_when": False, "skip_when": False, "verification": False, "body_lines": 1}
        node = [0, anatomy, []]
        full = {"rows": [refs] * 16, "nodes": [node]}
        tail = {"rows": [refs] * 2}
        for offset in (0, 1):
            replies = [full, dict(tail, nodes=[[offset, anatomy, []]]), tail]
            with patch.object(workflow_validate.NativeProbe, "request", side_effect=replies) as probe:
                found, facts = _probe_raw_document_refs(docs, selected, {})
            self.assertEqual(found, dict.fromkeys(docs, refs))
            self.assertEqual(facts, dict.fromkeys(selected if not offset else {"0.md"}, node))
            self.assertEqual(probe.call_args_list[1].args[2], {"texts": ["한글"] * 2, "nodes": [1]})
            self.assertEqual(probe.call_count, 2 + offset)
        with patch.object(workflow_validate.NativeProbe, "request",
                          side_effect=[None, {"rows": full["rows"]}, tail]) as probe:
            self.assertEqual(_probe_raw_document_refs(docs, selected, {}), (dict.fromkeys(docs, refs), {}))
            self.assertEqual(probe.call_args.args[1], "raw-document-refs")

    def test_reference_cache_binds_every_duplicate_before_repacking_graph_batches(self):
        from workflow_doc_node_rules import _probe_raw_document_refs

        text = "`guide.md` `guide.md` [next](next.md#x)"
        row = {"relations": [], "inline": ["guide.md", "guide.md"], "links": ["next.md"]}
        docs = {f"{i}.md": text for i in range(15)}
        docs["area/nodes/short.md"] = "short"
        saved = {}
        for doc in list(docs)[:-1]:
            workflow_validate._remember_references(saved, [ROOT / doc], {0: text}, [row])
        self.assertEqual(len(saved), 15)
        for invalid in (dict(row, inline=["guide.md"]), dict(row, links=[]), dict(row, links=["n.md"]),
                        dict(row, inline=["guide.md", "other.md"])):
            self.assertFalse(workflow_validate._references_match(text, invalid))
        with patch.object(workflow_validate.NativeProbe, "request", return_value=None) as probe:
            found, _ = _probe_raw_document_refs(docs, {"area/nodes/short.md"}, saved)
        self.assertEqual(len(found), 15)
        probe.assert_called_once_with("--workflow-query-probe", "raw-document-refs", {"texts": ["short"]})

    def test_plain_header_keeps_cached_body_links_without_reparsing(self):
        text = "---\nstatus: stable\n---\n[guide](guide.md#start)"
        row = {"relations": [], "inline": [], "links": ["guide.md"]}
        with patch.object(workflow_validate, "frontmatter_relation_raw_refs") as parse:
            self.assertTrue(workflow_validate._references_match(text, row))
            parse.assert_not_called()

    def test_surface_schema_probe_preserves_loader_errors_and_numeric_versions(self):
        fixtures = [
            ([], "not_object", "must contain a JSON object"),
            ({}, "unsupported", "has an unsupported schema_version"),
            ({"schema_version": False}, "unsupported", "has an unsupported schema_version"),
            ({"schema_version": 1.0}, "valid", None),
            ({"schema_version": True}, "valid", None),
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            file = root / "workflow-doc-surfaces.json"
            for payload, state, error in fixtures:
                file.write_text(json.dumps(payload), encoding="utf-8")
                for mode in ("accepted", "deferred", "malformed"):
                    with self.subTest(payload=payload, mode=mode):
                        raw = json.dumps({"schema_version": 1, "result": {
                            "state": state if mode == "accepted" else "invalid",
                        }}).encode()
                        response = None if mode == "deferred" else subprocess.CompletedProcess([], 0, raw, b"")
                        # Each transport scenario must start without a cached successful reply.
                        with patch.dict("support.native_probe_transport._READ_MEMO", clear=True), patch.object(
                            workflow_validate.NativeProbe, "_invoke", return_value=response,
                        ) as invoke:
                            if error:
                                with self.assertRaisesRegex(ValueError, error):
                                    workflow_validate.load_doc_surface_rules(root)
                            else:
                                self.assertEqual(payload, workflow_validate.load_doc_surface_rules(root))
                        self.assertEqual(invoke.call_args.args[:3], (
                            "--workflow-query-probe", "surface-rules-schema", {"payload": payload},
                        ))

    def test_retrospective_policy_keeps_strict_flags_and_diagnostic_order(self):
        route = {"skill_feedback": {
            "enabled": 1, "evaluation_required": True, "evaluation_gate": "wrong",
            "blocking": True, "blocking_scope": "reusable_gap_same_closeout",
            "threshold_followup_required": False,
        }}
        hooks = {
            "skill-feedback": False, "skill-curate": 0,
            "skill-review": False, "skill-maintenance": True,
        }
        self.check_probe(
            lambda: workflow_validate._retrospective_policy_failures("refactor", route, hooks),
            "retrospective-policy", {
                "optional_hooks": [False, 0, False, True],
                "feedback": [1, True, "wrong", True, "reusable_gap_same_closeout", False],
                "evaluation_gate": "retrospective check", "blocking_scope": "reusable_gap_same_closeout",
            },
            {"invalid": [1, 3, 4, 6, 9]}, {"invalid": [9, 1]},
        )

    def test_static_spill_coverage_preserves_diagnostics_and_slug_checks(self):
        with patch.object(workflow_spill, "SPILL_ROUTE_LABELS", {"stale": ("BAD", "verify")}), patch.object(
            workflow_spill, "SPILL_ACTION_LABELS", {"list": ("analysis", "classify")},
        ), patch.object(workflow_spill, "REQUIRED_SPILL_ACTION_LABELS", {"list", "query"}):
            self.check_probe(
                lambda: workflow_spill.validate_spill_label_contracts({"active"}),
                "static-spill-label-coverage", {
                    "commands": ["active"], "routes": ["stale"], "actions": ["list"],
                    "required_actions": ["list", "query"],
                },
                {"missing_route": ["active"], "extra_route": ["stale"], "missing_action": ["query"]},
                {"missing_route": ["unknown"], "extra_route": [], "missing_action": []},
            )

    def test_required_refs_use_native_flags_and_direct_exists_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "actual.md").touch()
            targets = ["actual.md", "missing.md"]
            def check(root, refs):
                return workflow_validate._document_presence_failures(root, refs, [])[0]
            with patch.object(workflow_validate.NativeProbe, "available", return_value=True), patch.object(
                workflow_validate.NativeProbe, "request"
            ) as probe, patch.object(Path, "resolve", side_effect=AssertionError("must use direct existence")):
                for flags in ([None, 0], [False], None):
                    probe.return_value = {"presence": flags}
                    self.assertEqual(["missing.md"], check(root, targets[::-1]))
                probe.return_value = {"presence": [True, False]}
                with patch.object(Path, "exists", side_effect=AssertionError("redundant lookup")):
                    self.assertEqual(["missing.md"], check(root, targets[::-1]))
                self.assertEqual(targets, probe.call_args.args[2]["local_targets"])

    def test_shared_presence_uses_one_probe_and_distinct_deferred_path_semantics(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(workflow_validate, "NativeProbe") as probe:
            root = Path(tmp)
            (root / "actual.md").touch()
            refs = ["shared.md", "missing/../actual.md"]
            links = [("a", "first", Path(refs[0])), ("b", "second", Path(refs[1])),
                     ("a", "third", Path(refs[0]))]
            probe.request.return_value = {"presence": [None, False]}
            self.assertEqual(workflow_validate._document_presence_failures(root, refs, links),
                             (sorted(refs), ["a: first", "a: third"]))
            probe.request.assert_called_once_with("--workflow-query-probe", "raw-document-refs",
                                                  {"root": str(root), "local_targets": sorted(refs)})

    def test_local_presence_deduplicates_only_reads_and_preserves_diagnostic_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "same.md").touch()
            (root / "docs/link.md").symlink_to(root / "same.md")
            links = [("docs/a.md", "same.md#1", Path("docs/same.md")),
                     ("docs/b.md", "link.md", Path("docs/link.md")),
                     ("docs/c.md", "same.md#2", Path("docs/same.md"))]
            expected = ["docs/a.md: same.md#1", "docs/c.md: same.md#2"]
            with patch.object(workflow_validate.NativeProbe, "available", return_value=True), patch.object(
                workflow_validate.NativeProbe, "request"
            ) as probe:
                for flags in ([False, None], [True], [1, None], None):
                    probe.return_value = {"presence": flags}
                    self.assertEqual(expected, workflow_validate._document_presence_failures(root, [], links)[1])
                    self.assertEqual(["docs/same.md", "docs/link.md"], probe.call_args.args[2]["local_targets"])
                probe.return_value = {"presence": [False, True]}
                with patch.object(Path, "resolve", side_effect=AssertionError("redundant lookup")):
                    self.assertEqual(expected, workflow_validate._document_presence_failures(root, [], links)[1])

    def test_sparse_ledger_rejects_mismatched_lengths_and_bad_positions(self):
        valid = workflow_validate._valid_ledger_report
        self.assertTrue(valid({"length_mismatch": True, "issues": []}, 1, 2))
        self.assertFalse(valid({"length_mismatch": True, "issues": [[0, 1]]}, 1, 2))
        for issues in ([[1, 3], [0, 1]], [[0, 1], [0, 2]], [[False, 1]], [[0, 16]], [[2, 1]]):
            self.assertFalse(valid({"length_mismatch": False, "issues": issues}, 2, 2))

    def test_partial_contract_rows_preserve_other_checks_and_budget(self):
        valid = {"gates": ["tests"], "hooks": [], "gate_ledger": [
            dict(gate="tests", status="not_started", signal="", evidence="")]}
        routes = {"one": valid, "two": dict(valid, hooks=None), "three": valid}
        expected = {name: (["tests"], [], False) for name in routes}
        reading = {"sizes": [10], "uses": [0]}
        budget = {"total": 10, "order": [0]}
        row = {"gates_match": True, "hooks": [True, False, False, False], "ledger": [0]}
        for bad in (None, dict(row, ledger=[True])):
            with patch.object(workflow_validate.NativeProbe, "available", return_value=True), patch.object(
                workflow_validate.NativeProbe, "request", return_value={"routes": [row, row, bad], "budget": budget}
            ) as send:
                checked, report = workflow_validate._probe_route_contracts(routes, expected, reading)
                self.assertEqual({"one": row}, checked)
                self.assertEqual(budget, report)
                self.assertTrue(send.call_args.args[2]["partial"])
                self.assertEqual({}, send.call_args.args[2]["routes"][1])

    def test_contract_cannot_omit_initial_ledger_issue_or_reveal_evidence(self):
        route = {"gates": ["tests"], "hooks": [], "gate_ledger": [
            dict(gate="tests", status="not_started", signal="", evidence="private observation")]}
        expected = {"one": (["tests"], [], False)}
        row = dict(gates_match=True, hooks=[True, False, False, False],
                   ledger={"length_mismatch": False, "issues": [[0, 8]]})
        with patch.object(workflow_validate.NativeProbe, "request") as send:
            for report in (row, dict(row, hooks=[True] * 4), dict(row, gates_match=False),
                           dict(row, ledger=[0]), dict(row, ledger=dict(length_mismatch=False, issues=[]))):
                send.return_value = {"routes": [report]}
                result, _ = workflow_validate._probe_route_contracts(
                    {"one": route}, expected, {"sizes": [], "uses": []})
                self.assertEqual({"one": row} if report is row else {}, result)
                self.assertNotIn("private observation", json.dumps(send.call_args.args[2]))

    def test_route_contract_batch_preserves_gate_hook_and_ledger_diagnostics(self):
        original = workflow_validate.resolve_docs

        def resolve(command, *args, **kwargs):
            route = original(command, *args, **kwargs)
            if command == "analysis":
                route["gates"] = [*route["gates"], "fixture-gate"]
                route["gate_ledger"] = [*route["gate_ledger"], {
                    "gate": "fixture-wrong", "status": "done", "signal": "s", "evidence": "e",
                }]
                route["hooks"] = [
                    {**hook, "required": False} if hook["hook"] == "finish" else hook
                    for hook in reversed(route["hooks"])
                ]
            return route

        with patch.object(workflow_validate, "resolve_docs", side_effect=resolve), patch.dict(
            "os.environ", {"MORU_LAUNCHER_BACKEND": "python"},
        ):
            expected = workflow_validate.validate_route_contracts()
        for message in (
            "analysis: route gates do not match profile gates",
            "analysis: route hooks must be start, review, skill-feedback, skill-draft, "
            "skill-curate, skill-review, skill-maintenance, finish",
            "analysis: finish hook must be required",
            "analysis: ledger gate `fixture-wrong` does not match `fixture-gate`",
            "analysis: initial ledger status for `fixture-gate` must be not_started",
            "analysis: initial ledger signal for `fixture-gate` must be empty",
            "analysis: initial ledger evidence for `fixture-gate` must be empty",
        ):
            self.assertIn(message, expected)

        for mode in ("accepted", "sparse", "deferred", "malformed"):
            with self.subTest(mode=mode):
                calls = []

                def invoke(protocol, operation, payload, *_args, **_kwargs):
                    if operation != "route-initial-contracts":
                        return None
                    self.assertEqual("--workflow-query-probe", protocol)
                    calls.append(payload)
                    if mode == "deferred":
                        return None
                    results = []
                    for row in payload["routes"]:
                        malformed = row["gates"][-1:] == ["fixture-gate"]
                        ledger = [0] * len(row["gates"])
                        if malformed:
                            ledger[-1] = 15
                        if mode == "sparse":
                            self.assertTrue(row["sparse_ledger"])
                            ledger = {"length_mismatch": False, "issues": [
                                [i, mask] for i, mask in enumerate(ledger) if mask]}
                        results.append({
                            "gates_match": not malformed,
                            "hooks": [not malformed, True, not malformed, True],
                            "ledger": ledger,
                        })
                    if mode == "malformed":
                        results[0]["ledger"] = [True]
                    output = json.dumps({"schema_version": 1, "result": {"routes": results}}).encode()
                    return subprocess.CompletedProcess([], 0, output, b"")

                with patch.object(workflow_validate, "resolve_docs", side_effect=resolve), patch.object(
                    workflow_validate.NativeProbe, "_invoke", side_effect=invoke,
                ):
                    self.assertEqual(expected, workflow_validate.validate_route_contracts())
                self.assertEqual(1, len(calls))
                self.assertEqual(len(workflow_validate.COMMANDS), len(calls[0]["routes"]))

    def test_surface_doc_set_transport_preserves_unknown_order_and_document_order(self):
        rules = {
            "doc_sets": {"known": ["docs/known.md"]},
            "request_intents": [{"name": "intent", "docs": ["docs/extra.md"],
                                 "doc_sets": ["missing", "known", "missing"]}],
        }
        self.assertEqual(
            (["docs/known.md", "docs/extra.md"], ["intent references unknown doc_set `missing`"] * 2),
            workflow_validate.surface_rule_doc_refs(rules),
        )
        self.check_probe(
            lambda: workflow_validate.surface_rule_doc_refs(rules),
            "surface-doc-set-refs", {"defined": ["known"], "references": ["missing", "known", "missing"]},
            {"unknown": [0, 2]}, {"unknown": [2, 0]},
        )

    def test_orphan_node_transport_keeps_diagnostic_adjacent_to_node_anatomy(self):
        a, b = "docs/nodes/a.md", "docs/nodes/b.md"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / a).parent.mkdir(parents=True)
            for doc in (a, b):
                (root / doc).write_text("---\nuse_when: yes\nskip_when: no\n---\n", encoding="utf-8")
            with patch("workflow_doc_node_rules.git_ignored", return_value=set()):
                with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                    failures = workflow_validate.node_graph_failures(root, [b, a], [b])
                self.assertEqual([
                    f"{a}: node needs a `## Verification` section",
                    f"{a}: orphan node; no route rule or document reaches it",
                    f"{b}: node needs a `## Verification` section",
                ], failures)

                def invoke(protocol, operation, payload, *_args, **_kwargs):
                    if operation != "guidance-node-orphans":
                        return None
                    calls.append((protocol, payload))
                    if mode == "deferred":
                        return None
                    result = {"orphans": [0] if mode == "accepted" else [True], "masks": [8, 8]}
                    output = json.dumps({"schema_version": 1, "result": result}).encode()
                    return subprocess.CompletedProcess([], 0, output, b"")

                for mode in ("accepted", "deferred", "malformed"):
                    with self.subTest(mode=mode), patch.object(workflow_validate.NativeProbe, "_invoke", side_effect=invoke):
                        calls = []
                        self.assertEqual(failures, workflow_validate.node_graph_failures(root, [b, a], [b]))
                        facts = {"use_when": True, "skip_when": True, "verification": False, "body_lines": 0}
                        self.assertEqual([("--workflow-query-probe", {
                            "nodes": [a, b], "referenced": [b], "contracts": [facts, facts], "line_limit": 120,
                        })], calls)

    def test_threshold_prose_transport_preserves_policy_order_and_scope(self):
        texts = [
            "Never changes finish; must not change finish status.",
            "First observation never changes finish.",
        ]
        route = {"parallel_execution": {"notes": texts}}
        self.check_probe(
            lambda: workflow_validate._threshold_followup_contradictions(
                "refactor", route, {"threshold_followup_required": True},
            ),
            "threshold-followup-prose", {"texts": texts}, {"phrases": [0, None]},
            {"phrases": [True, None]},
        )

    def test_validate_checks_local_markdown_targets_and_preserves_raw_diagnostics(self):
        path = ROOT / "docs" / "fixture.md"
        links = ["native-runtime-migration.md#fragment", "#anchor", "https://example.invalid", "git+ssh://host",
                 "<missing-link.md> title"]
        markdown = (
            "---\nkeyflow_id: fixture\nstatus: stable\ntype: guide\n---\n"
            + "\n".join(f"[link]({link})" for link in links)
        )
        expected = "Broken markdown links:\n- docs/fixture.md: <missing-link.md> title\n"
        for mode in ("accepted", "deferred", "malformed"):
            with self.subTest(mode=mode):
                calls = []

                def invoke(protocol, operation, payload, *_args, **_kwargs):
                    if operation != "markdown-local-targets":
                        return None
                    calls.append((protocol, payload))
                    if mode == "deferred":
                        return None
                    rows = [["native-runtime-migration.md", None, None, None, "missing-link.md"]]
                    if mode == "malformed":
                        rows = [[None]]
                    output = json.dumps({"schema_version": 1, "result": {"rows": rows}}).encode()
                    return subprocess.CompletedProcess([], 0, output, b"")

                stream = io.StringIO()
                with patch.object(workflow_validate, "markdown_files_to_validate", return_value=[path]), patch.object(
                    workflow_validate, "_read_markdown", return_value=markdown,
                ), patch.object(workflow_validate, "node_graph_failures", return_value=[]), patch.object(
                    workflow_validate.NativeProbe, "_invoke", side_effect=invoke,
                ), redirect_stderr(stream):
                    self.assertEqual(1, workflow_validate.validate())
                self.assertEqual(expected, stream.getvalue())
                self.assertEqual([("--workflow-query-probe", {"links": [links]})], calls)

    def test_mixed_lengths_share_long_batch_and_retry_short_on_decline(self):
        paths = [ROOT / "docs" / f"mixed-{i}.md" for i in range(3)]
        texts = ["a" * 8192, "🌱" * 65536, "b" * 8192]
        for decline in (False, True):
            calls = []

            def request(protocol, operation, payload):
                if operation != "markdown-validation-batch":
                    return None
                self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                calls.append(payload)
                if decline and "long_texts" in payload:
                    return None
                return {"rows": [[[1, 0, False], None, [], []] for _ in next(iter(payload.values()))]}

            with patch.object(workflow_validate, "_read_markdown", side_effect=texts), patch.object(
                    workflow_validate.NativeProbe, "request", side_effect=request):
                rows = list(workflow_validate._markdown_documents(paths, {}))
            self.assertEqual([row[1] for row in rows], texts)
            self.assertEqual([{"long_texts": texts}] + ([{"texts": texts[::2]}] if decline else []), calls)

    def test_wide_mixed_batch_keeps_nodes_and_exact_references_in_one_request(self):
        docs = ["docs/long.md", "area/nodes/card.md", "docs/b.md", "docs/c.md"]
        paths = [ROOT / doc for doc in docs]
        texts = ["가" * 65525 + " `guide.md`", "node", "문" * 65536, "다" * 32764]
        self.assertEqual(163840, sum(map(len, texts)))
        empty = {"inline": [], "links": [], "relations": []}
        inline = dict(empty, inline=["guide.md"])
        facts = [0, {"use_when": False, "skip_when": False, "verification": False, "body_lines": 1}, []]
        reply = {"rows": [[[1, 0, False], None, [], []]] * 4, "nodes": [facts],
                 "references": [inline, empty, empty, empty]}
        saved = {}
        with patch.object(workflow_validate, "_read_markdown", side_effect=texts), patch.object(
                workflow_validate.NativeProbe, "request", return_value=reply) as probe:
            rows = list(workflow_validate._markdown_documents(paths, saved))
        probe.assert_called_once_with("--workflow-query-probe", "markdown-validation-batch",
                                      {"long_texts": texts, "wide": True, "nodes": [1]})
        self.assertLess(len(json.dumps(probe.call_args.args[2])), 1024 * 1024)
        self.assertEqual(paths, [row[0] for row in rows])
        self.assertEqual(saved[(docs[0], texts[0])], inline)
        self.assertEqual(saved[(docs[1], texts[1])], (empty, facts))
        # Omitted literals and missing node facts must force fresh graph checks.
        saved.clear()
        bad = dict(reply, references=[empty] * 4, nodes=[])
        with patch.object(workflow_validate, "_read_markdown", side_effect=texts), patch.object(
                workflow_validate.NativeProbe, "request", return_value=bad):
            list(workflow_validate._markdown_documents(paths, saved))
        self.assertEqual(saved, {(doc, text): empty for doc, text in zip(docs[2:], texts[2:])})

    def test_wide_mixed_decline_retries_split_groups_and_only_disables_wide(self):
        page = ["a" * 45000, "문" * 45000] + ["short"] * 14
        paths = [ROOT / ("area/nodes" if i % 16 == 2 else "docs") / f"{i}.md" for i in range(32)]
        for bad in (None, {"rows": []}, {"rows": [None] * 16, "unknown": []}):
            calls = []

            def request(protocol, operation, payload):
                self.assertEqual("markdown-validation-batch", operation)
                calls.append(dict(payload))
                if "wide" in payload:
                    return bad
                texts = payload.get("texts") or payload["long_texts"]
                return {"rows": [[[1, 0, False], None, [], []] for _ in texts]}

            with self.subTest(reply=bad), patch.object(workflow_validate, "_read_markdown", side_effect=page * 2), \
                    patch.object(workflow_validate.NativeProbe, "request", side_effect=request):
                rows = list(workflow_validate._markdown_documents(paths, {}))
            split = [{"texts": page[2:], "nodes": [0]}, {"long_texts": page[:1]}, {"long_texts": page[1:2]}]
            self.assertEqual([{"long_texts": page, "wide": True, "nodes": [2]}] + split * 2, calls)
            self.assertEqual([row[1] for row in rows], page * 2)
            self.assertTrue(all(row[-1] == [] for row in rows))

    def test_wide_mixed_invalid_row_cannot_hide_removed_option(self):
        paths = [ROOT / "docs" / f"{i}.md" for i in range(3)]
        texts = ["a" * 45000 + "\n--gate", "b" * 45000, "short"]
        reply = {"rows": [[[1, 0, False], None, [], []]] * 3}
        with patch.object(workflow_validate, "_read_markdown", side_effect=texts), patch.object(
                workflow_validate.NativeProbe, "request", return_value=reply) as probe:
            rows = list(workflow_validate._markdown_documents(paths, {}))
        probe.assert_called_once_with("--workflow-query-probe", "markdown-validation-batch",
                                      {"long_texts": texts, "wide": True})
        self.assertEqual([None, [], []], [row[-1] for row in rows])
        with patch.object(workflow_validate.NativeProbe, "request", return_value=None):
            errors = workflow_validate.removed_cli_option_failures(Path("docs/0.md"), rows[0][1])
        self.assertEqual(["docs/0.md:2: removed CLI option --gate; use gate or gate-batch"], errors)

    def test_wide_mixed_budget_rejects_surrogate_pairs_and_excess_characters(self):
        for texts in (["a" * 50000, "b" * 50000, "🌱", "x"],
                      ["가" * 65536, "b" * 65536, "c" * 32767, "d", "e"]):
            with self.subTest(lengths=list(map(len, texts))):
                groups = list(workflow_validate._markdown_batches(texts, set()))
                self.assertEqual(["texts"] + ["long_texts"] * (len(texts) - 2), [mode for mode, _ in groups])
                self.assertEqual(list(range(len(texts))), sorted(i for _, group in groups for i in group))

    def test_short_documents_split_only_when_surrogate_pairs_exceed_budget(self):
        paths = [ROOT / "docs" / f"row-{i}.md" for i in range(32)]
        texts = ["🌱" * 8192] * 16 + ["문" * 8192] * 16
        sizes = []

        def request(protocol, operation, payload):
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            self.assertEqual("markdown-validation-batch", operation)
            sizes.append(len(payload["texts"]))
            return {"rows": [[[1, 0, False], None, [], []] for _ in payload["texts"]]}

        with patch.object(workflow_validate, "_read_markdown", side_effect=texts), patch.object(
                workflow_validate.NativeProbe, "request", side_effect=request):
            result = list(workflow_validate._markdown_documents(paths, {}))
        self.assertEqual([10, 6, 16], sizes)
        self.assertEqual(paths, [row[0] for row in result])
        self.assertTrue(all(row[-1] == [] for row in result))

    def test_mixed_lengths_project_short_unicode_and_ascii_nodes(self):
        paths = [ROOT / "area/nodes" / f"node{i}.md" for i in range(3)]
        texts = ["a" * 8193, "한글", "short"]
        saved = {}
        facts = [0, {"use_when": False, "skip_when": False, "verification": False, "body_lines": 1}, []]
        refs = {"inline": [], "links": [], "relations": []}
        reply = {"rows": [[[1, 0, False], None, [], []]] * 3, "nodes": [facts, facts], "references": [refs] * 3}
        with patch.object(workflow_validate, "_read_markdown", side_effect=texts), patch.object(
                workflow_validate.NativeProbe, "request", return_value=reply) as probe:
            list(workflow_validate._markdown_documents(paths, saved))
        probe.assert_called_once_with("--workflow-query-probe", "markdown-validation-batch",
                                      {"long_texts": texts, "nodes": [1, 2]})
        self.assertEqual(saved, {("area/nodes/node1.md", "한글"): (refs, facts),
                                 ("area/nodes/node2.md", "short"): (refs, facts)})
        legacy = {}
        with patch.object(workflow_validate, "_read_markdown", side_effect=texts), patch.object(
                workflow_validate.NativeProbe, "request", side_effect=[None, {"rows": reply["rows"]}]) as probe:
            self.assertEqual(len(list(workflow_validate._markdown_documents(paths, legacy))), 3)
        self.assertEqual(probe.call_args.args[2], {"long_texts": texts})
        self.assertEqual(legacy, {})
        without_nodes = {}
        with patch.object(workflow_validate, "_read_markdown", side_effect=texts), patch.object(
                workflow_validate.NativeProbe, "request", return_value={"rows": reply["rows"], "references": reply["references"]}):
            documents = list(workflow_validate._markdown_documents(paths, without_nodes))
        self.assertEqual(len(documents), 3)
        self.assertEqual({}, without_nodes)

    def test_headerless_projection_keeps_repeated_literals_and_filters_patterns(self):
        from workflow_doc_node_rules import _probe_raw_document_refs

        doc = "area/nodes/check.md"
        text = "`x.md` `*.md` `<x>.md` `x.md`"
        refs = {"inline": ["x.md", "*.md", "<x>.md", "x.md"], "links": [], "relations": []}
        anatomy = {"use_when": False, "skip_when": False, "verification": False, "body_lines": 1}
        row = [0, anatomy, ["x.md", "x.md"]]
        with patch.object(workflow_validate.NativeProbe, "request", return_value=None) as probe:
            def project(facts):
                return _probe_raw_document_refs({doc: text}, {doc}, {(doc, text): (refs, facts)})

            self.assertEqual(project(row), ({doc: refs}, {doc: row}))
            probe.assert_not_called()
            self.assertEqual(project([0, anatomy, ["x.md"]]), ({}, {}))
            self.assertEqual(project([0, anatomy, refs["inline"]]), ({}, {}))

    def test_node_graph_reuses_only_exact_verified_body_projection(self):
        from workflow_doc_node_rules import _probe_raw_document_refs

        doc = "area/nodes/check.md"
        text = "`guide.md`"
        refs = {"inline": ["guide.md"], "links": [], "relations": []}
        anatomy = {"use_when": False, "skip_when": False, "verification": False, "body_lines": 1}
        row = [0, anatomy, ["guide.md"]]
        for facts in (row, [0, anatomy, []], [0, dict(anatomy, verification=True), ["guide.md"]]):
            saved = {}
            reply = {"rows": [[[1, 0, False], None, [], []]] * 2, "nodes": [facts],
                     "references": [{"inline": [], "links": [], "relations": []}, refs]}
            with patch.object(workflow_validate, "_read_markdown", side_effect=["plain", text]), patch.object(
                    workflow_validate.NativeProbe, "request", return_value=reply) as probe:
                list(workflow_validate._markdown_documents([ROOT / "plain.md", ROOT / doc], saved))
                self.assertEqual(probe.call_args.args[2]["nodes"], [1])
                probe.return_value = None
                found, nodes = _probe_raw_document_refs({doc: text}, {doc}, saved)
                if facts == row:
                    self.assertEqual((found, nodes), ({doc: refs}, {doc: row}))
                    probe.assert_called_once()
                    omitted = {(doc, text): (dict(refs, inline=[]), row)}
                    self.assertEqual(_probe_raw_document_refs({doc: text}, {doc}, omitted), ({}, {}))
                else:
                    self.assertEqual((found, nodes), ({}, {}))
                self.assertEqual(_probe_raw_document_refs({doc: text + "!"}, {doc}, saved), ({}, {}))

    def test_long_document_graph_reuses_only_matching_non_node_text(self):
        from workflow_doc_node_rules import _probe_raw_document_refs

        doc = "docs/long.md"
        text = "문" * 8193 + " `guide.md` [go](next.md#end)"
        refs = {"inline": ["guide.md"], "links": ["next.md"], "relations": []}
        reply = {"rows": [[[1, 0, False], None, [], []]], "references": [refs]}
        saved = {}
        with patch.object(workflow_validate, "_read_markdown", return_value=text), patch.object(
                workflow_validate.NativeProbe, "request", return_value=reply) as probe:
            list(workflow_validate._markdown_documents([ROOT / doc], saved))
            for source, nodes, expected in ((text, set(), {doc: refs}), (text + "!", set(), {}),
                                             (text, {doc}, {})):
                found, _ = _probe_raw_document_refs({doc: source}, nodes, saved)
                self.assertEqual(expected, found)
            self.assertEqual(1, probe.call_count)

    def test_long_markdown_groups_keep_character_limits_and_final_heading(self):
        header = "---\nmoru_card_contract: strict\n---\n"
        tail = "\n## Verification"
        card = header + "문" * (8193 - len(header + tail)) + tail
        texts = ["x" * 8192, card, "🌱" * 65536, "z" * 8193, "a" * 65537]
        paths = [ROOT / "docs" / f"row-{i}.md" for i in range(len(texts))]
        groups = []

        def request(protocol, operation, payload):
            if "long_texts" not in payload:
                return None
            self.assertEqual("markdown-validation-batch", operation)
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            groups.append(list(map(len, payload["long_texts"])))
            return {"rows": [[[0, 7, True], 63, [], []] if text == card else [[1, 0, False], None, [], []]
                             for text in payload["long_texts"]]}

        with patch.object(workflow_validate, "_read_markdown", side_effect=texts), patch.object(
                workflow_validate.NativeProbe, "request", side_effect=request):
            result = list(workflow_validate._markdown_documents(paths, {}))
        self.assertEqual([[8193, 65536], [8193]], groups)
        self.assertEqual(63, result[1][4])
        self.assertEqual([0, 4], [i for i, row in enumerate(result) if row[-1] is None])
        with patch.object(workflow_validate, "_read_markdown", side_effect=texts), patch.object(
                workflow_validate.NativeProbe, "request", return_value=None):
            fallback = list(workflow_validate._markdown_documents(paths, {}))
        self.assertEqual([row[:3] for row in result], [row[:3] for row in fallback])
        self.assertEqual([tuple(row[3]) for row in result], [tuple(row[3]) for row in fallback])

    def test_partial_links_preserve_neighboring_nodes_or_retry_legacy_request(self):
        paths = [ROOT / "docs/overflow.md", ROOT / "area/nodes/card.md"]
        texts = ["---\nstatus: draft\n---\n" + "[x](a)" * 257, "node"]
        refs = {"inline": [], "links": [], "relations": []}
        facts = [0, {"use_when": False, "skip_when": False, "verification": False, "body_lines": 1}, []]
        for legacy in (False, True):
            saved, requests = {}, []

            def request(protocol, operation, payload):
                if operation != "markdown-validation-batch":
                    return None
                requests.append(dict(payload))
                if legacy and "nodes" in payload:
                    return None
                reply = {"rows": [None, [[1, 0, False], None, [], []]], "references": [refs, refs]}
                if not legacy:
                    reply["nodes"] = [facts]
                return reply

            with patch.object(workflow_validate, "_read_markdown", side_effect=texts), patch.object(
                    workflow_validate.NativeProbe, "request", side_effect=request):
                result = list(workflow_validate._markdown_documents(paths, saved))
            self.assertEqual(requests[0], {"texts": texts, "partial": True, "nodes": [1]})
            self.assertEqual(requests[1:], [{"texts": texts, "partial": True}] if legacy else [])
            self.assertEqual(len(list(result[0][-2])), 257)
            expected = {("docs/overflow.md", texts[0]): refs}
            if not legacy:
                expected[("area/nodes/card.md", "node")] = (refs, facts)
            self.assertEqual(saved, expected)

    def test_markdown_row_decline_preserves_neighbors_and_next_batch(self):
        paths = [ROOT / "docs" / f"row-{i}.md" for i in range(18)]
        overflow = "---\nstatus: draft\n---\n" + "[x](a)" * 257
        texts = ["plain", overflow] + ["plain"] * 16
        batches = []

        def request(protocol, operation, payload):
            if operation != "markdown-validation-batch":
                return None
            batches.append(payload)
            rows = [[[1, 0, False], None, [], []] for _ in payload["texts"]]
            if len(batches) == 1:
                rows[1:3] = [None, ["bad"]]
            return {"rows": rows}

        with patch.object(workflow_validate, "_read_markdown", side_effect=texts), patch.object(
                workflow_validate.NativeProbe, "request", side_effect=request):
            result = list(workflow_validate._markdown_documents(paths, {}))
        self.assertEqual([16, 2], [len(batch["texts"]) for batch in batches])
        self.assertTrue(batches[0]["partial"])
        self.assertNotIn("partial", batches[1])
        self.assertEqual(paths, [row[0] for row in result])
        self.assertEqual(257, len(list(result[1][-2])))
        self.assertEqual([1, 2], [i for i, row in enumerate(result) if row[-1] is None])

    def test_validate_reports_frontmatter_and_strict_heading_failures_with_fallback(self):
        texts = [
            "# Missing envelope\n",
            "---\nstatus: stable\n",
            "---\nstatus: stable\n---\n# Missing keys\n",
            "---\nkeyflow_id: card\nstatus: stable\ntype: guide\nmoru_card_contract: strict\n---\n"
            + "\n".join(
                heading + ("Extra" if heading == "## Verification" else "\u00a0desc")
                for heading in workflow_validate.STRICT_CARD_REQUIRED_HEADINGS
            ),
        ]
        paths = [ROOT / "docs" / f"fixture-{i}.md" for i in range(len(texts))]
        replies = {
            "markdown-frontmatter": [[1, 0, False], [2, 0, False], [0, 5, False], [0, 0, True]],
            "strict-card-headings": [64],
        }
        expected = (
            "Invalid markdown frontmatter:\n"
            "- docs/fixture-0.md: missing frontmatter\n"
            "- docs/fixture-1.md: unterminated frontmatter\n"
            "- docs/fixture-2.md: missing keyflow_id, type\n"
            "Invalid strict card anatomy:\n"
            "- docs/fixture-3.md: strict card missing ## Verification\n"
        )
        for mode in ("accepted", "deferred", "malformed"):
            with self.subTest(mode=mode):
                calls = {}

                def invoke(protocol, operation, payload, *_args, **_kwargs):
                    if operation not in replies:
                        return None
                    self.assertEqual("--workflow-query-probe", protocol)
                    calls[operation] = payload
                    if mode == "deferred":
                        return None
                    rows = replies[operation] if mode == "accepted" else [True] * len(payload["texts"])
                    output = json.dumps({"schema_version": 1, "result": {"rows": rows}}).encode()
                    return subprocess.CompletedProcess([], 0, output, b"")

                stream = io.StringIO()
                with patch.object(workflow_validate, "markdown_files_to_validate", return_value=paths), patch.object(
                    workflow_validate, "_read_markdown", side_effect=texts,
                ), patch.object(workflow_validate, "node_graph_failures", return_value=[]), patch.object(
                    workflow_validate.NativeProbe, "_invoke", side_effect=invoke,
                ), redirect_stderr(stream):
                    self.assertEqual(1, workflow_validate.validate())
                self.assertEqual(expected, stream.getvalue())
                self.assertEqual({
                    "markdown-frontmatter": {"texts": texts},
                    "strict-card-headings": {"texts": [texts[-1]]},
                }, calls)

    def test_reading_budget_transport_preserves_boundary_and_order(self):
        for sizes, result in (
            ([99_999], {"total": 99_999, "order": []}),
            ([25_000, 50_000, 25_000], {"total": 100_000, "order": [1, 0, 2]}),
        ):
            documents = {f"card-{i}.md": size for i, size in enumerate(sizes)}
            self.check_probe(
                lambda: workflow_validate.reading_budget_failures(documents),
                "doc-reading-budget", {"sizes": sizes}, result,
                {"total": 100_000, "order": [0] * len(sizes)} if len(sizes) > 1
                else {"total": True, "order": []},
            )

    def test_removed_option_unicode_spaces_and_plausible_wrong_line_numbers(self):
        text = "--gate\u00a0x --gate\u3000\r\n--gate-batch\n--gate\u2003"
        invoke = lambda: workflow_validate.removed_cli_option_failures(Path("guide.md"), text)
        self.check_probe(invoke, "removed-doc-cli-option", {"text": text}, {"lines": [1, 3]}, {"lines": [2]})
        with patch.object(workflow_validate.NativeProbe, "request", return_value=None):
            expected = invoke()
        for invalid in ([], [1], [1, 2], [True, 3], [1, 1, 3]):
            self.assertFalse(workflow_validate._markdown_row(text, [[1, 0, False], None, [], invalid]))
            with patch.object(workflow_validate.NativeProbe, "request", return_value={"lines": invalid}):
                self.assertEqual(invoke(), expected)

    def test_multilingual_removed_option_line_breaks(self):
        text = "안내\x85--gate\u2028--gate-batch\u2029--gate."
        self.check_probe(
            lambda: workflow_validate.removed_cli_option_failures(Path("guide.md"), text),
            "removed-doc-cli-option", {"text": text}, {"lines": [2, 4]}, {"lines": [5]},
        )
        row = [[1, 0, False], None, [], [2, 4]]
        self.assertTrue(workflow_validate._markdown_row(text, row))
        self.assertTrue(workflow_validate._markdown_row(text, [*row[:3], None]))
        self.assertFalse(workflow_validate._markdown_row(text + "--gate명", row))

    def test_removed_cli_option_transport_preserves_splitlines_and_boundaries(self):
        text = "--gate-batch\r\n--gate_name\r--gate.\v--gate9\x1c--gate"
        self.check_probe(
            lambda: workflow_validate.removed_cli_option_failures(Path("guide.md"), text),
            "removed-doc-cli-option", {"text": text}, {"lines": [3, 5]},
            {"lines": [6]},
        )
        with patch.object(workflow_validate.NativeProbe, "request") as request:
            self.assertEqual(workflow_validate.removed_cli_option_failures(
                Path("guide.md"), "--gateé\n--gate"
            ), ["guide.md:2: removed CLI option --gate; use gate or gate-batch"])
            request.assert_not_called()

    def check_probe(self, invoke, operation, payload, result, malformed):
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = invoke()
        for status, reply in ((0, result), (125, None), (0, {"invalid": True}), (0, malformed)):
            with self.subTest(operation=operation, status=status, reply=reply):
                response = json.dumps({"schema_version": 1, "result": reply}).encode()
                with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), patch.object(
                    workflow_validate.NativeProbe, "available", return_value=True,
                ), patch("support.native_probe_transport.subprocess.run", return_value=
                         subprocess.CompletedProcess([], status, response, b"")) as transport:
                    self.assertEqual(invoke(), expected)
                    transport.assert_called_once()
                    self.assertEqual(transport.call_args.args[0][-2:], ["--workflow-query-probe", operation])
                    self.assertEqual(json.loads(transport.call_args.kwargs["input"]), payload)


if __name__ == "__main__":
    unittest.main()
