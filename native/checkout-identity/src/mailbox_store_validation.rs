//! owner: Pure inbound v1/v2 mailbox packet schema validation and store-record dispatch for Unit #6.
//! allowed imports: crate::text::Text, serde_json, and private mailbox_store_records submodule.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, agent_mailbox_store, agent_mailbox_reference, agent_mailbox_dedupe, and mailbox parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "mailbox_store_records.rs"]
mod mailbox_store_records;

use crate::text::Text;
use mailbox_store_records::MailboxStoreRecords;
use serde_json::{json, Map, Value};

const MAX_BODY_BYTES: usize = 32 * 1024;
const MAX_TTL_SECONDS: f64 = (7 * 24 * 60 * 60) as f64;
const V1_REQUIRED: [&str; 11] = [
    "schema_version",
    "message_id",
    "project_fingerprint",
    "source_run_id",
    "evidence_fingerprint",
    "sender",
    "recipient",
    "kind",
    "body",
    "created_at",
    "expires_at",
];
const V2_REQUIRED: [&str; 9] = [
    "schema_version",
    "message_id",
    "repository_id",
    "sender",
    "recipient",
    "kind",
    "body",
    "created_at",
    "expires_at",
];
const OPTIONAL_FIELDS: [&str; 2] = ["moru_session_id", "dedupe_key"];

pub(super) struct MailboxStoreValidation;

impl MailboxStoreValidation {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "mailbox-store-packet-validate" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "validate_v1_packet" if obj.len() == 7 => Self::validate_v1_packet(obj),
            "validate_v2_packet" if obj.len() == 6 => Self::validate_v2_packet(obj),
            "acknowledgement_project" if obj.len() == 4 => {
                MailboxStoreRecords::acknowledgement_project(obj)
            }
            "dedupe_record_project" if obj.len() == 9 => {
                MailboxStoreRecords::dedupe_record_project(obj)
            }
            _ => None,
        }
    }

    fn validate_v1_packet(obj: &Map<String, Value>) -> Option<Value> {
        let Some(packet) = obj.get("packet")?.as_object() else {
            return Self::err("local agent mailbox packet uses an unsupported schema");
        };
        let expected_pfp = obj.get("expected_project_fingerprint")?.as_str()?;
        let expected_run_id = obj.get("expected_run_id")?.as_str()?;
        let expected_recipient = obj.get("expected_recipient")?.as_str()?;
        let expected_mid = obj.get("expected_message_id")?.as_str()?;
        let lifetime = obj.get("lifetime_seconds")?.as_f64()?;
        if !lifetime.is_finite() {
            return None;
        }
        if !Self::has_allowed_keys(packet, &V1_REQUIRED)
            || Self::strict_i64(packet.get("schema_version")?) != Some(1)
        {
            return Self::err("local agent mailbox packet uses an unsupported schema");
        }
        if packet.get("project_fingerprint").and_then(Value::as_str) != Some(expected_pfp) {
            return Self::err("local agent mailbox packet belongs to a different project");
        }
        if packet.get("source_run_id").and_then(Value::as_str) != Some(expected_run_id) {
            return Self::err("local agent mailbox packet belongs to a different Moru run");
        }
        if packet.get("message_id").and_then(Value::as_str) != Some(expected_mid)
            || !Self::is_hex(expected_mid, 32)
        {
            return Self::err("local agent mailbox packet has an invalid message id");
        }
        let sender = packet.get("sender").and_then(Value::as_str).unwrap_or("");
        if packet.get("recipient").and_then(Value::as_str) != Some(expected_recipient)
            || Self::norm_sender(sender).is_none()
        {
            return Self::err("local agent mailbox packet has an invalid runtime binding");
        }
        if let Some(err) = Self::check_optional_fields(packet) {
            return Self::err(err);
        }
        let ev_fp = packet
            .get("evidence_fingerprint")
            .and_then(Value::as_str)
            .unwrap_or("");
        if !Self::is_hex(ev_fp, 64) {
            return Self::err("local agent mailbox packet has an invalid evidence binding");
        }
        let kind = packet.get("kind").and_then(Value::as_str).unwrap_or("");
        let body = packet.get("body").and_then(Value::as_str).unwrap_or("");
        if let Some(err) = Self::check_content(kind, body) {
            return Self::err(err);
        }
        if lifetime <= 0.0 || lifetime > MAX_TTL_SECONDS {
            return Self::err("local agent mailbox packet has an invalid TTL");
        }
        Some(json!({"ok": true, "error": ""}))
    }

    fn validate_v2_packet(obj: &Map<String, Value>) -> Option<Value> {
        let Some(packet) = obj.get("packet")?.as_object() else {
            return Self::err("local agent mailbox packet uses an unsupported schema");
        };
        let expected_repo_id = obj.get("expected_repository_id")?.as_str()?;
        let expected_recipient = obj.get("expected_recipient")?.as_str()?;
        let expected_mid = obj.get("expected_message_id")?.as_str()?;
        let lifetime = obj.get("lifetime_seconds")?.as_f64()?;
        if !lifetime.is_finite() {
            return None;
        }
        if !Self::has_allowed_keys(packet, &V2_REQUIRED)
            || Self::strict_i64(packet.get("schema_version")?) != Some(2)
        {
            return Self::err("local agent mailbox packet uses an unsupported schema");
        }
        if packet.get("repository_id").and_then(Value::as_str) != Some(expected_repo_id)
            || packet.get("recipient").and_then(Value::as_str) != Some(expected_recipient)
        {
            return Self::err(
                "local agent mailbox packet has an invalid repository/runtime binding",
            );
        }
        if packet.get("message_id").and_then(Value::as_str) != Some(expected_mid)
            || !Self::is_hex(expected_mid, 32)
        {
            return Self::err("local agent mailbox packet has an invalid message id");
        }
        let sender = packet.get("sender").and_then(Value::as_str).unwrap_or("");
        if Self::norm_sender(sender).is_none() {
            return Self::err("runtime must be agy, antigravity, claude, codex, or grok");
        }
        if let Some(err) = Self::check_optional_fields(packet) {
            return Self::err(err);
        }
        let Some(body) = packet.get("body").and_then(Value::as_str) else {
            return Self::err("mailbox body must be text");
        };
        let kind = packet.get("kind").and_then(Value::as_str).unwrap_or("");
        if let Some(err) = Self::check_content(kind, body) {
            return Self::err(err);
        }
        if lifetime <= 0.0 || lifetime > MAX_TTL_SECONDS {
            return Self::err("local agent mailbox packet has an invalid TTL");
        }
        Some(json!({"ok": true, "error": ""}))
    }

    fn has_allowed_keys(packet: &Map<String, Value>, required: &[&str]) -> bool {
        required.iter().all(|k| packet.contains_key(*k))
            && packet
                .keys()
                .all(|k| required.contains(&k.as_str()) || OPTIONAL_FIELDS.contains(&k.as_str()))
    }

    fn check_optional_fields(packet: &Map<String, Value>) -> Option<&'static str> {
        if let Some(val) = packet.get("moru_session_id") {
            let Some(raw) = val.as_str() else {
                return Some("local agent mailbox packet has an invalid moru_session_id");
            };
            let cleaned = Text::py_strip(raw);
            if cleaned.is_empty() || !Self::is_session_id(cleaned) {
                return Some("local agent mailbox packet has an invalid moru_session_id");
            }
        }
        if let Some(val) = packet.get("dedupe_key") {
            let Some(raw) = val.as_str() else {
                return Some("local agent mailbox packet has an invalid dedupe_key");
            };
            let cleaned = Text::py_strip(raw);
            if cleaned.is_empty() || !Self::is_dedupe_key(cleaned) {
                return Some("local agent mailbox packet has an invalid dedupe_key");
            }
        }
        None
    }

    fn check_content(kind: &str, body: &str) -> Option<&'static str> {
        if !matches!(kind, "opinion" | "review" | "task" | "result") {
            return Some("mailbox kind must be opinion, review, task, or result");
        }
        if Text::py_strip(body).is_empty() {
            return Some("mailbox body must be provided on stdin");
        }
        if body.len() > MAX_BODY_BYTES {
            return Some("mailbox body exceeds the 32768-byte limit");
        }
        None
    }

    pub(super) fn norm_runtime(value: &str) -> Option<&'static str> {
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

    pub(super) fn is_dedupe_key(value: &str) -> bool {
        (1..=160).contains(&value.len())
            && value
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b':' | b'.' | b'_' | b'-'))
    }

    pub(super) fn strict_i64(value: &Value) -> Option<i64> {
        if value.is_boolean() {
            return None;
        }
        value.as_i64()
    }

    fn err(msg: &str) -> Option<Value> {
        Some(json!({"ok": false, "error": msg}))
    }
}

#[cfg(test)]
#[path = "mailbox_store_validation_tests.rs"]
mod tests;
