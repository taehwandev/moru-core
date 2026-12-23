"""Validate leader evidence before inbox closeout. HQ owns image copying and status."""

import json
import sys
from pathlib import Path


def _fields(row, location, required, optional=(), nullable=()):
    if not isinstance(row, dict):
        raise ValueError(f"{location} must be an object")
    for key in required:
        if key not in row:
            raise ValueError(f"{location}.{key} is required")
    if extra := row.keys() - set(required) - set(optional):
        raise ValueError(f"{location} has unexpected field {min(extra)!r}")
    for key, value in row.items():
        if key in nullable and value is None:
            continue
        if not isinstance(value, str) or len(value) > 300:
            raise ValueError(f"{location}.{key} must be a string of at most 300 characters")
        value.encode("utf-8")


def _image(project, workdirs, raw, location):
    path = project / raw
    if ".." in path.parts or "\x00" in raw:
        raise ValueError(f"{location} cannot contain .. components or NUL")
    if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise ValueError(f"{location} must end in .png, .jpg, .jpeg or .webp")
    local = project / ".moru"
    # Other requests' checkouts also live under .moru.
    local_file = local in path.parents and path.relative_to(local).parts[0].casefold() != "worktrees"
    if not local_file and not workdirs.intersection(path.parents):
        raise ValueError(f"{location} must be under project .moru or this request's worktree")
    if any(part.is_symlink() for part in (*reversed(path.parents), path)):
        raise ValueError(f"{location} cannot use symbolic links")
    if not path.is_file():
        raise ValueError(f"{location} must be an existing regular file")
    if path.stat().st_nlink != 1:
        raise ValueError(f"{location} cannot use hard links")


def read_proof(source: str, project: Path, workdirs: set[Path]) -> dict:
    try:
        text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
        proof = json.loads(text)
    except (OSError, ValueError, RecursionError) as error:
        raise ValueError(f"--proof-file: expected readable UTF-8 JSON ({error})") from error
    if not isinstance(proof, dict) or type(proof.get("version")) is not int or proof["version"] != 1:
        raise ValueError("proof.version must be integer 1")
    if "status" in proof:
        del proof["status"]
        print("proof.status ignored (computed by HQ)", file=sys.stderr)
    for key, limit in (("pairs", 6), ("checks", 12)):
        if not isinstance(proof.get(key), list) or len(proof[key]) > limit:
            raise ValueError(f"proof.{key} must be an array with at most {limit} entries")
    _fields({k: v for k, v in proof.items() if k not in ("version", "pairs", "checks")},
            "proof", (), ("recommendation",))
    for index, pair in enumerate(proof["pairs"]):
        location = f"proof.pairs[{index}]"
        _fields(pair, location, ("label", "before", "after"), nullable=("before",))
        for key in ("before", "after"):
            if pair[key] is not None:
                _image(project, workdirs, pair[key], f"{location}.{key}")
    for index, check in enumerate(proof["checks"]):
        location = f"proof.checks[{index}]"
        _fields(check, location, ("name", "result"), ("detail",))
        if check["result"] not in ("passed", "failed", "skipped"):
            raise ValueError(f"{location}.result must be passed, failed or skipped")
    return proof
