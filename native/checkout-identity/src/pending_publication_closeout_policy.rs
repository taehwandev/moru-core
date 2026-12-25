//! owner: PendingPublicationCloseoutPolicy; allowed imports: serde_json, crate::python_text::PythonText, and parent policy helpers;
//! forbidden imports: filesystem, process, environment, clocks, lifecycle writers;
//! callers/tests: pending_publication_policy.rs, pending_publication_policy_tests.rs, test_agent_pending_publication_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_pending_publication tests.test_agent_pending_publication_policy_native.

use super::{checkpoint_kind, collapse_ws, is_external_kind, opt_str, str_vec};
use crate::python_text::PythonText;
use serde_json::{json, Value};

pub(super) struct PendingPublicationCloseoutPolicy;

impl PendingPublicationCloseoutPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "pending-publication-external-block" => external_block_policy(payload),
            "pending-publication-closeout-policy" => closeout_policy(payload),
            _ => None,
        }
    }
}

fn external_block_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "record" => {
            let norm = collapse_ws(obj.get("reason")?.as_str()?);
            let runtime = opt_str(obj, "runtime")?;
            let in_session = obj.get("in_completed_session")?.as_bool()?;
            let rec_ok = obj.get("record_present")?.as_bool()?;
            let pending = str_vec(obj.get("pending_checkpoints")?)?;
            let owed = str_vec(obj.get("owed")?)?;
            let effect = obj.get("admitted_effect")?.as_str()?;
            let err = if norm.is_empty() || norm.chars().count() > 300 {
                "provide a concrete external failure reason (up to 300 characters)"
            } else if runtime != Some("codex") || !in_session {
                "blocker requires this Codex session's completed run"
            } else if !rec_ok
                || owed.is_empty()
                || owed
                    .iter()
                    .any(|c| !is_external_kind(c) || !pending.contains(c))
                || effect != "external_write"
            {
                "only recorded, admitted external publication debt can be blocked"
            } else {
                ""
            };
            Some(json!({"allowed": err.is_empty(), "normalized_reason": norm, "error": err}))
        }
        "check_marker" => {
            let owed = str_vec(obj.get("owed")?)?;
            let exp_ev = obj.get("expected_evidence_sha")?.as_str()?;
            let exp_rc = obj.get("expected_receipt_sha")?.as_str()?;
            let valid = !owed.is_empty()
                && owed.iter().all(|c| is_external_kind(c))
                && obj
                    .get("marker")
                    .and_then(Value::as_object)
                    .is_some_and(|m| {
                        m.get("evidence_sha256").and_then(Value::as_str) == Some(exp_ev)
                            && m.get("receipt_sha256").and_then(Value::as_str) == Some(exp_rc)
                            && m.get("checkpoints").and_then(str_vec).as_deref()
                                == Some(owed.as_slice())
                            && m.get("reason").and_then(Value::as_str).is_some_and(|r| {
                                !r.trim_matches(PythonText::whitespace).is_empty()
                                    && r.chars().count() <= 300
                            })
                    });
            Some(json!({"valid": valid}))
        }
        _ => None,
    }
}

fn closeout_reply(
    action: &str,
    msg: String,
    norm: Option<String>,
    tracking: Option<String>,
) -> Value {
    json!({
        "action": action,
        "message": msg,
        "normalized_reason": norm,
        "tracking_ref": tracking,
    })
}

fn closeout_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "closeout" => {
            let rec_ok = obj.get("record_present")?.as_bool()?;
            let problem = obj.get("record_problem")?.as_str()?;
            let has_owed = obj.get("has_outstanding")?.as_bool()?;
            let has_proof = obj.get("has_proof")?.as_bool()?;
            let has_debt = obj.get("has_retirement_debt")?.as_bool()?;
            let primary = obj.get("primary_root")?.as_str()?;
            if !rec_ok || has_owed {
                let why = if problem.is_empty() {
                    "pending"
                } else {
                    problem
                };
                return Some(closeout_reply(
                    "refuse",
                    format!("settle all publication items before closeout ({why})"),
                    None,
                    None,
                ));
            }
            if !has_proof || !has_debt {
                return Some(closeout_reply("noop", String::new(), None, None));
            }
            if opt_str(obj, "proof_root")? != Some(primary) {
                return Some(closeout_reply(
                    "refuse",
                    "publication closeout requires the bound repository and checkout".into(),
                    None,
                    None,
                ));
            }
            if let Some(raw) = opt_str(obj, "keep_reason")? {
                let cleaned = collapse_ws(raw);
                if cleaned.is_empty() || cleaned.chars().count() > 300 {
                    return Some(closeout_reply(
                        "refuse",
                        "specify a concrete preservation reason of up to 300 characters".into(),
                        None,
                        None,
                    ));
                }
                return Some(closeout_reply(
                    "record_keep_reason",
                    String::new(),
                    Some(cleaned),
                    None,
                ));
            }
            let (remote, target_ref) =
                (opt_str(obj, "proof_remote")??, opt_str(obj, "proof_ref")??);
            let branch = target_ref.strip_prefix("refs/heads/").unwrap_or(target_ref);
            Some(closeout_reply(
                "retire",
                String::new(),
                None,
                Some(format!("refs/remotes/{remote}/{branch}")),
            ))
        }
        "retirement_notice" => {
            let branch = opt_str(obj, "source_branch")?;
            let mut all_obs = true;
            let mut has_other_int = false;
            for item in obj.get("items")?.as_array()? {
                let io = item.as_object()?;
                let cp = io.get("checkpoint")?.as_str()?;
                if io.get("state")?.as_str()? != "observed" {
                    all_obs = false;
                }
                if checkpoint_kind(cp) == "publication.integrate" {
                    let target = cp.split_once('/').map_or("", |(_, t)| t);
                    if branch.is_some_and(|b| !b.is_empty() && target != b) {
                        has_other_int = true;
                    }
                }
            }
            let eligible = !obj.get("marker_exists")?.as_bool()?
                && obj.get("git_is_file")?.as_bool()?
                && obj.get("record_present")?.as_bool()?
                && all_obs
                && branch.is_some_and(|b| !b.is_empty())
                && has_other_int;
            Some(json!({"eligible": eligible}))
        }
        _ => None,
    }
}
