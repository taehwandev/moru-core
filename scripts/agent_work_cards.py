#!/usr/bin/env python3
"""User-local work cards that carry one line of unfinished work across sessions.

Owner: work-card storage. Allowed: one SQLite file under the global Moru state
directory. Forbidden: prompts, transcripts, logs, sync, or any authority.
Callers: agent-hook start/finish/cancel; tests: test_agent_work_cards.

A card is keyed by repository and work id, so every continued run of the same
work updates one card and every worktree of a repository shares one board. The
content-free delegation queue in agent_scheduler is a separate concern.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from agent_repository_key import repository_key
from support.global_state import project_state_dir_target
from agent_state_read import REGISTRY_FILENAME
from support.global_state import global_state_dir, user_store_write_error
from support.native_cards import NativeCards
from support.native_card_write import NativeCardWrite
from support.native_probe_transport import NativeProbe


# Version 3 retains the runtime session after a task worktree is removed.
SCHEMA_VERSION = 3
STORE_NAME = "work-cards"
DATABASE_NAME = "cards.sqlite3"
WORK_ID_RE = re.compile(r"[0-9a-f]{32}\Z")
STATES = ("active", "done", "cancelled")
MAX_SUMMARY_CHARS = 200
MAX_RECALL_ITEMS = 3
# How many other open cards one start examines against their run registries.
MAX_LIVENESS_CHECKS = 20
# Any card idle this long is dropped, active ones included: an abandoned
# session's card, or one left by a test run in a throwaway repository, would
# otherwise stay forever.
IDLE_RETENTION = timedelta(days=90)

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS cards (
    repo TEXT NOT NULL,
    work_id TEXT NOT NULL,
    summary TEXT NOT NULL,
    command TEXT NOT NULL,
    project TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN {STATES}),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    run_id TEXT NOT NULL DEFAULT '',
    runtime TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (repo, work_id)
)
"""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _exact_card_reply(reply: object, expected: dict[str, Any]) -> dict[str, Any]:
    if (
        isinstance(reply, dict) and reply == expected
        and all(type(reply[k]) is type(expected[k]) for k in expected)
    ):
        return reply
    return expected


def _check_version(connection: sqlite3.Connection) -> int:
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    ok = version in (0, 1, 2, SCHEMA_VERSION)
    expected = {"valid": True, "version": version} if ok else {
        "valid": False, "error": f"unsupported work-card schema version {version}",
    }
    if type(version) is int:
        reply = NativeProbe.request("--completion-probe", "work-cards-validate-inputs", {
            "kind": "schema_version", "version": version,
        })
        verdict = _exact_card_reply(reply, expected)
    else:
        verdict = expected
    if not verdict["valid"]:
        connection.close()
        raise ValueError(verdict["error"])
    return version


def _connect() -> sqlite3.Connection:
    """The write path: creates the store and brings its schema current."""
    refusal = user_store_write_error()
    if refusal:
        raise ValueError(refusal)
    directory = global_state_dir() / STORE_NAME
    if directory.is_symlink():
        raise ValueError("work-card directory must not be a symlink")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    connection = sqlite3.connect(directory / DATABASE_NAME, timeout=2)
    connection.row_factory = sqlite3.Row
    try:
        if NativeCardWrite.bootstrap(connection) is not None:
            return connection
    except ValueError:
        connection.close()  # Original _check_version closes unsupported stores.
        raise
    connection.execute("PRAGMA journal_mode=WAL")
    _check_version(connection)
    connection.execute(_SCHEMA)
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(cards)")}
    for column in ("run_id", "runtime", "session_id"):
        if column not in columns:
            connection.execute(f"ALTER TABLE cards ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return connection


def _connect_readonly() -> sqlite3.Connection | None:
    """The lookup path: never creates a directory, database, table or pragma.

    None means there is nothing to read yet, which a lookup reports as empty.
    """
    path = global_state_dir() / STORE_NAME / DATABASE_NAME
    if path.parent.is_symlink() or not path.is_file():
        return None
    uri = f"{path.resolve().as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=2)
    try:
        _check_version(connection)
    except sqlite3.OperationalError:
        # Some SQLite builds cannot open a WAL store read-only once the last
        # writer removed its shared-memory file. Without that file no WAL
        # content is pending, so the main file alone is the whole store.
        connection.close()
        connection = sqlite3.connect(f"{uri}&immutable=1", uri=True, timeout=2)
        _check_version(connection)
    connection.row_factory = sqlite3.Row
    table = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'cards'"
    ).fetchone()
    if table is None:
        connection.close()
        return None
    return connection


def _summary(text: str) -> str:
    text = " ".join(str(text or "").split())
    if not text or not text.isprintable():
        raise ValueError("card summary must be one printable line")
    return text[:MAX_SUMMARY_CHARS]


def _work_id(work_id: str) -> str:
    if not WORK_ID_RE.fullmatch(str(work_id or "")):
        raise ValueError("invalid work id")
    return work_id


def open_card(
    project: Path, work_id: str, *, summary: str, command: str, run_id: str = "",
    runtime: str = "", session_id: str = "",
) -> None:
    """Create the work's card, or reactivate it when a continued run starts."""
    now = _now()
    raw_run_id = str(run_id or "")
    run_id = _work_id(run_id) if run_id else work_id
    with closing(_connect()) as connection, connection:
        checked_wid = _work_id(work_id)
        checked_summary = _summary(summary)
        expected = {"valid": True, "work_id": checked_wid, "run_id": run_id, "summary": checked_summary}
        verdict = _exact_card_reply(
            NativeProbe.request("--completion-probe", "work-cards-validate-inputs", {
                "kind": "open", "work_id": str(work_id or ""),
                "run_id": raw_run_id, "summary": str(summary or ""),
            }),
            expected,
        )
        values = (repository_key(project), verdict["work_id"], verdict["summary"], command,
                  str(project.resolve()), now.isoformat(), now.isoformat(), verdict["run_id"], runtime, session_id)
        if NativeCardWrite.open(connection, values, now, IDLE_RETENTION) is not None:
            return
        connection.execute(
            "INSERT INTO cards (repo, work_id, summary, command, project, state, "
            "created_at, updated_at, run_id, runtime, session_id) "
            "VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?) "
            "ON CONFLICT (repo, work_id) DO UPDATE SET summary = excluded.summary, "
            "command = excluded.command, project = excluded.project, "
            "state = 'active', updated_at = excluded.updated_at, run_id = excluded.run_id, "
            "runtime = excluded.runtime, session_id = excluded.session_id",
            values,
        )
        connection.execute(
            "DELETE FROM cards WHERE updated_at < ?", ((now - IDLE_RETENTION).isoformat(),)
        )


def settle_card(project: Path, work_id: str, state: str) -> bool:
    """Move an active card to a settled state; True when a card changed."""
    if state not in STATES[1:]:
        expected = {"valid": False, "error": f"cards settle only to {STATES[1:]}"}
        verdict = _exact_card_reply(
            NativeProbe.request("--completion-probe", "work-cards-validate-inputs", {
                "kind": "settle", "work_id": str(work_id or ""), "state": str(state or ""),
            }),
            expected,
        )
        raise ValueError(verdict["error"])
    with closing(_connect()) as connection, connection:
        checked_wid = _work_id(work_id)
        expected = {"valid": True, "work_id": checked_wid, "state": state}
        verdict = _exact_card_reply(
            NativeProbe.request("--completion-probe", "work-cards-validate-inputs", {
                "kind": "settle", "work_id": checked_wid, "state": state,
            }),
            expected,
        )
        values = (verdict["state"], _now().isoformat(), repository_key(project), verdict["work_id"])
        native = NativeCardWrite.settle(connection, values)
        if native is not None:
            return native
        changed = connection.execute(
            "UPDATE cards SET state = ?, updated_at = ? "
            "WHERE repo = ? AND work_id = ? AND state = 'active'",
            values,
        ).rowcount
    return bool(changed)


def list_cards(project: Path, *, include_settled: bool = False) -> list[dict[str, Any]]:
    """Read cards without writing anything; a missing store lists nothing."""
    native = NativeCards.list(project, include_settled)
    if native is not None:
        return native
    states = STATES if include_settled else ("active",)
    connection = _connect_readonly()
    if connection is None:
        return []
    with closing(connection):
        rows = connection.execute(
            f"SELECT * FROM cards WHERE repo = ? AND state IN ({','.join('?' * len(states))}) "
            "ORDER BY updated_at DESC",
            (repository_key(project), *states),
        ).fetchall()
    cards = []
    for row in rows:
        card = dict(row)
        card.pop("repo", None)
        card.setdefault("run_id", "")  # a version 1 store has no run ids yet
        card.setdefault("runtime", "")
        card.setdefault("session_id", "")
        cards.append(card)
    return cards


def _registry_runs(project: Path, cache: dict[Path, dict[str, str]]) -> dict[str, str]:
    """Run id -> state from a project's registry; read only, empty when absent."""
    if project not in cache:
        runs: dict[str, str] = {}
        try:
            payload = json.loads((project_state_dir_target(project) / REGISTRY_FILENAME).read_text(encoding="utf-8"))
            for run in payload.get("runs", []) if isinstance(payload, dict) else []:
                if isinstance(run, dict) and isinstance(run.get("run_id"), str):
                    runs[run["run_id"]] = str(run.get("state") or "")
        except (OSError, ValueError, AttributeError):
            pass
        cache[project] = runs
    return cache[project]


def _stale_state(card: dict[str, Any], cache: dict[Path, dict[str, str]]) -> str:
    """"" for unfinished work, else the state an abandoned card settles to.

    A card is unfinished only while its project still exists and that
    project's registry holds its run in an unsettled state. A removed
    worktree, a missing registry or an unknown run all mean nobody can finish
    it any more; a run the registry already settled means its card missed the
    closeout that would have settled it.
    """
    from agent_run_registry import SETTLED_RUN_STATES

    project = Path(card["project"])
    exists = project.is_dir()
    state = _registry_runs(project, cache).get(card.get("run_id") or card["work_id"], "") if exists else ""
    if not exists or not state:
        settled = "cancelled"
    elif state in SETTLED_RUN_STATES:
        settled = "done" if state == "completed" else "cancelled"
    else:
        settled = ""
    verdict = _exact_card_reply(
        NativeProbe.request("--completion-probe", "work-cards-stale-state", {
            "project_exists": exists, "registry_state": state,
        }),
        {"settled_state": settled, "is_stale": bool(settled)},
    )
    return verdict["settled_state"]


def _settle_card_pairs(project: Path, pairs) -> None:
    try:
        for work_id, state in pairs:
            settle_card(project, work_id, state)
    except (OSError, ValueError, sqlite3.Error):
        pass  # Settling is housekeeping; the listing already excludes them.


def open_card_lines(project: Path, current_work_id: str, *, settle_stale: bool = False) -> list[str]:
    """Name other unfinished work in this repository as reference context.

    At most MAX_LIVENESS_CHECKS cards are checked; the rest are only counted.
    `settle_stale` (the start path) also settles the abandoned ones it found.
    """
    native = NativeCards.context(project, current_work_id)
    if native is not None:
        _settle_card_pairs(project, native["stale"] if settle_stale else ())
        return native["lines"]
    others = [card for card in list_cards(project) if card["work_id"] != current_work_id]
    if not others:
        return []
    cache: dict[Path, dict[str, str]] = {}
    live, stale = [], []
    for card in others[:MAX_LIVENESS_CHECKS]:
        settled = _stale_state(card, cache)
        (stale if settled else live).append((card, settled))
    _settle_card_pairs(project, ((card["work_id"], state) for card, state in stale) if settle_stale else ())
    unchecked = max(0, len(others) - MAX_LIVENESS_CHECKS)
    if not live and not unchecked:
        expected_lines: list[str] = []
        hidden = 0
    else:
        lines = [
            f"- {card['work_id']} [{card['command']}, {card['updated_at'][:10]}] {card['summary']}"
            for card, _settled in live[:MAX_RECALL_ITEMS]
        ]
        hidden = len(live) - len(lines) + unchecked
        if hidden:
            lines.append(f"- {hidden} more: `work-cards list`")
        expected_lines = [
            "Open work cards in this repository (reference only; close finished ones with "
            "`work-cards close <work id>`):",
            *lines,
        ]
    verdict = _exact_card_reply(
        NativeProbe.request("--completion-probe", "work-cards-context-lines", {
            "live": [
                {"work_id": str(c["work_id"]), "command": str(c["command"]),
                 "updated_at": str(c["updated_at"]), "summary": str(c["summary"])}
                for c, _ in live
            ],
            "unchecked": unchecked,
            "max_items": MAX_RECALL_ITEMS,
        }),
        {"lines": expected_lines, "hidden": hidden},
    )
    return verdict["lines"]


def _evidence_work_id(evidence: Path) -> str:
    payload = json.loads(evidence.read_text(encoding="utf-8"))
    return _work_id(str((payload.get("work") or {}).get("id") or ""))


def start_lines(project: Path, evidence: Path, *, summary: str, command: str) -> list[str]:
    """Open this run's card and name the repository's other open cards.

    Cards are optional reference state, so a missing summary or an unusable
    store leaves the admitted run untouched instead of failing start.
    """
    try:
        work_id = _evidence_work_id(evidence)
        # Run evidence lives at `.moru/runs/<run id>/preflight.json`.
        run_id = evidence.parent.name if WORK_ID_RE.fullmatch(evidence.parent.name) else ""
        if summary.strip():
            try:
                payload = json.loads(evidence.read_text(encoding="utf-8"))
                session = payload.get("runtime_session") or {}
                if not isinstance(session, dict):
                    session = {}
                open_card(project, work_id, summary=summary, command=command, run_id=run_id,
                          runtime=str(session.get("runtime") or ""),
                          session_id=str(session.get("session_id") or ""))
            except (OSError, ValueError, sqlite3.Error):
                pass  # An unwritable store still lets the other cards be named.
        return open_card_lines(project, work_id, settle_stale=True)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        return []


def settle_from_evidence(project: Path, evidence: Path, state: str) -> None:
    """Settle the card of the run this evidence records; never fails its hook."""
    try:
        settle_card(project, _evidence_work_id(evidence), state)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        return


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--project", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest="command", required=True)
    list_parser = commands.add_parser("list")
    list_parser.add_argument("--all", action="store_true", help="include done and cancelled cards")
    commands.add_parser("resume", help="choose a task by its summary and resume its Codex session")
    close_parser = commands.add_parser("close")
    close_parser.add_argument("work_id")
    close_parser.add_argument("--state", choices=STATES[1:], default="done")
    args = parser.parse_args(argv)
    project = args.project.resolve()
    try:
        if args.command == "resume":
            from agent_work_card_resume import resume_task
            return resume_task(project)
        if args.command == "list":
            _exact_card_reply(
                NativeProbe.request("--completion-probe", "work-cards-cli-close", {
                    "command": "list", "include_settled": bool(args.all),
                }),
                {"valid": True, "mutating": False, "include_settled": bool(args.all)},
            )
            result: Any = list_cards(project, include_settled=args.all)
        else:
            changed = settle_card(project, args.work_id, args.state)
            expected_cli = (
                {"valid": True, "found": True, "output": {"work_id": args.work_id, "state": args.state}}
                if changed else {
                    "valid": True, "found": False,
                    "error": "work cards: no active card with that work id in this repository",
                }
            )
            verdict = _exact_card_reply(
                NativeProbe.request("--completion-probe", "work-cards-cli-close", {
                    "command": "close", "work_id": args.work_id, "state": args.state, "changed": changed,
                }),
                expected_cli,
            )
            if not verdict["found"]:
                parser.exit(2, f"{verdict['error']}\n")
            result = verdict["output"]
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(2, f"work cards: {error}\n")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
