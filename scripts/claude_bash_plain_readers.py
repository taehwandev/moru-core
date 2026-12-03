"""Exact read contracts for stdout-only utilities seen blocked in agent pipelines.

owner: pre-tool Bash read classification (argv contracts for plain readers);
allowed imports: standard library only; forbidden imports: gate, hook or
workflow modules; callers/tests: claude_bash_readonly.simple_command_kind,
tests/test_claude_bash_plain_readers.py; verification: that test module plus
the pre-tool gate suites.

Each contract admits only the argv shapes observed as reads and returns
"mutating" for anything else, so an unknown option or an extra operand keeps
the strict verdict. Shell redirections are judged by the caller, not here.
"""

from __future__ import annotations

import re

# `uniq [opts] [input [output]]`: the second operand is a file it writes.
UNIQ_FLAGS = frozenset({"-c", "-d", "-u", "-i", "--count", "--repeated", "--unique", "--ignore-case"})
UNIQ_VALUE_OPTIONS = frozenset({"-f", "-s", "--skip-fields", "--skip-chars"})


def uniq_kind(args: list[str]) -> str:
    operands = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in UNIQ_FLAGS:
            index += 1
            continue
        name = arg.split("=", 1)[0]
        if name in UNIQ_VALUE_OPTIONS:
            value = arg.split("=", 1)[1] if "=" in arg else (args[index + 1] if index + 1 < len(args) else "")
            if not value.isdigit():
                return "mutating"
            index += 1 if "=" in arg else 2
            continue
        if arg.startswith("-") and arg != "-":
            return "mutating"
        operands.append(arg)
        index += 1
    return "read_only" if len(operands) <= 1 else "mutating"


def plutil_kind(args: list[str]) -> str:
    # Printing, linting, or converting to stdout only; `-o <file>`, in-place
    # conversion and every edit verb (-replace/-insert/-remove/-extract) write.
    if len(args) == 2 and args[0] in {"-p", "-lint"}:
        return "read_only"
    if (len(args) == 5 and args[0] == "-convert" and args[1] in {"json", "xml1"}
            and args[2] == "-o" and args[3] == "-"):
        return "read_only"
    return "mutating"


PLIST_PRINT = re.compile(r"Print(?: :[^\s;]*)?")


def plistbuddy_kind(args: list[str]) -> str:
    # One `-c "Print[ :key]"` and one file. Set/Add/Delete/Save, several -c,
    # or any other option can change the plist.
    if len(args) == 3 and args[0] == "-c" and PLIST_PRINT.fullmatch(args[1]):
        return "read_only"
    return "mutating"


def plain_reader_kind(executable: str, args: list[str]) -> str | None:
    """The verdict for a known plain reader, or None for other programs."""

    if executable == "uniq":
        return uniq_kind(args)
    if executable == "plutil":
        return plutil_kind(args)
    if executable == "PlistBuddy":
        return plistbuddy_kind(args)
    return None
