//! owner: bounded canonical verification preflight/ledger binding, race-check digests, and review attestation scope reads.
//! allowed imports: PythonText, serde_json, sha2, libc open flags and read-only std filesystem/IO helpers.
//! forbidden imports: test/provider execution, lifecycle writes, git mutations, and settlement.
//! callers/tests: agent_verification_receipts, test_agent_verification_receipts, test_native_verification_receipts_and_dispatch.
//! verification: symlink/noncanonical rejection, size caps, foreign-binding refusals, and attestation pathspec coverage.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::{fs, io::Read, path::Path};

const MAX_PREFLIGHT_BYTES: usize = 1024 * 1024;
const MAX_LEDGER_BYTES: usize = 8 * 1024 * 1024;
const MAX_ATTESTATION_BYTES: usize = 4 * 1024 * 1024;

pub(super) fn evaluate(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "bound_preflight" => bound_preflight(obj),
        "verify_unchanged" => verify_unchanged(obj),
        "review_attestation_read" => review_attestation_read(obj),
        _ => None,
    }
}

fn resume_generation(record: &Map<String, Value>) -> Option<u64> {
    // Only legacy records without a generation default to zero. Defer
    // unsupported values (including wider integers) to the Python reader.
    match record.get("resume_generation") {
        None => Some(0),
        Some(value) => value.as_u64(),
    }
}

fn bound_preflight(obj: &Map<String, Value>) -> Option<Value> {
    let project = obj.get("project")?.as_str()?;
    let state_dir = fs::canonicalize(obj.get("state_dir")?.as_str()?).ok()?;
    let path = Path::new(obj.get("evidence_path")?.as_str()?);
    let ledger_path = Path::new(obj.get("ledger_path")?.as_str()?);
    let run = obj.get("run")?.as_object()?;
    let rules_arg = obj.get("rules").and_then(Value::as_str);

    let Ok(resolved_path) = fs::canonicalize(path) else {
        return None;
    };
    if !resolved_path.starts_with(&state_dir) {
        return Some(err("foreign_verification_path"));
    }
    let raw = match read_bounded_canonical(path, MAX_PREFLIGHT_BYTES)? {
        Ok(bytes) => bytes,
        Err(reason) => return Some(err(reason)),
    };
    let Ok(preflight_val) = serde_json::from_slice::<Value>(&raw) else {
        return Some(err("invalid_execution_evidence"));
    };
    let Some(preflight) = preflight_val.as_object() else {
        return Some(err("invalid_verification_binding"));
    };
    let Some(preflight_rules) = preflight.get("rules").and_then(Value::as_str) else {
        return Some(err("invalid_verification_binding"));
    };
    let expected_rules = match rules_arg {
        Some(r) => r.to_owned(),
        None => match fs::canonicalize(preflight_rules) {
            Ok(p) => p.to_string_lossy().into_owned(),
            Err(_) => return Some(err("foreign_preflight_binding")),
        },
    };
    if !run.get("run_id").is_some_and(nonblank)
        || preflight.get("agent_run_id") != run.get("run_id")
        || preflight.get("project").and_then(Value::as_str) != Some(project)
        || preflight_rules != expected_rules
    {
        return Some(err("foreign_preflight_binding"));
    }
    let Some(route) = preflight.get("route").and_then(Value::as_object) else {
        return Some(err("invalid_verification_binding"));
    };
    let has_gate = route
        .get("gates")
        .and_then(Value::as_array)
        .is_some_and(|gates| {
            gates.iter().all(nonblank)
                && gates
                    .iter()
                    .filter_map(Value::as_str)
                    .any(|g| matches!(g, "tests" | "review hook"))
        });
    let Some(session) = preflight.get("runtime_session").and_then(Value::as_object) else {
        return Some(err("invalid_verification_binding"));
    };
    let has_runtime = session.get("runtime").is_some_and(nonblank);
    let has_session_id = session.get("session_id").is_some_and(nonblank);
    if !has_gate
        || !has_runtime
        || !has_session_id
        || resume_generation(session)? != resume_generation(run)?
    {
        return Some(err("invalid_verification_binding"));
    }

    let ledger_raw = match read_bounded_canonical(ledger_path, MAX_LEDGER_BYTES)? {
        Ok(bytes) => bytes,
        Err(reason) => return Some(err(reason)),
    };
    Some(json!({
        "ok": true,
        "preflight": preflight_val,
        "preflight_sha256": sha256_hex(&raw),
        "ledger_sha256": sha256_hex(&ledger_raw),
    }))
}

fn verify_unchanged(obj: &Map<String, Value>) -> Option<Value> {
    let path = Path::new(obj.get("evidence_path")?.as_str()?);
    let ledger_path = Path::new(obj.get("ledger_path")?.as_str()?);
    let preflight_sha = obj.get("preflight_sha256")?.as_str()?;
    let ledger_sha = obj.get("ledger_sha256")?.as_str()?;

    let ledger_raw = match read_bounded_canonical(ledger_path, MAX_LEDGER_BYTES)? {
        Ok(bytes) => bytes,
        Err(reason) => return Some(err(reason)),
    };
    let preflight_raw = match read_bounded_canonical(path, MAX_PREFLIGHT_BYTES)? {
        Ok(bytes) => bytes,
        Err(reason) => return Some(err(reason)),
    };
    if sha256_hex(&ledger_raw) != ledger_sha || sha256_hex(&preflight_raw) != preflight_sha {
        return Some(err("verification_changed_during_read"));
    }
    match obj.get("nonce") {
        None => Some(json!({"ok": true})),
        Some(value) => {
            let nonce = value.as_str()?;
            (nonce.len() == 32 && nonce.bytes().all(|c| c.is_ascii_hexdigit()))
                .then(|| json!({"ok": true, "nonce": nonce}))
        }
    }
}

fn review_attestation_read(obj: &Map<String, Value>) -> Option<Value> {
    let att_path = Path::new(obj.get("attestation_path")?.as_str()?);
    let file_path = obj.get("file_path")?.as_str()?;
    let raw = match read_bounded_canonical(att_path, MAX_ATTESTATION_BYTES)? {
        Ok(bytes) => bytes,
        Err(reason) => return Some(err(reason)),
    };
    let Ok(record) = serde_json::from_slice::<Value>(&raw) else {
        return Some(err("invalid_source_review"));
    };
    let Some(map) = record.as_object() else {
        return Some(err("invalid_source_review"));
    };
    let scope = map
        .get("review_scope")
        .and_then(Value::as_str)
        .unwrap_or("");
    let covered = map
        .get("review_paths")
        .and_then(Value::as_array)
        .is_some_and(|paths| paths.iter().any(|p| p.as_str() == Some(file_path)));
    if !scope.starts_with("pathspec:") || !covered {
        return Some(err("missing_review_file_coverage"));
    }
    if let Some(binding) = obj.get("ledger_binding") {
        let [id, ledger_scope, fingerprint] = binding.as_array()?.as_slice() else {
            return None;
        };
        if map.get("attestation_id")?.as_str()? != id.as_str()?
            || scope != ledger_scope.as_str()?
            || map.get("review_paths_fingerprint")?.as_str()? != fingerprint.as_str()?
        {
            return Some(err("stale_or_invalid_source_review"));
        }
    }
    Some(json!({"ok": true, "record": record}))
}

fn read_bounded_canonical(path: &Path, limit: usize) -> Option<Result<Vec<u8>, &'static str>> {
    let meta = fs::symlink_metadata(path).ok()?;
    if !meta.is_file() {
        return Some(Err("noncanonical_verification_path"));
    }
    let resolved = fs::canonicalize(path).ok()?;
    if resolved != path {
        return Some(Err("noncanonical_verification_path"));
    }
    let mut options = fs::OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    let file = options.open(path).ok()?;
    if !file.metadata().ok()?.is_file() {
        return Some(Err("noncanonical_verification_path"));
    }
    let mut data = Vec::new();
    file.take((limit + 1) as u64).read_to_end(&mut data).ok()?;
    if data.len() > limit {
        return Some(Err("oversized_verification_evidence"));
    }
    Some(Ok(data))
}

fn sha256_hex(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

fn err(reason: &str) -> Value {
    json!({"ok": false, "reason": reason})
}

fn nonblank(value: &Value) -> bool {
    value
        .as_str()
        .is_some_and(|text| !text.trim_matches(PythonText::whitespace).is_empty())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn checks_every_gate_and_replies_to_only_the_current_recheck() {
        let dir = fs::canonicalize(std::env::temp_dir()).unwrap();
        let dir = dir.join(format!("moru-binding-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let path = dir.join("preflight.json");
        let mut preflight = json!({
            "agent_run_id": "run", "project": dir, "rules": dir,
            "route": {"gates": ["tests", "report"]},
            "runtime_session": {"runtime": "claude", "session_id": "session"}
        });
        let request = json!({
            "mode": "bound_preflight", "project": dir, "state_dir": dir, "rules": dir,
            "evidence_path": path, "ledger_path": path, "run": {"run_id": "run"}
        });
        fs::write(&path, preflight.to_string()).unwrap();
        let bound = evaluate(&request).unwrap();
        assert_eq!(bound["ok"], true);
        let mut recheck = json!({
            "mode": "verify_unchanged", "evidence_path": path, "ledger_path": path,
            "preflight_sha256": bound["preflight_sha256"], "ledger_sha256": bound["ledger_sha256"]
        });
        assert_eq!(evaluate(&recheck), Some(json!({"ok": true})));
        let nonce = "f".repeat(32);
        recheck["nonce"] = json!(nonce);
        assert_eq!(
            evaluate(&recheck),
            Some(json!({"ok": true, "nonce": nonce}))
        );
        preflight["route"]["gates"][1] = json!(true);
        fs::write(&path, preflight.to_string()).unwrap();
        assert_eq!(
            evaluate(&request),
            Some(err("invalid_verification_binding"))
        );
        assert_eq!(
            evaluate(&recheck),
            Some(err("verification_changed_during_read"))
        );
        preflight["route"]["gates"] = json!(["review hook"]);
        preflight["runtime_session"]["runtime"] = json!("\u{1f}");
        fs::write(&path, preflight.to_string()).unwrap();
        assert_eq!(
            evaluate(&request),
            Some(err("invalid_verification_binding"))
        );
        fs::remove_file(path).unwrap();
        fs::remove_dir(dir).unwrap();
    }

    #[test]
    fn only_missing_generations_default_to_zero() {
        assert_eq!(resume_generation(&Map::new()), Some(0));
        for value in [0, 1, u64::MAX] {
            let row = json!({"resume_generation": value});
            assert_eq!(resume_generation(row.as_object().unwrap()), Some(value));
        }
        for value in [json!(null), json!(false), json!("0"), json!(0.0), json!(-1)] {
            let row = json!({"resume_generation": value});
            assert_eq!(resume_generation(row.as_object().unwrap()), None);
        }
    }

    #[test]
    fn validates_review_attestation_scope_and_rejects_uncovered_path() {
        let dir = fs::canonicalize(std::env::temp_dir()).unwrap();
        let path = dir.join(format!("moru-att-{}.json", std::process::id()));
        fs::write(
            &path,
            r#"{"attestation_id":"a1","review_paths_fingerprint":"paths","review_scope":"pathspec:src/a.py","review_paths":["src/a.py"]}"#,
        )
        .unwrap();
        let ok = evaluate(&json!({
            "mode": "review_attestation_read",
            "attestation_path": path.to_string_lossy(),
            "file_path": "src/a.py"
        }))
        .unwrap();
        assert_eq!(ok["ok"], true);
        let stale = evaluate(&json!({
            "mode":"review_attestation_read", "attestation_path":path.to_string_lossy(),
            "file_path":"src/a.py", "ledger_binding":["a2","pathspec:src/a.py","paths"]
        }))
        .unwrap();
        assert_eq!(stale, err("stale_or_invalid_source_review"));
        let miss = evaluate(&json!({
            "mode": "review_attestation_read",
            "attestation_path": path.to_string_lossy(),
            "file_path": "src/b.py"
        }))
        .unwrap();
        assert_eq!(
            miss,
            json!({"ok": false, "reason": "missing_review_file_coverage"})
        );
        let _ = fs::remove_file(&path);
    }
}
