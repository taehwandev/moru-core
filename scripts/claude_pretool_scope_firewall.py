#!/usr/bin/env python3
"""Opt-in worker scope and secret pretool firewall gate.

owner: ScopeFirewall; allowed imports: Python stdlib and support.native_probe_transport;
forbidden imports: workflow mutators, subprocess execution, network;
callers/tests: PreToolUse hook (opt-in via MORU_SCOPE_FIREWALL=1), tests/test_claude_pretool_scope_firewall.py;
verification: python3 -m unittest tests/test_claude_pretool_scope_firewall.py.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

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
BASH_SECRET_ENV_RE = re.compile(r"(?:^|[\s'\"/])\.env(?:\.(?!example\b|sample\b|template\b|dist\b|defaults\b|schema\b)[A-Za-z0-9_.-]+)?(?=$|[\s'\"])")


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
    def _evaluate_reference(
        cls,
        *,
        tool_name: str,
        target_path: str,
        rel_posix: str | None,
        rules_rel: str | None,
        owned: list[str],
        forbidden: list[str],
    ) -> dict[str, Any]:
        if tool_name == "Bash":
            if BASH_SECRET_ENV_RE.search(target_path or ""):
                return {
                    "allowed": False,
                    "code": "secret_env_blocked",
                    "reason": "Bash command references a secret .env file",
                }
            return {"allowed": True, "code": "ok", "reason": "Bash command allowed"}
        if not target_path or "\x00" in target_path:
            return {"allowed": False, "code": "invalid_path", "reason": "Empty or invalid target path"}
        if tool_name in READ_TOOLS and rules_rel is not None and not cls._is_secret_env(rules_rel):
            return {"allowed": True, "code": "ok_rules_read", "reason": "Allowed Moru rules read", "relative_path": rules_rel}
        if rel_posix is None:
            return {"allowed": False, "code": "outside_repo", "reason": f"Path escapes bound project root: {target_path}"}
        if cls._is_secret_env(rel_posix):
            return {"allowed": False, "code": "secret_env_blocked", "reason": f"Access to secret env file is blocked by scope firewall: {rel_posix}"}
        if tool_name in WRITE_TOOLS:
            if forbidden and cls._matches_any(rel_posix, forbidden):
                return {"allowed": False, "code": "forbidden_scope", "reason": f"Write targets forbidden_scope: {rel_posix}"}
            if owned and not cls._matches_any(rel_posix, owned):
                return {"allowed": False, "code": "outside_owned_scope", "reason": f"Write falls outside worker owned_scope: {rel_posix}"}
        return {"allowed": True, "code": "ok", "reason": "Allowed within bound scope", "relative_path": rel_posix}

    @classmethod
    def evaluate(
        cls,
        *,
        tool_name: str,
        target_path: str,
        project_root: Path,
        owned_scope: list[str] | None = None,
        forbidden_scope: list[str] | None = None,
        rules_root: Path | None = None,
    ) -> dict[str, Any]:
        owned, forbidden = list(owned_scope or []), list(forbidden_scope or [])
        rel_posix: str | None = None
        rules_rel: str | None = None
        if tool_name != "Bash" and target_path and "\x00" not in target_path:
            root = project_root.resolve()
            candidate = Path(target_path)
            resolved = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
            if tool_name in READ_TOOLS and rules_root is not None:
                try:
                    rules_rel = resolved.relative_to(rules_root.resolve()).as_posix()
                except ValueError:
                    rules_rel = None
            try:
                rel_posix = resolved.relative_to(root).as_posix()
            except ValueError:
                rel_posix = None
        expected = cls._evaluate_reference(
            tool_name=tool_name, target_path=target_path or "",
            rel_posix=rel_posix, rules_rel=rules_rel, owned=owned, forbidden=forbidden,
        )
        reply = NativeProbe.request("--completion-probe", "codex-pretool-scope-firewall", {
            "tool_name": tool_name, "target_path": target_path or "",
            "rel_posix": rel_posix, "rules_rel_posix": rules_rel,
            "owned_scope": owned, "forbidden_scope": forbidden,
        })
        if isinstance(reply, dict) and reply == expected:
            return reply
        return expected


def _emit_deny(reason: str) -> None:
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }, ensure_ascii=False))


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
