"""Owner: ordinary checkout delivery state; allowed imports: Core evidence and local retirement.
Forbidden imports: HQ execution, commit, merge or push. Callers/tests: finish, Control,
test_agent_checkout_closeout. Verification: linked Git checkouts and refusal controls.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import subprocess
from pathlib import Path

from agent_checkout_judgment import _read_git
from agent_execution_capsule_state import atomic_write_json

_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, subprocess.SubprocessError)


def record_checkout(project: Path, evidence: Path) -> str:
    """Verification can finish before Git delivery. Never infer approval from a dirty tree."""
    if not (project / ".git").is_file():
        return ""
    from agent_pending_publication import admitted_effect

    preflight = json.loads(evidence.read_text())
    effect = admitted_effect(preflight)
    if (effect not in ("local_write", "git_write") or preflight.get("hq_run_id")
            or project.name.startswith("hq-")):
        return ""
    branch = _read_git(project, "symbolic-ref", "--quiet", "--short", "HEAD")
    if not branch:
        return ""
    dirty = _read_git(project, "status", "--porcelain", "--ignore-submodules=none")
    reason = ("status unavailable" if dirty is None else "uncommitted changes" if dirty
              else "integration and checkout removal not yet verified")
    state = "retained" if effect == "local_write" else "pending"
    if state == "retained":
        reason += "; no Git authority"
    atomic_write_json(evidence.with_name("checkout-closeout.json"), {
        "branch": branch, "run": evidence.parent.name, "state": state, "reason": reason,
    })
    return (f"Checkout {state} ({branch} at {project}): {reason}. Verification alone does not complete delivery. "
            "Complete only authorized actions. Verify removal or report the retained path and reason. "
            "Lock the worktree before integration for an explicit keep request.")


def preservation(project, evidence, branch):
    """A changed checkout is not the old run's retirement target."""
    path = evidence.with_name("checkout-closeout.json")
    try:
        task = _read(path)
        if task["branch"] != branch or _read_git(project, "symbolic-ref", "--short", "HEAD") != branch:
            return True
        if task.get("state") == "retained" and str(task.get("reason", "")).strip():
            return True
        tip = _read_git(project, "rev-parse", "HEAD")
        if not tip or task.get("tip", tip) != tip:
            return True
        dirty = _read_git(project, "status", "--porcelain", "--ignore-submodules=none")
        reason = "new local changes or unavailable status" if dirty != "" else "integrated, awaiting retirement"
        updated = dict(task, tip=tip, reason=reason)
        if task != updated:
            atomic_write_json(path, updated)
        return dirty != ""
    except _ERRORS:
        return False


def _read(path):
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 4_194_304:
        raise ValueError("unsafe receipt")
    return json.loads(path.read_text())


def _proof(work, evidence, branch, tip, target):
    from agent_local_delivery import LocalDeliveryProof
    from agent_pending_publication import _git, _load, admitted_effect, declared_deferrable, outstanding
    from agent_publication_admission import PublicationAdmission

    path = evidence.with_name("checkout-closeout.json")
    if not path.exists():
        return "no ordinary closeout receipt"
    task = _read(path)
    if (task.get("branch") != branch or task.get("run") != evidence.parent.name
            or task.get("state") != "pending" or task.get("tip", tip) != tip):
        return "retained or mismatched checkout"
    preflight = _read(evidence)
    if admitted_effect(preflight) != "git_write" or preflight.get("hq_run_id"):
        return "not an ordinary Git delivery"
    record, problem = _load(evidence)
    if outstanding(work, evidence, declared_deferrable(work, evidence)):
        return "delivery still pending"
    receipt = _read(evidence.with_name("publication.json"))
    refusal = PublicationAdmission.refusal(work, evidence, "git_write")
    if receipt.get("effect") != "git_write" or refusal:
        return "reviewed checkout no longer verified: " + (refusal or "effect")
    # A direct local fast-forward has no deferred checkpoint. Require Stop's
    # exact integrated tip and recheck the full reviewed tree and its parent.
    if problem == "missing" and task.get("tip") == tip:
        source = receipt.get("local_checkout", {})
        parent = _read_git(work, "rev-list", "--parents", "-1", "HEAD")
        if (source.get("branch") == branch and parent == f"{tip} {source.get('base')}"
                and receipt.get("project_content") == PublicationAdmission._capture(work)):
            return ""
        return "direct integration changed"
    wanted = f"publication.integrate/{target}"
    if not record or record.get("source_branch") != branch or record.get("schema_version") != 2:
        return "no verified local integration request"
    names = {item["checkpoint"] for item in record["items"]}
    if wanted not in names or names - {wanted, "publication.commit"}:
        return "not a local-only integration"
    if any(item["state"] != "observed" for item in record["items"]):
        return "delivery still pending"
    proof, error = LocalDeliveryProof.observe(work, record, wanted, _git)
    if error or proof != f"target {target} contains reviewed commit {tip}":
        return "tip does not match verified delivery"
    return ""


def inspect_ordinary(root, work):
    from agent_linked_checkout import registered_task
    from agent_retire_delivery import retire

    row = {"path": str(work)}
    try:
        runs = _read(work / ".moru/run-registry.json")["runs"]
        if not runs or any(run.get("hq_run_id") for run in runs):
            return None
        if any(run["state"] not in ("completed", "cancelled") for run in runs):
            return dict(row, kept="active or unresolved run")
        latest = max(runs, key=lambda run: run["updated_at"])
        run_id = latest["run_id"]
        if latest["state"] != "completed" or not re.fullmatch("[a-f0-9]{32}", run_id):
            return dict(row, kept="no settled delivery")
        evidence = work / ".moru/runs" / run_id / "preflight.json"
        finish = _read(evidence.with_name("finish.json"))
        if finish.get("hq_run_id"):
            return None
        if (finish.get("run_id") != run_id or finish.get("project") != str(work)
                or finish.get("failures") or finish.get("missed_gates")
                or finish.get("verdict") != "passed" or _read(evidence).get("project") != str(work)):
            return dict(row, kept="unverified finish")
        branch, tip = registered_task(root, work)
        row.update(branch=branch, tip=tip, runId=run_id)
        if _read_git(work, "status", "--porcelain", "--ignore-submodules=none") != "":
            return dict(row, kept="uncommitted changes or unavailable status")
        target = _read_git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
        if not target or _read_git(root, "merge-base", "--is-ancestor", tip, "HEAD") is None:
            return dict(row, kept="not integrated")
        if reason := _proof(work, evidence, branch, tip, target):
            return dict(row, kept=reason)
        # The standard helper rechecks registration, usage, PRs, ignored files and exact tip.
        with contextlib.redirect_stdout(io.StringIO()):
            retire(root, work, branch, tip, local_only=True)
        return dict(row, worktreeRemoved=True)
    except _ERRORS as error:
        return dict(row, kept="verification or retirement refused: " + type(error).__name__)


def sweep(root):
    from agent_repository_checkouts import checkouts_with_run_state

    if not root.is_absolute() or root.resolve() != root or not (root / ".git").is_dir():
        raise ValueError("expected primary checkout")
    rows = []
    for work in checkouts_with_run_state(root):
        if (work.parent != root / ".moru/worktrees" or work.name.startswith("hq-")
                or not (work / ".git").is_file() or work.resolve() != work):
            continue
        if row := inspect_ordinary(root, work):
            rows.append(row)
    return rows


if __name__ == "__main__":
    import sys

    print(json.dumps(sweep(Path(sys.argv[1]))))
