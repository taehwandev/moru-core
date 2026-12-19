"""Source-only checks for extraction routes pending a native build."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class FigmaExtractionRoutesTests(unittest.TestCase):
    def test_local_routes_have_callers_dispatch_and_isolated_transport(self):
        routes = {
            "figma_style_parse.py": ("figma-named-fill", "figma-named-text", "figma-named-effect"),
            "figma_render.py": ("figma-render-group", "figma-render-fallbacks", "figma-render-propagate"),
            "figma_flow_fetch.py": ("figma-flow-edges", "figma-flow-admission", "figma-flow-frontier"),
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
                    if operation in {"figma-flow-admission", "figma-flow-frontier"}:
                        self.assertIn(f'extraction_rows("{operation}",', source)

    def test_bundle_projection_uses_the_source_bound_completion_route(self):
        for path in (
            "scripts/figma-handoff/figma_native_probe.py",
            "scripts/support/native_probe_transport.py",
            "native/checkout-identity/src/completion_process.rs",
            "native/checkout-identity/src/figma_extraction_rows.rs",
        ):
            with self.subTest(path=path):
                self.assertIn('"figma-bundle-projection"', (ROOT / path).read_text())
        rust = (ROOT / "native/checkout-identity/src/figma_bundle_projection.rs").read_text()
        for kind in (
            "solid-colors", "gradients", "effects",
            "unique-nodes", "visible-nodes", "screen-rows", "interaction-destinations",
            "visible-flow-edges", "component-labels", "blueprint-asset-keys", "referenced-style-order",
        ):
            self.assertIn(f'"{kind}" =>', rust)

    def test_prepared_selection_uses_source_bound_isolated_dispatch(self):
        operations = (
            "figma-render-response", "figma-render-warnings",
            "figma-frame-eligibility", "figma-style-missing",
        )
        for path in (
            "scripts/figma-handoff/figma_native_probe.py",
            "scripts/support/native_probe_transport.py",
            "native/checkout-identity/src/completion_process.rs",
            "native/checkout-identity/src/figma_extraction_rows.rs",
        ):
            for operation in operations:
                with self.subTest(path=path, operation=operation):
                    self.assertIn(f'"{operation}"', (ROOT / path).read_text())
