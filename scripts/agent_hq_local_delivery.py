"""Observe already completed local HQ delivery before retirement.

Owner: landed HQ checkpoint reconciliation; allowed imports: Core publication, registry and Git readers;
forbidden imports: provider APIs, checkout deletion, Git mutation; callers/tests: agent_sub_run,
Control local land, test_agent_local_delivery; verification: real Git and bound finish fixtures.
"""
import re

from agent_pending_publication import _load, settle
from agent_registry_read import completed_evidence_binding


def observe_attempt(work, branch, attempt, read):
    """A failed HQ attempt can still own a successful Core finish before a retry."""
    core = attempt.get("coreRunId")
    finish = attempt.get("coreFinish")
    if (not isinstance(core, str) or not re.fullmatch(r"[a-f0-9]{32}", core)
            or not isinstance(finish, dict) or finish.get("verified") is not True
            or finish.get("coreRunId") != core or attempt.get("approvedEffect") != "git_write"):
        return
    evidence = work / ".moru/runs" / core / "preflight.json"
    receipt = evidence.with_name("pending-publication.json")
    if (not receipt.is_file() or receipt.resolve() != receipt or evidence.resolve() != evidence
            or attempt.get("coreEvidence") != str(evidence)):
        return
    finished = read(evidence.with_name("finish.json")) or {}
    if (finished.get("hq_run_id") != attempt["runId"] or finished.get("run_id") != core
            or finished.get("verdict") != "passed" or finished.get("project") != str(work)
            or finished.get("preflight_evidence") != str(evidence)
            or not completed_evidence_binding(work, evidence)):
        return
    record, _ = _load(evidence)
    if not record or record["schema_version"] != 2 or record.get("source_branch") != branch:
        return
    owed = {item["checkpoint"] for item in record["items"] if item["state"] == "pending"}
    for checkpoint in ("publication.commit", "publication.integrate/main"):
        if checkpoint in owed and settle(work, evidence, checkpoint):
            return
