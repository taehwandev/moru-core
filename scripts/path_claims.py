"""Claim project paths before editing them, and record which session edited what.

Owner: the per-project path claim store under ``<project>/.moru/claims/`` and
the live-web edit log ``<project>/.moru/live-web/edits.jsonl``. The ``check``
subcommand delegates to ``live_web_checks``.
Allowed imports: the standard library, ``live_web_checks`` and the bounded
native probe transport, so hooks can run without the Moru lifecycle.
Forbidden imports: the workflow route, the agent lifecycle and hook installers;
a claim is a courtesy lock between agents, never an authority decision.
Callers/tests: agents following the ``live-web`` card, and an optional Claude
Code PostToolUse hook running ``record --from-hook``; coverage lives in
``tests/test_path_claims.py``.
Verification: run that module, then ``claim``/``status``/``release`` by hand
against a scratch project.

A claim file is ``<sha1(project-relative path)>.json`` holding ``path``,
``holder``, ``since`` and ``expires``. A claim on a directory covers everything
below it, so a claim overlapping another holder's ancestor or descendant is a
conflict. Expired claims are removed whenever the store is read.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

import live_web_checks
from support.native_probe_transport import NativeProbe

CONFLICT_EXIT = 3
DEFAULT_TTL_SECONDS = 1800
WAIT_INTERVAL_SECONDS = 1.0
MODERN_ISO_EXPIRY = sys.version_info >= (3, 11)
HOOK_EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
_NEGATIVE_NUM_RE = re.compile(r"^-(?:\d+(?:\.\d+)?|\.\d+)\n?\Z")
_CLI_FLAGS = {
    "claim": ("--help", "--project", "--holder", "--path", "--ttl", "--wait"),
    "release": ("--help", "--project", "--holder", "--path", "--all"),
    "status": ("--help", "--project", "--holder", "--json"),
    "record": ("--help", "--project", "--holder", "--files", "--from-hook"),
    "check": ("--help", "--project", "--holder", "--files", "--json", "--since"),
}


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_path_claim_policy(operation: str, payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError):
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _cli_result(status: str, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "status": status, "command": None, "project": None, "holder": None, "paths": [],
        "all": False, "ttl": DEFAULT_TTL_SECONDS, "wait": 0.0, "json": False, "files": [],
        "from_hook": False, "since": None, "record_missing_target": False,
        "exit_code": 0, "error_kind": None, "error_detail": None,
    }
    base.update(overrides)
    return base


def _cli_err(kind: str, detail: str) -> dict[str, Any]:
    return _cli_result("error", exit_code=2, error_kind=kind, error_detail=detail)


def _match_cli_flag(name: str, flags: tuple[str, ...]) -> tuple[str, str | None]:
    if len(name) < 3 or not name.startswith("--"):
        return "none", None
    if name in flags:
        return "unique", name
    matches = [flag for flag in flags if flag.startswith(name)]
    return ("unique", matches[0]) if len(matches) == 1 else (("ambiguous", None) if matches else ("none", None))


def _ordinary_val(value: str) -> bool:
    return not value.startswith("-") or value == "-" or bool(_NEGATIVE_NUM_RE.match(value))


def _parse_cli_args_python(argv: list[str]) -> dict[str, Any]:
    if not argv:
        return _cli_err("missing_command", "command")
    first = argv[0]
    if first == "-h" or (len(first) >= 3 and "--help".startswith(first)):
        return _cli_result("help")
    if first.startswith("-h") or first.startswith("--help="):
        return _cli_err("ignored_argument", "-h/--help")
    flags = _CLI_FLAGS.get(first)
    if flags is None:
        return _cli_err("invalid_command", first)
    st: dict[str, Any] = {"project": None, "holder": None, "since": None, "paths": [], "files": [],
                          "all": False, "json": False, "from_hook": False, "ttl": DEFAULT_TTL_SECONDS, "wait": 0.0}
    extras: list[str] = []
    after_dd, idx = False, 1
    while idx < len(argv):
        tok = argv[idx]
        idx += 1
        if after_dd:
            extras.append(tok)
            continue
        if tok == "--":
            after_dd = True
            continue
        if tok == "-h":
            return _cli_result("help")
        if tok.startswith("-h"):
            return _cli_err("ignored_argument", "-h/--help")
        name, sep, inline = tok.partition("=")
        kind, matched = _match_cli_flag(name, flags)
        if kind == "ambiguous":
            return _cli_err("ambiguous_option", name)
        if kind == "none":
            extras.append(tok)
            continue
        if matched == "--help":
            return _cli_err("ignored_argument", "-h/--help") if sep else _cli_result("help")
        if matched in ("--all", "--json", "--from-hook"):
            if sep:
                return _cli_err("ignored_argument", matched)
            st[{"--all": "all", "--json": "json", "--from-hook": "from_hook"}[matched]] = True
            continue
        if matched == "--files":
            got = [inline] if sep else []
            while not sep and idx < len(argv) and _ordinary_val(argv[idx]):
                got.append(argv[idx])
                idx += 1
            if not got:
                return _cli_err("expected_argument", "--files")
            st["files"] = got
            continue
        if sep:
            val = inline
        elif idx < len(argv) and _ordinary_val(argv[idx]):
            val, idx = argv[idx], idx + 1
        else:
            return _cli_err("expected_argument", matched)
        if matched == "--path":
            st["paths"].append(val)
        elif matched in ("--ttl", "--wait"):
            try:
                st[matched[2:]] = int(val) if matched == "--ttl" else float(val)
            except ValueError:
                return _cli_err("invalid_int" if matched == "--ttl" else "invalid_float", matched)
        else:
            st[matched[2:]] = val
    if first == "release" and st["all"] and st["paths"]:
        return _cli_err("mutually_exclusive", "--all/--path")
    missing = [f for f, bad in (("--project", first != "record" and st["project"] is None),
                                ("--path", first == "claim" and not st["paths"])) if bad]
    if missing:
        return _cli_err("missing_required", ", ".join(missing))
    if first == "release" and not st["all"] and not st["paths"]:
        return _cli_err("missing_required_group", "--path/--all")
    if extras:
        return _cli_err("unrecognized_arguments", " ".join(extras))
    return _cli_result("ok", command=first, **st,
                       record_missing_target=first == "record" and not st["from_hook"] and (st["project"] is None or not st["files"]))


def _parse_cli_args(argv: list[str]) -> dict[str, Any]:
    fallback = _parse_cli_args_python(argv)
    return _exact_path_claim_policy("path-claim-cli-parse", {"argv": list(argv)}, fallback) if all(type(x) is str for x in argv) else fallback


def _classify_claim_overlap_policy(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    if mode == "pair":
        fallback: dict[str, Any] = {"overlaps": overlaps(payload["first"], payload["second"])}
    elif mode == "conflicts":
        now, active, expired, blocking = payload.get("now"), [], [], []
        for idx, claim in enumerate(payload["claims"]):
            if now is not None and (claim.get("expires_epoch") is None or claim["expires_epoch"] <= now):
                expired.append(idx)
                continue
            active.append(idx)
            if claim.get("holder") != payload["holder"] and any(overlaps(claim["path"], w) for w in payload["wanted"]):
                blocking.append(idx)
        fallback = {"active_indices": active, "expired_indices": expired, "blocking_indices": blocking}
    elif mode == "arbitrate":
        blocking, lost, started, holder = [], [], payload["started"], payload["holder"]
        for idx, claim in enumerate(payload["claims"]):
            if claim.get("holder") != holder and any(overlaps(claim["path"], w) for w in payload["wanted"]):
                blocking.append(idx)
                if (claim.get("since") or "", claim.get("holder") or "") < (started, holder):
                    lost.append(idx)
        fallback = {"blocking_indices": blocking, "lost_indices": lost}
    else:
        owned, refused, target_paths, holder = [], [], payload["paths"], payload["holder"]
        for idx, claim in enumerate(payload["claims"]):
            if target_paths is None or claim["path"] in target_paths:
                (owned if claim.get("holder") == holder else refused if target_paths is not None else []).append(idx)
        fallback = {"owned_indices": owned, "refused_indices": refused}
    return _exact_path_claim_policy("path-claim-overlap-classify", {"mode": mode, **payload}, fallback)


def _validate_scan_row_policy(row: Any) -> bool:
    return _exact_path_claim_policy("path-claim-lease-policy", {"mode": "scan_row_valid", "row": row}, {"valid": _valid_scan_row(row)})["valid"]


def _lease_renewal_policy(
    existing_holder: Optional[str], existing_since: Optional[str], holder: str, now_iso: str, expires_iso: str,
) -> dict[str, Any]:
    if existing_holder is None:
        fallback: dict[str, Any] = {"allowed": True, "action": "create", "since": now_iso, "expires": expires_iso}
    elif existing_holder == holder:
        fallback = {"allowed": True, "action": "renew", "since": existing_since or now_iso, "expires": expires_iso}
    else:
        fallback = {"allowed": False, "action": "conflict", "since": None, "expires": None}
    return _exact_path_claim_policy("path-claim-lease-policy", {
        "mode": "renewal", "existing_holder": existing_holder, "existing_since": existing_since,
        "holder": holder, "now_iso": now_iso, "expires_iso": expires_iso,
    }, fallback)


def _wait_step_policy(now: float, deadline: float) -> dict[str, Any]:
    infinite = math.isinf(deadline) and deadline > 0
    if infinite:
        fallback = {"timed_out": False, "use_native_wait": False, "sleep_seconds": WAIT_INTERVAL_SECONDS}
    elif now >= deadline:
        fallback = {"timed_out": True, "use_native_wait": False, "sleep_seconds": 0.0}
    else:
        rem = deadline - now
        fallback = {"timed_out": False, "use_native_wait": rem > 0, "sleep_seconds": min(WAIT_INTERVAL_SECONDS, max(rem, 0.05))}
    return _exact_path_claim_policy("path-claim-lease-policy", {
        "mode": "wait_step", "now": now, "deadline": None if infinite else deadline,
        "infinite_deadline": infinite, "interval_seconds": WAIT_INTERVAL_SECONDS, "min_sleep_seconds": 0.05,
    }, fallback)


def _describe_claim_policy(claim: dict) -> str:
    return _exact_path_claim_policy("path-claim-report-format", {"mode": "describe", "claim": claim}, {"line": _describe(claim)})["line"]


def _format_claim_report(holder: str, paths: list[str], blocking: list[dict]) -> dict[str, Any]:
    fallback = ({"exit_code": 0, "lines": [f"claimed by {holder}: {p}" for p in paths], "stderr": None}
                if not blocking else {"exit_code": CONFLICT_EXIT, "lines": [_describe(c) for c in blocking], "stderr": None})
    return _exact_path_claim_policy("path-claim-report-format", {"mode": "claim", "holder": holder, "paths": paths, "blocking": blocking}, fallback)


def _format_release_report(paths_empty: bool, refused: list[dict]) -> dict[str, Any]:
    fallback = ({"exit_code": 2, "lines": [], "stderr": "release needs --path or --all"}
                if paths_empty else {"exit_code": CONFLICT_EXIT if refused else 0, "lines": [_describe(c) for c in refused], "stderr": None})
    return _exact_path_claim_policy("path-claim-report-format", {"mode": "release", "paths_empty": paths_empty, "refused": refused}, fallback)


def _format_status_report(claims: list[dict], as_json: bool) -> dict[str, Any]:
    indexed = sorted(enumerate(claims), key=lambda item: item[1]["path"])
    lines = ([] if as_json else ["no active claims"] if not indexed
             else [f"{_describe(c)} (expires {c.get('expires')})" for _, c in indexed])
    return _exact_path_claim_policy("path-claim-report-format", {"mode": "status", "claims": claims, "as_json": as_json},
                                    {"exit_code": 0, "sorted_indices": [i for i, _ in indexed], "lines": lines})


class PathError(ValueError):
    """A path that does not name something inside the project."""


def _now() -> float:
    return time.time()


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds")


def _epoch(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def default_holder() -> str:
    return os.environ.get("MORU_SESSION_ID") or f"pid:{os.getppid()}"


def claims_dir(project: Path) -> Path:
    return project / ".moru" / "claims"


def edits_log(project: Path) -> Path:
    return project / ".moru" / "live-web" / "edits.jsonl"


def normalize(project: Path, raw: str) -> str:
    """Return ``raw`` as a project-relative POSIX path; ``.`` is the whole project."""
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = project / candidate
    resolved = Path(os.path.normpath(str(candidate.resolve())))
    try:
        relative = resolved.relative_to(project)
    except ValueError:
        raise PathError(f"outside the project: {raw}") from None
    return relative.as_posix() or "."


def overlaps(first: str, second: str) -> bool:
    if first == "." or second == "." or first == second:
        return True
    return second.startswith(first + "/") or first.startswith(second + "/")


def _claim_file(project: Path, path: str) -> Path:
    return claims_dir(project) / (hashlib.sha1(path.encode("utf-8")).hexdigest() + ".json")


def active_claims(project: Path) -> list[dict]:
    """Read every unexpired claim, removing expired or unreadable ones."""
    directory = claims_dir(project)
    return _active_claims(directory, _scan_claims(project, directory))


def _scan_claims(
    project: Path, directory: Path, *, status_json: Optional[bool] = None,
    conflict: Optional[dict] = None, release: Optional[dict] = None,
) -> Optional[dict]:
    if not directory.is_dir():
        return None
    return NativeProbe.request("--completion-probe", "path-claim-scan", {
        "project": str(project), "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
        "status_json": status_json, "conflict": conflict, "release": release,
        "modern_iso": MODERN_ISO_EXPIRY,
    })


def _active_claims(directory: Path, result: Optional[dict]) -> list[dict]:
    rows = result.get("rows") if result is not None else None
    if isinstance(rows, list) and all(_valid_scan_row(row) for row in rows):
        claims = []
        pending = []
        for name, expiry, raw in rows:
            if expiry is not None and expiry > _now():
                if pending:
                    claims.extend(_recheck_claims(directory, pending))
                    pending.clear()
                if expiry > _now():
                    claims.append(json.loads(raw))
                    continue
            pending.append(name)
            if len(pending) == 128:
                claims.extend(_recheck_claims(directory, pending))
                pending.clear()
        if pending:
            claims.extend(_recheck_claims(directory, pending))
        return claims
    if not directory.is_dir():
        return []
    return [claim for entry in sorted(directory.glob("*.json")) if (claim := _read_active(entry)) is not None]


def _valid_scan_row(row) -> bool:
    if not isinstance(row, list) or len(row) != 3:
        return False
    name, expiry, raw = row
    return (isinstance(name, str) and Path(name).name == name and name.endswith(".json")
            and ((expiry is None and raw is None) or (type(expiry) in (int, float) and isinstance(raw, str))))


def _read_active(entry: Path) -> Optional[dict]:
    try:
        claim = json.loads(entry.read_text(encoding="utf-8"))
        expired = _epoch(claim["expires"]) <= _now()
        if not expired:
            return claim
    except (OSError, ValueError, KeyError, TypeError):
        pass
    entry.unlink(missing_ok=True)
    return None


def _recheck_active(entry: Path) -> Optional[dict]:
    result = NativeProbe.request("--completion-probe", "path-claim-expire", {
        "project": str(entry.parents[2]), "name": entry.name, "now": _now(),
        "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
        "modern_iso": MODERN_ISO_EXPIRY,
    })
    if result is None:
        return _read_active(entry)
    if result.keys() == {"line"}:
        raw = result["line"]
        if raw is None:
            return None
        if isinstance(raw, str):
            return json.loads(raw)
    raise OSError("invalid native path claim expiry receipt")


def _recheck_claims(directory: Path, names: list[str]) -> list[dict]:
    """Reopen deletion candidates, including any claims renewed since the scan."""
    claims = []
    if len(names) > 1:
        clock_offset = _now() - time.time()
        result = NativeProbe.request("--completion-probe", "path-claim-expire-batch", {
            "project": str(directory.parents[1]), "names": names, "clock_offset": clock_offset,
            "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
            "modern_iso": MODERN_ISO_EXPIRY,
        })
        if result is not None:
            lines = result.get("lines")
            if (result.keys() != {"lines"} or not isinstance(lines, list) or len(lines) > len(names)
                    or not all(raw is None or isinstance(raw, str) for raw in lines)):
                raise OSError("invalid native path claim expiry batch receipt")
            claims.extend(json.loads(raw) for raw in lines if raw is not None)
            names = names[len(lines):]
    claims.extend(claim for name in names if (claim := _recheck_active(directory / name)) is not None)
    return claims


def conflicts(project: Path, paths: Iterable[str], holder: str) -> list[dict]:
    return _find_conflicts(project, paths, holder)


def _active_blockers(active: list[dict], wanted: list[str], holder: str) -> list[dict]:
    foreign = [claim for claim in active if claim.get("holder") != holder]
    if not foreign or not wanted:
        return []
    paths = [claim["path"] for claim in foreign]
    indices = [i for i, path in enumerate(paths) if any(overlaps(path, p) for p in wanted)]
    if (len(paths) <= 2048 and len(wanted) <= 2048
            and all(type(p) is str for p in paths + wanted)):
        plan = _exact_path_claim_policy(
            "path-claim-blockers", {"paths": paths, "wanted": wanted}, {"indices": indices},
        )
        indices = plan["indices"]
    return [foreign[i] for i in indices]


def _find_conflicts(
    project: Path, paths: Iterable[str], holder: str, *, started: Optional[str] = None,
) -> list[dict]:
    wanted = list(paths)
    directory = claims_dir(project)
    query = None
    if type(holder) is str and all(type(path) is str for path in wanted):
        query = {"paths": wanted, "holder": holder, "started": started}
    result = _scan_claims(project, directory, conflict=query)
    key = "conflicts" if started is None else "arbitration"
    matches = _fresh_projection(result, key, "matches")
    if isinstance(matches, list) and all(isinstance(raw, str) for raw in matches):
        return [json.loads(raw) for raw in matches]
    active = _active_claims(directory, result)
    if started is not None and type(holder) is str and all(
        type(c.get("path")) is str for c in active if c.get("holder") != holder
    ):
        arb = _classify_claim_overlap_policy(
            "arbitrate", {"claims": active, "wanted": wanted, "holder": holder, "started": started},
        )
        return [active[idx] for idx in arb["lost_indices"]]
    blocking = _active_blockers(active, wanted, holder)
    if started is None:
        return blocking
    return [claim for claim in blocking if (claim.get("since", ""), claim.get("holder", "")) < (started, holder)]


def _fresh_projection(result: Optional[dict], name: str, field: str):
    projection = result.get(name) if result is not None else None
    if not isinstance(projection, dict) or projection.keys() != {field, "earliest"}:
        return None
    earliest = projection["earliest"]
    if earliest is None or (type(earliest) in (int, float) and earliest > _now()):
        return projection[field]
    return None


def _write_claim(project: Path, path: str, holder: str, ttl: int) -> bool:
    """Create or renew ``path`` for ``holder``; False when another holder owns it."""
    now = _now()
    body = {"path": path, "holder": holder}
    result = NativeProbe.request("--completion-probe", "path-claim-write", {
        "project": str(project), "entry": body, "now": now, "ttl": ttl,
        "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
    })
    if result is not None:
        if result.keys() == {"written"} and type(result["written"]) is bool:
            return result["written"]
        raise OSError("invalid native path claim write receipt")
    body.update(since=_iso(now), expires=_iso(now + ttl))
    target = _claim_file(project, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        try:
            current = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        decision = _lease_renewal_policy(
            current.get("holder"), current.get("since"), holder, body["since"], body["expires"],
        )
        if not decision["allowed"]:
            return False
        body["since"] = decision["since"]
        temporary = target.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps(body), encoding="utf-8")
        os.replace(temporary, target)
        return True
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(body, handle)
    return True


def try_claim(project: Path, paths: list[str], holder: str, ttl: int) -> list[dict]:
    """Claim all ``paths`` or none; return the blocking claims on failure."""
    blocking = conflicts(project, paths, holder)
    if blocking:
        return blocking
    started = _iso(_now())
    written, blocked = _write_claims(project, paths, holder, ttl)
    if blocked is not None:
        release(project, written, holder)
        return conflicts(project, [blocked], holder) or [{"path": blocked, "holder": "?", "since": "?"}]
    # A concurrent claimer may have taken an overlapping path between the scan
    # and the create. The later (since, holder) backs off, so one side keeps it.
    lost = _find_conflicts(project, paths, holder, started=started)
    if lost:
        release(project, written, holder)
    return lost


def _write_claims(project: Path, paths: list[str], holder: str, ttl: int) -> tuple[list[str], Optional[str]]:
    written = []
    remaining = paths
    if type(paths) is list and 2 <= len(paths) <= 128 and all(type(path) is str for path in paths):
        result = NativeProbe.request("--completion-probe", "path-claim-write-batch", {
            "project": str(project), "paths": paths, "holder": holder, "now": _now(), "ttl": ttl,
            "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
        })
        if result is not None:
            count, blocked = result.get("written"), result.get("blocked")
            if (result.keys() != {"written", "blocked"} or type(count) is not int or type(blocked) is not bool
                    or not 0 <= count <= len(paths) or (blocked and count == len(paths))):
                raise OSError("invalid native path claim batch receipt")
            written = paths[:count]
            if blocked:
                return written, paths[count]
            remaining = paths[count:]
    for path in remaining:
        if not _write_claim(project, path, holder, ttl):
            return written, path
        written.append(path)
    return written, None


def release(project: Path, paths: Optional[list[str]], holder: str) -> list[dict]:
    """Remove ``holder``'s claims (all of them when ``paths`` is None)."""
    directory = claims_dir(project)
    ordinary_paths = paths is None or (type(paths) is list and all(type(path) is str for path in paths))
    query = {"paths": paths, "holder": holder} if type(holder) is str and ordinary_paths else None
    if query is not None and directory.is_dir():
        # Preserve the caller clock while measuring expiry at the end of the native scan.
        clock_offset = _now() - time.time()
        result = NativeProbe.request("--completion-probe", "path-claim-release-selected", {
            "project": str(project), "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
            "release": query, "clock_offset": clock_offset,
            "modern_iso": MODERN_ISO_EXPIRY,
        })
        if result is not None:
            refused = result.get("refused")
            if result.keys() != {"refused"} or not isinstance(refused, list) or not all(
                isinstance(raw, str) for raw in refused
            ):
                raise OSError("invalid native path claim release selection receipt")
            return [json.loads(raw) for raw in refused]
    scan = _scan_claims(project, directory, release=query)
    plan = _fresh_projection(scan, "release", "plan")
    if isinstance(plan, dict) and plan.keys() == {"owned", "refused"} and all(
        isinstance(values, list) and all(isinstance(value, str) for value in values) for values in plan.values()
    ):
        refused = [json.loads(raw) for raw in plan["refused"]]
        owned = plan["owned"]
        if owned and not _native_release(project, owned, holder):
            for path in owned:
                _claim_file(project, path).unlink(missing_ok=True)
        return refused
    claims = _active_claims(directory, scan)
    if type(holder) is str and ordinary_paths and all(type(claim.get("path")) is str for claim in claims):
        if claims and scan is None:
            selection = _classify_claim_overlap_policy(
                "release_select", {"claims": claims, "paths": paths, "holder": holder},
            )
            owned = [claims[idx]["path"] for idx in selection["owned_indices"]]
            refused_claims = [claims[idx] for idx in selection["refused_indices"]]
            if owned and _native_release(project, owned, holder):
                return refused_claims
            for path in owned:
                _claim_file(project, path).unlink(missing_ok=True)
            return refused_claims
        selected = [claim for claim in claims if paths is None or claim["path"] in paths]
        owned = [claim["path"] for claim in selected if claim.get("holder") == holder]
        if owned and _native_release(project, owned, holder):
            return [claim for claim in selected if claim.get("holder") != holder] if paths is not None else []
    refused = []
    for claim in claims:
        if paths is not None and claim["path"] not in paths:
            continue
        if claim.get("holder") != holder:
            if paths is not None:
                refused.append(claim)
            continue
        _claim_file(project, claim["path"]).unlink(missing_ok=True)
    return refused


def _native_release(project: Path, paths: list[str], holder: str) -> bool:
    result = NativeProbe.request("--completion-probe", "path-claim-release", {
        "project": str(project), "paths": paths, "holder": holder,
        "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
    })
    if result is None:
        return False
    if result.keys() == {"handled"} and result["handled"] is True:
        return True
    raise OSError("invalid native path claim release receipt")


def record(project: Path, files: Iterable[str], holder: str) -> dict:
    return _record(project, files, holder)[0]


def _record(project: Path, files: Iterable[str], holder: str, *, resolve_paths: bool = False) -> tuple[dict, str]:
    entry = {"session": holder, "files": list(files)}
    operation = "live-web-edit-record" if resolve_paths else "live-web-edit-append"
    result = NativeProbe.request("--completion-probe", operation, {
        "project": str(project), "entry": entry,
    })
    if resolve_paths:
        if result is None:
            return _record(project, [normalize(project, raw) for raw in entry["files"]], holder)
        if result.keys() == {"outside"} and isinstance(result["outside"], str):
            raise PathError(f"outside the project: {result['outside']}")
    if result is not None:
        if result.keys() == {"appended", "line"} and result["appended"] is True and isinstance(result["line"], str):
            return json.loads(result["line"]), result["line"]
        raise OSError("invalid native live-web edit append receipt")
    entry["time"] = _iso(_now())
    log = edits_log(project)
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as handle:
        line = json.dumps(entry)
        handle.write(line + "\n")
    return entry, line


def _edit_target(payload: Any) -> Any:
    """Select a field without passing paths or edit content to the policy probe."""
    if not isinstance(payload, dict) or not isinstance(payload.get("tool_input"), dict):
        return None
    tool = payload.get("tool_name")
    if type(tool) is not str or len(tool) > 64:
        return None
    inputs = payload["tool_input"]
    file = bool(inputs.get("file_path"))
    notebook = bool(inputs.get("notebook_path"))
    field = None
    if tool in HOOK_EDIT_TOOLS:
        field = "file_path" if file else "notebook_path" if notebook else None
    try:
        plan = _exact_path_claim_policy("path-claim-edit-target", {
            "tool": tool, "file": file, "notebook": notebook,
        }, {"field": field})
        field = plan["field"]
    except (OSError, RuntimeError):
        pass
    return inputs[field] if field else None


def record_from_hook(stream, project: Optional[Path], holder: str) -> None:
    """Record one Claude Code PostToolUse edit; never raise, so a hook never blocks."""
    try:
        raw_payload = stream.read() or "{}"
        result = NativeProbe.request("--completion-probe", "live-web-edit-hook", {
            "payload": raw_payload, "project": str(project) if project else None, "holder": holder,
            "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
        })
        if result is not None:
            return
        payload = json.loads(raw_payload)
        raw = _edit_target(payload)
        if not raw:
            return
        root = project or Path(payload.get("cwd") or os.getcwd())
        root = root.resolve()
        record(root, [normalize(root, raw)], holder)
    except Exception:  # noqa: BLE001 -- the hook must stay non-blocking
        return


def _describe(claim: dict) -> str:
    return f"held by {claim.get('holder')} since {claim.get('since')}: {claim.get('path')}"


def _cmd_claim(project: Path, args: argparse.Namespace) -> int:
    paths = _claim_paths(project, args.path)
    deadline = _now() + max(args.wait, 0)
    while True:
        blocking = try_claim(project, paths, args.holder, args.ttl)
        if not blocking:
            report = _format_claim_report(args.holder, paths, [])
            for line in report["lines"]:
                print(line)
            return report["exit_code"]
        step = _wait_step_policy(_now(), deadline)
        if step["timed_out"]:
            report = _format_claim_report(args.holder, paths, blocking)
            for line in report["lines"]:
                print(line)
            return report["exit_code"]
        observed_at = _now()
        if step["use_native_wait"] and 0 < deadline - observed_at < float("inf"):
            waited = NativeProbe.request("--completion-probe", "path-claim-wait", {
                "project": str(project), "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
                "conflict": {"paths": paths, "holder": args.holder},
                "deadline": deadline, "observed_at": observed_at, "modern_iso": MODERN_ISO_EXPIRY,
            })
            if waited == {"waited": True}:
                continue
        sleep_step = _wait_step_policy(_now(), deadline)
        time.sleep(max(sleep_step["sleep_seconds"], 0.05))


def _cmd_release(project: Path, args: argparse.Namespace) -> int:
    paths = None if args.all else _claim_paths(project, args.path or [])
    if paths == []:
        report = _format_release_report(True, [])
        print(report["stderr"], file=sys.stderr)
        return report["exit_code"]
    refused = release(project, paths, args.holder)
    report = _format_release_report(False, refused)
    for line in report["lines"]:
        print(line)
    return report["exit_code"]


def _claim_paths(project: Path, raw_paths: list[str]) -> list[str]:
    result = NativeProbe.request("--completion-probe", "path-claim-arguments", {
        "project": str(project), "paths": raw_paths,
    })
    if result is not None:
        if result.keys() == {"outside"} and isinstance(result["outside"], str):
            raise PathError(f"outside the project: {result['outside']}")
        paths = result.get("paths")
        if isinstance(paths, list) and all(isinstance(path, str) for path in paths):
            return paths
    return sorted({normalize(project, raw) for raw in raw_paths})


def _cmd_status(project: Path, args: argparse.Namespace) -> int:
    directory = claims_dir(project)
    result = _scan_claims(project, directory, status_json=args.json)
    output = _fresh_projection(result, "status", "output")
    if isinstance(output, str):
        print(output)
        return 0
    raw_claims = _active_claims(directory, result)
    if raw_claims or result is None:
        report = _format_status_report(raw_claims, args.json)
        claims = [raw_claims[idx] for idx in report["sorted_indices"]]
        if args.json:
            print(json.dumps(claims, indent=2))
        else:
            for line in report["lines"]:
                print(line)
        return report["exit_code"]
    if args.json:
        print("[]")
    else:
        print("no active claims")
    return 0


def _cmd_record(project: Optional[Path], args: argparse.Namespace) -> int:
    if args.from_hook:
        record_from_hook(sys.stdin, project, args.holder)
        return 0
    if project is None or not args.files:
        print("record needs --project and --files, or --from-hook", file=sys.stderr)
        return 2
    _, line = _record(project, args.files, args.holder, resolve_paths=True)
    print(line)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("claim", "release", "status", "record", "check"):
        sub = commands.add_parser(name)
        sub.add_argument("--project", type=Path, required=name != "record")
        sub.add_argument("--holder", default=None)
    claim, release_cmd, status, record_cmd = (commands.choices[n] for n in ("claim", "release", "status", "record"))
    claim.add_argument("--path", action="append", required=True)
    claim.add_argument("--ttl", type=int, default=DEFAULT_TTL_SECONDS)
    claim.add_argument("--wait", type=float, default=0.0)
    targets = release_cmd.add_mutually_exclusive_group(required=True)
    targets.add_argument("--path", action="append")
    targets.add_argument("--all", action="store_true")
    status.add_argument("--json", action="store_true")
    record_cmd.add_argument("--files", nargs="+")
    record_cmd.add_argument("--from-hook", action="store_true")
    live_web_checks.add_arguments(commands.choices["check"])
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if not raw_argv or raw_argv[0] not in ("status", "record"):
        _parse_cli_args(raw_argv)
    args = build_parser().parse_args(raw_argv)
    args.holder = args.holder or default_holder()
    project = args.project.expanduser().resolve() if args.project else None
    handlers = {"claim": _cmd_claim, "release": _cmd_release, "status": _cmd_status, "record": _cmd_record}
    handlers["check"] = live_web_checks.run
    try:
        return handlers[args.command](project, args)
    except PathError as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
