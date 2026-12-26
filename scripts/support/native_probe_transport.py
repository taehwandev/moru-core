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
    ("--workflow-query-probe", "doc-manifest-resolution"),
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


_ISOLATED_COMPLETION_OPERATIONS = frozenset({
    "active-verify-batch", "agent-entry-cli-policy", "agent-entry-discovery-policy",
    "agent-entry-manifest-assemble", "agent-entry-report", "agent-entry-runtime-launch",
    "agent-entry-source-plan",
    "agent-entry-text-result",
    "agy-delivery-order",
    "agy-delivery-reuse",
    "agent-entry-scope-policy", "agent-entry-target-scope", "agy-delivery-runs",
    "agy-stop-request",
    "agy-pretool-response",
    "agy-inflight", "agy-invocation-context", "agy-pretool-plan",
    "agy-statusline-draw",
    "agy-statusline-output",
    "agy-statusline-cli-policy", "agy-statusline-merge-policy", "agy-statusline-render-policy",
    "android-manifest-delegation-policy", "android-manifest-drift-report",
    "android-manifest-inventory",
    "android-manifest-filter-policy", "android-manifest-output", "app-worker-available",
    "app-worker-parse-output", "app-worker-pick-id", "app-worker-plan-command",
    "app-worker-start-result",
    "app-worker-cli-response",
    "app-worker-validate-start", "aux-worktree-cli-policy", "aux-worktree-cwd-policy",
    "aux-worktree-archive-select",
    "aux-worktree-guard-policy", "aux-worktree-inspection", "aux-worktree-owner-policy",
    "behavior-eval-cli-parse", "behavior-eval-grade-trace",
    "behavior-eval-matrix",
    "behavior-eval-output",
    "behavior-eval-project-report", "behavior-eval-validate-rubric",
    "behavior-trace-cli-parse", "behavior-trace-normalize-export",
    "behavior-trace-outcome",
    "behavior-trace-render",
    "behavior-trace-privacy-guard", "behavior-trace-validate-journal",
    "bg-worker-resume-turn",
    "bg-worker-runner-failure",
    "bg-worker-start-plan",
    "bg-worker-child-env", "bg-worker-parse-stream", "bg-worker-resume-command",
    "bg-worker-turn-summary",
    "build-runtime-probe-sequence",
    "build-runtime-publication-plan",
    "build-runtime-preflight-plan", "build-runtime-receipt-project", "build-runtime-source-inputs",
    "capsule-binding-checks", "capsule-doc-receipt-policy", "capsule-outbound-policy",
    "capsule-policy-cli-parse", "capsule-refresh-policy", "capsule-snapshot",
    "capsule-state-policy", "capsule-validate-full",
    "capsule-validate-preflight-snapshot", "capsule-validate-source-docs",
    "capsule-check-report",
    "capsule-identity-drift",
    "capsule-workspace-doc-policy", "capsule-worktree-policy", "device-mcp-cli-parse",
    "device-mcp-install-plan", "device-mcp-registration", "device-mcp-spec-validate",
    "device-mcp-registration-plan",
    "device-mcp-ensure", "device-mcp-status-policy",
    "claude-prompt-continuity-policy", "claude-prompt-idle", "claude-prompt-quota-decision",
    "claude-prompt-sibling-index",
    "claude-prompt-delivery",
    "claude-prompt-request-policy", "claude-statusline-cli-policy", "claude-statusline-merge-policy",
    "claude-stop-edit-reason",
    "claude-stop-projects",
    "claude-statusline-render-policy", "claude-stop-context", "codex-operator-review-evaluate",
    "codex-lookup-recovery",
    "codex-operator-input",
    "codex-operator-review-prepare", "codex-operator-review-resolve", "codex-pretool-git-hazard",
    "codex-statusline-append",
    "codex-statusline-insert",
    "codex-transcript-escapes",
    "codex-workdir-selection",
    "claude-statusline-output",
    "claude-statusline-quota",
    "claude-stop-continuation",
    "codex-pretool-auto-start",
    "codex-pretool-scope-firewall", "codex-pretool-verdict-shape", "codex-statusline-cli-report",
    "codex-stop-closeout",
    "codex-stop-retry",
    "codex-statusline-merge-policy", "codex-statusline-setup-plan", "codex-stop-context",
    "codex-stop-continuation", "codex-stop-verdict",
    "context-budget-measure", "context-budget-parse-usage", "context-budget-summary",
    "context-bundle-term-weights",
    "context-bundle-selection",
    "context-budget-preview",
    "context-budget-truncate-plan", "context-bundle-budget-policy", "context-bundle-cli-parse",
    "context-bundle-terms-policy", "context-bundle-validate-bundle", "continuation-hook-event",
    "continuation-edit-identity",
    "continuation-resume-brief",
    "continuation-resume-outcome",
    "continuation-unresumed-context", "dispatch-capability-validate", "dispatch-cli-isolation",
    "dispatch-guardian-outcome-classify", "dispatch-guardian-ownership-check",
    "dispatch-launch-evidence",
    "dispatch-guardian-profile-validate", "dispatch-guardian-replay-check", "dispatch-launch-admit",
    "dispatch-packet-decision",
    "dispatch-guardian-launch-plan",
    "dispatch-launch-outputs",
    "dispatch-manifest-argv",
    "dispatch-manifest-validate", "dispatch-packet-status", "dispatch-parent-route-reuse",
    "dispatch-plan-validate", "dispatch-preview-summary",
    "dispatch-recovery-message", "dispatch-retry-decision", "dispatch-select-work-kind",
    "dispatch-verification-classify",
    "dispatch-verification-plan", "dispatch-verification-spec", "dispatch-verification-verdict",
    "dispatch-worker-env", "doctor-cli-args", "doctor-health-classify",
    "doctor-permission-expand", "doctor-project-checks", "doctor-remediation-policy",
    "doctor-check-admission",
    "doctor-fact-recovery",
    "doctor-state-policy", "doctor-validation-policy", "evidence-reference-freshness",
    "exhaustive-completion-report", "exhaustive-manifest-batch", "exhaustive-merged-branches",
    "exhaustive-reconcile-manifest", "exhaustive-record-policy", "exhaustive-request-classify",
    "exhaustive-branch-candidates",
    "exhaustive-remaining-plan",
    "exhaustive-worktree-porcelain",
    "experience-eval-differences",
    "experience-eval-totals",
    "experience-eval-classify-report", "experience-eval-cli-parse",
    "experience-eval-validate-observation", "experience-eval-validate-report-packet",
    "figma-api-download-guard", "figma-api-url-guard",
    "figma-asset-candidates", "figma-asset-inventory", "figma-asset-signature",
    "figma-bundle-manifest", "figma-bundle-output-policy", "figma-bundle-prepare", "figma-bundle-projection",
    "figma-fallback-assets",
    "figma-asset-bindings",
    "figma-cli-validate-args", "figma-component-blueprints", "figma-component-catalog", "figma-flow-admission",
    "figma-flow-edges", "figma-flow-frontier", "figma-flow-tree", "figma-frame-eligibility",
    "figma-layout-metrics", "figma-layout-nodes", "figma-named-effect", "figma-named-fill",
    "figma-named-text", "figma-nodes-partition", "figma-paint-candidates", "figma-plan",
    "figma-prototype-interactions", "figma-referenced-styles", "figma-render-cap",
    "figma-render-fallbacks", "figma-render-group", "figma-render-node-id", "figma-render-propagate",
    "figma-render-response", "figma-render-warnings", "figma-retry-delay", "figma-screen-dimensions",
    "figma-smoke-analysis", "figma-smoke-cli-plan", "figma-smoke-coverage-policy",
    "figma-smoke-frame-list",
    "figma-smoke-receipt",
    "figma-smoke-file-result", "figma-smoke-frames", "figma-smoke-report-policy",
    "figma-smoke-result", "figma-smoke-verdict", "figma-style-missing", "figma-summary-schema", "figma-target",
    "figma-text-runs", "figma-text-styles",
    "figma-recovery-report",
    "figma-validation-output",
    "figma-validate-classify-problems", "figma-validate-cli-policy", "figma-validate-coverage-metrics",
    "figma-variables", "figma-visibility-inventory",
    "finish-alignment-evidence", "finish-ambiguity-evidence", "finish-console-report",
    "finish-context-nudge", "finish-doc-gate-validate", "finish-doc-required-updates",
    "finish-drift-receipts", "finish-exempt-route", "finish-failure-plan",
    "finish-skill-followup",
    "finish-doc-target-check", "finish-final-plan", "finish-final-signals", "finish-friction-report",
    "finish-reconcile-signals",
    "finish-gate-bindings-check", "finish-gate-doc-validate", "finish-gate-evidence",
    "finish-gate-guard-validate", "finish-gate-learning-validate", "finish-gate-policy-batch",
    "finish-grill-me-check", "finish-no-change-exemption", "finish-non-git-audit-report",
    "finish-pending-verification",
    "finish-read-only-mode", "finish-readonly-and-vibeguard", "finish-request-intake-check",
    "finish-retrospective-decision", "finish-retrospective-default-plan",
    "finish-review-freshness",
    "finish-review-validation-record", "finish-status-classify", "finish-status-cli-parse",
    "finish-status-early",
    "finish-status-project",
    "finish-status-read", "finish-status-select-run", "finish-test-gate-validate",
    "finish-required-signals",
    "finish-worker-boundary",
    "grok-cached-windows", "grok-hook-event-classify", "grok-hook-tool-map",
    "grok-pretool-response",
    "grok-hook-verdict-policy", "grok-limit-marker", "grok-session-totals",
    "grok-setup-keep-statusline", "grok-setup-table-conflict", "grok-statusline-batch",
    "grok-refresh-line",
    "grok-refresh-session",
    "grok-statusline-render-policy", "grok-statusline-segment-policy", "grok-statusline-setup-plan",
    "gate-record-template", "grok-pretool-fields", "grok-window-display",
    "hook-checkpoint-policy", "hook-closeout-gates", "hook-compact-start-effects", "hook-failure-policy",
    "hook-gate-field-summary",
    "hook-gate-records", "hook-gate-validation", "hook-preflight-options", "hook-resume-policy", "hook-review-attestation-projection",
    "hook-review-guidance-policy", "hook-review-prerequisites", "hook-review-scope-rules", "hook-skill-feedback-policy",
    "hook-skill-maintenance-policy", "hook-skill-state-policy", "hook-transfer-cancel-policy",
    "hook-validate-args", "hook-worker-boundary",
    "handoff-timing-count", "hq-archive-classify-eligibility", "hq-archive-cli-validate",
    "hq-archive-closure", "hq-archive-index-plan", "hq-archive-project-report",
    "hq-archive-subrequest-links",
    "hq-archive-subrequest-groups",
    "hq-decision-cli", "hq-delegation-status", "hq-finish-from-signals",
    "hq-report-option-budget",
    "hq-report-successful-gates",
    "hq-report-cli-validate", "hq-report-normalize-fields", "hq-report-overwrite-guard",
    "hq-report-validate-envelope", "hq-sub-run-keep-exclusions",
    "incremental-scope-hashes", "incremental-scope-verify", "input-normalizer-decision-source-alias",
    "input-normalizer-intent-slug",
    "judge-archive-layouts",
    "judge-service-cli-parse", "judge-service-envelope", "judge-service-request-guard",
    "judge-service-response-policy", "judge-service-state-policy",
    "lab-worker-eligibility",
    "lab-worker-wait-action",
    "lab-continuation-task", "lab-worker-context-policy", "lab-worker-launch-argv",
    "lab-worker-open-report", "lab-worker-reuse-rank", "lab-worker-turn-policy",
    "lesson-compaction-format-report",
    "lesson-compaction-timeline",
    "lesson-compaction-plan",
    "lesson-compaction-validate-report", "lesson-compaction-validate-resume",
    "lesson-compaction-write-receipt", "lesson-repair-selection",
    "kotlin-literal-mask", "structure-action-delta",
    "live-device-active",
    "live-device-ready-selection",
    "live-device-arm-policy", "live-device-check-selection", "live-device-cli-parse",
    "live-device-describe-policy", "live-device-outcome-policy", "live-device-status-snapshot",
    "loop-activity",
    "loop-attempt-totals",
    "loop-binding-admission",
    "loop-cli-policy", "loop-double-scan-consistency", "loop-enrollment-config",
    "loop-frozen-verifier-selection", "loop-state-transition", "loop-unittest-observation",
    "loop-verify-candidate", "loop-verify-restored", "loop-verify-scope",
    "mailbox-pending-results",
    "mailbox-status-totals",
    "mailbox-cli-format", "mailbox-dedupe-packets", "mailbox-delivery-claim-policy",
    "mailbox-delivery-policy", "mailbox-hook-cli-policy", "mailbox-hook-output-policy",
    "mailbox-hook-task-policy", "mailbox-packet-build", "mailbox-store-packet-validate",
    "maintenance-claim-expiry",
    "maintenance-scan-children",
    "mailbox-task-binding-policy", "maintenance-batch-summary", "maintenance-checkout-sweep-admit",
    "maintenance-cli-validate", "maintenance-delivery-retention-policy",
    "maintenance-registry-policy", "maintenance-report", "maintenance-retention-counts",
    "maintenance-retention-options", "maintenance-scheduler-policy",
    "maintenance-skill-retention-policy", "managed-worker-launcher", "managed-worker-raw-cli",
    "mailbox-hook-json",
    "marketing-stage-advice",
    "marketing-keyword-table",
    "marketing-allocation-policy", "marketing-bot-score", "marketing-cli-parse",
    "marketing-copy-claims", "marketing-diagnosis-policy", "marketing-funnel-stage",
    "marketing-keyword-templates", "marketing-profile-ledger", "marketing-report-policy",
    "memory-cli-guard", "memory-retire-policy", "memory-summary-notice",
    "retire-archives-discard",
    "retire-archives-preview-batches",
    "loop-input-paths",
    "memory-recall-window",
    "memory-scope-admission",
    "memory-scoped-recall",
    "memory-analysis-freshness",
    "retire-archives-classify-item", "retire-archives-cli-validate",
    "retire-archives-project-report", "retire-archives-runtime-proof",
    "retire-delivery-cli-validate", "retire-delivery-forge-remote-policy",
    "retire-delivery-byte-registration",
    "retire-delivery-plan",
    "retire-delivery-registered-checkout", "retire-delivery-validate-target",
    "muse-hook-gate-failure",
    "muse-gate-failure",
    "muse-hook-pretool-plan", "muse-hook-pretool-verdict", "muse-hook-stop-verdict",
    "mutation-check-spec-fields",
    "mutation-check-summary",
    "mutation-check-classify-report", "mutation-check-cli-parse",
    "mutation-check-plan-apply", "mutation-check-validate-spec",
    "native-bundle-cli-plan", "native-bundle-install-plan",
    "native-bundle-member",
    "native-bundle-pack-plan", "native-bundle-validate-manifest",
    "next-action-cli-gate-policy", "next-action-no-active", "next-action-porcelain-paths",
    "next-action-render-markdown", "next-action-step-decision",
    "next-owned-evidence",
    "next-binding-coverage",
    "next-runtime-identity-policy", "next-session-resolution-policy",
    "next-verification-advice",
    "next-verification-targets", "observed-test-claude-record", "observed-test-diagnostic",
    "observed-test-enforce-plan", "observed-test-promotion", "observed-test-shell-chain",
    "org-status-report", "os-status-cli-policy", "os-status-goal-schema",
    "os-status-goal-usage-policy", "os-status-long-run-row", "os-status-snapshot-rollup",
    "os-status-adapter-catalog",
    "os-status-long-runs",
    "os-status-snapshot-validate", "os-status-trend-helpers",
    "overhead-report-sample-order",
    "overhead-report-tool-ranking",
    "overhead-report-budget-classify", "overhead-report-cli-plan",
    "overhead-report-filter-candidates", "overhead-report-project-summary",
    "page-verify-answers", "page-verify-backend-policy", "page-verify-basic-results", "page-verify-basic-round",
    "page-verify-blocking-flags", "page-verify-checklist-items", "page-verify-citation-flags",
    "page-verify-cli-parse", "page-verify-code-citation-flags", "page-verify-combine-verdicts",
    "page-verify-large-round",
    "page-verify-round-outcomes",
    "page-verify-effect-record", "page-verify-effect-summary",
    "page-verify-evidence-view", "page-verify-failure-lines", "page-verify-floor-results",
    "page-verify-menu-coverage", "page-verify-normalize-verdicts", "page-verify-observer-error",
    "page-verify-output", "page-verify-pointer-occlusion", "page-verify-project-fingerprint",
    "page-verify-remote-url-guard", "page-verify-result-table", "page-verify-screenshot-sample", "page-verify-settle-input-items",
    "page-verify-shell-scope", "page-verify-source-packet", "page-verify-step-text",
    "page-verify-timeline-text", "page-verify-unverified-plan", "parallel-plan-validate",
    "path-claim-blockers",
    "path-claim-edit-target",
    "path-claim-cli-parse", "path-claim-lease-policy", "path-claim-overlap-classify",
    "path-claim-report-format",
    "pending-publication-admission-policy", "pending-publication-cli-validate",
    "pending-publication-closeout-policy", "pending-publication-external-block",
    "pending-publication-notice",
    "pending-publication-owed",
    "preflight-evidence-plan",
    "preflight-gate-outcome",
    "preflight-read-only-mode", "preflight-route-command", "preflight-worker-env",
    "preflight-worker-evidence",
    "pretool-start-read-only",
    "pretool-compile-paths",
    "pretool-bash-git-policy", "pretool-bash-readonly-policy", "pretool-bash-syntax-policy",
    "pretool-finish-readiness-policy", "pretool-publication-policy",
    "pretool-worktree-policy-eval", "pretool-worktree-policy-validate",
    "project-discover-cli-options",
    "project-discover-format-output", "project-discover-match-name",
    "project-discover-cli-roots",
    "project-discover-normalize-registry", "project-discover-rank-candidates",
    "react-rn-manifest-delegation-policy", "react-rn-manifest-provenance-policy",
    "react-rn-entry-checks",
    "react-rn-manifest-inventory",
    "react-rn-manifest-report-policy",
    "repair-command-eligibility", "repair-receipt-validate", "repair-target-owner",
    "review-acp-cancel-plan",
    "review-acp-setup-requests",
    "repair-verification-plan", "review-acp-cli-output", "review-acp-cli-validate",
    "review-acp-frame-policy", "review-acp-retry-cleanup", "review-acp-setup-validate",
    "review-acp-turn-verdict",
    "review-attestation-inputs", "review-attestation-shape", "review-boundary-policy",
    "review-commit-range-classify", "review-commit-range-parse", "review-doc-frontmatter",
    "review-doc-frontmatter-batch", "review-doc-link-scan", "review-doc-orphan-scan",
    "review-doc-path-roles", "review-findings-normalize", "review-findings-summary",
    "setup-hook-retention",
    "setup-bridge-cleanup-plan", "setup-cli-plan", "setup-codex-rules-plan",
    "setup-result-report",
    "setup-permissions-allow-plan", "shell-run-admission-plan", "shell-run-cli-validate",
    "shell-wait-outcome",
    "shell-run-exit-classify", "shell-run-label-validate",
    "shell-run-stop-admission",
    "review-generated-attrs-eval", "review-hook-input-policy", "review-hook-scope-policy",
    "review-hook-verdict-details", "review-integration-reuse-match", "review-journal-binding",
    "review-journal-update", "review-packet-cli-error", "review-packet-context-plan",
    "review-packet-contracts-plan", "review-packet-path-guard", "review-packet-validate-checks",
    "review-packet-diff-runs",
    "review-packet-priority",
    "review-packet-nested-lines", "review-packet-validate-inputs",
    "review-purpose-owner-findings", "review-purpose-package-roles", "review-structure-path-batch",
    "review-structure-policy-resolve", "review-structure-preview-advisory", "review-subject-check",
    "route-policy-batch", "runs-prune-apply-guard", "runs-prune-classify",
    "runs-prune-finished-order",
    "runs-prune-report-reads",
    "runs-prune-cli-parse", "runs-prune-report-format", "runtime-adapter-catalog-validate",
    "claude-scope-denial",
    "claude-scope-prefix",
    "runtime-adapter-validate", "scope-firewall-verdicts",
    "skill-delivery-recurrence",
    "skill-delivery-state",
    "skill-bundle-candidates",
    "skill-backlog-summary", "skill-bundle-cli-parse", "skill-bundle-manifest", "skill-bundle-report-policy",
    "skill-bundle-validate-plan", "skill-catalog-canonical", "skill-catalog-doc-paths",
    "skill-curator-latest-gaps", "skill-curator-recurrence", "skill-history-count",
    "skill-history-curate", "skill-history-current", "skill-history-expired", "skill-history-first",
    "skill-history-newest", "skill-history-order", "skill-history-retained",
    "smoke-checks-cli-parse", "smoke-checks-eval-assertion",
    "smoke-hook-command",
    "smoke-checks-suite-outcome",
    "smoke-checks-project-report", "smoke-checks-validate-fixture",
    "stable-launcher-alias-policy", "stable-launcher-install-plan", "stable-launcher-root-guard",
    "stable-launcher-preview",
    "stable-launcher-status",
    "stage-timing-json",
    "status-trend-metadata", "status-trend-snapshot",
    "structure-block-candidates",
    "structure-deletion-selection",
    "structure-check-preview",
    "structure-check-cli-parse", "structure-config-guard", "structure-declaration-batch",
    "structure-glob-policy", "structure-limits-validate",
    "sub-run-followup-policy", "sub-run-intake-discuss", "sub-run-preflight-evidence",
    "sub-run-preflight-plan", "sub-run-validate-effects", "sub-run-validate-start",
    "triage-source-ranking",
    "triage-source-validation",
    "sub-run-delivery",
    "sub-run-queue-health",
    "sub-run-stop-policy",
    "sub-run-worker-header",
    "sub-run-worker-guidance",
    "triage-cli-policy", "triage-error-classify", "triage-item-gate", "triage-report-assemble",
    "unittest-discovery-validate",
    "unittest-empty-receipt",
    "unittest-run-outcome",
    "unittest-named-validate", "unittest-result-bound-report", "unittest-result-cli-validate",
    "unittest-result-sys-path-filter", "unittest-result-verdict", "unittest-selection-encode",
    "verification-hook-receipt-eval",
    "verification-receipt-binding", "verification-receipt-selection", "verification-target-changed",
    "verification-target-resolve", "watchdog-cli-health-policy", "watchdog-cycle-plan",
    "watchdog-worker-routes",
    "watchdog-requeue-target",
    "watchdog-cycle-summary", "watchdog-ipc-policy", "watchdog-maintenance-roots",
    "watchdog-owner-policy", "watchdog-scheduler-policy", "watchdog-scheduler-state-policy",
    "work-cards-cli-close", "work-cards-context-lines", "work-cards-lifecycle-policy",
    "work-cards-liveness-plan",
    "work-cards-partition",
    "work-cards-read-plan",
    "work-cards-resume-policy", "work-cards-stale-state", "work-cards-validate-inputs",
    "workflow-auto-route", "workflow-doc-attribution", "workflow-doc-edge-order",
    "workflow-dual-run-compare", "workflow-effect-ranks", "workflow-gate-order", "workflow-platform-hint",
    "workflow-request-decision", "workflow-review-gates", "workflow-route-flags", "workflow-validation-report",
    "workspace-project-manifest",
})


def _process_environment(protocol, operation):
    env = {**os.environ, "MORU_HOME": str(Path(__file__).resolve().parents[2])}
    hq_decision_cli = (protocol, operation) == ("--completion-probe", "hq-decision-cli")
    isolated_completion = protocol == "--completion-probe" and operation in _ISOLATED_COMPLETION_OPERATIONS
    isolated_setup = protocol == "--setup-probe" and operation in {
        "managed-marker-decision", "workflow-profile-diff", "scheduler-health",
    }
    isolated_workflow_query = protocol == "--workflow-query-probe" and operation in {
        "normalize-query-terms", "match-query-facets",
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
        "doc-manifest-resolution",
        "route-initial-contracts",
    }
    isolated_registry = protocol == "--registry-read-probe" and operation in {
        "lesson-summary-records", "lesson-summary-group", "lesson-candidate-snapshot",
        "lesson-inbox-summary", "skill-retention-summary",
    }
    isolated_memory = protocol == "--memory-probe" and operation in {
        "applicability-scores", "shared-bucket-recall", "experience-evaluate", "experience-report",
    }
    isolated_cards = (protocol, operation) == ("--cards-probe", "resume-menu")
    if (
        isolated_completion or isolated_setup or isolated_workflow_query
        or isolated_registry or isolated_memory or isolated_cards or protocol == "--review-packet-probe"
        or (protocol, operation) == ("--dispatch-context-probe", "select")
        or (protocol, operation) == ("--decision-cache-probe", "encode-request")
        or (protocol, operation) == ("--registry-read-probe", "completed-session-evidence")
    ):
        # Keep source and environment guard inputs but omit ambient credentials.
        python_env = {"PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX", "PYTHONUTF8"}
        if any(key.startswith(("PYTHON", "_PYTHON")) and key not in python_env for key in env):
            return None
        allowed = python_env | {"HOME", "MORU_HOME", "MORU_STATE_HOME", "CLAUDE_PROJECT_DIR", "CODEX_PROJECT_DIR"}
        if hq_decision_cli:
            allowed.update(("MORU_HQ_RUN_ID", "MORU_HQ_ATTEMPT_RUN_ID", "MORU_HQ_PROJECT_ID",
                            "MORU_HQ_TASK_ID", "MORU_HQ_OPERATOR_LABEL"))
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
