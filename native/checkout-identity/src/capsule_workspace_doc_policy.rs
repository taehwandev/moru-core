//! owner: CapsuleWorkspaceDocPolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, clocks, or Git execution;
//! callers/tests: native/checkout-identity/src/completion_process.rs, scripts/agent_workspace_policy.py, scripts/agent_execution_capsule_docs.py, capsule_workspace_doc_policy_tests.rs, tests/test_agent_execution_capsule_phase2_native.py;
//! verification: rustfmt --check and focused Python unittest suites.

use serde_json::{json, Map, Value};

pub(super) struct CapsuleWorkspaceDocPolicy;

impl CapsuleWorkspaceDocPolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "workspace_policy" => workspace_policy(obj),
            "doc_drift_classify" => doc_drift_classify(obj),
            _ => None,
        }
    }
}

fn is_md_trailing_header(line: &str) -> bool {
    let Some(prefix) = line.strip_suffix(": trailing whitespace.") else {
        return false;
    };
    let Some((file_part, line_no)) = prefix.rsplit_once(':') else {
        return false;
    };
    !line_no.is_empty()
        && line_no.bytes().all(|b| b.is_ascii_digit())
        && file_part.len() > 3
        && file_part.ends_with(".md")
}

fn is_md_hard_break_addition(line: &str) -> bool {
    let Some(after_plus) = line.strip_prefix('+') else {
        return false;
    };
    let Some(inner) = after_plus.strip_suffix("  ") else {
        return false;
    };
    inner
        .chars()
        .next_back()
        .is_some_and(|ch| !ch.is_whitespace() && !matches!(ch, '\x1c'..='\x1f'))
}

fn workspace_policy(obj: &Map<String, Value>) -> Option<Value> {
    match obj.get("submode")?.as_str()? {
        "writing_instructions" => {
            let text = obj.get("text")?.as_str()?.to_lowercase();
            let is_writing = text.contains("writing workspace instructions")
                || text.contains("primary workspace for blog posts")
                || text.contains("local_writing_workspace");
            Some(json!({"is_writing": is_writing}))
        }
        "writing_diff" => {
            let returncode = obj.get("returncode")?.as_i64()?;
            let stdout = obj.get("stdout")?.as_str()?;
            let stderr = obj.get("stderr")?.as_str()?;
            let is_writing = obj.get("is_writing")?.as_bool()?;
            let lines: Vec<&str> = stdout
                .strip_suffix('\n')
                .unwrap_or(stdout)
                .split('\n')
                .collect();
            let accept = returncode == 2
                && stderr.is_empty()
                && is_writing
                && lines.len() % 2 == 0
                && lines.chunks_exact(2).all(|pair| {
                    is_md_trailing_header(pair[0]) && is_md_hard_break_addition(pair[1])
                });
            if accept {
                Some(json!({
                    "accept_hard_breaks": true,
                    "returncode": 0,
                    "git_returncode": 2,
                    "review_note": "Markdown hard breaks in writing workspace",
                }))
            } else {
                Some(json!({
                    "accept_hard_breaks": false,
                    "returncode": returncode,
                    "git_returncode": Value::Null,
                    "review_note": Value::Null,
                }))
            }
        }
        "non_git_probe" => {
            let has_git_env = obj.get("has_git_env")?.as_bool()?;
            let has_dot_git = obj.get("has_dot_git")?.as_bool()?;
            let probe_rc = match obj.get("probe_returncode") {
                None | Some(Value::Null) => None,
                Some(v) => Some(v.as_i64()?),
            };
            let not_repo = obj.get("stderr_has_not_a_git_repo")?.as_bool()?;
            let git_status_rc = match obj.get("git_status_returncode") {
                None | Some(Value::Null) => None,
                Some(v) => Some(v.as_i64()?),
            };
            let is_non_git = !has_git_env && !has_dot_git && probe_rc == Some(128) && not_repo;
            let review_only = git_status_rc != Some(0) && is_non_git;
            Some(json!({"is_non_git": is_non_git, "review_only": review_only}))
        }
        "non_git_note" => {
            let project = obj.get("project")?.as_str()?;
            let is_writing = obj.get("is_writing")?.as_bool()?;
            let note = if is_writing {
                format!(
                    "{project} is a documented writing workspace without Git tracking; \
                     treat git status/diff evidence as review-only for draft editing"
                )
            } else {
                format!(
                    "{project} is not inside a Git repository; treat git status/diff \
                     evidence as review-only because it cannot exist for this path"
                )
            };
            Some(json!({"note": note}))
        }
        _ => None,
    }
}

fn doc_drift_classify(obj: &Map<String, Value>) -> Option<Value> {
    match obj.get("submode")?.as_str()? {
        "evaluate_docs" => {
            let expected: Vec<&str> = obj
                .get("expected_paths")?
                .as_array()?
                .iter()
                .map(Value::as_str)
                .collect::<Option<Vec<_>>>()?;
            let recorded = obj.get("recorded")?.as_array()?;
            let observed = obj.get("observed")?.as_array()?;
            let receipts = obj.get("receipts")?.as_object()?;
            let rec_paths: Vec<&str> = recorded
                .iter()
                .map(|item| {
                    item.as_object()
                        .and_then(|m| m.get("path"))
                        .and_then(Value::as_str)
                })
                .collect::<Option<Vec<_>>>()?;
            if rec_paths != expected {
                return Some(json!({
                    "failures": ["execution capsule required-doc manifest does not match"],
                }));
            }
            if recorded.len() != observed.len() {
                return None;
            }
            let mut failures: Vec<String> = Vec::new();
            for (rec_val, obs_val) in recorded.iter().zip(observed.iter()) {
                let rec = rec_val.as_object()?;
                let obs = obs_val.as_object()?;
                let rel = rec.get("path")?.as_str()?;
                if !obs.get("available")?.as_bool()? {
                    failures.push(format!(
                        "execution capsule required doc is unavailable: {rel}"
                    ));
                    continue;
                }
                let cur_size = obs.get("size_bytes")?.as_u64()?;
                let cur_sha = obs.get("sha256")?.as_str()?;
                let rec_size = rec.get("size_bytes")?.as_u64()?;
                let rec_sha = rec.get("sha256")?.as_str()?;
                if let Some(rcpt) = receipts.get(rel).and_then(Value::as_object) {
                    let base = rcpt.get("baseline_sha256")?.as_str()?;
                    let fin_sha = rcpt.get("final_sha256")?.as_str()?;
                    let fin_size = rcpt
                        .get("final_size_bytes")?
                        .as_str()?
                        .parse::<u64>()
                        .ok()?;
                    if base != rec_sha {
                        failures.push(format!(
                            "execution capsule required doc documentation baseline does not match: {rel}"
                        ));
                    } else {
                        if cur_size != fin_size || cur_sha != fin_sha {
                            failures.push(format!(
                                "execution capsule required doc changed after documentation evidence: {rel}"
                            ));
                        }
                        continue;
                    }
                }
                if cur_size != rec_size {
                    failures.push(format!(
                        "execution capsule required doc size changed: {rel}"
                    ));
                }
                if cur_sha != rec_sha {
                    failures.push(format!(
                        "execution capsule required doc hash changed: {rel}"
                    ));
                }
            }
            Some(json!({"failures": failures}))
        }
        "baseline_source" => {
            let snap_valid = obj.get("snapshot_valid")?.as_bool()?;
            let snap_route = obj.get("snapshot_route_matches")?.as_bool()?;
            let snap_target = obj.get("snapshot_has_target")?.as_bool()?;
            let cap_valid = obj.get("capsule_valid")?.as_bool()?;
            let cap_route = obj.get("capsule_route_matches")?.as_bool()?;
            let cap_sha = obj.get("capsule_preflight_sha_matches")?.as_bool()?;
            let cap_target = obj.get("capsule_has_target")?.as_bool()?;
            let source = if snap_valid && snap_route && snap_target {
                "snapshot"
            } else if cap_valid && cap_route && cap_sha && cap_target {
                "capsule"
            } else {
                "none"
            };
            Some(json!({"source": source}))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "capsule_workspace_doc_policy_tests.rs"]
mod tests;
