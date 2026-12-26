"""Focused native-probe caller tests for finish documentation and finish context nudge."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from agent_execution_capsule import create_preflight_snapshot
from agent_finish_context import context_nudge
from agent_finish_documentation import (
    documented_required_doc_updates,
    required_doc_target_failures,
)
from agent_gate_evidence import record_gate_evidence
from support.native_probe_transport import NativeProbe, _process_environment

RUN_ID = "a" * 32
SESSION = {"runtime": "claude", "session_id": "session-1"}


class FinishDocsAndContextNativeCallersTest(unittest.TestCase):
    def test_transport_isolates_finish_docs_and_context_probes(self) -> None:
        for op in ("finish-doc-target-check", "finish-context-nudge"):
            with patch.dict("os.environ", {"HOME": "/tmp", "OPENROUTER_API_KEY": "secret"}, clear=True):
                env = _process_environment("--completion-probe", op)
            self.assertIsNotNone(env)
            self.assertNotIn("OPENROUTER_API_KEY", env or {})

    def test_required_doc_target_failures_uses_native_and_falls_back(self) -> None:
        route = {"required_docs": ["AGENTS.md"]}
        with patch.object(NativeProbe, "request", return_value={"failures": ["native doc target"]}) as probe:
            self.assertEqual(["native doc target"], required_doc_target_failures(target="AGENTS.md; README.md", route=route))
            probe.assert_called_once_with(
                "--completion-probe",
                "finish-doc-target-check",
                {"target": "AGENTS.md; README.md", "required_docs": ["AGENTS.md"]},
            )
        for malformed in (None, {}, {"failures": "bad"}, {"failures": [1]}, {"failures": [], "extra": 1}):
            with patch.object(NativeProbe, "request", return_value=malformed):
                self.assertEqual(1, len(required_doc_target_failures(target="AGENTS.md; README.md", route=route)))

    def test_documented_required_doc_updates_keep_original_file_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rules = Path(tmp).resolve()
            evidence_path = rules / "preflight.json"
            route = {"command": "docs", "gates": ["documentation"], "required_docs": ["AGENTS.md"]}
            (rules / "AGENTS.md").write_text("# AGENTS\n", encoding="utf-8")
            preflight = {
                "route": route,
                "rules": str(rules),
                "execution_snapshot": create_preflight_snapshot(rules, route, {"request": "update doc"}),
            }
            evidence_path.write_text(json.dumps(preflight), encoding="utf-8")
            record_gate_evidence(
                evidence_path=evidence_path,
                preflight=preflight,
                gate="documentation",
                fields={"decision": "updated", "target": "AGENTS.md", "reason": "test"},
            )
            with patch.object(NativeProbe, "request", side_effect=AssertionError):
                updates = documented_required_doc_updates(evidence_path=evidence_path, route=route)
            import hashlib
            content = (rules / "AGENTS.md").read_bytes()
            self.assertEqual(list(updates), ["AGENTS.md"])
            self.assertEqual(updates["AGENTS.md"]["final_sha256"], hashlib.sha256(content).hexdigest())
            self.assertEqual(updates["AGENTS.md"]["final_size_bytes"], str(len(content)))

    def test_only_latest_bound_document_receipts_authorize_updates(self) -> None:
        import agent_finish_documentation as docs
        from agent_route_state import route_fingerprint

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "preflight.json"
            path.write_text("{}")
            route = {"required_docs": ["a.md", "b.md"]}
            digest = docs.preflight_evidence_sha256(path)
            old = dict(artifact_receipt_version="1", baseline_sha256="a" * 64,
                       final_sha256="b" * 64, final_size_bytes="9")
            latest = dict(old, final_sha256="c" * 64)
            unrelated = {"gate": "tests", "fields": {"execution": "x" * (1024 * 1024)}}

            def entry(target, receipt, status="SUCCESS"):
                return {"gate": "documentation", "status": status, "fields": {
                    "target": target, "decision": "Unchanged\x1f", "reason": "private", **receipt}}

            rows = [unrelated, entry("a.md", old), entry("b.md", old),
                    entry("\x1ca.md", {}, "FAIL"), entry("b.md ", latest)]
            ledger = dict(schema_version=1, preflight_evidence=str(path), preflight_evidence_sha256=digest,
                          route_fingerprint=route_fingerprint(route), entries=rows)
            with (patch.object(docs, "read_gate_evidence_ledger", return_value=ledger),
                  patch.object(docs, "preflight_evidence_sha256", wraps=docs.preflight_evidence_sha256) as sha,
                  patch.object(NativeProbe, "request", side_effect=AssertionError) as probe):
                self.assertEqual(documented_required_doc_updates(evidence_path=path, route=route), {"b.md": latest})
                sha.assert_called_once_with(path)
                for invalid in ({"artifact_receipt_version": "2"}, {"final_sha256": "short"},
                                {"baseline_sha256": "g" * 64}, {"final_size_bytes": "-1"}):
                    rows[-1] = entry("b.md", {**latest, **invalid})
                    self.assertEqual(documented_required_doc_updates(evidence_path=path, route=route), {})
                rows[-1] = entry("b.md", latest)
                ledger["route_fingerprint"] = "stale"
                self.assertEqual(documented_required_doc_updates(evidence_path=path, route=route), {})
                ledger["route_fingerprint"] = route_fingerprint(route)
                sha.reset_mock()
                rows.append(entry("b.md", {}))
                self.assertEqual(documented_required_doc_updates(evidence_path=path, route=route), {})
                ledger["entries"] = [unrelated, entry("other.md", old)]
                self.assertEqual(documented_required_doc_updates(evidence_path=path, route=route), {})
                sha.assert_not_called()
                probe.assert_not_called()

    def test_context_nudge_uses_native_and_falls_back_on_malformed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp)
            with patch.dict("os.environ", {"CLAUDE_CONFIG_DIR": str(config)}), \
                    patch.object(NativeProbe, "request", side_effect=AssertionError):
                self.assertEqual("", context_nudge(SESSION, RUN_ID))
            transcript = config / "projects" / "proj" / "session-1.jsonl"
            transcript.parent.mkdir(parents=True)
            transcript.write_text(
                json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 250_000}}}) + "\n",
                encoding="utf-8",
            )
            with patch.dict("os.environ", {"CLAUDE_CONFIG_DIR": str(config)}):
                with patch.object(NativeProbe, "request", return_value={"nudge": "For the user: native"}) as probe:
                    self.assertEqual("For the user: native", context_nudge(SESSION, RUN_ID))
                    probe.assert_called_once_with(
                        "--completion-probe",
                        "finish-context-nudge",
                        {
                            "runtime": "claude",
                            "session_id": "session-1",
                            "run_id": RUN_ID,
                            "config_dir": str(config),
                            "threshold": 200_000,
                        },
                    )
                for malformed in (None, {}, {"nudge": 123}, {"nudge": "", "extra": 1}):
                    with patch.object(NativeProbe, "request", return_value=malformed):
                        self.assertTrue(context_nudge(SESSION, RUN_ID).startswith("For the user: "))


if __name__ == "__main__":
    unittest.main()
