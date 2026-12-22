"""Review-packet diffs over admitted snapshots, with an offline probe boundary."""
import difflib
import unittest
from unittest.mock import patch

import agent_review_packet as packet
from support.native_probe_transport import NativeProbe


class DisplayChangeTests(unittest.TestCase):
    def test_display_hunks_share_normalization_without_definition_or_contract_work(self):
        # CR-only input can cross 4096 normalized rows inside the LF admission budget.
        tail = ["same"] * 4100
        for rel, old, new, runs in [
            ("notes.txt", ["old", *tail], ["new", *tail], [["-", 4101], ["+", 4101]]),
            ("bad.py", ["a"], ["a", "def ("], [[" ", 1], ["+", 1]]),
            ("new.md", [], ["한글", "😀"], [["+", 2]]),
            ("old.md", ["한글"], [], [["-", 1]]),
        ]:
            before, after = "a/" + rel, "b/" + rel
            diff = list(difflib.unified_diff(old, new, before, after, lineterm=""))
            ops = [*diff[:3], *runs]
            valid = {"line_ops": ops}
            for reply in (valid, None, {"line_ops": ops[:-1]}, {**valid, "definitions": []},
                          {"line_ops": [*ops[:3], ["+", True]]}, {"line_ops": ["wrong", *ops[1:]]}):
                def request(_, action, payload):
                    if action == "normalize-lines":
                        return {"lines": [old, new], "change": reply}
                    return None

                with self.subTest(rel=rel, accepted=reply is valid), \
                        patch.object(NativeProbe, "available", return_value=True), \
                        patch.object(NativeProbe, "request", side_effect=request) as probe, \
                        patch.object(difflib, "unified_diff", wraps=difflib.unified_diff) as fallback:
                    result = packet._packet_change(rel, "\r".join(old), "\r".join(new))
                    self.assertEqual(result, (new, (diff, None, [], False), False))
                    self.assertEqual(probe.call_args_list[0].args[2].get("change"),
                                     {"before": before, "after": after})
                    self.assertEqual(fallback.call_count, int(reply is not valid))
                    self.assertEqual(probe.call_count, 1 if reply is valid else 2)

    def test_normalized_equality_does_not_create_a_diff(self):
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value={"lines": [["a"], ["a"]]}) as probe:
            self.assertIsNone(packet._packet_change("readme.md", "a\r\n", "a\n"))
            probe.assert_called_once()
