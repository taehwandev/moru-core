"""Boundary-note requirements for changed runtime package structure."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent_review_purpose import ROLE_PATTERNS, role_for_name
from support.native_probe_transport import NativeProbe
from support.path_inventory import regular_files


CommandRunner = Callable[[list[str], Path], dict[str, Any]]
PathPredicate = Callable[[Path, Path], bool]
TestPredicate = Callable[[Path], bool]

BOUNDARY_NOTE_FIELDS = (
    ("owner", ("owner",)),
    ("allowed imports", ("allowed imports", "allowed import", "allowed_imports")),
    ("forbidden imports", ("forbidden imports", "forbidden import", "forbidden_imports")),
    ("callers", ("callers", "caller", "tests", "consumers")),
    ("verification", ("verification", "verify", "check", "command")),
)


def _native_boundary_policy(payload: dict[str, Any]) -> dict[str, Any] | None:
    if not NativeProbe.available():
        return None
    return NativeProbe.request("--completion-probe", "review-boundary-policy", payload)


def boundary_note_requirements(
    project: Path,
    paths: list[Path],
    path_metadata: dict[str, dict[str, Any]],
    run_command: CommandRunner,
    review_source_path: PathPredicate,
    test_exempt_path: TestPredicate,
) -> list[dict[str, str]]:
    added_all = [
        path for path in paths
        if added_runtime_source(project, path, path_metadata, review_source_path, test_exempt_path)
    ]
    if not added_all:
        return []
    grouped: list[tuple[Path, list[Path]]] | None = None
    if len(added_all) <= 2048:
        reply = _native_boundary_policy({
            "mode": "group-added",
            "added_paths": [[str(path.parent), str(path)] for path in added_all],
        })
        if (
            type(reply) is dict
            and set(reply) == {"groups"}
            and type(reply["groups"]) is list
            and all(
                type(g) is dict and set(g) == {"parent", "added"}
                and type(g["parent"]) is str and type(g["added"]) is list
                and all(type(item) is str for item in g["added"])
                for g in reply["groups"]
            )
        ):
            grouped = [(Path(g["parent"]), [Path(item) for item in g["added"]]) for g in reply["groups"]]
    if grouped is None:
        grouped = [
            (parent, [path for path in added_all if path.parent == parent])
            for parent in sorted({path.parent for path in added_all})
        ]
    requirements: list[dict[str, str]] = []
    groups = _package_reasons(project, grouped, run_command)
    for (parent, added), reasons in zip(grouped, groups):
        if reasons:
            requirements.append({"package": str(parent), "reason": "; ".join(reasons), "added": ", ".join(str(path) for path in added)})
    return requirements


def missing_boundary_note_fields(evidence: str) -> list[str]:
    valid_labels = {label for label, _aliases in BOUNDARY_NOTE_FIELDS}
    if len(evidence) <= 64 * 1024:
        reply = _native_boundary_policy({"mode": "missing-fields", "evidence": evidence})
        if (
            type(reply) is dict
            and set(reply) == {"missing"}
            and type(reply["missing"]) is list
            and all(type(item) is str and item in valid_labels for item in reply["missing"])
        ):
            return reply["missing"]
    normalized = " ".join(evidence.lower().replace("_", " ").replace("-", " ").split())
    return [label for label, aliases in BOUNDARY_NOTE_FIELDS if not any(alias in normalized for alias in aliases)]


def format_boundary_note_requirements(requirements: list[dict[str, str]]) -> str:
    if len(requirements) <= 2048:
        reply = _native_boundary_policy({"mode": "format-requirements", "requirements": requirements})
        if type(reply) is dict and set(reply) == {"formatted"} and type(reply["formatted"]) is str:
            return reply["formatted"]
    visible = [f"{item['package']} ({item['reason']})" for item in requirements[:5]]
    return "; ".join(visible) + ("" if len(requirements) <= 5 else f"; ... (+{len(requirements) - 5} more)")


BOUNDARY_NOTE_TEMPLATE = (
    "owner: <owning module>; allowed imports: <modules>; forbidden imports: <modules>; "
    "callers/tests: <callers and tests>; verification: <check run>"
)


def structure_evidence_template(structure: dict[str, Any]) -> str:
    """Return a copyable --structure-review-evidence value naming each warned file.

    Message only: the evidence checks are unchanged. The boundary labels appear
    only when an added runtime file entered a multi-role package, because only
    that case requires them.
    """

    warnings = [str(item) for item in structure.get("warnings") or []]
    checked_paths = [str(path) for path in structure.get("checked_paths") or []]
    has_boundary = bool(structure.get("boundary_note_requirements"))
    if len(checked_paths) <= 2048 and len(warnings) <= 2048:
        reply = _native_boundary_policy({
            "mode": "evidence-template",
            "checked_paths": checked_paths,
            "warnings": warnings,
            "has_boundary_requirements": has_boundary,
        })
        if (
            type(reply) is dict
            and set(reply) == {"template"}
            and type(reply["template"]) is str
            and reply["template"].startswith('fill-in template: --structure-review-evidence "')
        ):
            return reply["template"]
    named = [
        path
        for path in checked_paths
        if any(path in warning for warning in warnings)
    ] or ["<file>"]
    parts = [
        f"{path}: expands public owner surface? <yes/no>; why the code stays here: <reason>"
        for path in named
    ]
    if has_boundary:
        parts.append(BOUNDARY_NOTE_TEMPLATE)
    return 'fill-in template: --structure-review-evidence "' + " | ".join(parts) + '"'


def added_runtime_source(
    project: Path,
    path: Path,
    path_metadata: dict[str, dict[str, Any]],
    review_source_path: PathPredicate,
    test_exempt_path: TestPredicate,
) -> bool:
    metadata = path_metadata.get(str(path), {})
    return (
        metadata.get("status") == "A"
        and review_source_path(project, path)
        and not test_exempt_path(path)
    )


def boundary_reasons(
    project: Path,
    parent: Path,
    added: list[Path],
    run_command: CommandRunner,
) -> list[str]:
    missing_in_head = package_missing_in_head(project, parent, run_command)
    added_names = [path.stem for path in added]
    sibling_names = [path.stem for path in regular_files(project / parent)]
    native = NativeProbe.request("--completion-probe", "structure-boundary-reasons", {
        "missing_in_head": missing_in_head, "added": added_names,
        "siblings": sibling_names, "rules": ROLE_PATTERNS,
    })
    if native is not None and set(native) == {"reasons"}:
        reasons = native["reasons"]
        if (isinstance(reasons, list) and len(reasons) <= 3
                and all(isinstance(reason, str) for reason in reasons)):
            return reasons

    return _local_reasons(missing_in_head, added_names, sibling_names)


def _package_reasons(project, grouped, run_command):
    if len(grouped) < 2:
        return [boundary_reasons(project, parent, added, run_command) for parent, added in grouped]
    head = run_command(["git", "rev-parse", "--verify", "HEAD"], project)
    packages = []
    for parent, added in grouped:
        missing = head["returncode"] != 0 or run_command(
            ["git", "cat-file", "-e", f"HEAD:{parent.as_posix()}"], project
        )["returncode"] != 0
        packages.append({
            "missing_in_head": missing, "added": [path.stem for path in added],
            "siblings": [path.stem for path in regular_files(project / parent)],
        })
    if len(packages) <= 2048:
        reply = NativeProbe.request("--completion-probe", "structure-boundary-reasons", {
            "packages": packages, "rules": ROLE_PATTERNS,
        })
        if type(reply) is dict and set(reply) == {"packages"}:
            rows = reply["packages"]
            if (type(rows) is list and len(rows) == len(packages)
                    and all(_bound_package(index, package, row)
                            for index, (package, row) in enumerate(zip(packages, rows)))):
                return [row["reasons"] for row in rows]
    return [_local_reasons(item["missing_in_head"], item["added"], item["siblings"]) for item in packages]


def _bound_package(index, package, row):
    if (type(row) is not dict or set(row) != {"index", "required", "reasons"}
            or type(row["index"]) is not int or row["index"] != index):
        return False
    reasons = row["reasons"]
    if (type(reasons) is not list or len(reasons) > 3 or row["required"] is not bool(reasons)
            or not all(type(item) is str and item for item in reasons)
            or ("new runtime package/folder" in reasons) != package["missing_in_head"]):
        return False
    if not reasons:
        # Do not let an empty reply suppress a required ownership note.
        return not _local_reasons(False, package["added"], package["siblings"])
    return True


def _local_reasons(missing_in_head, added_names, sibling_names):
    reasons: list[str] = []
    if missing_in_head:
        reasons.append("new runtime package/folder")

    added_roles = sorted({role for role in map(role_for_name, added_names) if role})
    if len(added_roles) > 1:
        reasons.append(f"new files introduce multiple roles: {', '.join(added_roles)}")

    sibling_roles = sorted({role for role in map(role_for_name, sibling_names) if role})
    if len(sibling_roles) > 1:
        reasons.append(f"package now contains multiple roles: {', '.join(sibling_roles)}")
    return reasons


def package_missing_in_head(project: Path, parent: Path, run_command: CommandRunner) -> bool:
    head = run_command(["git", "rev-parse", "--verify", "HEAD"], project)
    if head["returncode"] != 0:
        return True
    result = run_command(["git", "cat-file", "-e", f"HEAD:{parent.as_posix()}"], project)
    return result["returncode"] != 0
