//! owner: RepairVerificationPolicy; allowed imports: serde_json, sha2, and Rust stdlib;
//! forbidden imports: subprocess execution, file writes, network, lifecycle authority;
//! callers/tests: agent_repair_verification, test_agent_repair_verification, test_agent_repair_gate_receipt;
//! verification: canonical receipt SHA-256 id, failure diagnostic, required-doc receipt fields, and failure checkpoint plan.

use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::fmt::Write as _;
use std::path::Path;

const SCHEMA_VERSION: i64 = 1;

pub(super) struct RepairVerificationPolicy;

impl RepairVerificationPolicy {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "receipt_core" => Self::receipt_core(obj),
            "doc_receipt_plan" => Self::doc_receipt_plan(obj),
            "finish_checkpoint_plan" => Self::finish_checkpoint_plan(obj),
            "failure_checkpoint_plan" => Self::failure_checkpoint_plan(obj),
            _ => None,
        }
    }

    fn receipt_core(obj: &Map<String, Value>) -> Option<Value> {
        let checkpoint = obj.get("checkpoint")?.as_str()?;
        let failure_sig = obj.get("failure_signature")?.as_str()?;
        let preflight_sha = obj.get("preflight_evidence_sha256")?.as_str()?;
        let route_fp = obj.get("route_fingerprint")?.as_str()?;
        let target_scope = obj.get("target_scope")?.as_str()?;
        let target_rel = obj.get("target_relative")?.as_str()?;
        let target_sha = obj.get("target_sha256")?.as_str()?;
        let kind = obj.get("verification_kind")?.as_str()?;
        let raw_sel = obj.get("test_selector")?.as_str()?;
        let returncode = obj.get("returncode")?.as_i64()?;
        if let Some(before) = obj.get("preflight_before") {
            if before.as_str()? != preflight_sha
                || obj.get("signature_before")?.as_str()? != failure_sig
            {
                return Some(json!({"reason":"checkpoint_changed_during_verification"}));
            }
        }
        let compact = obj.get("target_before");
        if let Some(before) = compact {
            if before.as_str()? != target_sha {
                return Some(json!({"reason":"target_changed_during_verification"}));
            }
        }
        let test_selector = if kind == "unittest" { raw_sel } else { "" };
        if ![
            checkpoint,
            failure_sig,
            preflight_sha,
            route_fp,
            target_scope,
            target_rel,
            target_sha,
            kind,
            test_selector,
        ]
        .iter()
        .all(|s| s.is_ascii())
        {
            return None;
        }
        let status = if returncode == 0 { "SUCCESS" } else { "FAIL" };
        // Insert in exact alphabetical order to match json.dumps(core, sort_keys=True, separators=(",", ":")).
        let mut core = Map::new();
        core.insert("checkpoint".into(), json!(checkpoint));
        core.insert("failure_signature".into(), json!(failure_sig));
        core.insert("preflight_evidence_sha256".into(), json!(preflight_sha));
        core.insert("returncode".into(), json!(returncode));
        core.insert("route_fingerprint".into(), json!(route_fp));
        core.insert("schema_version".into(), json!(SCHEMA_VERSION));
        core.insert("status".into(), json!(status));
        core.insert("target_relative".into(), json!(target_rel));
        core.insert("target_scope".into(), json!(target_scope));
        core.insert("target_sha256".into(), json!(target_sha));
        core.insert("test_selector".into(), json!(test_selector));
        core.insert("verification_kind".into(), json!(kind));
        let core_val = Value::Object(core);
        let canonical = serde_json::to_string(&core_val).ok()?;
        let digest = Sha256::digest(canonical.as_bytes());
        let mut hex = String::with_capacity(64);
        for byte in digest {
            let _ = write!(&mut hex, "{byte:02x}");
        }
        let receipt_id = hex[..24].to_owned();
        let missing_module = if compact.is_some() {
            obj.get("missing_module")?.as_bool()?
        } else {
            obj.get("stderr")?
                .as_str()?
                .contains(&format!("ModuleNotFoundError: No module named '{raw_sel}'"))
        };
        let diagnostic = if returncode != 0 {
            let mut diag = format!("verification command failed with exit {returncode}");
            if kind == "unittest" && missing_module {
                diag.push_str(
                    "; unittest could not import the selected module. Use an importable \
                     dotted selector from the target root (for example tests.test_example); \
                     no alternate tests were run.",
                );
            }
            Some(diag)
        } else {
            None
        };
        if compact.is_some() {
            return Some(json!({"receipt_id":receipt_id,"status":status,"diagnostic":diagnostic}));
        }
        let state_dir = obj.get("state_dir")?.as_str()?;
        let dest = Path::new(state_dir)
            .join("repair-verification")
            .join(format!("{receipt_id}.json"));
        let dest_str = dest.to_str()?.to_owned();
        Some(json!({
            "core": core_val,
            "receipt_id": receipt_id,
            "status": status,
            "destination_default": dest_str,
            "diagnostic": diagnostic,
        }))
    }

    fn doc_receipt_plan(obj: &Map<String, Value>) -> Option<Value> {
        let target_scope = obj.get("target_scope")?.as_str()?;
        let root_matches = obj.get("target_root_matches_rules")?.as_bool()?;
        let target_rel = obj.get("target_relative")?.as_str()?;
        let req_docs: Vec<&str> = obj
            .get("required_docs")?
            .as_array()?
            .iter()
            .map(|v| v.as_str())
            .collect::<Option<Vec<_>>>()?;
        if obj.get("slot_only").and_then(Value::as_bool) == Some(true) {
            let slot = req_docs
                .iter()
                .position(|doc| target_scope == "rules" && root_matches && *doc == target_rel);
            return Some(json!({ "slot": slot }));
        }
        let has_baseline = obj.get("has_baseline_sha256")?.as_bool()?;
        if target_scope != "rules"
            || !root_matches
            || !req_docs.contains(&target_rel)
            || !has_baseline
        {
            return Some(json!({ "action": "none" }));
        }
        let current_sha = obj.get("current_sha256")?.as_str()?;
        let verified_sha = obj.get("verified_sha256")?.as_str()?;
        if current_sha != verified_sha {
            return Some(json!({
                "action": "reject",
                "receipt": {
                    "recorded": false,
                    "target": target_rel,
                    "reason": "target_changed_after_verification",
                },
            }));
        }
        let checkpoint = obj.get("checkpoint")?.as_str()?;
        let kind = obj.get("verification_kind")?.as_str()?;
        let receipt_id = obj.get("receipt_id")?.as_str()?;
        let receipt_path = obj.get("receipt_path")?.as_str()?;
        Some(json!({
            "action": "record",
            "fields": {
                "decision": "updated",
                "target": target_rel,
                "reason": format!("verified rules-root required-doc repair at checkpoint {checkpoint} ({kind}, receipt {receipt_id})"),
                "resume_checkpoint": checkpoint,
                "repair_evidence": receipt_path,
            },
        }))
    }

    fn finish_checkpoint_plan(obj: &Map<String, Value>) -> Option<Value> {
        let messages = obj
            .get("messages")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        let mut rows = Vec::new();
        for gate in obj.get("labels")?.as_array()? {
            let label = gate.as_str()?;
            let row: Vec<_> = messages
                .iter()
                .enumerate()
                .filter_map(|(i, text)| text.contains(label).then_some(i))
                .collect();
            rows.push(row);
        }
        Some(json!({"rows": rows}))
    }

    fn failure_checkpoint_plan(obj: &Map<String, Value>) -> Option<Value> {
        let checkpoint = obj.get("checkpoint")?.as_str()?;
        if checkpoint == "preflight" {
            let preflight = obj.get("preflight")?.as_object()?;
            let mut failed_checks = Vec::new();
            for name in ["route_command", "git_status", "vibeguard"] {
                let rc = preflight
                    .get(name)
                    .and_then(Value::as_object)
                    .and_then(|section| section.get("returncode"))
                    .and_then(Value::as_i64)
                    .unwrap_or(0);
                if rc != 0 {
                    failed_checks.push(name);
                }
            }
            return if failed_checks.is_empty() {
                Some(json!({ "action": "skip" }))
            } else {
                Some(json!({ "action": "record_preflight", "failed_checks": failed_checks }))
            };
        }
        let gate = if checkpoint == "review" {
            "review hook"
        } else {
            checkpoint
        };
        if let Some(names) = obj.get("failed_gate_names") {
            let slot = names
                .as_array()?
                .iter()
                .position(|name| name.as_str() == Some(gate));
            return Some(json!({ "slot": slot }));
        }
        if obj.get("has_warnings")?.as_bool()? {
            return Some(json!({ "action": "skip" }));
        }
        let failed_gates = obj.get("failed_gates")?.as_object()?;
        let Some(failed) = failed_gates.get(gate).and_then(Value::as_object) else {
            return Some(json!({ "action": "skip" }));
        };
        let prior_attempts = obj.get("prior_has_attempts")?.as_bool()?;
        let prior_sha = obj.get("prior_preflight_sha256")?.as_str()?;
        let current_sha = obj.get("current_preflight_sha256")?.as_str()?;
        if prior_attempts && prior_sha != current_sha {
            return Some(json!({ "action": "skip" }));
        }
        let source = failed.get("source")?.as_str()?;
        let evidence = failed.get("evidence")?.as_str()?;
        Some(json!({
            "action": "record_gate",
            "signature_input": format!("{checkpoint}:{source}:{evidence}"),
        }))
    }
}
