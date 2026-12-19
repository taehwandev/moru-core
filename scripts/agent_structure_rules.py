"""Repo-local package and import boundary checks for review hooks."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from support.native_probe_transport import NativeProbe
from agent_structure_imports import (
    import_candidates,
    imports_for_path,
    matches_any,
    matches_one,
    should_check_allowed_import,
)
from agent_structure_rule_config import load_structure_rule_configs, string_list


PathPredicate = Callable[[Path, Path], bool]
TestPredicate = Callable[[Path], bool]


def structure_rule_review(
    project: Path,
    paths: list[Path],
    path_metadata: dict[str, dict[str, Any]],
    review_source_path: PathPredicate,
    test_exempt_path: TestPredicate,
) -> dict[str, Any]:
    configs, load_failures = load_structure_rule_configs(project)
    result: dict[str, Any] = {
        "config_paths": [config["path"] for config in configs],
        "failures": list(load_failures),
        "warnings": [],
        "checked_paths": [],
    }
    if not configs:
        return result

    for config in configs:
        apply_config(project, paths, path_metadata, review_source_path, test_exempt_path, config, result)
    return result


def apply_config(
    project: Path,
    paths: list[Path],
    path_metadata: dict[str, dict[str, Any]],
    review_source_path: PathPredicate,
    test_exempt_path: TestPredicate,
    config: dict[str, Any],
    result: dict[str, Any],
) -> None:
    payload = config["payload"]
    include_tests = bool(payload.get("include_tests", False))
    candidates = [
        path
        for path in paths
        if review_source_path(project, path) and (include_tests or not test_exempt_path(path))
    ]
    result["checked_paths"].extend(str(path) for path in candidates)

    forbidden_new_paths = string_list(payload.get("forbidden_new_paths"), config["path"], "forbidden_new_paths", result)
    allowed_new_paths = string_list(payload.get("allowed_new_paths"), config["path"], "allowed_new_paths", result)
    check_new_path_rules(candidates, path_metadata, forbidden_new_paths, allowed_new_paths, config, result)

    rules = payload.get("rules", [])
    if rules is None:
        rules = []
    if not isinstance(rules, list):
        result["failures"].append(f"structure rules: {config['path']} field `rules` must be a list")
        return
    if len(rules) > 1:
        _check_import_groups(project, candidates, rules, config, result)
        return
    for index, raw_rule in enumerate(rules):
        if not isinstance(raw_rule, dict):
            result["failures"].append(
                f"structure rules: {config['path']} rule #{index + 1} must be a JSON object"
            )
            continue
        check_import_rule(project, candidates, raw_rule, config, result)


def check_new_path_rules(
    paths: list[Path],
    path_metadata: dict[str, dict[str, Any]],
    forbidden_new_paths: list[str],
    allowed_new_paths: list[str],
    config: dict[str, Any],
    result: dict[str, Any],
) -> None:
    if not forbidden_new_paths and not allowed_new_paths:
        return
    new_paths = [path.as_posix() for path in paths
                 if path_metadata.get(str(path), {}).get("status") in {"A", "R", "C"}]
    # Each path is its only candidate. External import exemptions never apply.
    rows = [(path, path, {path}) for path in new_paths]
    decisions = _import_decisions(rows, forbidden_new_paths, allowed_new_paths, [], False)
    for path_text, (blocked, denied) in zip(new_paths, decisions):
        for index in blocked:
            result["failures"].append(
                f"structure rules: {path_text} is a new source path forbidden by "
                f"{config['path']} pattern `{forbidden_new_paths[index]}`"
            )
        if denied:
            result["failures"].append(
                f"structure rules: {path_text} is a new source path but does not match "
                f"{config['path']} allowed_new_paths"
            )


def check_import_rule(
    project: Path,
    paths: list[Path],
    rule: dict[str, Any],
    config: dict[str, Any],
    result: dict[str, Any],
) -> None:
    name, policy = _import_policy(rule, config, result)
    if not policy["forbidden"] and not policy["allowed"]:
        return
    rows = _import_rows(project, paths, [policy])
    decisions = _import_decisions(rows, policy["forbidden"], policy["allowed"], policy["prefixes"], policy["external"])
    _record_imports(rows, decisions, name, policy["forbidden"], config, result)


def _import_policy(rule, config, result):
    name = str(rule.get("name") or "unnamed")
    path_patterns = string_list(rule.get("paths", ["**"]), config["path"], f"rules.{name}.paths", result)
    forbidden_imports = string_list(
        rule.get("forbidden_imports"),
        config["path"],
        f"rules.{name}.forbidden_imports",
        result,
    )
    allowed_imports = string_list(
        rule.get("allowed_imports"),
        config["path"],
        f"rules.{name}.allowed_imports",
        result,
    )
    project_prefixes = string_list(
        rule.get("project_import_prefixes"),
        config["path"],
        f"rules.{name}.project_import_prefixes",
        result,
    )
    allow_external = bool(rule.get("allow_external_imports", True))
    return name, {"paths": path_patterns, "forbidden": forbidden_imports, "allowed": allowed_imports,
                  "prefixes": project_prefixes, "external": allow_external}


def _import_rows(project, paths, policies):
    cache = {}
    rows = []
    for path in paths:
        text = path.as_posix()
        if any(matches_any(text, policy["paths"]) for policy in policies):
            if path not in cache:
                cache[path] = [(text, spec, import_candidates(spec, path)) for spec in imports_for_path(project / path)]
            rows.extend(cache[path])
    return rows


def _record_imports(rows, decisions, name, forbidden_imports, config, result):
    for (path_text, spec, candidates), (blocked, denied) in zip(rows, decisions):
        for index in blocked:
            result["failures"].append(
                f"structure rules: {path_text} imports `{spec}`, forbidden by "
                f"{config['path']} rule `{name}` pattern `{forbidden_imports[index]}`"
            )
        if denied:
            result["failures"].append(
                f"structure rules: {path_text} imports `{spec}`, which is not allowed by "
                f"{config['path']} rule `{name}` allowed_imports"
            )


def _check_import_groups(project, paths, rules, config, result):
    groups = []
    for index, rule in enumerate(rules, 1):
        errors = {"failures": []}
        if isinstance(rule, dict):
            name, policy = _import_policy(rule, config, errors)
        else:
            errors["failures"].append(f"structure rules: {config['path']} rule #{index} must be a JSON object")
            name, policy = "", None
        groups.append((errors["failures"], name, policy))
    policies = [p for _, _, p in groups if p and (p["forbidden"] or p["allowed"])]
    rows = _import_rows(project, paths, policies)
    results = iter(_group_results(rows, policies))
    for errors, name, policy in groups:
        result["failures"].extend(errors)
        if not policy or not (policy["forbidden"] or policy["allowed"]):
            continue
        indices = [i for i, row in enumerate(rows) if matches_any(row[0], policy["paths"])]
        selected = [rows[i] for i in indices]
        decisions = _bound_group(next(results), rows, indices, policy)
        if decisions is None:
            decisions = _local_decisions(selected, policy["forbidden"], policy["allowed"],
                                         policy["prefixes"], policy["external"])
        _record_imports(selected, decisions, name, policy["forbidden"], config, result)


def _group_results(rows, policies):
    if rows and len(policies) <= 128 and len(rows) * len(policies) <= 16384 and NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "review-structure-path-batch", {
            "import_rules": policies,
            "import_rows": [{"path": path, "spec": spec, "candidates": sorted(values)} for path, spec, values in rows],
        })
        groups = reply.get("import_groups") if type(reply) is dict else None
        if type(groups) is list and len(groups) == len(policies):
            return groups
    return [None] * len(policies)


def _bound_group(group, rows, indices, rule):
    if type(group) is not list or len(group) != len(indices):
        return None
    decisions = []
    for item, index in zip(group, indices):
        _, spec, values = rows[index]
        if (type(item) is not dict or type(item.get("index")) is not int or item["index"] != index
                or type(item.get("denied")) is not bool or type(item.get("blocked")) is not list
                or any(type(i) is not int for i in item["blocked"])
                or not _bound_rule_matches({"spec": spec, "candidates": values}, item, rule)):
            return None
        decisions.append((item["blocked"], item["denied"]))
    return decisions


def _bound_rule_matches(row, item, rule):
    """Check duplicate bans and allowlist decisions against the submitted candidates."""
    values = row["candidates"]
    prefixes = set()
    for candidate in values:
        value = candidate.strip("/")
        prefixes.add(value)
        prefixes.update(value[:i] for i, char in enumerate(value) if char == "/")

    def hit(pattern):
        if any(token in pattern for token in "*?["):
            return any(matches_any(value, [pattern]) for value in values)
        return pattern.strip("/") in prefixes

    if item["blocked"] != [i for i, pattern in enumerate(rule["forbidden"]) if hit(pattern)]:
        return False
    local = not rule["external"] or row["spec"].startswith(".") or any(map(hit, rule["prefixes"]))
    return item["denied"] == (bool(rule["allowed"]) and local and not any(map(hit, rule["allowed"])))


def _import_decisions(rows, forbidden, allowed, prefixes, external):
    if rows and NativeProbe.available():
        rule = {
            "forbidden": forbidden, "allowed": allowed, "prefixes": prefixes, "external": external,
            "rows": [{"spec": spec, "candidates": sorted(values)} for _, spec, values in rows],
        }
        reply = NativeProbe.request("--completion-probe", "review-structure-path-batch", {"import_rule": rule})
        results = reply.get("import_results") if isinstance(reply, dict) else None
        if isinstance(results, list) and len(results) == len(rows) and all(
            isinstance(item, dict) and item.get("spec") == row["spec"]
            and item.get("candidates") == row["candidates"] and type(item.get("denied")) is bool
            and isinstance(ids := item.get("blocked"), list)
            and all(type(i) is int and 0 <= i < len(forbidden) for i in ids)
            and _bound_rule_matches(row, item, rule)
            for row, item in zip(rule["rows"], results)
        ):
            return [(item["blocked"], item["denied"]) for item in results]
    return _local_decisions(rows, forbidden, allowed, prefixes, external)


def _local_decisions(rows, forbidden, allowed, prefixes, external):
    return [
        ([i for i, pattern in enumerate(forbidden) if any(matches_one(c, pattern) for c in values)],
         bool(allowed) and should_check_allowed_import(spec, values, prefixes, external)
         and not any(matches_any(c, allowed) for c in values))
        for _, spec, values in rows
    ]
