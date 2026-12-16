"""Bounded private native JSON transport, with no policy or fallback algorithms.

Owner: NativeProbe. Allowed: stdlib and caller-owned output streams. Forbidden:
opening state/config files, installers, model calls and decision rules. Callers/tests: completion and registry adapters;
test_native_completion and test_native_registry_read verify real protocols.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
from typing import BinaryIO

_REAL_SUBPROCESS_RUN = subprocess.run
_PURE_READ_OPERATIONS = frozenset({
    ("--workflow-query-probe", "surface-rules-schema"),
    ("--workflow-query-probe", "doc-first-seen"),
    ("--workflow-query-probe", "doc-modal-digest"),
    ("--workflow-query-probe", "doc-graph-required-rows"),
})
_READ_MEMO: dict[tuple, dict] = {}
_READ_MEMO_MAX = 128


def _file_stat_stamp(path: Path) -> tuple | str | None:
    try:
        st = os.stat(path)
        return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return None


def _read_memo_key(protocol: str, operation: str, payload: dict) -> tuple | None:
    if subprocess.run is not _REAL_SUBPROCESS_RUN:
        return None
    if (protocol, operation) in _PURE_READ_OPERATIONS:
        try:
            return (protocol, operation, json.dumps(payload, sort_keys=True, ensure_ascii=True, allow_nan=False))
        except (TypeError, ValueError):
            return None
    if (protocol, operation) == ("--registry-read-probe", "bindings"):
        state_dir = payload.get("state_dir")
        if not isinstance(state_dir, str) or not state_dir:
            return None
        stamp = _file_stat_stamp(Path(state_dir) / "run-registry.json")
        if stamp is None:
            return None
        try:
            return (protocol, operation, stamp, json.dumps(payload, sort_keys=True, ensure_ascii=True, allow_nan=False))
        except (TypeError, ValueError):
            return None
    return None


_WRITE_FAILURES = {
    ("--setup-probe", "codex-status-line-apply"): "native Codex statusline apply outcome could not be determined",
    ("--completion-probe", "live-web-edit-append"): "native live-web edit append outcome could not be determined",
    ("--completion-probe", "live-web-edit-record"): "native live-web edit record outcome could not be determined",
    ("--completion-probe", "live-web-edit-hook"): "native live-web edit hook outcome could not be determined",
    ("--completion-probe", "path-claim-write"): "native path claim write outcome could not be determined",
    ("--completion-probe", "path-claim-write-batch"): "native path claim batch outcome could not be determined",
    ("--completion-probe", "path-claim-release"): "native path claim release outcome could not be determined",
    ("--completion-probe", "path-claim-release-selected"): "native path claim release outcome could not be determined",
    ("--completion-probe", "path-claim-expire"): "native path claim expiry outcome could not be determined",
    ("--completion-probe", "path-claim-expire-batch"): "native path claim expiry outcome could not be determined",
    ("--completion-probe", "lesson-compaction-apply"): "native lesson compaction outcome could not be determined",
    ("--completion-probe", "lesson-compaction-mark-stale"): "native lesson stale marking outcome could not be determined",
    ("--completion-probe", "lesson-compaction-write-batch"): "native lesson compaction batch outcome could not be determined",
    ("--completion-probe", "capsule-refresh"): "native execution capsule refresh outcome could not be determined",
    ("--completion-probe", "capsule-replace"): "native execution capsule replacement outcome could not be determined",
    ("--completion-probe", "hq-decision-cli"): "native HQ report replacement outcome could not be determined",
    ("--completion-probe", "hq-report-replace"): "native HQ report replacement outcome could not be determined",
    ("--completion-probe", "pending-publication-replace"): "native receipt replacement outcome could not be determined",
    ("--doc-transcript-probe", "write-marker"): "native delivery marker outcome could not be determined",
    ("--doc-transcript-probe", "agy-redelivery"): "native redelivery outcome could not be determined",
    ("--doc-transcript-probe", "agy-prepared-delivery"): "native prepared delivery outcome could not be determined",
    ("--decision-cache-probe", "write-cached-file"): "native decision cache write outcome could not be determined",
    ("--review-packet-probe", "write-output"): "native review packet write outcome could not be determined",
    ("--completion-probe", "review-journal-update"): "native review journal update outcome could not be determined",
}


def _process_environment(protocol, operation):
    env = {**os.environ, "MORU_HOME": str(Path(__file__).resolve().parents[2])}
    hq_decision_cli = (protocol, operation) == ("--completion-probe", "hq-decision-cli")
    isolated_completion = protocol == "--completion-probe" and operation in {
        "finish-console-report", "finish-friction-report", "hq-finish-from-signals",
        "input-normalizer-intent-slug", "input-normalizer-decision-source-alias",
        "review-doc-frontmatter-batch", "review-doc-path-roles", "review-doc-frontmatter", "review-attestation-shape", "review-attestation-inputs", "review-findings-normalize", "review-findings-summary", "review-commit-range-parse", "review-commit-range-classify", "review-generated-attrs-eval", "review-integration-reuse-match", "review-doc-link-scan", "review-doc-orphan-scan", "review-boundary-policy", "review-journal-binding", "review-journal-update", "review-acp-setup-validate", "review-acp-turn-verdict", "review-hook-input-policy", "review-hook-scope-policy", "review-hook-verdict-details", "review-purpose-owner-findings", "review-purpose-package-roles", "review-packet-contracts-plan", "review-packet-context-plan", "review-structure-policy-resolve", "review-structure-path-batch", "review-structure-preview-advisory", "review-subject-check",
        "structure-declaration-batch",
        "app-worker-available", "managed-worker-launcher", "managed-worker-raw-cli",
        "skill-backlog-summary", "stage-timing-json", "handoff-timing-count",
        "org-status-report", "agent-entry-report",
        "status-trend-snapshot",
        "workspace-project-manifest",
        "doctor-project-checks",
        "marketing-funnel-stage", "marketing-bot-score",
        "marketing-copy-claims", "marketing-keyword-templates",
        "marketing-profile-ledger",
        "grok-session-totals", "grok-cached-windows", "grok-limit-marker",
        "grok-setup-keep-statusline", "grok-setup-table-conflict",
        "grok-window-display", "grok-statusline-batch",
        "dispatch-packet-status", "dispatch-recovery-message", "dispatch-preview-summary",
        "dispatch-plan-validate",
        "dispatch-verification-classify", "dispatch-verification-spec", "dispatch-verification-plan", "dispatch-verification-verdict",
        "parallel-plan-validate", "runtime-adapter-validate", "runtime-adapter-catalog-validate",
        "route-policy-batch",
        "finish-ambiguity-evidence", "finish-alignment-evidence", "finish-gate-guard-validate", "finish-gate-doc-validate", "finish-gate-learning-validate", "finish-gate-policy-batch", "finish-retrospective-default-plan", "finish-status-read", "finish-gate-evidence", "finish-doc-gate-validate", "finish-test-gate-validate", "finish-doc-target-check", "finish-doc-required-updates", "finish-context-nudge", "finish-final-signals", "finish-non-git-audit-report", "finish-review-validation-record", "finish-request-intake-check", "finish-grill-me-check", "finish-readonly-and-vibeguard", "finish-gate-bindings-check",
        "page-verify-basic-results", "page-verify-floor-results", "page-verify-normalize-verdicts",
        "page-verify-basic-round",
        "page-verify-settle-input-items", "page-verify-combine-verdicts",
        "page-verify-citation-flags", "page-verify-blocking-flags",
        "page-verify-screenshot-sample", "page-verify-evidence-view",
        "page-verify-timeline-text", "page-verify-code-citation-flags",
        "page-verify-checklist-items", "page-verify-observer-error",
        "page-verify-answers", "page-verify-shell-scope", "page-verify-output",
        "page-verify-failure-lines", "page-verify-menu-coverage", "page-verify-pointer-occlusion",
        "page-verify-unverified-plan",
        "page-verify-effect-summary",
        "live-device-status-snapshot", "live-device-check-selection",
        "maintenance-report", "maintenance-retention-counts",
        "lab-continuation-task",
        "page-verify-source-packet", "page-verify-step-text", "page-verify-result-table",
        "page-verify-project-fingerprint",
        "exhaustive-worktree-porcelain", "exhaustive-merged-branches", "exhaustive-manifest-batch",
        "loop-enrollment-config", "loop-unittest-observation",
        "loop-verify-scope", "loop-verify-restored",
        "loop-verify-candidate", "loop-frozen-verifier-selection",
        "unittest-discovery-validate", "unittest-named-validate", "unittest-selection-encode", "verification-target-resolve", "verification-target-changed", "verification-hook-receipt-eval",
        "loop-double-scan-consistency", "repair-command-eligibility",
        "observed-test-shell-chain", "observed-test-diagnostic", "observed-test-promotion",
        "verification-receipt-selection", "verification-receipt-binding", "repair-receipt-validate",
        "repair-target-owner", "active-verify-batch", "evidence-reference-freshness",
        "next-verification-targets", "observed-test-claude-record", "observed-test-enforce-plan",
        "repair-verification-plan", "next-verification-advice",
        "skill-catalog-canonical", "skill-catalog-doc-paths",
        "skill-curator-latest-gaps", "skill-curator-recurrence",
        "skill-history-first", "skill-history-current", "skill-history-order",
        "skill-history-count", "skill-history-curate", "skill-history-newest",
        "skill-history-expired", "skill-history-retained",
        "lesson-repair-selection",
        "hq-delegation-status",
        "hq-decision-cli", "figma-summary-schema", "figma-target", "figma-plan", "figma-bundle-manifest", "figma-bundle-prepare", "figma-smoke-analysis", "figma-smoke-frames", "figma-smoke-verdict", "figma-smoke-result", "figma-smoke-file-result",
        "figma-prototype-interactions", "figma-variables", "figma-component-catalog",
        "figma-component-blueprints", "figma-referenced-styles",
        "figma-asset-candidates", "figma-asset-inventory",
        "figma-asset-signature", "figma-retry-delay", "figma-render-node-id",
        "figma-screen-dimensions", "figma-layout-metrics", "figma-layout-nodes", "figma-visibility-inventory",
        "figma-text-styles", "figma-text-runs",
        "figma-paint-candidates",
        "figma-named-fill", "figma-named-text", "figma-named-effect",
        "figma-nodes-partition", "figma-render-cap",
        "figma-flow-admission", "figma-flow-frontier",
        "figma-render-response", "figma-render-warnings", "figma-frame-eligibility", "figma-style-missing",
        "figma-render-group", "figma-render-fallbacks", "figma-render-propagate",
        "figma-flow-tree", "figma-flow-edges", "figma-bundle-projection",
    }
    isolated_setup = protocol == "--setup-probe" and operation in {
        "managed-marker-decision", "workflow-profile-diff", "scheduler-health",
    }
    isolated_workflow_query = protocol == "--workflow-query-probe" and operation in {
        "markdown-validation-batch", "surface-rules-schema",
        "raw-document-refs",
        "doc-graph-required-walk",
        "doc-graph-required-rows", "catalog-supported-values", "catalog-inferred-concern-note",
        "path-inventory", "project-walk-paths", "wikimap-index-signature", "doc-graph-cache-key",
        "guided-sections-markdown", "kmp-project-nested-layout",
        "guidance-node-anatomy-batch",
        "guidance-node-validation",
        "project-signal-candidates",
        "extract-offline-files",
        "doc-entrypoint-corpus",
        "doc-guidance-batch",
        "route-initial-contracts",
    }
    isolated_registry = protocol == "--registry-read-probe" and operation in {
        "lesson-summary-records", "lesson-summary-group", "lesson-candidate-snapshot",
        "lesson-inbox-summary", "skill-retention-summary",
    }
    isolated_memory = protocol == "--memory-probe" and operation in {
        "shared-bucket-recall", "experience-evaluate", "experience-report",
    }
    isolated_cards = (protocol, operation) == ("--cards-probe", "resume-menu")
    if (
        isolated_completion or isolated_setup or isolated_workflow_query
        or isolated_registry or isolated_memory or isolated_cards or protocol == "--review-packet-probe"
        or (protocol, operation) == ("--decision-cache-probe", "encode-request")
        or (protocol, operation) == ("--registry-read-probe", "completed-session-evidence")
    ):
        # Keep source and environment guard inputs but omit ambient credentials.
        python_env = {"PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX", "PYTHONUTF8"}
        if any(key.startswith(("PYTHON", "_PYTHON")) and key not in python_env for key in env):
            return None
        allowed = python_env | {"HOME", "MORU_HOME", "MORU_STATE_HOME", "CLAUDE_PROJECT_DIR", "CODEX_PROJECT_DIR"}
        if hq_decision_cli:
            allowed.update(("MORU_HQ_RUN_ID", "MORU_HQ_PROJECT_ID", "MORU_HQ_TASK_ID", "MORU_HQ_OPERATOR_LABEL"))
        return {key: value for key, value in env.items() if key in allowed}
    if protocol == "--decision-cache-probe":
        env.pop("OPENROUTER_API_KEY", None)
    return env


class NativeProbe:
    @staticmethod
    def available() -> bool:
        return (os.environ.get("MORU_LAUNCHER_BACKEND") != "python"
                and (Path.home() / ".moru/bin/moru-hook-native").is_file())

    @staticmethod
    def request(
        protocol: str, operation: str, payload: dict, *, verified_launcher: Path | None = None,
    ) -> dict | None:
        if protocol not in {"--dispatch-context-probe", "--completion-probe", "--registry-read-probe", "--overhead-probe", "--cards-probe", "--doc-transcript-probe", "--memory-probe", "--setup-probe", "--workflow-query-probe", "--decision-cache-probe", "--review-packet-probe"}:
            return None
        if verified_launcher is not None and (protocol, operation) != ("--completion-probe", "doctor-launcher"):
            return None
        write_failure = _WRITE_FAILURES.get((protocol, operation))
        memo_key = None if (write_failure or verified_launcher is not None) else _read_memo_key(protocol, operation, payload)
        if memo_key is not None and memo_key in _READ_MEMO:
            return copy.deepcopy(_READ_MEMO[memo_key])
        done = NativeProbe._invoke(protocol, operation, payload, subprocess.PIPE,
                                  write_failure=write_failure, verified_launcher=verified_launcher)
        if done is None:
            return None
        result = NativeProbe._result(done.stdout)
        if result is None and write_failure:
            raise OSError(write_failure)
        if memo_key is not None and result is not None:
            if len(_READ_MEMO) >= _READ_MEMO_MAX:
                _READ_MEMO.clear()
            _READ_MEMO[memo_key] = copy.deepcopy(result)
        return result

    @staticmethod
    def snapshot_review_source(source: BinaryIO) -> dict | None:
        done = NativeProbe._invoke("--review-packet-probe", "snapshot", None, subprocess.PIPE,
                                   source=source)
        return None if done is None else NativeProbe._result(done.stdout)

    @staticmethod
    def snapshot_review_blob(data: bytes) -> dict | None:
        done = NativeProbe._invoke("--review-packet-probe", "snapshot-blob", data, subprocess.PIPE)
        return None if done is None else NativeProbe._result(done.stdout)

    @staticmethod
    def _result(output: bytes) -> dict | None:
        try:
            if len(output) <= 1024 * 1024:
                value = json.loads(output)
                if (isinstance(value, dict) and set(value) == {"schema_version", "result"}
                        and type(value["schema_version"]) is int and value["schema_version"] == 1
                        and isinstance(value["result"], dict)):
                    return value["result"]
        except (ValueError, TypeError):
            pass
        return None

    @staticmethod
    def encode_loop_state(payload: dict, output: BinaryIO) -> bool:
        return NativeProbe._invoke("--completion-probe", "loop-state-encode", payload, output) is not None

    @staticmethod
    def encode_publication_receipt(payload: dict, output: BinaryIO) -> bool:
        return NativeProbe._invoke("--completion-probe", "pending-publication-encode", payload, output) is not None

    @staticmethod
    def _invoke(protocol: str, operation: str, payload: dict | bytes | None, stdout, *,
                write_failure: str | None = None,
                verified_launcher: Path | None = None,
                source: BinaryIO | None = None) -> subprocess.CompletedProcess | None:
        if os.environ.get("MORU_LAUNCHER_BACKEND") == "python":
            return None
        if verified_launcher is None and not NativeProbe.available():
            return None
        entry = Path.home() / ".moru/bin/moru-hook"
        executable = verified_launcher if verified_launcher is not None else entry.with_name("moru-hook-native")
        if source is None:
            try:
                if (protocol, operation) == ("--review-packet-probe", "snapshot-blob") and type(payload) is bytes:
                    raw = payload
                else:
                    raw = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode()
            except (ValueError, TypeError):
                return None
            if len(raw) > 1024 * 1024:
                return None
            stdin = {"input": raw}
        else:
            stdin = {"stdin": source}
        env = _process_environment(protocol, operation)
        if env is None:
            return None
        try:
            done = subprocess.run([str(executable), str(entry), protocol, operation],
                                  stdout=stdout, stderr=subprocess.PIPE, timeout=10, env=env, **stdin)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
            if write_failure:
                raise OSError(write_failure) from None
            return None
        if done.returncode == 0 and not done.stderr:
            return done
        if write_failure and (done.returncode, done.stdout, done.stderr) != (125, b"", b""):
            raise OSError(write_failure)
        return None
