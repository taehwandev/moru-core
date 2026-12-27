"""Owner: auxiliary CLI inventory and Git transport. Allowed imports: stdlib.
Forbidden imports: retirement policy, scheduler and state writers.
Callers/tests: agent_aux_worktrees, test_agent_aux_poll.
Verification: idle CLI import and Git counts, retained registrations and archives.
"""
import os
import stat
import sys


def git_output(root, *args):
    import subprocess
    return subprocess.check_output(
        ['git', '--no-optional-locks', '-C', str(root), *args],
        text=True, stderr=subprocess.PIPE, timeout=10,
    ).strip()


def _directory(path):
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(mode):
        raise ValueError('not a plain directory')
    return True


def _empty_archives(state):
    archives = os.path.join(state, 'cleanup-archives')
    if _directory(archives):
        with os.scandir(archives) as entries:
            if next(entries, None) is not None:
                return False
    with os.scandir(state) as entries:
        return not any(entry.name.startswith('recovery-') for entry in entries)


def poll_listing():
    """Return '' only for a proven idle HQ tick, a Git listing to consume once, or None for normal dispatch."""
    if len(sys.argv) != 2:
        return None
    project = sys.argv[1]
    try:
        if not os.path.isabs(project) or os.path.realpath(project) != project:
            return None
        state = os.path.join(project, '.moru')
        if not _directory(state):
            return ''
        trees = _directory(os.path.join(state, 'worktrees'))
    except (OSError, ValueError):
        return None
    # Empty directories can still have locked or prunable registrations.
    # Let Git failures propagate. The regular CLI also fails before printing.
    listing = git_output(project, 'worktree', 'list', '--porcelain', '-z') if trees else None
    if listing and 'detached' in listing.split('\0'):
        return listing
    try:
        if _empty_archives(state):
            return ''
    except (OSError, ValueError):
        pass
    return listing or None
