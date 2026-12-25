//! owner: RetireArchivesProofPolicy; allowed imports: serde_json and parent retire_archives_policy helpers;
//! forbidden imports: filesystem, process, environment, clocks, archive deletion or git writers;
//! callers/tests: native/checkout-identity/src/retire_archives_policy.rs, retire_archives_policy_tests.rs;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_retire_archives tests.test_agent_retire_archives_policy_native.

use super::str_vec;
use serde_json::{json, Map, Value};

const RECEIPTS: &[&str] = &["moru-checkout-retirement", "checkout-replacement.json"];
const PROVEN_REASONS: &[&str] = &[
    "HQ landed checkout",
    "verified delivery retirement",
    "verified default push closeout",
    "HQ stopped checkout with published replacement",
];
const KNOWN_RUNTIME_ENTRIES: &[&str] = &[
    ".gitignore",
    "runs",
    "hq",
    "shell-runs",
    "cache",
    "claude-pretool-gate",
    "run-registry.json",
    "context-snapshot.json",
    "events.json",
    "finish.json",
    "review-checks-latest.json",
    "review-workflow-validation.json",
    "vibeguard-cache.json",
    "vibeguard-capability-cache.json",
    ".run-registry.json.lock",
    ".context-snapshot.json.lock",
    ".events.json.lock",
    ".state.lock.lock",
    ".scheduler.json.lock",
    ".vibeguard",
    "retired-checkout.json",
];

pub(super) struct RetireArchivesProofPolicy;

impl RetireArchivesProofPolicy {
    pub(super) fn classify_item(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let path_ok = obj.get("path_resolved_matches")?.as_bool()?;
        let has_link = obj.get("has_link_or_special")?.as_bool()?;
        let file_names = str_vec(obj.get("file_names")?)?;
        let in_discard = obj.get("in_discard")?.as_bool()?;
        let owner_named = obj.get("owner_named_discard")?.as_bool()?;
        let age_seconds = obj.get("age_seconds")?.as_f64()?;
        let minimum_age = obj.get("minimum_age")?.as_i64().filter(|&n| n >= 0)?;
        let base = opt_str(obj, "base")?;
        let is_dir = obj.get("is_dir")?.as_bool()?;
        let top_entries = str_vec(obj.get("top_entry_names")?)?;
        let proof = opt_str(obj, "proof")?;

        if !path_ok {
            return Some(item_verdict("", "unsafe path", "blocked", false));
        }
        if has_link {
            return Some(item_verdict(
                "",
                "judgment or removal failed",
                "blocked",
                false,
            ));
        }
        if file_names
            .iter()
            .any(|name| RECEIPTS.iter().any(|prefix| name.starts_with(prefix)))
        {
            return Some(item_verdict(
                "",
                "holds a deletion receipt",
                "blocked",
                false,
            ));
        }
        if in_discard {
            return Some(if owner_named {
                item_verdict("owner named discard", "", "discard", false)
            } else {
                item_verdict("", "no owner message names this item", "blocked", false)
            });
        }
        if age_seconds < minimum_age as f64 {
            return Some(item_verdict("", "recent", "blocked", false));
        }
        if !base.is_some_and(|b| b.starts_with("refs/remotes/origin/")) {
            return Some(item_verdict(
                "",
                "no origin default branch",
                "blocked",
                false,
            ));
        }
        let runtime_only = is_dir
            && !top_entries.is_empty()
            && top_entries
                .iter()
                .all(|name| KNOWN_RUNTIME_ENTRIES.contains(name));
        let mode = if runtime_only { "runtime" } else { "content" };
        match proof {
            Some(p) if !p.is_empty() => Some(item_verdict(p, "", mode, runtime_only)),
            _ => Some(item_verdict(
                "",
                "integration not proven",
                mode,
                runtime_only,
            )),
        }
    }

    pub(super) fn runtime_proof(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let item_name = obj.get("item_name")?.as_str()?;
        let base = obj.get("base")?.as_str()?;
        let prov = match obj.get("provenance") {
            None | Some(Value::Null) => None,
            Some(Value::Object(map)) => Some(map),
            _ => return None,
        };
        let listing = opt_str(obj, "worktree_listing")?;
        let run_states = match obj.get("run_states") {
            None | Some(Value::Null) => None,
            Some(v) => Some(str_vec(v)?),
        };
        let integration_found = opt_str(obj, "integration_found")?;
        let log_lines = match obj.get("retirement_log_lines") {
            None | Some(Value::Null) => None,
            Some(v) => Some(str_vec(v)?),
        };

        let source = prov
            .and_then(|m| m.get("source"))
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .map(ToString::to_string)
            .unwrap_or_else(|| strip_last_n_chars(item_name, 9));
        let Some(listing_text) = listing else {
            return Some(proof_denied("worktree_listing_or_source_missing"));
        };
        if source.is_empty() {
            return Some(proof_denied("worktree_listing_or_source_missing"));
        }
        if listing_text
            .lines()
            .any(|line| line.starts_with("worktree ") && path_basename(&line[9..]) == source)
        {
            return Some(proof_denied("worktree_still_active"));
        }
        if let Some(states) = run_states {
            if states
                .iter()
                .any(|s| !matches!(*s, "completed" | "cancelled"))
            {
                return Some(proof_denied("unsettled_runs"));
            }
        }
        if let Some(map) = prov.filter(|m| !m.is_empty()) {
            let tip = map.get("tip").and_then(Value::as_str).unwrap_or("");
            if !tip.is_empty() {
                if let Some(found) = integration_found.filter(|s| !s.is_empty()) {
                    let msg = format!("checkout commit on {base}: {found}");
                    return Some(json!({"eligible": true, "proof": msg, "reason": Value::Null}));
                }
            }
            return Some(proof_denied("integration_not_found"));
        }
        let mut last_reason = String::new();
        if let Some(lines) = log_lines {
            for line in lines {
                let parsed: Value = serde_json::from_str(line).ok()?;
                let row = parsed.as_object()?;
                let path = row.get("path")?.as_str()?;
                let reason = row.get("reason")?.as_str()?;
                if path_basename(path) == source {
                    last_reason = reason.to_string();
                }
            }
        }
        if PROVEN_REASONS.contains(&last_reason.as_str()) {
            let msg = format!("retirement log: {last_reason}");
            Some(json!({"eligible": true, "proof": msg, "reason": Value::Null}))
        } else {
            Some(proof_denied("unproven_retirement_reason"))
        }
    }
}

fn opt_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => Some(Some(s.as_str())),
        _ => None,
    }
}

fn path_basename(path: &str) -> &str {
    path.trim_end_matches('/').rsplit('/').next().unwrap_or("")
}

fn strip_last_n_chars(text: &str, count: usize) -> String {
    let chars: Vec<char> = text.chars().collect();
    if chars.len() > count {
        chars[..chars.len() - count].iter().collect()
    } else {
        String::new()
    }
}

fn item_verdict(proof: &str, kept: &str, mode: &str, runtime_only: bool) -> Value {
    json!({
        "eligible": !proof.is_empty(),
        "proof": proof,
        "kept": kept,
        "mode": mode,
        "runtime_only": runtime_only,
    })
}

fn proof_denied(reason: &str) -> Value {
    json!({"eligible": false, "proof": "", "reason": reason})
}
