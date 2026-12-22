"""Start forwards the owner message claim and preflight records it for a named discard."""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from argparse import Namespace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load_script(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {filename}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


agent_hook = _load_script("agent_hook_owner_message_test", "agent-hook.py")
agent_preflight = _load_script("agent_preflight_owner_message_test", "agent-preflight.py")

CLAIM = {
    "session_id": "52934d2d-7e27-44d7-8d79-7522516435ad",
    "message_id": "fcc6cac9-5b99-4244-9029-95c6c18c05e3",
    "quote": "정리해줘 owner/feat/example",
}


def _start_args(**extra) -> Namespace:
    values = dict(
        project=Path("/tmp/project"), rules=ROOT, command="cleanup", request="정리해줘 owner/feat/example",
        request_classified=False, classification_evidence="", platform=[], concern=[], surface_path=[],
        read_only=False, evidence=None, worker_reservation_token="",
    )
    values.update(extra)
    return Namespace(**values)


class OwnerMessageEvidenceTests(unittest.TestCase):
    def test_start_forwards_the_claim_to_preflight(self) -> None:
        command = agent_hook._preflight_arguments(_start_args(owner_message_evidence=json.dumps(CLAIM)))
        index = command.index("--owner-message-evidence")
        self.assertEqual(json.loads(command[index + 1]), CLAIM)
        self.assertNotIn("--owner-message-evidence", agent_hook._preflight_arguments(_start_args()))

    def test_preflight_records_the_parsed_claim_in_request_intake(self) -> None:
        intake = agent_preflight.request_intake(Namespace(
            request="정리해줘 owner/feat/example", continuation_scope="", request_classified=False,
            classification_evidence="", owner_message_evidence=json.dumps(CLAIM)))
        self.assertEqual(intake["owner_message"], CLAIM)
        plain = agent_preflight.request_intake(Namespace(
            request="x", continuation_scope="", request_classified=False, classification_evidence=""))
        self.assertNotIn("owner_message", plain)

    def test_preflight_rejects_a_claim_without_provenance(self) -> None:
        with self.assertRaises(ValueError):
            agent_preflight.request_intake(Namespace(
                request="x", continuation_scope="", request_classified=False, classification_evidence="",
                owner_message_evidence=json.dumps({"quote": "정리해줘 owner/feat/example"})))

    def test_preflight_parser_accepts_the_option(self) -> None:
        self.assertIn("--owner-message-evidence", agent_preflight.build_parser(ROOT).format_help())


if __name__ == "__main__":
    unittest.main()
