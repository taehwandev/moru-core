"""Bounded Kotlin Compose action/effect ownership checks.

Owner: source-level Android action boundary diagnostics.
Allowed imports: standard library and the local native probe. Forbidden: network and project writes.
Callers/tests: structure_review; test_agent_android_action_boundary.
Verification: positive/negative Kotlin fixtures and real structure CLI tests.
This is a lexical guard, not Kotlin type resolution or whole-program analysis.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from support.native_probe_transport import NativeProbe

_HOST_COLLECTOR = re.compile(
    r"\bNoticeEffectLifecycleCollector\s*\(\s*effects\s*=\s*\w+\s*,\s*onEffect\s*=\s*\{"
)
_ACTION_REASONS = ("effect construction", "data request", "effect dispatch", "effect callback forwarding")


class AndroidActionBoundary:
    """Reject recognizable effect decisions in changed composable bodies."""

    _event = re.compile(r"\b\w*(?:RouteEvent|NavigationEvent|NoticeEffect)\s*\.\s*[A-Z]\w*\b")
    _data = re.compile(
        r"\b(?:\w*(?:Repository|UseCase|DataSource|ApiClient)|repository|useCase|api|dao)"
        r"\b\s*(?:\?\.|\.)\s*\w+\s*\("
        r"|\b(?:[a-z_]\w*UseCase|repository|useCase|api|dao)\s*\("
    )
    _effect = re.compile(
        r"\b(?:\w+\s*\.)?(?:navigate|popBackStack|navigateUp|showSnackbar|showToast|"
        r"showNotice|showAlert|startActivity|onRouteEvent|onNavigate\w*|onStartThread|"
        r"onShowNotice|onShowToast|onShowAlert)\s*\(|\bToast\s*\.\s*makeText\s*\("
    )
    _callback = re.compile(r"\bon\w+\s*=\s*\{|\b(?:clickable|combinedClickable)\s*(?:\([^{}]*\))?\s*\{")

    @classmethod
    def failures(cls, path: Path, source: str) -> list[str]:
        if path.suffix != ".kt":
            return []
        native = NativeProbe.request("--completion-probe", "kotlin-literal-mask", {
            "source": source, "unicode": unicodedata.unidata_version, "normalize_aliases": True,
            "callback_scopes": True, "viewmodel_scopes": True, "source_findings": True, "action_findings": True,
        })
        action_findings = _native_action_findings(path, source, native)
        if action_findings is not None:
            return action_findings
        code, native_bodies, native_scopes, native_viewmodels, native_findings = _kotlin_code_for_review(source, native)
        bodies = native_bodies if native_bodies is not None else cls._bodies(code)
        findings = []
        for index, (signature, start, end) in enumerate(bodies):
            body = code[start:end]
            parameters = code[signature:start]
            vm_names, receivers, collectors = _viewmodel_scopes(
                cls, parameters, body, native_viewmodels[index] if native_viewmodels is not None else None,
            )
            leaf_callbacks = set(re.findall(r"\b(on\w+)\s*:\s*\(\s*\)\s*->\s*Unit\b", parameters))
            callbacks, host_collectors = (native_scopes[index] if native_scopes is not None
                                          else _callback_scopes(cls, body))
            events, data = native_findings[index] if native_findings is not None else _source_findings(cls, body)
            matches = [(position, "effect construction") for position in events]
            matches += [(position, "data request") for position in data]
            for match in cls._effect.finditer(body):
                if any(re.fullmatch(re.escape(name) + r"\s*\(", match[0])
                       for name in leaf_callbacks):
                    continue
                if re.match(receivers + r"\s*\.", body[match.start():]):
                    continue
                if _is_lifecycle_notice_dispatch(match.start(), host_collectors, callbacks):
                    continue
                in_callback = any(a <= match.start() < b for a, b in callbacks)
                in_collector = any(a <= match.start() < b for a, b in collectors)
                if in_callback or not in_collector:
                    matches.append((match.start(), "effect dispatch"))
            # A business callback passed through unchanged still bypasses the VM.
            matches += [(m.start(), "effect callback forwarding") for m in re.finditer(
                r"\bon\w+\s*=\s*(?:onStartThread|onRouteEvent|onNavigate\w*|onShowNotice|onShowToast|onShowAlert)\b(?!\s*\()",
                body,
            ) if m[0].split("=", 1)[1].strip() not in leaf_callbacks]
            for match in re.finditer(
                r"\b\w+\s*::\s*(?:navigate|popBackStack|navigateUp|showSnackbar|"
                r"showToast|showNotice|showAlert|startActivity)\b", body,
            ):
                receiver = match.group().split("::", 1)[0].strip()
                if receiver not in vm_names and receiver != "viewModel" and not receiver.endswith("ViewModel"):
                    matches.append((match.start(), "effect callback forwarding"))
            for position, reason in matches:
                line = code.count("\n", 0, start + position) + 1
                findings.append(_format_action_finding(path, line, reason))
        return sorted(set(findings))

    @classmethod
    def _regions(cls, code: str, pattern: re.Pattern) -> list[tuple[int, int]]:
        return [(match.end() - 1, cls._close(code, match.end() - 1, "{", "}"))
                for match in pattern.finditer(code)]

    @staticmethod
    def _close(code: str, start: int, opening: str, closing: str) -> int:
        depth = 0
        for index in range(start, len(code)):
            if code[index] == opening:
                depth += 1
            elif code[index] == closing:
                depth -= 1
                if depth == 0:
                    return index + 1
        return len(code)

    @classmethod
    def _bodies(cls, code: str):
        for annotation in re.finditer(r"@(?:androidx\.compose\.runtime\.)?Composable\b", code):
            declaration = re.search(r"\bfun\s+(?:\w+\.)?\w+\s*\(", code[annotation.end():])
            if not declaration:
                continue
            signature = annotation.end() + declaration.end() - 1
            # A Composable function-typed parameter is not a new declaration.
            between = code[annotation.end():signature]
            if re.search(r"[{}=]", between):
                continue
            end = cls._close(code, signature, "(", ")")
            body = re.match(r"\s*(?::\s*[\w?.<>]+\s*)?(\{|=)", code[end:])
            if not body:
                continue
            start = end + body.end() - 1
            if body[1] == "{":
                yield signature, start, cls._close(code, start, "{", "}")
            else:
                following = re.search(r"\n(?:@|(?:private |internal )?fun\b)", code[start:])
                yield signature, start, start + following.start() if following else len(code)


def _is_lifecycle_notice_dispatch(
    position: int,
    host_collectors: list[tuple[int, int]],
    callbacks: list[tuple[int, int]],
) -> bool:
    """Permit execution of a collected effect, but not nested user callbacks."""
    host_region = next(((start, end) for start, end in host_collectors
                        if start <= position < end), None)
    return host_region is not None and not any(
        start > host_region[0] and start <= position < end
        for start, end in callbacks
    )


def _callback_scopes(cls, body: str):
    return cls._regions(body, cls._callback), cls._regions(body, _HOST_COLLECTOR)


def _source_findings(cls, body: str) -> tuple[list[int], list[int]]:
    # A sealed effect type check consumes an effect; it does not create one.
    events = [m.start() for m in cls._event.finditer(body)
              if not re.search(r"\b(?:is|as)\s*$", body[:m.start()])]
    return events, [m.start() for m in cls._data.finditer(body)]


def _viewmodel_scopes(cls, parameters: str, body: str, native):
    # Resolve explicit parameter types locally, never from another function.
    vm_names = native["names"] if native is not None else re.findall(
        r"\b(\w+)\s*:\s*(?:\w+\.)*\w*ViewModel\b", parameters,
    )
    receivers = r"(?:viewModel|\w+ViewModel" + "".join("|" + re.escape(name) for name in vm_names) + ")"
    collectors = native["collectors"] if native is not None else cls._regions(body, re.compile(
        r"\b" + receivers + r"\s*\.\s*(?:effects|uiEffects|sideEffects)\s*"
        r"\.\s*(?:collect|collectLatest)\s*\{"
    ))
    return vm_names, receivers, collectors


def _action_file_batches(files):
    batch = []
    size = 0
    # Reserve the object envelope and Unicode version within the 1 MiB transport limit.
    limit = 1024 * 1024 - 128
    for index, (path, source) in enumerate(files):
        if path.suffix != ".kt":
            continue
        encoded = len(json.dumps(source, ensure_ascii=True)) + 2 if len(source) <= limit else limit + 1
        if batch and (len(batch) == 128 or size + encoded > limit):
            yield batch
            batch, size = [], 0
        batch.append(index)
        size += encoded
    if batch:
        yield batch


def _scan_action_files(files: list[tuple[Path, str]]) -> list[list[str]]:
    results = [[] for _ in files]
    for batch in _action_file_batches(files):
        rows = None
        if len(batch) > 1:
            reply = NativeProbe.request("--completion-probe", "kotlin-literal-mask", {
                "action_files": [files[i][1] for i in batch], "unicode": unicodedata.unidata_version,
            })
            rows = reply.get("action_files") if type(reply) is dict else None
        if type(rows) is not list or len(rows) != len(batch):
            rows = [None] * len(batch)
        for offset, (index, row) in enumerate(zip(batch, rows)):
            path, source = files[index]
            findings = None
            if type(row) is dict and type(row.get("index")) is int and row["index"] == offset:
                findings = _native_action_findings(path, source, row)
            results[index] = findings if findings is not None else AndroidActionBoundary.failures(path, source)
    return results


def _native_action_findings(path: Path, source: str, native) -> list[str] | None:
    rows = native.get("action_findings") if native is not None else None
    if not isinstance(rows, list):
        return None
    limit = source.count("\n") + 1
    if not all(isinstance(row, list) and len(row) == 2 and all(type(value) is int for value in row)
               and 1 <= row[0] <= limit and 0 <= row[1] < len(_ACTION_REASONS) for row in rows):
        return None
    return sorted({_format_action_finding(path, line, _ACTION_REASONS[kind]) for line, kind in rows})


def _format_action_finding(path: Path, line: int, reason: str) -> str:
    return (f"{path}:{line}: Android action boundary: {reason} in Compose; "
            "send a typed Action to ViewModel, let it invoke data/effect ports. "
            "Only consume ViewModel effects in the lifecycle UI host.")


def _kotlin_code_for_review(source: str, native):
    masked = native.get("code") if native is not None else None
    if not isinstance(masked, str) or len(masked) != len(source):
        return _normalize_aliases(_mask_kotlin_literals(source)), None, None, None, None
    if native.get("aliases_normalized") is True:
        code = native.get("normalized_code", masked)
        if not isinstance(code, str):
            return _normalize_aliases(masked), None, None, None, None
        bodies = native.get("bodies")
    else:
        code = _normalize_aliases(masked)
        bodies = native.get("bodies") if masked == code else None
    if not isinstance(bodies, list) or not all(
        isinstance(span, list) and len(span) == 3 and all(type(offset) is int for offset in span)
        and 0 <= span[0] < span[1] < span[2] <= len(code) for span in bodies
    ):
        return code, None, None, None, None
    scopes = native.get("callback_scopes")
    if not isinstance(scopes, list) or len(scopes) != len(bodies) or not all(
        _valid_callback_scopes(row, end - start) for row, (_, start, end) in zip(scopes, bodies)
    ):
        scopes = None
    viewmodels = native.get("viewmodel_scopes")
    if not isinstance(viewmodels, list) or len(viewmodels) != len(bodies) or not all(
        _valid_viewmodel_scopes(row, end - start) for row, (_, start, end) in zip(viewmodels, bodies)
    ):
        viewmodels = None
    findings = native.get("source_findings")
    if not isinstance(findings, list) or len(findings) != len(bodies) or not all(
        _valid_source_findings(row, end - start) for row, (_, start, end) in zip(findings, bodies)
    ):
        findings = None
    return code, bodies, scopes, viewmodels, findings


def _valid_source_findings(row, length: int) -> bool:
    return isinstance(row, list) and len(row) == 2 and all(
        isinstance(group, list) and all(type(index) is int and 0 <= index < length for index in group)
        for group in row
    )


def _valid_callback_scopes(row, length: int) -> bool:
    return isinstance(row, list) and len(row) == 2 and all(_valid_regions(group, length) for group in row)


def _valid_viewmodel_scopes(row, length: int) -> bool:
    return (
        isinstance(row, dict) and isinstance(row.get("names"), list)
        and all(isinstance(name, str) and re.fullmatch(r"\w+", name) for name in row["names"])
        and _valid_regions(row.get("collectors"), length)
    )


def _valid_regions(group, length: int) -> bool:
    return isinstance(group, list) and all(
        isinstance(span, list) and len(span) == 2
        and all(type(offset) is int for offset in span) and 0 <= span[0] < span[1] <= length
        for span in group
    )


def _normalize_aliases(code: str) -> str:
    for original, alias in re.findall(r"import\s+([\w.]+)\s+as\s+(\w+)", code):
        if original == "androidx.compose.runtime.Composable":
            code = re.sub(r"@" + re.escape(alias) + r"\b", "@Composable", code)
        elif re.search(r"(?:RouteEvent|NavigationEvent|NoticeEffect)(?:\.|$)", original):
            code = re.sub(r"\b" + re.escape(alias) + r"\b", original, code)
    return code


def _mask_kotlin_literals(source: str) -> str:
    """Blank comments and literal text while preserving offsets and newlines."""
    chars = list(source)
    index = 0
    while index < len(source):
        start = index
        if source.startswith("//", index):
            end = source.find("\n", index)
            index = len(source) if end < 0 else end
        elif source.startswith("/*", index):
            index += 2
            depth = 1
            while index < len(source) and depth:
                if source.startswith("/*", index):
                    depth += 1
                    index += 2
                elif source.startswith("*/", index):
                    depth -= 1
                    index += 2
                else:
                    index += 1
        elif source.startswith('"""', index):
            end = source.find('"""', index + 3)
            index = len(source) if end < 0 else end + 3
        elif source[index] in "\"'":
            quote = source[index]
            index += 1
            while index < len(source):
                if source[index] == "\\":
                    index += 2
                elif source[index] == quote:
                    index += 1
                    break
                else:
                    index += 1
        else:
            index += 1
            continue
        for position in range(start, min(index, len(source))):
            if chars[position] != "\n":
                chars[position] = " "
    return "".join(chars)
