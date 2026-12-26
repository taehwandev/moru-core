//! owner: NextRuntimeIdentityPolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, clocks, state writers;
//! callers/tests: scripts/agent_runtime_identity.py, next_runtime_identity_policy_tests.rs, test_agent_next_action_phase2_native.py;
//! verification: rustfmt --check --edition 2021 and python3 -m unittest tests.test_agent_next_action_phase2_native tests.test_nested_runtime_start tests.test_agent_runtime_session.

use serde_json::{json, Map, Value};

const KNOWN_ID_RUNTIMES: &[&str] = &["claude", "codex", "antigravity", "grok", "muse"];
const PROCESS_IDENTITY_RUNTIMES: &[&str] = &["antigravity", "grok"];

pub(super) struct NextRuntimeIdentityPolicy;

impl NextRuntimeIdentityPolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "detect_runtime" => detect_runtime(obj),
            "sanitize_process_id" => sanitize_process_id(obj),
            "select_agy_active_session" => select_agy_active_session(obj),
            _ => None,
        }
    }
}

fn opt_trimmed<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<&'a str> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(""),
        Some(Value::String(s)) => Some(s.trim()),
        _ => None,
    }
}

fn detect_runtime(obj: &Map<String, Value>) -> Option<Value> {
    let ids_map = obj.get("ids")?.as_object()?;
    let mut claude = opt_trimmed(ids_map, "claude")?;
    let codex = opt_trimmed(ids_map, "codex")?;
    let antigravity = opt_trimmed(ids_map, "antigravity")?;
    let grok = opt_trimmed(ids_map, "grok")?;
    let mut muse = opt_trimmed(ids_map, "muse")?;
    let muse_thread = opt_trimmed(obj, "muse_thread_id")?;
    if !muse.is_empty() && !muse_thread.is_empty() {
        muse = muse_thread;
    }
    let _ = &mut claude;
    let lookup_id = |rt: &str| -> &str {
        match rt {
            "claude" => claude,
            "codex" => codex,
            "antigravity" => antigravity,
            "grok" => grok,
            "muse" => muse,
            _ => "",
        }
    };

    let explicit_raw = opt_trimmed(obj, "moru_ai_tool")?.to_ascii_lowercase();
    let explicit = if explicit_raw == "agy" {
        "antigravity"
    } else {
        explicit_raw.as_str()
    };
    if KNOWN_ID_RUNTIMES.contains(&explicit) {
        let id = lookup_id(explicit);
        if !id.is_empty() {
            return Some(json!({"runtime": explicit, "session_id": id}));
        }
    }

    let agy_marker = obj.get("agy_marker")?.as_bool()?;
    let codex_marker = obj.get("codex_marker")?.as_bool()?;
    let gemini_cli = obj.get("gemini_cli")?.as_bool()?;
    let has_ancestor = obj.get("has_ancestor_context")?.as_bool()?;

    if has_ancestor {
        let ancestor = opt_trimmed(obj, "ancestor")?;
        let process_id = opt_trimmed(obj, "process_id")?;
        let grok_proc = opt_trimmed(obj, "grok_process_session")?;
        let agy_proc = opt_trimmed(obj, "agy_process_session")?;
        if ancestor == "grok" && grok.is_empty() {
            let sid = if !grok_proc.is_empty() {
                grok_proc
            } else {
                process_id
            };
            return Some(json!({"runtime": "grok", "session_id": sid}));
        }
        if ancestor == "antigravity" && antigravity.is_empty() {
            let sid = if !agy_proc.is_empty() {
                agy_proc
            } else {
                process_id
            };
            return Some(json!({"runtime": "antigravity", "session_id": sid}));
        }
        if !ancestor.is_empty() {
            let anc_id = lookup_id(ancestor);
            if !anc_id.is_empty() || PROCESS_IDENTITY_RUNTIMES.contains(&ancestor) {
                let sid = if !anc_id.is_empty() {
                    anc_id
                } else {
                    process_id
                };
                return Some(json!({"runtime": ancestor, "session_id": sid}));
            }
        }
    }

    if KNOWN_ID_RUNTIMES.contains(&explicit) || matches!(explicit, "openai" | "gemini") {
        return Some(json!({"runtime": explicit, "session_id": lookup_id(explicit)}));
    }
    if !muse.is_empty() {
        return Some(json!({"runtime": "muse", "session_id": muse}));
    }
    if !antigravity.is_empty() {
        return Some(json!({"runtime": "antigravity", "session_id": antigravity}));
    }
    if !grok.is_empty() {
        return Some(json!({"runtime": "grok", "session_id": grok}));
    }
    if !codex.is_empty() {
        return Some(json!({"runtime": "codex", "session_id": codex}));
    }
    if agy_marker && !codex_marker {
        return Some(json!({"runtime": "antigravity", "session_id": ""}));
    }
    if !claude.is_empty() {
        return Some(json!({"runtime": "claude", "session_id": claude}));
    }
    if codex_marker {
        return Some(json!({"runtime": "codex", "session_id": ""}));
    }
    if gemini_cli {
        return Some(json!({"runtime": "gemini", "session_id": ""}));
    }

    let spill_labels = obj.get("spill_tool_labels")?.as_array()?;
    for item in spill_labels {
        let label = item.as_str()?.trim().to_ascii_lowercase();
        if KNOWN_ID_RUNTIMES.contains(&label.as_str())
            || matches!(label.as_str(), "agy" | "gemini" | "openai")
        {
            let normalized = if label == "agy" {
                "antigravity"
            } else {
                label.as_str()
            };
            return Some(json!({"runtime": normalized, "session_id": ""}));
        }
    }
    Some(json!({"runtime": "", "session_id": ""}))
}

fn sanitize_process_id(obj: &Map<String, Value>) -> Option<Value> {
    let raw = obj.get("process_id")?.as_str()?;
    let allow_dot = obj.get("allow_dot")?.as_bool()?;
    let safe: String = raw
        .chars()
        .filter(|ch| ch.is_alphanumeric() || matches!(ch, '-' | '_') || (allow_dot && *ch == '.'))
        .collect();
    Some(json!({"safe": safe}))
}

fn select_agy_active_session(obj: &Map<String, Value>) -> Option<Value> {
    let names: Vec<&str> = obj
        .get("active_names")?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<_>>()?;
    let selected = if names.len() == 1 { names[0] } else { "" };
    Some(json!({"session_id": selected}))
}

#[cfg(test)]
#[path = "next_runtime_identity_policy_tests.rs"]
mod tests;
