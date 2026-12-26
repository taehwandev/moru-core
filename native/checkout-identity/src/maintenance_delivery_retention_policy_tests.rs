use super::MaintenanceDeliveryRetentionPolicy;
use serde_json::json;

#[test]
fn validate_bindings_rejects_traversal_and_empty_names() {
    let ok = MaintenanceDeliveryRetentionPolicy::probe(&json!({
        "kind": "validate_bindings",
        "bindings": [{"run_id": "aaaa", "evidence_name": "preflight.json"}],
    }))
    .unwrap();
    assert_eq!(ok["valid"], true);
    assert!(ok["first_invalid_index"].is_null());

    for bad in [
        json!({"run_id": "../escape", "evidence_name": "preflight.json"}),
        json!({"run_id": "aaaa", "evidence_name": ".."}),
        json!({"run_id": "", "evidence_name": "preflight.json"}),
        json!({"run_id": "aaaa", "evidence_name": "sub/preflight.json"}),
    ] {
        let res = MaintenanceDeliveryRetentionPolicy::probe(&json!({
            "kind": "validate_bindings",
            "bindings": [{"run_id": "ok", "evidence_name": "preflight.json"}, bad],
        }))
        .unwrap();
        assert_eq!(res["valid"], false);
        assert_eq!(res["first_invalid_index"], 1);
    }
}

#[test]
fn evaluate_binding_enforces_budget_symlink_and_owed_delivery_guards() {
    let incomplete = MaintenanceDeliveryRetentionPolicy::probe(&json!({
        "kind": "evaluate_binding", "run_state": "cancelled",
        "has_evidence": false, "scan_complete": false,
        "has_receipt": false, "has_checkpoint": false,
    }))
    .unwrap();
    assert_eq!(incomplete["decision"], "hold");
    assert!(incomplete["reason"]
        .as_str()
        .unwrap()
        .contains("inspection incomplete"));

    let oversize = MaintenanceDeliveryRetentionPolicy::probe(&json!({
        "kind": "evaluate_binding", "run_state": "completed",
        "has_evidence": true, "evidence_exists": true, "evidence_is_file": true,
        "scan_complete": true, "has_receipt": true, "receipt_size": 1048577,
        "has_checkpoint": false,
    }))
    .unwrap();
    assert_eq!(oversize["decision"], "hold");
    assert!(oversize["reason"]
        .as_str()
        .unwrap()
        .contains("safe read budget"));

    let symlink_cp = MaintenanceDeliveryRetentionPolicy::probe(&json!({
        "kind": "evaluate_binding", "run_state": "completed",
        "has_evidence": true, "evidence_exists": true, "evidence_is_file": true,
        "scan_complete": true, "has_receipt": false, "has_checkpoint": true,
        "checkpoint_is_symlink": true,
    }))
    .unwrap();
    assert_eq!(symlink_cp["decision"], "hold");
    assert!(symlink_cp["reason"]
        .as_str()
        .unwrap()
        .contains("checkpoint is unreadable"));

    let owed = MaintenanceDeliveryRetentionPolicy::probe(&json!({
        "kind": "evaluate_binding", "run_state": "completed",
        "has_evidence": true, "evidence_exists": true, "evidence_is_file": true,
        "scan_complete": true, "has_receipt": true, "has_checkpoint": false,
        "owed": ["publication.commit", "publication.push"], "push_integrated": false,
    }))
    .unwrap();
    assert_eq!(owed["decision"], "hold");
    assert!(owed["reason"]
        .as_str()
        .unwrap()
        .contains("publication.commit, publication.push"));

    let cleared = MaintenanceDeliveryRetentionPolicy::probe(&json!({
        "kind": "evaluate_binding", "run_state": "completed",
        "has_evidence": true, "evidence_exists": true, "evidence_is_file": true,
        "scan_complete": true, "has_receipt": true, "has_checkpoint": false,
        "owed": ["publication.push"], "push_integrated": true,
    }))
    .unwrap();
    assert_eq!(cleared["decision"], "clear");
    assert_eq!(cleared["reason"], "");
}
