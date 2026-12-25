//! owner: hook lifecycle 9-branch failure recovery policy and drift-receipt detail formatting.
//! allowed imports: serde_json only.
//! forbidden imports: filesystem, process execution, environment, and writes.
//! callers/tests: hook_lifecycle_policy, agent_hook_runtime, and hook lifecycle parity tests.
//! verification: exact 9-branch recovery policy parity and negative controls.
use serde_json::{json, Map, Value};

const REPAIR_LIMIT: u64 = 1;

const D_FRESH: &str = "fresh-start request: the bound run is already settled and must remain immutable. Carry the same bounded objective and approvals into a new start/preflight, then rerun review against the current worktree. This is lifecycle rollover, not a Moru Agent Runtime repair; do not run repair-verify";
const D_INVOC: &str = "invocation request: this call was rejected before any gate ran, so no checkpoint failed and there is nothing to repair. Do not run repair-verify; correct the reported argument and rerun the same hook";
const D_CLOSEOUT: &str = "closeout request: the current task recorded a reusable skill gap. Run the same-closeout skill-draft, skill-review, and verified skill-maintenance steps, then retry finish. This is expected closeout work, not a Moru Core repair cycle; do not run repair-verify";
const D_REFRESH: &str = "refresh request: the worktree or rules changed after start or a successful review. Wait for concurrent writers to settle and reconcile the intended change; for stale review drift on a writable run, rerun review and finish in this same unsettled run (or start a fresh lifecycle with --continue-from <run_id> and re-verify before finish). This is stale workspace evidence, not a Moru Core repair; do not run repair-verify";
const D_VERIFY: &str = "verification request: inspect the test failure and correct the owning task or environment; do not run repair-verify or change Moru Core unless evidence identifies a framework defect. After two attempts without a verified pass and unchanged inputs, stop and change the failing inputs or use --retry-reason to name a changed external condition before revalidation";
const D_RECOVER: &str = "recovery request: classify the failed checkpoint and correct its owning task, missing evidence, invocation or environment; verify the correction and resume only the failed scope. A failed gate alone does not require a Moru Core edit or an actionable retrospective. Only an evidenced framework defect uses repair-verify with --repair-cycle 1, --repair-target, --repair-evidence and --resume-checkpoint; preserve that bounded repair limit";
const D_STOP: &str = "stop request: the same checkpoint failed after one repair cycle; promote the lesson or hand off the blocker and do not resume the original task";
const D_DRIFT_BASE: &str = "drift receipt request: required documents changed after the snapshot this run bound. Follow the finish's own `required-doc drift recovery` lines: record those documentation receipts in this same run, bound to the snapshot baseline. For a document outside this route's required_docs, run repair-verify for the actual failed checkpoint and pass repair_evidence and resume_checkpoint. Do not start a fresh lifecycle or erase the failed checkpoint";
const D_DRIFT_REVIEW: &str = ". The review attestation is also stale: after the receipts, wait for concurrent writers to settle and rerun the review hook in this same run, which a failed finish leaves unsettled";

pub(super) struct HookFailurePolicy;

impl HookFailurePolicy {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 8 {
            return None;
        }
        let (success, rc) = (Self::b(obj, "success")?, obj.get("repair_cycle")?.as_u64()?);
        let (invoc, closeout) = (
            Self::b(obj, "invocation_error")?,
            Self::b(obj, "pending_closeout")?,
        );
        let (refresh, fresh) = (
            Self::b(obj, "refreshable_failure")?,
            Self::b(obj, "fresh_start_required")?,
        );
        let (drift, verify) = (
            obj.get("drift_receipt")?.as_str()?,
            obj.get("verification_failure")?.as_str()?,
        );
        let (next, extra, detail): (&str, &[(&str, &str)], Option<String>) = if success {
            (
                if rc > 0 {
                    "resume_failed_checkpoint"
                } else {
                    "continue"
                },
                &[],
                None,
            )
        } else if fresh {
            (
                "fresh_start_and_rerun_review",
                &[
                    ("recovery_required", "fresh_lifecycle"),
                    ("resume_scope", "review hook"),
                ],
                Some(D_FRESH.into()),
            )
        } else if invoc {
            ("fix_invocation_and_rerun", &[], Some(D_INVOC.into()))
        } else if closeout {
            (
                "complete_skill_followup_then_retry_finish",
                &[
                    (
                        "recovery_required",
                        "bounded_skill_review_or_verified_maintenance",
                    ),
                    ("resume_scope", "finish"),
                ],
                Some(D_CLOSEOUT.into()),
            )
        } else if !drift.is_empty() {
            let rerun = drift == "doc_receipt_then_review";
            let n = if rerun {
                "record_drift_receipts_rerun_review_and_retry_finish"
            } else {
                "record_drift_receipts_and_retry_finish"
            };
            let d = if rerun {
                format!("{}{}; then retry finish", D_DRIFT_BASE, D_DRIFT_REVIEW)
            } else {
                format!("{}; then retry finish", D_DRIFT_BASE)
            };
            (
                n,
                &[
                    ("recovery_required", "bound_drift_receipt"),
                    ("resume_scope", "finish"),
                ],
                Some(d),
            )
        } else if refresh {
            (
                "refresh_lifecycle_and_retry_finish",
                &[
                    ("recovery_required", "fresh_lifecycle"),
                    ("resume_scope", "failed hook"),
                ],
                Some(D_REFRESH.into()),
            )
        } else if !verify.is_empty() && rc < REPAIR_LIMIT {
            let n = if verify == "no_progress" {
                "stop_unchanged_verification"
            } else {
                "diagnose_task_failure"
            };
            (
                n,
                &[
                    ("recovery_required", "changed_inputs_or_external_condition"),
                    ("resume_scope", "tests"),
                ],
                Some(D_VERIFY.into()),
            )
        } else if rc < REPAIR_LIMIT {
            (
                "diagnose_correct_verify_resume",
                &[
                    ("repair_policy", "retrospective_repair_verify_resume"),
                    ("recovery_required", "verified_owner_correction"),
                    ("resume_scope", "first_failed_checkpoint"),
                ],
                Some(D_RECOVER.into()),
            )
        } else {
            (
                "stop_after_repair_verification_failed",
                &[
                    ("recovery_required", "promote_or_handoff_lesson"),
                    (
                        "stop_condition",
                        "same_failure_after_repair_or_unsafe_repair",
                    ),
                ],
                Some(D_STOP.into()),
            )
        };
        let mut policy = Map::new();
        policy.insert("repair_cycle".into(), json!(rc));
        policy.insert("repair_cycle_limit".into(), json!(REPAIR_LIMIT));
        policy.insert("next_action".into(), json!(next));
        for (k, v) in extra {
            policy.insert((*k).into(), json!(*v));
        }
        Some(
            json!({"policy": Value::Object(policy), "details": detail.map_or_else(Vec::new, |s| vec![s])}),
        )
    }

    fn b(map: &Map<String, Value>, key: &str) -> Option<bool> {
        map.get(key)?.as_bool()
    }
}
