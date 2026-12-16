//! owner: low-level file, identity, doc, git, and ledger checks for batch capsule validation.
//! allowed imports: existing capsule validators, route identity, std filesystem, serde JSON and SHA-256.
//! forbidden imports: file writes, ledger mutation, git writes and providers.
//! callers/tests: `capsule_validation_batch.rs` and `capsule_validation_batch_tests.rs`.
//! verification: exact diagnostic message parity and fail-closed fallback on unsupported shapes.
use super::super::{
    capsule_check_cli::CapsuleCheck, capsule_doc_drift::CapsuleDocDrift, capsule_json_integers,
    capsule_ledger::CapsuleLedger, incremental_finish_scope::IncrementalFinishScope,
};
use crate::route_identity::RouteIdentity;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::HashSet,
    fs,
    io::ErrorKind,
    path::{Path, PathBuf},
};

pub(super) struct CapsuleValidationChecks;

impl CapsuleValidationChecks {
    pub(super) fn read_json_file(path: &Path) -> Option<(Option<Vec<u8>>, Option<Result<Value, ()>>)> {
        match fs::read(path) {
            Ok(bytes) => {
                let parsed = serde_json::from_slice::<Value>(&bytes).map_err(|_| ());
                Some((Some(bytes), Some(parsed)))
            }
            Err(_) => Some((None, None)),
        }
    }

    pub(super) fn route_and_request(
        route: &Value,
        preflight: Option<&Value>,
    ) -> Option<(String, String)> {
        let empty = json!({});
        let intake = preflight
            .and_then(Value::as_object)
            .and_then(|obj| obj.get("request_intake"))
            .filter(|val| val.is_object())
            .unwrap_or(&empty);
        if !capsule_json_integers(intake) {
            return None;
        }
        let encoded = serde_json::to_vec(&json!({"route": route, "intake": intake})).ok()?;
        let ids = RouteIdentity::probe(&encoded)?;
        Some((
            ids.get("route_fingerprint")?.as_str()?.to_owned(),
            ids.get("request_fingerprint")?.as_str()?.to_owned(),
        ))
    }

    pub(super) fn file_binding(
        record: &Value,
        path: &Path,
        label: &str,
        cached_bytes: Option<&[u8]>,
    ) -> Option<Vec<String>> {
        let expected_name = record.get("filename")?.as_str()?;
        let expected_sha = record.get("sha256")?.as_str()?;
        let actual_name = path.file_name()?.to_str()?;
        let mut failures = Vec::new();
        if expected_name != actual_name {
            failures.push(format!("execution capsule {label} filename does not match"));
        }
        if !path.is_file() {
            failures.push(format!("execution capsule {label} is missing"));
        } else {
            let owned;
            let bytes = match cached_bytes {
                Some(b) => b,
                None => {
                    owned = fs::read(path).ok()?;
                    owned.as_slice()
                }
            };
            if expected_sha != format!("{:x}", Sha256::digest(bytes)) {
                failures.push(format!("execution capsule {label} hash does not match"));
            }
        }
        Some(failures)
    }

    pub(super) fn preflight_identity(
        parsed: Option<&Result<Value, ()>>,
        evidence_path: &Path,
        project: &Path,
        rules: &Path,
    ) -> Option<Vec<String>> {
        let value = match parsed {
            None | Some(Err(())) => {
                return Some(vec![
                    "execution capsule preflight identity is unavailable".to_owned()
                ]);
            }
            Some(Ok(val)) => val,
        };
        let Some(preflight) = value.as_object() else {
            return Some(vec![
                "execution capsule preflight identity is malformed".to_owned()
            ]);
        };
        let mut failures = Vec::new();
        if Self::resolve_recorded_path(preflight.get("project"))?.as_deref() != Some(project) {
            failures.push("execution capsule preflight project identity does not match".to_owned());
        }
        if Self::resolve_recorded_path(preflight.get("rules"))?.as_deref() != Some(rules) {
            failures.push("execution capsule preflight rules identity does not match".to_owned());
        }
        let resolved_evidence = IncrementalFinishScope::resolve_like_python(evidence_path)?;
        let state = project.join(".moru");
        let state_is_symlink =
            fs::symlink_metadata(&state).is_ok_and(|meta| meta.file_type().is_symlink());
        if state_is_symlink || !resolved_evidence.starts_with(&state) {
            failures.push(
                "execution capsule preflight evidence is outside the current project evidence root"
                    .to_owned(),
            );
        }
        Some(failures)
    }

    pub(super) fn required_docs(
        recorded: &Value,
        rules: &Path,
        route: &Value,
        updates: &Value,
    ) -> Option<Vec<String>> {
        let expected = CapsuleCheck::required_docs(route)?;
        let items = recorded.as_array()?;
        let names = items
            .iter()
            .map(|item| item.get("path")?.as_str())
            .collect::<Option<Vec<_>>>()?;
        if names != expected {
            return Some(vec![
                "execution capsule required-doc manifest does not match".to_owned()
            ]);
        }
        if items.is_empty() {
            return Some(Vec::new());
        }
        let result = CapsuleDocDrift::compare(&json!({
            "rules": rules.to_str()?,
            "recorded": recorded,
            "updates": updates,
        }))?;
        result
            .get("failures")?
            .as_array()?
            .iter()
            .map(|item| item.as_str().map(str::to_owned))
            .collect()
    }

    pub(super) fn git_binding(record: &Value, current: &Value, label: &str) -> Option<Vec<String>> {
        let mut failures = Vec::new();
        if record.get("head")?.as_str()? != current.get("head")?.as_str()? {
            failures.push(format!("execution capsule {label} git HEAD changed"));
        }
        if record.get("worktree_fingerprint")?.as_str()?
            != current.get("worktree_fingerprint")?.as_str()?
        {
            failures.push(format!("execution capsule {label} worktree status changed"));
        }
        Some(failures)
    }

    pub(super) fn gate_ledger(
        ledger_path: &Path,
        evidence_path: &Path,
        preflight_bytes: Option<&[u8]>,
        observed_route: &str,
    ) -> Option<Vec<String>> {
        let bytes = match fs::read(ledger_path) {
            Ok(bytes) => bytes,
            Err(error) if error.kind() == ErrorKind::NotFound => {
                return Some(vec![
                    "execution capsule parent gate ledger is missing".to_owned()
                ]);
            }
            Err(_) => return None,
        };
        let Ok(ledger) = serde_json::from_slice::<Value>(&bytes) else {
            return Some(vec![
                "execution capsule parent gate ledger is not valid JSON".to_owned(),
            ]);
        };
        if ledger.as_object().is_some_and(|map| map.is_empty()) {
            return Some(vec![
                "execution capsule parent gate ledger is missing".to_owned()
            ]);
        }
        let Some(ledger_obj) = ledger.as_object() else {
            return Some(vec![
                "execution capsule parent gate ledger is malformed".to_owned()
            ]);
        };
        if ledger_obj.get("invalid_json").is_some_and(Self::truthy) {
            return Some(vec![
                "execution capsule parent gate ledger is not valid JSON".to_owned(),
            ]);
        }
        let recorded_str = ledger_obj.get("preflight_evidence")?.as_str()?;
        if recorded_str.is_empty() || recorded_str.starts_with('~') {
            return None;
        }
        let recorded_path = Path::new(recorded_str);
        if !recorded_path.is_absolute() {
            return None;
        }
        let recorded_resolved = IncrementalFinishScope::resolve_like_python(recorded_path)?;
        let observed_resolved = IncrementalFinishScope::resolve_like_python(evidence_path)?;
        let observed_hash = format!("{:x}", Sha256::digest(preflight_bytes?));
        let checked = CapsuleLedger::check(&json!({
            "ledger": ledger,
            "recorded_path": recorded_resolved.to_str()?,
            "observed_path": observed_resolved.to_str()?,
            "observed_hash": observed_hash,
            "observed_route": observed_route,
        }))?;
        checked
            .get("failures")?
            .as_array()?
            .iter()
            .map(|item| item.as_str().map(str::to_owned))
            .collect()
    }

    pub(super) fn dedup_ordered(failures: Vec<String>) -> Vec<String> {
        let mut seen = HashSet::new();
        let mut out = Vec::with_capacity(failures.len());
        for item in failures {
            if seen.insert(item.clone()) {
                out.push(item);
            }
        }
        out
    }

    fn resolve_recorded_path(value: Option<&Value>) -> Option<Option<PathBuf>> {
        let Some(value) = value else {
            return Some(None);
        };
        let text = value.as_str()?;
        if text.is_empty() || text.starts_with('~') {
            return None;
        }
        let path = Path::new(text);
        if !path.is_absolute() {
            return None;
        }
        Some(Some(IncrementalFinishScope::resolve_like_python(path)?))
    }

    fn truthy(value: &Value) -> bool {
        match value {
            Value::Null => false,
            Value::Bool(val) => *val,
            Value::Number(val) => val.as_u64() != Some(0),
            Value::String(val) => !val.is_empty(),
            Value::Array(val) => !val.is_empty(),
            Value::Object(val) => !val.is_empty(),
        }
    }
}
