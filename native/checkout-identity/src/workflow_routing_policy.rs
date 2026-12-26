//! owner: workflow request decision, auto-route selection, effect ranks, route flag guards and dual-run comparison.
//! allowed imports: JSON and standard library only.
//! forbidden imports: filesystem, process execution, environment, and writes.
//! callers/tests: completion probe, workflow, workflow_request_decision, workflow_intent_dual_run, and parity tests.
//! verification: exact 18-branch decision tree, auto-command routing, route flag guards, and content-free dual-run comparison.
use serde_json::{json, Map, Value};

const MAX_VALID_COMMANDS: usize = 256;
const MAX_SLUG_LEN: usize = 128;
const MAX_MODE_LEN: usize = 64;

const R_BROAD_Q: &str = "The request asks how to approach app/product/feature work. Answer first, but include the PRD -> ARD -> implementation gate before lower-level steps.";
const R_DIRECT_Q: &str =
    "The request is a direct question, so answer it before starting any workflow or edit.";
const R_RISKY: &str = "Risk-sensitive terms appear without an exact implementation target.";
const R_DRILL: &str = "The request explicitly asks for the Grill-Me protocol before work.";
const R_CLEANUP: &str =
    "The request removes Git branches or worktrees; use the existing cleanup safety contract.";
const R_REVIEW: &str = "The request asks only to review inspectable changes; domain risk nouns do not turn a read-only review into product work.";
const R_COMMIT: &str = "The request asks for local commit preparation or commit creation; use the lightweight commit route.";
const R_RELEASE: &str =
    "The request names enough release context to run the release readiness route without Grill-Me.";
const R_SETUP: &str = "The request changes document routing, natural-language discovery, or hook enforcement behavior.";
const R_UI: &str = "The request describes a scoped UI or screen feature to implement.";
const R_BROAD: &str = "Broad product or architecture work needs Grill-Me blocker-question discovery before PRD, ARD, or implementation unless existing acceptance criteria are already known.";
const R_REFACTOR: &str = "The request asks for behavior-preserving code cleanup or simplification.";
const R_TEST: &str = "The request asks for verification or test execution.";
const R_EXACT: &str = "The request names an exact file, symbol, command, or error signal.";
const R_SCOPED: &str = "The request names a scoped UI, code, or feature owner.";
const R_INSPECT: &str = "The request asks for inspection, status, or a documentation summary of an inspectable target; keep it a read-only lookup until an edit is actually asked for.";
const R_FOLLOW_UP: &str = "The request is an explicit approval to continue the already-confirmed scope from the preceding discussion.";
const R_VAGUE: &str = "The request asks for action but lacks a precise target, inspection target, or acceptance criteria.";
const R_DEFAULT: &str = "No high-risk ambiguity was detected, but local context is still needed.";

const FLAG_KEYS: &str = "has_broad,has_exact,has_scoped,has_risky,has_direct_question,asks_agent_action,has_branch_cleanup_action,asks_drill,has_review_action,has_commit_action,has_release_action,has_refactor_action,has_test_action,has_workflow_setup_action,has_ui_feature_action,commit_release_substep,commit_risk_blocked,has_release_scope,release_risk_blocked,has_inspection,inspection_lacks_target,has_mutation_request,has_follow_up_approval,has_vague,short_without_target,underspecified_action";

pub(super) struct WorkflowRoutingPolicy;

impl WorkflowRoutingPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "workflow-request-decision" => Self::request_decision(payload),
            "workflow-auto-route" => Self::auto_route(payload),
            "workflow-route-flags" => Self::route_flags(payload),
            "workflow-effect-ranks" => Self::effect_ranks(payload),
            "workflow-dual-run-compare" => Self::dual_run_compare(payload),
            _ => None,
        }
    }

    // Only ranks cross this boundary. The caller owns route floors and all approval bindings.
    fn effect_ranks(payload: &Value) -> Option<Value> {
        let fields = payload.as_object()?;
        let required = fields.get("required")?.as_array()?;
        let prohibited = fields.get("prohibited")?.as_array()?;
        if fields.len() != 2 || !(3..=66).contains(&required.len()) || prohibited.len() > 64 {
            return None;
        }
        let mut effective = 0_u64;
        let mut limit = None;
        for value in required {
            effective = effective.max(value.as_u64().filter(|rank| *rank <= 4)?);
        }
        for value in prohibited {
            let rank = value.as_u64().filter(|rank| *rank <= 4)?;
            limit = Some(rank.max(limit.unwrap_or(0)));
        }
        Some(json!({
            "effective": effective, "prohibited": limit,
            "approval_required": effective >= 2
        }))
    }

    fn request_decision(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 1 {
            return None;
        }
        let map = obj.get("flags")?.as_object()?;
        if map.len() != 26 {
            return None;
        }
        let mut f = [false; 26];
        for (slot, key) in f.iter_mut().zip(FLAG_KEYS.split(',')) {
            *slot = Self::b(map, key)?;
        }
        let [broad, exact, scoped, risky, direct_q, asks_act, cleanup, drill, review, commit, release, refactor, test, setup, ui_feat, commit_sub, commit_blk, rel_scope, rel_blk, inspect, insp_no_tgt, mutate, follow_up, vague, short_no_tgt, underspec] =
            f;
        let review_only = review && !(commit || release || refactor || test || setup || ui_feat);
        if direct_q && !asks_act {
            return if broad {
                Self::out(
                    "product",
                    false,
                    "answer_first",
                    R_BROAD_Q,
                    "direct-question",
                    "standard",
                )
            } else {
                Self::out(
                    "none",
                    false,
                    "answer_first",
                    R_DIRECT_Q,
                    "direct-question",
                    "quick",
                )
            };
        }
        if risky && !broad && !(exact || scoped) && !cleanup {
            return Self::clarify("ambiguity", R_RISKY, "risky-unclear", "deep");
        }
        if drill {
            let eff = if broad || risky { "deep" } else { "standard" };
            return Self::clarify("triage", R_DRILL, "vague-action", eff);
        }
        if cleanup && !commit && !release && !test && !setup {
            return Self::work("cleanup", R_CLEANUP, "quick");
        }
        if review_only {
            return Self::work("review", R_REVIEW, "standard");
        }
        if commit && commit_sub && !commit_blk {
            return Self::work("commit", R_COMMIT, "quick");
        }
        if release && rel_scope && !rel_blk {
            return Self::work("release", R_RELEASE, "deep");
        }
        if setup && !risky {
            return Self::work("workflow-setup", R_SETUP, "standard");
        }
        if ui_feat && !risky {
            return Self::work("feature", R_UI, "standard");
        }
        if broad && !exact {
            return Self::clarify("product", R_BROAD, "broad-product", "deep");
        }
        if refactor && !risky {
            return Self::work("code-simplify", R_REFACTOR, "standard");
        }
        if test && !risky {
            return Self::work("test", R_TEST, "quick");
        }
        if exact {
            return Self::out("task", false, "work", R_EXACT, "clear-exact", "quick");
        }
        if scoped {
            return Self::work("feature", R_SCOPED, "standard");
        }
        if inspect && !risky && !insp_no_tgt && !mutate {
            return Self::work("analysis", R_INSPECT, "quick");
        }
        if follow_up && !risky {
            return Self::work("task", R_FOLLOW_UP, "standard");
        }
        if drill || vague || short_no_tgt || underspec {
            return Self::clarify("triage", R_VAGUE, "vague-action", "standard");
        }
        Self::work("task", R_DEFAULT, "standard")
    }

    fn auto_route(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 6 {
            return None;
        }
        let recommended = obj.get("recommended_shape")?.as_str()?;
        let response_mode = obj.get("response_mode")?.as_str()?;
        let effort = obj.get("effort")?.as_str()?;
        let explicit_request = obj.get("explicit_request")?.as_str()?;
        let prompt = obj.get("prompt")?.as_str()?;
        let raw_cmds = obj.get("valid_commands")?.as_array()?;
        if raw_cmds.len() > MAX_VALID_COMMANDS {
            return None;
        }
        let mut valid_commands = Vec::with_capacity(raw_cmds.len());
        for item in raw_cmds {
            let cmd = item.as_str()?;
            if cmd.is_empty() || cmd.len() > MAX_SLUG_LEN {
                return None;
            }
            valid_commands.push(cmd);
        }
        let command = if valid_commands.contains(&recommended) {
            recommended
        } else if response_mode == "answer_first" {
            "analysis"
        } else {
            "triage"
        };
        let effort_out = if effort.is_empty() {
            "standard"
        } else {
            effort
        };
        let set_request = command != "triage" && explicit_request.is_empty();
        let effective_request = if !explicit_request.is_empty() {
            explicit_request
        } else if set_request {
            prompt
        } else {
            ""
        };
        Some(json!({
            "command": command,
            "effort": effort_out,
            "effective_request": effective_request,
            "set_request": set_request,
        }))
    }

    fn route_flags(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 4 {
            return None;
        }
        let action = obj.get("action")?.as_str()?;
        if action != "route" && action != "dispatch" {
            return None;
        }
        let advisory = Self::b(obj, "advisory")?;
        let request_classified = Self::b(obj, "request_classified")?;
        let has_evidence = Self::b(obj, "has_classification_evidence")?;
        let error = if action == "route" && advisory && request_classified {
            "Route --advisory does not assert request intake, so it cannot be combined with --request-classified. Drop one of the two flags."
        } else if request_classified && !has_evidence {
            if action == "route" {
                "Route --request-classified requires --classification-evidence so request intake cannot be skipped silently."
            } else {
                "Dispatch --request-classified requires --classification-evidence so request intake cannot be skipped silently."
            }
        } else {
            ""
        };
        Some(json!({"ok": error.is_empty(), "error": error}))
    }

    fn dual_run_compare(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 4 {
            return None;
        }
        let has_legacy = Self::b(obj, "has_legacy")?;
        let legacy_mode = obj.get("legacy_response_mode")?.as_str()?;
        let envelope_mode = obj.get("envelope_mode")?.as_str()?;
        let envelope_refused = Self::b(obj, "envelope_refused")?;
        if legacy_mode.len() > MAX_MODE_LEN || envelope_mode.len() > MAX_MODE_LEN {
            return None;
        }
        if !has_legacy {
            return Some(json!({"status": "no_legacy_result"}));
        }
        let equivalent = match legacy_mode {
            "work" => "work",
            "answer_first" => "answer",
            _ => "",
        };
        let status = if envelope_refused {
            "envelope_refused"
        } else if equivalent.is_empty() {
            "legacy_withheld"
        } else if equivalent == envelope_mode {
            "agree"
        } else {
            "disagree"
        };
        Some(json!({
            "status": status,
            "legacy_response_mode": legacy_mode,
            "envelope_mode": envelope_mode,
            "envelope_refused": envelope_refused,
        }))
    }

    fn b(map: &Map<String, Value>, key: &str) -> Option<bool> {
        map.get(key)?.as_bool()
    }

    fn work(route: &str, reason: &str, effort: &str) -> Option<Value> {
        Self::out(route, false, "work", reason, "clear-scoped", effort)
    }

    fn clarify(route: &str, reason: &str, clarity: &str, effort: &str) -> Option<Value> {
        Self::out(route, true, "clarify_first", reason, clarity, effort)
    }

    fn out(r: &str, g: bool, m: &str, rs: &str, c: &str, e: &str) -> Option<Value> {
        Some(
            json!({"route": r, "grill_me": g, "response_mode": m, "reason": rs, "clarity": c, "effort": e}),
        )
    }
}

#[cfg(test)]
#[path = "workflow_routing_policy_tests.rs"]
mod tests;
