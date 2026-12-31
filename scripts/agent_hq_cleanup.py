"""Owner: finished HQ checkout identity; allowed imports: Git, registry and checkout checks;
forbidden imports: provider runtimes and dispatch; callers/tests: agent_sub_run,
agent_lead_worktree, test_agent_lead_worktree; verification: unittest.
"""
import json
import re

from agent_checkout_judgment import default_integration_ref, local_release_is_integrated, protected_branch
from agent_linked_checkout import registered_task, require_owned, require_quiet


def _receipt(path):
    if path.resolve(strict=True) != path:
        raise ValueError("redirected HQ receipt")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("invalid HQ receipt")
    return data


def _finished(project, root, work):
    if work.parent != root / ".moru/worktrees" or not re.fullmatch(r"hq-subreq-[a-zA-Z0-9_-]+", work.name):
        raise ValueError("not an HQ checkout")
    req = work.name[3:]
    hq = project / ".moru/hq"
    record = _receipt(hq / "sub-requests" / (req + ".processed.json"))
    run = record.get("runId")
    if not isinstance(run, str) or not re.fullmatch(r"hqrun-[a-zA-Z0-9_-]+", run):
        raise ValueError("invalid HQ run")
    status = _receipt(hq / "runs" / run / "status.json")
    if (record.get("reqId") != req or record.get("requestingProject") != str(project)
            or not record.get("coreRunId") or status.get("coreRunId") != record["coreRunId"]
            or status.get("hqTaskId") != req or status.get("runId") != run
            or status.get("origin") != "lead_sub" or status.get("state") != "done"
            or status.get("closeout") != "finished" or status.get("continuedBy")
            or any(r.get("targetRepo") != str(root) or r.get("workDir") != str(work) for r in (record, status))):
        raise ValueError("unverified HQ checkout closeout")
    return record


def finished_release(project, root, work, git, *, expected=None):
    branch, tip = registered_task(root, work)
    if (not re.fullmatch(r"chore/release-\d{2}\.\d{1,2}\.\d+", branch)
            or protected_branch(root, branch, default_integration_ref(root))):
        raise ValueError("not a local HQ release")
    record = _finished(project, root, work)
    original = record.get("branch")
    if (expected is not None and any(record.get(k) != v for k, v in expected.items())
            or not isinstance(original, str) or not re.fullmatch(rf"[\w.-]+/feat/{re.escape(work.name)}", original)):
        raise ValueError("unverified original branch")
    require_owned(root, original)
    renamed = f"Branch: renamed refs/heads/{original} to refs/heads/{branch}"
    # Switching to a pre-existing branch proves use, not ownership. Require a
    # rename, or same-tip creation from HEAD at the time of the switch.
    def log(ref):
        rows = git(work, "reflog", "show", "--date=raw", "--format=%H %gD %gs", ref)
        return {row.replace(ref + "@{", "@{", 1) for row in rows.decode().splitlines()}

    head_log, branch_log = log("HEAD"), log("refs/heads/" + branch)
    move = f"checkout: moving from {original} to {branch}"
    if not (any(row.endswith("} " + renamed) for row in head_log & branch_log)
            or any(row.endswith("} " + move) and row[:-len(move)] + "branch: Created from HEAD" in branch_log
                   for row in head_log)):
        raise ValueError("missing HQ branch transition")
    require_quiet(work)
    if git(work, "status", "--porcelain", "--ignore-submodules=none") or not local_release_is_integrated(
            root, branch, tip):
        raise ValueError("release is dirty, remote-backed or not integrated")
    return branch


def settle_finished_claim(project, root, work):
    from agent_run_registry import settle_checkout_runs
    record = _finished(project, root, work)
    require_quiet(work)
    settle_checkout_runs(work, {record["runId"]: "done"}, dead_claim=record["coreRunId"])
