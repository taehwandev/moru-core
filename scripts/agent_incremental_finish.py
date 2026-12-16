"""Tree-hash incremental finish verification for scoped publication reuse.

Owner: per-path SHA-256 attestation verification so unrelated dirty files outside the reviewed
scope do not invalidate a finished publication, while any 1-byte change inside the reviewed scope
strictly fails verification.
Allowed imports: Python standard library and `support.native_probe_transport.NativeProbe`.
Forbidden imports: network, provider SDKs, git write operations.
Callers/tests: publication/finish checks, `tests/test_agent_incremental_finish.py`.
Verification: `python3 -m unittest tests.test_agent_incremental_finish`.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from support.native_probe_transport import NativeProbe

DELETED_SENTINEL = "<deleted>"


@dataclass(frozen=True)
class IncrementalScopeVerdict:
    valid: bool
    changed_paths: tuple[str, ...]
    out_of_scope_dirty: tuple[str, ...]

    @property
    def reason(self) -> str:
        if self.valid:
            if self.out_of_scope_dirty:
                return (
                    f"reviewed scope tree-hash unchanged "
                    f"({len(self.out_of_scope_dirty)} unrelated dirty path(s) outside scope)"
                )
            return "reviewed scope tree-hash unchanged"
        return f"reviewed scope modified after finish: {', '.join(self.changed_paths[:6])}"


def _file_sha256(path: Path) -> str:
    if not path.exists() or path.is_dir():
        return DELETED_SENTINEL
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def compute_scoped_tree_hashes(project: Path, paths: list[str]) -> dict[str, str]:
    """Compute deterministic SHA-256 hashes for every path in a reviewed publication scope."""
    root = project.resolve()
    if NativeProbe.available():
        result = NativeProbe.request(
            "--completion-probe",
            "incremental-scope-hashes",
            {"project": str(root), "paths": [str(p) for p in paths]},
        )
        hashes_obj = result.get("hashes") if isinstance(result, dict) and set(result) == {"hashes"} else None
        if isinstance(hashes_obj, dict) and all(
            type(k) is str and type(v) is str for k, v in hashes_obj.items()
        ):
            return dict(hashes_obj)
    hashes: dict[str, str] = {}
    for raw in sorted(dict.fromkeys(str(p).strip() for p in paths if str(p).strip())):
        target = (root / raw).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            continue
        hashes[raw] = _file_sha256(target)
    return hashes


def verify_incremental_scope(
    project: Path,
    attested_hashes: dict[str, str],
    current_dirty_paths: list[str] | None = None,
) -> IncrementalScopeVerdict:
    """Verify whether all attested paths retain their exact reviewed byte hashes.

    - Returns `valid=True` when every attested path's SHA-256 matches, even if unrelated paths
      outside `attested_hashes` (e.g. scratch, lockfile, or another session's file) are dirty.
    - Negative control: returns `valid=False` if ANY attested path changed by 1 byte or was deleted.
    """
    if not attested_hashes:
        return IncrementalScopeVerdict(valid=False, changed_paths=("<empty-scope>",), out_of_scope_dirty=())

    if NativeProbe.available() and all(
        type(k) is str and type(v) is str for k, v in attested_hashes.items()
    ):
        result = NativeProbe.request(
            "--completion-probe",
            "incremental-scope-verify",
            {
                "project": str(project.resolve()),
                "attested_hashes": dict(attested_hashes),
                "current_dirty_paths": (
                    [str(p) for p in current_dirty_paths] if current_dirty_paths is not None else None
                ),
            },
        )
        if (
            isinstance(result, dict)
            and set(result) == {"valid", "changed_paths", "out_of_scope_dirty"}
            and type(result["valid"]) is bool
            and type(result["changed_paths"]) is list
            and all(type(item) is str for item in result["changed_paths"])
            and type(result["out_of_scope_dirty"]) is list
            and all(type(item) is str for item in result["out_of_scope_dirty"])
            and result["valid"] == (len(result["changed_paths"]) == 0)
        ):
            return IncrementalScopeVerdict(
                valid=result["valid"],
                changed_paths=tuple(result["changed_paths"]),
                out_of_scope_dirty=tuple(result["out_of_scope_dirty"]),
            )

    current = compute_scoped_tree_hashes(project, list(attested_hashes.keys()))
    changed = tuple(
        rel for rel, expected in sorted(attested_hashes.items()) if current.get(rel) != expected
    )
    attested_set = set(attested_hashes.keys())
    out_of_scope = tuple(
        sorted(dict.fromkeys(str(p).strip() for p in (current_dirty_paths or []) if str(p).strip() and str(p).strip() not in attested_set))
    )
    return IncrementalScopeVerdict(
        valid=len(changed) == 0,
        changed_paths=changed,
        out_of_scope_dirty=out_of_scope,
    )
