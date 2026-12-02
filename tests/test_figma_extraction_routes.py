"""Source-only checks for extraction routes pending a native build."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class FigmaExtractionRoutesTests(unittest.TestCase):
    def test_local_routes_have_callers_dispatch_and_isolated_transport(self):
        routes = {
            "figma_style_parse.py": ("figma-named-fill", "figma-named-text", "figma-named-effect"),
            "figma_render.py": ("figma-render-group", "figma-render-fallbacks", "figma-render-propagate"),
            "figma_flow_fetch.py": ("figma-flow-edges",),
        }
        shared = (
            "scripts/figma-handoff/figma_native_probe.py",
            "scripts/support/native_probe_transport.py",
            "native/checkout-identity/src/completion_process.rs",
            "native/checkout-identity/src/figma_extraction_rows.rs",
        )
        for caller, operations in routes.items():
            for operation in operations:
                with self.subTest(operation=operation):
                    for path in shared[:3]:
                        self.assertIn(f'"{operation}"', (ROOT / path).read_text())
                    self.assertIn(f'"{operation}" =>', (ROOT / shared[3]).read_text())
                    source = (ROOT / "scripts/figma-handoff" / caller).read_text()
                    self.assertIn("extraction_rows(", source)
