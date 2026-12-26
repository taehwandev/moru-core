"""Which publications a finished run admits, and why it refuses the rest.

Owner: post-finish admission of add, commit, push, tag, pull-request creation,
a bounded rebase and a finished worktree's fast-forward, alone or chained with
read-only observations, plus the refusal that names the failing cause.
Allowed imports: the standard library, claude_bash_git, claude_bash_raw_lines,
claude_bash_syntax, claude_command_effect, claude_worktree_gate,
claude_pretool_worktree_integration, support.native_probe_transport, and the
publication/rebase admission modules (lazily).
Forbidden imports: claude_pretool_gate; run evidence arrives as FinishedRuns.
Callers/tests: claude_pretool_gate (which re-exports these names);
tests/test_agent_publication_admission.py, test_agent_rebase_admission.py,
test_finished_worktree_integration.py.
Verification: those modules.
"""

from __future__ import annotations

from pathlib import Path

from claude_bash_git import git_subcommand
from claude_bash_raw_lines import raw_command_segments
from claude_bash_syntax import SHELL_PROGRAMS, command_behind_wrappers, shell_c_payload
from claude_command_effect import (
    GH_PR_MERGE_REASON,
    apple_notarization,
    command_effect,
    github_pr_merge,
    github_publication,
    vercel_deployment,
)
from claude_pretool_worktree_integration import (
    FinishedRuns,
    integrates_finished_worktree,
    pushes_finished_checkout_commit,
)
from claude_worktree_gate import bash_command_kind, project_publication_kind
from support.native_probe_transport import NativeProbe

# The steps the lifecycle names after finish: "before final report, commit,
# release, or handoff". Deliberately not the ordinary-Git set, which also holds
# `clean`, `reset`, `rm` and unrestricted `rebase`. The separate bounded rebase
# path admits local Git work, then checks resulting inputs before publication.
PUBLICATION_GIT_SUBCOMMANDS = frozenset({"add", "commit", "push", "tag"})
DEFAULT_PROTECTED_BRANCHES = frozenset({"main", "master", "develop"})
# Which other checkout's finish admitted the last publication, for the allow
# reason; "" when the pushing checkout's own finish did, or nothing did.
_CROSS_CHECKOUT_NOTE = {"note": ""}


def cross_checkout_note() -> str:
    """One clause naming the run and checkout that admitted a cross-checkout push."""

    return _CROSS_CHECKOUT_NOTE["note"]


def _publication_segments(command: str, depth: int = 0) -> list[list[str]] | None:
    """Read shell payloads with the same parser as the pre-finish hold.

    Each inner segment still needs its own receipt or read-only verdict.
    Shell scripts, positional arguments and unreadable payloads stay refused.
    """
    if depth >= 8:
        return None
    segments = raw_command_segments(command, reject_redirections=True)
    if not segments:
        return None
    output = []
    for segment in segments:
        inner = command_behind_wrappers(segment)
        if inner and Path(inner[0]).name in SHELL_PROGRAMS:
            payload, readable = shell_c_payload(inner, 1)
            if not readable or payload is None:
                return None
            option_index = next(i for i, word in enumerate(inner[1:], 1)
                                if word.startswith("-") and "c" in word[1:])
            if len(inner) != option_index + 2:
                return None
            nested = _publication_segments(payload, depth + 1)
            if not nested:
                return None
            output.extend(nested)
        else:
            output.append(segment)
    return output


def publishes_finished_work(
    root: Path,
    session_id: str,
    tokens: list[str],
    runs: FinishedRuns,
    cwd: Path | None = None,
) -> bool:
    """Admit finished work without granting new publication authority.

    Registry completion and freshness select a candidate only. Its receipt
    must also bind unchanged source/rules content and an admitted effect at
    least as strong as this action. A commit of identical finished bytes does
    not invalidate that receipt; edits do. Repeated attempts are not counted
    as authority and must pass these checks each time. PR merge and arbitrary
    API writes retain their separate admission paths.
    """

    if not tokens:
        return False
    command = command_behind_wrappers(tokens)
    if not command:
        return False
    # Integration of a finished worktree is admitted here so that every
    # caller of this function -- the chain reader, the main verdict loop
    # and the reached-into-project check -- inherits one answer.
    if Path(command[0]).name == "git" and git_subcommand(command)[0] == "merge":
        return integrates_finished_worktree(root, session_id, command, runs, cwd)
    from agent_publication_admission import PublicationAdmission

    if Path(command[0]).name == "git" and git_subcommand(command)[0] == "rebase":
        from agent_rebase_admission import rebase_continuation_shape

        # Only the ordinary invocation: no -c, alternate worktree or git-dir.
        if command != tokens or command[:2] != ["git", "rebase"] or not rebase_continuation_shape(
            root, command[2:], set(runs.protected_branches(root) or DEFAULT_PROTECTED_BRANCHES),
        ):
            return False
        evidence = runs.evidence(root, session_id)
        return runs.is_fresh(evidence) and PublicationAdmission.allows(root, evidence, "git_write")
    effect = _publication_effect(root, command, cwd or root)
    if not effect:
        return False
    evidence = runs.evidence(root, session_id)
    if runs.is_fresh(evidence) and PublicationAdmission.allows(root, evidence, effect):
        return True
    # Only the ordinary invocation: no -C, alternate worktree or git-dir.
    admitted = command == tokens and pushes_finished_checkout_commit(root, session_id, command, runs, cwd)
    if not admitted:
        return False
    checkout, run_id = admitted
    _CROSS_CHECKOUT_NOTE["note"] = f" (admitted by run {run_id} finished in {checkout})"
    return True


def _native_finished_publication_effect(
    program: str,
    git_sub: str,
    is_gh: bool,
    is_vercel: bool,
    is_apple: bool,
    project_kind: str,
) -> str | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "pretool-publication-policy",
        {
            "kind": "finished_publication_effect",
            "program": program,
            "git_subcommand": git_sub,
            "is_github_publication": is_gh,
            "is_vercel_deployment": is_vercel,
            "is_apple_notarization": is_apple,
            "project_publication_kind": project_kind,
        },
    )
    if (
        isinstance(reply, dict)
        and set(reply) == {"effect"}
        and reply["effect"] in {"", "git_write", "external_write"}
    ):
        return reply["effect"]
    return None


def _native_finished_publication_denial(
    refusal: str, unadmitted_pr_merge: bool, gh_pr_merge_reason: str
) -> str | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "pretool-publication-policy",
        {
            "kind": "finished_publication_denial",
            "refusal": refusal,
            "unadmitted_pr_merge": unadmitted_pr_merge,
            "gh_pr_merge_reason": gh_pr_merge_reason,
        },
    )
    if (
        isinstance(reply, dict)
        and set(reply) == {"reason"}
        and isinstance(reply["reason"], str)
        and reply["reason"].startswith("Moru lifecycle: ")
    ):
        return reply["reason"]
    return None


def _publication_effect(root: Path, command: list[str], cwd: Path) -> str:
    """The effect a post-finish publication needs, or "" when it is not one.

    One answer for admission and for the denial that explains a refusal, so
    the two can never disagree about what a command requires.
    """

    program = Path(command[0]).name
    if program == "git":
        subcommand, _arguments = git_subcommand(command)
        native_effect = _native_finished_publication_effect(
            program, subcommand or "", False, False, False, ""
        )
        if native_effect is not None:
            return native_effect
        if subcommand not in PUBLICATION_GIT_SUBCOMMANDS:
            return ""
        return "external_write" if subcommand == "push" else "git_write"
    kind = project_publication_kind(root, command, cwd)
    is_gh = bool(github_publication(command))
    is_vercel = bool(vercel_deployment(command))
    is_apple = bool(apple_notarization(command))
    if not (is_gh or is_vercel or is_apple or kind):
        return ""
    native_effect = _native_finished_publication_effect(
        program, "", is_gh, is_vercel, is_apple, kind
    )
    if native_effect is not None:
        return native_effect
    if is_gh or is_vercel or is_apple or kind == "publishes":
        return "external_write"
    if kind == "not_publication":
        # A declared check form (for example `create_pr.py --check`) guards the
        # publication after finish. It was refused as an unknown effect, so the
        # agent hand-wrote the provider API call instead. The lowest receipt a
        # finish records admits it; it still needs that fresh, unchanged finish.
        return "git_write"
    return ""


_REFUSAL_CAUSES = {
    "missing_receipt": "finish recorded no publication receipt for this run",
    "unreadable_receipt": "this run's publication receipt is unreadable",
    "unverifiable_receipt": "the receipt could not be checked against this run's current evidence and inputs",
    "foreign_receipt": "the receipt belongs to other evidence; the run changed after finish",
    "project_changed": "project files changed after finish",
    "rules_changed": "Moru rules changed after finish",
}


def has_finished_publication(root: Path, command: str, cwd: Path) -> bool:
    """Whether a readable segment needs post-finish proof, including local Git.

    The open-run hold intentionally excludes local add/commit. Reusing that
    classifier here hid receipt failures behind an unrelated old paused run.
    This detects an effect only; it never grants authority or admission.
    """
    for segment in _publication_segments(command) or []:
        tokens = command_behind_wrappers(segment)
        if tokens and _publication_effect(root, tokens, cwd):
            return True
    return False


def finished_publication_denial(
    root: Path, session_id: str, command: str, cwd: Path, runs: FinishedRuns
) -> str:
    """Say why a completed run cannot admit this publication, not every reason it might."""

    refusal = ""
    unadmitted_pr_merge = False
    evidence = runs.evidence(root, session_id)
    for segment in _publication_segments(command) or []:
        tokens = command_behind_wrappers(segment)
        effect = _publication_effect(root, tokens, cwd) if tokens else ""
        if not effect and tokens and github_pr_merge(tokens) == "unadmitted":
            unadmitted_pr_merge = True
            break
        if not effect or evidence is None:
            continue
        from agent_publication_admission import PublicationAdmission

        refusal = PublicationAdmission.refusal(root, evidence, effect)
        break
    native_reason = _native_finished_publication_denial(
        refusal, unadmitted_pr_merge, GH_PR_MERGE_REASON
    )
    if native_reason is not None:
        return native_reason
    cause = "the command is not a lone admissible publication; run it without chained writes"
    if unadmitted_pr_merge:
        cause = GH_PR_MERGE_REASON
    elif refusal.startswith("effect:"):
        granted, needed = refusal.removeprefix("effect:").split("<")
        cause = (
            f"the run was admitted for {granted} and this publication needs {needed}. "
            "When the user's request authorizes push, pull-request creation or merge, start "
            "that run with --approved-effect external_write so its finish admits them"
        )
    elif refusal:
        cause = _REFUSAL_CAUSES.get(refusal, refusal)
        if refusal in {"project_changed", "rules_changed"}:
            return (
                f"Moru lifecycle: this publication is blocked because {cause}. "
                "The completed run is immutable. Wait for concurrent changes to settle and reconcile the "
                "intended diff. Use a fresh start in this checkout with the same authorized scope. "
                "Revalidate affected checks, then run review and finish on the current inputs before retrying. "
                "Keep unrelated edits out of the publication."
            )
    return (
        "Moru lifecycle: a completed run exists for this session, but it cannot "
        f"admit this publication: {cause}. Do not open another run or repeat finish "
        "merely to change command syntax; enter a new scoped workflow only for a new "
        "authorized write."
    )


def publishes_finished_command(
    root: Path,
    session_id: str,
    command: str,
    cwd: Path,
    runs: FinishedRuns,
) -> bool:
    """Allow only finished publications plus harmless observations in a chain.

    A finished run already authorizes add/commit/push and PR creation. Shells
    commonly join those with ``&&``; requiring a lone command recreated a
    second lifecycle for the exact same publication. Every other segment must
    independently classify read-only, so ``git push && touch file`` stays
    blocked and a finish never becomes general shell authority.
    """

    # Redirection operands are file targets, not executable read-only segments.
    # A completed run does not grant new filesystem writes via shell redirects.
    _CROSS_CHECKOUT_NOTE["note"] = ""
    segments = _publication_segments(command)
    if not segments:
        return False
    # A rebase may change the attested bytes. Never pre-authorize a following
    # push/commit using the receipt captured before that rebase executes.
    if len(segments) != 1 and any(git_subcommand(segment)[0] == "rebase" for segment in segments):
        return False
    published = False
    for segment in segments:
        if publishes_finished_work(root, session_id, segment, runs, cwd):
            published = True
            continue
        legacy_kind = bash_command_kind(segment, True, cwd)
        effect, _reason = command_effect(segment, True, legacy_kind)
        if effect != "read_only":
            return False
    return published
