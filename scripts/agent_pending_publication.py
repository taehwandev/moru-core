"""Keep declared post-finish commit/push visible until Git itself shows it happened.

Owner: declared delivery items deferred by a finished run's admitted effect;
they are never waived. New staged_v1 contracts bind reviewed index content,
checkout/repository identity and local integration target refs. Stop observes
local commit/integration only after actual Git proof; it performs no Git writes.
Legacy commit receipts retain descendant/clean-tree proof and explicit settle.
Push still requires the upstream remote's branch equal to HEAD. Free text
is never proof. A `publication.pull-request/<target>` item remains
pending after preparation regardless of the provider. A caller-supplied provider
observation must match the source branch, reviewed commit and target; an unchecked
PR is never assumed to exist. The caller is responsible for observing the provider.
A push or PR is observed for the reviewed finish HEAD itself (a commit made
before finish) or, when a `publication.commit` item is also declared, for a
descendant of it.
Allowed: bounded local reads, atomic receipt writes, fixed read-only Git argv
(`rev-parse`, `merge-base`, `status`, `config`, `ls-remote`, tree/index/history
inspection). Forbidden: Git
writes, executing provider commands, inferring authority, widening a run's effect.
Every unreadable, missing or foreign receipt counts as still owed.
Callers/tests: agent_work_completion, agent-hook finish, claude_stop_gate,
codex_stop_gate; test_agent_pending_publication.
"""

from __future__ import annotations

import hashlib
import json
import locale
import os
import re
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from agent_continuation_outbound import assert_no_continuation_outbound
from agent_execution_capsule_state import atomic_write_json
from agent_publication_status import observe_merged_pull_request, observe_pull_request, observe_upstream
from workflow_intent_envelope import EFFECT_RANK
from agent_local_delivery import LocalDeliveryProof, _is_root_commit, _is_unborn
from agent_published_checkout import destination, primary_checkout, publication_proof, retirement_debt
from support.native_probe_transport import NativeProbe

# checkpoint slug -> effect the run must already be admitted for.
PUBLICATION_CHECKPOINTS = {
    "publication.commit": "git_write",
    "publication.push": "external_write",
    "publication.pull-request": "external_write",
    LocalDeliveryProof.INTEGRATION: "git_write",
}
PULL_REQUEST = "publication.pull-request"
PUSH = "publication.push"
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
_REMOTE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
DEFERRING_ROUTE = "commit"
PUSH_CLOSEOUT_GUIDANCE = (
    "For an approved push, use the existing feature run through tests, review and finish. "
    "If this is already the commit run, begin at step 3. Fill in placeholders for the actual run and approved destination.",
    '1. Complete all implementation work and defer only the approved push to the commit run. Record the handoff with '
    '`<MORU_LAUNCHER> checkpoint --project "<WORKTREE>" --rules "<MORU_ROOT>" --evidence "<FEATURE_EVIDENCE>" '
    "--checkpoint-kind decision --work-json '{"
    '"objective":"<verified implementation scope>",'
    '"decisions":["Carry the approved push to the commit run after finish"],"remaining_work":[]}'
    "'`. "
    'Use the feature manifest review command and complete all required gates. Then run '
    '`<MORU_LAUNCHER> finish --project "<WORKTREE>" --rules "<MORU_ROOT>" --evidence "<FEATURE_EVIDENCE>"`.',
    '2. After feature finish succeeds, start a separate commit run in the same worktree. '
    'Continuation carries evidence and current push approval is required. Run '
    '`<MORU_LAUNCHER> start --project "<WORKTREE>" --rules "<MORU_ROOT>" '
    '--command commit --continue-from "<FEATURE_RUN_ID>" --request "<current authorized commit and push request>" '
    '--intent publish_verified_change --target-summary "<verified change and approved destination>" '
    '--requested-effect external_write --approved-effect external_write`. Use its new preflight path as <COMMIT_EVIDENCE>.',
    '3. Before review, register both the post-finish commit and push on the commit run with '
    '`<MORU_LAUNCHER> checkpoint --project "<WORKTREE>" --rules "<MORU_ROOT>" --evidence "<COMMIT_EVIDENCE>" '
    "--checkpoint-kind decision --work-json '{"
    '"objective":"Push the verified change","remaining_work":['
    '{"checkpoint":"publication.commit","action":"Commit the reviewed staged change"},'
    '{"checkpoint":"publication.push/<REMOTE>/<BRANCH>","action":"Push the reviewed commit"}]}'
    "'`.",
    '4. Stage only the verified change and satisfy the commit manifest gates. Run '
    '`<MORU_LAUNCHER> review --project "<WORKTREE>" --rules "<MORU_ROOT>" --evidence "<COMMIT_EVIDENCE>"` '
    'with the scope and evidence flags from that manifest. After review passes, run '
    '`<MORU_LAUNCHER> finish --project "<WORKTREE>" --rules "<MORU_ROOT>" --evidence "<COMMIT_EVIDENCE>"` '
    'to record commit readiness.',
    '5. After finish succeeds, run `git -C "<WORKTREE>" commit -m "<commit message>"`. '
    'In the worktree, require `vibeguard audit . --strict` to pass before '
    '`git -C "<WORKTREE>" push "<REMOTE>" "HEAD:refs/heads/<BRANCH>"`. Use a fast-forward push.',
    '6. After the push succeeds, settle publication.commit and the remote result with '
    '`<MORU_LAUNCHER> pending-publication settle --project "<WORKTREE>" --evidence "<COMMIT_EVIDENCE>" '
    '--checkpoint publication.commit` and '
    '`<MORU_LAUNCHER> pending-publication settle --project "<WORKTREE>" --evidence "<COMMIT_EVIDENCE>" '
    '--checkpoint "publication.push/<REMOTE>/<BRANCH>"`.',
    '7. For a remote default push, run `<MORU_LAUNCHER> pending-publication closeout '
    '--project "<WORKTREE>" --evidence "<COMMIT_EVIDENCE>"` from the primary checkout. '
    'If the checkout must remain, add `--keep-reason "<concrete reason>"` and report the branch and reason.',
)
_FILE = "pending-publication.json"
_GIT_TIMEOUT = 30


def _same_json(left: object, right: object) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_pub_policy(operation: str, payload: dict, fallback: dict) -> dict:
    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _validate_cli_policy(
    action: str, run: str | None, project: Path | None, evidence: Path | None, keep_reason: str | None,
) -> dict:
    if keep_reason is not None and action != "closeout":
        err = "--keep-reason requires closeout"
    elif run is not None:
        if action != "settle" or project or evidence or not re.fullmatch(r"[0-9a-f]{32}", run):
            err = "--run requires settle in the original checkout"
        else:
            err = ""
    elif project is None or evidence is None:
        err = "--project and --evidence are required without --run"
    else:
        err = ""
    fallback = {"valid": not err, "error": err}
    return _exact_pub_policy("pending-publication-cli-validate", {
        "action": action, "has_run": run is not None, "run": run if type(run) is str else None,
        "has_project": project is not None, "has_evidence": evidence is not None,
        "has_keep_reason": keep_reason is not None,
    }, fallback)


def _admission_policy(mode: str, payload: dict, fallback: dict) -> dict:
    return _exact_pub_policy("pending-publication-admission-policy", {"mode": mode, **payload}, fallback)


def _external_block_policy(mode: str, payload: dict, fallback: dict) -> dict:
    return _exact_pub_policy("pending-publication-external-block", {"mode": mode, **payload}, fallback)


def _closeout_policy(mode: str, payload: dict, fallback: dict) -> dict:
    return _exact_pub_policy("pending-publication-closeout-policy", {"mode": mode, **payload}, fallback)


def admitted_effect(preflight: dict) -> str:
    envelope = ((preflight.get("route") or {}).get("request_classification") or {}).get("intent_envelope") or {}
    if (envelope.get("authority") != "envelope" or not envelope.get("schema_valid")
            or envelope.get("failures") != []):
        return ""
    effect = envelope.get("effective_effect")
    return effect if effect in EFFECT_RANK else ""


def kind(checkpoint: object) -> str:
    """Canonical publication kind of a checkpoint name; "" when it is not one.

    A pull request names its base; a direct push can name its remote and branch.
    """
    if not isinstance(checkpoint, str):
        return ""
    if checkpoint in ("publication.commit", PUSH):
        return checkpoint
    head, _, target = checkpoint.partition("/")
    if head == PUSH:
        remote, _, branch = target.partition("/")
        return head if _REMOTE_NAME.fullmatch(remote) and _NAME.fullmatch(branch) else ""
    return head if head in (PULL_REQUEST, LocalDeliveryProof.INTEGRATION) and _NAME.fullmatch(target) else ""


def split_remaining(preflight: dict, remaining: list, project: Path | None = None) -> tuple[list, list]:
    """(blocking, deferred); only a commit route's admitted exact checkpoint defers.

    A pull request needs an explicit target branch. A provider interface is
    optional at preparation time and is required only for automatic settlement.
    """
    granted = EFFECT_RANK.get(admitted_effect(preflight), -1)
    commit_route = (preflight.get("route") or {}).get("command") == DEFERRING_ROUTE
    route = preflight.get("route") or {}
    from workflow_effect_policy import route_minimum_effect
    local = (route.get("local_delivery_contract") == LocalDeliveryProof.CONTRACT
             and route_minimum_effect(route.get("command", "")) in {"local_write", "git_write"})
    if type(remaining) is list and remaining and (commit_route or local):
        mask = _native_partition(remaining, commit_route, local, granted)
        if mask is not None:
            return ([item for item, deferred in zip(remaining, mask) if not deferred],
                    [item for item, deferred in zip(remaining, mask) if deferred])
    blocking, deferred = [], []
    for item in remaining or []:
        needed = PUBLICATION_CHECKPOINTS.get(kind(item.get("checkpoint"))) if isinstance(item, dict) else None
        checkpoint = kind(item.get("checkpoint")) if isinstance(item, dict) else ""
        local_kind = checkpoint in ("publication.commit", LocalDeliveryProof.INTEGRATION)
        eligible = (local if checkpoint == LocalDeliveryProof.INTEGRATION else
                    commit_route or (local and local_kind))
        ok = eligible and needed and granted >= EFFECT_RANK[needed]
        (deferred if ok else blocking).append(item)
    return blocking, deferred


def _native_partition(remaining: list, commit_route: bool, local: bool, granted: int) -> list[bool] | None:
    checkpoints = [item.get("checkpoint") if isinstance(item, dict) else None for item in remaining]
    if any(name is not None and type(name) is not str for name in checkpoints):
        return None
    result = NativeProbe.request("--completion-probe", "pending-publication-partition", {
        "checkpoints": checkpoints, "commit_route": commit_route, "local_delivery": local,
        "git_write": granted >= EFFECT_RANK["git_write"],
        "external_write": granted >= EFFECT_RANK["external_write"],
    })
    if result is not None and set(result) == {"deferred"}:
        mask = result["deferred"]
        if isinstance(mask, list) and len(mask) == len(remaining) and all(type(entry) is bool for entry in mask):
            return mask
    return None


def _path(evidence: Path) -> Path:
    return evidence.with_name(_FILE)


def _sha(evidence: Path) -> str:
    return hashlib.sha256(evidence.read_bytes()).hexdigest()


def _store(evidence: Path, record: dict) -> None:
    path = _path(evidence)
    if NativeProbe.available():
        assert_no_continuation_outbound({"path": path, "payload": record}, boundary="artifact")
        result = NativeProbe.request("--completion-probe", "pending-publication-replace", {
            "evidence": str(evidence), "record": record, "temporary": uuid.uuid4().hex,
        })
        if result is not None:
            if result == {"error": None}:
                return
            errors = (FileExistsError, FileNotFoundError, PermissionError, IsADirectoryError, NotADirectoryError)
            error = next((error for error in errors if error.__name__ == result.get("error")), OSError)
            raise error("native receipt replacement failed")
    atomic_write_json(path, record, write_payload=NativeProbe.encode_publication_receipt)


def _load(evidence: Path) -> tuple[dict | None, str]:
    """(record, "") when valid; (None, "missing") or (None, reason) otherwise."""
    result = NativeProbe.request("--completion-probe", "pending-publication-read", {"evidence": str(evidence)})
    if result is not None and set(result) == {"record", "problem"}:
        record, problem = result["record"], result["problem"]
        if isinstance(record, dict) and problem == "":
            return record, ""
        if record is None and problem in ("missing", "unreadable", "foreign or malformed"):
            return None, problem
    return _load_python(evidence)


def _load_python(evidence: Path) -> tuple[dict | None, str]:
    try:
        record = json.loads(_path(evidence).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, "missing"
    except (OSError, ValueError):
        return None, "unreadable"
    try:
        valid = (
            isinstance(record, dict) and type(record.get("schema_version")) is int
            and record.get("schema_version") in (1, 2)
            and record.get("run_id") == evidence.parent.name
            and record.get("evidence_sha256") == _sha(evidence)
            and isinstance(record.get("base_head"), str) and record["base_head"]
            and isinstance(record.get("items"), list)
            and all(isinstance(i, dict) and kind(i.get("checkpoint"))
                    and i.get("state") in ("pending", "observed") for i in record["items"])
        )
    except OSError:
        valid = False
    return (record, "") if valid else (None, "foreign or malformed")


def _git(project: Path, *arguments: str) -> str | None:
    """stdout of one read-only Git call, or None on any failure (fail closed)."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
    try:
        result = subprocess.run(["git", "-C", str(project), *arguments], check=False,
                                capture_output=True, text=True, timeout=_GIT_TIMEOUT, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


_LOCAL_DELIVERY_GIT = _git


def _native_record(operation: str, payload: dict) -> dict | None:
    result = NativeProbe.request("--completion-probe", operation, payload)
    if result is not None and set(result) == {"record"} and isinstance(result["record"], dict):
        return result["record"]
    return None


def _new_record(fields: dict, wanted: list, local_proof: dict | None) -> dict:
    native = _native_record("pending-publication-prepare", {
        **fields, "checkpoints": wanted, "local_delivery": local_proof,
    })
    if native is not None:
        return native
    record = {
        "schema_version": 1, **fields,
        "items": [{"checkpoint": c, "state": "pending", "observation": ""} for c in dict.fromkeys(wanted)],
    }
    if local_proof is not None:
        record.update(schema_version=2, local_delivery=local_proof)
    return record


def record_pending(project: Path, evidence: Path, deferred: list) -> str:
    """Persist deferred items beside the run. Returns "" or why it could not be stored.

    A valid existing record is never reset (settled items stay settled); an
    unreadable one is a failure, not something to overwrite silently.
    """
    if not deferred:
        return ""
    wanted = [i["checkpoint"] for i in deferred]
    existing, problem = _load(evidence)
    if existing is not None:
        have = {i["checkpoint"] for i in existing["items"]}
        return "" if set(wanted) <= have else "existing pending-publication record misses declared items"
    if problem != "missing":
        return f"pending-publication record is {problem}"
    try:
        payload = json.loads(evidence.read_text(encoding="utf-8"))
        local_contract = (payload.get("route") or {}).get("local_delivery_contract")
        head = _git(project, "rev-parse", "HEAD")
        branch = _git(project, "symbolic-ref", "--short", "HEAD")
        if (
            not head and branch and local_contract == LocalDeliveryProof.CONTRACT
            and "publication.commit" in wanted and _is_unborn(project)
        ):
            head = LocalDeliveryProof.UNBORN
        if not head or not branch:
            return "project HEAD or source branch could not be read to anchor the pending publication"
        local_proof = None
        if any(kind(c) == LocalDeliveryProof.INTEGRATION for c in wanted) and local_contract != LocalDeliveryProof.CONTRACT:
            return "local integration requires the current local delivery contract"
        if local_contract == LocalDeliveryProof.CONTRACT and any(
                kind(c) in ("publication.commit", LocalDeliveryProof.INTEGRATION) for c in wanted):
            if split_remaining(payload, deferred, project)[0]:
                return "local delivery is not admitted by this run"
            try:
                local_proof = LocalDeliveryProof.capture(
                    project, head, branch, deferred, _git, native=_git is _LOCAL_DELIVERY_GIT)
            except ValueError as error:
                return f'local delivery preparation refused: {error}'
        record = _new_record({
            "run_id": evidence.parent.name,
            "evidence_sha256": _sha(evidence),
            "base_head": head,
            "source_branch": branch,
        }, wanted, local_proof)
        for checkpoint in wanted:
            if not checkpoint.startswith(PUSH + "/"):
                continue
            _, remote, branch = checkpoint.split("/", 2)
            ref = f"refs/heads/{branch}"
            url = _direct_push_url(project, remote)
            if not url or _git(project, "check-ref-format", ref) is None:
                return "direct push requires one configured push URL and a valid destination branch"
            record.setdefault("push_remotes", {})[checkpoint] = _url_digest(url)
        _prepare_default_push(project, record, wanted)
        _store(evidence, record)
    except (OSError, ValueError) as error:
        return f"pending-publication record could not be written ({type(error).__name__})"
    stored, problem = _load(evidence)
    return "" if stored is not None else f"pending-publication record failed read-back ({problem})"


def outstanding(project: Path, evidence: Path, declared: list | None = None) -> list[str]:
    """Checkpoints still owed. Missing, corrupt or foreign receipts are owed, never complete.

    `declared` is the bound packet's remaining_work; a deferrable item it names
    without a receipt entry stays owed. Without it, only an existing receipt
    can speak.
    """
    return _status(evidence, declared)[0]


def push_content_integrated(project: Path, evidence: Path, owed: list[str]) -> bool:
    """Check retirement evidence without recording a push or clearing delivery debt."""
    if not owed or any(name not in (PUSH, f"{PUSH}/origin/main") for name in owed):
        return False
    record, _ = _load(evidence)
    if record is None:
        return False
    pending_cps = [item["checkpoint"] for item in record["items"] if item["state"] == "pending"]
    delivery = record.get("local_delivery") or {}
    reviewed = delivery.get("reviewed_commit") if record["schema_version"] == 2 else record["base_head"]
    source_branch = record.get("source_branch") if type(record.get("source_branch")) is str else None
    cur_branch = _git(project, "symbolic-ref", "--short", "HEAD")
    cur_head = _git(project, "rev-parse", "--verify", "HEAD")
    eligible = (
        set(owed) <= set(pending_cps)
        and isinstance(reviewed, str) and bool(re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", reviewed))
        and cur_branch == source_branch and cur_head == reviewed
    )
    pre = _admission_policy("push_integrated_precheck", {
        "owed": owed, "pending_checkpoints": pending_cps,
        "reviewed_commit": reviewed if type(reviewed) is str else None,
        "source_branch": source_branch, "current_branch": cur_branch, "current_head": cur_head,
    }, {"eligible": eligible})
    if not pre["eligible"]:
        return False
    from agent_checkout_judgment import is_ancestor
    return is_ancestor(project, reviewed, "refs/remotes/origin/main")


def _status(evidence: Path, declared: list | None) -> tuple[list[str], str]:
    names = [i["checkpoint"] for i in declared or [] if isinstance(i, dict) and kind(i.get("checkpoint"))]
    result = NativeProbe.request("--completion-probe", "pending-publication-status", {
        "evidence": str(evidence), "declared": names,
    })
    if result is not None and set(result) == {"owed", "reason"}:
        owed, reason = result["owed"], result["reason"]
        if (isinstance(owed, list) and all(isinstance(name, str) for name in owed)
                and isinstance(reason, str) and bool(owed) == bool(reason)):
            return owed, reason
    owed = _outstanding_python(evidence, names)
    return owed, _status_reason_python(owed)


def _outstanding_python(evidence: Path, names: list[str]) -> list[str]:
    record, problem = _load_python(evidence)
    if record is None:
        if problem == "missing":
            return list(dict.fromkeys(names))
        return list(dict.fromkeys(names)) or [f"receipt ({problem})"]
    pending = [i["checkpoint"] for i in record["items"] if i["state"] == "pending"]
    recorded = {i["checkpoint"] for i in record["items"]}
    owed = pending + [n for n in dict.fromkeys(names) if n not in recorded]
    items = record["items"]
    if len(items) + len(names) > 512 or not NativeProbe.available():
        return owed
    # Keep branch and remote names local. Equal checkpoint strings share an ID.
    keys = list(dict.fromkeys([item["checkpoint"] for item in items] + names))
    ids = {key: index for index, key in enumerate(keys)}
    try:
        plan = _exact_pub_policy("pending-publication-owed", {
            "items": [[ids[item["checkpoint"]], item["state"] == "pending"] for item in items],
            "declared": [ids[name] for name in names],
        }, {"owed": [ids[name] for name in owed]})
    except (OSError, RuntimeError, ValueError):
        return owed
    return [keys[index] for index in plan["owed"]]


def declared_deferrable(project: Path, evidence: Path) -> list:
    """Deferrable remaining_work from the run's bound packet; [] when it is unreadable."""
    try:
        from agent_work_completion import bound_work_packet
        from agent_execution_capsule_state import read_json_object

        packet = bound_work_packet(project, evidence, native_read=True) or {}
        preflight = read_json_object(evidence)
        return split_remaining(preflight, (packet.get("work") or {}).get("remaining_work") or [], project)[1]
    except (OSError, ValueError, RuntimeError, TypeError, KeyError):
        return []


def pending_reason(project: Path, evidence: Path) -> str:
    return _status(evidence, declared_deferrable(project, evidence))[1]


def _status_reason_python(owed: list[str]) -> str:
    if not owed:
        return ""
    return (
        f"Moru publication. finish passed, but declared publication is not yet observed ({', '.join(owed)}). "
        "Perform it only under the run's admitted effect and the publication gate, then run "
        "moru-hook pending-publication settle --run RUN_ID --checkpoint CHECKPOINT in the original checkout. Supply --observation-file PATH for a PR. "
        "Never report it as published before then; if it cannot proceed, say it is NOT PUBLISHED and why."
    )


def pending_session_reason(project: Path, identity: dict[str, str]) -> str:
    from agent_repository_checkouts import checkouts_with_run_state

    roots = [project] if os.environ.get('MORU_WORKER_EVIDENCE', '').strip() else [project, *checkouts_with_run_state(project)]
    if len(roots) > 1:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=min(8, len(roots))) as pool:
            reasons = list(pool.map(lambda root: _pending_checkout_reason(root, identity), roots))
        return '\n'.join(reason for reason in reasons if reason)
    return '\n'.join(reason for root in roots if (reason := _pending_checkout_reason(root, identity)))


def record_external_block(project: Path, evidence: Path, identity: dict, reason: str) -> str:
    """Record an explicit external blocker without settling any delivery debt."""
    from agent_runtime_session import completed_session_evidence

    normalized = " ".join(reason.split())
    runtime = identity.get("runtime") if type(identity.get("runtime")) is str else None
    in_session = (runtime == "codex" and any(
        path.resolve() == evidence.resolve() for path in completed_session_evidence(project, identity)))
    record, _ = _load(evidence) if (normalized and len(normalized) <= 300 and in_session) else (None, "")
    owed = outstanding(project, evidence, declared_deferrable(project, evidence)) if record else []
    pending_cps = [i["checkpoint"] for i in record["items"] if i["state"] == "pending"] if record else []
    effect = admitted_effect(json.loads(evidence.read_text(encoding="utf-8"))) if (record and owed) else ""
    if not normalized or len(normalized) > 300:
        err = "provide a concrete external failure reason (up to 300 characters)"
    elif runtime != "codex" or not in_session:
        err = "blocker requires this Codex session's completed run"
    elif (not record or not owed or any(kind(name) not in (PUSH, PULL_REQUEST) for name in owed)
          or not set(owed) <= set(pending_cps) or effect != "external_write"):
        err = "only recorded, admitted external publication debt can be blocked"
    else:
        err = ""
    decision = _external_block_policy("record", {
        "reason": reason, "runtime": runtime, "in_completed_session": in_session,
        "record_present": record is not None, "pending_checkpoints": pending_cps,
        "owed": owed, "admitted_effect": effect,
    }, {"allowed": not err, "normalized_reason": normalized, "error": err})
    if not decision["allowed"]:
        return decision["error"]
    atomic_write_json(evidence.with_name("publication-blocked.json"), {
        "evidence_sha256": _sha(evidence), "receipt_sha256": _sha(_path(evidence)),
        "checkpoints": owed, "reason": decision["normalized_reason"],
    })
    return ""


def _external_block_recorded(evidence: Path, owed: list[str]) -> bool:
    if not owed or any(kind(name) not in (PUSH, PULL_REQUEST) for name in owed):
        return False
    try:
        marker = json.loads(evidence.with_name("publication-blocked.json").read_text(encoding="utf-8"))
        ev_sha, rc_sha = _sha(evidence), _sha(_path(evidence))
        valid = (isinstance(marker, dict) and marker.get("evidence_sha256") == ev_sha
                 and marker.get("receipt_sha256") == rc_sha
                 and marker.get("checkpoints") == owed
                 and isinstance(marker.get("reason"), str) and bool(marker["reason"].strip())
                 and len(marker["reason"]) <= 300)
        return bool(_external_block_policy("check_marker", {
            "owed": owed, "expected_evidence_sha": ev_sha,
            "expected_receipt_sha": rc_sha, "marker": marker,
        }, {"valid": valid})["valid"])
    except (OSError, ValueError):
        return False


def _checkout_notice(owed: list[str], *, codex: bool, v2: bool) -> dict:
    kinds = [kind(name) for name in owed]
    expected = {
        "local": v2 and bool(kinds) and all(k in ("publication.commit", LocalDeliveryProof.INTEGRATION) for k in kinds),
        "external_hint": codex and bool(kinds) and all(k in (PUSH, PULL_REQUEST) for k in kinds),
    }
    if not kinds or len(kinds) > 256:
        return expected
    return _exact_pub_policy("pending-publication-notice", {
        "kinds": kinds, "codex": codex, "v2": v2,
    }, expected)


def _pending_checkout_reason(project: Path, identity: dict[str, str]) -> str:
    """Observe local Git facts only; preserve debt across completed session runs."""
    from agent_runtime_session import completed_session_evidence

    reasons = []
    for evidence in completed_session_evidence(project, identity):
        record, _ = _load(evidence)
        observation_error = ""
        if record and record.get("schema_version") == 2:
            for item in record["items"]:
                if item["state"] == "pending" and kind(item["checkpoint"]) in (
                        "publication.commit", LocalDeliveryProof.INTEGRATION):
                    observation_error = settle(project, evidence, item["checkpoint"]) or observation_error
        reason = pending_reason(project, evidence)
        if reason:
            owed = outstanding(project, evidence)
            if record and identity.get("runtime") == "codex" and _external_block_recorded(evidence, owed):
                continue
            notice = _checkout_notice(owed, codex=identity.get("runtime") == "codex",
                                      v2=bool(record and record.get("schema_version") == 2))
            if notice["external_hint"]:
                reason += (
                    " If every outstanding external publication is blocked by a failure that cannot be retried, "
                    "record a concrete reason without credentials or raw provider output with python3 <MORU_ROOT>/scripts/codex_stop_gate.py "
                    "--block-publication RUN_ID REASON from the original checkout, then report NOT PUBLISHED."
                )
            if notice["local"]:
                reason = (f"Local delivery is still pending ({', '.join(owed)}); verification did not publish it. "
                          "Perform only the already authorized commit/integration. Closeout observes Git automatically. "
                          + observation_error)
            reasons.append(f"{reason} Run {evidence.parent.name} in {project}.")
        elif record:
            reminder = retirement_debt(project, record)
            if not reminder and record.get("schema_version") == 2:
                reminder = _retirement_notice(project, evidence)
            if reminder:
                reasons.append(reminder)
        elif not reasons and not _path(evidence).exists() and (project / ".git").is_file():
            from agent_published_checkout import local_checkout_notice
            if reminder := local_checkout_notice(project, evidence):
                reasons.append(reminder)
    return "\n".join(reasons)


def _retirement_notice(project: Path, evidence: Path) -> str:
    """One bounded stop continuation after verified local integration, never a deletion grant."""
    from agent_checkout_retirement import inspect_checkout

    marker = evidence.with_name("retirement-notified.json")
    marker_exists, git_is_file = marker.exists(), (project / ".git").is_file()
    if marker_exists or not git_is_file:
        return ""
    record, _ = _load(evidence)
    branch = record.get("source_branch") if (record and type(record.get("source_branch")) is str) else None
    items = [{"checkpoint": i["checkpoint"], "state": i["state"]} for i in record["items"]] if record else []
    eligible = (
        bool(record) and all(i["state"] == "observed" for i in items) and bool(branch)
        and any(kind(i["checkpoint"]) == LocalDeliveryProof.INTEGRATION
                and i["checkpoint"].partition("/")[2] != branch for i in items)
    )
    if not _closeout_policy("retirement_notice", {
        "marker_exists": marker_exists, "git_is_file": git_is_file,
        "record_present": record is not None, "source_branch": branch, "items": items,
    }, {"eligible": eligible})["eligible"]:
        return ""
    if inspect_checkout(project, project, branch, _git) != "attached":
        return ""
    local = all(kind(i["checkpoint"]) in ("publication.commit", LocalDeliveryProof.INTEGRATION)
                for i in items)
    mode = " --local-only" if local else ""
    atomic_write_json(marker, {"branch": branch})
    return (f"Integrated checkout {project} ({branch}) remains. Run "
            f"python3 <MORU_ROOT>/scripts/agent_retire_delivery.py <branch> <full-tip>{mode} "
            "under Branch Cleanup rules from the "
            "primary checkout, verify both local entries are absent or report the preservation reason. "
            "Honor explicit keep requests. Never force removal or push for cleanup.")


def _upstream_config(project: Path) -> tuple[str, str]:
    if _git is _LOCAL_DELIVERY_GIT and locale.getpreferredencoding(False).lower() == "utf-8":
        result = NativeProbe.request("--completion-probe", "publication-upstream-config", {"project": str(project)})
        if result is not None and set(result) == {"remote", "merge"}:
            remote, merge = result["remote"], result["merge"]
            if isinstance(remote, str) and isinstance(merge, str):
                if not remote and not merge:
                    return "", ""
                if remote and not remote.startswith("-") and merge.startswith("refs/heads/"):
                    return remote, merge
    branch = _git(project, "symbolic-ref", "--short", "HEAD")
    if not branch:
        return "", ""
    remote = _git(project, "config", f"branch.{branch}.remote")
    merge = _git(project, "config", f"branch.{branch}.merge")
    return remote or "", merge or ""


def _remote_head(project: Path, head: str) -> tuple[str, str]:
    remote, merge = _upstream_config(project)
    if not (remote and merge and merge.startswith("refs/heads/")):
        return "", "the branch has no configured upstream to check"
    listed = _git(project, "ls-remote", "--exit-code", remote, merge)
    return observe_upstream(listed, remote, merge, head)


def _direct_push_url(project: Path, remote: str) -> str:
    urls = (_git(project, "remote", "get-url", "--push", "--all", remote) or "").splitlines()
    return urls[0] if len(urls) == 1 else ""


def _url_digest(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def _prepare_default_push(project, record, wanted):
    root = primary_checkout(project)
    if root is None:
        return
    for name in wanted:
        if kind(name) != PUSH:
            continue
        if name == PUSH:
            remote, ref = _upstream_config(project)
            if not remote or not ref.startswith("refs/heads/"):
                continue
        else:
            _, remote, branch = name.split("/", 2)
            ref = f"refs/heads/{branch}"
        url = _direct_push_url(project, remote)
        if not url:
            raise ValueError("ambiguous publication remote")
        default, previous = destination(project, url, ref)
        if default:
            record.setdefault("default_push_targets", {})[name] = {
                "root": str(root), "remote": remote, "ref": ref, "url_digest": _url_digest(url),
                "previous_tip": previous,
            }


def _bound_destination(project, target):
    url = _direct_push_url(project, target["remote"])
    if not url or _url_digest(url) != target["url_digest"]:
        raise ValueError("the configured push destination changed")
    default, published = destination(project, url, target["ref"])
    if not default or not published:
        raise ValueError("the approved destination is no longer the remote default")
    return published


def _default_push_observation(project, record, item):
    target = record["default_push_targets"][item["checkpoint"]]
    if str(primary_checkout(project)) != target["root"]:
        return "", "the prepared publication belongs to a different repository"
    if record["schema_version"] == 2:
        _, refusal = LocalDeliveryProof.observe(
            project, record, "publication.commit", _git, native=_git is _LOCAL_DELIVERY_GIT)
        if refusal:
            return "", refusal
    source, refusal = _publication_head(project, record, PUSH)
    if refusal:
        return "", refusal
    try:
        published = _bound_destination(project, target)
    except ValueError as error:
        return "", str(error)
    method = publication_proof(project, source, published, target["previous_tip"])
    if published != source and (not method or published == target["previous_tip"]):
        return "", "the remote default does not prove publication of the reviewed source"
    record["default_push_retirement"] = {
        **target, "source_tip": source, "published_tip": published, "method": method,
    }
    return f'{target["remote"]} {target["ref"]} is {published}', ""


def _observe_direct_push(project: Path, record: dict, name: str, head: str) -> tuple[str, str]:
    _, remote, branch = name.split("/", 2)
    url = _direct_push_url(project, remote)
    destinations = record.get("push_remotes")
    if not url or not isinstance(destinations, dict) or destinations.get(name) != _url_digest(url):
        return "", "the configured push destination differs from the finished receipt"
    ref = f"refs/heads/{branch}"
    listed = _git(project, "ls-remote", "--exit-code", "--", url, ref)
    return observe_upstream(listed, remote, ref, head)


def _observe(project: Path, record: dict, item: dict, observation_path: Path | None = None) -> tuple[str, str]:
    """Check Git and the caller's provider observation against the reviewed unit."""
    checkpoint, base_head = kind(item["checkpoint"]), record["base_head"]
    if record.get("schema_version") == 2:
        local = checkpoint in ("publication.commit", LocalDeliveryProof.INTEGRATION)
        observation, refusal = LocalDeliveryProof.observe(
            project, record, item["checkpoint"] if local else "publication.commit", _git,
            native=_git is _LOCAL_DELIVERY_GIT)
        if local or refusal:
            return observation, refusal
    if checkpoint == LocalDeliveryProof.INTEGRATION:
        return "", "local integration requires a bound staged-content proof"
    head, refusal = _publication_head(project, record, checkpoint)
    if refusal:
        return "", refusal
    if checkpoint == "publication.commit":
        return f"HEAD {head} descends from {base_head}", ""
    if checkpoint == PUSH and item["checkpoint"] != PUSH:
        return _observe_direct_push(project, record, item["checkpoint"], head)
    pushed, refusal = _remote_head(project, head)
    if refusal or checkpoint == PUSH:
        return pushed, refusal
    return observe_pull_request(project, head, item["checkpoint"].partition("/")[2], _git, observation_path)


def _publication_head(project, record, checkpoint):
    reviewed = (record.get("local_delivery") or {}).get("reviewed_commit")
    if record.get("schema_version") == 2 and reviewed:
        branch = _git(project, "symbolic-ref", "--short", "HEAD")
        if branch != record["source_branch"]:
            return "", "source branch differs from the finished publication"
        head = _git(project, "rev-parse", "--verify", "HEAD")
        if (not head or not re.fullmatch(r"[0-9a-f]{40,64}", reviewed)
                or _git(project, "--no-replace-objects", "merge-base", "--is-ancestor", reviewed, head) is None):
            return "", "source branch no longer contains the reviewed commit"
        refusal = ""
    else:
        head, refusal = _legacy_local_head(project, record, checkpoint)
    return head, refusal


def _legacy_local_head(project: Path, record: dict, checkpoint: str) -> tuple[str, str]:
    items = record.get("items")
    if (record["base_head"] != LocalDeliveryProof.UNBORN and _git is _LOCAL_DELIVERY_GIT
            and locale.getpreferredencoding(False).lower() == "utf-8"
            and isinstance(items, list) and all(isinstance(item, dict) and "checkpoint" in item for item in items)):
        requires_commit = checkpoint == "publication.commit" or any(
            kind(item["checkpoint"]) == "publication.commit" for item in items)
        result = NativeProbe.request("--completion-probe", "legacy-publication-head", {
            "project": str(project), "source": record.get("source_branch") or "",
            "base": record["base_head"], "requires_commit": requires_commit,
        })
        if result is not None and set(result) == {"head", "reason"}:
            head, reason = result["head"], result["reason"]
            if isinstance(head, str) and isinstance(reason, str) and bool(head) != bool(reason):
                return head, reason
    return _legacy_local_head_python(project, record, checkpoint)


def _legacy_local_head_python(project: Path, record: dict, checkpoint: str) -> tuple[str, str]:
    base_head = record["base_head"]
    branch = _git(project, "symbolic-ref", "--short", "HEAD")
    if not record.get("source_branch"):
        return "", "source branch was not recorded; re-prepare this publication under current authority"
    if branch != record["source_branch"]:
        return "", "source branch differs from the finished publication"
    head = _git(project, "rev-parse", "HEAD")
    if not head:
        return "", "HEAD could not be read"
    if base_head == LocalDeliveryProof.UNBORN:
        advanced = record.get("schema_version") == 2 and _is_root_commit(project, head, _git)
    else:
        advanced = head != base_head and _git(project, "merge-base", "--is-ancestor", base_head, head) is not None
    commit_declared = any(kind(i["checkpoint"]) == "publication.commit" for i in record["items"])
    if checkpoint == "publication.commit" or commit_declared:
        if not advanced:
            return "", "HEAD has not advanced from the finished commit base"
    elif head != base_head:
        return "", "HEAD is not the reviewed finish commit and no declared commit covers it"
    if _git(project, "status", "--porcelain", "--untracked-files=no") != "":
        return "", "tracked changes remain uncommitted"
    return head, ""


def _observed_record(record: dict, item: dict, observation: str, observed_at: str) -> dict:
    checkpoint = item["checkpoint"]
    native = _native_record("pending-publication-observe", {
        "record": record, "checkpoint": checkpoint, "observation": observation, "observed_at": observed_at,
    })
    if native is not None:
        return native
    item.update(state="observed", observation=observation, observed_at=observed_at)
    if record.get("schema_version") == 2 and kind(checkpoint) in ("publication.commit", LocalDeliveryProof.INTEGRATION):
        candidate = observation.rsplit(" ", 1)[-1]
        if re.fullmatch(r"[0-9a-f]{40,64}", candidate):
            record["local_delivery"]["reviewed_commit"] = candidate
    return record


_LOCAL_SETTLEMENT_OBSERVE = _observe


def _prepare_local_settlement(project: Path, evidence: Path, record: dict, checkpoint: str) -> tuple[dict | None, str] | None:
    if (record.get("base_head") == LocalDeliveryProof.UNBORN
            or _git is not _LOCAL_DELIVERY_GIT or _observe is not _LOCAL_SETTLEMENT_OBSERVE
            or locale.getpreferredencoding(False).lower() != "utf-8"
            or kind(checkpoint) not in ("publication.commit", LocalDeliveryProof.INTEGRATION)
            or not NativeProbe.available()):
        return None
    from agent_registry_read import prepared_evidence_binding

    result = NativeProbe.request("--completion-probe", "pending-publication-local-settlement", {
        "project": str(project), "checkpoint": checkpoint, "record": record,
        "binding": prepared_evidence_binding(project, evidence),
    })
    if result is not None and set(result) == {"record", "reason"}:
        updated, reason = result["record"], result["reason"]
        if (isinstance(updated, dict) and reason == "") or (updated is None and isinstance(reason, str) and reason):
            return updated, reason
    return None


def _store_observation(evidence: Path, record: dict) -> str:
    try:
        _store(evidence, record)
    except (OSError, ValueError) as error:
        return f"observation could not be stored ({type(error).__name__})"
    return ""


def settle(project: Path, evidence: Path, checkpoint: str, observation_path: Path | None = None) -> str:
    """Mark one item observed only when Git shows it. Returns "" or the refusal."""
    record, problem = _load(evidence)
    if record is None:
        return f"no usable pending publication record for this run ({problem})"
    if record.get("schema_version") == 2:
        from agent_registry_read import completed_evidence_binding

        prepared = _prepare_local_settlement(project, evidence, record, checkpoint)
        if prepared is not None:
            updated, reason = prepared
            return reason if updated is None else _store_observation(evidence, updated)
        if not completed_evidence_binding(project, evidence):
            return "local delivery observation requires a completed bound run"
    for item in record["items"]:
        if item["checkpoint"] == checkpoint and item["state"] == "pending":
            if checkpoint in record.get("default_push_targets", {}):
                observation, refusal = _default_push_observation(project, record, item)
            else:
                observation, refusal = _observe(project, record, item, observation_path)
            if refusal and kind(checkpoint) == PULL_REQUEST and observation_path is not None:
                observation, refusal = _reconcile_merged_pr(project, record, checkpoint, observation_path, refusal)
            if refusal:
                return refusal
            record = _observed_record(record, item, observation, datetime.now(timezone.utc).isoformat())
            return _store_observation(evidence, record)
    return "that checkpoint is not pending"


def _reconcile_merged_pr(project, record, checkpoint, observation_path, refusal):
    """Use the immutable reviewed commit of a previously confirmed push."""
    if record["schema_version"] != 1 or any(
        kind(item["checkpoint"]) == "publication.commit" for item in record["items"]
    ):
        return "", refusal
    remote, ref = _upstream_config(project)
    branch, reviewed = record["source_branch"], record["base_head"]
    if not remote or ref != f"refs/heads/{branch}" or not any(
        item["checkpoint"] == PUSH and item["state"] == "observed"
        and item.get("observation") == f"{remote} {ref} is {reviewed}"
        for item in record["items"]
    ):
        return "", refusal
    return observe_merged_pull_request(
        project, remote, branch, reviewed, checkpoint.partition("/")[2], _git, observation_path, refusal,
    )


def _closeout(project, evidence, keep_reason):
    from agent_published_checkout import retire_published_checkout

    record, problem = _load(evidence)
    has_owed = bool(outstanding(project, evidence, declared_deferrable(project, evidence))) if record else False
    proof = record.get("default_push_retirement") if record else None
    has_debt = bool(retirement_debt(project, record)) if (record and proof) else False
    primary_root = str(primary_checkout(project)) if (record and proof and has_debt) else ""
    proof_root = proof["root"] if isinstance(proof, dict) and type(proof.get("root")) is str else None
    proof_remote = proof["remote"] if isinstance(proof, dict) and type(proof.get("remote")) is str else None
    proof_ref = proof["ref"] if isinstance(proof, dict) and type(proof.get("ref")) is str else None
    if not record or has_owed:
        fb = {"action": "refuse", "message": f"settle all publication items before closeout ({problem or 'pending'})",
              "normalized_reason": None, "tracking_ref": None}
    elif not proof or not has_debt:
        fb = {"action": "noop", "message": "", "normalized_reason": None, "tracking_ref": None}
    elif primary_root != proof_root:
        fb = {"action": "refuse", "message": "publication closeout requires the bound repository and checkout",
              "normalized_reason": None, "tracking_ref": None}
    elif keep_reason is not None:
        cleaned = " ".join(keep_reason.split())
        if not cleaned or len(cleaned) > 300:
            fb = {"action": "refuse", "message": "specify a concrete preservation reason of up to 300 characters",
                  "normalized_reason": None, "tracking_ref": None}
        else:
            fb = {"action": "record_keep_reason", "message": "", "normalized_reason": cleaned, "tracking_ref": None}
    else:
        tracking = f'refs/remotes/{proof_remote}/{proof_ref.removeprefix("refs/heads/")}'
        fb = {"action": "retire", "message": "", "normalized_reason": None, "tracking_ref": tracking}
    decision = _closeout_policy("closeout", {
        "record_present": record is not None, "record_problem": problem, "has_outstanding": has_owed,
        "has_proof": proof is not None, "has_retirement_debt": has_debt, "primary_root": primary_root,
        "proof_root": proof_root, "keep_reason": keep_reason,
        "proof_remote": proof_remote, "proof_ref": proof_ref,
    }, fb)
    if decision["action"] == "refuse":
        return decision["message"]
    if decision["action"] == "noop":
        return ""
    if decision["action"] == "record_keep_reason":
        proof["keep_reason"] = decision["normalized_reason"]
        return _store_observation(evidence, record)
    try:
        retire_published_checkout(Path(proof["root"]), project, record["source_branch"],
                                  proof, decision["tracking_ref"], lambda: _bound_destination(project, proof))
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        return f'{record["source_branch"]} retained: {error}'
    return ""


def main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("action", choices=("settle", "status", "closeout"))
    parser.add_argument("--run")
    parser.add_argument("--project", type=Path)
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--checkpoint", default="")
    parser.add_argument("--observation-file", type=Path)
    parser.add_argument("--keep-reason")
    args = parser.parse_args(argv)
    cli_check = _validate_cli_policy(args.action, args.run, args.project, args.evidence, args.keep_reason)
    if not cli_check["valid"]:
        parser.error(cli_check["error"])
    if args.run is not None:
        from agent_runtime_session import completed_session_evidence, runtime_session

        args.project = Path.cwd().resolve()
        args.evidence = args.project / ".moru" / "runs" / args.run / "preflight.json"
        bound = completed_session_evidence(args.project, runtime_session())
        if not any(path.resolve() == args.evidence for path in bound):
            parser.error("run is not completed in this checkout and session")
        if args.observation_file and not args.observation_file.is_file():
            parser.error("provider observation must be a regular file")
        preflight = json.loads(args.evidence.read_text(encoding="utf-8"))
        declared = [item.get("checkpoint") for item in declared_deferrable(args.project, args.evidence)
                    if isinstance(item, dict) and type(item.get("checkpoint")) is str]
        effect = admitted_effect(preflight)
        cp_kind = kind(args.checkpoint)
        if args.checkpoint not in declared:
            run_err = "checkpoint was not deferred by this run"
        elif effect != "external_write" or cp_kind not in ("publication.push", PULL_REQUEST):
            run_err = "external publication observation requires admitted external_write"
        else:
            run_err = ""
        run_adm = _admission_policy("settle_run", {
            "checkpoint": args.checkpoint, "declared_checkpoints": declared, "admitted_effect": effect,
        }, {"allowed": not run_err, "error": run_err, "kind": cp_kind})
        if not run_adm["allowed"]:
            parser.error(run_adm["error"])
    if args.action == "status":
        print(pending_reason(args.project, args.evidence) or "no pending publication")
        return 0
    from agent_registry_read import completed_evidence_binding

    project, evidence = args.project.resolve(), args.evidence.resolve()
    if not completed_evidence_binding(project, evidence):
        failure = "publication settlement requires an exact completed run for this project"
    elif args.action == "closeout":
        try:
            from agent_runtime_session import completed_session_evidence, runtime_session

            effect = admitted_effect(json.loads(evidence.read_text(encoding="utf-8")))
            own = evidence in completed_session_evidence(project, runtime_session())
            co_ok = own and effect == "external_write"
            co_adm = _admission_policy("closeout_session", {
                "own_session": own, "admitted_effect": effect,
            }, {"allowed": co_ok,
                "error": "" if co_ok else "publication closeout requires this session's completed external_write run"})
            failure = _closeout(project, evidence, args.keep_reason) if co_adm["allowed"] else co_adm["error"]
        except (ValueError, OSError, KeyError, TypeError) as error:
            failure = f"invalid publication closeout evidence ({type(error).__name__})"
        print(f"FAIL publication closeout: {failure}" if failure else "publication closeout recorded")
        return 2 if failure else 0
    else:
        cp_kind = kind(args.checkpoint)
        allowed = PUBLICATION_CHECKPOINTS.get(cp_kind)
        try:
            effect = admitted_effect(json.loads(evidence.read_text(encoding="utf-8")))
        except (OSError, ValueError, AttributeError, TypeError):
            effect = ""
        st_ok = bool(allowed) and EFFECT_RANK.get(effect, -1) >= EFFECT_RANK[allowed]
        st_adm = _admission_policy("settle", {
            "checkpoint": args.checkpoint, "admitted_effect": effect,
        }, {"allowed": st_ok,
            "error": "" if st_ok else "publication checkpoint is outside the run's admitted effect",
            "kind": cp_kind})
        failure = settle(project, evidence, args.checkpoint, args.observation_file) if st_adm["allowed"] else st_adm["error"]
    print(f"FAIL publication settle: {failure}" if failure else "publication observation recorded")
    return 2 if failure else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
