"""`workflow org add|sync|status`: register and update organization guide checkouts.

Registration writes the user-local `~/.moru/orgs.json` that `org_binding.py`
reads. Cloning and fetching use the user's existing Git access; nothing here
stores credentials, and nothing runs on its own -- `start` never syncs.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from org_binding import (
    ORG_ID,
    OrgBindingError,
    exclude_local_index,
    head_commit,
    is_clean,
    load_orgs,
    orgs_file,
    resolve_binding,
    validate_manifest,
)


from support.native_probe_transport import NativeProbe


def add_org_parser(subparsers: Any) -> None:
    org = subparsers.add_parser("org", help="Register, update or inspect organization guides.")
    actions = org.add_subparsers(dest="org_action", required=True)
    add = actions.add_parser("add", help="Clone or register a guide and map remotes to it.")
    add.add_argument("--id", required=True)
    add.add_argument("--remote", help="Guide repository to clone; omit to register an existing checkout.")
    add.add_argument("--root", type=Path, help="Checkout path (default ~/.moru/orgs/<id>).")
    add.add_argument("--match", action="append", default=[], help="Remote pattern such as github.com/acme/*.")
    sync = actions.add_parser("sync", help="Fast-forward guide checkouts from their remote.")
    sync.add_argument("--id", help="Only this guide (default: every registered guide).")
    status = actions.add_parser("status", help="Show registered guides and a project's binding.")
    status.add_argument("--project", type=Path)


def run_org(args: argparse.Namespace) -> int:
    try:
        if args.org_action == "add":
            return _add(args)
        if args.org_action == "sync":
            return _sync(args.id)
        return _status(args.project)
    except OrgBindingError as error:
        print(f"FAIL: {error}")
        return 2


def _add(args: argparse.Namespace) -> int:
    if not ORG_ID.match(args.id):
        print(f"FAIL: org id `{args.id}` must match {ORG_ID.pattern}")
        return 2
    root = (args.root or Path("~/.moru/orgs") / args.id).expanduser().resolve()
    if not root.exists():
        if not args.remote:
            print(f"FAIL: {root} does not exist; pass --remote to clone it")
            return 2
        cloned = _git(None, "clone", "--quiet", args.remote, str(root))
        if cloned.returncode != 0:
            print(f"FAIL: could not clone {args.remote}: {cloned.stderr.strip()}")
            return 2
    validate_manifest(root, args.id)
    exclude_local_index(root)
    orgs = [org for org in load_orgs() if org["id"] != args.id]
    orgs.append({"id": args.id, "root": str(root), "match": args.match})
    _write_orgs(orgs)
    print(f"Registered org `{args.id}` at {root} (commit {head_commit(root)[:12]}), match: {args.match or 'pin only'}")
    return 0


def _sync(org_id: str | None) -> int:
    orgs = [org for org in load_orgs() if org_id in (None, org["id"])]
    if not orgs:
        print(f"FAIL: no registered org{f' `{org_id}`' if org_id else 's'} in {orgs_file()}")
        return 2
    status = 0
    for org in orgs:
        root = Path(org["root"]).expanduser()
        before = head_commit(root)
        if not is_clean(root):
            print(f"FAIL: `{org['id']}` has uncommitted changes at {root}; not updated")
            status = 2
            continue
        fetched = _git(root, "fetch", "--quiet")
        if fetched.returncode != 0:
            # Offline or unreachable: the checkout is left exactly as it was.
            print(f"FAIL: `{org['id']}` could not be updated ({fetched.stderr.strip() or 'fetch failed'}); "
                  f"still at {before[:12]}")
            status = 2
            continue
        merged = _git(root, "merge", "--ff-only", "--quiet", "@{upstream}")
        if merged.returncode != 0:
            print(f"FAIL: `{org['id']}` cannot fast-forward: {merged.stderr.strip()}; still at {before[:12]}")
            status = 2
            continue
        after = head_commit(root)
        change = "unchanged" if after == before else f"{before[:12]} -> {after[:12]}"
        print(f"Synced `{org['id']}`: {change}")
    return status


def _status(project: Path | None) -> int:
    rows = []
    for org in load_orgs():
        root = Path(org["root"]).expanduser()
        rows.append({
            "id": org["id"], "root": str(root), "clean": is_clean(root),
            "head": head_commit(root), "match": str(org.get("match") or "pin only"),
        })
    project_row = None
    try:
        if project is not None:
            binding = resolve_binding(project.resolve())
            project_row = {
                "path": str(project),
                "binding": {"id": binding["id"], "source": binding["binding"]} if binding else None,
            }
    finally:
        _print_status(rows, str(orgs_file()) if not rows else None, project_row)
    return 0


def _print_status(rows: list[dict], registry: str | None, project: dict | None) -> None:
    reply = NativeProbe.request("--completion-probe", "org-status-report", {
        "rows": rows, "registry": registry, "project": project,
    })
    if reply is not None and isinstance(reply.get("text"), str):
        if reply["text"]:
            print(reply["text"])
        return
    if registry is not None:
        print(f"No organization guides registered ({registry}).")
    for row in rows:
        state = "clean" if row["clean"] else "uncommitted changes"
        print(f"- {row['id']}: {row['root']} commit {row['head'][:12] or 'unreadable'} ({state}); "
              f"match {row['match']}")
    if project is not None:
        binding = project["binding"]
        print(f"Project {project['path']}: "
              + (f"bound to `{binding['id']}` by {binding['source']}" if binding else "no organization guide"))


def _write_orgs(orgs: list[dict[str, Any]]) -> None:
    path = orgs_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps({"orgs": orgs}, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _git(root: Path | None, *args: str) -> subprocess.CompletedProcess[str]:
    command = ["git", *(["-C", str(root)] if root else []), *args]
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        return subprocess.CompletedProcess(command, 1, "", str(error))
