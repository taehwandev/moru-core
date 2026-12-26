"""Content-free state and persistence primitives for execution capsules."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, BinaryIO, Callable

from agent_continuation_outbound import assert_no_continuation_outbound
from agent_directory_fingerprint import directory_state
from agent_worktree_fingerprint import (
    capture_worktree_state,
    git_output,
    worktree_signature,
)
from agent_workspace_policy import is_non_git_workspace
from support.git_read_scope import stable_read, worktree_entry
from agent_state_read import read_json_object
from support.native_probe_transport import NativeProbe


SCHEMA_VERSION = 4
PREFLIGHT_SNAPSHOT_SCHEMA_VERSION = 1
CAPSULE_FILENAME = "execution-capsule.json"
MAX_GIT_STATE_ATTEMPTS = 2
REUSE_POLICY = {
    "condition": "ready_and_valid",
    "gate_effect": "none",
    "ledger_owner": "parent",
    "worker_may_skip": ["route", "preflight"],
    "worker_may_reuse": ["required-doc-manifest"],
}


def capsule_path_for_evidence(evidence_path: Path) -> Path:
    if evidence_path.name == "preflight.json":
        return evidence_path.parent / CAPSULE_FILENAME
    return evidence_path.parent / f"{evidence_path.stem}-{CAPSULE_FILENAME}"


def file_hash_record(path: Path) -> dict[str, str]:
    return {"filename": path.name, "sha256": sha256_file(path)}


def doc_hash_record(relative: str, path: Path) -> dict[str, Any]:
    digest, size = _sha256_and_size(path)
    return {
        "path": relative,
        "size_bytes": size,
        "sha256": digest,
    }


def contained_doc_path(rules: Path, relative: str) -> Path:
    candidate = (rules / relative).resolve()
    try:
        candidate.relative_to(rules)
    except ValueError as error:
        raise ValueError(f"required doc escapes rules root: {relative}") from error
    return candidate


def git_state(
    path: Path,
    recorded: dict[str, str] | None = None,
    *,
    paths: Sequence[str] | None = None,
) -> dict[str, str]:
    """Capture Git state, reusing a strong fingerprint only while safely current.

    Inside a hook's Git read scope the answer observed earlier in the same
    worktree epoch stands in for a repeated read: a recorded state is returned
    when it matches the HEAD and signature already observed, and a strong
    capture from this epoch answers every other caller. Only a strong capture
    is ever handed to a caller that offered no record, so a caller refusing
    signature-based reuse still receives content-derived identity.
    """

    scoped = tuple(item for item in (str(p).strip() for p in (paths or ())) if item)
    key = ("git_state", str(path.resolve()), scoped) if scoped else ("git_state", str(path.resolve()))
    memo = worktree_entry(key)
    if memo is None:
        return _capture_git_state(path, recorded, paths=scoped or None)[0]
    strong = memo.get("strong")
    observed = (
        (strong["head"], strong["worktree_signature"]) if strong else memo.get("observed")
    )
    reusable = _is_reusable_git_state(recorded)
    if observed is not None and reusable and (recorded["head"], recorded["worktree_signature"]) == observed:
        action = "reuse_recorded"
    elif strong is not None:
        action = "reuse_strong"
    else:
        action = "capture"
    decision = exact_capsule_policy("capsule-state-policy", {
        "mode": "git_state_epoch",
        "recorded": recorded,
        "has_strong": strong is not None,
        "observed_head": observed[0] if observed is not None else None,
        "observed_signature": observed[1] if observed is not None else None,
    }, {"recorded_reusable": reusable, "action": action})
    if decision["action"] == "reuse_recorded":
        return dict(recorded)
    if decision["action"] == "reuse_strong":
        return dict(strong)
    state, reused = _capture_git_state(path, recorded, paths=scoped or None)
    if reused:
        memo["observed"] = (state["head"], state["worktree_signature"])
    else:
        memo["strong"] = dict(state)
    return state


def observed_git_state(path: Path) -> tuple[str, str] | None:
    """HEAD and worktree signature already observed in this epoch, if any."""

    memo = worktree_entry(("git_state", str(path.resolve())))
    if not memo:
        return None
    strong = memo.get("strong")
    return (strong["head"], strong["worktree_signature"]) if strong else memo.get("observed")


def _capture_git_state(
    path: Path,
    recorded: dict[str, str] | None,
    *,
    paths: Sequence[str] | None = None,
) -> tuple[dict[str, str], bool]:
    """Read Git state; the flag says whether the recorded state was reused."""

    for _attempt in range(MAX_GIT_STATE_ATTEMPTS):
        head = git_output(path, "rev-parse", "--verify", "HEAD").strip()
        if (
            _is_reusable_git_state(recorded)
            and recorded["head"] == head
            and recorded["worktree_signature"]
            == (worktree_signature(path, paths=paths) if paths else worktree_signature(path))
        ):
            if git_output(path, "rev-parse", "--verify", "HEAD").strip() == head:
                return dict(recorded), True
            continue

        snapshot = capture_worktree_state(path, paths=paths) if paths else capture_worktree_state(path)
        if git_output(path, "rev-parse", "--verify", "HEAD").strip() == head:
            return {
                "head": head,
                "worktree_fingerprint": snapshot.fingerprint,
                "worktree_signature": snapshot.signature,
            }, False
    raise RuntimeError("git HEAD changed during execution-capsule state capture")


def git_repository_root(path: Path) -> Path:
    """Return the canonical top-level repository for a path.

    Capsule callers frequently receive a project root and a rules root that
    are different directories inside the same checkout.  They still describe
    one mutable worktree, so callers must not stream its fingerprint twice.
    A checkout's top level cannot move while one hook runs, so a Git read
    scope answers it once per path.
    """

    return stable_read(
        ("show-toplevel", str(path.absolute())),
        lambda: Path(git_output(path, "rev-parse", "--show-toplevel").strip()).resolve(),
    )


def git_states_for_paths(
    project: Path,
    rules: Path,
    *,
    project_record: dict[str, str] | None = None,
    rules_record: dict[str, str] | None = None,
    project_paths: Sequence[str] | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Capture project/rules state, supporting non-Git runtime roots."""

    project = project.resolve()
    rules = rules.resolve()
    raw_paths = [str(p) for p in project_paths] if project_paths is not None else None
    norm_paths = [item for item in (p.strip() for p in (raw_paths or ())) if item]
    project_root = _git_repository_root_or_none(project)
    same_path = project == rules
    rules_root = project_root if same_path else _git_repository_root_or_none(rules)
    same_git_root = project_root is not None and project_root == rules_root
    records_equal = project_record == rules_record
    if same_path:
        p_kind = "git" if project_root is not None else "directory"
        ref_plan = {
            "normalized_paths": norm_paths,
            "strategy": "shared_git" if project_root is not None else "shared_dir",
            "shared_record_mode": "project_record",
            "project_kind": p_kind,
            "rules_kind": p_kind,
        }
    elif same_git_root:
        ref_plan = {
            "normalized_paths": norm_paths,
            "strategy": "shared_git",
            "shared_record_mode": "equal_only" if records_equal else "none",
            "project_kind": "git",
            "rules_kind": "git",
        }
    else:
        ref_plan = {
            "normalized_paths": norm_paths,
            "strategy": "split",
            "shared_record_mode": "none",
            "project_kind": "git" if project_root is not None else "directory",
            "rules_kind": "git" if rules_root is not None else "directory",
        }
    plan = exact_capsule_policy("capsule-state-policy", {
        "mode": "root_capture_plan", "same_path": same_path,
        "project_is_git": project_root is not None,
        "rules_is_git": None if same_path else (rules_root is not None),
        "same_git_root": same_git_root, "records_equal": records_equal,
        "project_paths": raw_paths,
    }, ref_plan)
    scoped = tuple(plan["normalized_paths"]) or None
    if plan["strategy"] == "shared_git":
        shared_rec = (
            project_record if plan["shared_record_mode"] in ("project_record", "equal_only") else None
        )
        shared_state = git_state(project, shared_rec, paths=scoped) if scoped else git_state(project, shared_rec)
        return shared_state, shared_state
    if plan["strategy"] == "shared_dir":
        shared_state = directory_state(project, project_record)
        return shared_state, shared_state
    return (
        (git_state(project, project_record, paths=scoped) if scoped else git_state(project, project_record))
        if plan["project_kind"] == "git" else directory_state(project, project_record),
        git_state(rules, rules_record) if plan["rules_kind"] == "git" else directory_state(rules, rules_record),
    )


class RootUnavailableError(FileNotFoundError):
    """A project or rules root that no longer exists, e.g. a removed worktree."""


def _git_repository_root_or_none(path: Path) -> Path | None:
    # Git runs with the root as its working directory, so a deleted root
    # surfaces as a bare FileNotFoundError from process creation. Name it, so
    # a caller scanning many runs can mark this one instead of failing all.
    if not path.is_dir():
        raise RootUnavailableError(f"root directory is unavailable: {path}")
    try:
        return git_repository_root(path)
    except OSError as error:
        if path.is_dir():
            raise
        raise RootUnavailableError(f"root directory is unavailable: {path}") from error
    except RuntimeError:
        if is_non_git_workspace(path):
            return None
        raise


def _is_reusable_git_state(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == {"head", "worktree_fingerprint", "worktree_signature"}
        and isinstance(value.get("head"), str)
        and bool(value["head"])
        and is_sha256(value.get("worktree_fingerprint"))
        and is_sha256(value.get("worktree_signature"))
    )


def sha256_file(path: Path) -> str:
    return _sha256_and_size(path)[0]


def is_sha256(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _capsule_probe_json(value: Any, depth: int = 0) -> bool:
    if depth == 64:
        return False
    if type(value) is dict:
        return all(type(key) is str and _capsule_probe_json(item, depth + 1) for key, item in value.items())
    if type(value) is list:
        return all(_capsule_probe_json(item, depth + 1) for item in value)
    return value is None or type(value) in (bool, int, str)


def native_capsule_probe(operation: str, payload: dict[str, Any]) -> dict | None:
    if not NativeProbe.available() or not _capsule_probe_json(payload):
        return None
    return NativeProbe.request("--completion-probe", operation, payload)


def _same_capsule_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(
            k in right and _same_capsule_json(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_capsule_json(a, b) for a, b in zip(left, right))
    return left == right


def exact_capsule_policy(
    operation: str,
    payload: dict[str, Any],
    fallback: dict[str, Any],
) -> dict[str, Any]:
    reply = native_capsule_probe(operation, payload)
    return reply if isinstance(reply, dict) and _same_capsule_json(reply, fallback) else fallback


def _native_binding(kind: str, payload: dict[str, Any]) -> str | None:
    result = native_capsule_probe("capsule-binding", {"kind": kind, "record": payload})
    digest = result.get("sha256") if result is not None else None
    return digest if is_sha256(digest) else None


def execution_capsule_binding_fingerprint(capsule: dict[str, Any]) -> str | None:
    """Return the stable route/doc identity that gate evidence may reference.

    A finish check runs after implementation, so mutable worktree and ledger
    hashes cannot participate in an evidence binding.  This deliberately uses
    only the preflight, route, and required-document snapshot captured before
    work began.
    """

    required = (
        "schema_version",
        "phase",
        "route_fingerprint",
        "request_fingerprint",
        "preflight_evidence",
        "required_docs",
        "reuse_policy",
    )
    if any(field not in capsule for field in required):
        return None
    if capsule.get("phase") != "ready":
        return None
    payload = {field: capsule[field] for field in required}
    native = _native_binding("capsule", payload)
    if native is not None:
        return native
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def preflight_snapshot_binding_fingerprint(snapshot: dict[str, Any]) -> str | None:
    """Return the immutable parent-start binding when no worker is handed off.

    A simple serial task has no reason to create an execution capsule.  Its
    gate evidence still needs one stable, content-free pre-edit binding, so the
    parent preflight snapshot carries the route/request/document identity until
    a later handoff replaces it with a ready execution capsule.
    """

    required = (
        "schema_version",
        "route_fingerprint",
        "request_fingerprint",
        "required_docs",
    )
    if any(field not in snapshot for field in required):
        return None
    if snapshot.get("schema_version") != PREFLIGHT_SNAPSHOT_SCHEMA_VERSION:
        return None
    payload = {field: snapshot[field] for field in required}
    native = _native_binding("preflight", payload)
    if native is not None:
        return native
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def write_native_capsule(path: Path, operation: str, fields: dict[str, Any]) -> dict | None:
    eligible = path.name == CAPSULE_FILENAME and path.parent.parent.name == "runs"
    admitted = exact_capsule_policy("capsule-state-policy", {
        "mode": "native_io_admit", "submode": "path_eligible",
        "filename": path.name, "grandparent_name": path.parent.parent.name,
    }, {"eligible": eligible})["eligible"]
    if not admitted:
        return None
    temporary = uuid.uuid4().hex
    result = native_capsule_probe(operation, {
        "path": str(path), "temporary": temporary, **fields,
    })
    if result is None:
        return None
    error = result.get("errno") if isinstance(result, dict) else None
    if operation == "capsule-replace":
        ok = isinstance(result, dict) and set(result) == {"errno"} and error is None
    elif operation == "capsule-refresh":
        ok = (isinstance(result, dict) and set(result) == {"errno", "record"}
              and error is None and type(result.get("record")) is dict)
    else:
        ok = isinstance(result, dict) and "errno" in result and error is None
    if ok:
        ref_verdict: dict[str, Any] = {"outcome": "ok", "errno": None}
    elif isinstance(result, dict) and set(result) == {"errno"} and type(error) is int and 0 < error < 4096:
        ref_verdict = {"outcome": "errno", "errno": error}
    else:
        ref_verdict = {"outcome": "indeterminate", "errno": None}
    verdict = (
        exact_capsule_policy("capsule-state-policy", {
            "mode": "native_io_admit", "submode": "write_reply",
            "operation": operation, "reply": result,
        }, ref_verdict)
        if operation in {"capsule-replace", "capsule-refresh"} else ref_verdict
    )
    if verdict["outcome"] == "ok":
        return result
    if verdict["outcome"] == "errno":
        code = verdict["errno"]
        raise OSError(code, os.strerror(code), str(path))
    label = "refresh" if operation == "capsule-refresh" else "replacement"
    raise OSError(f"native execution capsule {label} outcome could not be determined")


def atomic_write_json(path: Path, payload: dict[str, Any], *,
                      write_payload: Callable[[dict[str, Any], BinaryIO], bool] | None = None,
                      native_capsule: bool = False) -> None:
    assert_no_continuation_outbound(
        {"path": path, "payload": payload},
        boundary="artifact",
    )
    if path.parent.is_symlink():
        raise OSError(f"Symbolic link detected in directory: {path.parent}")

    path.parent.mkdir(parents=True, exist_ok=True)
    if native_capsule:
        result = write_native_capsule(path, "capsule-replace", {"record": payload})
        if result is not None:
            if set(result) != {"errno"}:
                raise OSError("native execution capsule replacement outcome could not be determined")
            return
    # The state already lives below an ignored/private runtime directory.
    # Keeping the sibling temporary file non-hidden preserves atomic replace
    # while remaining writable in sandboxes that reject newly created hidden
    # entries outside their primary workspace root.
    temporary_path = path.parent / f"{path.name}.{uuid.uuid4().hex}.tmp"
    temporary_owned = False
    try:
        if write_payload is None:
            encoded = _encoded_json(payload)
            temporary_owned = True
            temporary_path.write_bytes(encoded)
        else:
            descriptor = os.open(temporary_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            temporary_owned = True
            with os.fdopen(descriptor, "wb") as output:
                if not write_payload(payload, output):
                    output.seek(0)
                    output.truncate()
                    output.write(_encoded_json(payload))
        try:
            os.chmod(temporary_path, 0o600)
        except OSError:
            pass
        temporary_path.replace(path)
    except BaseException:
        try:
            if temporary_owned and temporary_path.exists():
                temporary_path.unlink()
        except OSError:
            pass
        raise


def _encoded_json(payload: dict[str, Any]) -> bytes:
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _sha256_and_size(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size
