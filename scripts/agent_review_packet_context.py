"""AST-only review context selection, with explicit unindexed-change reporting.

Owner: ReviewContext; allowed imports: ast, difflib and private native transport.
Forbidden: file reads, source execution, provider calls and Git operations.
Callers/tests: ReviewPacket; test_agent_review_packet exercises setters and budgets.
Verification: smallest definitions, direct helpers, unsupported context omissions.
"""
import ast
import difflib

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


def _changed_defs(index, old, new):
    changed_lines = []
    for tag, _, _, start, end in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag != "equal":
            changed_lines.extend(range(start + 1, end + 1) if end > start else (start, start + 1))
    if changed_lines and NativeProbe.available():
        func_spans = [[name, *_span(node)] for name, node in index.items() if isinstance(node, _FUNCS)]
        reply = NativeProbe.request("--completion-probe", "review-packet-context-plan", {
            "mode": "changed_defs", "func_spans": func_spans, "changed_lines": changed_lines,
        })
        if (
            isinstance(reply, dict)
            and set(reply) == {"names", "unindexed"}
            and isinstance(reply["names"], list)
            and all(isinstance(n, str) and n in index for n in reply["names"])
            and type(reply["unindexed"]) is bool
        ):
            return reply["names"], reply["unindexed"]
    names, unindexed = [], False
    for line in changed_lines:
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


def _helpers(index, name):
    names = [name] if isinstance(name, str) else name
    calls = [[owner, _direct_calls(index[owner])] for owner in names]
    if not any(candidates for _, candidates in calls):
        return []
    changed = set(names)
    if NativeProbe.available():
        func_names = [k for k, node in index.items() if isinstance(node, _FUNCS)]
        reply = NativeProbe.request("--completion-probe", "review-packet-context-plan", {
            "mode": "helpers", "func_names": func_names, "calls": calls,
        })
        if (
            isinstance(reply, dict)
            and set(reply) == {"helpers"}
            and isinstance(reply["helpers"], list)
            and all(isinstance(c, str) and c not in changed and isinstance(index.get(c), _FUNCS)
                    for c in reply["helpers"])
            and len(set(reply["helpers"])) == len(reply["helpers"])
        ):
            return reply["helpers"]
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
