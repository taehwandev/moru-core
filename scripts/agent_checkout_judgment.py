"""Shared commit-retirement judgment; reads Git and bound run evidence only.

Owner: integration and named discard admission; allowed imports: stdlib and
runtime evidence reader; forbidden imports: mutation or approval creation.
Callers: checkout removal, HQ retirement, delivery cleanup. Tests: checkout removal.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import stat
import subprocess
from pathlib import Path


def _read_git(root: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(['git', '--no-replace-objects', '-C', str(root), *args],
                                capture_output=True, text=True, timeout=15)
        return (result.stdout if '-z' in args else result.stdout.strip()) if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def local_default_integrated(main: Path, head: str, base: str | None, branch: str) -> bool:
    """Accept integration into the local default branch when it is fast-forward ahead of origin."""
    return _local_default_proof(main, head, base, branch) is not None


def _local_default_proof(main: Path, head: str, base: str | None, branch: str) -> tuple[str, str] | None:
    if not base or not base.startswith("refs/remotes/origin/") or branch.startswith("release/"):
        return None
    if branch and protected_branch(main, branch, base):
        return None
    local_base = base.replace("refs/remotes/origin/", "refs/heads/", 1)
    if is_ancestor(main, base, local_base) and (proof := integration_evidence(main, head, local_base)):
        return local_base, proof
    return None


def cleanup_command_verdict(cwd: Path, session: dict, command: str, tokens: list[str],
                            simple: bool) -> str:
    """Scope an active cleanup run after the ordinary checkout loss checks."""
    from agent_runtime_session import resolve_runtime_evidence
    from agent_run_states import ACTIVE_RUN_STATES

    top = _read_git(cwd, "rev-parse", "--show-toplevel")
    if not top or not session.get("session_id"):
        return ""
    try:
        evidence = resolve_runtime_evidence(Path(top), session, ACTIVE_RUN_STATES)
        if not evidence:
            return ""
        record = json.loads(evidence.read_text(encoding="utf-8"))
        route = record["route"]
        if route.get("command") != "cleanup":
            return ""
        envelope = route["request_classification"]["intent_envelope"]
        if (record.get("execution_mode", {}).get("read_only")
                or envelope.get("authority") != "envelope"
                or envelope.get("effective_effect") != "destructive"
                or envelope.get("schema_valid") is not True or envelope.get("failures") != []):
            return "deny"
        if (not simple or not re.fullmatch(r"""[\w./@+: '"-]+""", command)
                or shlex.split(command) != tokens or tokens[0] != "git"):
            return "deny"
        common = _read_git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if not common:
            return "deny"
        main = Path(common).parent
        args = tokens[1:]
        here = cwd
        if args[:1] == ["-C"]:
            here = cwd / args[1]
            if here.resolve(strict=True) != here:
                return "deny"
            args = args[2:]
        if here not in (main, Path(top)) or _read_git(
                here, "rev-parse", "--path-format=absolute", "--git-common-dir") != common:
            return "deny"
        if args[:2] == ["worktree", "remove"]:
            if len(args) != 3 and not (len(args) == 4 and args[2] in ("-f", "--force", "--")):
                return "deny"
            if not args[-1] or args[-1].startswith("-"):
                return "deny"
            target = here / args[-1]
            from agent_linked_checkout import registered_task, require_owned, require_quiet
            from agent_approved_recovery import _idle_sibling
            from agent_repository_checkouts import checkout_removal_hazard
            branch, head = registered_task(main, target)
            require_owned(main, branch)
            require_quiet(target)
            base = default_integration_ref(main)
            nonforced = len(args) == 3 or args[2] == "--"
            if (target == Path(top) or not _idle_sibling(Path(top), target)
                    or checkout_removal_hazard(target)
                    or not (integration_evidence(main, head, base)
                            or (nonforced and local_default_integrated(main, head, base, branch)))
                    or registered_task(main, target) != (branch, head)):
                return "deny"
            return "allow"
        if len(args) == 3 and args[0] == "branch" and args[1] in ("-d", "-D"):
            branch = args[2]
            base = default_integration_ref(main)
            tip = _read_git(main, "show-ref", "--verify", "--hash", "refs/heads/" + branch)
            from agent_linked_checkout import require_owned
            require_owned(main, branch)
            if not tip:
                return "deny"
            if not integration_evidence(main, tip, base):
                if args[1] != "-d" or not local_default_integrated(main, tip, base, branch):
                    return "deny"
                listing = _read_git(main, "worktree", "list", "--porcelain", "-z")
                if not listing or f"branch refs/heads/{branch}" in listing.split("\0"):
                    return "deny"
            if tip == _read_git(main, "show-ref", "--verify", "--hash", "refs/heads/" + branch):
                return "allow"
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError, RuntimeError, subprocess.SubprocessError):
        return "deny"
    return "deny"


def default_integration_ref(root: Path) -> str | None:
    """Resolve the published default, or the local default in an offline repository."""
    remotes = _read_git(root, 'remote')
    if remotes is None:
        return None
    published = 'refs/remotes/origin/'
    refs = _read_git(root, 'for-each-ref', '--format=%(refname)', published)
    if refs is None:
        return None
    if 'origin' in remotes.splitlines() or refs:
        default = _read_git(root, 'symbolic-ref', '--quiet', published + 'HEAD')
        candidates = [default] if default and default.startswith(published) else [
            published + name for name in ('main', 'master', 'trunk', 'develop')
        ]
    elif remotes:
        return None
    else:
        from claude_worktree_gate import worktree_policy
        common = _read_git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir')
        if not common:
            return None
        primary = Path(common).parent
        configured = _read_git(primary, 'config', '--get', 'init.defaultBranch')
        current = _read_git(primary, 'symbolic-ref', '--quiet', '--short', 'HEAD')
        if current in (worktree_policy(primary) or {}).get("protected_branches", []) or current == 'develop':
            configured = current
        candidates = ['refs/heads/' + name for name in
                      (configured, 'main', 'master', 'trunk', 'develop') if name]
    return next((ref for ref in candidates if _read_git(root, 'rev-parse', '--verify',
                                                        ref + '^{commit}')), None)


def is_ancestor(root: Path, tip: str, integration: str | None) -> bool:
    return integration is not None and _read_git(
        root, 'merge-base', '--is-ancestor', tip, integration
    ) == ''


def integration_evidence(root: Path, tip: str, base: str | None) -> str | None:
    """Return the Git evidence that a tip's work is present in the integration ref."""
    head = _read_git(root, 'rev-parse', '--verify', tip + '^{commit}')
    integration = _read_git(root, 'rev-parse', '--verify', base + '^{commit}') if base else None
    if not head or not integration:
        return None
    if is_ancestor(root, head, integration):
        return 'ancestry'
    # Git cherry omits merges, whose conflict resolutions may contain unique work.
    merges = _read_git(root, 'rev-list', '--merges', f'{integration}..{head}')
    patches = _read_git(root, 'cherry', integration, head)
    if merges == '' and patches and all(line.startswith('- ') for line in patches.splitlines()):
        return 'patch equivalence'
    # A custom driver can discard branch content or execute arbitrary commands.
    drivers = _read_git(root, 'config', '--name-only', '--list')
    if drivers is None or any(key.startswith('merge.') and key.endswith('.driver')
                              for key in drivers.splitlines()):
        return None
    tree = _read_git(root, 'rev-parse', '--verify', integration + '^{tree}')
    if tree and _read_git(root, 'merge-tree', '--write-tree', integration, head) == tree:
        return 'unchanged merge tree'
    return None


def carried_evidence(root: Path, tip: str, branch: str,
                     excluded: frozenset[str] = frozenset()) -> str | None:
    """Name a surviving branch that holds every patch and final path content of a tip.

    `excluded` names branches deleted by the same cleanup; they cannot carry it.
    A remote branch counts only while the server still reports the tracked commit.
    """
    head = _read_git(root, 'rev-parse', '--verify', tip + '^{commit}')
    refs = _read_git(root, 'for-each-ref', '--format=%(refname)%09%(objectname)%09%(symref)',
                     'refs/heads/', 'refs/remotes/')
    remotes = _read_git(root, 'remote')
    if not head or not branch or refs is None or remotes is None:
        return None
    # A local integration branch ahead of its publication is not a carrier;
    # the published default is judged by `integration_evidence` alone.
    gone = excluded | {branch, 'main', 'master', 'trunk'}
    for row in refs.splitlines():
        ref, oid, symref = (row.split('\t') + [''])[:3]
        remote = ''
        if ref.startswith('refs/heads/'):
            name = ref.removeprefix('refs/heads/')
        else:
            remote = next((r for r in remotes.splitlines()
                           if ref.startswith(f'refs/remotes/{r}/')), '')
            name = ref.removeprefix(f'refs/remotes/{remote}/')
            if not remote:
                continue
        if symref or name in gone or not _carries(root, oid, head):
            continue
        if remote:
            live = _read_git(root, 'ls-remote', '--', remote, 'refs/heads/' + name)
            if live != f'{oid}\trefs/heads/{name}':
                continue
        return 'carried by ' + ref
    return None


def _carries(root: Path, carrier: str, head: str) -> bool:
    """Require patch equivalence on a merge-free range and equal content on changed paths."""
    if is_ancestor(root, head, carrier):
        return True
    patches = _read_git(root, 'cherry', carrier, head)
    if (_read_git(root, 'rev-list', '--merges', f'{carrier}..{head}') != ''
            or not patches or not all(line.startswith('- ') for line in patches.splitlines())):
        return False
    fork = _read_git(root, 'merge-base', carrier, head)
    changed = _read_git(root, 'diff', '--name-only', '-z', '--no-renames',
                        '--ignore-submodules=none', fork, head, '--') if fork else None
    paths = [path for path in (changed or '').split('\0') if path]
    return bool(paths) and _read_git(
        root, '--literal-pathspecs', 'diff', '--name-only', '-z', '--no-ext-diff',
        '--no-textconv', '--ignore-submodules=none', carrier, head, '--', *paths) == ''


def retirement_evidence(root: Path, tip: str, base: str | None, branch: str,
                        excluded: frozenset[str] = frozenset()) -> str | None:
    """Default-branch integration, or a surviving branch that carries a task branch."""
    if evidence := integration_evidence(root, tip, base):
        return evidence
    if not base or branch.startswith('release/') or protected_branch(root, branch, base):
        return None
    return carried_evidence(root, tip, branch, excluded)


def automatic_retirement_proof(root: Path, tip: str, base: str | None, branch: str, *,
                               allow_local: bool) -> tuple[str, str] | None:
    """Keep the effective merge ref with its proof. Local fallback never proves publication."""
    if not base or not branch:
        return None
    if evidence := retirement_evidence(root, tip, base, branch):
        return base, evidence
    return _local_default_proof(root, tip, base, branch) if allow_local else None


def protected_branch(root: Path, branch: str, base: str | None) -> bool:
    """Keep the integration branch and project-declared long-lived refs."""
    from claude_worktree_gate import worktree_policy

    protected = set((worktree_policy(root) or {}).get("protected_branches", []))
    return (branch in protected | {"main", "master", "trunk", "develop"} or
            base in {f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"})


def local_release_is_integrated(root: Path, branch: str, tip: str) -> bool:
    """Check live remote heads and require ancestry for a local-only release."""
    ref = f"refs/heads/{branch}"
    if not tip or _read_git(root, "check-ref-format", ref) is None:
        return False
    remotes = _read_git(root, "remote")
    if not remotes or "origin" not in remotes.splitlines():
        return False
    default_tip = None
    for remote in remotes.splitlines():
        output = _read_git(root, "ls-remote", "--symref", "--", remote, "HEAD", ref)
        if output is None:
            return False
        rows = [line.split("\t", 1) for line in output.splitlines()]
        if any(name == ref for _, name in rows):
            return False
        if remote == "origin":
            heads = [value for value, name in rows if name == "HEAD"]
            default = next((value.removeprefix("ref: ") for value in heads
                            if value.startswith("ref: refs/heads/")), None)
            if not default or protected_branch(root, branch, default):
                return False
            default_tip = next((value for value in heads
                                if re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", value)), None)
    return is_ancestor(root, tip, default_tip)


def retirement_allowed(root: Path, tip: str, base: str, *, branch: str = '',
                       run_id: str = '', session: dict | None = None,
                       run_cwd: Path | None = None, branch_delete: bool = False,
                       excluded: frozenset[str] = frozenset()) -> bool:
    """Require integration or carrier evidence, or a bound named discard."""
    if branch and protected_branch(root, branch, base):
        return False
    if branch.startswith("release/"):
        return local_release_is_integrated(root, branch, tip)
    if retirement_evidence(root, tip, base, branch, excluded):
        return True
    if (not _read_git(root, 'rev-parse', '--verify', tip + '^{commit}')
            or not _read_git(root, 'rev-parse', '--verify', base + '^{commit}')):
        return False
    return _request_names_target(root, branch, run_id, session, run_cwd, branch_delete)


def _request_names_target(root, branch, run_id, session, run_cwd, branch_delete, *, verify=False):
    if not branch and not run_id:
        return False
    from agent_runtime_session import resolve_runtime_evidence, runtime_session
    from agent_run_states import ACTIVE_RUN_STATES
    try:
        identity = session if session is not None else runtime_session()
        if not identity.get('session_id'):
            return False
        project = root
        if run_cwd is not None:
            common_args = ('rev-parse', '--path-format=absolute', '--git-common-dir')
            common = _read_git(root, *common_args)
            if not common:
                return False
            if _read_git(run_cwd, *common_args) == common:
                top = _read_git(run_cwd, 'rev-parse', '--show-toplevel')
                if not top:
                    return False
                project = Path(top)
            else:
                # Only branch deletion can use a separate cleanup entry in
                # the target repository. Never consult the source repo's run.
                if not branch_delete or not branch or run_id:
                    return False
        path = resolve_runtime_evidence(project, identity, ACTIVE_RUN_STATES)
        if path is None:
            return False
        record = json.loads(path.read_text(encoding='utf-8'))
        if record['route'].get('command') != 'cleanup':
            return False
        classification = record['route']['request_classification']['intent_envelope']
        if (classification.get('authority') != 'envelope'
                or classification.get('effective_effect') != 'destructive'
                or classification.get('schema_valid') is not True
                or classification.get('failures') != []):
            return False
        if verify:
            return bool(branch and branch in _direct_request_lines(record['request_intake']['request']))
        from agent_checkout_owner_message import owner_message_matches

        return owner_message_matches(root, project, identity, record['request_intake'].get('owner_message'),
                                     (branch, run_id), _direct_request_lines)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def _direct_request_lines(request: str) -> set[str]:
    lines = set()
    fence = ''
    for line in request.splitlines():
        marker = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ''
        elif marker:
            fence = marker[1]
        elif line and not line[0].isspace() and not line.startswith('>'):
            lines.add(line)
    return lines


def checkout_content_matches(checkout: Path, base: str) -> bool:
    """Check staged and materialized changed paths against the published tree."""
    tip = _read_git(checkout, 'rev-parse', '--verify', base + '^{commit}')
    if not tip:
        return False
    for index_args, compare in ((('--cached',), ('HEAD',)), ((), ())):
        changed = _read_git(checkout, 'diff', *index_args, '--name-only', '-z',
                            '--no-renames', '--ignore-submodules=none', *compare, '--')
        if changed is None:
            return False
        paths = [path for path in changed.split('\0') if path]
        if paths and _read_git(checkout, '--literal-pathspecs', 'diff', *index_args,
                               '--no-ext-diff', '--no-textconv', '--ignore-submodules=none',
                               '--name-only', '-z', tip, '--', *paths) != '':
            return False
    untracked = _read_git(checkout, 'ls-files', '--others', '--exclude-standard', '-z')
    return untracked is not None and all(
        _untracked_matches(checkout, tip, path) for path in untracked.split('\0') if path
    )


def _untracked_matches(checkout: Path, tip: str, path: str) -> bool:
    entry = _read_git(checkout, '--literal-pathspecs', 'ls-tree', '-z', tip, '--', path)
    if not entry or not entry.endswith('\t' + path + '\0'):
        return False
    mode, kind, oid = entry.split('\t', 1)[0].split()
    try:
        candidate = checkout / path
        metadata = candidate.lstat()
        if mode == '120000' and stat.S_ISLNK(metadata.st_mode):
            result = subprocess.run(['git', '-C', str(checkout), 'hash-object', '--stdin'],
                                    input=os.fsencode(os.readlink(candidate)), capture_output=True, timeout=5)
            return result.returncode == 0 and result.stdout.decode().strip() == oid
        if not stat.S_ISREG(metadata.st_mode) or kind != 'blob':
            return False
        expected_mode = '100755' if metadata.st_mode & stat.S_IXUSR else '100644'
        return mode == expected_mode and _read_git(checkout, 'hash-object', '--no-filters', '--', path) == oid
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def verified_named_checkout(root: Path, checkout: Path, tip: str, base: str, branch: str,
                            session: dict | None, run_cwd: Path) -> bool:
    """Apply the same integration judgment before ignoring stale checkout records."""
    if not (_request_names_target(root, branch, '', session, run_cwd, True, verify=True)
            and integration_evidence(root, tip, base)
            and retirement_allowed(root, tip, base, branch=branch)
            and checkout_content_matches(checkout, base)):
        return False
    from agent_aux_worktrees import _cwd_paths
    from agent_run_owner import owner_is_gone
    from agent_state_read import registry_path
    try:
        ignored = _read_git(checkout, 'ls-files', '--others', '--ignored', '--exclude-standard',
                            '--directory', '-z')
        if ignored is None or any(not _generated_checkout_path(checkout, path)
                                  for path in ignored.split('\0') if path):
            return False
        if any(path.is_relative_to(checkout) for path in _cwd_paths()):
            return False
        registry = registry_path(checkout)
        if not registry.exists():
            return True
        runs = json.loads(registry.read_text())['runs']
        return isinstance(runs, list) and all(
            row.get('state') in {'completed', 'cancelled'} or all(
                owner_is_gone(row.get(key)) for key in ('owner', 'claim_owner')
            ) for row in runs
        )
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError):
        return False


def _generated_checkout_path(checkout: Path, path: str) -> bool:
    if path == '.moru/' or path.startswith('.moru/') or path in {
        '.vibeguard/', '.pytest_cache/', '__pycache__/', '.ruff_cache/', '.mypy_cache/',
        'target/', 'macos/.build/', 'macos/Generated/',
        'mobile-kmp/.gradle/', 'mobile-kmp/.kotlin/', 'mobile-kmp/build/',
        'mobile-kmp/androidApp/build/', 'mobile-kmp/shared/build/',
    }:
        return True
    if not path.endswith('/'):
        return False
    from agent_checkout_archive import _BUILD_DIRS, _BUILD_MARKERS, _TOOL_CACHES, _regular_marker

    entry = Path(path.rstrip('/'))
    if entry.name in _TOOL_CACHES or entry.as_posix() in _BUILD_DIRS:
        return True
    markers = _BUILD_MARKERS.get(entry.name)
    if not markers:
        return False
    candidates = [str(entry.parent / name) for name in markers]
    staged = _read_git(checkout, '--literal-pathspecs', 'ls-files', '--stage', '-z', '--', *candidates)
    if not staged:
        return False
    expected = {os.fsencode(name) for name in candidates}
    return any(_regular_marker(os.fsencode(row)) in expected for row in staged.split('\0') if row)
