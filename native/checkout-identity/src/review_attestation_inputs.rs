//! owner: review attestation subject normalization, canonical SHA-256, and record input validation.
//! allowed imports: PythonText, serde_json, sha2, std::collections::{BTreeMap, BTreeSet}.
//! forbidden imports: filesystem, git/process execution, network, and ledger writes.
//! callers/tests: review_attestation_policy.rs and scripts/agent_review_attestation.py.
//! verification: exact subject normalization, canonical ASCII SHA-256 parity, and input checks.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};

const MAX_PATHS: usize = 4096;
const LOCAL_CONFIG_PATHS: [&str; 4] = [
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".codex/config.toml",
    ".codex/hooks.json",
];

pub(super) struct AttestationInputs;

impl AttestationInputs {
    pub(super) fn is_sha256(value: Option<&Value>) -> bool {
        let Some(text) = value.and_then(Value::as_str) else {
            return false;
        };
        text.len() == 64 && text.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    }

    pub(super) fn canonical_sha256(value: &Value) -> Option<String> {
        let normalized = sorted_value(value)?;
        let raw = serde_json::to_string(&normalized).ok()?;
        // Python ensure_ascii escapes DEL as well as non-ASCII characters.
        let encoded = if raw.bytes().any(|b| b >= 0x7f) {
            PythonText::escape_json_unicode(&raw)
        } else {
            raw
        };
        Some(format!("{:x}", Sha256::digest(encoded.as_bytes())))
    }

    pub(super) fn normalize_subject(value: Option<&Value>) -> Result<Value, &'static str> {
        let Some(subject) = value else {
            return Ok(json!({"kind": "working-tree"}));
        };
        if subject.is_null() {
            return Ok(json!({"kind": "working-tree"}));
        }
        let Some(map) = subject.as_object() else {
            return Err("review attestation subject is invalid");
        };
        if map.len() == 1 && map.get("kind").and_then(Value::as_str) == Some("working-tree") {
            return Ok(json!({"kind": "working-tree"}));
        }
        if map.get("kind").and_then(Value::as_str) == Some("local-config") {
            return normalize_local_config(map);
        }
        if map.len() != 3
            || !map.contains_key("kind")
            || !map.contains_key("base_sha")
            || !map.contains_key("head_sha")
        {
            return Err("review attestation subject is invalid");
        }
        if map.get("kind").and_then(Value::as_str) != Some("commit-range") {
            return Err("review attestation subject kind is invalid");
        }
        let base_sha = map.get("base_sha").and_then(Value::as_str).unwrap_or("");
        let head_sha = map.get("head_sha").and_then(Value::as_str).unwrap_or("");
        if !is_git_sha(base_sha) || !is_git_sha(head_sha) || base_sha == head_sha {
            return Err("review attestation commit range SHAs are invalid");
        }
        Ok(json!({"kind": "commit-range", "base_sha": base_sha, "head_sha": head_sha}))
    }

    pub(super) fn validate_record_inputs(payload: &Value) -> Option<Value> {
        let map = payload.as_object()?;
        if map.len() != 10 {
            return None;
        }
        let scope = map
            .get("scope")?
            .as_str()?
            .trim_matches(PythonText::whitespace);
        let paths_arr = map.get("paths")?.as_array()?;
        if paths_arr.len() > MAX_PATHS {
            return None;
        }
        let mut paths = Vec::with_capacity(paths_arr.len());
        let mut seen = BTreeSet::new();
        let mut duplicate_or_empty = false;
        for item in paths_arr {
            let p = item.as_str()?;
            if p.is_empty() || !seen.insert(p) {
                duplicate_or_empty = true;
            }
            paths.push(Value::String(p.to_string()));
        }
        if scope.is_empty() || duplicate_or_empty {
            return Some(json!({"ok": false, "error": "review attestation requires one exact normalized review scope"}));
        }
        let count_val = map.get("changed_path_count")?;
        if count_val.is_boolean() {
            return None;
        }
        let count = count_val.as_i64()?;
        if count < 0 {
            return Some(json!({"ok": false, "error": "review attestation changed path count cannot be negative"}));
        }
        let run_id = map
            .get("run_id")?
            .as_str()?
            .trim_matches(PythonText::whitespace);
        if run_id.is_empty() {
            return Some(json!({"ok": false, "error": "review attestation requires a bound agent run id"}));
        }
        let outcome = map
            .get("review_outcome")?
            .as_str()?
            .trim_matches(PythonText::whitespace)
            .to_ascii_lowercase();
        let reported_findings = map.get("reported_findings")?.as_bool()?;
        if outcome != "pass" && !(outcome == "findings" && reported_findings) {
            return Some(json!({"ok": false, "error": "review attestation requires review outcome pass"}));
        }
        for (key, msg) in [
            ("workflow_validate_rc", "review attestation requires successful workflow validation"),
            ("diff_check_rc", "review attestation requires successful diff check"),
            ("vibeguard_rc", "review attestation requires successful VibeGuard execution"),
        ] {
            let rc_val = map.get(key)?;
            if rc_val.is_boolean() {
                return None;
            }
            if rc_val.as_i64() != Some(0) {
                return Some(json!({"ok": false, "error": msg}));
            }
        }
        let subject = match Self::normalize_subject(map.get("review_subject")) {
            Ok(s) => s,
            Err(err) => return Some(json!({"ok": false, "error": err})),
        };
        let paths_fp = Self::canonical_sha256(&Value::Array(paths))?;
        let subject_fp = Self::canonical_sha256(&subject)?;
        Some(json!({
            "ok": true,
            "run_id": run_id,
            "subject": subject,
            "review_paths_fingerprint": paths_fp,
            "review_subject_fingerprint": subject_fp,
        }))
    }
}

fn is_git_sha(text: &str) -> bool {
    matches!(text.len(), 40 | 64) && text.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn sorted_value(value: &Value) -> Option<Value> {
    match value {
        Value::Null | Value::Bool(_) => Some(value.clone()),
        Value::Number(n) if n.is_i64() || n.is_u64() => Some(value.clone()),
        Value::Number(_) => None,
        Value::String(_) => Some(value.clone()),
        Value::Array(items) => {
            let mut out = Vec::with_capacity(items.len());
            for item in items {
                out.push(sorted_value(item)?);
            }
            Some(Value::Array(out))
        }
        Value::Object(map) => {
            let mut ordered = BTreeMap::new();
            for (k, v) in map {
                ordered.insert(k.clone(), sorted_value(v)?);
            }
            let mut out = Map::with_capacity(ordered.len());
            for (k, v) in ordered {
                out.insert(k, v);
            }
            Some(Value::Object(out))
        }
    }
}

fn normalize_local_config(map: &Map<String, Value>) -> Result<Value, &'static str> {
    if map.len() != 2 || !map.contains_key("files") {
        return Err("review attestation local config subject is invalid");
    }
    let Some(files) = map.get("files").and_then(Value::as_array) else {
        return Err("review attestation local config files are invalid");
    };
    if files.is_empty() || files.len() > LOCAL_CONFIG_PATHS.len() {
        return Err("review attestation local config files are invalid");
    }
    let mut seen = BTreeSet::new();
    let mut normalized = Vec::with_capacity(files.len());
    for rec in files {
        let Some(obj) = rec.as_object() else {
            return Err("review attestation local config file record is invalid");
        };
        if obj.len() != 3
            || !obj.contains_key("path")
            || !obj.contains_key("sha256")
            || !obj.contains_key("size_bytes")
        {
            return Err("review attestation local config file record is invalid");
        }
        let Some(p) = obj.get("path").and_then(Value::as_str) else {
            return Err("review attestation local config file record is invalid");
        };
        let size = obj.get("size_bytes").filter(|v| !v.is_boolean()).and_then(Value::as_u64);
        if !LOCAL_CONFIG_PATHS.contains(&p)
            || !seen.insert(p)
            || !AttestationInputs::is_sha256(obj.get("sha256"))
            || size.is_none()
        {
            return Err("review attestation local config file record is invalid");
        }
        normalized.push(rec.clone());
    }
    Ok(json!({"kind": "local-config", "files": normalized}))
}
