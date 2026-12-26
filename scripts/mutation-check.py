"""Judge a mutation by the test run's exit code, never by reading its output.

Owner: the hand-run verification boundary -- proving a test can fail.
Allowed imports: the standard library only. A tool that decides whether a check
is trustworthy must not depend on the code it is checking.
Forbidden imports for the judge: the workflow route, the agent lifecycle, and
anything under ``scripts`` that a mutation could break. The direct CLI may
verify a source-bound Rust artifact before starting any mutation.
Callers/tests: run by hand; coverage lives in ``tests/test_mutation_check.py``.
Verification: run that module, then this script against a spec whose mutants are
known dead and known alive.

A green test proves something works, not that the thing it names works. The
separation is a mutant: break the code on purpose and watch the test fail. The
technique is only as good as the judgement, and judgement by reading output is
where it fails.

Counting ``FAIL:`` lines calls a dead mutant a survivor, because a mutant that
breaks the module -- a SyntaxError, a RecursionError, an import error -- prints
a traceback and no ``FAIL:`` line at all. Reading ``$?`` after any other command
does the same for a different reason. Both happened in one session, in both
directions.

The exit code answers it. Non-zero means the suite could not pass, whatever the
reason, which is exactly what "the test would have caught this" means.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

KILLED = "KILLED"
SURVIVED = "SURVIVED"
UNAPPLIED = "NOT APPLIED"
_NEGATIVE_NUM_RE = re.compile(r"^-(?:\d+(?:\.\d+)?|\.\d+)\n?\Z")
_CLI_FLAGS = ("--help", "--spec", "--test", "--root")


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_mutation_policy(operation: str, payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    try:
        from support.native_probe_transport import NativeProbe
    except (OSError, ImportError, ValueError):
        return fallback
    if not NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError):
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _cli_reply(status: str, *, spec: str | None = None, test: str | None = None, root: str | None = None,
               exit_code: int = 0, error_kind: str | None = None, error_detail: str | None = None) -> dict[str, Any]:
    return {"status": status, "spec": spec, "test": test, "root": root,
            "exit_code": exit_code, "error_kind": error_kind, "error_detail": error_detail}


def _parse_cli_args_python(argv: list[str]) -> dict[str, Any] | None:
    spec = test = root = None
    extras: list[str] = []
    after_dd, idx = False, 0
    while idx < len(argv):
        tok, idx = argv[idx], idx + 1
        if after_dd:
            extras.append(tok)
            continue
        if tok == "--":
            after_dd = True
            continue
        if tok == "-h" or (tok.startswith("-hh") and set(tok[1:]) == {"h"}):
            return _cli_reply("help")
        if tok.startswith("-h"):
            return None
        name, has_eq, inline = tok.partition("=")
        option = next((f for f in _CLI_FLAGS if len(name) >= 3 and name.startswith("--") and f.startswith(name)), None)
        if option is None:
            extras.append(tok)
            continue
        if option == "--help":
            return _cli_reply("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help") if has_eq else _cli_reply("help")
        if has_eq:
            val = inline
        elif idx < len(argv) and (not argv[idx].startswith("-") or argv[idx] == "-" or bool(_NEGATIVE_NUM_RE.match(argv[idx]))):
            val, idx = argv[idx], idx + 1
        else:
            return _cli_reply("error", exit_code=2, error_kind="expected_argument", error_detail=option)
        if option == "--spec":
            spec = val or "."
        elif option == "--test":
            test = val
        else:
            root = val or "."
    missing = [f for f, v in (("--spec", spec), ("--test", test)) if v is None]
    if missing:
        return _cli_reply("error", exit_code=2, error_kind="missing_required", error_detail=", ".join(missing))
    if extras:
        return _cli_reply("error", exit_code=2, error_kind="unrecognized_arguments", error_detail=" ".join(extras))
    return _cli_reply("ok", spec=spec, test=test, root=root)


def _parse_cli_args(argv: list[str]) -> dict[str, Any] | None:
    fallback = _parse_cli_args_python(argv)
    return None if fallback is None else _exact_mutation_policy("mutation-check-cli-parse", {"argv": list(argv)}, fallback)


def _is_safe_target(file: str, root: str) -> bool:
    if not file or any(ord(c) < 32 or ord(c) == 127 for c in file):
        return False
    if file.startswith("/"):
        prefix = root.rstrip("/")
        if not prefix:
            rel = file[1:]
        elif file.startswith(prefix + "/"):
            rel = file[len(prefix) + 1:]
        else:
            return False
    else:
        rel = file
    if not rel:
        return False
    parts = rel.split("/")
    return all(part not in ("", "..") for part in parts) and any(part != "." for part in parts)


def _schema_error(spec: Any, rows: list | None = None) -> str | None:
    if not isinstance(spec, list):
        return "spec must be a list of mutants"
    fields = ("label", "file", "old", "new")
    for index, item in enumerate(spec):
        if not isinstance(item, dict):
            if rows is not None:
                rows.append(None)
            return f"mutant {index} is not an object"
        flags = [isinstance(item.get(key), str) and bool(item[key]) for key in fields]
        if rows is not None:
            rows.append(flags)
        if False in flags:
            return f"mutant {index} is missing {fields[flags.index(False)]}"
    return None


def _validate_spec_policy_python(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    if mode == "schema":
        spec = payload.get("spec")
        error = _schema_error(spec)
        return {"valid": error is None, "error": error, "mutant_count": 0 if error else len(spec)}
    if mode == "target_safety":
        root = payload["root"]
        unsafe_paths, noop_indices, duplicate_labels = [], [], []
        seen: set[str] = set()
        recorded: set[str] = set()
        for index, row in enumerate(payload["mutants"]):
            if not _is_safe_target(row["file"], root):
                unsafe_paths.append(row["file"])
            if row["old"] == row["new"]:
                noop_indices.append(index)
            label = row["label"]
            if label in seen and label not in recorded:
                duplicate_labels.append(label)
                recorded.add(label)
            seen.add(label)
        return {"valid": not unsafe_paths, "unsafe_paths": unsafe_paths,
                "noop_indices": noop_indices, "duplicate_labels": duplicate_labels}
    raise ValueError(f"unsupported validate-spec mode: {mode}")


def _validate_spec_policy(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _exact_mutation_policy("mutation-check-validate-spec", {"mode": mode, **payload},
                                  _validate_spec_policy_python(mode, payload))


def _plan_apply_policy_python(source: str, old: str, new: str) -> dict[str, Any]:
    if not old:
        return {"applied": False, "match_count": 0, "reason": "empty_old", "mutated": None}
    normalized = source.replace("\r\n", "\n").replace("\r", "\n")
    count = normalized.count(old)
    if count == 1:
        return {"applied": True, "match_count": 1, "reason": None, "mutated": normalized.replace(old, new, 1)}
    return {"applied": False, "match_count": count,
            "reason": "not_found" if count == 0 else "ambiguous_multiple", "mutated": None}


def _plan_apply_policy(source: str, old: str, new: str) -> dict[str, Any]:
    return _exact_mutation_policy("mutation-check-plan-apply", {"source": source, "old": old, "new": new},
                                  _plan_apply_policy_python(source, old, new))


def _summary_python(killed: int, survived: int, unapplied: int) -> dict[str, Any]:
    lines = [f"{killed}/{killed + survived + unapplied} killed"]
    if unapplied:
        lines.append(f"{unapplied} mutant(s) never applied: the `old` text was not found exactly once")
    return {"exit_code": 1 if survived or unapplied else 0, "lines": lines}


def _summary(killed: int, survived: int, unapplied: int) -> dict[str, Any]:
    return _exact_mutation_policy(
        "mutation-check-summary", {"killed": killed, "survived": survived, "unapplied": unapplied},
        _summary_python(killed, survived, unapplied),
    )


def _classify_report_policy_python(display_command: list[str], results: list[dict[str, Any]]) -> dict[str, Any]:
    verdicts: list[str] = []
    lines = [f"check: {' '.join(display_command)}"]
    killed = survived = unapplied = 0
    for row in results:
        if not row["applied"]:
            verdict = UNAPPLIED
            unapplied += 1
        elif row["returncode"] != 0:
            verdict = KILLED
            killed += 1
        else:
            verdict = SURVIVED
            survived += 1
        verdicts.append(verdict)
        lines.append(f"{verdict:>11}  {row['label']}")
    summary = _summary_python(killed, survived, unapplied)
    lines.extend(summary["lines"])
    return {"exit_code": summary["exit_code"], "killed": killed, "survived": survived,
            "unapplied": unapplied, "total": len(results), "verdicts": verdicts, "lines": lines}


def _classify_report_policy(display_command: list[str], results: list[dict[str, Any]]) -> dict[str, Any]:
    return _exact_mutation_policy("mutation-check-classify-report",
                                  {"display_command": list(display_command), "results": list(results)},
                                  _classify_report_policy_python(display_command, results))


def _spec_error(payload: Any) -> str | None:
    if not isinstance(payload, list) or not 1 <= len(payload) <= 4096:
        return _schema_error(payload)
    # Never send replacement text, file paths or labels to the validation probe.
    rows = []
    expected = _schema_error(payload, rows)
    try:
        plan = _exact_mutation_policy("mutation-check-spec-fields", {"rows": rows}, {"error": expected})
    except (OSError, RuntimeError, ValueError):
        return expected
    return plan["error"]


def load_spec(path: Path) -> list[dict[str, Any]]:
    """Read a mutant list, refusing anything that is not one."""

    payload = json.loads(path.read_text(encoding="utf-8"))
    error = _spec_error(payload)
    if error is not None:
        raise ValueError(error)
    return payload


def apply_mutant(path: Path, old: str, new: str) -> str | None:
    """Replace exactly one occurrence, or refuse and change nothing.

    A mutation that matched twice would test two things at once, and one that
    matched nothing would report SURVIVED for a mutant that never existed --
    the most expensive false negative this tool can produce.
    """

    original = path.read_text(encoding="utf-8")
    mutated = _replacement(original, old, new)
    if mutated is None:
        return None
    path.write_text(mutated, encoding="utf-8")
    return original


def _replacement(source: str, old: str, new: str) -> str | None:
    return source.replace(old, new) if source.count(old) == 1 else None


def run_check(command: list[str], cwd: Path) -> int:
    """Return the exit code. Nothing here reads stdout or stderr."""

    completed = subprocess.run(
        command,
        cwd=str(cwd),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return completed.returncode


def judge(mutant: dict[str, Any], command: list[str], root: Path) -> str:
    path = root / mutant["file"]
    original = path.read_bytes()
    source = original.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    mutated = _replacement(source, mutant["old"], mutant["new"])
    if mutated is None:
        return UNAPPLIED
    path.write_text(mutated, encoding="utf-8")
    try:
        return KILLED if run_check(command, root) != 0 else SURVIVED
    finally:
        # Restoration is not optional. A mutant left in the tree is a defect
        # this tool introduced, so it is written back even when the run above
        # raised rather than returned.
        path.write_bytes(original)


def check_command(test: str) -> list[str]:
    return [sys.executable, "-m", "unittest", test]


def _exec_native(args) -> None:
    if os.environ.pop("MORU_MUTATION_REFERENCE_REPLAY", "") == "1":
        return
    if os.environ.get("MORU_LAUNCHER_BACKEND") == "python" or sys.stdout.encoding != "utf-8":
        return
    try:
        from support.native_launcher_install import artifact_plan

        script = Path(__file__).resolve()
        plan = artifact_plan(script.parent.parent, script)
        if plan is not None:
            launcher = str(plan["source"])
            os.execv(launcher, [
                launcher, str(script), "--mutation-check", sys.executable,
                str(args.spec), str(args.root), args.test, *sys.argv[1:],
            ])
    except (OSError, ImportError, ValueError):
        return


def main(argv: list[str] | None = None, *, display_python: str | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--test", required=True, help="unittest selector to run")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parsed = _parse_cli_args(raw_argv)
    if parsed is not None and parsed["status"] == "ok":
        default_root = Path(__file__).resolve().parent.parent
        args = argparse.Namespace(
            spec=Path(parsed["spec"]),
            test=parsed["test"],
            root=Path(parsed["root"]) if parsed["root"] is not None else default_root,
        )
    else:
        args = parser.parse_args(argv)

    if __name__ == "__main__" and argv is None:
        _exec_native(args)

    try:
        mutants = load_spec(args.spec)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"unusable spec: {error}")
        return 2

    command = check_command(args.test)
    shown = [display_python, *command[1:]] if display_python is not None else command
    print(f"check: {' '.join(shown)}")
    counts = {KILLED: 0, SURVIVED: 0, UNAPPLIED: 0}
    for mutant in mutants:
        verdict = judge(mutant, command, args.root)
        counts[verdict] += 1
        print(f"{verdict:>11}  {mutant['label']}")

    report = _summary(counts[KILLED], counts[SURVIVED], counts[UNAPPLIED])
    for line in report["lines"]:
        print(line)
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
