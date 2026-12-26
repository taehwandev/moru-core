//! owner: Private acknowledgement receipt and dedupe record/digest projection helpers for mailbox_store_validation.
//! allowed imports: crate::text::Text, serde_json, sha2, and super::MailboxStoreValidation.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: mailbox_store_validation and mailbox parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use super::MailboxStoreValidation;
use crate::text::Text;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};

pub(super) struct MailboxStoreRecords;

impl MailboxStoreRecords {
    pub(super) fn acknowledgement_project(obj: &Map<String, Value>) -> Option<Value> {
        let schema = MailboxStoreValidation::strict_i64(obj.get("schema_version")?)?;
        let packet = obj.get("packet")?.as_object()?;
        let consumed_at = obj.get("consumed_at")?.as_str()?;
        let mid = packet.get("message_id")?.as_str()?;
        let recipient = packet.get("recipient")?.as_str()?;
        match schema {
            1 => {
                let pfp = packet.get("project_fingerprint")?.as_str()?;
                let run_id = packet.get("source_run_id")?.as_str()?;
                Some(json!({
                    "receipt": {
                        "schema_version": 1,
                        "message_id": mid,
                        "project_fingerprint": pfp,
                        "source_run_id": run_id,
                        "recipient": recipient,
                        "consumed_at": consumed_at,
                    }
                }))
            }
            2 => {
                let repo_id = packet.get("repository_id")?.as_str()?;
                Some(json!({
                    "receipt": {
                        "schema_version": 2,
                        "message_id": mid,
                        "repository_id": repo_id,
                        "recipient": recipient,
                        "consumed_at": consumed_at,
                    }
                }))
            }
            _ => None,
        }
    }

    pub(super) fn dedupe_record_project(obj: &Map<String, Value>) -> Option<Value> {
        let sender = Text::py_strip(obj.get("sender")?.as_str()?).to_ascii_lowercase();
        let recipient_raw = Text::py_strip(obj.get("recipient")?.as_str()?).to_ascii_lowercase();
        let recipient =
            MailboxStoreValidation::norm_runtime(&recipient_raw).unwrap_or(&recipient_raw);
        let moru_sess = Text::py_strip(obj.get("moru_session_id")?.as_str()?);
        let key = obj.get("dedupe_key")?.as_str()?;
        let message_id = obj.get("message_id")?.as_str()?;
        let recorded_at = obj.get("recorded_at")?.as_str()?;
        let expires_at = obj.get("expires_at")?.as_str()?;
        let state = obj.get("state")?.as_str()?;
        if !MailboxStoreValidation::is_dedupe_key(key) {
            return None;
        }
        let scope = format!(
            "{sender}\0{recipient}\0{}\0{key}",
            moru_sess.to_ascii_lowercase()
        );
        let digest = format!("{:x}", Sha256::digest(scope.as_bytes()));
        Some(json!({
            "digest": digest,
            "record": {
                "schema_version": 1,
                "message_id": message_id,
                "dedupe_key": key,
                "sender": sender,
                "recipient": recipient,
                "moru_session_id": moru_sess,
                "state": state,
                "recorded_at": recorded_at,
                "expires_at": expires_at,
            }
        }))
    }
}
