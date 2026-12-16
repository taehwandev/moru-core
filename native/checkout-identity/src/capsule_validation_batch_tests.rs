//! owner: unit tests for `CapsuleValidationBatch` preflight snapshot and drift validation.
//! allowed imports: `CapsuleValidationBatch`, `RouteIdentity`, std fs/time, serde JSON and SHA-256.
//! forbidden imports: production state mutation, network and providers.
//! callers/tests: `capsule_validation_batch.rs` (`#[cfg(test)]`).
//! verification: happy path and required-doc drift negative control.
use super::CapsuleValidationBatch;
use crate::route_identity::RouteIdentity;
use serde_json::json;
use sha2::{Digest, Sha256};
use std::{
    fs,
    time::{SystemTime, UNIX_EPOCH},
};

fn scratch_dir(label: &str) -> std::path::PathBuf {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let dir = std::env::temp_dir()
        .canonicalize()
        .unwrap()
        .join(format!("moru-cap-val-{label}-{}-{nanos}", std::process::id()));
    fs::create_dir_all(&dir).unwrap();
    dir
}

#[test]
fn validates_preflight_snapshot_and_detects_doc_drift() {
    let root = scratch_dir("snap");
    let project = root.join("project");
    let rules = root.join("rules");
    let moru = project.join(".moru");
    fs::create_dir_all(&moru).unwrap();
    fs::create_dir_all(&rules).unwrap();
    let doc_bytes = b"# Guide\n";
    fs::write(rules.join("guide.md"), doc_bytes).unwrap();
    let route = json!({
        "command": "task",
        "platform": null,
        "concerns": [],
        "docs": ["guide.md"],
        "required_docs": ["guide.md"],
        "reference_docs": [],
        "gates": ["verify"],
    });
    let evidence = moru.join("preflight.json");
    fs::write(
        &evidence,
        serde_json::to_vec(&json!({
            "project": project.to_str().unwrap(),
            "rules": rules.to_str().unwrap(),
            "route": route,
        }))
        .unwrap(),
    )
    .unwrap();
    let ids = RouteIdentity::probe(
        &serde_json::to_vec(&json!({"route": route, "intake": {}})).unwrap(),
    )
    .unwrap();
    let snapshot = json!({
        "schema_version": 1,
        "route_fingerprint": ids["route_fingerprint"],
        "request_fingerprint": ids["request_fingerprint"],
        "required_docs": [{
            "path": "guide.md",
            "size_bytes": doc_bytes.len(),
            "sha256": format!("{:x}", Sha256::digest(doc_bytes)),
        }],
    });

    let ok = CapsuleValidationBatch::validate_preflight_snapshot(&json!({
        "snapshot": snapshot,
        "project": project.to_str().unwrap(),
        "rules": rules.to_str().unwrap(),
        "evidence_path": evidence.to_str().unwrap(),
        "route": route,
        "updates": {},
    }))
    .unwrap();
    assert_eq!(ok["failures"], json!([]));

    fs::write(rules.join("guide.md"), b"# Changed\n").unwrap();
    let drifted = CapsuleValidationBatch::validate_preflight_snapshot(&json!({
        "snapshot": snapshot,
        "project": project.to_str().unwrap(),
        "rules": rules.to_str().unwrap(),
        "evidence_path": evidence.to_str().unwrap(),
        "route": route,
        "updates": {},
    }))
    .unwrap();
    let failures = drifted["failures"].as_array().unwrap();
    assert!(failures
        .iter()
        .any(|v| v.as_str().unwrap().contains("hash changed: guide.md")));

    let _ = fs::remove_dir_all(&root);
}
