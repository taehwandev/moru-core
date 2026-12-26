#!/usr/bin/env python3
"""Opt-in worker scope and secret pretool firewall gate.

owner: ScopeFirewall; allowed imports: Python stdlib and support.native_probe_transport;
forbidden imports: workflow mutators, direct subprocess execution, network;
callers/tests: PreToolUse hook (opt-in via MORU_SCOPE_FIREWALL=1), tests/test_claude_pretool_scope_firewall.py, tests/test_codex_pretool_policy_native.py;
verification: python3 -m unittest tests.test_claude_pretool_scope_firewall tests.test_codex_pretool_policy_native.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, NamedTuple

from support.native_probe_transport import NativeProbe

WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
READ_TOOLS = frozenset({"Read", "Grep", "Glob"})
SAFE_ENV_TEMPLATES = frozenset({
    ".env.example",
    ".env.sample",
    ".env.template",
    ".env.dist",
    ".env.defaults",
    ".env.schema",
})
BASH_SECRET_ENV_RE = re.compile(
    r"(?:^|[\s'\"/])\.env(?:\.(?!example\b|sample\b|template\b|dist\b|defaults\b|schema\b)[A-Za-z0-9_.-]+)?(?=$|[\s'\"])"
)


class _Scope(NamedTuple):
    project_root: Path
    rules_root: Path | None
    owned: list[str]
    forbidden: list[str]


def _denied(code: str, reason: str) -> dict[str, Any]:
    return {"allowed": False, "code": code, "reason": reason}


def _invalid_verdict(target_path: str) -> dict[str, Any] | None:
    if target_path and "\x00" not in target_path:
        return None
    return _denied("invalid_path", "Empty or invalid target path")


def _outside_verdict(target_path: str) -> dict[str, Any]:
    return _denied("outside_repo", f"Path escapes bound project root: {target_path}")


class ScopeFirewall:
    """Enforces repo containment, secret-file denial, and worker owned/forbidden write scopes."""

    @staticmethod
    def _is_secret_env(rel_posix: str) -> bool:
        name = Path(rel_posix).name.lower()
        if name in SAFE_ENV_TEMPLATES:
            return False
        if any(name.endswith(suffix) for suffix in (".example", ".sample", ".template", ".dist", ".defaults", ".schema")):
            return False
        return name == ".env" or name.startswith(".env.")

    @staticmethod
    def _normalize_pattern(raw: str) -> str:
        pat = raw.strip()
        while pat.startswith("./"):
            pat = pat[2:]
        return pat.lstrip("/")

    @classmethod
    def _matches_any(cls, rel_posix: str, patterns: list[str]) -> bool:
        for raw in patterns:
            pat = cls._normalize_pattern(raw)
            if not pat:
                continue
            if rel_posix == pat or rel_posix.startswith(pat.rstrip("/") + "/"):
                return True
            if fnmatch.fnmatch(rel_posix, pat):
                return True
        return False

    @classmethod
    def evaluate(cls, *, tool_name: str, target_path: str, **scope: Any) -> dict[str, Any]:
        """Judge one call. Scope options are those of evaluate_batch."""
        return cls.evaluate_batch([(tool_name, target_path)], **scope)[0]

    @classmethod
    def evaluate_batch(
        cls,
        checks: list[tuple[str, str]],
        *,
        project_root: Path,
        owned_scope: list[str] | None = None,
        forbidden_scope: list[str] | None = None,
        rules_root: Path | None = None,
    ) -> list[dict[str, Any]]:
        """Judge (tool, target) calls in order and stop after the first denial."""
        scope = _Scope(project_root, rules_root, list(owned_scope or []), list(forbidden_scope or []))
        verdicts = _native_verdicts(checks, scope)
        if verdicts is not None:
            return verdicts
        verdicts = []
        single_file_check = len(checks) == 1 and checks[0][0] in WRITE_TOOLS | READ_TOOLS
        for tool_name, target_path in checks:
            verdict = cls._local_verdict(tool_name, target_path, scope)
            if single_file_check:
                verdict = _verify_single_policy(tool_name, target_path, scope, verdict)
            verdicts.append(verdict)
            if not verdicts[-1]["allowed"]:
                break
        return verdicts

    @classmethod
    def _local_verdict(cls, tool_name: str, target_path: str, scope: _Scope) -> dict[str, Any]:
        if tool_name == "Bash":
            if BASH_SECRET_ENV_RE.search(target_path or ""):
                return _denied("secret_env_blocked", "Bash command references a secret .env file")
            return {"allowed": True, "code": "ok", "reason": "Bash command allowed"}

        invalid = _invalid_verdict(target_path)
        if invalid is not None:
            return invalid

        root = scope.project_root.resolve()
        candidate = Path(target_path)
        resolved = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()

        # Allow read-only access to Moru Core rules docs when explicitly bound.
        if tool_name in READ_TOOLS and scope.rules_root is not None:
            try:
                verdict = cls._rules_verdict(resolved.relative_to(scope.rules_root.resolve()).as_posix())
                if verdict is not None:
                    return verdict
            except ValueError:
                pass

        try:
            rel_posix = resolved.relative_to(root).as_posix()
        except ValueError:
            return _outside_verdict(target_path)
        return cls._scope_verdict(tool_name, rel_posix, scope)

    @classmethod
    def _rules_verdict(cls, rules_rel: str) -> dict[str, Any] | None:
        if cls._is_secret_env(rules_rel):
            return None
        return {"allowed": True, "code": "ok_rules_read", "reason": "Allowed Moru rules read", "relative_path": rules_rel}

    @classmethod
    def _scope_verdict(cls, tool_name: str, rel_posix: str, scope: _Scope) -> dict[str, Any]:
        """Apply the name and glob rules to a path already resolved inside the project."""
        if cls._is_secret_env(rel_posix):
            return _denied(
                "secret_env_blocked", f"Access to secret env file is blocked by scope firewall: {rel_posix}"
            )

        if tool_name in WRITE_TOOLS:
            if cls._matches_any(rel_posix, scope.forbidden):
                return _denied("forbidden_scope", f"Write targets forbidden_scope: {rel_posix}")
            if scope.owned and not cls._matches_any(rel_posix, scope.owned):
                return _denied("outside_owned_scope", f"Write falls outside worker owned_scope: {rel_posix}")

        return {"allowed": True, "code": "ok", "reason": "Allowed within bound scope", "relative_path": rel_posix}


def _verify_single_policy(
    tool_name: str, target_path: str, scope: _Scope, expected: dict[str, Any]
) -> dict[str, Any]:
    """Fallback single-item pure policy verification when batch path probe declines."""
    rel_posix: str | None = None
    rules_rel: str | None = None
    if target_path and "\x00" not in target_path:
        root = scope.project_root.resolve()
        candidate = Path(target_path)
        resolved = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
        if tool_name in READ_TOOLS and scope.rules_root is not None:
            try:
                rules_rel = resolved.relative_to(scope.rules_root.resolve()).as_posix()
            except ValueError:
                rules_rel = None
        try:
            rel_posix = resolved.relative_to(root).as_posix()
        except ValueError:
            rel_posix = None
    try:
        from support.native_probe_transport import NativeProbe as _Probe

        if (tool_name in WRITE_TOOLS and scope.owned and scope.forbidden and rel_posix is not None
                and expected["code"] in {"ok", "forbidden_scope", "outside_owned_scope"}
                and not any(re.search(r"[*?\[]", p) for p in scope.owned + scope.forbidden)):
            reply = _Probe.request("--completion-probe", "claude-scope-prefix", {
                "path": rel_posix,
                "owned": [ScopeFirewall._normalize_pattern(p) for p in scope.owned],
                "forbidden": [ScopeFirewall._normalize_pattern(p) for p in scope.forbidden],
            })
        else:
            reply = _Probe.request("--completion-probe", "codex-pretool-scope-firewall", {
                "tool_name": tool_name,
                "target_path": target_path or "",
                "rel_posix": rel_posix,
                "rules_rel_posix": rules_rel,
                "owned_scope": scope.owned,
                "forbidden_scope": scope.forbidden,
            })
    except (ImportError, OSError, ValueError, RuntimeError):
        return expected
    return reply if type(reply) is dict and reply.get("allowed") is expected["allowed"] and reply == expected else expected


def _native_verdicts(checks: list[tuple[str, str]], scope: _Scope) -> list[dict[str, Any]] | None:
    """Resolve and judge paths in Rust; None selects the local rules."""
    if not checks or any(tool not in WRITE_TOOLS | READ_TOOLS for tool, _ in checks):
        return None
    rules_root = scope.rules_root
    try:
        from support.native_probe_transport import NativeProbe as _Probe

        reply = _Probe.request("--completion-probe", "scope-firewall-verdicts", {
            "root": str(scope.project_root.absolute()),
            "rules_root": None if rules_root is None else str(rules_root.absolute()),
            "owned": scope.owned,
            "forbidden": scope.forbidden,
            "checks": [list(check) for check in checks],
        })
    except (ImportError, OSError, ValueError, RuntimeError):
        return None
    rows = reply["verdicts"] if type(reply) is dict and set(reply) == {"verdicts"} else None
    if type(rows) is not list or not 0 < len(rows) <= len(checks):
        return None
    verdicts: list[dict[str, Any]] = []
    for (tool_name, target_path), row in zip(checks, rows):
        verdict = _replayed_verdict(tool_name, target_path, row, scope)
        if verdict is None or (verdicts and not verdicts[-1]["allowed"]):
            return None
        verdicts.append(verdict)
    # A reply may stop early only at a denial.
    return verdicts if len(rows) == len(checks) or not verdicts[-1]["allowed"] else None


def _replayed_verdict(tool_name: str, target_path: str, row: Any, scope: _Scope) -> dict[str, Any] | None:
    """Rust supplies the resolved path. Replay every name rule on it before accepting the code."""
    if type(row) is not dict or set(row) != {"code", "path"}:
        return None
    code, path = row["code"], row["path"]
    verdict = _invalid_verdict(target_path)
    if verdict is None and path is None:
        verdict = _outside_verdict(target_path)
    elif verdict is None:
        if type(path) is not str or not path or path.startswith("/") or ".." in path.split("/"):
            return None
        if code == "ok_rules_read":
            readable = tool_name in READ_TOOLS and scope.rules_root is not None
            verdict = ScopeFirewall._rules_verdict(path) if readable else None
        else:
            verdict = ScopeFirewall._scope_verdict(tool_name, path, scope)
    return verdict if verdict is not None and verdict["code"] == code else None


def _emit_deny(reason: str) -> None:
    expected = json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }, ensure_ascii=False)
    try:
        reply = NativeProbe.request("--completion-probe", "claude-scope-denial", {"reason": reason})
    except (OSError, ValueError, RuntimeError, ImportError):
        reply = None
    if type(reply) is dict and type(reply.get("line")) is str and reply == {"line": expected}:
        print(reply["line"])
    else:
        print(expected)


def main() -> int:
    if os.environ.get("MORU_SCOPE_FIREWALL") != "1":
        return 0
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, UnicodeDecodeError):
        _emit_deny("Scope firewall fail-closed: malformed PreToolUse JSON payload")
        return 0
    if not isinstance(payload, dict):
        _emit_deny("Scope firewall fail-closed: non-object PreToolUse payload")
        return 0
    tool_name = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    if tool_name == "Bash":
        target_path = str(tool_input.get("command") or "")
    elif tool_name in WRITE_TOOLS or tool_name in READ_TOOLS:
        target_path = str(tool_input.get("file_path") or tool_input.get("path") or "")
        if not target_path:
            return 0
    else:
        return 0
    project_root = Path(os.environ.get("MORU_PROJECT_ROOT") or os.getcwd())
    rules_env = os.environ.get("MORU_RULES_ROOT")
    rules_root = Path(rules_env) if rules_env else None
    owned = [p for p in os.environ.get("MORU_OWNED_SCOPE", "").split(",") if p.strip()]
    forbidden = [p for p in os.environ.get("MORU_FORBIDDEN_SCOPE", "").split(",") if p.strip()]
    verdict = ScopeFirewall.evaluate(
        tool_name=tool_name,
        target_path=target_path,
        project_root=project_root,
        owned_scope=owned,
        forbidden_scope=forbidden,
        rules_root=rules_root,
    )
    if verdict["allowed"]:
        return 0
    _emit_deny(verdict["reason"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
