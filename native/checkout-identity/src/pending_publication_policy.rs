//! owner: PendingPublicationPolicy; allowed imports: serde_json, crate::python_text::PythonText, and private closeout submodule;
//! forbidden imports: filesystem, process, environment, clocks, lifecycle writers;
//! callers/tests: scripts/agent_pending_publication.py, pending_publication_policy_tests.rs, test_agent_pending_publication_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_pending_publication tests.test_agent_pending_publication_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

#[path = "pending_publication_closeout_policy.rs"]
mod closeout;

pub(super) struct PendingPublicationPolicy;

impl PendingPublicationPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "pending-publication-cli-validate" => validate_cli(payload),
            "pending-publication-admission-policy" => admission_policy(payload),
            "pending-publication-external-block" | "pending-publication-closeout-policy" => {
                closeout::PendingPublicationCloseoutPolicy::probe(operation, payload)
            }
            _ => None,
        }
    }
}

fn opt_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(text)) => Some(Some(text.as_str())),
        _ => None,
    }
}

fn str_vec<'a>(value: &'a Value) -> Option<Vec<&'a str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn is_lower_hex(value: &str) -> bool {
    value
        .bytes()
        .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn valid_segment(value: &str, max_len: usize, allow_slash: bool) -> bool {
    let bytes = value.as_bytes();
    (1..=max_len).contains(&bytes.len())
        && bytes[0].is_ascii_alphanumeric()
        && bytes[1..].iter().all(|&b| {
            b.is_ascii_alphanumeric()
                || matches!(b, b'.' | b'_' | b'-')
                || (allow_slash && b == b'/')
        })
}

fn checkpoint_kind(checkpoint: &str) -> &'static str {
    match checkpoint {
        "publication.commit" => return "publication.commit",
        "publication.push" => return "publication.push",
        _ => {}
    }
    let Some((head, target)) = checkpoint.split_once('/') else {
        return "";
    };
    match head {
        "publication.push" => match target.split_once('/') {
            Some((r, b)) if valid_segment(r, 64, false) && valid_segment(b, 200, true) => {
                "publication.push"
            }
            _ => "",
        },
        "publication.pull-request" if valid_segment(target, 200, true) => {
            "publication.pull-request"
        }
        "publication.integrate" if valid_segment(target, 200, true) => "publication.integrate",
        _ => "",
    }
}

fn effect_rank(effect: &str) -> Option<u8> {
    match effect {
        "read" => Some(0),
        "local_write" => Some(1),
        "git_write" => Some(2),
        "external_write" => Some(3),
        "destructive" => Some(4),
        _ => None,
    }
}

fn needed_rank(kind: &str) -> Option<u8> {
    match kind {
        "publication.commit" | "publication.integrate" => Some(2),
        "publication.push" | "publication.pull-request" => Some(3),
        _ => None,
    }
}

fn collapse_ws(text: &str) -> String {
    text.split(PythonText::whitespace)
        .filter(|part| !part.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}

fn is_external_kind(cp: &str) -> bool {
    matches!(
        checkpoint_kind(cp),
        "publication.push" | "publication.pull-request"
    )
}

fn validate_cli(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let action = obj.get("action")?.as_str()?;
    if !matches!(action, "settle" | "status" | "closeout") {
        return None;
    }
    let has_run = obj.get("has_run")?.as_bool()?;
    let run = opt_str(obj, "run")?;
    let has_project = obj.get("has_project")?.as_bool()?;
    let has_evidence = obj.get("has_evidence")?.as_bool()?;
    let has_keep = obj.get("has_keep_reason")?.as_bool()?;
    let err = if has_keep && action != "closeout" {
        "--keep-reason requires closeout"
    } else if has_run {
        let run_ok = run.is_some_and(|r| r.len() == 32 && is_lower_hex(r));
        if action != "settle" || has_project || has_evidence || !run_ok {
            "--run requires settle in the original checkout"
        } else {
            ""
        }
    } else if !has_project || !has_evidence {
        "--project and --evidence are required without --run"
    } else {
        ""
    };
    Some(json!({"valid": err.is_empty(), "error": err}))
}

fn admission_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "settle_run" => {
            let cp = obj.get("checkpoint")?.as_str()?;
            let declared = str_vec(obj.get("declared_checkpoints")?)?;
            let effect = obj.get("admitted_effect")?.as_str()?;
            let err = if !declared.contains(&cp) {
                "checkpoint was not deferred by this run"
            } else if effect != "external_write" || !is_external_kind(cp) {
                "external publication observation requires admitted external_write"
            } else {
                ""
            };
            Some(json!({"allowed": err.is_empty(), "error": err, "kind": checkpoint_kind(cp)}))
        }
        "settle" => {
            let cp = obj.get("checkpoint")?.as_str()?;
            let effect = obj.get("admitted_effect")?.as_str()?;
            let kind = checkpoint_kind(cp);
            let ok = needed_rank(kind)
                .is_some_and(|need| effect_rank(effect).is_some_and(|have| have >= need));
            let err = if ok {
                ""
            } else {
                "publication checkpoint is outside the run's admitted effect"
            };
            Some(json!({"allowed": ok, "error": err, "kind": kind}))
        }
        "closeout_session" => {
            let ok = obj.get("own_session")?.as_bool()?
                && obj.get("admitted_effect")?.as_str()? == "external_write";
            let err = if ok {
                ""
            } else {
                "publication closeout requires this session's completed external_write run"
            };
            Some(json!({"allowed": ok, "error": err}))
        }
        "push_integrated_precheck" => {
            let owed = str_vec(obj.get("owed")?)?;
            let pending = str_vec(obj.get("pending_checkpoints")?)?;
            let reviewed = opt_str(obj, "reviewed_commit")?;
            let source_branch = opt_str(obj, "source_branch")?;
            let eligible = !owed.is_empty()
                && owed
                    .iter()
                    .all(|&n| n == "publication.push" || n == "publication.push/origin/main")
                && owed.iter().all(|n| pending.contains(n))
                && reviewed.is_some_and(|r| matches!(r.len(), 40 | 64) && is_lower_hex(r))
                && source_branch.is_some()
                && opt_str(obj, "current_branch")? == source_branch
                && opt_str(obj, "current_head")? == reviewed;
            Some(json!({"eligible": eligible}))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "pending_publication_policy_tests.rs"]
mod tests;
