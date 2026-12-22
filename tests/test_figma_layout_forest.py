"""Offline layout traversal transport and rollback on deep and wide frames."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))

import figma_layout_analysis as layout
from figma_asset_analysis import _ancestry_payload
from figma_component_analysis import _blueprint_documents
from figma_native_probe import _summary_text
from figma_summary import _layout_sources
from figma_visibility_analysis import _build_inventory_reference


def nested(depth):
    leaf = {"id": "1-2", "name": "Label", "itemSpacing": 0.002, "characters": "private"}
    node = leaf
    for index in range(depth):
        node = {"id": f"9:{index}", "children": [None, node]}
    return [node, {"id": "3:1", "visible": False, "children": [leaf]}], leaf


class LayoutForestTests(unittest.TestCase):
    def test_shared_property_tables_keep_typed_values_with_independent_paints(self):
        props = [{"Size": {"value": size}, "Label": {"value": "button"}, "On": {"value": False},
                  "empty": {}, "bad": 1} for size in (1, 1.0)]
        docs = [dict(id=f"2:{i}", type="INSTANCE", componentId="3-4", componentProperties=props[i % 2],
                     fills=[{"type": "IMAGE", "imageRef": str(i % 3)}]) for i in range(1400)]
        docs.insert(0, None)
        docs.append({"id": "2-1", "visible": False})
        self.assertIsNone(_summary_text(docs))
        rows = layout._summarize_layout_nodes_reference(docs)
        self.assertFalse(rows[1]["effectiveVisible"])
        self.assertEqual(list(rows[1]["componentProperties"]), ["Size", "Label", "On", "empty"])
        paths = [[i + 1] for i in range(len(rows))]
        inventory = _build_inventory_reference(rows)

        def reply(command, **kwargs):
            packet = json.loads(json.loads(kwargs["input"])["text"])
            combined = "documents" in packet
            if combined:
                packet = packet["documents"]
            restored = self.unpack(packet["propertyForest"])
            for key, count in (("property", 3), ("paint", 4)):
                definitions = packet[key + "Rows"]
                self.assertEqual(len(definitions), count)
                order = iter(packet[key + "Order"])
                for node in restored:
                    if node is not None:
                        template = definitions[next(order)]
                        self.assertFalse(node.keys() & template.keys())
                        node.update(template)
                self.assertEqual(list(order), [])
            self.assertEqual(json.dumps(restored, sort_keys=True), json.dumps(docs, sort_keys=True))
            actual = layout._summarize_layout_nodes_reference(restored)
            self.assertEqual(json.dumps(actual), json.dumps(rows))
            result = {"layout_nodes_json": json.dumps(actual)}
            if combined:
                result.update(inventory_json=json.dumps(inventory), source_paths_json=json.dumps(paths),
                              metrics_json="{}")
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(layout.LayoutAnalysis.layout_snapshot(docs), (rows, inventory, paths, {}))
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_nodes(docs), rows)
            self.assertEqual(run.call_count, 2)
        self.assertIs(docs[1]["componentProperties"], props[0])

    def test_property_only_packet_decline_and_byte_limit_keep_original_values(self):
        props = {"Size": {"value": "L", "type": "VARIANT"}, "Label": {"type": "TEXT", "value": "button"},
                 "On": {"value": True, "type": "BOOLEAN"}}
        docs = [dict(id=str(i), type="INSTANCE", componentId="1:2", componentProperties=props) for i in range(1400)]
        expected = layout._summarize_layout_nodes_reference(docs)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, b"", b"")
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_nodes(docs), expected)
            packet = json.loads(json.loads(run.call_args.kwargs["input"])["text"])
            self.assertEqual(set(packet), {"propertyRows", "propertyOrder", "propertyForest"})
            self.assertEqual(packet["propertyRows"], [{"componentProperties": props}])
            self.assertEqual(packet["propertyOrder"], [0] * len(docs))
            props["Label"]["value"] = "x" * 1024
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_nodes(docs),
                             layout._summarize_layout_nodes_reference(docs))
            run.assert_called_once()

    def test_repeated_paints_share_one_snapshot_without_shifting_overlaps(self):
        color = {"r": 1, "g": 0.125, "b": 0}
        children = [dict(id=f"2-{i}", itemSpacing=i % 3, backgroundColor=color,
                         fills=[dict(type="SOLID", color=color, opacity=1 if i % 2 else 1.0)],
                         strokes=[dict(type="IMAGE", imageRef="icon", visible=False)])
                    for i in range(1200)]
        docs = [{"id": "1:1", "children": [None, *children]},
                {"id": "1:2", "visible": False, "children": [children[-1]]}]
        self.assertIsNone(_summary_text(docs))
        rows = layout._summarize_layout_nodes_reference(docs)
        self.assertFalse(rows[-2]["effectiveVisible"])
        self.assertIn("fills", rows[1]["renderedPaints"])
        paths = [[0], *([0, i + 1] for i in range(len(children))), [1]]
        inventory = _build_inventory_reference(rows)
        metrics = layout._summarize_layout_metrics_reference(children[:-1])

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-layout-nodes")
            packet = json.loads(json.loads(kwargs["input"])["text"])["documents"]
            definitions = packet["paintRows"]
            self.assertEqual(len(definitions), 3)
            order = iter(packet["paintOrder"])
            roots = self.unpack(packet["paintForest"])

            def restore(node):
                if node is not None:
                    stack = definitions[next(order)]
                    self.assertFalse(node.keys() & stack.keys())
                    node.update(stack)
                    for child in node.get("children", []):
                        restore(child)

            for root in roots:
                restore(root)
            self.assertIsNone(next(order, None))
            self.assertEqual(json.dumps(roots, sort_keys=True), json.dumps(docs, sort_keys=True))
            self.assertEqual(layout._summarize_layout_nodes_reference(roots), rows)
            result = dict(layout_nodes_json=json.dumps(rows), inventory_json=json.dumps(inventory),
                          source_paths_json=json.dumps(paths), metrics_json=json.dumps(metrics))
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(layout.LayoutAnalysis.layout_snapshot(docs), (rows, inventory, paths, metrics))
        run.assert_called_once()
        self.assertIs(children[-1]["backgroundColor"], color)

    def test_shared_paint_decline_and_expanded_byte_bound_preserve_reference(self):
        paint = dict(type="IMAGE", imageRef="icon", imageTransform=[[1, 0, 0], [0, 1, 0]])
        docs = [dict(id=str(i), fills=[paint]) for i in range(1800)]
        expected = layout._summarize_layout_nodes_reference(docs)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, b'{"schema_version":1,"result":{}}', b"")
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_nodes(docs), expected)
            run.assert_called_once()
            paint["imageRef"] = "x" * 1024
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_nodes(docs),
                             layout._summarize_layout_nodes_reference(docs))
            run.assert_called_once()
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            self.assertIs(layout._layout_documents(docs), docs)

    def unpack(self, forest):
        shapes = forest["shapes"]
        records = iter(forest["preorder"])

        def read():
            count, shape, *cells = next(records)
            if shape is None:
                self.assertEqual((count, cells), (0, []))
                return None
            self.assertEqual(len(cells), len(shapes[shape]))
            node = {}
            for field, cell in zip(shapes[shape], cells):
                if isinstance(field, list):
                    self.assertEqual(len(field) - 1, len(cell))
                    node[field[0]] = dict(zip(field[1:], cell))
                else:
                    node[field] = cell
            if count:
                node["children"] = [read() for _ in range(count)]
            return node

        decoded = [read() for _ in range(forest["roots"])]
        self.assertIsNone(next(records, None))
        return decoded

    def test_nested_geometry_keeps_order_values_and_source_slots_in_one_request(self):
        children = [dict(id=f"1-{i}", type="FRAME", itemSpacing=0.002,
                         absoluteBoundingBox=dict(y=-0.0, x=i, width=20.125, height=8),
                         absoluteRenderBounds=dict(x=i, width=19.65, height=6, y=0),
                         constraints=dict(horizontal="LEFT", vertical="TOP")) for i in range(1340)]
        children[0]["absoluteBoundingBox"] = {"width": None, "extra": 3}
        children[1]["absoluteRenderBounds"] = None
        docs = [{"id": "9:1", "children": [None, *children]}, {"id": "9:2", "visible": False,
                                                            "children": [children[-1]]}]
        self.assertIsNone(_summary_text(docs))
        rows = layout._summarize_layout_nodes_reference(docs)
        paths = [[0], *([0, i + 1] for i in range(len(children))), [1]]
        inventory = _build_inventory_reference(rows)
        metrics = layout._summarize_layout_metrics_reference(children[:-1])

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-layout-nodes")
            packet = json.loads(json.loads(kwargs["input"])["text"])
            recovered = self.unpack(packet["documents"])
            self.assertEqual(json.dumps(recovered), json.dumps(docs))
            self.assertEqual(layout._summarize_layout_nodes_reference(recovered), rows)
            result = dict(layout_nodes_json=json.dumps(rows), inventory_json=json.dumps(inventory),
                          source_paths_json=json.dumps(paths), metrics_json=json.dumps(metrics))
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            snapshot = layout.LayoutAnalysis.layout_snapshot(docs)
        run.assert_called_once()
        self.assertEqual(snapshot, (rows, inventory, paths, metrics))
        self.assertIs(docs[1]["children"][0], children[-1])

    def test_geometry_declines_bad_reply_and_oversized_nested_values(self):
        docs = [dict(id=str(i), size={"x": i, "y": 0}, individualStrokeWeights=dict(top=2, bottom=1))
                for i in range(2300)]
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, b'{"schema_version":1,"result":{"layout_nodes_json":"[1]"}}', b"")
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_nodes(docs),
                             layout._summarize_layout_nodes_reference(docs))
            run.assert_called_once()
            docs[0]["size"]["x"] = "x" * (1024 * 1024)
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_nodes(docs),
                             layout._summarize_layout_nodes_reference(docs))
            run.assert_called_once()

    def test_wide_snapshot_preserves_null_slots_overlap_metrics_and_source_identity(self):
        children = [dict(id=f"2-{i}", name="cell", type="INSTANCE", componentId="3-2", visible=True,
                         itemSpacing=i % 4, layoutMode="VERTICAL", rotation=0) for i in range(2000)]
        docs = [{"id": "1:1", "children": [None, *children]},
                {"id": "1:2", "visible": False, "children": [children[-1]]}]
        self.assertIsNone(_summary_text(docs))
        rows = layout._summarize_layout_nodes_reference(docs)
        paths = [[0], *([0, i + 1] for i in range(len(children))), [1]]
        inventory = _build_inventory_reference(rows)
        metrics = layout._summarize_layout_metrics_reference(children[:-1])
        self.assertEqual(rows[-2]["visibilityReasons"], ["ancestor:1:2.visible=false"])

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-layout-nodes")
            packet = json.loads(json.loads(kwargs["input"])["text"])
            forest = packet["documents"]
            self.assertEqual(len(forest["shapes"]), 3)
            decoded = self.unpack(forest)
            self.assertEqual(decoded, docs)
            self.assertEqual(layout._summarize_layout_nodes_reference(decoded), rows)
            result = dict(layout_nodes_json=json.dumps(rows), inventory_json=json.dumps(inventory),
                          source_paths_json=json.dumps(paths), metrics_json=json.dumps(metrics))
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            result = layout.LayoutAnalysis.layout_snapshot(docs)
        run.assert_called_once()
        self.assertEqual(result, (rows, inventory, paths, metrics))
        selected, _ = _layout_sources(docs, paths, rows, set(inventory["renderedNodeIds"]))
        self.assertIs(selected[-1], children[-2])
        self.assertIs(docs[1]["children"][0], children[-1])

    def test_shared_forests_keep_blueprint_and_ancestry_fields_separate(self):
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}):
            for project, count in ((_blueprint_documents, 3700), (_ancestry_payload, 4700)):
                children = [dict(id=f"2:{i}", name="node", componentId="1:2", type="INSTANCE")
                            for i in range(count)]
                root = {"id": "1:1", "children": children}
                packet = json.loads(_summary_text(project({"screen": root})))
                if project is _ancestry_payload:
                    keys, forest = packet["document_forest"]
                    self.assertEqual(keys, ["screen"])
                    expected = [dict(id=n["id"], name="node", componentId="1:2") for n in children]
                else:
                    forest = packet["forest"]
                    expected = children
                self.assertEqual(self.unpack(forest), [{"id": "1:1", "children": expected}])
                self.assertIn("type", children[0])

    def test_wide_packet_still_over_budget_uses_original_documents(self):
        docs = [dict(id=str(i), name="item", type="TEXT", visible=True, opacity=1,
                     itemSpacing=2, layoutMode="VERTICAL", rotation=0) for i in range(3000)]
        expected = layout._summarize_layout_nodes_reference(docs)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            self.assertIsNone(_summary_text(layout._layout_documents(docs)))
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_nodes(docs), expected)
            run.assert_not_called()

    def test_deep_snapshot_crosses_transport_once_without_losing_overlap_or_paths(self):
        docs, leaf = nested(40)
        rows = layout._summarize_layout_nodes_reference(docs)
        paths = [[0] + [1] * i for i in range(41)] + [[1]]
        inventory = _build_inventory_reference(rows)
        self.assertIsNone(_summary_text(docs))
        self.assertEqual(rows[-2]["visibilityReasons"], ["ancestor:3:1.visible=false"])
        receipt = dict(layout_nodes_json=json.dumps(rows), inventory_json=json.dumps(inventory),
                       source_paths_json=json.dumps(paths), metrics_json="{}")

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-layout-nodes")
            text = json.loads(kwargs["input"])["text"]
            self.assertNotIn("private", text)
            packet = json.loads(text)
            self.assertTrue(packet["sourcePaths"] and packet["includeMetrics"])
            forest = packet["documents"]
            self.assertEqual(forest["roots"], 2)
            records = iter(forest["preorder"])

            def read():
                count, row = next(records)
                if count:
                    row["children"] = [read() for _ in range(count)]
                return row

            decoded = [read() for _ in range(2)]
            self.assertIsNone(next(records, None))
            self.assertEqual(layout._summarize_layout_nodes_reference(decoded), rows)
            body = json.dumps({"schema_version": 1, "result": receipt}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            result = layout.LayoutAnalysis.layout_snapshot(docs)
        run.assert_called_once()
        self.assertEqual(result, (rows, inventory, paths, {}))
        selected, names = _layout_sources(docs, paths, rows, set(inventory["renderedNodeIds"]))
        self.assertEqual(names["1:2"], "Label")
        self.assertNotIn(leaf, selected)
        self.assertIs(docs[1]["children"][0], leaf)

    def test_standalone_decline_and_malformed_reply_restore_python(self):
        docs, _ = nested(32)
        expected = layout._summarize_layout_nodes_reference(docs)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}):
            for receipt in (None, {"layout_nodes_json": "{"}, {"layout_nodes_json": "[null]"}):
                with patch.object(layout, "_probe", return_value=receipt) as probe:
                    self.assertEqual(layout.LayoutAnalysis.summarize_layout_nodes(docs), expected)
                    self.assertEqual(probe.call_args.args[1]["roots"], 2)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            self.assertIs(layout._layout_documents(docs), docs)
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_nodes(docs), expected)

    def test_depth_and_invalid_children_do_not_truncate(self):
        docs, leaf = nested(128)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}):
            self.assertIsNotNone(_summary_text(layout._layout_documents(docs)))
            leaf["children"] = [{}]
            self.assertIs(layout._layout_documents(docs), docs)
            leaf["children"] = 1
            self.assertIs(layout._layout_documents(docs), docs)
            with self.assertRaises(TypeError):
                layout.LayoutAnalysis.summarize_layout_nodes(docs)
