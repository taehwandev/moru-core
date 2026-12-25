//! owner: lab-worker session context validation, Unicode Jaccard reuse scoring, send/reply/containment turn policy, and open-worker report projection.
//! allowed imports: serde_json, std::cmp::Ordering, std::collections::HashSet, and crate::python_text::PythonText.
//! forbidden imports: filesystem, process execution, environment reads, credentials, clocks, and writes.
//! callers/tests: completion_process, agent_lab_worker, lab_worker_policy_tests, and test_agent_lab_worker_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::python_text::PythonText;
use serde_json::{json, Value};
use std::{cmp::Ordering, collections::HashSet};

const OUTSIDE_PROJECT: &str = "session folder must be the Project folder";

pub(super) struct LabWorkerPolicy;

impl LabWorkerPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "lab-worker-context-policy" => Self::context_policy(payload),
            "lab-worker-reuse-rank" => Self::reuse_rank(payload),
            "lab-worker-turn-policy" => Self::turn_policy(payload),
            "lab-worker-open-report" => Self::open_report(payload),
            _ => None,
        }
    }

    fn context_policy(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 4)?;
        let ade = obj
            .get("ade")?
            .as_str()?
            .trim_matches(PythonText::whitespace);
        let project = obj
            .get("project")?
            .as_str()?
            .trim_matches(PythonText::whitespace);
        let task = obj
            .get("task")?
            .as_str()?
            .trim_matches(PythonText::whitespace);
        let catalog = obj
            .get("catalog")?
            .as_str()?
            .trim_matches(PythonText::whitespace);
        let mut missing = Vec::new();
        if ade.is_empty() {
            missing.push("MORU_ADE_BIN");
        }
        if project.is_empty() {
            missing.push("MORU_PROJECT_ID");
        }
        if task.is_empty() {
            missing.push("MORU_TASK_ID");
        }
        if !missing.is_empty() {
            return Some(json!({
                "valid": false,
                "error": format!("Not a Moru app session (missing {}); run the work directly.", missing.join(", ")),
            }));
        }
        Some(json!({
            "valid": true,
            "context": {
                "ade": ade,
                "project": project,
                "task": task,
                "catalog": catalog,
            }
        }))
    }

    fn reuse_rank(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "similarity" if obj.len() == 3 => {
                let prompt = obj.get("prompt")?.as_str()?;
                let earlier = obj
                    .get("earlier")?
                    .as_array()?
                    .iter()
                    .map(Value::as_str)
                    .collect::<Option<Vec<_>>>()?;
                let score = jaccard_similarity(prompt, &earlier);
                Some(json!({"score": score}))
            }
            "best_reusable" if obj.len() == 5 => {
                let prompt = obj.get("prompt")?.as_str()?;
                let model = opt_str(obj.get("model")?)?;
                let folder = opt_str(obj.get("folder")?)?;
                let candidates = obj.get("candidates")?.as_array()?;
                if candidates.is_empty() {
                    return None;
                }
                let mut best: Option<(bool, f64, f64, &str)> = None;
                for item in candidates {
                    let map = item.as_object().filter(|o| o.len() == 5)?;
                    let run_id = map.get("run_id")?.as_str()?;
                    let c_model = opt_str(map.get("model")?)?;
                    let c_folder = opt_str(map.get("folder")?)?;
                    let used_at = map.get("used_at")?.as_f64().filter(|v| v.is_finite())?;
                    let prompts = map
                        .get("prompts")?
                        .as_array()?
                        .iter()
                        .map(Value::as_str)
                        .collect::<Option<Vec<_>>>()?;
                    let exact_fit = c_model == model && c_folder == folder;
                    let sim = jaccard_similarity(prompt, &prompts);
                    let key = (exact_fit, sim, used_at, run_id);
                    if best.is_none_or(|prev| cmp_candidate(key, prev) == Ordering::Greater) {
                        best = Some(key);
                    }
                }
                Some(json!({"run_id": best?.3}))
            }
            _ => None,
        }
    }

    fn turn_policy(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "send_guard" if obj.len() == 5 => {
                let prompt = obj.get("prompt")?.as_str()?;
                let has_session = obj.get("has_session")?.as_bool()?;
                let state = obj.get("state")?.as_str()?;
                let attention = obj.get("attention_text")?.as_str()?;
                if prompt.trim_matches(PythonText::whitespace).is_empty() {
                    return Some(json!({"allowed": false, "error": "The prompt is empty."}));
                }
                if !has_session {
                    return Some(json!({
                        "allowed": false,
                        "error": "That worker is not open in this Project; start a new one.",
                    }));
                }
                if state == "waiting" || !attention.is_empty() {
                    let detail = if attention.is_empty() {
                        String::new()
                    } else {
                        format!(" ({attention})")
                    };
                    return Some(json!({
                        "allowed": false,
                        "error": format!("The worker waits for an answer{detail}; answer it in its terminal or the CEO Room first, so the follow-up is not typed into that question."),
                    }));
                }
                Some(json!({"allowed": true, "error": Value::Null}))
            }
            "full_reply" if obj.len() == 4 => {
                let listed = obj.get("listed")?.as_str()?;
                let whole = opt_str(obj.get("whole")?)?;
                let truncated = obj.get("reply_truncated")?.as_bool()?;
                if let Some(text) =
                    whole.filter(|s| !s.trim_matches(PythonText::whitespace).is_empty())
                {
                    return Some(json!({"reply": text, "warn_truncated": truncated}));
                }
                Some(json!({"reply": listed, "warn_truncated": false}))
            }
            "open_error" if obj.len() == 3 => {
                let folder = opt_str(obj.get("folder")?)?;
                let error_text = obj.get("error_text")?.as_str()?;
                if let Some(dir) = folder.filter(|s| !s.is_empty()) {
                    if error_text.contains(OUTSIDE_PROJECT) {
                        return Some(json!({
                            "rewritten": true,
                            "error": format!("{dir} is not part of this session's Moru Project, so a visible worker cannot open there. Run it in the background (drop --visible), or start it from a session of that folder's Project."),
                        }));
                    }
                }
                Some(json!({"rewritten": false, "error": error_text}))
            }
            _ => None,
        }
    }

    fn open_report(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 6)?;
        let run_id = obj.get("run_id")?.as_str()?;
        let runtime = obj.get("runtime")?.as_str()?;
        let conversation_id = obj.get("conversation_id")?;
        let folder = obj.get("folder")?;
        let state = obj.get("state")?;
        let resume_cmd = obj.get("resume_command")?;
        let has_resume = match resume_cmd {
            Value::String(s) => !s.is_empty(),
            Value::Array(a) => !a.is_empty(),
            Value::Null => false,
            _ => return None,
        };
        let note = if has_resume {
            "moru-ade task run does not yet support --resume <conversation-id>; run resumeCommand in a terminal in folder to continue this conversation visibly."
        } else {
            "No conversationId recorded yet; wait for the worker to initialize."
        };
        Some(json!({
            "runId": run_id,
            "runtime": runtime,
            "conversationId": conversation_id,
            "folder": folder,
            "state": state,
            "resumeCommand": resume_cmd,
            "openedInApp": false,
            "note": note,
        }))
    }
}

fn opt_str(value: &Value) -> Option<Option<&str>> {
    match value {
        Value::Null => Some(None),
        Value::String(s) => Some(Some(s.as_str())),
        _ => None,
    }
}

fn word_set(text: &str) -> HashSet<String> {
    let mut words = HashSet::new();
    let mut start: Option<usize> = None;
    let mut count = 0usize;
    for (idx, ch) in text.char_indices() {
        if PythonText::word(ch) {
            if start.is_none() {
                start = Some(idx);
            }
            count += 1;
        } else if let Some(s) = start.take() {
            if count >= 2 {
                words.insert(PythonText::lowercase(&text[s..idx]));
            }
            count = 0;
        }
    }
    if let Some(s) = start {
        if count >= 2 {
            words.insert(PythonText::lowercase(&text[s..]));
        }
    }
    words
}

fn jaccard_similarity(prompt: &str, earlier: &[&str]) -> f64 {
    let new = word_set(prompt);
    let old = word_set(&earlier.join(" "));
    if new.is_empty() || old.is_empty() {
        return 0.0;
    }
    let inter = new.intersection(&old).count();
    let union = new.len() + old.len() - inter;
    inter as f64 / union as f64
}

fn cmp_candidate(a: (bool, f64, f64, &str), b: (bool, f64, f64, &str)) -> Ordering {
    a.0.cmp(&b.0)
        .then_with(|| a.1.total_cmp(&b.1))
        .then_with(|| a.2.total_cmp(&b.2))
        .then_with(|| a.3.cmp(b.3))
}

#[cfg(test)]
#[path = "lab_worker_policy_tests.rs"]
mod tests;
