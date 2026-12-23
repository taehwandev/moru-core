//! Owner: finish-time required-doc update receipt folding and target-embedding validation.
//! Allowed imports: PythonText, serde_json and std collections/fs/path.
//! Forbidden imports: shells, providers, or lifecycle state writes.
//! Callers/tests: agent_finish_documentation; test_finish_docs_context_native_callers.
//! Verification: focused Python adapter tests and rustfmt --check.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};

const RECEIPT_VERSION: &str = "1";

pub(super) struct FinishDocumentation;

impl FinishDocumentation {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "finish-doc-target-check" => Self::target_failures(payload),
            "finish-doc-required-updates" => Self::required_updates(payload),
            _ => None,
        }
    }

    fn target_failures(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 2 {
            return None;
        }
        let target = obj.get("target")?.as_str()?;
        let required: BTreeSet<&str> = obj
            .get("required_docs")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<BTreeSet<_>>>()?;
        let normalized = target.trim_matches(PythonText::whitespace);
        if normalized.is_empty() || required.contains(normalized) {
            return Some(json!({"failures": []}));
        }
        let embedded: Vec<&str> = required
            .into_iter()
            .filter(|path| !path.is_empty() && Self::contains_standalone_path(normalized, path))
            .collect();
        if embedded.is_empty() {
            return Some(json!({"failures": []}));
        }
        Some(json!({
            "failures": [format!(
                "documentation target embeds route required_docs but is not one exact route-relative path: {}; record one documentation SUCCESS entry per required doc",
                embedded.join(", ")
            )]
        }))
    }

    fn required_updates(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 6 {
            return None;
        }
        let ledger = obj.get("ledger")?.as_object()?;
        let required: BTreeSet<&str> = obj
            .get("required_docs")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<BTreeSet<_>>>()?;
        let expected_schema = obj.get("expected_schema_version")?.as_u64()?;
        let expected_path = obj.get("expected_preflight_path")?.as_str()?;
        let expected_sha = obj.get("expected_preflight_sha256")?.as_str()?;
        let expected_route = obj.get("expected_route_fingerprint")?.as_str()?;
        if required.is_empty() {
            return Some(json!({"updates": {}}));
        }
        if !Self::ledger_matches(
            ledger,
            expected_schema,
            expected_path,
            expected_sha,
            expected_route,
        )? {
            return Some(json!({"updates": {}}));
        }
        let mut updates: BTreeMap<String, Value> = BTreeMap::new();
        let Some(entries) = ledger.get("entries").and_then(Value::as_array) else {
            return Some(json!({"updates": {}}));
        };
        for entry in entries {
            let Some(item) = entry.as_object() else {
                continue;
            };
            if Self::scalar_str(item.get("gate")).as_deref() != Some("documentation") {
                continue;
            }
            let fields = Self::string_fields(item.get("fields"))?;
            let target = fields
                .get("target")
                .map(|s| s.trim_matches(PythonText::whitespace))
                .unwrap_or("");
            if !required.contains(target) {
                continue;
            }
            updates.remove(target);
            if item.get("status").and_then(Value::as_str) != Some("SUCCESS") {
                continue;
            }
            let decision = fields
                .get("decision")
                .map(|s| s.trim_matches(PythonText::whitespace).to_lowercase())
                .unwrap_or_default();
            if decision != "updated" && decision != "unchanged" {
                continue;
            }
            if let Some(receipt) = Self::validated_receipt(&fields) {
                updates.insert(target.to_owned(), receipt);
            }
        }
        Some(json!({"updates": updates}))
    }

    fn ledger_matches(
        ledger: &Map<String, Value>,
        expected_schema: u64,
        expected_path: &str,
        expected_sha: &str,
        expected_route: &str,
    ) -> Option<bool> {
        if ledger.get("schema_version").and_then(Value::as_u64) != Some(expected_schema)
            || ledger
                .get("preflight_evidence_sha256")
                .and_then(Value::as_str)
                != Some(expected_sha)
            || ledger.get("route_fingerprint").and_then(Value::as_str) != Some(expected_route)
        {
            return Some(false);
        }
        let Some(raw_path) = ledger.get("preflight_evidence").and_then(Value::as_str) else {
            return Some(false);
        };
        let expanded = Self::expand_home(raw_path)?;
        let expected_canon = std::fs::canonicalize(Path::new(expected_path)).ok()?;
        let Ok(actual_canon) = std::fs::canonicalize(&expanded) else {
            return Some(false);
        };
        Some(actual_canon == expected_canon)
    }

    fn expand_home(raw: &str) -> Option<PathBuf> {
        if raw == "~" || raw.starts_with("~/") {
            let home = std::env::var_os("HOME")?;
            let rest = raw.strip_prefix("~/").unwrap_or("");
            return Some(PathBuf::from(home).join(rest));
        }
        Some(PathBuf::from(raw))
    }

    fn string_fields(value: Option<&Value>) -> Option<BTreeMap<String, String>> {
        let mut out = BTreeMap::new();
        let Some(val) = value else { return Some(out) };
        if val.is_null() {
            return Some(out);
        }
        let obj = val.as_object()?;
        for (k, v) in obj {
            let s = Self::scalar_str(Some(v))?;
            out.insert(k.clone(), s);
        }
        Some(out)
    }

    fn scalar_str(value: Option<&Value>) -> Option<String> {
        match value {
            None | Some(Value::Null) => Some(String::new()),
            Some(Value::String(s)) => Some(s.clone()),
            Some(Value::Bool(b)) => Some(if *b { "True" } else { "False" }.to_owned()),
            Some(Value::Number(n)) => Some(n.to_string()),
            Some(_) => None,
        }
    }

    fn validated_receipt(fields: &BTreeMap<String, String>) -> Option<Value> {
        if fields.get("artifact_receipt_version").map(String::as_str) != Some(RECEIPT_VERSION) {
            return None;
        }
        let baseline = fields.get("baseline_sha256")?.as_str();
        let final_sha = fields.get("final_sha256")?.as_str();
        let final_size = fields.get("final_size_bytes")?.as_str();
        if !Self::is_sha256(baseline)
            || !Self::is_sha256(final_sha)
            || final_size.is_empty()
            || !final_size.bytes().all(|b| b.is_ascii_digit())
        {
            return None;
        }
        Some(json!({
            "artifact_receipt_version": RECEIPT_VERSION,
            "baseline_sha256": baseline,
            "final_sha256": final_sha,
            "final_size_bytes": final_size,
        }))
    }

    fn is_sha256(value: &str) -> bool {
        value.len() == 64
            && value
                .bytes()
                .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    }

    fn is_path_char(c: char) -> bool {
        c.is_alphanumeric() || matches!(c, '_' | '.' | '/' | '\\' | '-')
    }

    fn contains_standalone_path(value: &str, path: &str) -> bool {
        let mut search_from = 0;
        while let Some(offset) = value[search_from..].find(path) {
            let start = search_from + offset;
            let end = start + path.len();
            let before_ok = value[..start]
                .chars()
                .next_back()
                .map_or(true, |c| !Self::is_path_char(c));
            let after_ok = value[end..]
                .chars()
                .next()
                .map_or(true, |c| !Self::is_path_char(c));
            if before_ok && after_ok {
                return true;
            }
            search_from = start + value[start..].chars().next().map_or(1, char::len_utf8);
        }
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_whitespace_keeps_the_latest_document_decision_authoritative() {
        let path = std::env::current_exe().unwrap();
        let mut payload = json!({
            "required_docs": ["AGENTS.md"],
            "expected_schema_version": 1, "expected_preflight_path": path,
            "expected_preflight_sha256": "sha", "expected_route_fingerprint": "route",
            "ledger": {
                "schema_version": 1, "preflight_evidence": path,
                "preflight_evidence_sha256": "sha", "route_fingerprint": "route",
                "entries": [{"gate": "documentation", "status": "SUCCESS", "fields": {
                    "target": "AGENTS.md", "decision": "unchanged\u{1f}",
                    "artifact_receipt_version": "1", "baseline_sha256": "a".repeat(64),
                    "final_sha256": "b".repeat(64), "final_size_bytes": "9"
                }}]
            }
        });
        let probe = |input: &Value| {
            FinishDocumentation::probe("finish-doc-required-updates", input).unwrap()
        };
        assert_eq!(
            probe(&payload)["updates"]["AGENTS.md"]["final_size_bytes"],
            "9"
        );
        payload["ledger"]["entries"]
            .as_array_mut()
            .unwrap()
            .push(json!({
                "gate": "documentation", "status": "FAIL", "fields": {"target": "\u{1c}AGENTS.md"}
            }));
        assert_eq!(probe(&payload), json!({"updates": {}}));
    }
}
