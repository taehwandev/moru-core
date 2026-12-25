//! owner: CapsuleReceiptPolicy; allowed imports: serde_json and parent capsule_policy helpers;
//! forbidden imports: filesystem, process, environment, clocks, capsule or ledger writers;
//! callers/tests: native/checkout-identity/src/capsule_policy.rs, capsule_policy_tests.rs;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_execution_capsule tests.test_agent_execution_capsule_policy_native.

use super::{is_sha256, opt_str, str_vec};
use serde_json::{json, Map, Value};

const RECEIPT_VERSION: &str = "1";

pub(super) struct CapsuleReceiptPolicy;

impl CapsuleReceiptPolicy {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "validate_receipt" => validate_receipt(obj),
            "admit_bind" => admit_bind(obj),
            _ => None,
        }
    }

    pub(super) fn binding_checks(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "preflight_identity" => preflight_identity(obj),
            "file_binding" => file_binding(obj),
            "git_binding" => git_binding(obj),
            _ => None,
        }
    }
}

fn validate_receipt(obj: &Map<String, Value>) -> Option<Value> {
    let fields = obj.get("fields")?.as_object()?;
    let version = opt_str(fields, "artifact_receipt_version")?;
    let baseline = opt_str(fields, "baseline_sha256")?;
    let final_sha = opt_str(fields, "final_sha256")?;
    let final_size = opt_str(fields, "final_size_bytes")?;
    let valid = version == Some(RECEIPT_VERSION)
        && baseline.is_some_and(is_sha256)
        && final_sha.is_some_and(is_sha256)
        && final_size.is_some_and(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()));
    if !valid {
        return Some(json!({"valid": false, "receipt": Value::Null}));
    }
    Some(json!({
        "valid": true,
        "receipt": {
            "artifact_receipt_version": RECEIPT_VERSION,
            "baseline_sha256": baseline?,
            "final_sha256": final_sha?,
            "final_size_bytes": final_size?,
        },
    }))
}

fn bind_reply(action: &str, off_route: bool, error: Option<String>) -> Value {
    json!({"action": action, "requires_off_route_proof": off_route, "error": error})
}

fn admit_bind(obj: &Map<String, Value>) -> Option<Value> {
    let gate = obj.get("gate")?.as_str()?;
    let status = obj.get("status")?.as_str()?;
    let decision = obj.get("decision")?.as_str()?.trim().to_ascii_lowercase();
    if gate != "documentation"
        || status != "SUCCESS"
        || !matches!(decision.as_str(), "updated" | "unchanged")
    {
        return Some(bind_reply("passthrough", false, None));
    }
    if !obj.get("preflight_valid")?.as_bool()? {
        return Some(bind_reply(
            "reject",
            false,
            Some("required-doc update receipt requires valid preflight evidence".into()),
        ));
    }
    let target = obj.get("target")?.as_str()?.trim();
    let req_docs = str_vec(obj.get("route_required_docs")?)?;
    if !req_docs.contains(&target) {
        return Some(bind_reply("passthrough", false, None));
    }
    let route_gates = str_vec(obj.get("route_gates")?)?;
    let off_route = decision == "updated" && !route_gates.contains(&"documentation");
    if off_route {
        let maint_id = opt_str(obj, "maintenance_candidate_id")?
            .unwrap_or("")
            .trim();
        if !maint_id.is_empty() {
            if !obj.get("maintenance_proof_valid")?.as_bool()? {
                return Some(bind_reply(
                    "reject",
                    true,
                    Some("off-route required-doc skill maintenance proof is invalid".into()),
                ));
            }
        } else {
            let checkpoint = opt_str(obj, "resume_checkpoint")?.unwrap_or("").trim();
            let repair_ev = opt_str(obj, "repair_evidence")?.unwrap_or("").trim();
            if checkpoint.is_empty() || repair_ev.is_empty() {
                return Some(bind_reply(
                    "reject",
                    true,
                    Some(
                        "off-route required-doc update receipt requires resume_checkpoint and repair_evidence from repair-verify"
                            .into(),
                    ),
                ));
            }
            if !obj.get("checkpoint_has_failure")?.as_bool()? {
                return Some(bind_reply(
                    "reject",
                    true,
                    Some("off-route required-doc update receipt requires an actual failed checkpoint".into()),
                ));
            }
            if !obj.get("has_project_and_rules")?.as_bool()? {
                return Some(bind_reply(
                    "reject",
                    true,
                    Some(
                        "off-route required-doc update receipt requires project and rules roots"
                            .into(),
                    ),
                ));
            }
            let repair_failures = str_vec(obj.get("repair_failures")?)?;
            if !repair_failures.is_empty() {
                return Some(bind_reply(
                    "reject",
                    true,
                    Some(format!(
                        "off-route required-doc update receipt repair evidence is invalid: {}",
                        repair_failures.join("; ")
                    )),
                ));
            }
        }
    }
    if !opt_str(obj, "baseline_sha256")?.is_some_and(is_sha256) {
        return Some(bind_reply(
            "reject",
            off_route,
            Some(format!(
                "required-doc update receipt has no trusted pre-edit baseline: {target}"
            )),
        ));
    }
    if !obj.get("rules_non_empty")?.as_bool()? {
        return Some(bind_reply(
            "reject",
            off_route,
            Some("required-doc update receipt requires a rules root".into()),
        ));
    }
    Some(bind_reply("bind", off_route, None))
}

fn preflight_identity(obj: &Map<String, Value>) -> Option<Value> {
    if !obj.get("preflight_available")?.as_bool()? {
        return Some(json!({"failures": ["execution capsule preflight identity is unavailable"]}));
    }
    if !obj.get("preflight_is_object")?.as_bool()? {
        return Some(json!({"failures": ["execution capsule preflight identity is malformed"]}));
    }
    let project = obj.get("project")?.as_str()?;
    let rules = obj.get("rules")?.as_str()?;
    let rec_project = opt_str(obj, "recorded_project")?;
    let rec_rules = opt_str(obj, "recorded_rules")?;
    let state_symlink = obj.get("state_is_symlink")?.as_bool()?;
    let within_state = obj.get("evidence_within_state")?.as_bool()?;
    let mut failures = Vec::new();
    if rec_project != Some(project) {
        failures.push("execution capsule preflight project identity does not match");
    }
    if rec_rules != Some(rules) {
        failures.push("execution capsule preflight rules identity does not match");
    }
    if state_symlink || !within_state {
        failures.push(
            "execution capsule preflight evidence is outside the current project evidence root",
        );
    }
    Some(json!({"failures": failures}))
}

fn file_binding(obj: &Map<String, Value>) -> Option<Value> {
    let rec_name = obj.get("recorded_filename")?.as_str()?;
    let act_name = obj.get("actual_filename")?.as_str()?;
    let rec_sha = obj.get("recorded_sha256")?.as_str()?;
    let file_exists = obj.get("file_exists")?.as_bool()?;
    let act_sha = opt_str(obj, "actual_sha256")?;
    let label = obj.get("label")?.as_str()?;
    let mut failures = Vec::new();
    if rec_name != act_name {
        failures.push(format!("execution capsule {label} filename does not match"));
    }
    if !file_exists {
        failures.push(format!("execution capsule {label} is missing"));
    } else if act_sha != Some(rec_sha) {
        failures.push(format!("execution capsule {label} hash does not match"));
    }
    Some(json!({"failures": failures}))
}

fn git_binding(obj: &Map<String, Value>) -> Option<Value> {
    let label = obj.get("label")?.as_str()?;
    if !obj.get("current_available")?.as_bool()? {
        return Some(
            json!({"failures": [format!("execution capsule {label} git state is unavailable")]}),
        );
    }
    let rec_head = obj.get("recorded_head")?.as_str()?;
    let rec_fp = obj.get("recorded_fingerprint")?.as_str()?;
    let cur_head = opt_str(obj, "current_head")?;
    let cur_fp = opt_str(obj, "current_fingerprint")?;
    let mut failures = Vec::new();
    if cur_head != Some(rec_head) {
        failures.push(format!("execution capsule {label} git HEAD changed"));
    }
    if cur_fp != Some(rec_fp) {
        failures.push(format!("execution capsule {label} worktree status changed"));
    }
    Some(json!({"failures": failures}))
}
