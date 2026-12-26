//! owner: Pure mailbox delivery claim selection and lease-state transition policy for Unit #6.
//! allowed imports: crate::text::Text, serde_json, std::collections::HashSet.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, agent_mailbox_delivery, and mailbox parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::text::Text;
use serde_json::{json, Map, Value};
use std::collections::HashSet;

const MAX_CANDIDATES: usize = 256;

pub(super) struct MailboxDeliveryClaimPolicy;

impl MailboxDeliveryClaimPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "mailbox-delivery-claim-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "claim_select" if obj.len() == 7 => Self::claim_select(obj),
            "lease_transition" if obj.len() == 5 => Self::lease_transition(obj),
            _ => None,
        }
    }

    fn claim_select(obj: &Map<String, Value>) -> Option<Value> {
        let targeted_only = obj.get("targeted_only")?.as_bool()?;
        let cur_moru = Text::py_strip(obj.get("current_moru_session")?.as_str()?);
        let cur_sid = obj.get("current_session_id")?.as_str()?;
        let limit = Self::strict_i64(obj.get("limit")?)?;
        let already_claimed = Self::strict_i64(obj.get("already_claimed")?)?;
        let candidates = obj.get("candidates")?.as_array()?;
        if limit < 0 || already_claimed < 0 || candidates.len() > MAX_CANDIDATES {
            return None;
        }
        if targeted_only && cur_moru.is_empty() {
            return Some(json!({"claim_indices": [], "commit_acked_indices": []}));
        }
        let mut remaining = (limit - already_claimed).max(0) as usize;
        if remaining == 0 {
            return Some(json!({"claim_indices": [], "commit_acked_indices": []}));
        }
        let mut claim_indices: Vec<usize> = Vec::new();
        let mut commit_acked_indices: Vec<usize> = Vec::new();
        let mut batch_ids: HashSet<String> = HashSet::new();
        let mut batch_scopes: HashSet<(String, String, String)> = HashSet::new();

        for item in candidates {
            let row = item.as_object()?;
            let idx = Self::strict_i64(row.get("index")?)?;
            if idx < 0 {
                return None;
            }
            let mid = row.get("message_id")?.as_str()?;
            let pkt_moru =
                Text::py_strip(Self::opt_str(row.get("moru_session_id")?)?.unwrap_or(""));
            let sender = Text::py_strip(row.get("sender")?.as_str()?).to_ascii_lowercase();
            let dkey = Text::py_strip(Self::opt_str(row.get("dedupe_key")?)?.unwrap_or(""));
            let lease_sid = Self::opt_str(row.get("lease_session_id")?)?;
            let lease_state = Self::opt_str(row.get("lease_state")?)?;
            let lease_live = row.get("lease_live")?.as_bool()?;
            let dedupe_acked = row.get("dedupe_acked")?.as_bool()?;
            let in_seen_ids = row.get("in_seen_ids")?.as_bool()?;
            let in_seen_or_delivered = row.get("in_seen_or_delivered_keys")?.as_bool()?;

            if targeted_only && pkt_moru.is_empty() {
                continue;
            }
            if !pkt_moru.is_empty()
                && (cur_moru.is_empty() || !pkt_moru.eq_ignore_ascii_case(cur_moru))
            {
                continue;
            }
            if in_seen_ids || batch_ids.contains(mid) {
                continue;
            }
            if lease_live && (lease_sid != Some(cur_sid) || lease_state == Some("delivered")) {
                continue;
            }
            let scope = if dkey.is_empty() {
                None
            } else {
                Some((sender, pkt_moru.to_ascii_lowercase(), dkey.to_string()))
            };
            if scope.is_some() {
                if dedupe_acked {
                    commit_acked_indices.push(idx as usize);
                    continue;
                }
                if in_seen_or_delivered {
                    continue;
                }
                if let Some(ref sc) = scope {
                    if batch_scopes.contains(sc) {
                        continue;
                    }
                }
            }
            batch_ids.insert(mid.to_string());
            if let Some(sc) = scope {
                batch_scopes.insert(sc);
            }
            claim_indices.push(idx as usize);
            remaining -= 1;
            if remaining == 0 {
                break;
            }
        }
        Some(json!({
            "claim_indices": claim_indices,
            "commit_acked_indices": commit_acked_indices,
        }))
    }

    fn lease_transition(obj: &Map<String, Value>) -> Option<Value> {
        let action = obj.get("action")?.as_str()?;
        let lease_sid = Self::opt_str(obj.get("lease_session_id")?)?;
        let lease_state = Self::opt_str(obj.get("lease_state")?)?;
        let cur_sid = obj.get("current_session_id")?.as_str()?;
        match action {
            "mark_delivered" => {
                let update = lease_sid == Some(cur_sid);
                Some(
                    json!({"update": update, "next_state": if update { json!("delivered") } else { Value::Null }}),
                )
            }
            "retry_rejected" => {
                let update = lease_sid == Some(cur_sid) && lease_state == Some("delivered");
                Some(
                    json!({"update": update, "next_state": if update { json!("claimed") } else { Value::Null }}),
                )
            }
            _ => None,
        }
    }

    fn opt_str(value: &Value) -> Option<Option<&str>> {
        if value.is_null() {
            Some(None)
        } else {
            Some(Some(value.as_str()?))
        }
    }

    fn strict_i64(value: &Value) -> Option<i64> {
        if value.is_boolean() {
            return None;
        }
        value.as_i64()
    }
}

#[cfg(test)]
#[path = "mailbox_delivery_claim_policy_tests.rs"]
mod tests;
