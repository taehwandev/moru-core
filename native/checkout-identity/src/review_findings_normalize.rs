//! owner: review finding batch normalization, deterministic ID hashing, and source binding.
//! allowed imports: serde_json, sha2, std::collections::BTreeSet, review resolution, context and packet transport.
//! forbidden imports: filesystem, git/process execution, network, and gate mutation.
//! callers/tests: scripts/agent_review_findings.py and tests/test_agent_review_findings.py.
//! verification: deterministic IDs, UTF-8 byte truncation, observed-only closure, and inline tests.

#[path = "review_findings_resolve.rs"]
mod resolve;

use resolve::FindingResolution;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;

const MAX_FINDINGS_LIMIT: usize = 256;

pub(super) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "review-findings-normalize" => normalize_batch(payload),
        "review-findings-summary" if payload.get("summary_rows").is_some() => {
            crate::review_finding_context::project(payload)
        }
        "review-findings-summary" => FindingResolution::build_summary(payload),
        _ => None,
    }
}

fn utf8_truncate(value: &str, max_bytes: usize) -> &str {
    if value.len() <= max_bytes {
        return value;
    }
    let mut end = max_bytes;
    while end > 0 && !value.is_char_boundary(end) {
        end -= 1;
    }
    &value[..end]
}

fn valid_sha(value: Option<&Value>) -> Option<String> {
    let text = value?.as_str()?.to_ascii_lowercase();
    if text.len() == 64 && text.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')) {
        Some(text)
    } else {
        None
    }
}

fn valid_id(text: &str) -> bool {
    let bytes = text.as_bytes();
    !bytes.is_empty()
        && bytes.len() <= 64
        && bytes[0].is_ascii_alphanumeric()
        && bytes[1..]
            .iter()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b':' | b'/' | b'-'))
}

fn finding_id(item: &Map<String, Value>, file: &str, line: i64, severity: &str, claim: &str) -> Option<String> {
    if let Some(s) = item.get("id").or_else(|| item.get("finding_id")).and_then(Value::as_str) {
        if valid_id(s) {
            return Some(s.to_string());
        }
    }
    let second = match item.get("symbol") {
        None | Some(Value::Null) | Some(Value::Bool(false)) => json!(line),
        Some(Value::String(s)) if s.is_empty() => json!(line),
        Some(Value::String(s)) => Value::String(s.clone()),
        Some(Value::Number(n)) if n.as_i64() == Some(0) => json!(line),
        Some(Value::Number(n)) if n.is_i64() || n.is_u64() => Value::Number(n.clone()),
        _ => return None,
    };
    let encoded = format!(
        "[{}, {}, {}, {}]",
        serde_json::to_string(file).ok()?,
        serde_json::to_string(&second).ok()?,
        serde_json::to_string(severity).ok()?,
        serde_json::to_string(claim).ok()?,
    );
    let digest = format!("{:x}", Sha256::digest(encoded.as_bytes()));
    Some(format!("f-{}", &digest[..12]))
}

fn clean_str(value: Option<&Value>) -> Option<String> {
    match value {
        None | Some(Value::Null) => Some(String::new()),
        Some(Value::String(s)) => Some(s.clone()),
        _ => None,
    }
}

fn normalize_reference(value: Option<&Value>) -> Option<Map<String, Value>> {
    let mut out = Map::new();
    let Some(obj) = value.and_then(Value::as_object) else {
        return Some(out);
    };
    for (key, limit) in [
        ("kind", 32usize), ("outcome", 32), ("file", 160), ("finding_id", 64),
        ("selector", 240), ("receipt_ref", 160), ("execution_id", 64),
    ] {
        if let Some(v) = obj.get(key) {
            if !v.is_null() && v != &Value::Bool(false) && v.as_str() != Some("") {
                out.insert(key.to_string(), Value::String(utf8_truncate(v.as_str()?, limit).to_string()));
            }
        }
    }
    for key in ["exit_code", "tests_run", "executed"] {
        if let Some(n) = obj.get(key).filter(|v| !v.is_boolean()).and_then(Value::as_i64) {
            out.insert(key.to_string(), json!(n));
        }
    }
    if let Some(sha) = valid_sha(obj.get("source_sha256")) {
        out.insert("source_sha256".to_string(), Value::String(sha));
    }
    Some(out)
}

fn normalize_verification(value: Option<&Value>) -> Option<Map<String, Value>> {
    let Some(obj) = value.and_then(Value::as_object) else {
        return Some(Map::new());
    };
    let mut result = normalize_reference(Some(&Value::Object(obj.clone())))?;
    for key in ["before_fail", "after_pass"] {
        if let Some(sub) = obj.get(key) {
            result.insert(key.to_string(), Value::Object(normalize_reference(Some(sub))?));
        }
    }
    Some(result)
}

fn build_source_binding(item: &Map<String, Value>, file: &str, snapshots: &Map<String, Value>) -> Map<String, Value> {
    let empty = Map::new();
    let raw_binding = item.get("source_binding").and_then(Value::as_object).unwrap_or(&empty);
    let snap = snapshots.get(file).and_then(Value::as_object);
    let current = snap.and_then(|s| valid_sha(s.get("sha256")));
    // Python selects the first nonempty source before validating its digest.
    let source = [
        raw_binding.get("original_sha256"),
        item.get("original_sha256"),
        item.get("source_sha256"),
    ]
    .into_iter()
    .flatten()
    .find(|v| !v.is_null() && v.as_str() != Some(""));
    let original = valid_sha(source).or_else(|| current.clone());
    let snap_status = snap.and_then(|s| s.get("status")).and_then(Value::as_str);
    let status = if snap.is_none() || snap.is_some_and(|s| s.is_empty()) || snap_status == Some("unverified_file") {
        "unverified_file"
    } else if matches!(snap_status, Some("missing" | "deleted")) || current.is_none() {
        "missing_source"
    } else if original != current {
        "changed"
    } else {
        "unchanged"
    };
    let mut binding = Map::new();
    binding.insert("status".to_string(), Value::String(status.to_string()));
    if let Some(o) = original {
        binding.insert("original_sha256".to_string(), Value::String(o));
    }
    if let Some(c) = current {
        binding.insert("current_sha256".to_string(), Value::String(c));
    }
    binding
}

fn normalize_one(
    item: &Map<String, Value>,
    snapshots: &Map<String, Value>,
    observations: &Map<String, Value>,
    claim_bytes: usize,
    compact: bool,
) -> Option<Map<String, Value>> {
    let file = utf8_truncate(clean_str(item.get("file"))?.trim(), 160).to_string();
    let line = match item.get("line") {
        Some(v) if !v.is_boolean() => v.as_i64().unwrap_or(0),
        _ => 0,
    };
    let sev_raw = clean_str(item.get("severity"))?;
    let sev_src = if sev_raw.is_empty() { "info".to_string() } else { sev_raw.to_lowercase() };
    let severity = utf8_truncate(&sev_src, 32).to_string();
    let full_claim = clean_str(item.get("claim"))?;
    let fid = finding_id(item, &file, line, &severity, &full_claim)?;

    let mut claimed_src = String::new();
    for key in ["claimed_state", "resolution", "state", "status"] {
        let s = clean_str(item.get(key))?;
        if !s.is_empty() {
            claimed_src = s;
            break;
        }
    }
    let claimed = utf8_truncate(
        &if claimed_src.is_empty() { "open".to_string() } else { claimed_src.to_lowercase() },
        32,
    )
    .to_string();

    let mut entry = Map::new();
    entry.insert("id".to_string(), Value::String(fid.clone()));
    entry.insert("file".to_string(), Value::String(file.clone()));
    entry.insert("line".to_string(), json!(line.max(0)));
    entry.insert("severity".to_string(), Value::String(severity));
    entry.insert("claim".to_string(), Value::String(utf8_truncate(&full_claim, claim_bytes).to_string()));
    entry.insert("claimed_state".to_string(), Value::String(claimed.clone()));
    entry.insert("source_binding".to_string(), Value::Object(build_source_binding(item, &file, snapshots)));
    if item.get("reproducible").and_then(Value::as_bool) == Some(true)
        || item.get("requires_verification").and_then(Value::as_bool) == Some(true)
    {
        entry.insert("reproducible".to_string(), Value::Bool(true));
    }
    if let Some(sym) = item.get("symbol") {
        if !(sym.is_null() || sym == &Value::Bool(false) || sym.as_str() == Some("")) {
            entry.insert("symbol".to_string(), Value::String(utf8_truncate(sym.as_str()?, 120).to_string()));
        }
    }
    let ver = normalize_verification(item.get("verification"))?;
    if !ver.is_empty() {
        entry.insert("verification".to_string(), Value::Object(ver));
    }
    let facts = observations.get(&fid).and_then(Value::as_object);
    let (state, reason) = FindingResolution::resolve(&entry, facts);
    entry.insert("state".to_string(), Value::String(state.to_string()));
    if let Some(r) = reason {
        entry.insert("reopen_reason".to_string(), Value::String(r.to_string()));
    }
    if state == "resolved" {
        let after = facts.and_then(|f| f.get("after_pass")).and_then(Value::as_object)?;
        let mut ev = Map::new();
        for key in ["id", "kind", "tests_run", "inputs_sha256"] {
            if let Some(v) = after.get(key) {
                ev.insert(key.to_string(), v.clone());
            }
        }
        entry.insert("resolution_evidence".to_string(), Value::Object(ev));
    }
    if compact && claimed == state {
        entry.remove("claimed_state");
    }
    Some(entry)
}

fn observed_packet(payload: &Value) -> Option<Value> {
    let mut findings = payload.get("findings")?.as_array()?.clone();
    let observations = payload.get("observations")?.as_object()?;
    if findings.len() > MAX_FINDINGS_LIMIT || observations.len() > findings.len() {
        return None;
    }
    let mut decisions = Vec::new();
    for finding in &mut findings {
        let entry = finding.as_object_mut()?;
        let id = entry.get("id")?.as_str()?;
        let facts = observations.get(id).and_then(Value::as_object);
        let (state, reason) = FindingResolution::resolve(entry, facts);
        decisions.push(json!([state, reason]));
        entry.insert("state".into(), json!(state));
    }
    let summary = packet_summary(&findings, payload.get("changed_repo_paths")?)?;
    Some(json!({"decisions": decisions, "summary": summary}))
}

fn packet_summary(findings: &[Value], changed_repo_paths: &Value) -> Option<Value> {
    FindingResolution::build_summary(&json!({
        "findings": findings,
        "provenance": "registered_observations_and_caller_claims",
        "changed_repo_paths": changed_repo_paths,
    }))
}

fn normalize_batch(payload: &Value) -> Option<Value> {
    if payload.get("mode").and_then(Value::as_str) == Some("observed_packet") {
        return observed_packet(payload);
    }
    let map = payload.as_object()?;
    let packet_paths = map.get("packet_changed_paths");
    if map.len() != 6 + usize::from(packet_paths.is_some()) {
        return None;
    }
    let decoded;
    let raw = match (map.get("raw_findings"), map.get("raw_findings_b64")) {
        (Some(rows), None) => rows.as_array()?,
        (None, Some(encoded)) => {
            decoded = crate::review_packet_assembly::ReviewPacketAssembly::decode_rows(encoded)?;
            &decoded
        }
        _ => return None,
    };
    let claim_bytes = usize::try_from(map.get("claim_bytes")?.as_u64()?).ok()?;
    let max_findings = usize::try_from(map.get("max_findings")?.as_u64()?).ok()?;
    let compact = map.get("compact")?.as_bool()?;
    let snapshots = map.get("source_snapshots")?.as_object()?;
    let observations = map.get("observations")?.as_object()?;
    if let Some(paths) = packet_paths {
        if compact || !observations.is_empty() || paths.as_array()?.len() > snapshots.len() {
            return None;
        }
        for path in paths.as_array()? {
            if !snapshots.contains_key(path.as_str()?) {
                return None;
            }
        }
    }
    if max_findings > MAX_FINDINGS_LIMIT || raw.len() > MAX_FINDINGS_LIMIT {
        return None;
    }
    let mut out = Vec::new();
    let mut seen = BTreeSet::new();
    for item_val in raw.iter().take(max_findings) {
        let obj_owned;
        let obj = match item_val {
            Value::Object(m) => m,
            Value::String(s) => {
                obj_owned = Map::from_iter([
                    ("claim".to_string(), Value::String(s.clone())),
                    ("severity".to_string(), Value::String("info".to_string())),
                ]);
                &obj_owned
            }
            _ => return None,
        };
        let entry = normalize_one(obj, snapshots, observations, claim_bytes, compact)?;
        let fid = entry.get("id")?.as_str()?.to_string();
        if !seen.insert(fid) {
            return Some(json!({"error": "duplicate finding identity"}));
        }
        out.push(Value::Object(entry));
    }
    if let Some(paths) = packet_paths {
        // Provisional only. The caller still checks every claimed closure against receipts.
        let summary = packet_summary(&out, paths)?;
        return Some(json!({"findings": out, "summary": summary}));
    }
    Some(json!({"findings": out}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unicode_batch_ids_use_full_claims_before_rendering() {
        let mut payload = json!({
            "raw_findings_b64":"WyLtlZzwn5iAYSIsIu2VnPCfmIBiIl0",
            "claim_bytes":7,"max_findings":50,"compact":false,
            "source_snapshots":{},"observations":{}
        });
        let result = normalize_batch(&payload).unwrap();
        let rows = &result["findings"];
        assert_eq!(rows[0]["claim"], "한😀");
        assert_eq!(rows[0]["claim"], rows[1]["claim"]);
        assert_ne!(rows[0]["id"], rows[1]["id"]);
        payload["raw_findings"] = json!(["한😀a", "한😀b"]);
        assert!(normalize_batch(&payload).is_none());
        payload.as_object_mut().unwrap().remove("raw_findings_b64");
        assert_eq!(normalize_batch(&payload), Some(result));
        payload.as_object_mut().unwrap().remove("raw_findings");
        payload["raw_findings_b64"] = json!("WyLtlZzwn5iAYSIsIu2VnPCfmIBhIl0");
        assert_eq!(
            normalize_batch(&payload),
            Some(json!({"error":"duplicate finding identity"}))
        );
        for bad in ["e30", "WzFd", "W10=", "/w", "AA"] {
            payload["raw_findings_b64"] = json!(bad);
            assert!(normalize_batch(&payload).is_none());
        }
    }

    #[test]
    fn projected_claims_keep_full_id_input_and_empty_receipt_stages() {
        let payload = json!({
            "raw_findings":[{"file":"p","claim":"한글first"},{"file":"p","claim":"한글second"},
                {"finding_id":"F","resolution":"fixed","file":"p","requires_verification":true,
                    "source_binding":{"original_sha256":"a".repeat(64)},
                    "verification":{"before_fail":{},"after_pass":{"execution_id":"known"}}}],
            "claim_bytes":6,"max_findings":50,"compact":true,
            "source_snapshots":{"p":{"sha256":"b".repeat(64)}},
            "observations":{"F":{"after_pass":{"ok":true,"successful":true,"id":"known"}}}
        });
        let result = normalize_batch(&payload).unwrap();
        let rows = &result["findings"];
        assert_ne!(rows[0]["id"], rows[1]["id"]);
        assert_eq!(rows[0]["claim"], rows[1]["claim"]);
        assert_eq!(rows[2]["state"], "reopened");
        assert_eq!(rows[2]["verification"]["before_fail"], json!({}));
        let mut full = payload;
        full["raw_findings"][0]["extra"] = json!("provider attachment");
        full["raw_findings"][2]["source_binding"]["status"] = json!("unchanged");
        full["raw_findings"][2]["verification"]["before_fail"]["log"] = json!("ignored");
        assert_eq!(normalize_batch(&full), Some(result));
    }

    #[test]
    fn packet_summary_uses_only_admitted_paths_and_defers_receipts() {
        let mut payload = json!({
            "raw_findings": [
                {"id":"one","file":"a"}, {"id":"two","file":"a"},
                {"id":"three","file":"gone"}
            ],
            "source_snapshots":{"a":{"sha256":"a".repeat(64)}, "gone":{"status":"deleted"}},
            "claim_bytes":300, "max_findings":50, "compact":false, "observations":{},
            "packet_changed_paths":["a"]
        });
        let result = normalize_batch(&payload).unwrap();
        assert_eq!(result["summary"]["changed_paths"], json!(["a", "gone"]));
        assert_eq!(result["summary"]["stale_ids"], json!(["three"]));
        assert_eq!(result["summary"]["counts"]["open"], 2);
        payload["raw_findings"][0]["state"] = json!("fixed");
        let result = normalize_batch(&payload).unwrap();
        assert_eq!(result["findings"][0]["state"], "reopened");
        assert_eq!(
            result["findings"][0]["reopen_reason"],
            "unobserved_verification"
        );
        assert_eq!(result["summary"]["reopened_ids"], json!(["one"]));
        assert_eq!(result["summary"]["counts"]["resolved"], 0);
        assert_eq!(result["summary"]["changed_paths"], json!(["a", "gone"]));
        payload["packet_changed_paths"] = json!(["unrelated"]);
        assert!(normalize_batch(&payload).is_none());
    }

    #[test]
    fn normalizes_and_enforces_observed_closure_and_duplicates() {
        let sha_a = "a".repeat(64);
        let sha_b = "b".repeat(64);
        let finding = json!({"id": "F-1", "file": "app.py", "line": 1, "severity": "high",
            "claim": "bug", "state": "fixed", "original_sha256": sha_a,
            "verification": {"execution_id": "c".repeat(32)}});
        let snaps = json!({"app.py": {"sha256": sha_b, "status": "modified"}});
        let obs = json!({"F-1": {"after_pass": {"ok": true, "id": "c".repeat(32), "successful": true, "tests_run": 1}}});
        let res = evaluate("review-findings-normalize", &json!({
            "raw_findings": [finding], "claim_bytes": 240, "max_findings": 50,
            "compact": false, "source_snapshots": snaps, "observations": obs,
        })).unwrap();
        assert_eq!(res["findings"][0]["state"], json!("resolved"));
        assert_eq!(res["findings"][0]["resolution_evidence"]["id"], json!("c".repeat(32)));
        let dup = evaluate("review-findings-normalize", &json!({
            "raw_findings": [{"id": "F-1", "claim": "a"}, {"id": "F-1", "claim": "b"}],
            "claim_bytes": 240, "max_findings": 50, "compact": false,
            "source_snapshots": {}, "observations": {},
        })).unwrap();
        assert_eq!(dup, json!({"error": "duplicate finding identity"}));
    }
}
