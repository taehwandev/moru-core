//! owner: fail-closed structural failure-repair receipt containment, binding, allowlist, and identity validation.
//! allowed imports: serde_json, sha2, and read-only std filesystem/path helpers.
//! forbidden imports: shell/command execution, lifecycle writes, git mutations, and provider calls.
//! callers/tests: agent_repair_receipt_validation, test_agent_repair_verification, test_agent_repair_gate_receipt, test_native_repair_receipt_validation.
//! verification: containment rejection, JSON object check, expected-field binding, allowlist/selector policy, and SHA-256 identity validation.

use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::{fs, path::Path};

const SCHEMA_VERSION: i64 = 1;
const ERR_CONTAINMENT: &str = "--repair-evidence must name a project-local structural repair receipt";
const ERR_JSON_OBJ: &str = "--repair-evidence repair receipt must be a JSON object";
const ERR_TARGET: &str = "--repair-target must name an existing file under project or rules root";
const RECEIPT_CORE_FIELDS: [&str; 12] = [
    "checkpoint", "failure_signature", "preflight_evidence_sha256", "returncode",
    "route_fingerprint", "schema_version", "status", "target_relative",
    "target_scope", "target_sha256", "test_selector", "verification_kind",
];

pub(super) fn evaluate(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let state_dir = Path::new(obj.get("state_dir")?.as_str()?);
    let receipt_path = Path::new(obj.get("receipt_path")?.as_str()?);
    let checkpoint = obj.get("checkpoint")?.as_str()?.trim();
    let failure_signature = obj.get("failure_signature")?.as_str()?;
    let preflight_evidence_sha256 = obj.get("preflight_evidence_sha256")?.as_str()?;
    let route_fingerprint = obj.get("route_fingerprint")?.as_str()?;

    let (Ok(resolved_state), Ok(resolved_receipt)) =
        (fs::canonicalize(state_dir), fs::canonicalize(receipt_path))
    else {
        return Some(fail_single(ERR_CONTAINMENT));
    };
    if !resolved_receipt.starts_with(&resolved_state) {
        return Some(fail_single(ERR_CONTAINMENT));
    }
    if !resolved_receipt.is_file() {
        return Some(fail_single(ERR_CONTAINMENT));
    }
    let Ok(raw_text) = read_receipt(&resolved_receipt) else {
        return Some(fail_single(ERR_CONTAINMENT));
    };
    if let Some(digest) = obj.get("receipt_sha256") {
        if digest.as_str()? != sha256_hex(raw_text.as_bytes()) {
            return Some(fail_single("repair receipt changed during validation"));
        }
    }
    let Ok(receipt_val) = serde_json::from_str::<Value>(&raw_text) else {
        return Some(fail_single(ERR_CONTAINMENT));
    };
    let Some(receipt) = receipt_val.as_object() else {
        return Some(fail_single(ERR_JSON_OBJ));
    };

    let Some(target_path_str) = obj.get("target_path").and_then(Value::as_str) else {
        return Some(fail_single(ERR_TARGET));
    };
    let target_path = Path::new(target_path_str);
    if !target_path.is_file() {
        return Some(fail_single(ERR_TARGET));
    }
    let target_scope = obj.get("target_scope")?.as_str()?;
    let target_relative = obj.get("target_relative")?.as_str()?;
    let target_sha256 = sha256_hex(&fs::read(target_path).ok()?);

    if let Some(digest) = obj.get("target_sha256") {
        if digest.as_str()? != target_sha256 {
            return Some(fail_single("repair target changed during validation"));
        }
    }
    let mut failures: Vec<String> = Vec::new();
    check_i64(receipt, "schema_version", SCHEMA_VERSION, &mut failures);
    for (field, expected) in [
        ("checkpoint", checkpoint),
        ("failure_signature", failure_signature),
        ("preflight_evidence_sha256", preflight_evidence_sha256),
        ("route_fingerprint", route_fingerprint),
        ("target_scope", target_scope),
        ("target_relative", target_relative),
        ("target_sha256", target_sha256.as_str()),
    ] {
        check_str(receipt, field, expected, &mut failures);
    }
    check_i64(receipt, "returncode", 0, &mut failures);
    check_str(receipt, "status", "SUCCESS", &mut failures);

    let verification_kind = py_str_or_empty(receipt.get("verification_kind"));
    let test_selector = py_str_or_empty(receipt.get("test_selector"));
    if !matches!(
        verification_kind.as_str(),
        "py_compile" | "unittest" | "vibeguard" | "workflow_validate"
    ) {
        failures.push("repair receipt verification_kind is not allowlisted".to_owned());
    }
    if verification_kind == "py_compile"
        && target_path.extension().and_then(|ext| ext.to_str()) != Some("py")
    {
        failures.push("py_compile repair receipt requires a Python repair target".to_owned());
    }
    if verification_kind == "unittest" && !is_valid_unittest_selector(&test_selector) {
        failures.push("unittest repair receipt has an invalid selector".to_owned());
    }
    if verification_kind != "unittest" && !test_selector.is_empty() {
        failures.push("repair receipt test_selector is only allowed for unittest".to_owned());
    }
    if !receipt_identity_is_valid(receipt) {
        failures.push("repair receipt identity is invalid or has been modified".to_owned());
    }

    if !failures.is_empty() {
        return Some(json!({"ok": false, "failures": failures}));
    }
    Some(json!({"ok": true, "verification_kind": verification_kind, "test_selector": test_selector}))
}

fn read_receipt(path: &Path) -> std::io::Result<String> {
    use std::io::Read;
    let mut options = fs::OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW);
    }
    let file = options.open(path)?;
    if !file.metadata()?.is_file() {
        return Err(std::io::ErrorKind::InvalidData.into());
    }
    let mut text = String::new();
    file.take(1_048_577).read_to_string(&mut text)?;
    if text.len() > 1_048_576 {
        return Err(std::io::ErrorKind::InvalidData.into());
    }
    Ok(text)
}

fn check_i64(receipt: &Map<String, Value>, field: &str, expected: i64, failures: &mut Vec<String>) {
    if receipt.get(field).and_then(Value::as_i64) != Some(expected) {
        failures.push(format!("repair receipt field '{field}' does not match current repair state"));
    }
}

fn check_str(receipt: &Map<String, Value>, field: &str, expected: &str, failures: &mut Vec<String>) {
    if receipt.get(field).and_then(Value::as_str) != Some(expected) {
        failures.push(format!("repair receipt field '{field}' does not match current repair state"));
    }
}

fn is_valid_unittest_selector(selector: &str) -> bool {
    let bytes = selector.as_bytes();
    !bytes.is_empty()
        && bytes.len() <= 201
        && (bytes[0].is_ascii_alphabetic() || bytes[0] == b'_')
        && bytes[1..].iter().all(|&b| b.is_ascii_alphanumeric() || b == b'_' || b == b'.')
}

fn receipt_identity_is_valid(receipt: &Map<String, Value>) -> bool {
    let receipt_id = py_str_or_empty(receipt.get("receipt_id"));
    if receipt_id.len() != 24 || !receipt_id.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')) {
        return false;
    }
    let mut encoded = String::with_capacity(512);
    encoded.push('{');
    for (index, field) in RECEIPT_CORE_FIELDS.iter().enumerate() {
        if index > 0 {
            encoded.push(',');
        }
        write_python_json_string(field, &mut encoded);
        encoded.push(':');
        write_python_json_compact(receipt.get(*field).unwrap_or(&Value::Null), &mut encoded);
    }
    encoded.push('}');
    receipt_id == sha256_hex(encoded.as_bytes())[..24]
}

fn write_python_json_compact(value: &Value, out: &mut String) {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(true) => out.push_str("true"),
        Value::Bool(false) => out.push_str("false"),
        Value::Number(n) => out.push_str(&n.to_string()),
        Value::String(s) => write_python_json_string(s, out),
        Value::Array(items) => {
            out.push('[');
            for (index, item) in items.iter().enumerate() {
                if index > 0 { out.push(','); }
                write_python_json_compact(item, out);
            }
            out.push(']');
        }
        Value::Object(map) => {
            let mut entries: Vec<(&String, &Value)> = map.iter().collect();
            entries.sort_by(|(a, _), (b, _)| a.cmp(b));
            out.push('{');
            for (index, (k, v)) in entries.into_iter().enumerate() {
                if index > 0 { out.push(','); }
                write_python_json_string(k, out);
                out.push(':');
                write_python_json_compact(v, out);
            }
            out.push('}');
        }
    }
}

fn write_python_json_string(text: &str, out: &mut String) {
    out.push('"');
    for ch in text.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\u{0008}' => out.push_str("\\b"),
            '\u{000c}' => out.push_str("\\f"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c if c.is_ascii() => out.push(c),
            c => {
                let mut buf = [0u16; 2];
                for unit in c.encode_utf16(&mut buf) {
                    out.push_str(&format!("\\u{:04x}", unit));
                }
            }
        }
    }
    out.push('"');
}

fn py_str_or_empty(value: Option<&Value>) -> String {
    match value {
        None | Some(Value::Null) | Some(Value::Bool(false)) => String::new(),
        Some(Value::Bool(true)) => "True".to_owned(),
        Some(Value::Number(n)) if n.as_f64().is_some_and(|v| v == 0.0) => String::new(),
        Some(Value::Number(n)) => n.to_string(),
        Some(Value::String(s)) => s.clone(),
        Some(Value::Array(a)) if a.is_empty() => String::new(),
        Some(Value::Object(o)) if o.is_empty() => String::new(),
        Some(other) => other.to_string(),
    }
}

fn sha256_hex(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

fn fail_single(message: &str) -> Value {
    json!({"ok": false, "failures": [message]})
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_matching_receipt_and_rejects_tampering_and_escape() {
        let root = fs::canonicalize(std::env::temp_dir())
            .unwrap()
            .join(format!("moru-repair-receipt-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        let state_dir = root.join(".moru");
        fs::create_dir_all(&state_dir).unwrap();
        let target = root.join("target.py");
        fs::write(&target, b"VALUE = 1\n").unwrap();
        let mut core = json!({
            "schema_version": 1, "checkpoint": "tests", "failure_signature": "sig-a",
            "preflight_evidence_sha256": "p".repeat(64), "route_fingerprint": "r".repeat(64),
            "target_scope": "project", "target_relative": "target.py",
            "target_sha256": sha256_hex(b"VALUE = 1\n"), "verification_kind": "py_compile",
            "test_selector": "", "returncode": 0, "status": "SUCCESS"
        });
        let mut encoded = String::new();
        write_python_json_compact(&core, &mut encoded);
        let receipt_id = sha256_hex(encoded.as_bytes())[..24].to_owned();
        core.as_object_mut().unwrap().insert("receipt_id".to_owned(), json!(receipt_id));
        let receipt_path = state_dir.join("receipt.json");
        fs::write(&receipt_path, serde_json::to_string(&core).unwrap()).unwrap();

        let req = |rpath: &Path, with_target: bool| {
            let mut m = json!({
                "state_dir": state_dir.to_string_lossy(), "receipt_path": rpath.to_string_lossy(),
                "checkpoint": "tests", "failure_signature": "sig-a",
                "preflight_evidence_sha256": "p".repeat(64), "route_fingerprint": "r".repeat(64)
            });
            if with_target {
                let o = m.as_object_mut().unwrap();
                o.insert("target_path".to_owned(), json!(target.to_string_lossy()));
                o.insert("target_scope".to_owned(), json!("project"));
                o.insert("target_relative".to_owned(), json!("target.py"));
            }
            evaluate(&m).unwrap()
        };
        assert_eq!(req(&receipt_path, true), json!({"ok": true, "verification_kind": "py_compile", "test_selector": ""}));

        let outside = root.join("outside.json");
        fs::write(&outside, "{}").unwrap();
        let escaped = req(&outside, false);
        assert_eq!(escaped["ok"], false);
        assert!(escaped["failures"][0].as_str().unwrap().contains("structural repair receipt"));

        core.as_object_mut().unwrap().insert("checkpoint".to_owned(), json!("handoff"));
        fs::write(&receipt_path, serde_json::to_string(&core).unwrap()).unwrap();
        let bad = req(&receipt_path, true);
        assert_eq!(bad["ok"], false);
        assert!(bad["failures"].as_array().unwrap().iter().any(|v| v.as_str().unwrap().contains("invalid or has been modified")));
        let _ = fs::remove_dir_all(&root);
    }
}
