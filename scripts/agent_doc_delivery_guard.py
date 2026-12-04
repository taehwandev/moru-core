"""Token-saving guards for required-doc delivery: scratch-path short-circuit and content-hash dedupe.

Owner: non-project scratch edit detection and payload hash deduplication for doc delivery.
Allowed imports: Python standard library only.
Forbidden imports: network, provider SDKs, git subprocesses.
Callers/tests: `agent_required_doc_delivery.delivery_text`, `tests/test_doc_delivery_hash_skip.py`.
Verification: `python3 -m unittest tests.test_doc_delivery_hash_skip`.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

_SCRATCH_MARKERS = (
    "/.gemini/antigravity-cli/brain/",
    "/scratch/",
    "/tmp/",
    "/private/tmp/",
    "/var/folders/",
)


def _resolved_project_root(evidence: Path) -> Path | None:
    try:
        data = json.loads(evidence.read_text(encoding="utf-8"))
        raw = data.get("project")
        if isinstance(raw, str) and raw.strip():
            return Path(raw).expanduser().resolve()
    except (OSError, ValueError, TypeError):
        return None
    return None


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root)
        return True
    except (OSError, ValueError):
        return False


def is_non_project_scratch_edit(edited: list[Path], evidence: Path) -> bool:
    """Return True when every edited path is a temporary/scratch file outside the run's project."""
    if not edited:
        return False
    project_root = _resolved_project_root(evidence)
    for raw_path in edited:
        if project_root is not None and _is_under(raw_path, project_root):
            return False
        posix = raw_path.as_posix()
        if not any(marker in posix for marker in _SCRATCH_MARKERS):
            return False
    return True


def payload_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def hash_state_path(marker: Path) -> Path:
    return marker.with_name("required-docs-payload-hash.json")


def dedupe_delivery_payload(
    marker: Path,
    rendered: str,
    *,
    compacted: bool = False,
    had_previous: bool = True,
) -> str:
    """Suppress byte-identical doc re-injections in the same run to preserve prompt cache prefixes."""
    if not rendered:
        return ""
    digest = payload_sha256(rendered)
    state_file = hash_state_path(marker)
    previous = ""
    if had_previous:
        try:
            if state_file.exists():
                data = json.loads(state_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    previous = str(data.get("payload_sha256") or "")
        except (OSError, ValueError):
            previous = ""

    if previous and previous == digest:
        if compacted:
            return f"Moru required docs unchanged since prior delivery (sha256: {digest[:12]})."
        return ""

    try:
        state_file.write_text(
            json.dumps({"payload_sha256": digest}, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError:
        pass
    return rendered
