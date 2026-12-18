"""Offline draft contract check: uv run --no-project --with jsonschema==4.25.1 tests/agent_protocol_schema_check.py."""
import copy
import json
from pathlib import Path
import unittest

from jsonschema import Draft202012Validator, ValidationError
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[1] / "schemas"
FOLDER = ROOT / "agent-protocol"
SCHEMA = json.loads((FOLDER / "protocol.schema.json").read_text())
RESULT = json.loads((ROOT / "hq-contract/ticket-result.schema.json").read_text())
REGISTRY = Registry().with_resource(
    "https://getmoru.com/schemas/hq-contract/ticket-result.schema.json",
    Resource.from_contents(RESULT),
)
VALIDATOR = Draft202012Validator(SCHEMA, registry=REGISTRY)
MESSAGES = json.loads((FOLDER / "fixtures/messages.json").read_text())
MADANG = json.loads((FOLDER / "fixtures/madang-responses.json").read_text())


class Protocol(unittest.TestCase):
    def test_examples(self):
        Draft202012Validator.check_schema(SCHEMA)
        Draft202012Validator.check_schema(RESULT)
        for message in MESSAGES:
            with self.subTest(kind=message["event_type"]):
                VALIDATOR.validate(message)

    def test_negative_controls(self):
        cases = [
            (0, "connections", ["unknown"]),
            (1, "status", "approval_pending"),
            (1, "recipient_ids", []),
            (2, "created_at", -1),
            (3, "effect", "admin"),
            (3, "expires_at", "tomorrow"),
            (4, "result", {"summary": "Done", "evidence": {"verdict": "unknown"}}),
        ]
        for index, key, value in cases:
            with self.subTest(key=key, value=value):
                message = copy.deepcopy(MESSAGES[index])
                message["payload"][key] = value
                with self.assertRaises(ValidationError):
                    VALIDATOR.validate(message)
        for key in SCHEMA["required"]:
            message = copy.deepcopy(MESSAGES[0])
            del message[key]
            with self.assertRaises(ValidationError):
                VALIDATOR.validate(message)

    def test_madang_projection(self):
        profile = MADANG["profiles"]["agents"][0]
        participant = copy.deepcopy(MESSAGES[0])
        participant["payload"] = profile
        with self.assertRaises(ValidationError):
            VALIDATOR.validate(participant)
        participant["payload"] = dict(profile, connections=["api"])
        VALIDATOR.validate(participant)
        issue = MADANG["issues"]["issues"][0]
        ticket = copy.deepcopy(MESSAGES[1])
        ticket["payload"] = issue
        with self.assertRaises(ValidationError):
            VALIDATOR.validate(ticket)
        ticket["payload"] = {
            "id": f"yard:{issue['id']}", "project": issue["project"],
            "requester_id": issue["from"], "recipient_ids": issue["to"],
            "title": issue["title"], "body": "Check examples", "status": issue["status"],
        }
        # A list summary omits body; a real adapter must fetch the detail.
        VALIDATOR.validate(ticket)


if __name__ == "__main__":
    unittest.main()
