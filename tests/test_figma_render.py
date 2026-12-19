from __future__ import annotations

import sys
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch


TOOL_DIR = Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"
sys.path.insert(0, str(TOOL_DIR))

from figma_render import FigmaRenderer


class RenderNodeAdmissionTests(unittest.TestCase):
    def test_resolution_batch_and_legacy_results_are_equivalent(self):
        from figma_render import _resolve_assets

        unique = [(key, {"renderFallbackIds": [{"id": "4:1"}]}) for key in ("1:1", "2:1")]
        updates = [["1:1", "x.png"], ["3:1", "x.png"]]
        for reply, calls in (([{"updates": updates, "missing": [1]}], 1),
                             ([updates[0]], 2), (None, 2),
                             ([{"updates": updates, "missing": [True]}], 2),
                             ([{"updates": [["1:1", "unknown"]], "missing": [1]}], 2)):
            with patch("figma_render.extraction_rows", side_effect=[reply, None]) as probe:
                result = {}
                missing = _resolve_assets(unique, {"1:1": "png", "2:1": "svg"},
                                          {("4:1", "png"): "x.png"}, result,
                                          {"a": "1:1", "b": "2:1"},
                                          {"a": ["1:1", "3:1"], "b": ["2:1"]})
                self.assertEqual(dict(updates), result)
                self.assertEqual([1], missing)
                self.assertEqual(calls, probe.call_count)

    def test_resolution_rejects_missing_or_cross_group_paths(self):
        from figma_render import _resolve_assets

        unique = [("a", {"renderFallbackIds": [{"id": "4:1"}]}), ("b", {})]
        for updates, missing in (([], [0]), ([["a", "b.svg"], ["d", "b.svg"]], []),
                                 ([["a", "a.png"]], []),
                                 ([["a", "a.png"], ["d", "a.png"], ["c", "a.png"]], [])):
            reply = [{"updates": updates, "missing": missing}]
            with patch("figma_render.extraction_rows", side_effect=[reply, None]):
                result = {"b": "b.svg"}
                self.assertEqual([], _resolve_assets(
                    unique, {"a": "png", "b": "svg"}, {("4:1", "png"): "a.png"}, result,
                    {"k": "a", "m": "b", "n": "c"}, {"k": ["a", "d"], "m": ["b"], "n": ["c"]},
                ))
                self.assertEqual({"a": "a.png", "d": "a.png", "b": "b.svg"}, result)

    def test_candidate_admission_survives_group_fallback_without_reprobe(self):
        from figma_render import _dedupe_candidates

        candidates = [{"id": key, "dedupKey": "same"} for key in ("1:2", "3:4", "5:6", "1:2")]
        with patch("figma_render.extraction_rows", side_effect=[[True, False, True, True], None]) as probe:
            unique, representatives, members, names, formats = _dedupe_candidates(candidates)
        self.assertEqual([("1:2", candidates[0])], unique)
        self.assertEqual({"same": ["1:2", "5:6"]}, members)
        self.assertEqual({"same": "1:2"}, representatives)
        self.assertEqual({"1:2": "svg"}, formats)
        self.assertEqual({"1:2": "1:2"}, names)
        self.assertEqual(["figma-render-node-id", "figma-render-group"],
                         [call.args[0] for call in probe.call_args_list])

    def test_request_checks_all_ids_before_api(self):
        from figma_render import _render_image_ids, _valid_render_request
        from unittest.mock import Mock

        ids = ["1:2", "3:4", "I5:6"]
        api = Mock()
        with patch("figma_render.extraction_rows", return_value=[True, False, True]) as probe:
            with self.assertRaisesRegex(RuntimeError, "invalid node id"):
                _render_image_ids(api, "FILE", ids, {}, Path("."), Path("."), "svg", 1, [], "data.json")
            api.get_json.assert_not_called()
            self.assertEqual(probe.call_count, 1)
            self.assertEqual(probe.call_args.args[1], ids)
            for response in (None, [True], [True, 1, True]):
                probe.return_value = response
                self.assertTrue(_valid_render_request(ids))
                self.assertFalse(_valid_render_request(["1:2", "../bad", "3:4"]))
            probe.reset_mock()
            self.assertTrue(_valid_render_request(["1:2", "١:２"]))
            self.assertTrue(_valid_render_request([]))
            probe.assert_not_called()

    def test_prepared_ascii_admission_and_unicode_fallback(self) -> None:
        from figma_render import _valid_node_id

        with patch("figma_render.extraction_rows", return_value=[False]) as probe:
            self.assertFalse(_valid_node_id("I01:2;3:4"))
            self.assertEqual(probe.call_args.args[:2], ("figma-render-node-id", ["I01:2;3:4"]))
            probe.reset_mock()
            self.assertTrue(_valid_node_id("١:２"))
            self.assertFalse(_valid_node_id("²:２"))
            probe.assert_not_called()
            probe.return_value = [1]
            self.assertTrue(_valid_node_id("I01:2;3:4"))
            self.assertFalse(_valid_node_id("1:2\n"))


class _RenderApi:
    def __init__(self) -> None:
        self.downloads: list[tuple[str, Path, str]] = []
        self.formats_by_id: dict[str, list[str]] = {}
        self.barrier: threading.Barrier | None = None

    def get_json(self, url: str) -> dict:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        image_format = query["format"][0]
        node_ids = query["ids"][0].split(",")
        if self.barrier is not None:
            self.barrier.wait(timeout=2)
        images: dict[str, str | None] = {}
        for node_id in node_ids:
            self.formats_by_id.setdefault(node_id, []).append(image_format)
            if node_id in {"1:1", "1:2"}:
                images[node_id] = None
            else:
                images[node_id] = f"https://cdn.example/{node_id}.{image_format}"
        return {"images": images}

    def download(self, url: str, output_path: Path, expected_format: str) -> None:
        self.downloads.append((url, output_path, expected_format))
        payload = b"<svg/>" if expected_format == "svg" else b"\x89PNG\r\n\x1a\n"
        output_path.write_bytes(payload)


class FigmaRendererTests(unittest.TestCase):
    def test_cap_applies_to_ordered_representatives_with_or_without_probe(self) -> None:
        candidates = [
            {"id": "1:3", "dedupKey": "shared"},
            {"id": "1:4", "dedupKey": "shared"},
            {"id": "1:5"},
            {"id": "1:6"},
        ]
        for cap, retained in ((None, 3), (8, 3), (2, 2), (0, 0), (-1, 2)):
            for probe_available in (False, True):
                with self.subTest(cap=cap, probe_available=probe_available):
                    with tempfile.TemporaryDirectory() as temporary:
                        output, raw = self._directories(temporary)
                        api = _RenderApi()

                        def probe(operation, payload, _source):
                            if operation == "figma-render-cap":
                                self.assertEqual(payload, [3, cap])
                                if probe_available:
                                    return [retained]
                            return None

                        warnings = []
                        with patch("figma_render.extraction_rows", side_effect=probe):
                            result = FigmaRenderer(api).render_assets(
                                "file", candidates, output, raw, warnings, max_assets=cap
                            )
                        self.assertEqual(list(api.formats_by_id), ["1:3", "1:5", "1:6"][:retained])
                        self.assertEqual(set(result), set(["1:3", "1:5", "1:6"][:retained])
                                         | ({"1:4"} if retained else set()))
                        if cap is not None and cap < 3:
                            self.assertEqual(warnings, [
                                f"Asset cap reached: rendered {cap} of 3 unique assets "
                                f"(--max-assets={cap}); {3 - cap} skipped."
                            ])
                        else:
                            self.assertEqual(warnings, [])

    def _directories(self, temporary: str) -> tuple[Path, Path]:
        output = Path(temporary) / "assets"
        raw = Path(temporary) / "raw"
        output.mkdir()
        raw.mkdir()
        return output, raw

    def test_dedup_downloads_once_and_maps_every_member(self) -> None:
        api = _RenderApi()
        with tempfile.TemporaryDirectory() as temporary:
            output, raw = self._directories(temporary)
            result = FigmaRenderer(api).render_assets(
                "FILE",
                [
                    {"id": "3:1", "name": "A", "dedupKey": "vec:A"},
                    {"id": "3:2", "name": "A copy", "dedupKey": "vec:A"},
                    {"id": "3:3", "name": "B", "dedupKey": "vec:B"},
                ],
                output,
                raw,
                [],
            )

        self.assertEqual(len(api.downloads), 2)
        self.assertEqual(set(result), {"3:1", "3:2", "3:3"})
        self.assertEqual(result["3:1"], result["3:2"])
        self.assertNotEqual(result["3:1"], result["3:3"])

    def test_shared_ancestor_fallback_keeps_svg_and_png_separate(self) -> None:
        api = _RenderApi()
        warnings: list[str] = []
        with tempfile.TemporaryDirectory() as temporary:
            output, raw = self._directories(temporary)
            result = FigmaRenderer(api).render_assets(
                "FILE",
                [
                    {
                        "id": "1:1",
                        "name": "Vector leaf",
                        "renderFallbackIds": [{"id": "9:9", "name": "Shared ancestor"}],
                    },
                    {
                        "id": "1:2",
                        "name": "Photo leaf",
                        "imageRefs": ["image-ref"],
                        "renderFallbackIds": [{"id": "9:9", "name": "Shared ancestor"}],
                    },
                ],
                output,
                raw,
                warnings,
                scale=2.0,
            )

        self.assertTrue(result["1:1"].endswith(".svg"))
        self.assertTrue(result["1:2"].endswith(".png"))
        self.assertEqual(sorted(api.formats_by_id["9:9"]), ["png", "svg"])
        self.assertEqual(warnings, [])

    def test_render_batches_overlap_instead_of_running_serially(self) -> None:
        api = _RenderApi()
        api.barrier = threading.Barrier(3)
        node_ids = [f"5:{index}" for index in range(201)]
        with tempfile.TemporaryDirectory() as temporary:
            output, raw = self._directories(temporary)
            result = FigmaRenderer(api).render_nodes(
                "FILE",
                node_ids,
                {node_id: {"name": node_id} for node_id in node_ids},
                output,
                raw,
                "svg",
                1.0,
                [],
            )

        self.assertEqual(len(result), 201)
        self.assertEqual(len(api.downloads), 201)

    def test_invalid_render_node_id_is_rejected_before_path_creation(self) -> None:
        api = _RenderApi()
        with tempfile.TemporaryDirectory() as temporary:
            output, raw = self._directories(temporary)
            with self.assertRaises(RuntimeError):
                FigmaRenderer(api).render_nodes(
                    "FILE",
                    ["../../escape"],
                    {"../../escape": {"name": "unsafe"}},
                    output,
                    raw,
                    "svg",
                    1.0,
                    [],
                )
        self.assertEqual(api.downloads, [])


class PreparedRenderSelectionTests(unittest.TestCase):
    def test_response_collisions_preserve_position_and_use_last_value(self):
        from figma_render import _project_image_response

        response = {"1-2": "discarded", "3:4": "retained", "1:2": {"invalid": True}}
        for receipt in (None, [2, 1], [1, 2]):
            with self.subTest(receipt=receipt), patch(
                "figma_render.extraction_rows", return_value=receipt
            ) as probe:
                self.assertEqual(list(_project_image_response(response).items()),
                                 [("1:2", None), ("3:4", "retained")])
                self.assertEqual(probe.call_args.args[:2], ("figma-render-response", [0, 1, 0]))

    def test_final_warnings_select_only_unrendered_representatives(self):
        candidates = [
            {"id": "1:1", "name": "Missing", "dedupKey": "shared"},
            {"id": "1:2", "name": "Duplicate", "dedupKey": "shared"},
            {"id": "1:3", "name": "Rendered"},
        ]
        for receipt in (None, [0], [False]):
            with self.subTest(receipt=receipt), patch(
                "figma_native_probe.extraction_rows", return_value=receipt
            ) as probe, tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                warnings = []
                result = FigmaRenderer(_RenderApi()).render_assets(
                    "file", candidates, directory, directory, warnings
                )
                self.assertEqual(list(result), ["1:3"])
                self.assertEqual(len(warnings), 1)
                self.assertTrue(warnings[0].endswith("Missing (1:1)"))
                self.assertEqual(probe.call_args.args[:2], ("figma-render-warnings", [True, False]))

if __name__ == "__main__":
    unittest.main()
