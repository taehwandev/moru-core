"""Repo-declared worktree isolation for Claude PreToolUse events."""

from __future__ import annotations


import json
import os
import re
import subprocess
from pathlib import Path

# Command classification is a separate owner; the gate keeps only the policy.
# These re-exports are the module's public surface for the pretool gate.
from claude_bash_readonly import (  # noqa: F401
    RUNTIME_CONTROL_KIND,
    bash_command,
    bash_command_kind,
    bash_invocation,
    contains_workflow_start,
    copy_source_token_indices,
    has_unresolvable_expansion,
    path_arguments,
    raw_path_arguments,
    read_only_path_token_indices,
)
from support.global_state import marks_moru_project
from support.native_probe_transport import NativeProbe
from support.stable_launcher import stable_launcher_path  # noqa: F401


BASH_TOOLS = {"Bash"}
WORKTREE_POLICY_PATH = Path(".agents/shared/worktree-policy.json")
WORKTREE_POLICY_SCHEMA_VERSION = 1
# The contract stays closed so an unknown key is a malformed declaration rather
# than a silently ignored one, but the closed set is now two sets: a policy
# written before the optional key existed must keep validating unchanged.
WORKTREE_POLICY_REQUIRED_KEYS = frozenset(
    {"schema_version", "require_linked_worktree", "protected_branches"}
)
WORKTREE_POLICY_OPTIONAL_KEYS = frozenset(
    {
        "publication_commands",
        "require_workflow_entry",
        "require_ticketed_product_branch",
        "ticket_key_pattern",
        "product_path_prefixes",
        "product_file_names",
        "product_suffixes",
        "route_docs",
    }
)
ROUTE_DOCS_COMMAND = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
REQUIRE_LINKED_WORKTREE_ENV = "MORU_REQUIRE_LINKED_WORKTREE"
MAIN_CHECKOUT_OVERRIDE_ENV = "MORU_ALLOW_MAIN_CHECKOUT_EDIT"


def default_worktree_policy() -> dict:
    return {
        "schema_version": WORKTREE_POLICY_SCHEMA_VERSION,
        "require_linked_worktree": True,
        "protected_branches": ["develop", "main"],
    }


def _checkout_git_dir(root: Path) -> Path | None:
    """`root`'s own git directory, read from disk the way git resolves it.

    The gate asked git for this up to ten times per tool call at ~12 ms each,
    most of its latency. Only the plain shapes are read here: a `.git`
    directory, or a `.git` file naming one. Anything else -- no `.git` at
    `root`, a git directory without HEAD -- returns None and the caller asks
    git, so an unusual layout keeps git's own answer.
    """

    marker = root / ".git"
    try:
        if marker.is_dir():
            git_dir = marker
        elif marker.is_file():
            text = marker.read_text(encoding="utf-8").strip()
            if not text.startswith("gitdir:"):
                return None
            named = Path(text[len("gitdir:"):].strip())
            git_dir = named if named.is_absolute() else root / named
        else:
            return None
        if not (git_dir / "HEAD").is_file():
            return None
        return git_dir.resolve()
    except (OSError, UnicodeDecodeError):
        return None


def _common_dir_from_disk(root: Path) -> Path | None:
    git_dir = _checkout_git_dir(root)
    if git_dir is None:
        return None
    try:
        named = (git_dir / "commondir").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        common = git_dir
    except (OSError, UnicodeDecodeError):
        return None
    else:
        common = (git_dir / named).resolve() if named else git_dir
    # Without objects git does not accept the directory as a repository.
    return common if (common / "objects").is_dir() else None


def _checkout_field(root: Path, operation: str) -> dict | None:
    if not root.is_absolute() or os.environ.get("MORU_CHECKOUT_IDENTITY_BACKEND") not in (None, "", "auto", "rust"):
        return None
    result = NativeProbe.request("--completion-probe", operation, {"root": str(root)})
    return result if result is not None and set(result) == {"value"} else None


def git_common_dir(root: Path) -> Path | None:
    result = _checkout_field(root, "checkout-common-dir")
    if result is not None:
        value = result["value"]
        if value is None:
            return None
        if isinstance(value, str) and os.path.isabs(value) and "\0" not in value:
            return Path(value)
    return _git_common_dir_reference(root)


def _git_common_dir_reference(root: Path) -> Path | None:
    from_disk = _common_dir_from_disk(root)
    if from_disk is not None:
        return from_disk
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--git-common-dir"],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    common = Path(result.stdout.strip())
    return (root / common).resolve() if not common.is_absolute() else common.resolve()


def same_git_repository(left: Path, right: Path) -> bool:
    try:
        if left.resolve() == right.resolve():
            return True
    except OSError:
        pass
    left_common = git_common_dir(left)
    right_common = git_common_dir(right)
    return left_common is not None and left_common == right_common


def local_worktree_policy_applies(root: Path) -> bool:
    if os.environ.get(REQUIRE_LINKED_WORKTREE_ENV, "").strip() != "1":
        return False
    declared_root = os.environ.get("CLAUDE_PROJECT_DIR", "").strip()
    if not declared_root:
        # An inherited flag without an owning repository is not a global policy.
        # Tracked target policy remains authoritative even without this bridge.
        return False
    try:
        origin = Path(declared_root).expanduser().resolve()
    except OSError:
        return False
    return same_git_repository(root, origin)


def worktree_policy(root: Path) -> dict | None:
    """The policy this root enforces, defaulting isolation on for governed repos.

    Waiting for a tracked policy file let a repository that already opted into
    Moru edit its main checkout freely; the worktree appeared only once commit or
    workflow steps refused, leaving main dirty. The default carries no optional
    key, so workflow entry, ticket rules and publication classifiers still need
    a declaration, and an ungoverned repository is never enforced.
    """

    policy = declared_worktree_policy(root)
    if policy is None and adopts_moru_routing(root):
        return default_worktree_policy()
    return policy


# The block `setup-agent-hooks` writes into a project that adopts the Moru code
# workflow; see support/project_guidance.py.
ROUTING_MARKERS = ("<!-- BEGIN MANAGED MORU CORE ROUTING -->",)


def adopts_moru_routing(root: Path) -> bool:
    """Whether root's instruction file carries the managed Moru routing block.

    The undeclared isolation default keys on this, not on marks_moru_project: a
    `.moru` runtime directory appears in any checkout a run ever touched, so a
    prose-only writing vault became a protected code repository and its drafts
    were forced into a temporary worktree and a commit.
    """

    if not marks_moru_project(root):
        return False
    for name in ("AGENTS.md", "CLAUDE.md", "CODEX.md"):
        try:
            text = (root / name).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if any(marker in text for marker in ROUTING_MARKERS):
            return True
    return False


def _native_validate_worktree_policy(parsed: object) -> bool | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "pretool-worktree-policy-validate",
        {"policy": parsed},
    )
    if (
        not isinstance(reply, dict)
        or set(reply) != {"valid", "needs_regex_check"}
        or type(reply["valid"]) is not bool
        or type(reply["needs_regex_check"]) is not bool
    ):
        return None
    if not reply["valid"]:
        return False
    if not isinstance(parsed, dict):
        return None
    if reply["needs_regex_check"] or parsed.get("require_ticketed_product_branch") is True:
        pattern = parsed.get("ticket_key_pattern")
        if not isinstance(pattern, str) or not pattern.strip():
            return None
        try:
            re.compile(pattern)
        except re.error:
            return False
    return True


def _native_project_publication_kind(
    cwd_matches_root: bool, tokens: list[str], rules: list[dict]
) -> str | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "pretool-worktree-policy-eval",
        {
            "kind": "project_publication_kind",
            "cwd_matches_root": cwd_matches_root,
            "tokens": tokens,
            "rules": rules,
        },
    )
    if (
        isinstance(reply, dict)
        and set(reply) == {"publication_kind"}
        and reply["publication_kind"] in {"", "publishes", "not_publication"}
    ):
        return reply["publication_kind"]
    return None


def _native_ticket_product_path(
    relative_path: str,
    file_name: str,
    policy: dict,
    branch: str,
    branch_matches_ticket: bool,
) -> tuple[bool, str | None] | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "pretool-worktree-policy-eval",
        {
            "kind": "ticket_product_path",
            "relative_path": relative_path,
            "file_name": file_name,
            "prefixes": policy["product_path_prefixes"],
            "file_names": policy["product_file_names"],
            "suffixes": policy["product_suffixes"],
            "branch": branch,
            "branch_matches_ticket": branch_matches_ticket,
        },
    )
    if (
        not isinstance(reply, dict)
        or set(reply) != {"is_product", "denied", "reason"}
        or type(reply["is_product"]) is not bool
        or type(reply["denied"]) is not bool
    ):
        return None
    if reply["denied"]:
        reason = reply["reason"]
        if (
            not reply["is_product"]
            or not isinstance(reason, str)
            or not reason.startswith("Moru Core ticket gate: ")
        ):
            return None
        return True, reason
    if reply["reason"] is not None:
        return None
    return False, None


def _native_worktree_deny_reason(
    root: Path,
    branch: str,
    is_main: bool,
    require_linked: bool,
    cause: str,
    named: str,
    remedy: str,
    is_codex: bool,
) -> str | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "pretool-worktree-policy-eval",
        {
            "kind": "worktree_deny_reason",
            "root": str(root),
            "branch": branch,
            "is_main_checkout": is_main,
            "require_linked_worktree": require_linked,
            "cause": cause,
            "named": named,
            "remedy": remedy,
            "is_codex_runtime": is_codex,
        },
    )
    if (
        isinstance(reply, dict)
        and set(reply) == {"reason"}
        and isinstance(reply["reason"], str)
        and reply["reason"].startswith("Moru worktree gate: ")
    ):
        return reply["reason"]
    return None


def _native_worktree_denial(
    root: Path,
    branch: str,
    is_main: bool,
    require_linked: bool,
    protected_branches: list[str],
    override_enabled: bool,
    cause: str,
    named: str,
    remedy: str,
    is_codex: bool,
) -> tuple[bool, str | None] | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "pretool-worktree-policy-eval",
        {
            "kind": "worktree_denial",
            "root": str(root),
            "branch": branch,
            "is_main_checkout": is_main,
            "require_linked_worktree": require_linked,
            "protected_branches": protected_branches,
            "override_enabled": override_enabled,
            "cause": cause,
            "named": named,
            "remedy": remedy,
            "is_codex_runtime": is_codex,
        },
    )
    if (
        not isinstance(reply, dict)
        or set(reply) != {"denied", "reason"}
        or type(reply["denied"]) is not bool
    ):
        return None
    if reply["denied"]:
        reason = reply["reason"]
        if not isinstance(reason, str) or not reason.startswith("Moru worktree gate: "):
            return None
        return True, reason
    if reply["reason"] is not None:
        return None
    return False, None


def declared_worktree_policy(root: Path) -> dict | None:
    """The tracked (or operator-requested) policy, without the governed default."""

    policy_path = root / WORKTREE_POLICY_PATH
    try:
        parsed = json.loads(policy_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default_worktree_policy() if local_worktree_policy_applies(root) else None
    except (OSError, ValueError):
        return default_worktree_policy()
    native_valid = _native_validate_worktree_policy(parsed)
    if native_valid is not None:
        return parsed if native_valid else default_worktree_policy()
    if not isinstance(parsed, dict):
        return default_worktree_policy()
    keys = set(parsed)
    if not WORKTREE_POLICY_REQUIRED_KEYS <= keys:
        return default_worktree_policy()
    if not keys <= (WORKTREE_POLICY_REQUIRED_KEYS | WORKTREE_POLICY_OPTIONAL_KEYS):
        return default_worktree_policy()
    branches = parsed.get("protected_branches")
    valid = (
        parsed.get("schema_version") == WORKTREE_POLICY_SCHEMA_VERSION
        and isinstance(parsed.get("require_linked_worktree"), bool)
        and isinstance(branches, list)
        and (bool(branches) or parsed["require_linked_worktree"] is False)
        and all(isinstance(branch, str) and branch.strip() for branch in branches)
        and all(
            isinstance(parsed[name], bool)
            for name in ("require_workflow_entry", "require_ticketed_product_branch")
            if name in parsed
        )
        and _publication_commands_are_valid(parsed)
        and _ticket_policy_is_valid(parsed)
        and _route_docs_are_valid(parsed)
    )
    return parsed if valid else default_worktree_policy()


def _route_docs_are_valid(policy: dict) -> bool:
    """Validate project docs declared per route command.

    Paths are project-relative files a route should read. They are reading
    guidance recorded for reuse; they never grant authority or waive a gate.
    """

    if "route_docs" not in policy:
        return True
    routes = policy["route_docs"]
    if not isinstance(routes, dict) or len(routes) > 16:
        return False
    for command, paths in routes.items():
        if not ROUTE_DOCS_COMMAND.fullmatch(command):
            return False
        if not isinstance(paths, list) or not 1 <= len(paths) <= 8:
            return False
        for path in paths:
            if (
                not isinstance(path, str)
                or not path
                or len(path) > 512
                or path.startswith("/")
                or ".." in Path(path).parts
            ):
                return False
        if len(set(paths)) != len(paths):
            return False
    return True


def _publication_commands_are_valid(policy: dict) -> bool:
    """Validate the repo-owned classifier for opaque publication commands.

    The declaration answers only whether an argv prefix publishes. It never
    claims that a script is read-only and cannot grant arbitrary local writes,
    merge, release, deployment, or destructive authority. A malformed
    declaration invalidates the policy instead of silently dropping the rule.
    """

    if "publication_commands" not in policy:
        return True
    rules = policy["publication_commands"]
    if not isinstance(rules, list) or len(rules) > 16:
        return False
    prefixes: set[tuple[str, ...]] = set()
    for rule in rules:
        if not isinstance(rule, dict) or set(rule) != {"argv_prefix", "publishes"}:
            return False
        prefix = rule.get("argv_prefix")
        if (
            not isinstance(prefix, list)
            or not 2 <= len(prefix) <= 12
            or not all(isinstance(token, str) and token and len(token) <= 512 for token in prefix)
            or not isinstance(rule.get("publishes"), bool)
        ):
            return False
        key = tuple(prefix)
        if key in prefixes:
            return False
        prefixes.add(key)
    return True


def project_publication_kind(root: Path, tokens: list[str], cwd: Path) -> str:
    """Return ``publishes`` or ``not_publication`` for a declared argv prefix.

    Relative script paths are meaningful only from the declaring project root.
    Requiring that cwd prevents an identical spelling in another directory
    from inheriting this repository's trust. Longest-prefix matching lets a
    narrow non-publishing form (for example ``--check``) override its
    publishing parent without claiming the script is generally read-only.
    """

    try:
        if cwd.resolve() != root.resolve():
            return ""
    except OSError:
        return ""
    policy = worktree_policy(root)
    if not policy:
        return ""
    rules = policy.get("publication_commands", [])
    if not rules:
        return ""
    native_kind = _native_project_publication_kind(True, tokens, rules)
    if native_kind is not None:
        return native_kind
    matches = []
    for rule in rules:
        prefix = rule["argv_prefix"]
        if tokens[: len(prefix)] == prefix:
            kind = "publishes" if rule["publishes"] else "not_publication"
            matches.append((len(prefix), kind))
    return max(matches, default=(0, ""))[1]


def _ticket_policy_is_valid(policy: dict) -> bool:
    if policy.get("require_ticketed_product_branch") is not True:
        return not any(
            key in policy
            for key in (
                "ticket_key_pattern",
                "product_path_prefixes",
                "product_file_names",
                "product_suffixes",
            )
        )
    pattern = policy.get("ticket_key_pattern")
    if not isinstance(pattern, str) or not pattern.strip():
        return False
    try:
        re.compile(pattern)
    except re.error:
        return False
    for key in ("product_path_prefixes", "product_file_names", "product_suffixes"):
        values = policy.get(key)
        if not isinstance(values, list) or not values:
            return False
        if not all(isinstance(value, str) and value.strip() for value in values):
            return False
    return True


def policy_requires_workflow_entry(root: Path) -> bool:
    """Whether this repository refuses the compliant-worktree preflight waiver.

    Isolation and workflow entry are separate protections, and satisfying the
    linked-worktree policy waives the second one so a compliant checkout stays
    writable without a run. That waiver is why a repository can declare
    isolation and still see no ``start`` for a whole task.

    A repository opts back into the run requirement by declaring it, so the
    default stays the waiver and no existing checkout changes behaviour when
    this lands. The absent key reads as False for the same reason the waiver
    exists: turning the requirement on everywhere at once is what makes an
    operator switch the gate off instead.
    """

    policy = worktree_policy(root)
    return bool(policy and policy.get("require_workflow_entry") is True)


def ticketed_product_branch_denial(root: Path, target: Path) -> str | None:
    """Return a denial when a declared product path has no ticketed branch."""

    policy = worktree_policy(root)
    if not policy or policy.get("require_ticketed_product_branch") is not True:
        return None
    try:
        relative = target.resolve(strict=False).relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    path = relative.as_posix()
    branch = current_branch(root)
    branch_matches = bool(re.search(policy["ticket_key_pattern"], branch))
    native_ticket = _native_ticket_product_path(path, relative.name, policy, branch, branch_matches)
    if native_ticket is not None:
        denied, reason = native_ticket
        return reason if denied else None
    product_path = any(
        path == prefix.rstrip("/") or path.startswith(prefix.rstrip("/") + "/")
        for prefix in policy["product_path_prefixes"]
    )
    product_path = product_path or relative.name in policy["product_file_names"]
    product_path = product_path or any(
        path.endswith(suffix) for suffix in policy["product_suffixes"]
    )
    if not product_path or branch_matches:
        return None
    return (
        "Moru Core ticket gate: product code cannot be edited on the "
        f"ticketless branch `{branch or '<detached>'}` ({path}). Create or reuse "
        "the task ticket, then use its key in the dedicated worktree branch. "
        "Documentation, agent rules, and local runtime files remain exempt."
    )


def current_branch(root: Path) -> str:
    result = _checkout_field(root, "checkout-current-branch")
    if result is not None and isinstance(result["value"], str):
        return result["value"]
    return _current_branch_reference(root)


def _current_branch_reference(root: Path) -> str:
    # HEAD names the branch as `ref: refs/heads/<name>`; anything else, such as
    # a detached commit, is left for git to report.
    git_dir = _checkout_git_dir(root) if _common_dir_from_disk(root) else None
    if git_dir is not None:
        try:
            head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            head = ""
        if head.startswith("ref: refs/heads/"):
            return head[len("ref: refs/heads/"):]
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "branch", "--show-current"],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


# Four different conditions end at this one refusal, and for a long time it
# described only the last of them. A reader who hit any of the other three read
# a remedy that did not apply -- "go work in a linked worktree" when they were
# already in one -- and looked for a cause in the wrong place. Naming the
# condition costs one sentence and is the difference between a refusal a reader
# can act on and one they have to guess at.
UNREADABLE_SYNTAX = "unreadable_syntax"
COMPUTED_TEXT = "computed_text"
NAMED_TARGET = "named_target"
AUTHORING_GIT = "authoring_git"
WORKFLOW_START_TARGET = "workflow_start_target"

DENIAL_CAUSES = {
    UNREADABLE_SYNTAX: (
        "Cause: use one literal command; chains, pipes, and multiline input are "
        "not accepted. "
    ),
    COMPUTED_TEXT: (
        "Cause: expand substitutions, backquotes, and variables before running "
        "the command. "
    ),
    NAMED_TARGET: "Cause: the command names a protected-checkout path. ",
    AUTHORING_GIT: "Cause: this Git command writes to the protected checkout. ",
    WORKFLOW_START_TARGET: (
        "Cause: this start would bind its run to the protected checkout, which "
        "is what `--project` names. "
    ),
}

# A `start` is refused by where its run would be bound, not by where the shell
# happens to stand, so the worktree remedies below do not fit it: no amount of
# `git -C` or `cd` changes what `--project` says, and a reader who followed
# that advice moved the shell and was refused again in the same words. What a
# start needs is a different `--project`, and -- when it is not alone on the
# line -- to be the only command on it.
WORKFLOW_START_REMEDY = (
    "Next: bind the run to a linked worktree by passing `--project <worktree>`; "
    "moving the shell does not change where the run is bound. If no worktree "
    "exists yet, run alone: `git worktree add <path> -b <branch> <base>`, then "
    "start again against it."
)
CHAINED_START_REMEDY = (
    "Next: run the workflow start hook alone, as the only command on the line, "
    "and run whatever it was chained with separately."
)

# A path is read wherever it is written, including inside a larger token, because
# `sh -c 'touch <protected>/x'` names its target as a substring and would
# otherwise pass. The cost is that a path can be found in a token that is not a
# path operand at all -- a `sed` expression mentioning the checkout, an argument
# handed to a script -- and the refusal then reads as if the file being written
# were the problem. Saying which path was found is the difference: three times in
# one session the wrong operand was blamed, twice by the agent maintaining this
# file, because the sentence above names no path at all.
NAMED_TARGET_PATH = "Cause: protected path named: `{named}`. "

# A pipeline of recognised readers is admitted, so "chains and pipes are not
# accepted" was false for the line that actually got refused: one step (awk,
# `uniq -c`, a script) was not a recognised read. The reader split a working
# pipeline apart instead of replacing that one step.
UNREAD_STEP = "unread_step"
UNREAD_STEP_CAUSE = (
    "Cause: use one literal command; chains, pipes, and multiline input are "
    "not accepted. Readers may pipe; `{named}` is not one. "
)


def named_target_cause(named: str = "") -> str:
    """The named-target sentence, carrying the path when one is known."""

    if not named:
        return DENIAL_CAUSES[NAMED_TARGET]
    return NAMED_TARGET_PATH.format(named=named)


def worktree_deny_reason(
    root: Path, branch: str, cause: str = "", named: str = "", *,
    require_linked_worktree: bool = True,
    remedy: str = "",
) -> str:
    is_main = (root / ".git").is_dir()
    is_codex = os.environ.get("MORU_PRETOOL_RUNTIME", "") == "codex"
    native_reason = _native_worktree_deny_reason(
        root, branch, is_main, require_linked_worktree, cause, named, remedy, is_codex
    )
    if native_reason is not None:
        return native_reason
    location = (
        "main checkout"
        if require_linked_worktree and is_main
        else f"protected branch `{branch}`"
    )
    if cause == NAMED_TARGET:
        explanation = named_target_cause(named)
    elif cause == UNREAD_STEP:
        explanation = UNREAD_STEP_CAUSE.format(named=named)
    else:
        explanation = DENIAL_CAUSES.get(cause, "")
    unresolved = cause in {UNREADABLE_SYNTAX, COMPUTED_TEXT, UNREAD_STEP}
    outcome = "effect unresolved" if unresolved else "write blocked"
    prefix = f"Moru worktree gate: {outcome} in {location}: {root}. "
    # Without this the agent had no way to act on a user who explicitly
    # allowed writing here, and told them it could not be done.
    approved = (
        f" If the user explicitly approved this, prefix the Bash command "
        f"with `{MAIN_CHECKOUT_OVERRIDE_ENV}=1`."
        if location == "main checkout" and not unresolved
        else ""
    )
    if remedy:
        # A caller that knows what the command was asking for says so itself.
        # Everything below is advice about where the shell stands, which is the
        # right answer for an edit and the wrong one for a workflow start.
        return prefix + explanation + remedy + approved
    remedy = (
        "Next: use the task worktree and restart the workflow. If needed, run "
        "alone: `git worktree add <path> -b <branch> <base>`."
        if require_linked_worktree
        else "Next: use a task branch outside this project's protected branches."
    )
    if unresolved and require_linked_worktree:
        # An unresolved line is usually a lookup with one unclassified step;
        # sending a reader to a new worktree and workflow fixed nothing.
        remedy = (
            "Next: run that step alone and keep going; a write uses the task "
            "worktree (`git worktree add <path> -b <branch> <base>`)."
        )
    if (require_linked_worktree and cause != UNREAD_STEP
            and os.environ.get("MORU_PRETOOL_RUNTIME", "") == "codex"):
        remedy = (
            "Next: target the existing task worktree explicitly with "
            '`git -C "<worktree>" <args>` or `cd "<worktree>" && <command>`. '
            "Codex may omit exec workdir from the hook payload, leaving the session cwd. "
            "Reuse the bound task; create/start one only if none exists. "
            "Explicit targeting does not grant sandbox permission or allow writes to main."
        )
    return prefix + explanation + remedy + approved


def worktree_denial(
    root: Path, cause: str = "", named: str = "", *, remedy: str = ""
) -> str | None:
    policy = worktree_policy(root)
    if policy is None or os.environ.get(MAIN_CHECKOUT_OVERRIDE_ENV, "").strip() == "1":
        return None
    branch = current_branch(root)
    requires_linked = policy["require_linked_worktree"]
    is_main = (root / ".git").is_dir()
    if not ((requires_linked and is_main) or branch in set(policy["protected_branches"])):
        return None
    is_codex = os.environ.get("MORU_PRETOOL_RUNTIME", "") == "codex"
    native_result = _native_worktree_denial(
        root,
        branch,
        is_main,
        requires_linked,
        list(policy["protected_branches"]),
        False,
        cause,
        named,
        remedy,
        is_codex,
    )
    if native_result is not None and native_result[0] and native_result[1] is not None:
        return native_result[1]
    return worktree_deny_reason(
        root,
        branch,
        cause,
        named,
        require_linked_worktree=requires_linked,
        remedy=remedy,
    )
