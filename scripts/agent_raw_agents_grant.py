"""HQ-side owner-approved raw-agent CLI grant store and verifier.

owner: RawAgentsGrant; allowed imports: Python standard library only;
forbidden imports: claude_pretool_* gates, workflow mutators, provider runtimes;
callers/tests: scripts/agent_sub_run_preflight.py, scripts/agent_sub_run_rebind.py,
scripts/moru_visible_workers.py, tests/test_moru_visible_workers.py,
tests/test_agent_sub_run_preflight.py;
verification: PYTHONPATH=tests:scripts python3 -m unittest tests.test_moru_visible_workers tests.test_agent_sub_run_preflight.
"""

from __future__ import annotations

import hashlib, hmac, json, os, re, secrets, stat, uuid
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

RAW_AGENTS_GRANT_ENV = "MORU_RAW_AGENTS_GRANT"
GRANT_FILENAME = "raw-agents-grant.json"
TOKEN_FILENAME = "raw-agents-grant.token"
SESSION_CLAIM_FILENAME = "raw-agents-grant.session"
DEFAULT_TTL_SECONDS = 4 * 3600
MAX_TTL_SECONDS = 24 * 3600
TERMINAL_HQ_STATES = frozenset({"done", "failed", "stopped", "superseded"})

_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._:-]{0,127}$")
_GRANT_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_GRANT_MAX_BYTES = 64 * 1024
_SESSION_ENV_KEYS = (
    "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "CODEX_THREAD_ID",
    "ANTIGRAVITY_CONVERSATION_ID", "AGY_CONVERSATION_ID", "GROK_SESSION_ID", "MORU_SESSION_ID",
)


def _utc_now(now: datetime | None = None) -> datetime:
    cur = datetime.now(timezone.utc) if now is None else now
    return cur.replace(tzinfo=timezone.utc) if cur.tzinfo is None else cur.astimezone(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(f"{text[:-1]}+00:00" if text.endswith("Z") else text)
    except ValueError:
        return None
    return None if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _is_inside(path: Path, parent: Path) -> bool:
    resolved, base = path.resolve(), parent.resolve()
    return resolved == base or base in resolved.parents


def _safe_dir(path: Path) -> Path:
    parts = path.parts
    idx = (len(parts) - 1 - parts[::-1].index(".moru")) if ".moru" in parts else -1
    current = (Path(*parts[:idx]) if idx > 0 else Path(".")) if idx >= 0 else path.parent
    current.mkdir(parents=True, exist_ok=True, mode=0o700)
    for part in (parts[idx:] if idx >= 0 else (path.name,)):
        current = current / part
        if current.is_symlink():
            raise ValueError(f"refusing symlinked directory: {current}")
        current.mkdir(exist_ok=True, mode=0o700)
        os.chmod(current, 0o700)
        if current.is_symlink() or not current.is_dir():
            raise ValueError(f"refusing symlinked directory: {current}")
    return path


def _write_private_atomic(path: Path, text: str) -> None:
    _safe_dir(path.parent)
    temp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def _read_optional_no_symlink_under(
    base: Path, *parts: str, require_private: bool = False
) -> tuple[bool, dict[str, Any] | None]:
    current = base
    for part in parts[:-1]:
        current = current / part
        try:
            if not stat.S_ISDIR(os.lstat(current).st_mode):
                return True, None
        except FileNotFoundError:
            return False, None
        except OSError:
            return True, None
    try:
        fd = os.open(current / parts[-1], os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return False, None
    except OSError:
        return True, None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _GRANT_MAX_BYTES or (require_private and (info.st_mode & 0o077) != 0):
            return True, None
        data = json.loads(os.read(fd, _GRANT_MAX_BYTES + 1).decode("utf-8"))
        return True, data if isinstance(data, dict) else None
    except (OSError, ValueError, UnicodeDecodeError):
        return True, None
    finally:
        os.close(fd)


def _current_session_id(environ: Mapping[str, str], session_id: str | None) -> str:
    return str(session_id or "").strip() or next(
        (str(environ.get(k) or "").strip() for k in _SESSION_ENV_KEYS if str(environ.get(k) or "").strip()), ""
    )


def grant_dir(requesting_project: Path, hq_run_id: str) -> Path:
    if not _ID_RE.fullmatch(hq_run_id):
        raise ValueError("invalid hq_run_id")
    return requesting_project.expanduser().resolve() / ".moru" / "hq" / "runs" / hq_run_id


def write_raw_agents_grant(
    *, requesting_project: Path, hq_run_id: str, core_run_id: str, work_dir: Path,
    runtime: str, session_id: str, rebind: bool,
    ttl_seconds: int = DEFAULT_TTL_SECONDS, now: datetime | None = None,
) -> dict[str, Any]:
    """Write the 0600 HQ-side grant record and 0600 token handoff file outside ``work_dir``."""
    if not _ID_RE.fullmatch(hq_run_id):
        raise ValueError("allow_raw_agents requires a valid hq_run_id")
    if not (_ID_RE.fullmatch(core_run_id) and _ID_RE.fullmatch(session_id)):
        raise ValueError("invalid core_run_id or session_id")
    if type(ttl_seconds) is not int or not (1 <= ttl_seconds <= MAX_TTL_SECONDS):
        raise ValueError(f"ttl_seconds must be an integer between 1 and {MAX_TTL_SECONDS}")
    req_proj, resolved_work = requesting_project.expanduser().resolve(), work_dir.expanduser().resolve()
    gdir = grant_dir(req_proj, hq_run_id)
    if _is_inside(gdir, resolved_work):
        raise ValueError("allow_raw_agents grant must live outside work_dir (use worktree isolation or distinct target)")
    token, issued = secrets.token_hex(32), _utc_now(now)
    record: dict[str, Any] = {
        "schema": 1, "hqRunId": hq_run_id, "coreRunId": core_run_id,
        "requestingProject": str(req_proj), "workDir": str(resolved_work), "runtime": runtime,
        "rebind": bool(rebind), "sessionId": "" if rebind else session_id, "placeholderSessionId": session_id,
        "tokenDigest": hashlib.sha256(token.encode("ascii")).hexdigest(),
        "issuedAt": _iso(issued), "expiresAt": _iso(issued + timedelta(seconds=ttl_seconds)),
        "ttlSeconds": ttl_seconds, "revoked": False,
    }
    grant_path, token_path = gdir / GRANT_FILENAME, gdir / TOKEN_FILENAME
    _write_private_atomic(grant_path, json.dumps(record, ensure_ascii=False))
    _write_private_atomic(token_path, f"{token}\n")
    return {"grantPath": str(grant_path), "tokenPath": str(token_path), "expiresAt": record["expiresAt"]}


def read_raw_agents_grant_token(token_path: Path, *, consume: bool = False) -> str | None:
    """Read a 0600 raw-agents grant token file without following symlinks; optionally unlink it."""
    try:
        fd = os.open(token_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (info.st_mode & 0o077) != 0 or info.st_size > 256:
            return None
        token = os.read(fd, 257).decode("ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)
    if not _GRANT_HEX_RE.fullmatch(token):
        return None
    if consume:
        token_path.unlink(missing_ok=True)
    return token


def _read_grant(req_proj: Path, hq_run_id: str, filename: str = GRANT_FILENAME) -> tuple[bool, dict[str, Any] | None]:
    return _read_optional_no_symlink_under(req_proj, ".moru", "hq", "runs", hq_run_id, filename, require_private=True)


def claim_raw_agents_grant_session(
    requesting_project: Path, hq_run_id: str, session_id: str, *, now: datetime | None = None
) -> bool:
    """Atomically bind a ``rebind=True`` HQ grant to ``session_id`` once, refusing any second session."""
    if not (_ID_RE.fullmatch(hq_run_id) and _ID_RE.fullmatch(session_id)):
        return False
    req_proj = requesting_project.expanduser().resolve()
    present, grant = _read_grant(req_proj, hq_run_id)
    if (not present or not grant or grant.get("schema") != 1 or grant.get("rebind") is not True
            or session_id == str(grant.get("placeholderSessionId") or "")):
        return False
    claim_path = req_proj / ".moru" / "hq" / "runs" / hq_run_id / SESSION_CLAIM_FILENAME
    try:
        fd = os.open(claim_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        _, existing = _read_grant(req_proj, hq_run_id, SESSION_CLAIM_FILENAME)
        return bool(existing and existing.get("sessionId") == session_id)
    except OSError:
        return False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"schema": 1, "sessionId": session_id, "claimedAt": _iso(_utc_now(now))}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(claim_path, 0o600)
        return True
    except OSError:
        return False


def revoke_raw_agents_grant(
    requesting_project: Path, hq_run_id: str, *, reason: str = "revoked", now: datetime | None = None
) -> bool:
    """Revoke an HQ-side raw-agents grant and remove any leftover token handoff file."""
    if not _ID_RE.fullmatch(hq_run_id):
        return False
    req_proj = requesting_project.expanduser().resolve()
    gdir = req_proj / ".moru" / "hq" / "runs" / hq_run_id
    if not (gdir / TOKEN_FILENAME).is_symlink():
        (gdir / TOKEN_FILENAME).unlink(missing_ok=True)
    present, grant = _read_grant(req_proj, hq_run_id)
    if not present or not grant or grant.get("schema") != 1:
        return False
    try:
        _write_private_atomic(gdir / GRANT_FILENAME, json.dumps(
            {**grant, "revoked": True, "revokedAt": _iso(_utc_now(now)), "revokedReason": str(reason)[:120]},
            ensure_ascii=False,
        ))
        return True
    except (OSError, ValueError):
        return False


def _hq_run_still_active(req_proj: Path, hq_run_id: str, work_dir: Path, core_run_id: str) -> bool:
    status_present, status = _read_optional_no_symlink_under(req_proj, ".moru", "hq", "runs", hq_run_id, "status.json")
    if status_present and (not status or status.get("state") in TERMINAL_HQ_STATES
                           or status.get("sessionClosed") is True or status.get("continuedBy")):
        return False
    ctrl_present, control = _read_optional_no_symlink_under(req_proj, ".moru", "hq", "runs", hq_run_id, "control.json")
    if ctrl_present and (not control or control.get("action") == "stop"):
        return False
    finish_path = work_dir / ".moru" / "runs" / core_run_id / "finish.json"
    return not (finish_path.exists() or finish_path.is_symlink())


def has_raw_agents_grant(
    environ: Mapping[str, str], working_dir: Path, session_id: str | None = None, *, now: datetime | None = None
) -> bool:
    """True only when an active, unexpired HQ-side 0600 grant matches this token, session, and cwd."""
    token = str(environ.get(RAW_AGENTS_GRANT_ENV) or "").strip()
    raw_req_proj = str(environ.get("MORU_HQ_REQUESTING_PROJECT") or "").strip()
    hq_run_id = str(environ.get("MORU_HQ_ATTEMPT_RUN_ID") or "").strip()
    core_run_id = str(environ.get("MORU_CORE_RUN_ID") or "").strip()
    placeholder = str(environ.get("MORU_SUB_RUN_SESSION_ID") or "").strip()
    current_sid = _current_session_id(environ, session_id)
    if not (_GRANT_HEX_RE.fullmatch(token) and raw_req_proj and Path(raw_req_proj).is_absolute()
            and _ID_RE.fullmatch(hq_run_id) and _ID_RE.fullmatch(core_run_id)
            and placeholder and _ID_RE.fullmatch(current_sid)):
        return False
    req_proj = Path(raw_req_proj).resolve()
    present, grant = _read_grant(req_proj, hq_run_id)
    if (not present or not grant or grant.get("schema") != 1 or grant.get("revoked") is not False
            or grant.get("hqRunId") != hq_run_id or grant.get("coreRunId") != core_run_id
            or grant.get("placeholderSessionId") != placeholder
            or Path(str(grant.get("requestingProject") or "/nonexistent")).resolve() != req_proj):
        return False
    grant_work_dir = Path(str(grant.get("workDir") or "/nonexistent")).resolve()
    if _is_inside(req_proj / ".moru" / "hq" / "runs" / hq_run_id, grant_work_dir) or not _is_inside(working_dir, grant_work_dir):
        return False
    expected_digest = str(grant.get("tokenDigest") or "")
    if not _GRANT_HEX_RE.fullmatch(expected_digest) or not hmac.compare_digest(
        hashlib.sha256(token.encode("ascii")).hexdigest(), expected_digest
    ):
        return False
    current_time = _utc_now(now)
    issued, expires = _parse_iso(grant.get("issuedAt")), _parse_iso(grant.get("expiresAt"))
    if not (issued and expires and issued < expires and (expires - issued).total_seconds() <= MAX_TTL_SECONDS
            and current_time < expires and _hq_run_still_active(req_proj, hq_run_id, grant_work_dir, core_run_id)):
        return False
    if grant.get("rebind") is not True:
        return grant.get("sessionId") == current_sid
    return False if current_sid == placeholder else claim_raw_agents_grant_session(req_proj, hq_run_id, current_sid, now=current_time)
