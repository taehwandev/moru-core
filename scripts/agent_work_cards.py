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


def _lifecycle_policy(payload: dict[str, Any], expected: dict[str, Any]) -> dict[str, Any]:
    return _exact_card_reply(NativeProbe.request("--completion-probe", "work-cards-lifecycle-policy", payload), expected)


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
    version = _check_version(connection)
    connection.execute(_SCHEMA)
    cols = sorted({row["name"] for row in connection.execute("PRAGMA table_info(cards)")})
    missing = [c for c in ("run_id", "runtime", "session_id") if c not in cols]
    alters = [f"ALTER TABLE cards ADD COLUMN {c} TEXT NOT NULL DEFAULT ''" for c in missing]
    mig = _lifecycle_policy({"kind": "plan_schema_migration", "version": version, "existing_columns": cols},
                            {"valid": True, "missing_columns": missing, "alter_statements": alters, "target_version": SCHEMA_VERSION})
    for sql in mig["alter_statements"]:
        connection.execute(sql)
    connection.execute(f"PRAGMA user_version = {mig['target_version']}")
    return connection


def _read_plan(directory_symlink: bool, database_file: bool) -> dict[str, Any]:
    expected = {"open": False} if directory_symlink or not database_file else {
        "open": True, "primary": "?mode=ro", "version_error_retry": "?mode=ro&immutable=1",
    }
    try:
        reply = NativeProbe.request("--completion-probe", "work-cards-read-plan", {
            "directory_symlink": directory_symlink, "database_file": database_file,
        })
    except (OSError, RuntimeError, ValueError, TypeError):
        return expected
    return _exact_card_reply(reply, expected)


def _connect_readonly() -> sqlite3.Connection | None:
    """The lookup path: never creates a directory, database, table or pragma.

    None means there is nothing to read yet, which a lookup reports as empty.
    """
    path = global_state_dir() / STORE_NAME / DATABASE_NAME
    linked = path.parent.is_symlink()
    # Resolve before the probe so it cannot widen the link-check window.
    uri = path.resolve().as_uri() if not linked and path.is_file() else None
    plan = _read_plan(linked, uri is not None)
    if not plan["open"]:
        return None
    connection = sqlite3.connect(uri + plan["primary"], uri=True, timeout=2)
    try:
        _check_version(connection)
    except sqlite3.OperationalError:
        # Some SQLite builds cannot open a WAL store read-only once the last
        # writer removed its shared-memory file. Without that file no WAL
        # content is pending, so the main file alone is the whole store.
        connection.close()
        connection = sqlite3.connect(uri + plan["version_error_retry"], uri=True, timeout=2)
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
    raw_rows = [dict(row) for row in rows]
    cards = [{k: v for k, v in r.items() if k != "repo"} | {c: r.get(c, "") for c in ("run_id", "runtime", "session_id") if c not in r}
             for r in raw_rows]
    if raw_rows and len(raw_rows) <= 256 and all(
        isinstance(v, (str, int, float, bool, type(None))) and (not isinstance(v, float) or (v == v and abs(v) != float("inf")))
        for r in raw_rows for v in r.values()
    ):
        return _lifecycle_policy({"kind": "normalize_list_rows", "rows": raw_rows}, {"cards": cards})["cards"]
    return cards


def _registry_runs(project: Path, cache: dict[Path, dict[str, str]]) -> dict[str, str]:
    """Run id -> state from a project's registry; read only, empty when absent."""
    if project not in cache:
        runs: dict[str, str] = {}
        try:
            payload = json.loads((project_state_dir_target(project) / REGISTRY_FILENAME).read_text(encoding="utf-8"))
        except (OSError, ValueError, AttributeError):
            cache[project] = runs
            return runs
        type_error = False
        try:
            for run in payload.get("runs", []) if isinstance(payload, dict) else []:
                if isinstance(run, dict) and isinstance(run.get("run_id"), str):
                    runs[run["run_id"]] = str(run.get("state") or "")
        except TypeError:
            type_error = True
        verdict = _lifecycle_policy({"kind": "parse_registry_runs", "payload": payload},
                                    {"type_error": True} if type_error else {"type_error": False, "runs": runs})
        if verdict.get("type_error"):
            raise TypeError("registry runs field is not iterable")
        cache[project] = verdict["runs"]
    return cache[project]


def _card_observation(card, cache):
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
    return {"project_exists": exists, "registry_state": state}, settled


def _stale_state(card: dict[str, Any], cache: dict[Path, dict[str, str]]) -> str:
    row, settled = _card_observation(card, cache)
    verdict = _exact_card_reply(
        NativeProbe.request("--completion-probe", "work-cards-stale-state", row),
        {"settled_state": settled, "is_stale": bool(settled)},
    )
    return verdict["settled_state"]


def _partition_checked(checked):
    cache = {}
    if len(checked) == 1:
        card = checked[0]
        state = _stale_state(card, cache)
        return ([], [(card, state)]) if state else ([(card, "")], [])
    rows, live, stale = [], [], []
    for index, card in enumerate(checked):
        row, state = _card_observation(card, cache)
        rows.append(row)
        if state:
            stale.append([index, state])
        else:
            live.append(index)
    expected = {"live": live, "stale": stale}
    try:
        reply = NativeProbe.request("--completion-probe", "work-cards-partition", {"rows": rows})
    except (OSError, RuntimeError, ValueError):
        reply = None
    plan = _exact_card_reply(reply, expected)
    if any(type(i) is not int for i in plan["live"]) or any(type(i) is not int for i, _ in plan["stale"]):
        plan = expected
    return ([(checked[i], "") for i in plan["live"]],
            [(checked[i], state) for i, state in plan["stale"]])


def _settle_card_pairs(project: Path, pairs) -> None:
    try:
        for work_id, state in pairs:
            settle_card(project, work_id, state)
    except (OSError, ValueError, sqlite3.Error):
        pass  # Settling is housekeeping; the listing already excludes them.


def _liveness_plan(work_ids: list[str], current: str) -> dict[str, Any]:
    indices = []
    unchecked = 0
    for index, wid in enumerate(work_ids):
        if wid == current:
            continue
        if len(indices) < MAX_LIVENESS_CHECKS:
            indices.append(index)
        else:
            unchecked += 1
    expected = {"indices": indices, "unchecked": unchecked}
    if not indices or len(work_ids) > 512:
        return expected
    reply = NativeProbe.request("--completion-probe", "work-cards-liveness-plan", {
        "work_ids": work_ids, "current_work_id": current, "limit": MAX_LIVENESS_CHECKS,
    })
    plan = _exact_card_reply(reply, expected)
    # JSON booleans and floats can compare equal to integer positions.
    return plan if all(type(i) is int for i in plan["indices"]) else expected


def open_card_lines(project: Path, current_work_id: str, *, settle_stale: bool = False) -> list[str]:
    """Name other unfinished work in this repository as reference context.

    At most MAX_LIVENESS_CHECKS cards are checked; the rest are only counted.
    `settle_stale` (the start path) also settles the abandoned ones it found.
    """
    native = NativeCards.context(project, current_work_id)
    if native is not None:
        _settle_card_pairs(project, native["stale"] if settle_stale else ())
        return native["lines"]
    cards = list_cards(project)
    plan = _liveness_plan([card["work_id"] for card in cards], current_work_id)
    unchecked = plan["unchecked"]
    if not plan["indices"] and not unchecked:
        return []
    live, stale = _partition_checked([cards[index] for index in plan["indices"]])
    _settle_card_pairs(project, ((card["work_id"], state) for card, state in stale) if settle_stale else ())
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
    raw = str((payload.get("work") or {}).get("id") or "")
    ok = bool(WORK_ID_RE.fullmatch(raw))
    verdict = _lifecycle_policy({"kind": "extract_work_id", "payload": payload},
                                {"valid": True, "work_id": raw} if ok else {"valid": False, "error": "invalid work id"})
    if not verdict["valid"]:
        raise ValueError(verdict["error"])
    return verdict["work_id"]


def start_lines(project: Path, evidence: Path, *, summary: str, command: str) -> list[str]:
    """Open this run's card and name the repository's other open cards.

    Cards are optional reference state, so a missing summary or an unusable
    store leaves the admitted run untouched instead of failing start.
    """
    try:
        payload = json.loads(evidence.read_text(encoding="utf-8"))
        raw_wid = str((payload.get("work") or {}).get("id") or "")
        run_id = evidence.parent.name if WORK_ID_RE.fullmatch(evidence.parent.name) else ""
        sess = payload.get("runtime_session") if isinstance(payload.get("runtime_session"), dict) else {}
        expected = ({"valid": True, "work_id": raw_wid, "run_id": run_id, "should_open": bool(summary.strip()),
                     "runtime": str(sess.get("runtime") or ""), "session_id": str(sess.get("session_id") or "")}
                    if WORK_ID_RE.fullmatch(raw_wid) else {"valid": False, "error": "invalid work id"})
        info = _lifecycle_policy({"kind": "start_evidence_extract", "payload": payload,
                                  "evidence_parent_name": evidence.parent.name, "summary": summary}, expected)
        if not info["valid"]:
            raise ValueError(info["error"])
        if info["should_open"]:
            try:
                open_card(project, info["work_id"], summary=summary, command=command,
                          run_id=info["run_id"], runtime=info["runtime"], session_id=info["session_id"])
            except (OSError, ValueError, sqlite3.Error):
                pass  # An unwritable store still lets the other cards be named.
        return open_card_lines(project, info["work_id"], settle_stale=True)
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
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    probe_cli = len(raw_argv) <= 64 and not ("resume" in raw_argv and NativeProbe.available()) and not ({"-h", "--help"} & set(raw_argv))
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        if probe_cli:
            NativeProbe.request("--completion-probe", "work-cards-lifecycle-policy", {"kind": "cli_parse", "argv": raw_argv})
        raise
    if probe_cli:
        proj_arg = next((t.split("=", 1)[1] if t.startswith("--project=") else raw_argv[i + 1]
                         for i, t in reversed(list(enumerate(raw_argv)))
                         if (t.startswith("--project=") or (t == "--project" and i + 1 < len(raw_argv)))
                         and i < next((j for j, c in enumerate(raw_argv) if c in ("list", "resume", "close")), len(raw_argv))), None)
        exp_cli: dict[str, Any] = {"valid": True, "command": args.command, "project": proj_arg}
        if args.command == "list":
            exp_cli["include_settled"] = bool(args.all)
        elif args.command == "close":
            exp_cli.update(work_id=args.work_id, state=args.state)
        _lifecycle_policy({"kind": "cli_parse", "argv": raw_argv}, exp_cli)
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
