"""AST-only review context selection, with explicit unindexed-change reporting.

Owner: ReviewContext; allowed imports: ast, difflib, json and private native transport.
Forbidden: file reads, source execution, provider calls and Git operations.
Callers/tests: ReviewPacket; test_agent_review_packet exercises setters and budgets.
Verification: smallest definitions, direct helpers, unsupported context omissions.
"""
import ast
import difflib
import json

from support.native_probe_transport import NativeProbe

_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _index(text):
    try:
        found, queue = {}, [(ast.parse(text), "")]
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    for node, prefix in queue:
        for child in ast.iter_child_nodes(node):
            named = isinstance(child, (*_FUNCS, ast.ClassDef))
            if named:
                found.setdefault(prefix + child.name, child)
            queue.append((child, prefix + child.name + "." if named else prefix))
    return found


def _span(node):
    return min([node.lineno] + [item.lineno for item in node.decorator_list]), node.end_lineno


def _spans(index):
    # Row order breaks equal-width ties exactly as _changed_defs does.
    names = sorted(name for name, node in index.items() if isinstance(node, _FUNCS))
    return names, [_span(index[name]) for name in names]


def _changed_lines(gaps):
    for start, end in gaps:
        yield from range(start + 1, end + 1) if end > start else (start, start + 1)


def _changed_plan(index, gaps, count):
    # Retain the named protocol for small diffs. Beyond the diff matcher's
    # line budget, send zero-based opcodes instead of expanding every line.
    payload = None
    if count <= 4096:
        rows = [[name, *_span(node)] for name, node in index.items() if isinstance(node, _FUNCS)]
        payload = {"mode": "changed_defs", "func_spans": rows, "changed_lines": list(_changed_lines(gaps))}
        if sum(len(row[0]) for row in rows) > 1024 * 1024 or len(json.dumps(payload)) > 1024 * 1024:
            payload = None
    if payload is None:
        symbols, spans = _spans(index)
        payload = {"mode": "changed_ranges", "definition_spans": spans, "gaps": gaps, "line_count": count}
        reply = NativeProbe.request("--review-packet-probe", "unified-diff", payload)
    else:
        reply = NativeProbe.request("--completion-probe", "review-packet-context-plan", payload)
    if not isinstance(reply, dict) or type(reply.get("unindexed")) is not bool:
        return None
    if payload["mode"] == "changed_ranges":
        selected = reply.get("definitions")
        if (set(reply) == {"definitions", "unindexed"} and type(selected) is list
                and all(type(i) is int and 0 <= i < len(symbols) for i in selected)
                and len(set(selected)) == len(selected)):
            return [symbols[i] for i in selected], reply["unindexed"]
    elif (set(reply) == {"names", "unindexed"} and isinstance(reply["names"], list)
          and all(isinstance(n, str) and n in index for n in reply["names"])):
        return reply["names"], reply["unindexed"]
    return None


def _changed_defs(index, old, new):
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    gaps = [(start, end) for tag, _, _, start, end in matcher.get_opcodes() if tag != "equal"]
    if gaps and NativeProbe.available():
        selection = _changed_plan(index, gaps, len(new))
        if selection is not None:
            return selection
    names, unindexed = [], False
    for line in _changed_lines(gaps):
        spans = [(_span(node)[1] - _span(node)[0], name) for name, node in index.items()
                 if isinstance(node, _FUNCS) and _span(node)[0] <= line <= _span(node)[1]]
        if spans and min(spans)[1] not in names:
            names.append(min(spans)[1])
        if not spans:
            unindexed = True
    return names, unindexed


def _direct_calls(node):
    candidates = []
    for call in ast.walk(node):
        target = call.func if isinstance(call, ast.Call) else None
        if isinstance(target, ast.Attribute) and getattr(target.value, "id", None) in ("self", "cls"):
            candidates.append([True, target.attr])
        elif isinstance(target, ast.Name):
            candidates.append([False, target.id])
    return candidates


def _helper_plan(func_names, calls):
    payload = {"mode": "helpers", "func_names": func_names, "calls": calls}
    limit = 1024 * 1024
    # Each call takes at least the bytes of [true, "a"] plus its separator.
    large_calls = sum(len(targets) for _, targets in calls) * 13 > limit
    if large_calls or sum(map(len, func_names)) > limit or len(json.dumps(payload)) > limit:
        # Preserve equality of enclosing names without repeating full prefixes.
        # Zero denotes the module. Rust selects member versus bare callees.
        slots = {name: i for i, name in enumerate(func_names)}
        if any(name not in slots for name, _ in calls):
            return None
        owners, keys = {"": 0}, []
        for name in func_names:
            owner, _, leaf = name.rpartition(".")
            keys.append((owners.setdefault(owner, len(owners)), leaf))
        payload = {"mode": "helpers", "func_keys": keys,
                   "calls": [[slots[name], targets] for name, targets in calls]}
        if large_calls or len(json.dumps(payload)) > limit:
            # A nested call can occur in every changed ancestor's AST walk.
            # Share only its spelling and receiver, never its resolved owner.
            table = {}
            for group in payload["calls"]:
                group[1] = [table.setdefault(tuple(target), len(table)) for target in group[1]]
            payload["call_targets"] = list(table)
    reply = NativeProbe.request("--completion-probe", "review-packet-context-plan", payload)
    if not isinstance(reply, dict):
        return None
    if "func_keys" not in payload:
        return reply["helpers"] if set(reply) == {"helpers"} else None
    slots = reply.get("helper_slots")
    if (set(reply) == {"helper_slots"} and isinstance(slots, list)
            and all(type(i) is int and 0 <= i < len(func_names) for i in slots)):
        return [func_names[i] for i in slots]
    return None


def _helpers(index, name):
    names = [name] if isinstance(name, str) else name
    calls = [[owner, _direct_calls(index[owner])] for owner in names]
    if not any(candidates for _, candidates in calls):
        return []
    changed = set(names)
    if NativeProbe.available():
        func_names = [k for k, node in index.items() if isinstance(node, _FUNCS)]
        helpers = _helper_plan(func_names, calls)
        if (
            isinstance(helpers, list)
            and all(isinstance(c, str) and c not in changed and isinstance(index.get(c), _FUNCS)
                    for c in helpers)
            and len(set(helpers)) == len(helpers)
        ):
            return helpers
    return _local_helpers(index, calls, changed)


def _local_helpers(index, calls, changed):
    found = {}
    for name, candidates in calls:
        owner = name.rpartition(".")[0]
        for member, target in candidates:
            callee = f"{owner}.{target}" if member else target
            if callee not in changed and isinstance(index.get(callee), _FUNCS):
                found[callee] = None
    return list(found)


def _section(rel, symbol, node, rows, role):
    start, end = _span(node)
    section = {"path": rel, "symbol": symbol, "role": role, "start_line": start, "end_line": end}
    if rows is not None:
        section["lines"] = rows[start - 1:end]
    return section


def _full_addition(diff, rows):
    # Keep the original source for fallback on partial or inconsistent diffs.
    return (len(diff) == len(rows) + 3
            and all(diff[i] == "+" + line for i, line in enumerate(rows, 3)))


class ReviewContext:
    index = staticmethod(_index)
    spans = staticmethod(_spans)
    changed_defs = staticmethod(_changed_defs)
    helpers = staticmethod(_helpers)
    section = staticmethod(_section)
    full_addition = staticmethod(_full_addition)
