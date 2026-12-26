"""Owner: shell workload classification and hook routing; allowed imports: stdlib, queue, shell syntax;
forbidden imports: workflow, HQ; callers/tests: pretool gate, shell runner, test_agent_build_guard;
verification: inert tool calls and foreground subprocess.
"""
import os
import re
import shlex
from pathlib import Path

from agent_build_queue import lane
from claude_bash_syntax import (
    CLAUSE_WORDS, _find_unquoted_heredoc, command_behind_wrappers, shell_c_payload, starts_comment, substitution_bodies,
)

_BREAKS = ";&|()\n"
_TEST = re.compile(r"(?:^|:)(?:test|jest|vitest|pytest|unittest)(?:$|:|[A-Z])")
_SHELL = re.compile(r"(?:^|[\s/;&|(])(?:ba|z|da|k)?sh(?:$|[\s;&|)<>])")
_HELPER = Path(__file__).resolve().with_name("agent_shell_run.py")


def command_kind(words, depth=0):
    argv = command_behind_wrappers(words)
    if not argv:
        return None
    tool, args = Path(argv[0]).name, argv[1:]
    if tool in {"sh", "bash", "zsh", "dash", "ksh"}:
        body, _ = shell_c_payload(argv, 1)
        if args and re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", args[0]):
            return None
        if body:
            return shell_kind(body, depth + 1)
    if argv[0] == "test":
        return None
    if tool in {"npx", "pnpm", "yarn", "bun"} and args and args[0] in {"tsx", "vitest", "jest"}:
        return command_kind(args, depth)
    kind = lane(argv, False)
    if not kind:
        return None
    if tool in {"pytest", "jest", "vitest"} or (tool.startswith("python") and args[:2] == ["-m", "pytest"]):
        targets = [a for a in args[2 if tool.startswith("python") else 0:] if not a.startswith("-")]
        if len(targets) == 1 and re.search(r"\.(py|[cm]?[jt]sx?)(::.*)?$", targets[0]):
            kind = "check"
    if tool in {"node", "tsx"} and "--test" in args:
        options = iter(args[args.index("--test") + 1:])
        targets = []
        for arg in options:
            if arg in {"--test-concurrency", "--test-timeout", "--test-name-pattern",
                       "--import", "--loader", "--require", "-r", "--test-reporter"}:
                next(options, None)
            elif not arg.startswith("-"):
                targets.append(arg)
        if len(targets) == 1 and re.search(r"\.[cm]?[jt]sx?$", targets[0]):
            kind = "check"
    if kind == "check":
        return "suite" if any(re.search(r"[$*?`\[\]{}]", a) for a in args) else "single"
    if (tool in {"node", "tsx"} and any(a.startswith("--test") for a in args)
            or re.match(r"(swift-)?tests?\b|^(pytest|jest|vitest)$", tool)
            or any(_TEST.search(a) for a in args)):
        return "suite"
    return "build"


def _split_heredocs(text):
    """Return the program without literal heredoc bodies, and the bodies a shell reads."""
    lines, kept, scripts = text.split("\n"), [], []
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        found = _find_unquoted_heredoc(line) if "<<" in line and not starts_comment(line) else None
        if found is None or line.endswith("\\"):
            kept.append(line)
            continue
        start, end, strip_tabs, quoted, tag = found
        header = line[:start] + " " + line[end:]
        ends = (i for i in range(index, len(lines))
                if (lines[i].lstrip("\t") if strip_tabs else lines[i]) == tag)
        close = next(ends, None)
        body = "\n".join(lines[index:close])
        # Two heredocs on one line, or a body the shell expands, stay as written.
        if close is None or _find_unquoted_heredoc(header) or not quoted and re.search(r"[$`\\]", body):
            kept.append(line)
            continue
        kept.append(header)
        if _SHELL.search(header):
            scripts.append(body)
        index = close + 1
    return "\n".join(kept), scripts


def shell_kind(text, depth=0):
    """Classify, never reconstruct, the shell program. Multiple singles share one slot."""
    if depth > 16:
        return "suite"
    text, scripts = _split_heredocs(text)
    lexer = shlex.shlex(text.replace("\\\n", ""), posix=True, punctuation_chars=_BREAKS + "<>")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    words, kinds = [], [shell_kind(body, depth + 1) for body in scripts]
    if "$(" in text or "`" in text:
        kinds.extend(shell_kind(body, depth + 1) for body in substitution_bodies(text))
    loop = False
    redirect = comment = False
    for word in lexer:
        if comment and "\n" not in word:
            continue
        comment = word.startswith("#")
        if comment:
            continue
        if redirect:
            redirect = False
        elif word and not word.strip(_BREAKS):
            if words:
                kinds.append(command_kind(words, depth))
                words = []
        elif word and ("<" in word or ">" in word) and not word.strip("<>&"):
            if words and words[-1].isdigit():
                words.pop()
            redirect = True
        elif not words and word in CLAUSE_WORDS | {"{", "for", "builtin", "noglob"}:
            loop |= word in {"for", "while", "until"}
        else:
            words.append(word)
    if words:
        kinds.append(command_kind(words, depth))
    if "suite" in kinds or ("single" in kinds and (loop or kinds.count("single") > 1)):
        return "suite"
    if "build" in kinds:
        return "build"
    return "single" if "single" in kinds else None


def replacement(payload, text, runtime):
    # A hook rewrite can grant permission or change which allowlist matches.
    # Require a separate tool call even when the runtime appears unattended.
    kind = None if os.getenv("MORU_SHELL_RUN_DIR") else shell_kind(text)
    if not kind:
        return None
    original = payload["tool_input"]
    shell = os.environ.get("SHELL", "")
    if shell not in {"/bin/sh", "/bin/bash", "/bin/zsh"}:
        shell = "/bin/sh"
    if kind == "single":
        action = ["run", "--passthrough"]
        hint = "Submit separately for approval (no queue):"
    else:
        action = ["start"]
        hint = ("Submit once for approval in the background. Check status.json and output.log "
                "in the printed directory before retrying:")
    command = shlex.join(["python3", str(_HELPER), *action, "--name", "check",
                          "--", shell, "-c", original["command"]])
    return {"permissionDecision": "deny", "permissionDecisionReason": hint + "\n" + command}
