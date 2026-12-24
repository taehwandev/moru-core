from __future__ import annotations

import struct
import io
from unittest.mock import patch
import sys
import tempfile
import unittest
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"
sys.path.insert(0, str(TOOL_DIR))

from live_smoke import _frame_scale_failures, _layout_coverage_failures
import live_smoke


def _write_png_header(path: Path, width: int, height: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8 + struct.pack(">II", width, height))


class FigmaLiveSmokePolicyTests(unittest.TestCase):
    def test_frame_discovery_sample_and_legacy_fallback(self):
        verdict = dict(problems=[], coverage_failures=[], report="ok")
        old = dict(frames=["frames/a.png"], failures=[], svg_count=0, png_count=0)
        missing = "no vector SVG assets exported (asset split broken?)"
        with (tempfile.TemporaryDirectory() as root,
              patch.object(live_smoke, "_native_verdict", return_value=verdict),
              patch.object(live_smoke, "_probe") as probe,
              patch.object(live_smoke, "_png_size", return_value=(20, 30)) as read):
            for quick in (False, True):
                expected = [] if quick else [missing]
                probe.return_value = dict(old, sample="(20, 30)", failures=expected)
                output = io.StringIO()
                self.assertEqual(expected, live_smoke._inspect_bundle({}, Path(root), quick, 1, stream=output))
                self.assertIs(probe.call_args.args[1]["quick"], quick)
                self.assertIn("(20, 30)", output.getvalue())
                read.assert_not_called()
            for quick, count, errors in ((False, 0, []), (False, 0, [missing, missing]),
                                         (True, 0, [missing]), (False, 1, [missing])):
                probe.return_value = dict(old, sample="(20, 30)", svg_count=count, failures=errors)
                self.assertIsNone(live_smoke._discovered_frames({}, Path(root), 1, quick))
            probe.return_value = old
            self.assertEqual([missing], live_smoke._inspect_bundle({}, Path(root), False, 1, stream=io.StringIO()))
            read.assert_called_once()
            probe.return_value = dict(old, sample="bad\noutput")
            with patch.object(live_smoke, "_frame_failures_reference", return_value=[]) as fallback:
                live_smoke._inspect_bundle({}, Path(root), True, 1, stream=io.StringIO())
                fallback.assert_called_once()

    def test_frame_scale_accepts_one_pixel_tolerance_and_rejects_real_mismatch(self) -> None:
        summary = {
            "screens": [
                {"id": "1:1", "width": 100, "height": 200, "imagePath": "frames/screen.png"}
            ]
        }
        with tempfile.TemporaryDirectory() as temporary:
            bundle = Path(temporary)
            image = bundle / "frames" / "screen.png"
            _write_png_header(image, 201, 399)
            self.assertEqual(_frame_scale_failures(summary, bundle, 2), [])

            _write_png_header(image, 150, 400)
            failures = _frame_scale_failures(summary, bundle, 2)

        self.assertEqual(len(failures), 1)
        self.assertIn("frame scale mismatch", failures[0])

    def test_declined_frame_probe_keeps_large_ids_and_rounding_order(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, patch.object(live_smoke, "_probe", return_value=None):
            root = Path(temporary)
            frame = root / "frames/a.png"
            _write_png_header(frame, 10, 11)
            summary = {"screens": [
                {"id": 2**64 + 1, "imagePath": "frames/a.png", "width": 3.4999999999999996, "height": 2.5},
                {"id": -2**63 - 1, "imagePath": "frames/a.png", "height": 1},
            ]}
            self.assertEqual(live_smoke._frame_failures(summary, root, [frame], 1.0), [
                "frame scale mismatch for 18446744073709551617: actual=(10, 11) expected=(3, 2)",
                "screen dimensions unavailable for scale check: -9223372036854775809",
            ])

    def test_nonempty_handoff_requires_layout_coverage(self) -> None:
        self.assertEqual(
            _layout_coverage_failures({"screens": 1, "layoutNodes": {"total": 0}}),
            ["layout coverage is empty for a non-empty handoff"],
        )
        self.assertEqual(
            _layout_coverage_failures({"screens": 1, "layoutNodes": {"total": 1}}),
            [],
        )


if __name__ == "__main__":
    unittest.main()
