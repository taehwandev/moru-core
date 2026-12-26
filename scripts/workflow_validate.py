"""Validation checks for workflow documents and route manifests."""

from __future__ import annotations

import json
import re
from itertools import islice
import sys
from pathlib import Path

from agent_finish_gate_policy import VALIDATED_GATES
from support.native_probe_transport import NativeProbe
from support.project_tree import iter_project_files
from workflow_catalog import (
    COMMANDS, CONCERN_REFERENCE_DOCS, CONCERNS, CORE_DOCS, PLATFORM_CONCERNS, PLATFORMS,
)
from workflow_common import (
    QUESTION_ROUTE_COMMANDS,
    REQUEST_INTAKE_EXEMPT_COMMANDS,
    REPAIR_CYCLE_LIMIT,
    REPAIR_POLICY,
    REPAIR_STOP_CONDITION,
    RESUME_SCOPE,
    ROOT,
    SCOPE_CHANGE_LIFECYCLE_COMMANDS,
)
from workflow_doc_graph_refs import _valid_graph_tokens, frontmatter_relation_raw_refs
from workflow_doc_node_rules import graph_literals_match, is_node_doc, node_graph_failures
from workflow_doc_resolution import doc_size
from workflow_doc_surfaces import _validation_rules, load_doc_surface_rules, surface_rule_doc_refs
from workflow_gate_policy import (
    SKILL_DRAFT_HOOK,
    SKILL_CURATE_HOOK,
    SKILL_FEEDBACK_HOOK,
    SKILL_MAINTENANCE_HOOK,
    SKILL_REVIEW_HOOK,
    RETROSPECTIVE_CHECK_COMMANDS,
    RETROSPECTIVE_CHECK_GATE,
    automatic_gates,
)
from workflow_parallel_validate import probe_route_policies, validate_parallel_execution_plan
from workflow_route import REVIEW_HOOK_REQUIRED_COMMANDS, resolve_docs, route_gates
from workflow_spill import validate_spill_label_contracts


MARKDOWN_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
_UNICODE_GATE_SUFFIX = re.compile(r"--gate[^\x00-\x7f\s]")
REMOVED_GATE_OPTION_RE = re.compile(r"--gate(?![-\w])")
FRONTMATTER_REQUIRED_KEYS = ("keyflow_id:", "status:", "type:")
STRICT_CARD_MARKER = "moru_card_contract: strict"
STRICT_CARD_REQUIRED_HEADINGS = (
    "## Use When",
    "## Decision Rule",
    "## Common Rationalizations",
    "## Red Flags",
    "## Do Not",
    "## Stop If",
    "## Verification",
)
MARKDOWN_VALIDATE_IGNORED_DIRS = {
    # `local/` holds the user's personal skills, not runtime-owned documents.
    # The frontmatter contract (keyflow_id/status/type) describes runtime
    # bundles; personal skills are also loaded by Claude and Codex directly, so
    # forcing runtime metadata on them would make this validator the owner of
    # files RUNTIME-OWNERSHIP.md explicitly excludes from reference import.
    "local",
    # Agent task checkouts are separate repositories, not canonical guidance.
    ".claude/worktrees",
    ".moru",
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".venv",
    "__pycache__",
    "build",
    "coverage",
    "dist",
    "node_modules",
    "venv",
}
MULTI_AGENT_VALIDATED_GATES = {
    "roles",
    "write scopes",
    "agent briefs",
    "integration review",
}
PROFILE_VALIDATED_GATES = {
    "docs-review": {"review readiness"},
    "product": {"platform selection"},
}


def removed_cli_option_failures(relative: Path, text: str) -> list[str]:
    if "--gate" not in text:
        return []
    line_numbers = None
    if not NativeProbe.suppressed() and len(text) <= 65536 and not _UNICODE_GATE_SUFFIX.search(text):
        reply = NativeProbe.request(
            "--workflow-query-probe", "removed-doc-cli-option", {"text": text}
        )
        if type(reply) is dict and set(reply) == {"lines"}:
            lines = reply["lines"]
            if _valid_removed_lines(text, lines):
                line_numbers = lines
    if line_numbers is None:
        line_numbers = [
            n for n, line in enumerate(text.splitlines(), start=1)
            if REMOVED_GATE_OPTION_RE.search(line)
        ]
    return _removed_option_messages(relative, line_numbers)


def _valid_removed_lines(text, lines):
    if not isinstance(lines, list):
        return False
    if "--gate" not in text:
        return not lines
    if any(type(line) is not int for line in lines):
        return False
    # In-range indices alone can hide an occurrence or flag a valid --gate-batch.
    return lines == [
        n for n, line in enumerate(text.splitlines(), start=1)
        if "--gate" in line and REMOVED_GATE_OPTION_RE.search(line)
    ]


def _removed_option_messages(relative, line_numbers):
    return [
        f"{relative}:{line_number}: removed CLI option --gate; use gate or gate-batch"
        for line_number in line_numbers
    ]


def validate_route_contracts() -> list[str]:
    failures: list[str] = []
    failures.extend(validate_spill_label_contracts(set(COMMANDS)))

    routes = {command: resolve_docs(command, None, [], request_classified=True) for command in COMMANDS}
    expected = {command: _expected_route_contract(command) for command in routes}
    docs, reading = _route_reading(routes)
    checked, budget = ({}, None) if NativeProbe.suppressed() else _probe_route_contracts(routes, expected, reading)
    lifecycle = {
        "repair_cycle_limit": REPAIR_CYCLE_LIMIT, "repair_policy": REPAIR_POLICY,
        "resume_scope": RESUME_SCOPE, "stop_condition": REPAIR_STOP_CONDITION,
    }
    rows = [{
        "command": command, "plan": route.get("parallel_execution"), "gates": route["gates"],
        "automatic": automatic_gates(command), "review_required": expected[command][2],
        "profile": sorted(PROFILE_VALIDATED_GATES.get(command, set())),
        "required_validators": sorted(MULTI_AGENT_VALIDATED_GATES) if command == "multi-agent" else [],
        **{key: route[key] for key in lifecycle},
    } for command, route in routes.items()]
    policies = {} if NativeProbe.suppressed() else probe_route_policies(rows, lifecycle, VALIDATED_GATES)
    for row in rows:
        command = row["command"]
        route = routes[command]
        if route.get("missing"):
            failures.append(f"{command}: route has missing docs: {', '.join(route['missing'])}")

        policy = policies.get(command) or _route_policy_fallback(row, lifecycle)
        failures.extend(f"{command}: {message}" for message in policy["lifecycle"])

        expected_gates, expected_hook_names, expected_review_required = expected[command]
        native = checked.get(command)
        gates_match = native["gates_match"] if native is not None else route["gates"] == expected_gates
        if not gates_match:
            failures.append(f"{command}: route gates do not match profile gates")
        failures.extend(f"{command}: {message}" for message in policy["automatic"])

        hooks = route.get("hooks")
        if not isinstance(hooks, list):
            failures.append(f"{command}: route hooks must be a list")
            hooks = []
        hook_required = {}
        if native is not None:
            hooks_match, start_required, finish_required, review_matches = native["hooks"]
        else:
            hook_names = [hook.get("hook") for hook in hooks if isinstance(hook, dict)]
            hook_required = {
                hook.get("hook"): hook.get("required") for hook in hooks if isinstance(hook, dict)
            }
            hooks_match, start_required, finish_required, review_matches = (
                hook_names == expected_hook_names,
                hook_required.get("start") is True,
                hook_required.get("finish") is True,
                hook_required.get("review") is expected_review_required,
            )
        if not hooks_match:
            failures.append(f"{command}: route hooks must be {', '.join(expected_hook_names)}")
        if not start_required:
            failures.append(f"{command}: start hook must be required")
        if not finish_required:
            failures.append(f"{command}: finish hook must be required")
        if command in RETROSPECTIVE_CHECK_COMMANDS:
            invalid = native["retrospective"] if native is not None else None
            threshold = native.get("threshold") if native is not None else None
            failures.extend(_retrospective_policy_failures(command, route, hook_required, invalid, threshold))
        if not review_matches:
            failures.append(
                f"{command}: review hook required state must be {expected_review_required}"
            )
        failures.extend(f"{command}: {message}" for message in policy["required"])

        ledger = route["gate_ledger"]
        sparse = native["ledger"] if native is not None and isinstance(native["ledger"], dict) else None
        if (sparse["length_mismatch"] if sparse else len(ledger) != len(route["gates"])):
            failures.append(f"{command}: gate_ledger length does not match gates")
            continue

        if sparse:
            issues = sparse["issues"]
        elif native is not None:
            issues = enumerate(native["ledger"])
        else:
            issues = ((i, (item["gate"] != gate)
                       | ((item["status"] != "not_started") << 1)
                       | ((item["signal"] != "") << 2)
                       | ((item["evidence"] != "") << 3))
                      for i, (gate, item) in enumerate(zip(route["gates"], ledger)))
        for i, mismatch in issues:
            gate, item = route["gates"][i], ledger[i]
            if mismatch & 1:
                failures.append(f"{command}: ledger gate `{item['gate']}` does not match `{gate}`")
            if mismatch & 2:
                failures.append(f"{command}: initial ledger status for `{gate}` must be not_started")
            if mismatch & 4:
                failures.append(f"{command}: initial ledger signal for `{gate}` must be empty")
            if mismatch & 8:
                failures.append(f"{command}: initial ledger evidence for `{gate}` must be empty")

    return failures + _route_budget_failures(docs, reading, budget)


def _valid_ledger_report(report, gates, entries):
    if type(report) is list:
        return len(report) == min(gates, entries) and all(type(mask) is int and 0 <= mask <= 15 for mask in report)
    if (type(report) is not dict or set(report) != {"length_mismatch", "issues"}
            or report["length_mismatch"] is not (gates != entries)
            or type(report["issues"]) is not list or (gates != entries and report["issues"])):
        return False
    previous = -1
    for issue in report["issues"]:
        if (type(issue) is not list or len(issue) != 2 or type(issue[0]) is not int
                or not previous < issue[0] < gates or type(issue[1]) is not int or not 1 <= issue[1] <= 15):
            return False
        previous = issue[0]
    return True


def _route_policy_fallback(row, expected):
    lifecycle = [f"{key} must be {value}" for key, value in expected.items() if row[key] != value]
    lifecycle.extend(validate_parallel_execution_plan(row["plan"], row["gates"]))
    automatic, required = [], []
    for gate in row["automatic"]:
        if gate not in row["gates"]:
            automatic.append(f"automatic gate `{gate}` is missing")
        if gate not in VALIDATED_GATES:
            automatic.append(f"automatic gate `{gate}` has no finish evidence validator")
    if row["review_required"] and "review hook" not in row["gates"]:
        required.append("required review hook is missing from route gates")
    missing = [gate for gate in row["required_validators"] if gate not in VALIDATED_GATES]
    if missing:
        required.append(f"missing finish evidence validators for {', '.join(missing)}")
    for gate in row["profile"]:
        if gate not in row["gates"]:
            required.append(f"validated profile gate `{gate}` is not in route gates")
        if gate not in VALIDATED_GATES:
            required.append(f"validated profile gate `{gate}` has no finish evidence validator")
    return {"lifecycle": lifecycle, "automatic": automatic, "required": required}


def _expected_route_contract(command):
    gates = route_gates(command)
    if command not in REQUEST_INTAKE_EXEMPT_COMMANDS:
        gates = ["request intake", *gates]
    hooks = ["start", "review"]
    if command in RETROSPECTIVE_CHECK_COMMANDS:
        hooks.extend([SKILL_FEEDBACK_HOOK, SKILL_DRAFT_HOOK, SKILL_CURATE_HOOK,
                      SKILL_REVIEW_HOOK, SKILL_MAINTENANCE_HOOK])
    return gates, [*hooks, "finish"], command in REVIEW_HOOK_REQUIRED_COMMANDS


def _route_reading(routes):
    # Keep one size per distinct path for this validation only. Each occurrence
    # is still charged, including repeats within the same route.
    ids = {}
    uses = [ids.setdefault(doc, len(ids)) for command, route in routes.items()
            if command in SCOPE_CHANGE_LIFECYCLE_COMMANDS for doc in route["required_docs"]]
    return list(ids), {"sizes": [doc_size(ROOT, doc) for doc in ids], "uses": uses}


def _bound_initial_contract(row, payload):
    gates = payload["gates"]
    if row["gates_match"] is not (gates == payload["expected_gates"]):
        return False
    hooks = payload["hooks"]
    if any(type(name) is not str for name, _ in hooks):
        return False
    flags = dict(hooks)
    if row["hooks"] != [[name for name, _ in hooks] == payload["expected_hooks"],
                        flags.get("start") is True, flags.get("finish") is True,
                        flags.get("review") is payload["review_required"]]:
        return False
    masks = [(item[0] != gate) | ((item[1] != "not_started") << 1)
             | (item[2] << 2) | (item[3] << 3) for gate, item in zip(gates, payload["ledger"])]
    ledger = row["ledger"]
    if type(ledger) is list:
        return ledger == masks
    return ledger["length_mismatch"] or ledger["issues"] == [[i, m] for i, m in enumerate(masks) if m]


def _probe_route_contracts(routes, expected, reading):
    if not routes or len(routes) > 64:
        return {}, None
    rows = []
    for command, route in routes.items():
        gates, ledger = route.get("gates"), route.get("gate_ledger")
        hooks = route.get("hooks")
        if (not isinstance(gates, list) or not isinstance(ledger, list) or not isinstance(hooks, list)
                or any(not isinstance(item, dict) for item in ledger)):
            rows.append({})  # Preserve route positions and independent reading budget.
            continue
        expected_gates, expected_hooks, review_required = expected[command]
        rows.append({
            "gates": gates, "expected_gates": expected_gates, "sparse_ledger": True,
            "hooks": [[hook.get("hook"), hook.get("required")] for hook in hooks if isinstance(hook, dict)],
            "expected_hooks": expected_hooks, "review_required": review_required,
            "ledger": [[item.get("gate"), item.get("status"), item.get("signal") != "",
                        item.get("evidence") != ""] for item in ledger],
        })
        if command in RETROSPECTIVE_CHECK_COMMANDS:
            rows[-1]["retrospective"] = _retrospective_input(route)
    request = {"routes": rows, "partial": True}
    if NativeProbe.available():
        remaining = _attach_threshold_prose(routes, rows)
        if (0 < len(reading["uses"]) <= 4096 and _bounded_sizes(reading["sizes"])
                and len(', "budget": ') + len(json.dumps(reading)) <= remaining):
            request["budget"] = reading
    reply = NativeProbe.request("--workflow-query-probe", "route-initial-contracts", request)
    if type(reply) is not dict or set(reply) not in ({"routes"}, set(request) - {"partial"}):
        return {}, None
    results = reply["routes"]
    if not isinstance(results, list) or len(results) != len(rows):
        return {}, None
    checked = {}
    for command, row, payload in zip(routes, results, rows):
        if not payload:
            continue
        keys = {"gates_match", "hooks", "ledger"}
        if "retrospective" in payload:
            keys.add("retrospective")
        if (
            not isinstance(row, dict) or set(row) - {"threshold"} != keys
            or ("retrospective" in payload and not _valid_retrospective(row["retrospective"]))
            or type(row["gates_match"]) is not bool
            or not isinstance(row["hooks"], list) or len(row["hooks"]) != 4
            or any(type(item) is not bool for item in row["hooks"])
            or not _valid_ledger_report(row["ledger"], len(payload["gates"]), len(payload["ledger"]))
            or not _bound_initial_contract(row, payload)
        ):
            continue
        groups = payload.get("retrospective", {}).get("prose")
        if "threshold" in row and not _valid_threshold_hits(groups, row["threshold"]):
            row = {key: row[key] for key in keys}
        checked[command] = row
    return checked, reply.get("budget")


def _bounded_sizes(sizes):
    return len(sizes) <= 1024 and all(type(size) is int and 0 <= size <= 2**32 - 1 for size in sizes)


def _route_budget_failures(docs, reading, reply):
    sizes, uses = reading["sizes"], reading["uses"]
    # Check the aggregate against the original occurrence stream. A successful
    # batch need not construct a Python contributor table or issue another probe.
    if (type(reply) is dict and set(reply) == {"total", "order"} and reply["order"] == []
            and type(reply["total"]) is int and reply["total"] < 100_000
            and reply["total"] == sum(sizes[i] for i in uses)):
        return []
    totals = [0] * len(docs)
    for i in uses:
        totals[i] += sizes[i]
    return _budget_diagnostic(docs, totals, reply)


def reading_budget_failures(reading_bytes: dict[str, int]) -> list[str]:
    """Enforce the existing aggregate baseline; count shared cards per route."""
    sizes = list(reading_bytes.values())
    reply = None
    if _bounded_sizes(sizes):
        reply = NativeProbe.request(
            "--workflow-query-probe", "doc-reading-budget", {"sizes": sizes}
        )
    return _budget_diagnostic(list(reading_bytes), sizes, reply)


def _budget_diagnostic(docs, sizes, reply):
    total = sum(sizes)
    if total < 100_000:
        return []
    order = reply.get("order") if type(reply) is dict and set(reply) == {"total", "order"} else None
    if not (type(order) is list and len(order) == len(sizes)
            and type(reply["total"]) is int and reply["total"] == total
            and all(type(i) is int and 0 <= i < len(sizes) for i in order)
            and all((-sizes[a], a) < (-sizes[b], b) for a, b in zip(order, order[1:]))):
        order = sorted(range(len(sizes)), key=lambda i: -sizes[i])
    contributors = "; ".join(
        f"{docs[i]}: {sizes[i]} bytes" for i in order
    )
    return [
        f"Normal code routes required reading budget: {total} bytes must be "
        f"< 100000; compact duplicate guidance without removing required contracts. "
        f"Contributors (summed across routes): {contributors}"
    ]


_OPTIONAL_HOOKS = (SKILL_FEEDBACK_HOOK, SKILL_CURATE_HOOK, SKILL_REVIEW_HOOK, SKILL_MAINTENANCE_HOOK)


def _retrospective_input(route):
    feedback_policy = route.get("skill_feedback") or {}
    keys = ("enabled", "evaluation_required", "evaluation_gate", "blocking", "blocking_scope",
            "threshold_followup_required")
    return {
        "optional_hooks": list(_OPTIONAL_HOOKS), "feedback": [feedback_policy.get(key) for key in keys],
        "evaluation_gate": RETROSPECTIVE_CHECK_GATE, "blocking_scope": "reusable_gap_same_closeout",
    }


def _valid_retrospective(invalid):
    return (
        isinstance(invalid, list)
        and all(type(i) is int and 0 <= i < 10 for i in invalid)
        and invalid == sorted(set(invalid))
    )


def _retrospective_policy_failures(
    command: str, route: dict[str, Any], hook_required: dict[Any, Any], invalid: list[int] | None = None,
    threshold: list[list[int]] | None = None,
) -> list[str]:
    """Check the retrospective hooks and the skill follow-up contract."""
    feedback_policy = route.get("skill_feedback") or {}
    if invalid is None:
        payload = _retrospective_input(route)
        flags = [hook_required.get(name) for name in _OPTIONAL_HOOKS]
        if not NativeProbe.suppressed():
            payload["optional_hooks"] = flags
            reply = NativeProbe.request("--workflow-query-probe", "retrospective-policy", payload)
            invalid = reply.get("invalid") if reply is not None and set(reply) == {"invalid"} else None
        if not _valid_retrospective(invalid):
            values = payload["feedback"]
            passed = [flag is False for flag in flags] + [
                values[0] is True, values[1] is True, values[2] == RETROSPECTIVE_CHECK_GATE,
                values[3] is True, values[4] == "reusable_gap_same_closeout", values[5] is True,
            ]
            invalid = [i for i, valid in enumerate(passed) if not valid]
    messages = [
        *(f"{name} hook must be optional" for name in _OPTIONAL_HOOKS),
        "retrospective skill feedback must be enabled",
        "retrospective evaluation must be required",
        "retrospective evaluation gate is invalid",
        "reusable-gap skill-document follow-up must block finish",
        "skill follow-up blocking scope must be reusable_gap_same_closeout",
        "current threshold candidate must require explicit follow-up",
    ]
    failures = [f"{command}: {messages[i]}" for i in invalid]
    if threshold is None:
        failures.extend(_threshold_followup_contradictions(command, route, feedback_policy))
    else:
        for group, _, phrase in threshold:
            location = _NOTES_LOCATION
            if group:
                index, field = divmod(group - 1, 2)
                phase = route["parallel_execution"]["phases"][index]
                location = f"phase `{phase.get('id')}` {_PROSE_FIELDS[field]}"
            failures.append(_threshold_failure(command, location, _UNCONDITIONAL_NON_BLOCKING_PHRASES[phrase]))
    return failures


# Phrases that assert skill follow-up can never hold finish. Each is true only
# below the recurrence threshold, so a route that also requires threshold
# follow-up ships both halves of a contradiction. Checking the boolean alone
# missed this: the flag flipped while the prose telling the agent to ignore it
# stayed in the same route output.
_UNCONDITIONAL_NON_BLOCKING_PHRASES = (
    "must not change finish status",
    "never changes finish",
    "never changes a successful finish",
    "does not change finish status",
)
# A non-blocking claim is only true below the recurrence threshold, so these are
# the phrases that scope it there. Merely naming the threshold is not enough:
# "at the threshold, review must not change finish status" names it while
# asserting the exact contradiction, so the marker has to carry the direction.
_BELOW_THRESHOLD_SCOPE_MARKERS = (
    "first observation",
    "first skill observation",
    "below the threshold",
    "below the recurrence threshold",
)

_PROSE_FIELDS = ("constraints", "tasks")
_NOTES_LOCATION = "parallel execution notes"


def _attach_threshold_prose(routes, rows):
    # Reserve the exact existing wire cost before admitting optional prose.
    try:
        remaining = 1024 * 1024 - len(json.dumps({"routes": rows, "partial": True}, ensure_ascii=True, allow_nan=False))
    except (ValueError, TypeError):
        return 0
    for route, row in zip(routes.values(), rows):
        policy = row.get("retrospective")
        if policy is None or policy["feedback"][5] is not True:
            continue
        plan = route.get("parallel_execution")
        if type(plan) is not dict:
            continue
        phases = plan.get("phases", [])
        if type(phases) is not list or len(phases) > 128 or any(type(p) is not dict for p in phases):
            continue
        groups = [plan.get("notes", [])]
        groups.extend(phase.get(key, []) for phase in phases for key in _PROSE_FIELDS)
        if any(type(group) is not list for group in groups) or sum(map(len, groups)) > 128:
            continue
        if any(type(s) is not str or not s.isascii() or len(s) > 4096 for group in groups for s in group):
            continue
        cost = len(', "prose": ') + len(json.dumps(groups))
        if cost <= remaining:
            policy["prose"] = groups
            remaining -= cost
    return remaining


def _valid_threshold_hits(groups, hits):
    if groups is None or type(hits) is not list or len(hits) > 128:
        return False
    previous = (-1, -1)
    for hit in hits:
        if type(hit) is not list or len(hit) != 3 or any(type(n) is not int for n in hit):
            return False
        group, index, phrase = hit
        if not (0 <= group < len(groups) and 0 <= index < len(groups[group])
                and 0 <= phrase < len(_UNCONDITIONAL_NON_BLOCKING_PHRASES) and (group, index) > previous):
            return False
        previous = group, index
    return True


def _threshold_followup_contradictions(
    command: str,
    route: dict[str, Any],
    feedback_policy: dict[str, Any],
) -> list[str]:
    """Reject route prose that contradicts the threshold follow-up contract."""

    if feedback_policy.get("threshold_followup_required") is not True:
        return []
    prose = _route_prose(route)
    texts = [text for _, text in prose]
    if not NativeProbe.suppressed() and texts and len(texts) <= 128 and all(text.isascii() and len(text) <= 4096 for text in texts):
        reply = NativeProbe.request("--workflow-query-probe", "threshold-followup-prose", {"texts": texts})
        if reply is not None and set(reply) == {"phrases"}:
            phrases = reply["phrases"]
            if isinstance(phrases, list) and len(phrases) == len(prose) and all(
                index is None or (type(index) is int and 0 <= index < len(_UNCONDITIONAL_NON_BLOCKING_PHRASES))
                for index in phrases
            ):
                return [
                    _threshold_failure(command, location, _UNCONDITIONAL_NON_BLOCKING_PHRASES[index])
                    for (location, _), index in zip(prose, phrases) if index is not None
                ]
    failures: list[str] = []
    for location, text in prose:
        lowered = text.lower()
        if any(marker in lowered for marker in _BELOW_THRESHOLD_SCOPE_MARKERS):
            continue
        for phrase in _UNCONDITIONAL_NON_BLOCKING_PHRASES:
            if phrase in lowered:
                failures.append(_threshold_failure(command, location, phrase))
                break
    return failures


def _threshold_failure(command, location, phrase):
    return (
        f"{command}: {location} claims skill follow-up {phrase} without "
        "scoping the claim below the recurrence threshold, which "
        "contradicts the required threshold follow-up"
    )


def _route_prose(route: dict[str, Any]) -> list[tuple[str, str]]:
    """Return every agent-facing route sentence with a label for its location.

    Checking only phase constraints left the same claim free to reach the agent
    through phase tasks or the parallel-execution notes, which the route renders
    just as literally.
    """
    plan = route.get("parallel_execution") or {}
    prose: list[tuple[str, str]] = [
        (_NOTES_LOCATION, str(note)) for note in plan.get("notes") or ()
    ]
    for phase in plan.get("phases") or ():
        if not isinstance(phase, dict):
            continue
        for field in _PROSE_FIELDS:
            for item in phase.get(field) or ():
                prose.append((f"phase `{phase.get('id')}` {field}", str(item)))
    return prose


def _read_markdown(path: Path, relative: Path, failures: list[str]) -> str | None:
    """Read a document as text, naming the file when it is not text."""

    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        failures.append(f"{relative}: not valid UTF-8 (byte {error.start})")
        return None


def _surface_inventory(rules, inventory):
    """Consume each native position at its first eligible input, including repeated errors."""
    if type(inventory) is not dict or set(inventory) != {"docs", "unknown"}:
        return None
    sets = rules.get("doc_sets")
    sets = sets if type(sets) is dict else {}
    groups = ("doc_sets", "request_intents", "path_surfaces", "project_signals")
    tables = [list(sets.values()), *(rules.get(key) for key in groups[1:])]
    positions, unknown = inventory["docs"], inventory["unknown"]
    if (type(positions) is not list or len(positions) > 4096 or (not positions and any(tables))
            or type(unknown) is not list or len(unknown) > 2048):
        return None
    docs, errors = {}, []
    for group, table in enumerate(tables):
        if type(table) is not list:
            continue
        for index, rule in enumerate(table):
            if group and type(rule) is not dict:
                continue
            values = rule.get("docs") if group else rule
            if type(values) is list:
                for item, value in enumerate(values):
                    if type(value) is not str or not value.strip() or value in docs:
                        continue
                    if not _at_position(positions, len(docs), group, index, item):
                        return None
                    docs[value] = None
            names = rule.get("doc_sets") if group else None
            if type(names) is list:
                for item, name in enumerate(names):
                    if type(name) is not str or not name.strip() or name in sets:
                        continue
                    if not _at_position(unknown, len(errors), group, index, item):
                        return None
                    label = rule.get("name") or groups[group]
                    errors.append(f"{label} references unknown doc_set `{name}`")
    if len(docs) != len(positions) or len(errors) != len(unknown):
        return None
    return list(docs), errors


def _at_position(rows, cursor, group, index, item):
    if cursor >= len(rows):
        return False
    row = rows[cursor]
    return type(row) is list and row == [group, index, item] and all(type(i) is int for i in row)


def _document_presence_failures(root, refs, links):
    """Share native observations only. Deferred links and required docs resolve differently."""
    required = sorted(refs)
    link_paths = dict.fromkeys(Path(target) for _, _, target in links)
    targets = list(dict.fromkeys([*(Path(doc) for doc in required), *link_paths]))
    present = {}
    for start in range(0, len(targets), 4096):
        batch = targets[start:start + 4096]
        reply = NativeProbe.request("--workflow-query-probe", "raw-document-refs", {
            "root": str(root), "local_targets": [target.as_posix() for target in batch],
        }) if NativeProbe.available() else None
        flags = reply.get("presence") if type(reply) is dict and set(reply) == {"presence"} else None
        if type(flags) is not list or len(flags) != len(batch):
            flags = [None] * len(batch)
        present.update(zip(batch, flags))

    missing = []
    for doc in required:
        observed = present[Path(doc)]
        if not (observed if type(observed) is bool else (root / doc).exists()):
            missing.append(doc)
    broken = set()
    for path in link_paths:
        observed = present[path]
        if not (observed if type(observed) is bool else (root / path).resolve().exists()):
            broken.add(path)
    return missing, [f"{source}: {raw}" for source, raw, target in links if Path(target) in broken]


def validate() -> int:
    refs: set[str] = set(CORE_DOCS)
    for profile in COMMANDS.values():
        refs.update(profile.docs)
    for docs in PLATFORMS.values():
        refs.update(docs)
    for docs in CONCERNS.values():
        refs.update(docs)
    for docs in CONCERN_REFERENCE_DOCS.values():
        refs.update(docs)
    for docs in PLATFORM_CONCERNS.values():
        refs.update(docs)
    with _validation_rules(ROOT) as (surface_rules, inventory):
        projected = _surface_inventory(surface_rules, inventory)
        surface_docs, bad_surface_refs = projected or surface_rule_doc_refs(surface_rules)
        refs.update(surface_docs)
        bad_route_contracts = validate_route_contracts()
    markdown_files = markdown_files_to_validate(ROOT)
    bad_frontmatter: list[str] = []
    local_links = []
    bad_card_quality: list[str] = []
    bad_removed_cli_options: list[str] = []

    # Local to this validation. The graph independently filters and reads its own inputs.
    references = {}
    documents = _markdown_documents(markdown_files, references)
    for path, text, read_errors, frontmatter, headings, links, removed in documents:
        relative = path.relative_to(ROOT)
        bad_frontmatter.extend(read_errors)
        if text is None:
            continue
        bad_removed_cli_options.extend(
            removed_cli_option_failures(relative, text) if removed is None
            else _removed_option_messages(relative, removed)
        )
        state, key_mask, strict = frontmatter
        if state == 1:
            bad_frontmatter.append(f"{relative}: missing frontmatter")
            continue
        if state == 2:
            bad_frontmatter.append(f"{relative}: unterminated frontmatter")
            continue
        missing_keys = [key[:-1] for i, key in enumerate(FRONTMATTER_REQUIRED_KEYS) if key_mask & (1 << i)]
        if missing_keys:
            bad_frontmatter.append(f"{relative}: missing {', '.join(missing_keys)}")
        if strict:
            missing_headings = [
                heading for i, heading in enumerate(STRICT_CARD_REQUIRED_HEADINGS)
                if (headings & (1 << i) if headings is not None else not _has_heading(text, heading))
            ]
            if missing_headings:
                bad_card_quality.append(
                    f"{relative}: strict card missing {', '.join(missing_headings)}"
                )

        local_links.extend((relative, raw, relative.parent / target)
                           for raw, target in links if target is not None)

    missing, bad_links = _document_presence_failures(ROOT, refs, local_links)
    bad_node_graph = node_graph_failures(
        ROOT,
        (path.relative_to(ROOT).as_posix() for path in markdown_files),
        refs,
        markdown_refs=references,
    )

    if missing:
        print("Missing workflow references:", file=sys.stderr)
        for doc in missing:
            print(f"- {doc}", file=sys.stderr)
    if bad_frontmatter:
        print("Invalid markdown frontmatter:", file=sys.stderr)
        for item in bad_frontmatter:
            print(f"- {item}", file=sys.stderr)
    if bad_links:
        print("Broken markdown links:", file=sys.stderr)
        for item in bad_links:
            print(f"- {item}", file=sys.stderr)
    if bad_route_contracts:
        print("Invalid workflow route contracts:", file=sys.stderr)
        for item in bad_route_contracts:
            print(f"- {item}", file=sys.stderr)
    if bad_surface_refs:
        print("Invalid workflow document surface rules:", file=sys.stderr)
        for item in bad_surface_refs:
            print(f"- {item}", file=sys.stderr)
    if bad_card_quality:
        print("Invalid strict card anatomy:", file=sys.stderr)
        for item in bad_card_quality:
            print(f"- {item}", file=sys.stderr)
    if bad_removed_cli_options:
        print("Removed workflow CLI options in Markdown:", file=sys.stderr)
        for item in bad_removed_cli_options:
            print(f"- {item}", file=sys.stderr)
    if bad_node_graph:
        print("Invalid guidance nodes or frontmatter relations:", file=sys.stderr)
        for item in bad_node_graph:
            print(f"- {item}", file=sys.stderr)

    if (
        missing
        or bad_frontmatter
        or bad_links
        or bad_route_contracts
        or bad_surface_refs
        or bad_card_quality
        or bad_removed_cli_options
        or bad_node_graph
    ):
        return 1

    print(
        f"OK: {len(refs)} workflow references exist; "
        f"{len(markdown_files)} markdown frontmatter blocks and links are valid; "
        f"{len(COMMANDS)} route contracts are valid."
    )
    return 0


def _frontmatter_reference(text):
    if not text.startswith("---\n"):
        return 1, 0, False
    end = text.find("\n---", 4)
    if end == -1:
        return 2, 0, False
    header = text[4:end]
    mask = sum(1 << i for i, key in enumerate(FRONTMATTER_REQUIRED_KEYS) if key not in header)
    return 0, mask, STRICT_CARD_MARKER in header


def _frontmatter_row(row):
    return (
        isinstance(row, list) and len(row) == 3
        and type(row[0]) is int and row[0] in (0, 1, 2)
        and type(row[1]) is int and 0 <= row[1] < 1 << len(FRONTMATTER_REQUIRED_KEYS)
        and type(row[2]) is bool
        and (row[0] == 0 or row[1:] == [0, False])
    )


def _markdown_probe(operation, values, valid, *, field="texts"):
    if NativeProbe.suppressed():
        return {}
    admitted = {i: value for i, value in enumerate(values) if value is not None and len(value) <= 8192}
    if not admitted:
        return {}
    reply = NativeProbe.request("--workflow-query-probe", operation, {field: list(admitted.values())})
    if reply is None or set(reply) != {"rows"}:
        return {}
    rows = reply["rows"]
    if not isinstance(rows, list) or len(rows) != len(admitted) or not all(valid(row) for row in rows):
        return {}
    return dict(zip(admitted, rows))


def _local_link_reference(raw):
    target = raw.strip().split("#", 1)[0].split(" ", 1)[0].strip("<>")
    if not target or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target):
        return None
    return target


def _markdown_row(text, row):
    if not isinstance(row, list) or len(row) != 4 or not _frontmatter_row(row[0]):
        return False
    envelope, headings, links, removed = row
    if envelope[2]:
        if type(headings) is not int or not 0 <= headings < 1 << len(STRICT_CARD_REQUIRED_HEADINGS):
            return False
    elif headings is not None:
        return False
    if not isinstance(links, list) or len(links) > 256 or (envelope[0] and links):
        return False
    offset = 0
    for pair in links:
        if not isinstance(pair, list) or len(pair) != 2:
            return False
        raw, target = pair
        if type(raw) is not str or not raw or ")" in raw:
            return False
        if target is not None and (type(target) is not str or not target or target not in raw):
            return False
        start = text.find(f"]({raw})", offset)
        if start < 0:
            return False
        offset = start + len(raw) + 3
    if not text.isascii() and "--gate" in text:
        if removed is None:  # Legacy batch or ambiguous suffix.
            return True
        if _UNICODE_GATE_SUFFIX.search(text):
            return False
    return _valid_removed_lines(text, removed)


def _markdown_groups(texts, *, long):
    # ensure_ascii uses at most six bytes per BMP character, twelve for a
    # surrogate pair. Reserve space for the envelope and sixteen row delimiters.
    group = {}
    size = 0
    for i, text in enumerate(texts):
        if text is None or len(text) > 65536 or (len(text) > 8192) != long:
            continue
        cost = len(text)
        if not long:
            cost *= 2 if not text.isascii() and re.search(r"[\U00010000-\U0010ffff]", text) else 1
        if size + cost > (81920 if long else 163840):
            yield group
            group, size = {}, 0
        group[i] = text
        size += cost
    if group:
        yield group


def _markdown_batches(texts, unsupported):
    """Try one mixed request first. A declined mode only disables that mode for this validation."""
    if NativeProbe.suppressed():
        return
    eligible = {i: text for i, text in enumerate(texts) if text is not None and len(text) <= 65536}
    lengths = list(map(len, eligible.values()))
    if "long_texts" not in unsupported and lengths and min(lengths) <= 8192 < max(lengths):
        total = sum(lengths)
        if total <= 81920:
            yield "long_texts", eligible
            if "long_texts" not in unsupported:
                return
        # At most six ensure_ascii bytes per character leaves room for the
        # envelope and node indices within the existing 1 MiB transport.
        elif (total <= 163840 and "wide" not in unsupported
              and not any(re.search(r"[\U00010000-\U0010ffff]", text) for text in eligible.values())):
            yield "wide", eligible
            if "wide" not in unsupported:
                return
    for mode in ("texts", "long_texts"):
        for group in _markdown_groups(texts, long=mode == "long_texts"):
            if mode in unsupported:
                break
            if mode == "long_texts" or len(group) >= 2:
                yield mode, group


def _markdown_documents(paths, references):
    pending = iter(paths)
    unsupported = set()
    while batch := list(islice(pending, 16)):
        errors = [[] for _ in batch]
        texts = [_read_markdown(path, path.relative_to(ROOT), error) for path, error in zip(batch, errors)]
        prepared = {}
        for mode, group in _markdown_batches(texts, unsupported):
            payload = {"long_texts" if mode == "wide" else mode: list(group.values())}
            if mode == "wide":
                payload["wide"] = True
            elif mode == "texts" and any(text.count("](") > 256 for text in group.values()):
                payload["partial"] = True
            nodes = []
            node_mode = (mode, "nodes", "partial" in payload)
            if node_mode not in unsupported:
                nodes = [slot for slot, (i, text) in enumerate(group.items())
                         if text and len(text) <= 8192 and is_node_doc(batch[i].relative_to(ROOT).as_posix())]
                if nodes:
                    payload["nodes"] = nodes
            reply = NativeProbe.request("--workflow-query-probe", "markdown-validation-batch", payload)
            if nodes and reply is None and mode != "wide":
                unsupported.add(node_mode)
                payload.pop("nodes")
                reply = NativeProbe.request("--workflow-query-probe", "markdown-validation-batch", payload)
            rows = (reply["rows"] if type(reply) is dict
                    and set(reply) in ({"rows"}, {"rows", "references"}, {"rows", "references", "nodes"}) else None)
            if not isinstance(rows, list) or len(rows) != len(group):
                if "partial" not in payload:
                    unsupported.add(mode)
                continue
            prepared.update((i, row) for (i, text), row in zip(group.items(), rows) if _markdown_row(text, row))
            _remember_references(references, batch, group, reply.get("references"), nodes, reply.get("nodes"))
        fallback = _legacy_markdown_rows([text for i, text in enumerate(texts) if i not in prepared])
        for i, path in enumerate(batch):
            row = prepared[i] if i in prepared else next(fallback)
            yield path, texts[i], errors[i], *row


def _remember_references(saved, paths, admitted, rows, nodes=(), facts=None):
    if type(rows) is not list or len(rows) != len(admitted):
        return
    projected = dict(zip(nodes, facts)) if type(facts) is list and len(facts) == len(nodes) else {}
    for slot, ((i, text), row) in enumerate(zip(admitted.items(), rows)):
        if len(saved) >= 512:
            break
        doc = paths[i].relative_to(ROOT).as_posix()
        if text and _references_match(text, row):
            if not is_node_doc(doc):
                saved[(doc, text)] = row
            elif slot in projected:
                saved[(doc, text)] = (row, projected[slot])


def _references_match(text, row):
    if not _valid_graph_tokens(row) or sum(map(len, row.values())) > 256:
        return False
    # A path can occur in prose or under a different relation. Check the short
    # header only when it could contain a document or the reply claims it does.
    if row["relations"] or (text.startswith("---\n") and text.find(".md", 4, text.find("\n---", 4)) >= 0):
        if [tuple(pair) for pair in row["relations"]] != frontmatter_relation_raw_refs(text):
            return False
    return graph_literals_match(text, row)


def _legacy_markdown_rows(texts):
    envelopes = _markdown_probe("markdown-frontmatter", texts, _frontmatter_row)
    frontmatter = [
        envelopes[i] if i in envelopes else _frontmatter_reference(text or "")
        for i, text in enumerate(texts)
    ]
    headings = _markdown_probe(
        "strict-card-headings", [text if row[2] else None for text, row in zip(texts, frontmatter)],
        lambda row: type(row) is int and 0 <= row < 1 << len(STRICT_CARD_REQUIRED_HEADINGS),
    )
    raw_links = [MARKDOWN_LINK_RE.findall(text) if text is not None and row[0] == 0 else []
                 for text, row in zip(texts, frontmatter)]
    local_targets = _markdown_probe(
        "markdown-local-targets",
        [links if 0 < len(links) <= 256 and sum(map(len, links)) <= 8192 else None for links in raw_links],
        lambda row: isinstance(row, list) and all(
            target is None or (type(target) is str and bool(target)) for target in row
        ),
        field="links",
    )
    for i in range(len(texts)):
        targets = local_targets.get(i)
        if targets is None or len(targets) != len(raw_links[i]):
            targets = [_local_link_reference(raw) for raw in raw_links[i]]
        yield frontmatter[i], headings.get(i), zip(raw_links[i], targets), None


def _has_heading(text: str, heading: str) -> bool:
    return re.search(rf"^{re.escape(heading)}(?:\s|$)", text, re.MULTILINE) is not None


def markdown_files_to_validate(root: Path) -> list[Path]:
    """List the documents to validate without walking the ones already excluded.

    The ignored set was applied to results, so the walk still descended into
    project state, virtual environments and caches to discard what it found.
    Pruning at the directory gives the same list; the set is unchanged, so a
    file is excluded for exactly the reasons it was before.
    """

    return sorted(iter_project_files(root, "*.md", pruned=MARKDOWN_VALIDATE_IGNORED_DIRS))
