//! owner: batch fail-closed validation for execution capsules, source-docs bindings, and preflight snapshots.
//! allowed imports: `capsule_validation_checks`, `CapsuleShape`, `capsule_json_integers`, std paths and serde JSON.
//! forbidden imports: file writes, ledger mutation, git writes and providers.
//! callers/tests: completion probe (`capsule-validate-full`, `capsule-validate-source-docs`, `capsule-validate-preflight-snapshot`) and `capsule_validation_batch_tests.rs`.
//! verification: ordered diagnostic parity with Python validation and fail-closed fallback on unsupported shapes.
#[path = "capsule_validation_checks.rs"]
mod checks;

use self::checks::CapsuleValidationChecks as Checks;
use super::{capsule_json_integers, capsule_shape::CapsuleShape};
use serde_json::{json, Value};
use std::path::Path;

pub(super) struct CapsuleValidationBatch;

impl CapsuleValidationBatch {
    pub(super) fn validate_full(payload: &Value) -> Option<Value> {
        let capsule = payload.get("capsule")?;
        let route = payload.get("route")?;
        if !capsule_json_integers(capsule) || !capsule_json_integers(route) {
            return None;
        }
        if let Some(shape_error) = CapsuleShape::capsule(capsule)? {
            return Some(json!({"failures": [shape_error]}));
        }
        let project = Path::new(payload.get("project")?.as_str()?);
        let rules = Path::new(payload.get("rules")?.as_str()?);
        let evidence_path = Path::new(payload.get("evidence_path")?.as_str()?);
        let ledger_path = Path::new(payload.get("ledger_path")?.as_str()?);
        let git_obs = payload.get("git_observation")?.as_object()?;

        let (preflight_bytes, parsed_preflight) = Checks::read_json_file(evidence_path)?;
        let (expected_route, expected_request) = Checks::route_and_request(
            route,
            parsed_preflight.as_ref().and_then(|res| res.as_ref().ok()),
        )?;

        let mut failures = Vec::new();
        let phase = capsule.get("phase")?.as_str()?;
        if phase != "ready" {
            failures.push("execution capsule phase is not ready".to_owned());
        }
        if capsule.get("route_fingerprint")?.as_str()? != expected_route {
            failures.push("execution capsule route fingerprint does not match".to_owned());
        }
        if capsule.get("request_fingerprint")?.as_str()? != expected_request {
            failures.push("execution capsule request fingerprint does not match".to_owned());
        }
        failures.extend(Checks::file_binding(
            capsule.get("preflight_evidence")?,
            evidence_path,
            "preflight evidence",
            preflight_bytes.as_deref(),
        )?);
        failures.extend(Checks::preflight_identity(
            parsed_preflight.as_ref(),
            evidence_path,
            project,
            rules,
        )?);
        if phase == "ready" {
            failures.extend(Checks::required_docs(
                capsule.get("required_docs")?,
                rules,
                route,
                &json!({}),
            )?);
        }
        match git_obs.get("status")?.as_str()? {
            "limit_exceeded" => failures
                .push("execution capsule worktree exceeds bounded fingerprint limits".to_owned()),
            "unavailable" => {
                failures.push("execution capsule project/rules git state is unavailable".to_owned())
            }
            "ok" => {
                failures.extend(Checks::git_binding(
                    capsule.get("project_git")?,
                    git_obs.get("project")?,
                    "project",
                )?);
                failures.extend(Checks::git_binding(
                    capsule.get("rules_git")?,
                    git_obs.get("rules")?,
                    "rules",
                )?);
            }
            _ => return None,
        }
        match capsule.get("gate_ledger") {
            Some(record) if !record.is_null() => {
                failures.extend(Checks::file_binding(
                    record,
                    ledger_path,
                    "gate ledger",
                    None,
                )?);
            }
            _ if phase == "ready" => {
                failures
                    .push("execution capsule ready phase requires gate ledger evidence".to_owned());
            }
            _ => {}
        }
        failures.extend(Checks::gate_ledger(
            ledger_path,
            evidence_path,
            preflight_bytes.as_deref(),
            &expected_route,
        )?);
        Some(json!({"failures": Checks::dedup_ordered(failures)}))
    }

    pub(super) fn validate_source_docs(payload: &Value) -> Option<Value> {
        let capsule = payload.get("capsule")?;
        let route = payload.get("route")?;
        let updates = payload.get("updates")?;
        if !capsule_json_integers(capsule) || !capsule_json_integers(route) {
            return None;
        }
        if let Some(shape_error) = CapsuleShape::capsule(capsule)? {
            return Some(json!({"failures": [shape_error]}));
        }
        let project = Path::new(payload.get("project")?.as_str()?);
        let rules = Path::new(payload.get("rules")?.as_str()?);
        let evidence_path = Path::new(payload.get("evidence_path")?.as_str()?);

        let (preflight_bytes, parsed_preflight) = Checks::read_json_file(evidence_path)?;
        let (expected_route, expected_request) = Checks::route_and_request(
            route,
            parsed_preflight.as_ref().and_then(|res| res.as_ref().ok()),
        )?;

        let mut failures = Vec::new();
        if capsule.get("phase")?.as_str()? != "ready" {
            failures.push("execution capsule phase is not ready for source docs".to_owned());
        }
        if capsule.get("route_fingerprint")?.as_str()? != expected_route {
            failures.push(
                "execution capsule route fingerprint does not match source docs".to_owned(),
            );
        }
        if capsule.get("request_fingerprint")?.as_str()? != expected_request {
            failures.push(
                "execution capsule request fingerprint does not match source docs".to_owned(),
            );
        }
        failures.extend(Checks::file_binding(
            capsule.get("preflight_evidence")?,
            evidence_path,
            "source-docs preflight evidence",
            preflight_bytes.as_deref(),
        )?);
        failures.extend(Checks::preflight_identity(
            parsed_preflight.as_ref(),
            evidence_path,
            project,
            rules,
        )?);
        failures.extend(Checks::required_docs(
            capsule.get("required_docs")?,
            rules,
            route,
            updates,
        )?);
        Some(json!({"failures": Checks::dedup_ordered(failures)}))
    }

    pub(super) fn validate_preflight_snapshot(payload: &Value) -> Option<Value> {
        let snapshot = payload.get("snapshot")?;
        let route = payload.get("route")?;
        let updates = payload.get("updates")?;
        if !capsule_json_integers(snapshot) || !capsule_json_integers(route) {
            return None;
        }
        let shape = CapsuleShape::validate(&json!({"kind": "preflight", "record": snapshot}))?;
        let shape_failures = shape.get("failures")?.as_array()?;
        if !shape_failures.is_empty() {
            return Some(shape);
        }
        let project = Path::new(payload.get("project")?.as_str()?);
        let rules = Path::new(payload.get("rules")?.as_str()?);
        let evidence_path = Path::new(payload.get("evidence_path")?.as_str()?);

        let (_preflight_bytes, parsed_preflight) = Checks::read_json_file(evidence_path)?;
        let (expected_route, expected_request) = Checks::route_and_request(
            route,
            parsed_preflight.as_ref().and_then(|res| res.as_ref().ok()),
        )?;

        let mut failures = Vec::new();
        if snapshot.get("route_fingerprint")?.as_str()? != expected_route {
            failures.push(
                "preflight snapshot route fingerprint does not match source docs".to_owned(),
            );
        }
        if snapshot.get("request_fingerprint")?.as_str()? != expected_request {
            failures.push(
                "preflight snapshot request fingerprint does not match source docs".to_owned(),
            );
        }
        failures.extend(Checks::preflight_identity(
            parsed_preflight.as_ref(),
            evidence_path,
            project,
            rules,
        )?);
        failures.extend(Checks::required_docs(
            snapshot.get("required_docs")?,
            rules,
            route,
            updates,
        )?);
        Some(json!({"failures": Checks::dedup_ordered(failures)}))
    }
}

#[cfg(test)]
#[path = "capsule_validation_batch_tests.rs"]
mod tests;
