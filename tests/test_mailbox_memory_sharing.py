"""Regression tests for 4-runtime Moru Mailbox sharing and Shared Project Memory bridge."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import agent_mailbox_hook
import agent_shared_memory_bridge
from agent_mailbox_store import MailboxStore


class MailboxAndMemorySharingTests(unittest.TestCase):
    def test_mailbox_hook_supports_all_four_runtimes(self) -> None:
        self.assertEqual(
            set(agent_mailbox_hook._RUNTIMES),
            {"claude", "codex", "antigravity", "grok"},
        )

    def test_shared_memory_promotes_dedupes_and_recalls_across_workspace_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo_a = root / "moru-core"
            repo_b = root / "Moru"
            repo_a.mkdir()
            repo_b.mkdir()
            projects_json = root / "projects.json"
            projects_json.write_text(
                json.dumps({
                    "workspace_groups": {
                        "moru": {
                            "name": "Moru",
                            "members": [
                                {"role": "core", "path": str(repo_a)},
                                {"role": "app", "path": str(repo_b)},
                            ],
                        }
                    }
                }),
                encoding="utf-8",
            )
            mem_dir = root / "project-memory"
            env = {
                "MORU_PROJECTS_JSON": str(projects_json),
                "MORU_SHARED_MEMORY_DIR": str(mem_dir),
            }
            with mock.patch.dict(os.environ, env):
                # Promote from repo_a (moru-core)
                r1 = agent_shared_memory_bridge.promote_doc_takeaway(
                    repo_a, "적용 기준: 공식 Moru.app은 app.thdev.moru 번들 ID를 유지한다.", run_id="run-1"
                )
                self.assertIsNotNone(r1)
                # Duplicate takeaway updates in place without duplicating
                r2 = agent_shared_memory_bridge.promote_doc_takeaway(
                    repo_a, "적용 기준: 공식 Moru.app은 app.thdev.moru 번들 ID를 유지한다.", run_id="run-2"
                )
                assert r1 is not None and r2 is not None
                self.assertEqual(r1["id"], r2["id"])

                # Recall from sibling repo_b (Moru) sees the shared group memory!
                recalled = agent_shared_memory_bridge.recall_compact_memory(repo_b, limit=3)
                self.assertEqual(len(recalled), 1)
                self.assertIn("[moru-core]", recalled[0])
                self.assertIn("app.thdev.moru", recalled[0])

    def test_real_list_of_dicts_workspace_groups_with_root_field_resolves_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo_a = root / "moru-core"
            repo_b = root / "Moru"
            repo_a.mkdir()
            repo_b.mkdir()
            projects_json = root / "projects.json"
            projects_json.write_text(
                json.dumps({
                    "workspace_groups": [
                        {
                            "id": "moru",
                            "name": "moru",
                            "members": [
                                {"role": "core", "root": str(repo_a)},
                                {"role": "desktop", "root": str(repo_b)},
                            ],
                        }
                    ]
                }),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"MORU_PROJECTS_JSON": str(projects_json)}):
                bucket, siblings = agent_shared_memory_bridge.resolve_group_and_siblings(repo_a)
                self.assertEqual(bucket, "group-moru")
                self.assertEqual(siblings, [repo_b.resolve()])

    def test_deliver_mailbox_text_delivers_to_antigravity_and_grok_including_group_siblings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo_a = root / "moru-core"
            repo_b = root / "Moru"
            repo_a.mkdir()
            repo_b.mkdir()
            subprocess.run(["git", "init", "-q", str(repo_a)], check=True)
            subprocess.run(["git", "init", "-q", str(repo_b)], check=True)
            projects_json = root / "projects.json"
            projects_json.write_text(
                json.dumps({
                    "workspace_groups": {
                        "moru": {
                            "name": "Moru",
                            "members": [
                                {"role": "core", "path": str(repo_a)},
                                {"role": "app", "path": str(repo_b)},
                            ],
                        }
                    }
                }),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"MORU_PROJECTS_JSON": str(projects_json), "MORU_GLOBAL_STATE_DIR": str(root / "state")}):
                # Send a mailbox message in repo_a (moru-core) addressed to antigravity
                ev = repo_a / ".moru" / "runs" / ("a" * 32) / "preflight.json"
                ev.parent.mkdir(parents=True, exist_ok=True)
                ev.write_text(json.dumps({"project": str(repo_a)}), encoding="utf-8")
                store = MailboxStore(repo_a, evidence_path=ev)
                store.enqueue(
                    sender="claude",
                    recipient="antigravity",
                    body="Moru Core API updated; verify macOS app next.",
                    kind="task",
                    ttl_seconds=600,
                )
                # Antigravity working in sibling repo_b (Moru) receives it automatically!
                delivered = agent_mailbox_hook.deliver_mailbox_text(repo_b, "antigravity", "agy-sess-1")
                self.assertIn("Moru Core API updated", delivered)
                # Second call with no new messages returns "" (0 tokens)
                self.assertEqual(agent_mailbox_hook.deliver_mailbox_text(repo_b, "antigravity", "agy-sess-1"), "")


if __name__ == "__main__":
    unittest.main()
