"""Owner: exact dirty-checkout fast-forward and recovery ref.
Allowed imports: stdlib and checkout identity readers. Forbidden imports: lifecycle
writers, provider runtimes. Callers/tests: finished-worktree admission, HQ landing,
tests/test_agent_land_commit.py. Verification: synthetic linked Git repositories.
"""
from __future__ import annotations

import hashlib
import os
import re
import select
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


FULL_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


@contextmanager
def without_git_editor():
    """Recovery never edits text, so no child Git or hook inherits the caller's editor."""
    editor = os.environ.pop("GIT_EDITOR", None)
    try:
        yield
    finally:
        if editor is not None:
            os.environ["GIT_EDITOR"] = editor


def git(root, *args, index=None, data=None):
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1"}
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    result = subprocess.run(["git", *args], cwd=root, env=env, input=data, capture_output=True, timeout=60)
    if result.returncode:
        raise ValueError(f"Git {args[0]} failed: {os.fsdecode(result.stderr).strip()[:300]}")
    return result.stdout


def destination(root):
    from agent_checkout_judgment import default_integration_ref

    if any(name.startswith("GIT_") and name != "GIT_PAGER" for name in os.environ):
        raise ValueError("unset Git environment overrides before recovery")
    admin = root / ".git"
    if (not admin.is_dir() or admin.is_symlink() or
            git(root, "rev-parse", "--show-toplevel").rstrip(b"\n") != os.fsencode(root)):
        raise ValueError("expected the primary checkout")
    branch = git(root, "symbolic-ref", "HEAD").decode().strip()
    default = default_integration_ref(root)
    if not default or branch != default.replace("refs/remotes/origin/", "refs/heads/"):
        raise ValueError("expected the default integration branch")
    for marker in ("MERGE_HEAD", "MERGE_AUTOSTASH", "CHERRY_PICK_HEAD", "REVERT_HEAD",
                   "rebase-apply", "rebase-merge", "sequencer", "BISECT_START"):
        if os.path.lexists(admin / marker):
            raise ValueError("an integration operation is already in progress")
    return branch, git(root, "rev-parse", "--verify", "HEAD").decode().strip()


def tree(root, commit):
    entries = {}
    for row in git(root, "ls-tree", "-rz", commit).split(b"\0")[:-1]:
        info, path = row.split(b"\t", 1)
        mode, kind, oid = info.split()
        if kind != b"blob" or any(part in {b"", b".", b"..", b".git"} for part in path.lower().split(b"/")):
            raise ValueError("unsupported tree entry")
        entries[path] = mode, oid
    return entries


def index_tree(root, index=None):
    entries = {}
    for row in git(root, "ls-files", "--stage", "-v", "-z", index=index).split(b"\0")[:-1]:
        info, path = row.split(b"\t", 1)
        flag, mode, oid, stage = info.split()
        if flag != b"H" or stage != b"0" or path in entries:
            raise ValueError("hidden or unresolved index entries")
        entries[path] = mode, oid
    return entries


def file_entry(root, name, algo):
    path = root / os.fsdecode(name)
    for parent in path.parents:
        if parent == root:
            break
        if parent.is_symlink():
            raise ValueError("symlink in a checkout path")
    try:
        before = path.lstat()
    except FileNotFoundError:
        return None
    digest = hashlib.new(algo, b"blob %d\0" % before.st_size)
    if stat.S_ISLNK(before.st_mode):
        mode = b"120000"
        digest.update(os.fsencode(os.readlink(path)))
    elif stat.S_ISREG(before.st_mode):
        mode = b"100755" if before.st_mode & stat.S_IXUSR else b"100644"
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                raise ValueError("a checkout file was replaced during inspection")
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    else:
        raise ValueError("unsupported checkout file type")
    after = path.lstat()
    if (after.st_ino, after.st_mode, after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
            before.st_ino, before.st_mode, before.st_size, before.st_mtime_ns, before.st_ctime_ns):
        raise ValueError("a checkout file changed during inspection")
    return mode, digest.hexdigest().encode()


def verify_files(root, expected, absent, indexed, algo, index=None):
    others = set(git(root, "ls-files", "--others", "--exclude-standard", "-z", index=index).split(b"\0")[:-1])
    if others != expected.keys() - indexed.keys():
        raise ValueError("checkout file set differs from the matching commit")
    names = {}
    for path in expected:
        parts = path.split(b"/")
        for i, part in enumerate(parts):
            folder = root / os.fsdecode(b"/".join(parts[:i]))
            if folder not in names:
                if folder.is_symlink():
                    raise ValueError("symlink in a checkout path")
                names[folder] = set(os.listdir(os.fsencode(folder)))
            if part not in names[folder]:
                raise ValueError("checkout path spelling differs from the matching commit")
    if any(file_entry(root, path, algo) is not None for path in absent):
        raise ValueError("a checkout path that must be absent already exists")
    if any(file_entry(root, path, algo) != entry for path, entry in expected.items()):
        raise ValueError("checkout content or mode differs from the matching commit")


@contextmanager
def prepared_ref(root, before, tip):
    with subprocess.Popen(["git", "update-ref", "-m", "Moru verified fast-forward", "--stdin"],
                          cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        def send(commands, reply):
            process.stdin.write(commands)
            process.stdin.flush()
            if not select.select([process.stdout], [], [], 30)[0] or process.stdout.readline() != reply:
                raise ValueError("could not lock or advance the integration ref")

        try:
            send(b"start\n", b"start: ok\n")
            send(f"update HEAD {tip} {before}\nprepare\n".encode(), b"prepare: ok\n")
            yield lambda: send(b"commit\n", b"commit: ok\n")
        finally:
            if process.poll() is None:
                process.stdin.close()  # EOF aborts an uncommitted transaction.
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()


@without_git_editor()
def integrate(root: Path, tip: str) -> str:
    """Compare a checkout to the first commit before applying its successors."""
    branch, before = destination(root)
    if not FULL_SHA.fullmatch(tip):
        raise ValueError("a full reviewed commit SHA is required")
    git(root, "merge-base", "--is-ancestor", before, tip)
    chain = [row.split() for row in git(root, "rev-list", "--reverse", "--parents", f"{before}..{tip}").splitlines()]
    if not chain or chain[0][1:] != [before.encode()] or any(len(row) != 2 for row in chain):
        raise ValueError("the reviewed commits must form a linear fast-forward")
    first = chain[0][0].decode()
    base, original, final = (tree(root, sha) for sha in (before, first, tip))
    paths = base.keys() | original.keys() | final.keys()
    for path in paths:
        parent = path.rpartition(b"/")[0]
        while parent:
            if parent in paths:
                raise ValueError("a path changes between file and directory")
            parent = parent.rpartition(b"/")[0]
    algo = "sha1" if len(before) == 40 else "sha256"
    index = root / ".git/index"
    lock = index.with_suffix(".lock")
    if index.is_symlink() or not index.is_file():
        raise ValueError("expected the primary Git index")
    with lock.open("xb"):
        pass
    try:
        indexed = index_tree(root)
        if indexed == base:
            index_commit, staging = before, "unstaged"
        elif indexed == original:
            index_commit, staging = first, "staged"
        else:
            raise ValueError("staged changes or a partially staged index")
        # ls-files includes intent-to-add entries even though they are not staged.
        git(root, "diff", "--cached", "--ita-invisible-in-index", "--quiet", index_commit, "--")
        absent = (base.keys() | final.keys()) - original.keys()
        verify_files(root, original, absent, indexed, algo)
        post_merge = git(root, "rev-parse", "--path-format=absolute", "--git-path", "hooks/post-merge")
        if os.path.lexists(os.fsdecode(post_merge.removesuffix(b"\n"))):
            raise ValueError("duplicate-change recovery cannot run the repository's post-merge hook")
        recovery = f"refs/moru/integration-recovery/{staging}/{uuid4().hex}"
        with tempfile.TemporaryDirectory(dir=index.parent) as temp:
            return advance(root, tip, branch, before, first, original, final, absent, indexed, algo,
                           index, index_commit, recovery, Path(temp))
    finally:
        lock.unlink()


def same_index(index, backup):
    with index.open("rb") as current, backup.open("rb") as saved:
        for chunk in iter(lambda: saved.read(1024 * 1024), b""):
            if current.read(len(chunk)) != chunk:
                return False
        return not current.read(1)


def advance(root, tip, branch, before, first, original, final, absent, indexed, algo,
            index, index_commit, recovery, temp):
    candidate = temp / "index"
    old_index = temp / "original-index"
    shutil.copy2(index, old_index)
    git(root, "read-tree", first, index=candidate)
    git(root, "update-index", "--refresh", index=candidate)
    git(root, "read-tree", "--no-sparse-checkout", "-n", "-m", "-u", first, tip, index=candidate)
    git(root, "update-ref", recovery, first, "0" * len(tip))
    print(f"Recovery ref: {recovery} ({first}), original index tree: {index_commit}", file=sys.stderr, flush=True)
    installed = False
    with prepared_ref(root, before, tip) as commit:
        if destination(root) != (branch, before) or not same_index(index, old_index):
            raise ValueError("the target HEAD or index moved")
        verify_files(root, original, absent, indexed, algo)
        try:
            git(root, "read-tree", "--no-sparse-checkout", "-m", "-u", first, tip, index=candidate)
            verify_files(root, final, original.keys() - final.keys(), final, algo, candidate)
            if index_tree(root, candidate) != final or not same_index(index, old_index):
                raise ValueError("the integration index changed")
            os.replace(candidate, index)
            installed = True
            commit()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            if destination(root) == (branch, before):
                try:
                    if installed:
                        os.replace(old_index, index)
                    elif not same_index(index, old_index):
                        raise ValueError("the original index changed")
                    restore_known_files(root, first, original, final, algo, temp / "rollback")
                    verify_files(root, original, absent, indexed, algo)
                except (OSError, ValueError, subprocess.SubprocessError):
                    raise ValueError(f"checkout needs recovery from {recovery}; inspect it before retrying") from error
                raise ValueError(f"fast-forward refused; original checkout verified; recovery ref {recovery}") from error
            raise ValueError(f"integration outcome uncertain; inspect HEAD, index and {recovery}") from error
    if destination(root) != (branch, tip):
        raise ValueError(f"target moved after the fast-forward; inspect {recovery}")
    return recovery


def restore_known_files(root, first, original, final, algo, index):
    """Reverse only writes whose current bytes still match the planned result."""
    rows = []
    for path in original.keys() | final.keys():
        old, new = original.get(path), final.get(path)
        if old == new:
            continue
        current = file_entry(root, path, algo)
        if current == old:
            continue
        if current != new:
            raise ValueError("a checkout path changed outside the integration")
        mode, oid = new or (b"0", b"0" * len(first))
        rows.append(mode + b" " + oid + b"\t" + path + b"\0")
    if rows:
        git(root, "read-tree", first, index=index)
        git(root, "update-index", "-z", "--index-info", index=index, data=b"".join(rows))
        git(root, "update-index", "--refresh", index=index)
        observed = git(root, "write-tree", index=index).decode().strip()
        git(root, "read-tree", "--no-sparse-checkout", "-m", "-u", observed, first, index=index)


@without_git_editor()
def main():
    from agent_linked_checkout import registered_task, require_quiet

    if len(sys.argv) != 3:
        raise ValueError("usage: agent_integrate_ff.py <primary-checkout> <full-reviewed-sha>")
    root, tip = Path(sys.argv[1]), sys.argv[2]
    work = Path.cwd().resolve()
    if registered_task(root, work)[1] != tip:
        raise ValueError("the task worktree does not hold the reviewed tip")
    require_quiet(work)
    print(integrate(root, tip))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
