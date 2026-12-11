"""Stop-time page scope with captured change lists, no Git or browser required."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import agy_hook_verify as hook
from support.native_probe_transport import NativeProbe


class PageScopeTests(unittest.TestCase):
    def test_scope_batch_drives_entry_override_and_request_exclusions(self):
        for changed, owned, rows, owns_shell, expected in (
            (["tools/build.js"], "src/scene/", ["other"], False, False),
            (["src/scene/a.js"], "src/scene/", ["script"], False, False),
            (["src/ui/a.js"], "src/ui/", ["script"], True, True),
            (["src/scene/MAIN.JS"], "src/scene/", ["entry"], False, True),
            (["src/scene/a.js", "index.html"], "src/scene/", ["script", "outside"], False, True),
        ):
            request = "You own: " + owned
            with (self.subTest(changed=changed),
                  patch.object(hook, "_changed_repo_paths", return_value=changed),
                  patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value={"rows": rows, "owns_shell": owns_shell}) as send,
                  patch.object(hook, "_is_page_shell_path", side_effect=AssertionError)):
                self.assertEqual(expected, hook._should_verify_interactive_page(Path("/x"), request))
                send.assert_called_once()
                self.assertEqual(send.call_args.args[:2], ("--completion-probe", "page-verify-shell-scope"))
                payload = send.call_args.args[2]
                self.assertEqual(payload["owned"], [owned])
                self.assertEqual(payload["changed"], changed)
                self.assertNotIn("request", payload)

    def test_changed_paths_outside_ownership_keep_original_order_and_duplicates(self):
        changed = ["./src/scene/a.js", "src/scenery/a.js", "tools/b.js", "src/scenery/a.js"]
        rows = ["script", "outside", "other", "outside"]
        with (patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", return_value={"rows": rows, "owns_shell": False}) as send,
              patch.object(hook, "_path_matches_owned_scope", side_effect=AssertionError)):
            self.assertEqual([changed[1], changed[3]], hook._out_of_scope_shell_paths(changed, ["src/scene/*"]))
            send.assert_called_once()

    def test_invalid_rows_never_suppress_required_verification(self):
        changed = ["tools/main.js", "src/other.ts"]
        for reply in (None, {"rows": ["other"], "owns_shell": False},
                      {"rows": ["other", "no"], "owns_shell": False},
                      {"rows": ["other", "script"], "owns_shell": 0}):
            with (self.subTest(reply=reply),
                  patch.object(hook, "_changed_repo_paths", return_value=changed),
                  patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value=reply)):
                self.assertTrue(hook._should_verify_interactive_page(
                    Path("/x"), "You own: src/scene/. do not touch index.html"))
                self.assertEqual(["src/other.ts"], hook._out_of_scope_shell_paths(changed, ["src/scene/"]))
