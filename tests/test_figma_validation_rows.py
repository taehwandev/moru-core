"""Oversized layout verification uses one guarded batch or the original summary."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))
import figma_summary_validate as schema
import figma_validate as cli
from figma_coverage import coverage_report
from figma_native_probe import _summary_text, _validation_payload


def summary():
    node = {"id": "1:2", "type": "FRAME", "effectiveVisible": True, "opacity": 0,
            "rotation": 0, "absoluteRenderBounds": {}, "constraints": False,
            "renderedPaints": {"fills": [{"type": "SOLID", "hex": "#FFFFFF"}]},
            "componentProperties": {"ignored": list(range(32000))}}
    return {"schemaVersion": 4, "layoutNodes": [node, None, {"id": "", "visible": 1}],
            "implementationInventory": {"renderedNodeIds": ["1:2"], "excludedNodes": []}}


class ValidationRows(unittest.TestCase):
    def test_blueprint_validation_keeps_structure_errors_and_usage_in_both_callers(self):
        items = [{"componentId": str(i), "structure": []} for i in range(11000)]
        items.extend([False, {}, {"structure": []}, {"componentId": "last", "structure": {}}])
        data = {"layoutNodes": [], "componentBlueprints": items}
        expected = schema._validate_summary_reference(data)
        self.assertIn("componentBlueprints[11000] is not an object", expected)
        self.assertIn("componentBlueprints[11003].structure not a list", expected)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            report = cli.format_report(expected, coverage)

        def reply(command, **kwargs):
            rest, rows, sections = json.loads(json.loads(kwargs["input"])["layout_text"])
            column = sections["componentBlueprints"]
            self.assertEqual(column["masks"], "1" * 11000 + "-010")
            ids = iter(column["values"])
            reduced = dict(rest, layoutNodes=rows, componentBlueprints=[
                None if mask == "-" else {"componentId": next(ids), "structure": [] if mask == "1" else None}
                for mask in column["masks"]
            ])
            self.assertEqual(list(ids), [])
            self.assertEqual(schema._validate_summary_reference(reduced), expected)
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(coverage_report(reduced), coverage)
            result = ({"problems": expected} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
            self.assertEqual(run.call_count, 2)
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 1, b"", b"")
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertIsNone(cli._native_loaded_report(data))
            self.assertEqual(run.call_count, 4)
        self.assertEqual(items[-1]["structure"], {})

    def test_blueprints_share_the_section_budget_and_keep_id_operands(self):
        items = [{"componentId": "c", "structure": []}] * 10665
        data = {"layoutNodes": [], "componentBlueprints": items, "effects": [None] * 21335}
        self.assertIn("layout_text", _validation_payload(data))
        data["effects"].append(None)
        self.assertIsNone(_validation_payload(data))
        data["effects"].pop()
        for invalid in (float("inf"), "x" * 1048576):
            items[-1] = {"componentId": invalid}
            self.assertIsNone(_validation_payload(data))

    def test_dense_diagnostics_preserve_mixed_positions_and_both_reports(self):
        data = {
            "layoutNodes": [],
            "screens": [{"id": str(i)} for i in range(4000)] + [False, {}, {"id": []}],
            "colors": [{"hex": "#ABCDEF"}] * 4000 + [None, {}, {"hex": "#bad"}],
            "textStyles": [{"fontSize": 12}] * 4000 + [False, {}, {"fontSize": True}],
            "gradients": [{"stops": [{"position": 0.5}] * 8}] * 1000 + [
                False, {"stops": None}, {}, {"stops": [False, {}, {"position": -1}]},
                {"stops": [{"position": True}]},
            ],
        }
        expected = schema._validate_summary_reference(data)
        self.assertIn("gradients[1003].stops[2].position out of [0,1]: -1", expected)
        self.assertIn("gradients[1004].stops[0].position out of [0,1]: True", expected)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            report = cli.format_report(expected, coverage)

        def decode(column, field):
            values = iter(column["values"])
            self.assertLessEqual(set(column["masks"]), {"-", "0"})
            rows = [None if mask == "-" else {field: next(values)} for mask in column["masks"]]
            self.assertEqual(list(values), [])
            return rows

        def reply(command, **kwargs):
            rest, rows, sections = json.loads(json.loads(kwargs["input"])["layout_text"])
            reduced = dict(rest, layoutNodes=rows)
            for key, field in (("screens", "id"), ("colors", "hex"), ("textStyles", "fontSize")):
                reduced[key] = decode(sections[key], field)
            groups = sections["gradients"]
            stops = iter(decode(groups["positions"], "position"))
            self.assertEqual(groups["widths"][:-5], [8] * 1000)
            self.assertIs(groups["widths"][-4], False)
            reduced["gradients"] = [
                None if n is None else {"stops": None if n is False else [next(stops) for _ in range(n)]}
                for n in groups["widths"]]
            self.assertEqual(list(stops), [])
            self.assertEqual(schema._validate_summary_reference(reduced), expected)
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(coverage_report(reduced), coverage)
            result = ({"problems": expected} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
            self.assertEqual(run.call_count, 2)
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 1, b"", b"")
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertIsNone(cli._native_loaded_report(data))
            self.assertEqual(run.call_count, 4)
            data["effects"] = [None] * 11000
            self.assertIsNone(cli._native_loaded_report(data))
            self.assertEqual(run.call_count, 4)
        self.assertIs(data["gradients"][-1]["stops"][0]["position"], True)

    def test_dense_positions_charge_every_stop_and_never_truncate_diagnostics(self):
        stops = [{"position": 0.5}] * 20000
        data = {"layoutNodes": [], "gradients": [{"stops": stops}], "effects": [None] * 11999}
        self.assertIn("layout_text", _validation_payload(data))
        data["effects"].append(None)
        self.assertIsNone(_validation_payload(data))
        data["effects"].pop()
        for bad in (float("inf"), "x" * 1048576):
            stops[-1] = {"position": bad}
            self.assertIsNone(_validation_payload(data))

    def test_shared_paint_and_reason_observations_reach_both_validators(self):
        large = "unobserved" * 120000
        ids = [str(i) for i in range(3600)]
        nodes = [dict(id=key, type="FRAME", visible=True, effectiveVisible=False,
                      visibilityReasons=[large], opacity=1, rotation=0,
                      renderedPaints={"fills": [{"type": "SOLID", "hex": "#FFFFFF",
                                                 "gradient": large, "index": i}]})
                 for i, key in enumerate(ids)]
        nodes[1].update(visibilityReasons=["", 7], renderedPaints={
            "strokes": [False, {"hex": "bad"}], "fills": False})
        nodes[2].update(effectiveVisible=True, visibilityReasons=False, renderedPaints=[])
        nodes[3] = None
        data = {"schemaVersion": 4, "layoutNodes": nodes, "textRuns": [{"text": large}]}
        expected = schema._validate_summary_reference(data)
        self.assertIn("layoutNodes[1].renderedPaints.strokes[1].hex invalid: 'bad'", expected)
        self.assertIn("layoutNodes[2].visibilityReasons present for rendered node", expected)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            report = cli.format_report(expected, coverage)

        def reply(command, **kwargs):
            text = json.loads(kwargs["input"])["layout_text"]
            self.assertNotIn("unobserved", text)
            rest, batch, columns = json.loads(text)
            self.assertEqual(columns, {"textRuns": 1})
            shapes = batch["observations"]
            self.assertEqual(len(shapes), 4)
            self.assertEqual(shapes[0]["visibilityReasons"], [len(large)])
            restored = []
            for key, slot in zip(batch["idCells"], batch["order"]):
                if key is None:
                    restored.append(None)
                    continue
                node = dict(shapes[slot], id=key)
                widths = node["visibilityReasons"]
                if isinstance(widths, list):
                    node["visibilityReasons"] = [None if n is None else "+" if n else "" for n in widths]
                groups = node["renderedPaints"]
                if isinstance(groups, dict):
                    node["renderedPaints"] = {
                        name: None if cells is None else [None if cell is None else
                            dict(type=cell[0], hex=cell[1]) for cell in cells]
                        for name, cells in groups.items()}
                restored.append(node)
            rest.update(layoutNodes=restored, textRuns=[None])
            self.assertEqual(schema._validate_summary_reference(rest), expected)
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(coverage_report(rest), coverage)
            result = ({"problems": expected} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
            self.assertEqual(run.call_count, 2)
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 1, b"", b"")
            self.assertEqual(schema.validate_summary(data), expected)
            data["textRuns"] = [large] * 15000
            self.assertIsNone(cli._native_loaded_report(data))
            data["textRuns"] = []
            nodes[0]["renderedPaints"]["fills"][0]["hex"] = large
            self.assertIsNone(cli._native_loaded_report(data))
            self.assertEqual(run.call_count, 3)
        self.assertIs(nodes[0]["visibilityReasons"][0], large)

    def test_mixed_templates_preserve_positions_missing_null_and_typed_ids(self):
        nodes = [dict(id=str(i), type="FRAME", visible=True, effectiveVisible=True,
                      opacity=1, rotation=0, strokeWeight=1) for i in range(4600)]
        del nodes[1]["id"]
        nodes[2] = False
        for i, value in enumerate((None, False, 0, [], {}, ["한", 1]), start=3):
            nodes[i]["id"] = value
        nodes[-1].update(visible=1, strokeWeight=-1)
        data = {"schemaVersion": 4, "layoutNodes": nodes, "textRuns": [{}] * 500,
                "implementationInventory": {"renderedNodeIds": ["None", "False"], "excludedNodes": []}}
        errors = schema._validate_summary_reference(data)
        self.assertIn("layoutNodes[1].id missing", errors)
        self.assertIn("layoutNodes[2] is not an object", errors)
        self.assertIn("layoutNodes[4599].strokeWeight invalid: -1", errors)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            report = cli.format_report(errors, coverage)
        self.assertEqual(coverage["layoutNodes"]["total"], 4599)

        def reply(command, **kwargs):
            rest, batch = json.loads(json.loads(kwargs["input"])["layout_text"])
            cells = batch["idCells"]
            self.assertEqual(cells[:9], ["0", [], None, [None], [False], [0], [[]], [{}], [["한", 1]]])
            self.assertEqual(batch["order"][:4], [0, 0, 1, 0])
            rebuilt = []
            for cell, slot in zip(cells, batch["order"]):
                shape = batch["shapes"][slot]
                if cell is None or cell == []:
                    rebuilt.append(None if cell is None else shape)
                else:
                    rebuilt.append(dict(shape, id=cell if isinstance(cell, str) else cell[0]))
            rest["layoutNodes"] = rebuilt
            self.assertEqual(schema._validate_summary_reference(rest), errors)
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(coverage_report(rest), coverage)
            result = ({"problems": errors} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), errors)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 125, b"", b"")
            self.assertEqual(schema.validate_summary(data), errors)
            self.assertEqual(run.call_count, 3)
        self.assertNotIn("id", nodes[1])
        self.assertIs(nodes[2], False)
        nodes[1]["id"] = float("inf")
        self.assertIsNone(_validation_payload(data))

    def test_shared_layout_joins_compact_inventories_before_both_reports(self):
        ids = [str(i) for i in range(4800)]
        nodes = [dict(id=key, type="FRAME", visible=True, opacity=1, effectiveVisible=True,
                      strokeWeight=0, rotation=0) for key in ids]
        nodes[-1].update(effectiveVisible=False, visibilityReasons=["hidden"])
        data = {"schemaVersion": 4, "layoutNodes": nodes,
                "implementationInventory": {"renderedNodeIds": ids, "excludedNodes": [
                    {"id": ids[-1], "reasons": ["x" * 1050000, ""]}]},
                "assetCandidates": [{"id": ids[-1], "imageRefs": ["ref"], "ignored": [0] * 32000}],
                "flowInteractions": [{"fromNodeId": ids[-1]}], "textRuns": [{}] * 2100}
        errors = schema._validate_summary_reference(data)
        self.assertIn("assetCandidates includes excluded node id: 4799", errors)
        self.assertIn("implementationInventory.excludedNodes[0].reasons missing", errors)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            report = cli.format_report(errors, coverage)

        def reply(command, **kwargs):
            rest, batch, cols = json.loads(json.loads(kwargs["input"])["layout_text"])
            self.assertEqual(len(batch["shapes"]), 2)
            self.assertEqual(cols["assetCandidates"], [["4799", 2]])
            rendered, excluded = cols["implementationInventory"]
            self.assertEqual(excluded, [["4799", [1050000, 0]]])
            rest.update(layoutNodes=[dict(batch["shapes"][slot], id=key)
                                     for key, slot in zip(batch["ids"], batch["order"])],
                        implementationInventory={"renderedNodeIds": rendered, "excludedNodes": [
                            {"id": key, "reasons": ["+" if n else "" for n in widths]}
                            for key, widths in excluded]},
                        assetCandidates=[{"id": key, "imageRefs": mask & 2}
                                         for key, mask in cols["assetCandidates"]],
                        flowInteractions=[{"fromNodeId": key} for key in cols["flowInteractions"]],
                        textRuns=[None] * cols["textRuns"])
            self.assertEqual(schema._validate_summary_reference(rest), errors)
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(coverage_report(rest), coverage)
            result = ({"problems": errors} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), errors)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
            self.assertEqual(run.call_count, 2)
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 1, b"", b"")
            self.assertEqual(schema.validate_summary(data), errors)
            data["effects"] = [None] * 16000
            self.assertIsNone(cli._native_loaded_report(data))
            self.assertEqual(run.call_count, 3)
        self.assertEqual(nodes[-1]["visibilityReasons"], ["hidden"])

    def test_repeated_layout_shapes_keep_ids_geometry_paints_and_diagnostics(self):
        ids = [str(i) for i in range(5200)]
        nodes = [dict(id=key, type="FRAME", effectiveVisible=True, opacity=1,
                      absoluteBoundingBox=dict(x=i, y=0, width=30, height=10),
                      rotation=0, constraints={}, renderedPaints={"fills": [{"type": "SOLID"}]})
                 for i, key in enumerate(ids)]
        nodes[1]["opacity"] = True
        nodes[-2]["absoluteBoundingBox"]["width"] = False
        nodes[-1].update(id="1", effectiveVisible=False, visibilityReasons=["hidden"], strokeWeight=-1)
        data = {"schemaVersion": 4, "layoutNodes": nodes,
                "implementationInventory": {"renderedNodeIds": ids, "excludedNodes": []}}
        expected = schema._validate_summary_reference(data)
        self.assertIn("layoutNodes[1].opacity out of [0,1]: True", expected)
        self.assertIn("layoutNodes[5198].absoluteBoundingBox malformed", expected)
        self.assertIn("layoutNodes[5199].strokeWeight invalid: -1", expected)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            report = cli.format_report(expected, coverage)

        def reply(command, **kwargs):
            rest, batch = json.loads(json.loads(kwargs["input"])["layout_text"])
            self.assertEqual(len(batch["shapes"]), 4)
            self.assertEqual(batch["ids"], ids[:-1] + ["1"])
            rest["layoutNodes"] = [dict(batch["shapes"][slot], id=key)
                                   for key, slot in zip(batch["ids"], batch["order"])]
            self.assertEqual(schema._validate_summary_reference(rest), expected)
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(coverage_report(rest), coverage)
            result = ({"problems": expected} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
            self.assertEqual(run.call_count, 2)
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 1, b"", b"")
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(run.call_count, 3)
            nodes[1]["absoluteBoundingBox"]["x"] = float("inf")
            self.assertIsNone(cli._native_loaded_report(data))
            self.assertEqual(run.call_count, 3)
        self.assertEqual(nodes[-1]["absoluteBoundingBox"]["x"], 5199)

    def test_dense_inventories_keep_diagnostics_first_asset_and_shared_limits(self):
        data = {"schemaVersion": 4, "layoutNodes": [],
                "implementationInventory": {"renderedNodeIds": [], "excludedNodes": [
                    {"id": "h", "reasons": ["hidden"]}]},
                "assetCandidates": [{"id": str(i)} for i in range(9000)] + [
                    None, {"id": "h", "imageRefs": ["ref"], "nearestComponentName": "N"},
                    {"id": "h", "assetPath": "later"}, {"id": [], "renderFallbackIds": ["x"]}],
                "assetInventory": [{"dedupKey": "x", "usageCount": 1}] * 1400 + [
                    {"dedupKey": "", "usageCount": False, "nameUnclear": True, "nearestComponentName": "C"}],
                "components": [{"componentId": "c", "usageCount": 2, "instanceNodeIds": ["h"],
                                "variantProperties": {"v": 1}}, False]}
        expected = schema._validate_summary_reference(data)
        self.assertIn("assetCandidates[9000] is not an object", expected)
        self.assertIn("assetCandidates[9003].id is not a string id", expected)
        self.assertIn("assetInventory[1400].usageCount invalid: False", expected)
        self.assertIn("components[0].instanceNodeIds includes excluded node ids: h", expected)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            self.assertEqual(coverage["assets"]["withPath"], 0)
            report = cli.format_report(expected, coverage)

        def reply(command, **kwargs):
            rest, rows, columns = json.loads(json.loads(kwargs["input"])["layout_text"])
            self.assertEqual(rows, [])
            self.assertEqual(rest["implementationInventory"], data["implementationInventory"])
            assets = columns["assetCandidates"]
            self.assertEqual(assets["masks"], "0" * 9000 + "-a14")
            self.assertEqual(assets["values"], [str(i) for i in range(9000)] + ["h", "h", []])
            self.assertEqual(columns["assetInventory"]["masks"], "0" * 1400 + "3")
            self.assertIs(columns["assetInventory"]["values"][-1], False)
            self.assertEqual(columns["components"], {"masks": "1-", "values": ["c", 2, ["h"]]})
            result = ({"problems": expected} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
            self.assertEqual(run.call_count, 2)
            data["textRuns"] = [None] * 22000
            self.assertIsNone(cli._native_loaded_report(data))
            self.assertEqual(run.call_count, 2)
        self.assertEqual(data["assetCandidates"][-2]["assetPath"], "later")

    def test_wide_screen_list_keeps_id_errors_metadata_and_coverage(self):
        large = "x" * 1048576
        screens = [{"id": str(i), "name": "A", "width": 20, "height": 10} for i in range(4000)]
        screens.extend([False, {}, {"id": []}, {"id": 1}, {"id": "0"}])
        data = {"layoutNodes": [], "screens": screens, "layoutMetrics": {"details": large},
                "meta": {"fileKey": "k", "startNodeId": 0, "extra": large}}
        self.assertIsNone(_summary_text(screens))
        expected = schema._validate_summary_reference(data)
        self.assertEqual([p for p in expected if p.startswith(("screens[", "meta."))], [
            "meta.startNodeId missing", "meta.generatedAt missing", "screens[4000] is not an object",
            "screens[4001].id missing", "screens[4002].id missing"])
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            report = cli.format_report(expected, coverage)

        def reply(command, **kwargs):
            rest, rows, sections = json.loads(json.loads(kwargs["input"])["layout_text"])
            self.assertEqual(rest, {"layoutMetrics": {}, "meta": {
                "fileKey": "k", "startNodeId": 0, "generatedAt": None}})
            cells = sections["screens"]
            self.assertEqual(cells[-5:], [None, [None], [[]], [1], ["0"]])
            reduced = dict(rest, layoutNodes=rows, screens=[
                None if cell is None else {"id": cell[0]} for cell in cells])
            self.assertEqual(schema._validate_summary_reference(reduced), expected)
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(coverage_report(reduced), coverage)
            result = ({"problems": expected} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
            self.assertEqual(run.call_count, 2)
            data["effects"] = [None] * 28000
            self.assertEqual(schema.validate_summary(data), schema._validate_summary_reference(data))
            self.assertIsNone(cli._native_loaded_report(data))
            self.assertEqual(run.call_count, 2)
        self.assertIs(data["layoutMetrics"]["details"], large)

    def test_screen_columns_do_not_mask_invalid_top_level_types_or_drop_large_ids(self):
        data = {"layoutNodes": [], "screens": [{"name": "x" * 1048576}], "meta": 0, "layoutMetrics": []}
        rest, _, sections = json.loads(_validation_payload(data)["layout_text"])
        self.assertEqual(rest, {"meta": 0, "layoutMetrics": []})
        self.assertEqual(sections, {"screens": [[None]]})
        data["screens"][0]["id"] = "y" * 1048576
        self.assertIsNone(_validation_payload(data))

    def test_large_layout_bounds_keep_coordinates_and_coverage_in_both_callers(self):
        box = dict(x=-1.25, y=2, width=120, height=32)
        nodes = [dict(id=str(i), type="TEXT", absoluteBoundingBox=box, rotation=0,
                      absoluteRenderBounds=box, constraints={"vertical": "TOP"}, effectiveVisible=True)
                 for i in range(1600)]
        nodes[-3].update(absoluteBoundingBox=[], constraints=None, rotation=False)
        nodes[-2].update(absoluteBoundingBox=None, absoluteRenderBounds=None, constraints=False)
        nodes[-1].update(absoluteBoundingBox=dict(box, width=False), rotation=None)
        ids = [node["id"] for node in nodes]
        data = {"schemaVersion": 4, "layoutNodes": nodes,
                "implementationInventory": {"renderedNodeIds": ids, "excludedNodes": []}}
        expected = schema._validate_summary_reference(data)
        self.assertEqual([p for p in expected if "BoundingBox" in p], [
            "layoutNodes[1597].absoluteBoundingBox malformed",
            "layoutNodes[1599].absoluteBoundingBox malformed"])
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            report = cli.format_report(expected, coverage)

        def reply(command, **kwargs):
            rest, rows, columns = json.loads(json.loads(kwargs["input"])["layout_text"])
            self.assertEqual(columns["implementationInventory"], [ids, []])
            self.assertEqual(rows[0], [12051, "0", "TEXT", True, [-1.25, 2, 120, 32]])
            self.assertIs(rows[-3][-1], False)
            self.assertIsNone(rows[-2][-1])
            self.assertIs(rows[-1][-1][2], False)
            decoded = []
            for bits, node_id, kind, visible, bounds in rows:
                if isinstance(bounds, list):
                    bounds = dict(zip(("x", "y", "width", "height"), bounds))
                decoded.append(dict(id=node_id, type=kind, effectiveVisible=visible,
                                    absoluteBoundingBox=bounds, rotation=bits & 512 or None,
                                    absoluteRenderBounds=bits & 1024 or None, constraints=bits & 2048 or None))
            rest.update(layoutNodes=decoded, implementationInventory=data["implementationInventory"])
            self.assertEqual(schema._validate_summary_reference(rest), expected)
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(coverage_report(rest), coverage)
            result = ({"problems": expected} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
            self.assertEqual(run.call_count, 2)
        self.assertIs(nodes[0]["absoluteBoundingBox"], box)

    def test_geometry_shares_budget_and_declines_unsupported_coordinates(self):
        box = {"x": 0, "y": 0, "height": 1, "extra": "x" * 1048576}
        data = {"layoutNodes": [{"absoluteBoundingBox": box}]}
        self.assertEqual(json.loads(_validation_payload(data)["layout_text"])[1], [[8448, [0, 0, None, 1]]])
        data["effects"] = [None] * 31994
        self.assertIsNone(_validation_payload(data))
        data["effects"] = []
        box["x"] = float("inf")
        self.assertIsNone(_validation_payload(data))

    def test_visibility_partition_keeps_overlap_leaks_and_reason_errors(self):
        large = "inherited" * 120000
        hidden = {"id": "h", "type": "TEXT", "effectiveVisible": False,
                  "visibilityReasons": [large], "renderedPaints": {"fills": [{"type": "SOLID", "raw": large}]}}
        inventory = {"renderedNodeIds": ["r", "r", "h", ""],
                     "excludedNodes": [{"id": "h", "reasons": [large], "name": large},
                                       False, {"id": "", "reasons": [large, ""]},
                                       {"id": "x", "reasons": [True]}]}
        data = {"schemaVersion": 4, "layoutNodes": [hidden, dict(hidden, id="x", visibilityReasons=[0]),
                {"id": "r", "effectiveVisible": True, "visibilityReasons": [large]}],
                "implementationInventory": inventory, "flowEdges": [{"fromNodeId": "h"}],
                "components": [{"componentId": "x", "usageCount": 1, "instanceNodeIds": ["x", "h"]}]}
        expected = schema._validate_summary_reference(data)
        for problem in ("layoutNodes[1].visibilityReasons missing for excluded node",
                        "layoutNodes[2].visibilityReasons present for rendered node",
                        "implementationInventory.excludedNodes[1] is not an object",
                        "implementationInventory.excludedNodes[2].reasons missing",
                        "implementationInventory rendered and excluded node ids overlap: h",
                        "components[0].instanceNodeIds includes excluded node ids: h, x",
                        "flowEdges includes excluded source node id: h"):
            self.assertIn(problem, expected)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            report = cli.format_report(expected, coverage)
        self.assertEqual(coverage["layoutNodes"]["excluded"], 3)
        self.assertEqual(coverage["layoutNodes"]["rendered"], 3)

        def reply(command, **kwargs):
            text = json.loads(kwargs["input"])["layout_text"]
            self.assertNotIn("inherited", text)
            rest, rows, columns = json.loads(text)
            self.assertNotIn("implementationInventory", rest)
            self.assertEqual(columns["implementationInventory"], [inventory["renderedNodeIds"], [
                ["h", [len(large)]], None, ["", [len(large), 0]], ["x", [None]]]])
            self.assertEqual(rows[0][4], [len(large)])
            self.assertEqual(rows[1][4], [None])
            self.assertEqual(rows[2][-1], [len(large)])
            self.assertEqual(rows[0][-1], {"fills": [["SOLID", None]]})
            def reasons(widths):
                return [None if n is None else "x" if n else "" for n in widths]

            reduced = dict(data)
            reduced["layoutNodes"] = [dict(node, visibilityReasons=reasons(row[slot]))
                                      for node, row, slot in zip(data["layoutNodes"], rows, (4, 4, -1))]
            ids, cells = columns["implementationInventory"]
            reduced["implementationInventory"] = {"renderedNodeIds": ids, "excludedNodes": [
                None if cell is None else {"id": cell[0], "reasons": reasons(cell[1])} for cell in cells]}
            self.assertEqual(schema._validate_summary_reference(reduced), expected)
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(coverage_report(reduced), coverage)
            result = ({"problems": expected} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
            self.assertEqual(run.call_count, 2)
            inventory["excludedNodes"][0]["id"] = large
            self.assertIsNone(cli._native_loaded_report(data))
            self.assertEqual(run.call_count, 2)
        self.assertEqual(hidden["visibilityReasons"], [large])

    def test_dense_exclusions_preserve_order_overlap_and_leaks_for_both_reports(self):
        hidden = [{"id": str(i), "reasons": ["private"]} for i in range(12000)]
        hidden.extend([False, {}, {"id": "bad", "reasons": {}}, {"id": "empty", "reasons": []},
                       {"id": "last", "reasons": ["ok", "", None]}])
        data = {"layoutNodes": [], "schemaVersion": 4, "flowEdges": [{"fromNodeId": "last"}],
                "implementationInventory": {"renderedNodeIds": ["0", "0"], "excludedNodes": hidden}}
        expected = schema._validate_summary_reference(data)
        self.assertIn("implementationInventory rendered and excluded node ids overlap: 0", expected)
        self.assertIn("implementationInventory.excludedNodes[12004].reasons missing", expected)
        self.assertIn("flowEdges includes excluded source node id: last", expected)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            report = cli.format_report(expected, coverage)
        self.assertEqual(coverage["layoutNodes"]["excluded"], 12004)

        def reply(command, **kwargs):
            text = json.loads(kwargs["input"])["layout_text"]
            self.assertNotIn("private", text)
            rest, rows, sections = json.loads(text)
            packet = sections["implementationInventory"]
            self.assertEqual(packet["markers"], "1." * 12000 + "-nf.10x.")
            self.assertEqual(packet["ids"], [str(i) for i in range(12000)] + [None, "bad", "empty", "last"])
            reduced = [{"id": key, "reasons": ["+"]} for key in packet["ids"][:12000]]
            reduced.extend([None, {"id": None}, {"id": "bad", "reasons": False}, {"id": "empty", "reasons": []},
                            {"id": "last", "reasons": ["+", "", None]}])
            restored = dict(rest, layoutNodes=rows, flowEdges=[{"fromNodeId": sections["flowEdges"][0]}],
                            implementationInventory={"renderedNodeIds": packet["rendered"], "excludedNodes": reduced})
            self.assertEqual(schema._validate_summary_reference(restored), expected)
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(coverage_report(restored), coverage)
            result = ({"problems": expected} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
            self.assertEqual(run.call_count, 2)
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 1, b"", b"")
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertIsNone(cli._native_loaded_report(data))
            self.assertEqual(run.call_count, 4)
        self.assertEqual(hidden[-1]["reasons"], ["ok", "", None])

    def test_dense_exclusions_charge_rows_and_each_reason_without_clipping_ids(self):
        hidden = [{"id": "h", "reasons": ["a", "b"]}] * 10000
        data = {"layoutNodes": [], "effects": [None] * 1999,
                "implementationInventory": {"renderedNodeIds": ["r"], "excludedNodes": hidden}}
        self.assertIn("layout_text", _validation_payload(data))
        hidden[-1] = {"id": "h", "reasons": ["a", "b", "c"]}
        self.assertIsNone(_validation_payload(data))
        hidden[-1] = {"id": "h" * 1048576, "reasons": []}
        self.assertIsNone(_validation_payload(data))

    def test_visibility_lists_share_budget_and_keep_empty_or_invalid_reasons(self):
        inventory = {"renderedNodeIds": [], "excludedNodes": [
            {"id": "a", "name": "x" * 1048576, "reasons": []}, {"id": "b", "reasons": {}}, {}]}
        data = {"layoutNodes": [], "implementationInventory": inventory}
        text = _validation_payload(data)["layout_text"]
        self.assertEqual(json.loads(text)[2]["implementationInventory"], [
            [], [["a", []], ["b", False], [None, None]]])
        inventory["excludedNodes"][0]["reasons"] = ["x"] * 32000
        self.assertIsNone(_validation_payload(data))

    def test_nested_paints_keep_field_order_and_diagnostics_in_both_callers(self):
        large = "unused" * 180000
        stack = {"z": [None, {"type": "", "hex": 0}, {"type": "GRADIENT", "stops": [large]}],
                 "a": {"unexpected": large}, "fills": [], "strokes": [{"hex": "bad"}]}
        data = {"layoutNodes": [{"id": "1", "type": None, "renderedPaints": stack,
                                "strokeWeight": -1}, {"renderedPaints": False}],
                "textRuns": [{"text": large}]}
        expected = schema._validate_summary_reference(data)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            report = cli.format_report(expected, coverage)
        self.assertEqual(coverage["layoutNodes"]["withRenderedPaints"], 1)

        def reply(command, **kwargs):
            text = json.loads(kwargs["input"])["layout_text"]
            self.assertNotIn("unused", text)
            rest, rows, sections = json.loads(text)
            self.assertEqual(sections, {"textRuns": 1})
            self.assertEqual(rows[0][0], 4096 + 1 + 2 + 64 + 128)
            self.assertEqual(rows[1], [64, False])
            paints = rows[0][3]
            self.assertEqual(list(paints), list(stack))
            restored = {key: None if group is None else [
                None if cell is None else dict(zip(("type", "hex"), cell)) for cell in group
            ] for key, group in paints.items()}
            rest.update(layoutNodes=[dict(data["layoutNodes"][0], renderedPaints=restored),
                                     data["layoutNodes"][1]], textRuns=[None])
            self.assertEqual(schema._validate_summary_reference(rest), expected)
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(coverage_report(rest), coverage)
            result = ({"problems": expected} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
            self.assertEqual(run.call_count, 2)
            stack["z"][1]["hex"] = large
            self.assertIsNone(cli._native_loaded_report(data))
            self.assertEqual(run.call_count, 2)
        self.assertIs(data["layoutNodes"][0]["renderedPaints"], stack)

    def test_paint_rows_charge_the_shared_section_budget(self):
        data = {"layoutNodes": [{"renderedPaints": {"fills": [
            {"extra": "x" * 1048576}, {}]}}], "textRuns": [None] * 31995}
        self.assertIsNone(_validation_payload(data))

    def test_color_errors_nested_stops_and_variable_counts_share_one_packet(self):
        large = "extra" * 220000
        data = {
            "layoutNodes": [],
            "designTokens": {"variables": {"variables": [{"value": large}, None]}, "colorStyles": [large]},
            "colors": [None, {}, {"hex": "#BAD"}, {"hex": "#ABCDEF", "sources": [large]}],
            "gradients": [False, {}, {"stops": None}, {"stops": [False, {}, {"position": -0.002},
                          {"position": True}, {"position": 1.001, "hex": large}]}],
        }
        expected = schema._validate_summary_reference(data)
        self.assertEqual([p for p in expected if p.startswith(("colors[", "gradients["))], [
            "colors[0] is not an object", "colors[1].hex invalid: None", "colors[2].hex invalid: '#BAD'",
            "gradients[0] is not an object", "gradients[2].stops is not a list",
            "gradients[3].stops[0] is not an object",
            "gradients[3].stops[2].position out of [0,1]: -0.002",
            "gradients[3].stops[3].position out of [0,1]: True",
        ])
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            report = cli.format_report(expected, coverage)
        self.assertEqual(coverage["variables"], {"count": 2, "metadataAvailable": True})

        def reply(command, **kwargs):
            packet = json.loads(json.loads(kwargs["input"])["layout_text"])
            self.assertEqual(packet, [{}, [], {
                "designTokens": 2, "colors": [None, [None], ["#BAD"], ["#ABCDEF"]],
                "gradients": [None, [], False, [None, [None], [-0.002], [True], [1.001]]],
            }])
            self.assertIs(packet[2]["gradients"][3][3][0], True)
            result = ({"problems": expected} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
            self.assertEqual(run.call_count, 2)
            data["gradients"][3]["stops"][2]["position"] = large
            self.assertIsNone(cli._native_loaded_report(data))
            self.assertEqual(run.call_count, 2)

    def test_variable_presence_and_nested_budget(self):
        for tokens, count in [({}, None), ({"variables": False}, 0), ({"variables": {"variables": []}}, 0)]:
            tokens["colorStyles"] = ["x" * (1024 * 1024)]
            data = {"layoutNodes": [], "designTokens": tokens}
            self.assertEqual(json.loads(_validation_payload(data)["layout_text"]), [{}, [], {"designTokens": count}])
        data = {"layoutNodes": [], "designTokens": {"variables": {"variables": [None] * 31999}},
                "gradients": [{"stops": [{}]}]}
        self.assertIsNone(_validation_payload(data))

    def test_inventory_rows_keep_malformed_positions_first_asset_and_visibility(self):
        large = "unused" * 200000
        data = {
            "schemaVersion": 4, "layoutNodes": [],
            "implementationInventory": {"renderedNodeIds": [], "excludedNodes": [
                {"id": "h", "reasons": ["hidden"]}]},
            "assetCandidates": [None, {"id": "h", "imageRefs": [large], "nearestComponentName": large},
                                {"id": "h", "assetPath": large}, {"id": [], "renderFallbackIds": ["a"]}],
            "assetInventory": [{"dedupKey": "", "usageCount": False, "nameUnclear": True,
                                "nearestComponentName": large}],
            "components": [{"componentId": "c", "usageCount": 2, "instanceNodeIds": ["h"],
                            "variantProperties": {"a": large}}, None],
        }
        expected = schema._validate_summary_reference(data)
        self.assertIn("assetCandidates[3].id is not a string id", expected)
        self.assertIn("components[0].instanceNodeIds includes excluded node ids: h", expected)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            self.assertEqual(coverage["assets"]["withPath"], 0)
            report = cli.format_report(expected, coverage)

        def reply(command, **kwargs):
            rest, rows, columns = json.loads(json.loads(kwargs["input"])["layout_text"])
            self.assertEqual(rows, [])
            self.assertFalse(rest.keys() & columns.keys())
            self.assertEqual(columns, {
                "assetCandidates": [None, ["h", 10], ["h", 1], [[], 4]],
                "assetInventory": [["", False, 3]], "components": [["c", 2, ["h"], 1], None],
            })
            self.assertIs(columns["assetInventory"][0][1], False)
            result = ({"problems": expected} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
            self.assertEqual(run.call_count, 2)
            data["components"][0]["variantProperties"] = object()
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(run.call_count, 2)

    def test_inventory_diagnostic_values_and_cumulative_budget_cannot_be_truncated(self):
        data = {"layoutNodes": [], "components": [{"usageCount": "x" * (1024 * 1024)}]}
        self.assertIsNone(_validation_payload(data))
        data.update(components=[{}], textRuns=[None] * 32000)
        self.assertIsNone(_validation_payload(data))

    def test_large_worklists_keep_indices_leaks_and_coverage_in_both_callers(self):
        large = "private" * 160000
        data = {
            "schemaVersion": 4, "layoutNodes": [],
            "implementationInventory": {"renderedNodeIds": [], "excludedNodes": [
                {"id": "1:2", "reasons": ["hidden"]}]},
            "flowEdges": [0, {"fromNodeId": "1:2", "toName": large}],
            "flowInteractions": [None, {"fromNodeId": [large]}, {"fromNodeId": "1:2", "rawAction": large}],
            "textStyles": [None, {"fontSize": False, "examples": large}, {}, {"fontSize": -1.5}],
            "componentBlueprints": [None, {"componentId": "c", "structure": [large]}, {"structure": {}}],
            "textRuns": [{"text": large}, None], "effects": [{"layers": large}],
        }
        expected = schema._validate_summary_reference(data)
        self.assertIn("flowInteractions[1].fromNodeId is not a string id", expected)
        self.assertIn("flowEdges includes excluded source node id: 1:2", expected)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            report = cli.format_report(expected, coverage)

        def reply(command, **kwargs):
            text = json.loads(kwargs["input"])["layout_text"]
            self.assertNotIn("private", text)
            rest, rows, sections = json.loads(text)
            self.assertEqual(rows, [])
            self.assertFalse(rest.keys() & sections.keys())
            rest["layoutNodes"] = rows
            for key, column in sections.items():
                if key in ("textRuns", "effects"):
                    rest[key] = [None] * column
                elif key == "componentBlueprints":
                    rest[key] = [None if row is None else {"componentId": row[0],
                                 "structure": [] if row[1] else None} for row in column]
                elif key == "textStyles":
                    rest[key] = [None if row is None else {"fontSize": row[0]} for row in column]
                else:
                    rest[key] = [{"fromNodeId": value} for value in column]
            self.assertEqual(schema._validate_summary_reference(rest), expected)
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(coverage_report(rest), coverage)
            result = ({"problems": expected} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
        self.assertEqual(run.call_count, 2)
        self.assertIs(data["textRuns"][0]["text"], large)

    def test_combined_budget_and_required_diagnostic_values_decline_without_truncation(self):
        data = summary()
        data["textRuns"] = [None] * 32000
        self.assertIsNone(_validation_payload(data))
        data["textRuns"] = []
        data["textStyles"] = [{"fontSize": "x" * (1024 * 1024)}]
        self.assertIsNone(_validation_payload(data))

    def test_long_valid_text_preserves_layout_mask_and_declined_response_uses_original(self):
        data = {"layoutNodes": [{"id": "1:2", "type": None, "effectiveVisible": True}],
                "textRuns": [{"text": "가" * 200000}], "effects": [None],
                "flowInteractions": "invalid"}
        rest, rows, sections = json.loads(_validation_payload(data)["layout_text"])
        self.assertEqual(rest, {"flowInteractions": "invalid"})
        self.assertEqual(rows, [[19, "1:2", None, True]])
        self.assertEqual(sections, {"textRuns": 1, "effects": 1})
        expected = schema._validate_summary_reference(data)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, b"", b"")
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertIsNone(cli._native_loaded_report(data))
            self.assertEqual(run.call_count, 2)

    def test_both_callers_keep_order_visibility_and_report_fields(self):
        data = summary()
        self.assertIsNone(_summary_text(data))
        expected = schema._validate_summary_reference(data)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            report = cli.format_report(expected, coverage)

        def reply(command, **kwargs):
            payload = json.loads(kwargs["input"])
            self.assertNotIn("text", payload)
            rest, rows = json.loads(payload["layout_text"])
            self.assertNotIn("ignored", payload["layout_text"])
            # Decode the wire independently of the encoder, including missing vs null.
            fields = ("id", "type", "visible", "opacity", "effectiveVisible", "visibilityReasons",
                      "renderedPaints", "strokeWeight", "absoluteBoundingBox", "rotation",
                      "absoluteRenderBounds", "constraints")
            rest["layoutNodes"] = [None if row is None else dict(zip(
                [key for i, key in enumerate(fields) if row[0] & (1 << i)], row[1:]
            )) for row in rows]
            self.assertEqual(schema._validate_summary_reference(rest), expected)
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(coverage_report(rest), coverage)
            result = ({"problems": expected} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            response = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, response, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
        self.assertEqual(run.call_count, 2)
        self.assertIn("componentProperties", data["layoutNodes"][0])

    def test_decline_malformed_receipt_and_over_budget_use_full_reference(self):
        data = summary()
        expected = schema._validate_summary_reference(data)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            for result in (None, {"problems": [False]}):
                response = json.dumps({"schema_version": 1, "result": result}).encode()
                run.return_value = subprocess.CompletedProcess([], 0, response, b"")
                self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(run.call_count, 2)
            data["layoutNodes"][0]["id"] = "x" * (1024 * 1024)
            self.assertEqual(schema.validate_summary(data), schema._validate_summary_reference(data))
            self.assertEqual(run.call_count, 2)
