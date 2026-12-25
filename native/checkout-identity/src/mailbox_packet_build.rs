//! owner: mailbox v1/v2 packet validation, runtime normalization, and JSON packet assembly.
//! allowed imports: serde_json and crate::text::Text.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: mailbox_policy_probe, agent_mailbox_store, agent_mailbox_reference, and mailbox parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::text::Text;
use serde_json::{json, Map, Value};

const MAX_BODY_BYTES: usize = 32 * 1024;
const MAX_TTL_SECONDS: i64 = 7 * 24 * 60 * 60;

pub(super) struct MailboxPacketBuilder;

impl MailboxPacketBuilder {
    pub(super) fn build(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 12 {
            return None;
        }
        let schema = obj.get("schema_version")?.as_i64()?;
        let sender_raw = obj.get("sender")?.as_str()?;
        let recipient_raw = obj.get("recipient")?.as_str()?;
        let kind = obj.get("kind")?.as_str()?;
        let body = obj.get("body")?.as_str()?;
        let ttl = obj.get("ttl_seconds")?.as_i64()?;
        let session_raw = Self::opt_str(obj.get("moru_session_id")?)?;
        let dedupe_raw = Self::opt_str(obj.get("dedupe_key")?)?;
        let message_id = obj.get("message_id")?.as_str()?;
        let created_at = obj.get("created_at")?.as_str()?;
        let expires_at = obj.get("expires_at")?.as_str()?;
        let binding = obj.get("binding")?.as_object()?;

        let err = |msg: &str| Some(json!({"ok": false, "error": msg, "packet": null}));
        let Some(sender) = Self::norm_sender(sender_raw) else {
            return err("runtime must be agy, antigravity, claude, codex, or grok");
        };
        let Some(recipient) = Self::norm_runtime(recipient_raw) else {
            return err("runtime must be agy, antigravity, claude, codex, or grok");
        };
        let session = Text::py_strip(session_raw.unwrap_or(""));
        if !session.is_empty() && !Self::is_session_id(session) {
            return err("moru_session_id must be 1-128 ASCII identifier characters");
        }
        let dedupe = Text::py_strip(dedupe_raw.unwrap_or(""));
        if !dedupe.is_empty() && !Self::is_dedupe_key(dedupe) {
            return err("dedupe_key must be 1-160 ASCII identifier characters");
        }
        if !matches!(kind, "opinion" | "review" | "task" | "result") {
            return err("mailbox kind must be opinion, review, task, or result");
        }
        let stripped_body = Text::py_strip(body);
        if stripped_body.is_empty() {
            return err("mailbox body must be provided on stdin");
        }
        if body.len() > MAX_BODY_BYTES {
            return err("mailbox body exceeds the 32768-byte limit");
        }
        if !(1..=MAX_TTL_SECONDS).contains(&ttl) {
            return err("mailbox TTL must be between 1 and 604800 seconds");
        }
        if !Self::is_hex(message_id, 32) || created_at.is_empty() || expires_at.is_empty() {
            return None;
        }

        let mut packet = Map::new();
        packet.insert("schema_version".into(), json!(schema));
        packet.insert("message_id".into(), json!(message_id));
        match schema {
            1 if binding.len() == 3 => {
                let pfp = binding.get("project_fingerprint")?.as_str()?;
                let rid = binding.get("source_run_id")?.as_str()?;
                let efp = binding.get("evidence_fingerprint")?.as_str()?;
                if !Self::is_hex(pfp, 64) || !Self::is_hex(rid, 32) || !Self::is_hex(efp, 64) {
                    return None;
                }
                packet.insert("project_fingerprint".into(), json!(pfp));
                packet.insert("source_run_id".into(), json!(rid));
                packet.insert("evidence_fingerprint".into(), json!(efp));
            }
            2 if binding.len() == 1 => {
                let repo_id = binding.get("repository_id")?.as_str()?;
                if repo_id.is_empty() {
                    return None;
                }
                packet.insert("repository_id".into(), json!(repo_id));
            }
            _ => return None,
        }
        packet.insert("sender".into(), json!(sender));
        packet.insert("recipient".into(), json!(recipient));
        packet.insert("kind".into(), json!(kind));
        packet.insert("body".into(), json!(stripped_body));
        packet.insert("created_at".into(), json!(created_at));
        packet.insert("expires_at".into(), json!(expires_at));
        if !session.is_empty() {
            packet.insert("moru_session_id".into(), json!(session));
        }
        if !dedupe.is_empty() {
            packet.insert("dedupe_key".into(), json!(dedupe));
        }
        Some(json!({"ok": true, "error": "", "packet": Value::Object(packet)}))
    }

    fn norm_runtime(value: &str) -> Option<&'static str> {
        match Text::py_strip(value).to_ascii_lowercase().as_str() {
            "agy" | "antigravity" => Some("antigravity"),
            "claude" => Some("claude"),
            "codex" => Some("codex"),
            "grok" => Some("grok"),
            _ => None,
        }
    }

    fn norm_sender(value: &str) -> Option<&'static str> {
        if Text::py_strip(value).eq_ignore_ascii_case("hq") {
            Some("hq")
        } else {
            Self::norm_runtime(value)
        }
    }

    fn is_hex(value: &str, len: usize) -> bool {
        value.len() == len
            && value
                .bytes()
                .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    }

    fn is_session_id(value: &str) -> bool {
        (1..=128).contains(&value.len())
            && value
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
    }

    fn is_dedupe_key(value: &str) -> bool {
        (1..=160).contains(&value.len())
            && value
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b':' | b'.' | b'_' | b'-'))
    }

    pub(super) fn opt_str(value: &Value) -> Option<Option<&str>> {
        if value.is_null() {
            Some(None)
        } else {
            Some(Some(value.as_str()?))
        }
    }
}
