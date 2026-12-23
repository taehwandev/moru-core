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
_MAX_NAMED_SPAN_CHECKS = 65_536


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
    # The named protocol scans every function per changed line. Bound that
    # work before expanding lines; the range matcher sweeps sorted spans.
    # A deletion examines both neighbours, including at either file boundary.
    changed_count = sum(end - start if end > start else 2 for start, end in gaps)
    payload = None
    if count <= 4096 and changed_count * len(index) <= _MAX_NAMED_SPAN_CHECKS:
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
    ranges = payload["mode"] == "changed_ranges"
    key = "definitions" if ranges else "names"
    if (type(reply) is not dict or set(reply) != {key, "unindexed"}
            or type(reply["unindexed"]) is not bool or type(reply[key]) is not list):
        return None
    selected, unindexed = reply[key], reply["unindexed"]
    # Each matched line selects one owner, and an unindexed line selects none.
    if not 1 <= len(selected) + int(unindexed) <= changed_count:
        return None
    if ranges:
        if not all(type(i) is int and 0 <= i < len(symbols) for i in selected):
            return None
        selected = [symbols[i] for i in selected]
    elif not all(type(n) is str and isinstance(index.get(n), _FUNCS) for n in selected):
        return None
    return (selected, unindexed) if len(set(selected)) == len(selected) else None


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


def _call_target(node):
    target = node.func if isinstance(node, ast.Call) else None
    if isinstance(target, ast.Attribute) and getattr(target.value, "id", None) in ("self", "cls"):
        return True, target.attr
    if isinstance(target, ast.Name):
        return False, target.id


def _direct_calls(node):
    return [list(target) for call in ast.walk(node) if (target := _call_target(call))]


def _helper_keys(func_names):
    owners, keys = {"": 0}, []
    for name in func_names:
        owner, _, leaf = name.rpartition(".")
        keys.append((owners.setdefault(owner, len(owners)), leaf))
    return keys


def _nested_change(changed):
    for name in changed:
        while "." in name:
            name = name.rpartition(".")[0]
            if name in changed:
                return True
    return False


def _nested_helper_plan(index, names, func_names):
    changed = {index[name]: name for name in names}
    spans, events, table = {}, [], {}
    # The index visits parents first. Track actual nodes so duplicate names
    # and setters cannot attribute a different subtree to the first definition.
    for root, node in index.items():
        if node not in changed or root in spans:
            continue
        stack = [(node, 0)]
        while stack:
            item, depth = stack.pop()
            if isinstance(item, str):
                spans[item].append(len(events))
                continue
            if item in changed:
                name = changed[item]
                spans[name] = [len(events)]
                stack.append((name, depth))
            if target := _call_target(item):
                events.append((depth, table.setdefault(target, len(table))))
            stack.extend((child, depth + 1) for child in reversed(list(ast.iter_child_nodes(item))))
    if not events:
        return []
    slots = {name: i for i, name in enumerate(func_names)}
    if any(name not in slots for name in names):
        return None
    payload = {"mode": "nested_helpers", "func_keys": _helper_keys(func_names),
               "calls": [[slots[name], spans[name]] for name in names],
               "events": events, "call_targets": list(table)}
    return _request_helpers(func_names, payload)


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
        payload = {"mode": "helpers", "func_keys": _helper_keys(func_names),
                   "calls": [[slots[name], targets] for name, targets in calls]}
        if large_calls or len(json.dumps(payload)) > limit:
            # Share only spelling and receiver, never the resolved owner.
            table = {}
            for group in payload["calls"]:
                group[1] = [table.setdefault(tuple(target), len(table)) for target in group[1]]
            payload["call_targets"] = list(table)
    return _request_helpers(func_names, payload)


def _request_helpers(func_names, payload):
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
    changed = set(names)
    native = NativeProbe.available()
    calls = None
    if not native or not _nested_change(changed):
        calls = [[owner, _direct_calls(index[owner])] for owner in names]
        if not any(candidates for _, candidates in calls):
            return []
    if native:
        func_names = [k for k, node in index.items() if isinstance(node, _FUNCS)]
        helpers = (_nested_helper_plan(index, names, func_names) if calls is None
                   else _helper_plan(func_names, calls))
        if (
            isinstance(helpers, list)
            and all(isinstance(c, str) and c not in changed and isinstance(index.get(c), _FUNCS)
                    for c in helpers)
            and len(set(helpers)) == len(helpers)
        ):
            return helpers
    if calls is None:
        calls = [[owner, _direct_calls(index[owner])] for owner in names]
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
