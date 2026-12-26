"""Run-bound evidence that the Review Hook actually completed."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from agent_execution_capsule_state import (
    atomic_write_json,
    doc_hash_record,
    file_hash_record,
    git_states_for_paths,
    is_sha256,
    read_json_object,
)
from agent_worktree_fingerprint import git_output
from agent_review_commit_range import split_integrated_paths
from agent_route_state import route_fingerprint
from agent_review_rules_inputs import review_rules_digests
from agent_evidence_inputs import EvidenceInputs
from agent_review_scope_inputs import scoped_review_digest
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe


SCHEMA_VERSION = 3
REVIEW_HOOK_GATE = "review hook"
LOCAL_AGENT_CONFIG_PATHS = frozenset(
    {
        ".claude/settings.json",
        ".claude/settings.local.json",
        ".codex/config.toml",
        ".codex/hooks.json",
    }
)


def _project_evidence_relative(project: Path, evidence_path: Path) -> str:
    """Bind evidence under this checkout's selected state directory."""
    try:
        return evidence_path.resolve().relative_to(
            project_state_dir_target(project.resolve()).resolve()
        ).as_posix()
    except ValueError:
        raise ValueError("review attestation evidence path must be inside the review project state root")


class ReviewAttestation:
    """Create and verify the hook-owned review result for one evidence file."""

    @staticmethod
    def path(evidence_path: Path) -> Path:
        if evidence_path.name == "preflight.json":
            return evidence_path.with_name("review-attestation.json")
        return evidence_path.with_name(f"{evidence_path.stem}-review-attestation.json")

    @staticmethod
    def archive_dir(evidence_path: Path) -> Path:
        return ReviewAttestation.path(evidence_path).with_suffix("")

    @staticmethod
    def local_config_subject(project: Path, review_paths: list[str]) -> dict[str, Any]:
        """Snapshot an explicit allowlisted ignored agent-local boundary."""

        return _local_config_subject(project, review_paths)

    @staticmethod
    def record(
        *,
        project: Path,
        rules: Path,
        evidence_path: Path,
        preflight: dict[str, Any],
        review_scope: str,
        review_paths: list[str],
        changed_path_count: int,
        checks: dict[str, Any],
        review_subject: dict[str, Any] | None = None, git_records: Any = None,
    ) -> dict[str, Any]:
        """Atomically bind one successful review to its exact current bytes."""

        scope = review_scope.strip()
        paths = [str(path).strip() for path in review_paths]
        run_id, vibeguard, subject, paths_fp, subject_fp = _prepare_record_inputs(
            scope, paths, changed_path_count, preflight, checks, review_subject
        )

        project = project.resolve()
        rules = rules.resolve()
        evidence_path = evidence_path.resolve()
        _verify_subject_scope(project, subject, scope, paths, changed_path_count)
        relative = _project_evidence_relative(project, evidence_path)
        project_git, rules_git = _review_git_states(project, rules, git_records, scope, paths)
        required_docs = set((preflight.get("route") or {}).get("required_docs") or [])
        rules_inputs, protected = review_rules_digests(project, rules, required_docs)
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "status": "SUCCESS",
            "agent_run_id": run_id,
            "preflight_evidence": {
                "path": relative,
                "sha256": file_hash_record(evidence_path)["sha256"],
            },
            "route_fingerprint": route_fingerprint(preflight.get("route") or {}),
            "project_git": project_git,
            "rules_git": rules_git,
            **({"rules_inputs": rules_inputs} if rules_inputs else {}),
            **({"protected_rules_inputs": protected} if protected else {}),
            "review_scope": scope,
            "review_paths": paths,
            "review_paths_fingerprint": paths_fp,
            "review_subject": subject,
            "review_subject_fingerprint": subject_fp,
            "changed_path_count": changed_path_count,
            "checks": {
                "review_outcome": "pass",
                "workflow_validate": 0,
                "diff_check": 0,
                "vibeguard": str(vibeguard.get("overall") or ""),
                "worktree_unchanged": True,
            },
        }
        _complete_review_record(payload, checks, project, rules)
        _archive_review(evidence_path, payload)
        atomic_write_json(ReviewAttestation.path(evidence_path), payload)
        return payload

    @staticmethod
    def ledger_fields(attestation: dict[str, Any]) -> dict[str, str]:
        return _ledger_fields(attestation)

    @staticmethod
    def failures(
        *,
        project: Path,
        rules: Path,
        evidence_path: Path,
        route: dict[str, Any],
        ledger_fields: dict[str, str],
        ledger_source: str,
        attestation: dict[str, Any] | None = None,
    ) -> list[str]:
        """Return why the latest ledger success lacks a current real review."""

        return _attestation_failures(
            project=project,
            rules=rules,
            evidence_path=evidence_path,
            route=route,
            ledger_fields=ledger_fields,
            ledger_source=ledger_source,
            record=attestation,
        )


def _archive_review(evidence: Path, payload: dict) -> None:
    archive = ReviewAttestation.archive_dir(evidence) / f"{payload['attestation_id']}.json"
    if archive.exists():
        if read_json_object(archive) != payload:
            raise ValueError("review attestation archive integrity does not match")
    else:
        atomic_write_json(archive, payload)


def _complete_review_record(payload: dict, checks: dict, project: Path, rules: Path) -> None:
    """Finish the scoped identity and integrity fields before atomic storage."""
    if checks.get("review_checks") is not None:
        payload["review_checks"] = dict(checks["review_checks"])
    if (payload["review_subject"]["kind"] == "working-tree"
            and payload["review_scope"].startswith("pathspec:")
            and payload["review_paths"] and payload["changed_path_count"]):
        inputs = scoped_review_digest(project, payload["review_paths"], include_index=True)
        if checks.get("scoped_review_inputs", inputs) != inputs:
            raise ValueError("reviewed scoped inputs changed before attestation")
        payload["project_inputs"] = inputs
        if project == rules:
            payload["rules_inputs"] = EvidenceInputs.capture(rules, [])
    native_id = _native_project_attestation_id(payload)
    payload["attestation_id"] = native_id if native_id is not None else _attestation_id(payload)
    if "review_checks" in payload and _record_shape_failures(payload):
        raise ValueError("review hook check provenance is invalid")


def _ledger_fields(attestation: dict[str, Any]) -> dict[str, str]:
    native = _native_ledger_fields(attestation)
    if native is not None:
        return native
    fields = {
        "review_attestation": str(attestation.get("attestation_id") or ""),
        "review_scope": str(attestation.get("review_scope") or ""),
        "review_paths_fingerprint": str(attestation.get("review_paths_fingerprint") or ""),
        "changed_path_count": str(attestation.get("changed_path_count", "")),
    }
    subject_fingerprint = str(attestation.get("review_subject_fingerprint") or "")
    if subject_fingerprint:
        fields["review_subject_fingerprint"] = subject_fingerprint
    return fields


def _native_attestation_projection(payload: dict[str, Any]) -> dict[str, Any] | None:
    if not NativeProbe.available():
        return None
    reply = NativeProbe.request("--completion-probe", "hook-review-attestation-projection", payload)
    return reply if type(reply) is dict else None


def _native_ledger_fields(attestation: dict[str, Any]) -> dict[str, str] | None:
    if not isinstance(attestation, dict):
        return None
    count = attestation.get("changed_path_count")
    if count is not None and not (type(count) is int or type(count) is str):
        return None
    for key in ("attestation_id", "review_scope", "review_paths_fingerprint", "review_subject_fingerprint"):
        val = attestation.get(key)
        if val is not None and type(val) is not str:
            return None
    reply = _native_attestation_projection({"kind": "ledger_fields", "attestation": attestation})
    if reply is None or set(reply) != {"fields"} or type(reply["fields"]) is not dict:
        return None
    fields = reply["fields"]
    subject_fp = str(attestation.get("review_subject_fingerprint") or "")
    expected_keys = {"review_attestation", "review_scope", "review_paths_fingerprint", "changed_path_count"}
    if subject_fp:
        expected_keys.add("review_subject_fingerprint")
    if (
        set(fields) == expected_keys
        and all(type(v) is str for v in fields.values())
        and fields["review_attestation"] == str(attestation.get("attestation_id") or "")
        and fields["review_scope"] == str(attestation.get("review_scope") or "")
        and fields["review_paths_fingerprint"] == str(attestation.get("review_paths_fingerprint") or "")
        and fields["changed_path_count"] == str(attestation.get("changed_path_count", ""))
        and (not subject_fp or fields.get("review_subject_fingerprint") == subject_fp)
    ):
        return fields
    return None


def _native_project_attestation_id(payload: dict[str, Any]) -> str | None:
    if not NativeProbe.available() or len(payload.get("review_paths") or []) > 4096:
        return None
    reply = _native_attestation_projection({
        "kind": "project_attestation_payload",
        "agent_run_id": payload["agent_run_id"],
        "preflight_evidence": payload["preflight_evidence"],
        "route_fingerprint": payload["route_fingerprint"],
        "project_git": payload["project_git"],
        "rules_git": payload["rules_git"],
        "rules_inputs": payload.get("rules_inputs"),
        "protected_rules_inputs": payload.get("protected_rules_inputs"),
        "review_checks": payload.get("review_checks"),
        "project_inputs": payload.get("project_inputs"),
        "review_scope": payload["review_scope"],
        "review_paths": payload["review_paths"],
        "review_paths_fingerprint": payload["review_paths_fingerprint"],
        "review_subject": payload["review_subject"],
        "review_subject_fingerprint": payload["review_subject_fingerprint"],
        "changed_path_count": payload["changed_path_count"],
        "vibeguard_overall": str((payload.get("checks") or {}).get("vibeguard") or ""),
    })
    if (
        reply is not None
        and set(reply) == {"payload", "attestation_id"}
        and type(reply["payload"]) is dict
        and is_sha256(reply["attestation_id"])
        and reply["payload"].get("attestation_id") == reply["attestation_id"]
        and reply["payload"] == {**payload, "attestation_id": reply["attestation_id"]}
        and reply["attestation_id"] == _attestation_id(payload)
    ):
        return reply["attestation_id"]
    return None


def _validate_record_inputs(
    scope: str,
    paths: list[str],
    changed_path_count: int,
    preflight: dict[str, Any],
    checks: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    """Reject a record call whose inputs cannot describe one passed review."""

    if not scope or any(not path for path in paths) or len(paths) != len(set(paths)):
        raise ValueError("review attestation requires one exact normalized review scope")
    if changed_path_count < 0:
        raise ValueError("review attestation changed path count cannot be negative")
    run_id = str(preflight.get("agent_run_id") or "").strip()
    if not run_id:
        raise ValueError("review attestation requires a bound agent run id")
    outcome = str(checks.get("review_outcome") or "").strip().lower()
    # A read-only review's reported findings are its result; the attested
    # hook checks below still had to pass. Such a run admits no publication.
    if outcome != "pass" and not (outcome == "findings" and checks.get("reported_findings") is True):
        raise ValueError("review attestation requires review outcome pass")
    if (checks.get("workflow_validate") or {}).get("returncode") != 0:
        raise ValueError("review attestation requires successful workflow validation")
    if (checks.get("diff_check") or {}).get("returncode") != 0:
        raise ValueError("review attestation requires successful diff check")
    vibeguard = checks.get("vibeguard") or {}
    if vibeguard.get("returncode") != 0:
        raise ValueError("review attestation requires successful VibeGuard execution")
    return run_id, vibeguard


def _verify_subject_scope(
    project: Path,
    subject: dict[str, Any],
    scope: str,
    paths: list[str],
    changed_path_count: int,
) -> None:
    """Bind a non-working-tree subject to the exact bytes the scope names."""

    kind = subject.get("kind")
    if kind == "commit-range":
        expected_scope = f"commit-range: {subject['base_sha']}..{subject['head_sha']}"
        committed_paths = _commit_subject_paths(project, subject) if scope == expected_scope else []
        reply = _native_attestation_projection({
            "kind": "verify_subject_scope", "subject": subject, "scope": scope,
            "paths": paths, "changed_path_count": changed_path_count,
            "committed_paths": committed_paths, "current_subject": None,
        })
        if reply is not None:
            if set(reply) == {"ok", "error"} and reply["ok"] is False and type(reply["error"]) is str and reply["error"].startswith("review attestation "):
                raise ValueError(reply["error"])
            if reply == {"ok": True} and scope == expected_scope and paths == committed_paths and changed_path_count == len(committed_paths):
                return
        if scope != expected_scope:
            raise ValueError("review attestation commit range scope does not match its SHAs")
        if paths != committed_paths or changed_path_count != len(committed_paths):
            raise ValueError(
                "review attestation commit range paths do not match the exact Git diff"
            )
    elif kind == "local-config":
        expected_scope = "local-config: " + ", ".join(paths)
        current_subject = _local_config_subject(project, paths) if scope == expected_scope else {}
        reply = _native_attestation_projection({
            "kind": "verify_subject_scope", "subject": subject, "scope": scope,
            "paths": paths, "changed_path_count": changed_path_count,
            "committed_paths": [], "current_subject": current_subject,
        })
        if reply is not None:
            if set(reply) == {"ok", "error"} and reply["ok"] is False and type(reply["error"]) is str and reply["error"].startswith("review attestation "):
                raise ValueError(reply["error"])
            if reply == {"ok": True} and scope == expected_scope and subject == current_subject and changed_path_count == len(paths):
                return
        if scope != expected_scope:
            raise ValueError("review attestation local config scope does not match its paths")
        if subject != current_subject or changed_path_count != len(paths):
            raise ValueError(
                "review attestation local config subject does not match current file bytes"
            )


def _attestation_failures(
    *,
    project: Path,
    rules: Path,
    evidence_path: Path,
    route: dict[str, Any],
    ledger_fields: dict[str, str],
    ledger_source: str,
    record: dict[str, Any] | None = None,
) -> list[str]:
    if record is None:
        record = read_json_object(ReviewAttestation.path(evidence_path.resolve()))
    if not record or record.get("invalid_json"):
        return ["review hook attestation is missing or invalid"]
    failures = _record_shape_failures(record)
    if failures:
        return failures

    try:
        project = project.resolve()
        rules = rules.resolve()
        evidence_path = evidence_path.resolve()
        expected_path = _project_evidence_relative(project, evidence_path)
        current_evidence = file_hash_record(evidence_path)
        scoped_paths = (
            record.get("review_paths")
            if str(record.get("review_scope") or "").startswith("pathspec:")
            and record.get("review_paths")
            else None
        )
        project_git, rules_git = (
            git_states_for_paths(
                project,
                rules,
                project_record=record["project_git"],
                rules_record=record["rules_git"],
                project_paths=scoped_paths,
            )
            if scoped_paths
            else git_states_for_paths(
                project,
                rules,
                project_record=record["project_git"],
                rules_record=record["rules_git"],
            )
        )
        preflight = read_json_object(evidence_path)
    except (OSError, RuntimeError, TypeError, ValueError):
        failures.extend(_ledger_binding_failures(record, ledger_fields, ledger_source))
        return failures + ["review hook attestation current binding cannot be verified"]

    current = {
        "preflight_evidence": {"path": expected_path, "sha256": current_evidence["sha256"]},
        "route_fingerprint": route_fingerprint(route),
        "agent_run_id": str(preflight.get("agent_run_id") or ""),
    }
    failures.extend(_ledger_binding_failures(record, ledger_fields, ledger_source, current=current))
    failures.extend(_current_subject_failures(project, record))
    try:
        same_project_inputs = bool(record.get("project_inputs")) and scoped_review_digest(
            project, record["review_paths"], include_index=True) == record["project_inputs"]
        current_rules_inputs = protected = None
        if rules_git != record["rules_git"] and record.get("rules_inputs"):
            if rules == project:
                current_rules_inputs = EvidenceInputs.capture(rules, [])
            else:
                current_rules_inputs, protected = review_rules_digests(
                    project, rules, set(route.get("required_docs") or []) if record.get("protected_rules_inputs") else None)
    except (OSError, RuntimeError, TypeError, ValueError):
        same_project_inputs, current_rules_inputs, protected = False, None, None
    if (project_git != record["project_git"] or record.get("project_inputs")) and not same_project_inputs:
        failures.append("review hook attestation project worktree binding is stale")
    same_rules_inputs = (
        rules_git != record["rules_git"] and bool(record.get("rules_inputs"))
        and current_rules_inputs == record["rules_inputs"]
    )
    if rules_git != record["rules_git"] and not same_rules_inputs:
        from agent_execution_capsule_validation import validate_preflight_snapshot
        snapshot = preflight.get("execution_snapshot") or {}
        if (rules != project and preflight.get("rules") == str(rules)
                and current_rules_inputs is not None and protected is not None
                and protected == record.get("protected_rules_inputs")
                and isinstance(snapshot, dict) and snapshot.get("required_docs")
                and project_git == record["project_git"]
                and not validate_preflight_snapshot(snapshot, project, evidence_path, rules, route)):
            print("Warning: shared rules changed since review; using the bound start snapshot.", file=sys.stderr)
        else:
            failures.append("review hook attestation rules worktree binding is stale")
    return list(dict.fromkeys(failures))


def _review_git_states(
    project: Path,
    rules: Path,
    git_records: Any,
    review_scope: str = "",
    review_paths: list[str] | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """The project and rules states to attest, revalidating a fresh capture.

    ``git_records`` is an optional (project, rules) pair the same hook captured
    moments earlier. It is only a hint: ``git_states_for_paths`` reuses a record
    solely while HEAD and the worktree signature still match, and otherwise
    captures both trees afresh. Anything but two dicts is ignored.
    """

    usable = (
        isinstance(git_records, tuple)
        and len(git_records) == 2
        and all(isinstance(record, dict) for record in git_records)
    )
    project_record, rules_record = git_records if usable else (None, None)
    project_paths = review_paths if review_scope.startswith("pathspec:") and review_paths else None
    if project_paths:
        return git_states_for_paths(
            project,
            rules,
            project_record=project_record,
            rules_record=rules_record,
            project_paths=project_paths,
        )
    return git_states_for_paths(
        project, rules, project_record=project_record, rules_record=rules_record
    )


def _paths_fingerprint(paths: list[str]) -> str:
    encoded = json.dumps(paths, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _subject_fingerprint(subject: dict[str, str]) -> str:
    encoded = json.dumps(
        subject,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _normalize_review_subject(subject: dict[str, Any] | None) -> dict[str, Any]:
    if subject is None:
        return {"kind": "working-tree"}
    if subject == {"kind": "working-tree"}:
        return dict(subject)
    if not isinstance(subject, dict):
        raise ValueError("review attestation subject is invalid")
    if subject.get("kind") == "local-config":
        if set(subject) != {"kind", "files"}:
            raise ValueError("review attestation local config subject is invalid")
        files = subject.get("files")
        if not isinstance(files, list) or not files:
            raise ValueError("review attestation local config files are invalid")
        normalized_files: list[dict[str, Any]] = []
        seen_paths: set[str] = set()
        for record in files:
            if not isinstance(record, dict) or set(record) != {
                "path",
                "sha256",
                "size_bytes",
            }:
                raise ValueError("review attestation local config file record is invalid")
            path = record.get("path")
            size = record.get("size_bytes")
            if (
                not isinstance(path, str)
                or path not in LOCAL_AGENT_CONFIG_PATHS
                or path in seen_paths
                or not is_sha256(record.get("sha256"))
                or not isinstance(size, int)
                or size < 0
            ):
                raise ValueError("review attestation local config file record is invalid")
            seen_paths.add(path)
            normalized_files.append(dict(record))
        return {"kind": "local-config", "files": normalized_files}
    if set(subject) != {"kind", "base_sha", "head_sha"}:
        raise ValueError("review attestation subject is invalid")
    if subject.get("kind") != "commit-range":
        raise ValueError("review attestation subject kind is invalid")
    base_sha = str(subject.get("base_sha") or "")
    head_sha = str(subject.get("head_sha") or "")
    if not _is_git_sha(base_sha) or not _is_git_sha(head_sha) or base_sha == head_sha:
        raise ValueError("review attestation commit range SHAs are invalid")
    return {"kind": "commit-range", "base_sha": base_sha, "head_sha": head_sha}


def _commit_subject_paths(project: Path, subject: dict[str, str]) -> list[str]:
    base_sha = subject["base_sha"]
    head_sha = subject["head_sha"]
    for sha in (base_sha, head_sha):
        resolved = git_output(project, "rev-parse", "--verify", f"{sha}^{{commit}}").strip()
        if resolved != sha:
            raise ValueError("review attestation commit object is unavailable")
    git_output(project, "merge-base", "--is-ancestor", base_sha, head_sha)
    output = git_output(
        project,
        "diff",
        "--name-only",
        "-z",
        "--diff-filter=ACDMRTUXB",
        base_sha,
        head_sha,
        "--",
    )
    changed = [path for path in output.split("\0") if path]
    # The review hook attests what the range authored, not what a merge brought
    # in, so this must split the range by the same rule or a merge never matches.
    authored, _integrated = split_integrated_paths(
        project, base_sha, head_sha, changed, _git_result
    )
    return authored


def _git_result(command: list[str], cwd: Path) -> dict[str, Any]:
    """Answer `split_integrated_paths` from `git_output`, which raises on failure."""

    try:
        return {"returncode": 0, "stdout": git_output(cwd, *command[1:])}
    except RuntimeError:
        return {"returncode": 1, "stdout": ""}


def _current_subject_failures(project: Path, record: dict[str, Any]) -> list[str]:
    subject = record.get("review_subject") or {"kind": "working-tree"}
    if subject == {"kind": "working-tree"}:
        return []
    if subject.get("kind") == "local-config":
        try:
            current = _local_config_subject(project, record["review_paths"])
        except (OSError, RuntimeError, TypeError, ValueError):
            return ["review hook attestation local config subject is no longer verifiable"]
        if current != subject:
            return ["review hook attestation local config bytes changed after review"]
        return []
    try:
        paths = _commit_subject_paths(project, subject)
    except (OSError, RuntimeError, TypeError, ValueError):
        return ["review hook attestation commit range is no longer verifiable"]
    if paths != record["review_paths"] or len(paths) != record["changed_path_count"]:
        return ["review hook attestation commit range paths are stale or foreign"]
    return []


def _local_config_subject(project: Path, review_paths: list[str]) -> dict[str, Any]:
    project = project.resolve()
    paths = [str(path).strip() for path in review_paths]
    if not paths or any(not path for path in paths) or len(paths) != len(set(paths)):
        raise ValueError("local config review requires unique explicit paths")

    files: list[dict[str, Any]] = []
    for path in paths:
        normalized = Path(path).as_posix()
        if normalized != path or path not in LOCAL_AGENT_CONFIG_PATHS:
            raise ValueError(f"local config review path is not allowlisted: {path}")
        unresolved = project / path
        if unresolved.is_symlink():
            raise ValueError(f"local config review rejects symlinks: {path}")
        candidate = unresolved.resolve()
        try:
            candidate.relative_to(project)
        except ValueError as error:
            raise ValueError(f"local config review path escapes the project: {path}") from error
        if not candidate.is_file():
            raise ValueError(f"local config review path is not a file: {path}")
        try:
            git_output(project, "check-ignore", "--quiet", "--", path)
        except RuntimeError as error:
            raise ValueError(f"local config review path is not Git-ignored: {path}") from error
        files.append(doc_hash_record(path, candidate))
    return {"kind": "local-config", "files": files}


def _is_git_sha(value: str) -> bool:
    return len(value) in {40, 64} and all(
        character in "0123456789abcdef" for character in value
    )


def _ledger_binding_failures(
    record: dict[str, Any], ledger_fields: dict[str, str], ledger_source: str, *,
    current: dict[str, Any] | None = None,
) -> list[str]:
    fields = ReviewAttestation.ledger_fields(record)
    messages = [
        "review hook attestation integrity does not match",
        "review hook ledger source is not the review hook",
        *(f"review hook attestation {field} does not match the ledger" for field in fields),
    ]
    stale = sum(1 << index for index, (field, value) in enumerate((current or {}).items())
                if record[field] != value)
    live_failures = [f"review hook attestation {label} binding is stale or foreign"
                     for index, label in enumerate(("preflight", "route", "run")) if stale & (1 << index)]
    canonical = _attestation_bytes(record)
    mismatches = [
        record["attestation_id"] != hashlib.sha256(canonical).hexdigest(),
        ledger_source != "review",
        *(ledger_fields.get(field) != expected for field, expected in fields.items()),
    ]
    mask = sum(1 << index for index, mismatch in enumerate(mismatches) if mismatch)
    if NativeProbe.available():
        result = NativeProbe.request("--completion-probe", "review-attestation-binding", {
            "canonical": canonical.decode("ascii"),
            "attestation_id": record["attestation_id"],
            "ledger_source": ledger_source,
            "ledger": [ledger_fields.get(field) for field in fields],
            **({"current": current} if current is not None else {}),
        })
        if (current is not None and type(result) is dict and set(result) == {"mismatches", "stale"}
                and type(result["stale"]) is int and result["stale"] == stale):
            result = {"mismatches": result["mismatches"]}
        if type(result) is dict and set(result) == {"mismatches"}:
            reported = result["mismatches"]
            if type(reported) is int and 0 <= reported < 1 << len(messages):
                # A native rejection can add diagnostics but cannot clear a local mismatch.
                mask |= reported
    return [message for index, message in enumerate(messages) if mask & (1 << index)] + live_failures


def _attestation_id(payload: dict[str, Any]) -> str:
    return hashlib.sha256(_attestation_bytes(payload)).hexdigest()


def _attestation_bytes(payload: dict[str, Any]) -> bytes:
    bounded = {key: value for key, value in payload.items() if key != "attestation_id"}
    return json.dumps(
        bounded,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")


def _prepare_record_inputs(
    scope: str,
    paths: list[str],
    changed_path_count: int,
    preflight: dict[str, Any],
    checks: dict[str, Any],
    review_subject: dict[str, Any] | None,
) -> tuple[str, dict[str, Any], dict[str, Any], str, str]:
    native_inputs = _native_validate_record_inputs(
        scope, paths, changed_path_count, preflight, checks, review_subject
    )
    if native_inputs is not None:
        return native_inputs
    run_id, vibeguard = _validate_record_inputs(scope, paths, changed_path_count, preflight, checks)
    subject = _normalize_review_subject(review_subject)
    return run_id, vibeguard, subject, _paths_fingerprint(paths), _subject_fingerprint(subject)


def _native_validate_record_inputs(
    scope: str,
    paths: list[str],
    changed_path_count: int,
    preflight: dict[str, Any],
    checks: dict[str, Any],
    review_subject: dict[str, Any] | None,
) -> tuple[str, dict[str, Any], dict[str, Any], str, str] | None:
    if not NativeProbe.available() or len(paths) > 4096 or type(changed_path_count) is not int:
        return None
    wf_rc = (checks.get("workflow_validate") or {}).get("returncode")
    diff_rc = (checks.get("diff_check") or {}).get("returncode")
    vibeguard = checks.get("vibeguard") or {}
    vg_rc = vibeguard.get("returncode")
    if any(v is not None and type(v) is not int for v in (wf_rc, diff_rc, vg_rc)):
        return None
    # Older probes use Rust whitespace and omit the JSON escape for DEL.
    run_id = str(preflight.get("agent_run_id") or "").strip()
    if not run_id or any("\x7f" in path for path in paths):
        return None
    reply = NativeProbe.request("--completion-probe", "review-attestation-inputs", {
        "scope": scope,
        "paths": paths,
        "changed_path_count": changed_path_count,
        "run_id": run_id,
        "review_outcome": str(checks.get("review_outcome") or "").strip(),
        "reported_findings": checks.get("reported_findings") is True,
        "workflow_validate_rc": wf_rc,
        "diff_check_rc": diff_rc,
        "vibeguard_rc": vg_rc,
        "review_subject": review_subject,
    })
    if type(reply) is not dict:
        return None
    if set(reply) == {"ok", "error"} and reply["ok"] is False and isinstance(reply["error"], str) and reply["error"].startswith("review attestation "):
        raise ValueError(reply["error"])
    expected = {"ok", "run_id", "subject", "review_paths_fingerprint", "review_subject_fingerprint"}
    if (
        set(reply) == expected
        and reply["ok"] is True
        and reply["run_id"] == run_id
        and isinstance(reply["subject"], dict)
        and is_sha256(reply["review_paths_fingerprint"])
        and is_sha256(reply["review_subject_fingerprint"])
    ):
        return (
            reply["run_id"],
            vibeguard,
            reply["subject"],
            reply["review_paths_fingerprint"],
            reply["review_subject_fingerprint"],
        )
    return None


def _native_record_shape_failures(record: dict[str, Any]) -> list[str] | None:
    if not NativeProbe.available():
        return None
    if any(not isinstance(record.get(key), str) or not record[key].strip()
           for key in ("agent_run_id", "review_scope")):
        return None
    paths = record.get("review_paths")
    if isinstance(paths, list) and any(isinstance(path, str) and "\x7f" in path for path in paths):
        return None
    reply = NativeProbe.request("--completion-probe", "review-attestation-shape", {"record": record})
    if type(reply) is not dict or set(reply) != {"failures"}:
        return None
    failures = reply["failures"]
    if (
        type(failures) is list
        and len(failures) <= 1
        and all(type(item) is str and item.startswith("review hook ") for item in failures)
    ):
        return failures
    return None


def _record_shape_failures(record: dict[str, Any]) -> list[str]:
    native = _native_record_shape_failures(record)
    if native is not None:
        return native
    legacy_keys = {
        "schema_version",
        "status",
        "agent_run_id",
        "preflight_evidence",
        "route_fingerprint",
        "project_git",
        "rules_git",
        "review_scope",
        "review_paths",
        "review_paths_fingerprint",
        "changed_path_count",
        "checks",
        "attestation_id",
    }
    expected_keys = {
        *legacy_keys,
        "review_subject",
        "review_subject_fingerprint",
    }
    schema_version = record.get("schema_version")
    if "project_inputs" in record and schema_version == SCHEMA_VERSION:
        if (not is_sha256(record["project_inputs"]) or not record.get("review_paths")
                or not str(record.get("review_scope", "")).startswith("pathspec:")
                or record.get("review_subject") != {"kind": "working-tree"}):
            return ["review hook scoped inputs are invalid"]
        expected_keys.add("project_inputs")
    if "rules_inputs" in record and schema_version == SCHEMA_VERSION:
        if not is_sha256(record["rules_inputs"]):
            return ["review hook rules inputs are invalid"]
        expected_keys.add("rules_inputs")
    if "protected_rules_inputs" in record and schema_version == SCHEMA_VERSION:
        if not record.get("rules_inputs") or not is_sha256(record["protected_rules_inputs"]):
            return ["review hook protected rules inputs are invalid"]
        expected_keys.add("protected_rules_inputs")
    if schema_version == 1:
        if set(record) != legacy_keys:
            return ["review hook attestation schema fields are invalid"]
        expected_keys = legacy_keys
    if "review_checks" in record and schema_version == SCHEMA_VERSION:
        expected_keys.add("review_checks")
        receipt = record["review_checks"]
        if (
            not isinstance(receipt, dict)
            or set(receipt) != {"snapshot_sha256", "results_sha256", "source_attestation"}
            or not is_sha256(receipt.get("snapshot_sha256"))
            or not is_sha256(receipt.get("results_sha256"))
            or not (receipt.get("source_attestation") == "" or is_sha256(receipt.get("source_attestation")))
        ):
            return ["review hook check provenance is invalid"]
    if set(record) != expected_keys:
        return ["review hook attestation schema fields are invalid"]
    if schema_version not in {1, 2, SCHEMA_VERSION} or record.get("status") != "SUCCESS":
        return ["review hook attestation schema version or status is invalid"]
    if not isinstance(record.get("agent_run_id"), str) or not record["agent_run_id"].strip():
        return ["review hook attestation run id is invalid"]
    evidence = record.get("preflight_evidence")
    if (
        not isinstance(evidence, dict)
        or set(evidence) != {"path", "sha256"}
        or not isinstance(evidence.get("path"), str)
        or not is_sha256(evidence.get("sha256"))
    ):
        return ["review hook attestation preflight evidence is invalid"]
    fingerprint_fields = [
        "route_fingerprint",
        "review_paths_fingerprint",
        "attestation_id",
    ]
    if schema_version in {2, SCHEMA_VERSION}:
        fingerprint_fields.append("review_subject_fingerprint")
    for field in fingerprint_fields:
        if not is_sha256(record.get(field)):
            return [f"review hook attestation {field} is invalid"]
    paths = record.get("review_paths")
    if not isinstance(paths, list) or any(not isinstance(path, str) or not path for path in paths):
        return ["review hook attestation review paths are invalid"]
    if record["review_paths_fingerprint"] != _paths_fingerprint(paths):
        return ["review hook attestation review paths fingerprint is invalid"]
    subject = {"kind": "working-tree"}
    if schema_version in {2, SCHEMA_VERSION}:
        try:
            subject = _normalize_review_subject(record.get("review_subject"))
        except ValueError:
            return ["review hook attestation review subject is invalid"]
        if subject != record["review_subject"]:
            return ["review hook attestation review subject is invalid"]
        if record["review_subject_fingerprint"] != _subject_fingerprint(subject):
            return ["review hook attestation review subject fingerprint is invalid"]
        if schema_version == 2 and subject.get("kind") == "local-config":
            return ["review hook attestation local config subject requires schema version 3"]
    if not isinstance(record.get("review_scope"), str) or not record["review_scope"].strip():
        return ["review hook attestation review scope is invalid"]
    if not isinstance(record.get("changed_path_count"), int) or record["changed_path_count"] < 0:
        return ["review hook attestation changed path count is invalid"]
    if subject["kind"] == "commit-range" and record["changed_path_count"] != len(paths):
        return ["review hook attestation commit range path count is invalid"]
    if subject["kind"] == "local-config" and record["changed_path_count"] != len(paths):
        return ["review hook attestation local config path count is invalid"]
    checks = record.get("checks")
    if checks != {
        "review_outcome": "pass",
        "workflow_validate": 0,
        "diff_check": 0,
        "vibeguard": str((checks or {}).get("vibeguard") or ""),
        "worktree_unchanged": True,
    }:
        return ["review hook attestation successful checks are invalid"]
    return []
