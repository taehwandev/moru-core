"""Tell the global Moru Core install apart from per-project runtime state.

``.moru`` names two unrelated things:

- per-project runtime state -- ``<repo>/.moru/preflight.json``, gate evidence,
  session markers;
- the global install -- ``~/.moru/bin/moru-hook``, ``~/.moru/moru-root``,
  ``~/.moru/projects.json``, ``~/.moru/claude-session-projects/``.

Every "is this a Moru Core project?" check used to be ``(path / ".moru").is_dir()``,
so the home directory that hosts the global install always answered yes. That
made ``$HOME`` classify as a project, which let a harness path such as
``~/.claude/plans/x.md`` register ``$HOME`` as a session project and left the
Stop gate demanding a finish for ``$HOME`` -- a finish that cannot pass, because
auditing ``~`` dies on unreadable directories like ``~/.Trash``. An
unsatisfiable gate pushes the agent toward switching the gate off, so the
discriminator belongs here rather than in each gate.

The rule is the one the layout already implies: what is global stays global,
what is per-project stays per-project. A ``.moru`` directory is per-project state
exactly when it is not the global install directory.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


STATE_DIR_NAME = ".moru"
# Set by tests and by anyone relocating the global install; the same variable
# agent_global_lessons uses to find lessons/skills state.
STATE_HOME_ENV = "MORU_STATE_HOME"
# Files the installer writes into the global directory and that no project's
# .moru ever contains. Identity is checked first; these are the fallback for a
# global install reached through a different HOME, a symlink, or a relocation
# that happened after this process read the environment.
GLOBAL_ONLY_MARKERS = ("moru-root", "projects.json", "bin/moru-hook")


def global_state_dir() -> Path:
    override = os.environ.get(STATE_HOME_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / STATE_DIR_NAME


# Marks a process tree started by `python -m unittest`. Discover imports every
# test module before any test runs, and at least one of them imports this
# module, so the marker is in the environment before the first test starts and
# every hook subprocess a test launches inherits it. `tests/__init__.py` cannot
# carry this: with `-t tests` discover never imports it as a package.
UNDER_TEST_ENV = "MORU_UNDER_UNITTEST"


_UNITTEST_CASE_FILE = os.path.join("unittest", "case.py")


def _inside_unittest_case() -> bool:
    """Whether a unittest TestCase is running somewhere up this call stack.

    `python -m unittest` is only one way in. A test file run as a script,
    `python -c` driving the loader, and `agent_unittest_result.py` all leave a
    plain `__main__`, and under them the guard below stayed off: a test that
    cleared MORU_STATE_HOME wrote the developer's real lesson inbox. Whatever
    the entry point, a test body runs beneath `unittest/case.py`.
    """
    if "unittest" not in sys.modules:
        return False
    frame = sys._getframe(1)
    while frame is not None:
        if frame.f_code.co_filename.endswith(_UNITTEST_CASE_FILE):
            return True
        frame = frame.f_back
    return False


def _running_unittest() -> bool:
    # pytest collects the same suite; under it `__main__` is pytest's entry
    # (or has no spec at all), so its own loaded package is the signal.
    spec = getattr(sys.modules.get("__main__"), "__spec__", None)
    if spec and str(getattr(spec, "name", "")).startswith(("unittest", "pytest")):
        return True
    return "_pytest" in sys.modules or _inside_unittest_case()


if _running_unittest():
    os.environ.setdefault(UNDER_TEST_ENV, "1")


def _same_json(left: object, right: object) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(
            k in right and _same_json(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_state_policy(payload: dict[str, object], fallback: dict[str, object]) -> dict[str, object]:
    from support.native_probe_transport import NativeProbe

    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", "doctor-state-policy", payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def user_store_write_error() -> str:
    """Why a user-level store (work cards, project memory) may not be written.

    A test that forgets MORU_STATE_HOME would otherwise write into the
    developer's real `~/.moru`, where nothing removes it. Only writes are
    refused; lookups read nothing that is not already there.
    """
    state_home_env = os.environ.get(STATE_HOME_ENV, "")
    under_test_env = os.environ.get(UNDER_TEST_ENV, "")
    in_unittest = False if state_home_env.strip() else (bool(under_test_env.strip()) or _running_unittest())
    if state_home_env.strip():
        expected = ""
    elif under_test_env.strip() or in_unittest:
        expected = (
            f"refusing to write the user's Moru state from a test run; set "
            f"{STATE_HOME_ENV} to a temporary directory"
        )
    else:
        expected = ""
    verdict = _exact_state_policy({
        "mode": "user_store_write_guard", "state_home_env": state_home_env,
        "under_test_env": under_test_env, "running_unittest": in_unittest,
    }, {"allowed": not expected, "error": expected})
    return str(verdict["error"])


def _resolved(path: Path) -> Path | None:
    try:
        return path.resolve()
    except OSError:  # pragma: no cover - unreadable path
        return None


def _classify_global_state(path: Path, *, target_label: str | None = None) -> dict[str, object]:
    resolved = _resolved(path)
    home = _resolved(Path.home())
    global_resolved = _resolved(global_state_dir())
    has_marker = bool(resolved is not None and any((resolved / marker).exists() for marker in GLOBAL_ONLY_MARKERS))
    is_dir = path.is_dir()
    is_global = bool(
        resolved is not None and (
            (home is not None and resolved == home / STATE_DIR_NAME)
            or (global_resolved is not None and resolved == global_resolved)
            or has_marker
        )
    )
    label = target_label if target_label is not None else (str(resolved) if resolved is not None else "")
    err = (
        f"refusing to write project-scoped state to {label}: that is the "
        "global Moru Core install directory, not a project. Re-run with "
        "--project pointing at the repository you are working in."
        if is_global else ""
    )
    return _exact_state_policy({
        "mode": "classify_global_state",
        "resolved_path": str(resolved) if resolved is not None else None,
        "resolved_home": str(home) if home is not None else None,
        "resolved_global_state": str(global_resolved) if global_resolved is not None else None,
        "has_global_marker": has_marker, "path_is_dir": is_dir, "target_state_dir": label,
    }, {"is_global": is_global, "is_project_state": is_dir and not is_global, "project_scoped_error": err})


def is_global_state_dir(path: Path) -> bool:
    """True when this ``.moru`` directory is the global install, not project state."""
    return bool(_classify_global_state(path)["is_global"])


def is_project_state_dir(path: Path) -> bool:
    """True when ``path`` is an existing ``.moru`` holding per-project state.

    Used by the opt-in checks in both Claude gates. Keeping it here stops the
    two gates from drifting into disagreeing about what a project is.
    """
    return bool(_classify_global_state(path)["is_project_state"])



def is_host_config_dir(path: Path) -> bool:
    """True when ``path`` is host configuration rather than a project checkout."""
    resolved = _resolved(path)
    home = _resolved(Path.home())
    has_git = bool(resolved is not None and (resolved / ".git").exists())
    expected = bool(
        resolved is not None and home is not None and not has_git
        and resolved.parent == home and resolved.name.startswith(".")
    )
    return bool(_exact_state_policy({
        "mode": "classify_host_and_optin",
        "resolved_path": str(resolved) if resolved is not None else None,
        "resolved_home": str(home) if home is not None else None,
        "has_dot_git": has_git, "has_project_state_dir": False, "opt_in_file_heads": [],
    }, {"is_host_config": expected, "marks_moru_project": False})["is_host_config"])



# Root files whose prose marks a project that uses Moru Core.
OPT_IN_FILES = ("AGENTS.md", "CLAUDE.md", "CODEX.md")
OPT_IN_TOKENS = ("moru",)


def marks_moru_project(path: Path) -> bool:
    """True when ``path`` opts in by its own state directory or marker prose."""
    resolved = _resolved(path)
    home = _resolved(Path.home())
    has_git = bool(resolved is not None and (resolved / ".git").exists())
    is_host = bool(
        resolved is not None and home is not None and not has_git
        and resolved.parent == home and resolved.name.startswith(".")
    )
    has_proj_state = False if is_host else is_project_state_dir(path / STATE_DIR_NAME)
    heads: list[str] = []
    if not is_host and not has_proj_state:
        for name in OPT_IN_FILES:
            try:
                heads.append((path / name).read_text(encoding="utf-8", errors="ignore")[:8192])
            except OSError:
                continue
    expected = (not is_host) and (has_proj_state or any(
        token in head.lower() for head in heads for token in OPT_IN_TOKENS
    ))
    return bool(_exact_state_policy({
        "mode": "classify_host_and_optin",
        "resolved_path": str(resolved) if resolved is not None else None,
        "resolved_home": str(home) if home is not None else None,
        "has_dot_git": has_git, "has_project_state_dir": has_proj_state,
        "opt_in_file_heads": heads,
    }, {"is_host_config": is_host, "marks_moru_project": expected})["marks_moru_project"])


def prefer_git_root(candidates: list[Path]) -> Path | None:
    """Choose the project root from opt-in candidates ordered nearest-first."""
    rows = [{"path": str(candidate), "has_dot_git": (candidate / ".git").exists()} for candidate in candidates]
    sel_idx = next((idx for idx, row in enumerate(rows) if row["has_dot_git"]), 0 if rows else None)
    sel_path = rows[sel_idx]["path"] if sel_idx is not None else None
    verdict = _exact_state_policy(
        {"mode": "prefer_git_root", "candidates": rows},
        {"selected_index": sel_idx, "selected_path": sel_path},
    )
    idx = verdict["selected_index"]
    return candidates[idx] if isinstance(idx, int) else None

def project_state_dir_target(project: Path) -> Path:
    return project / STATE_DIR_NAME


STATE_DIR_IGNORE = """\
# Moru Core per-project runtime state. Local-only by construction.
#
# The continuation packet records what a run decided and what remains. It is a
# project-local work summary, so publishing it is a boundary violation rather
# than a mess -- and the storage layer proves local-only status by asking Git,
# not by trusting this directory's name. Without this file a fresh checkout
# answers "not ignored", the packet write is refused, and a feature that should
# merely be unavailable instead reads as a hard failure.
#
# Ignoring this file too keeps the whole state root invisible to the project.
/*
"""


def ensure_local_only_state_dir(project: Path) -> Path:
    """Create ``<project>/.moru`` already ignored by Git, and return it.

    Callers create this directory implicitly by writing evidence into it, which
    is why the ignore rule has to be established by whoever opens the run rather
    than by whoever happens to write first. An existing ignore file is left
    alone: a project that already declared its own rules for this directory --
    tracking a skills subtree, say -- must not have them silently replaced.
    """
    state_dir = project_state_dir_target(project)
    if is_global_state_dir(state_dir):
        # The global install is not project state; `project_scoped_state_error`
        # already refuses this target, and writing here would ignore the install.
        return state_dir
    state_dir.mkdir(parents=True, exist_ok=True)
    ignore_path = state_dir / ".gitignore"
    if not ignore_path.exists():
        ignore_path.write_text(STATE_DIR_IGNORE, encoding="utf-8")
    return state_dir


def project_scoped_state_error(project: Path) -> str:
    """Why ``project`` may not receive project-scoped state, or "" when it may."""
    state_dir = project_state_dir_target(project)
    return str(_classify_global_state(state_dir, target_label=str(state_dir))["project_scoped_error"])
