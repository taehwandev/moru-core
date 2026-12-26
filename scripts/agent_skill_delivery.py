"""Read-only skill delivery report. Run from the integration repository.

Owner: verified skill delivery; allowed imports: skill state, bounded Git, native probe transport, stdlib;
forbidden imports: gate and mutation helpers; callers/tests: skill maintenance,
CLI and test_agent_skill_retention; verification: temporary Git history tests.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

from agent_skill_state import candidate_gap_types, observation_candidate_ids, read_json, valid_candidate_record
from support.bounded_git import run_git
from support.native_probe_transport import NativeProbe


def _git(repo, *args):
    result = run_git(["git", "--no-replace-objects", *args], cwd=repo, capture_output=True)
    if result.returncode:
        raise ValueError("Git evidence unavailable")
    return result.stdout


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _repository(repo):
    paths = _git(repo, "rev-parse", "--show-toplevel", "--git-common-dir").splitlines()
    top, common = (Path(p.decode()) for p in paths)
    if top.resolve() != repo.resolve():
        raise ValueError("expected repository root")
    return _digest(bytes((repo / common).resolve()))


def delivery_binding(repo: Path, relative: str, digest: str) -> dict:
    """Optional opaque evidence only. Non-Git installs still verify normally."""
    try:
        return {"repository": _repository(repo), "path": _digest(relative.encode()),
                "content": digest, "base": _git(repo, "rev-parse", "--verify", "HEAD").decode().strip()}
    except (ValueError, OSError, RuntimeError, AttributeError):
        return {}


def _changes(repo, base, tip, path_id):
    # First-parent diffs include the actual merge resolution. Never credit
    # a side branch whose changes were discarded during integration.
    raw = _git(repo, "log", "--first-parent", "--diff-merges=first-parent",
               "--no-renames", "--no-abbrev", "--raw", "-z", "--format=@%H",
               "-n", "257", f"{base}..{tip}")
    parts = iter(raw.split(b"\0"))
    commit = ""
    count = 0
    for part in parts:
        if part.startswith(b"@"):
            count += 1
            if count > 256:
                raise ValueError("history truncated")
            commit = part[1:].decode()
        elif part.startswith((b":", b"\n:")):
            path = next(parts, None)
            if path is None:
                raise ValueError("incomplete diff")
            if _digest(path) == path_id:
                _, mode, _, blob, _ = part.split()
                yield commit, blob.decode() if mode in (b"100644", b"100755") else None


def _match(repo, binding, tip):
    if _git(repo, "merge-base", binding["base"], tip).decode().strip() != binding["base"]:
        return "", False
    changed = False
    for commit, blob in _changes(repo, binding["base"], tip, binding["path"]):
        if blob and _digest(_git(repo, "cat-file", "blob", blob)) == binding["content"]:
            return commit, changed
        changed = True
    return "", changed


@lru_cache(maxsize=16)
def _delivery_state(matched: bool, changed: bool, local: bool, drift: bool) -> str:
    """Cache only the decision for each flag combination, never Git evidence."""
    if matched:
        expected = "changed_since" if changed else "integrated"
    else:
        expected = "committed_here" if local and not drift else "unconfirmed"
    reply = NativeProbe.request("--completion-probe", "skill-delivery-state", {
        "matched": matched, "changed": changed, "local": local, "drift": drift,
    })
    if type(reply) is dict and reply == {"state": expected}:
        return reply["state"]
    return expected


def _delivery(repo, binding, branch):
    if not isinstance(binding, dict) or not binding:
        return {"state": "unknown"}
    try:
        if binding["repository"] != _repository(repo):
            return {"state": "other_repository"}
        if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", binding["base"]):
            return {"state": "unknown"}
        _git(repo, "check-ref-format", "refs/heads/" + branch)
        tip = _git(repo, "rev-parse", "--verify", "refs/heads/" + branch).decode().strip()
        _git(repo, "cat-file", "-e", binding["base"] + "^{commit}")
        commit, changed = _match(repo, binding, tip)
        local, drift = "", False
        if not commit:
            head = _git(repo, "rev-parse", "--verify", "HEAD").decode().strip()
            if head != tip:
                local, drift = _match(repo, binding, head)
        state = _delivery_state(bool(commit), changed, bool(local), drift)
        if state == "unconfirmed":
            return {"state": state}
        return {"state": state, "commit": commit or local}
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        return {"state": "unknown"}


def _observations(root):
    latest = {}
    for path in (root / "skill-learning" / "observations").glob("*.json"):
        if path.is_symlink():
            continue
        record = read_json(path)
        try:
            stamp = datetime.fromisoformat(record["created_at"])
            if not stamp.tzinfo:
                continue
            for candidate in observation_candidate_ids(record):
                key = (candidate, record.get("gap_type"))
                latest[key] = max(stamp, latest.get(key, stamp))
        except (KeyError, TypeError, ValueError):
            continue
    return latest


def _observation_deltas(record, latest):
    """None means unknown. An empty list means no matching observation."""
    try:
        done = datetime.fromisoformat(record["completed_at"])
        gaps = candidate_gap_types(record)
        if not gaps or not done.tzinfo:
            return None
        unit = timedelta(microseconds=1)
        return [(stamp - done) // unit for gap in sorted(gaps)
                if (stamp := latest.get((record["candidate_id"], gap))) is not None]
    except (KeyError, TypeError, ValueError):
        return None


def _recurrence_flags(deltas):
    expected = [None if row is None else any(value > 0 for value in row) for row in deltas]
    if not 1 <= len(deltas) <= 4096 or sum(len(row) for row in deltas if row) > 32768:
        return expected
    try:
        reply = NativeProbe.request("--completion-probe", "skill-delivery-recurrence", {"deltas_us": deltas})
    except (OSError, ValueError, RuntimeError):
        return expected
    if type(reply) is dict and set(reply) == {"seen_again"}:
        flags = reply["seen_again"]
        if type(flags) is list and len(flags) == len(expected) and all(a is b for a, b in zip(flags, expected)):
            return flags
    return expected


def report(root: Path, repo: Path, branch: str) -> list[dict]:
    """Historical backlog is advisory. Never write state or change finish."""
    rows = []
    applied = []
    deltas = []
    latest = _observations(root)
    for folder, statuses in (("review-queue", ("review_ready",)), ("staged", ("staged_patch",)),
                             ("completed", ("applied", "no_change", "rejected"))):
        for path in sorted((root / "skill-learning" / folder).glob("*.json")):
            if path.is_symlink():
                continue
            record = read_json(path)
            status = record.get("status")
            if status not in statuses or not valid_candidate_record(record, path.stem, expected_status=status):
                continue
            row = {"candidate": path.stem, "skill": record["skill_id"], "state": status}
            if status == "applied":
                row.update(_delivery(repo, record.get("delivery"), branch))
                applied.append(row)
                deltas.append(_observation_deltas(record, latest))
            rows.append(row)
    for row, flag in zip(applied, _recurrence_flags(deltas)):
        row["same_gap_observed_after_verification"] = flag
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Inspect pending skill reviews and compare verified bytes with local Git history.",
        epilog="integrated means exact bytes on the branch. changed_since needs review. "
               "unconfirmed means no match from the verification base. unknown includes legacy "
               "receipts and incomplete history. Repeated observations are hints, not proof of failure.",
    )
    parser.add_argument("--branch", default="main", help="local integration branch")
    parser.add_argument("--state-root", type=Path, default=Path.home() / ".moru")
    args = parser.parse_args()
    print(json.dumps(report(args.state_root, Path.cwd(), args.branch), indent=2))
