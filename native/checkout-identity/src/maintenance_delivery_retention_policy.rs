//! owner: MaintenanceDeliveryRetentionPolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, clocks, state writers;
//! callers/tests: scripts/agent_delivery_retention.py, maintenance_delivery_retention_policy_tests.rs, test_agent_os_maintenance_phase2_native.py;
//! verification: rustfmt --check --edition 2021 and python3 -m unittest tests.test_agent_os_maintenance_phase2_native tests.test_agent_delivery_retention.

use serde_json::{json, Map, Value};

const MAX_READ_BYTES: u64 = 1024 * 1024;
const UNREADABLE_BINDING: &str =
    "settled run binding is unreadable; inspect or restore its delivery records";

pub(super) struct MaintenanceDeliveryRetentionPolicy;

impl MaintenanceDeliveryRetentionPolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "validate_bindings" => validate_bindings(obj),
            "evaluate_binding" => evaluate_binding(obj),
            _ => None,
        }
    }
}

fn is_safe_segment(value: &Value) -> bool {
    let Some(s) = value.as_str() else {
        return false;
    };
    !s.is_empty()
        && s != "."
        && s != ".."
        && !s.contains('/')
        && !s.contains('\\')
        && !s.contains('\0')
}

fn validate_bindings(obj: &Map<String, Value>) -> Option<Value> {
    let bindings = obj.get("bindings")?.as_array()?;
    for (idx, item) in bindings.iter().enumerate() {
        let row = item.as_object()?;
        let run_id = row.get("run_id").unwrap_or(&Value::Null);
        let evidence_name = row.get("evidence_name").unwrap_or(&Value::Null);
        if !is_safe_segment(run_id) || !is_safe_segment(evidence_name) {
            return Some(json!({
                "valid": false,
                "first_invalid_index": idx,
                "reason": UNREADABLE_BINDING,
            }));
        }
    }
    Some(json!({
        "valid": true,
        "first_invalid_index": Value::Null,
        "reason": "",
    }))
}

fn opt_u64(obj: &Map<String, Value>, key: &str) -> Option<u64> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(0),
        Some(v) => v.as_u64(),
    }
}

fn opt_bool(obj: &Map<String, Value>, key: &str) -> Option<bool> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(false),
        Some(v) => v.as_bool(),
    }
}

fn hold(reason: String) -> Value {
    json!({"decision": "hold", "reason": reason})
}

fn evaluate_binding(obj: &Map<String, Value>) -> Option<Value> {
    let run_state = match obj.get("run_state") {
        None | Some(Value::Null) => "",
        Some(Value::String(s)) => s.as_str(),
        _ => return None,
    };
    let has_evidence = obj.get("has_evidence")?.as_bool()?;
    let evidence_exists = opt_bool(obj, "evidence_exists")?;
    let evidence_is_file = opt_bool(obj, "evidence_is_file")?;
    let evidence_is_symlink = opt_bool(obj, "evidence_is_symlink")?;
    let evidence_size = opt_u64(obj, "evidence_size")?;
    let scan_complete = obj.get("scan_complete")?.as_bool()?;
    let has_receipt = obj.get("has_receipt")?.as_bool()?;
    let receipt_is_symlink = opt_bool(obj, "receipt_is_symlink")?;
    let receipt_size = opt_u64(obj, "receipt_size")?;
    let has_checkpoint = obj.get("has_checkpoint")?.as_bool()?;

    if !has_evidence && !scan_complete {
        return Some(hold(
            "delivery inspection incomplete; restore access before cleanup".into(),
        ));
    }
    if run_state == "cancelled" && !has_receipt {
        return Some(json!({"decision": "skip", "reason": ""}));
    }
    if !has_receipt && !has_checkpoint {
        return Some(json!({"decision": "skip", "reason": ""}));
    }
    if (has_receipt && (receipt_is_symlink || receipt_size > MAX_READ_BYTES))
        || (has_evidence && evidence_exists && evidence_size > MAX_READ_BYTES)
    {
        return Some(hold(
            "retained delivery evidence exceeds its safe read budget; inspect or restore it before cleanup".into(),
        ));
    }
    if !has_receipt {
        if opt_bool(obj, "checkpoint_is_symlink")?
            || opt_u64(obj, "checkpoint_size")? > MAX_READ_BYTES
        {
            return Some(hold(
                "delivery checkpoint is unreadable; inspect or restore it before cleanup".into(),
            ));
        }
        if !opt_bool(obj, "checkpoint_parse_ok")? {
            return Some(hold(
                "delivery evidence could not be inspected; restore or inspect the retained records before cleanup".into(),
            ));
        }
        if !opt_bool(obj, "checkpoint_has_work_dict")? {
            return Some(hold(
                "delivery checkpoint is malformed; inspect or restore it before cleanup".into(),
            ));
        }
        if !opt_bool(obj, "packet_has_work_dict")? {
            return Some(hold(
                "delivery checkpoint binding is unavailable; inspect or restore it before cleanup"
                    .into(),
            ));
        }
        if !opt_bool(obj, "remaining_is_list")? {
            return Some(hold(
                "delivery checkpoint scope is malformed; inspect or restore it before cleanup"
                    .into(),
            ));
        }
        if opt_u64(obj, "declared_count")? == 0 {
            return Some(json!({"decision": "skip", "reason": ""}));
        }
    }
    if !has_evidence || !evidence_is_file || evidence_is_symlink {
        return Some(hold(
            "declared delivery evidence is unavailable; inspect or restore it before cleanup"
                .into(),
        ));
    }
    let owed: Vec<&str> = match obj.get("owed") {
        None | Some(Value::Null) => Vec::new(),
        Some(Value::Array(items)) => items
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?,
        _ => return None,
    };
    let push_integrated = opt_bool(obj, "push_integrated")?;
    if !owed.is_empty() && !(run_state == "completed" && push_integrated) {
        return Some(hold(format!(
            "it retains unobserved delivery ({}); settle authorized actions or retain records for inspection",
            owed.join(", "),
        )));
    }
    Some(json!({"decision": "clear", "reason": ""}))
}

#[cfg(test)]
#[path = "maintenance_delivery_retention_policy_tests.rs"]
mod tests;
