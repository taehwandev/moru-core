"""Owner: checkout descriptor inspection; allowed imports: stdlib, agent_run_owner;
forbidden imports: mutation; callers/tests: cleanup guards, test_agent_checkout_usage;
verification: unittest and live lsof.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

from agent_run_owner import _process_start_token


GIT_OPERATIONS = ("index.lock", "MERGE_HEAD", "REBASE_HEAD", "rebase-merge", "rebase-apply",
                  "CHERRY_PICK_HEAD", "REVERT_HEAD", "sequencer")


def _watchers(output, probe):
    """Every selected file must be a numeric read-only directory descriptor."""
    lines = iter(output.removesuffix(b"\n").split(b"\n"))
    pid = None
    records = {}
    for line in lines:
        if re.fullmatch(rb"p[0-9]+", line):
            pid = int(line[1:])
            line = next(lines, b"")
        if pid is None or not re.fullmatch(rb"f[0-9]+", line):
            raise ValueError("active or unknown descriptor")
        if next(lines, None) != b"ar" or next(lines, None) != b"tDIR":
            raise ValueError("active or unknown file")
        name = next(lines, b"")
        key = (pid, int(line[1:]))
        if key in records or not name.startswith(b"n/"):
            raise ValueError("ambiguous descriptor")
        records[key] = name
    if probe not in records or not output.endswith(b"\n"):
        raise ValueError("missing inspection descriptor")
    del records[probe]
    return records


def _sample(paths, probe):
    options = [arg for path in paths for arg in ("+D", path)]
    result = subprocess.run(["lsof", "-nP", "-Fpfatn", *options, *paths],
                            capture_output=True, timeout=20)
    # Darwin can report unmatched search terms despite listing our probe.
    if result.stderr or result.returncode not in ((0, 1) if sys.platform == "darwin" else (0,)):
        raise ValueError("incomplete lsof inspection")
    return _watchers(result.stdout, probe)


def _owners(records):
    owners = {pid: _process_start_token(pid) for pid in {pid for pid, _ in records}}
    if not all(owners.values()):
        raise ValueError("unknown process identity")
    return owners


def checkout_busy(target):
    """Fail closed, including when a watcher changes during inspection."""
    try:
        paths = [Path(target)]
        if (paths[0] / ".git").is_file():
            result = subprocess.run(["git", "-C", target, "rev-parse", "--absolute-git-dir"],
                                    check=True, capture_output=True, timeout=5,
                                    env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
            directory = Path(os.fsdecode(result.stdout.rstrip(b"\n")))
            if result.stderr or not directory.is_absolute():
                return True
            if any(os.path.lexists(directory / name) for name in GIT_OPERATIONS):
                return True
            paths.append(directory)
        before = [path.lstat() for path in paths]
        if any(path.is_symlink() or not path.is_dir() for path in paths):
            return True
        fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            probe = (os.getpid(), fd)
            records = _sample(paths, probe)
            if records:
                owners = _owners(records)
                if records != _sample(paths, probe) or owners != _owners(records):
                    return True
            for path, info in zip(paths, before):
                current = path.lstat()
                if not os.path.samestat(info, current) or info.st_ctime_ns != current.st_ctime_ns:
                    return True
            return False
        finally:
            os.close(fd)
    except (OSError, ValueError, subprocess.SubprocessError):
        return True
