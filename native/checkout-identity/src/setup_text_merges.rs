//! owner: pure managed-text merges for setup-agent-hooks Codex prefix rules and legacy runtime-bridge block cleanup.
//! allowed imports: serde_json, std::collections::HashSet, and crate::text::Text.
//! forbidden imports: filesystem, process execution, environment reads, and config writes.
//! callers/tests: setup_hooks_policy, setup_config_files, runtime_bridge_cleanup, and setup parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::text::Text;
use serde_json::{json, Value};
use std::collections::HashSet;

const MAX_ITEMS: usize = 2048;
const MAX_TEXT_BYTES: usize = 512 * 1024;
const CODEX_BEGIN: &str = "# moru-hooks:begin";
const CODEX_END: &str = "# moru-hooks:end";
const LEGACY_BRIDGE_BEGIN: &str = "<!-- BEGIN MANAGED RUNTIME BRIDGE -->";
const LEGACY_BRIDGE_END: &str = "<!-- END MANAGED RUNTIME BRIDGE -->";

pub(super) struct SetupTextMerges;

impl SetupTextMerges {
    pub(super) fn codex_rules_plan(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 4 {
            return None;
        }
        let original = obj.get("original")?.as_str()?;
        if original.len() > MAX_TEXT_BYTES {
            return None;
        }
        let entries = Self::str_list(obj.get("entries")?)?;
        let cleanup = Self::str_list(obj.get("cleanup_entries")?)?;
        let dry_run = obj.get("dry_run")?.as_bool()?;

        let mut block = String::from("# moru-hooks:begin\n# Managed by Moru Core setup. Keep narrow; do not replace with broad python3 rules.\n");
        for entry in &entries {
            block.push_str(entry);
            block.push('\n');
        }
        block.push_str("# moru-hooks:end\n");

        let generated: HashSet<&str> = entries.iter().chain(cleanup.iter()).copied().collect();
        let mut raw_parts: Vec<&str> = Vec::new();
        let mut cursor = 0;
        while let Some(rel_start) = original[cursor..].find(CODEX_BEGIN) {
            let start = cursor + rel_start;
            let after_begin = start + CODEX_BEGIN.len();
            let Some(rel_end) = original[after_begin..].find(CODEX_END) else {
                break;
            };
            let mut end = after_begin + rel_end + CODEX_END.len();
            if original.as_bytes().get(end) == Some(&b'\n') {
                end += 1;
            }
            raw_parts.push(&original[cursor..start]);
            cursor = end;
        }
        raw_parts.push(&original[cursor..]);

        let filter_part = |part: &str| -> String {
            Self::split_keepends(part)
                .into_iter()
                .filter(|line| !generated.contains(Text::py_strip(line)))
                .collect()
        };
        let mut before = filter_part(raw_parts[0]);
        if !before.is_empty() && !before.ends_with('\n') {
            before.push('\n');
        }
        let mut updated = before + &block;
        for part in &raw_parts[1..] {
            updated.push_str(&filter_part(part));
        }
        if updated == original {
            return Some(json!({"status": "ok", "updated": null}));
        }
        if dry_run {
            return Some(json!({"status": "missing", "updated": null}));
        }
        Some(json!({"status": "installed", "updated": updated}))
    }

    pub(super) fn bridge_cleanup_plan(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 3 {
            return None;
        }
        let text = obj.get("text")?.as_str()?;
        if text.len() > MAX_TEXT_BYTES {
            return None;
        }
        let is_owned = obj.get("is_moru_owned")?.as_bool()?;
        let dry_run = obj.get("dry_run")?.as_bool()?;

        let mut removed: Vec<&str> = Vec::new();
        let mut remaining = String::new();
        let (mut cursor, mut scan) = (0usize, 0usize);
        while let Some(rel) = text[scan..].find("<!-- ") {
            let start = scan + rel;
            let tail = &text[start..];
            let matched_end = if let Some(after) = tail.strip_prefix(LEGACY_BRIDGE_BEGIN) {
                after
                    .find(LEGACY_BRIDGE_END)
                    .map(|p| start + LEGACY_BRIDGE_BEGIN.len() + p + LEGACY_BRIDGE_END.len())
            } else {
                let after_open = &tail[5..];
                let name_len = after_open
                    .bytes()
                    .take_while(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || *b == b'-')
                    .count();
                let name = &after_open[..name_len];
                if !name.is_empty()
                    && after_open[name_len..].starts_with("-runtime-bridge:start -->")
                {
                    let body_start = start + 5 + name_len + "-runtime-bridge:start -->".len();
                    let end_tag = format!("<!-- {}-runtime-bridge:end -->", name);
                    text[body_start..]
                        .find(&end_tag)
                        .map(|p| body_start + p + end_tag.len())
                } else {
                    None
                }
            };
            if let Some(mut end) = matched_end {
                if text[end..].starts_with("\r\n") {
                    end += 2;
                } else if text[end..].starts_with('\n') {
                    end += 1;
                }
                remaining.push_str(&text[cursor..start]);
                removed.push(&text[start..end]);
                cursor = end;
                scan = end;
            } else {
                scan = start + 5;
            }
        }
        remaining.push_str(&text[cursor..]);
        let delete_file = is_owned && Text::py_strip(&remaining).is_empty();
        let status = if removed.is_empty() {
            ""
        } else if delete_file {
            if dry_run {
                "would_delete"
            } else {
                "deleted"
            }
        } else if dry_run {
            "would_remove"
        } else {
            "removed"
        };
        Some(
            json!({"removed": removed, "remaining": remaining, "delete_file": delete_file, "status": status}),
        )
    }

    fn split_keepends(text: &str) -> Vec<&str> {
        let bytes = text.as_bytes();
        let mut out = Vec::new();
        let (mut start, mut i) = (0, 0);
        while i < bytes.len() {
            if bytes[i] == b'\n' {
                out.push(&text[start..=i]);
                i += 1;
                start = i;
            } else if bytes[i] == b'\r' {
                if bytes.get(i + 1) == Some(&b'\n') {
                    i += 1;
                }
                out.push(&text[start..=i]);
                i += 1;
                start = i;
            } else {
                i += 1;
            }
        }
        if start < bytes.len() {
            out.push(&text[start..]);
        }
        out
    }

    fn str_list(value: &Value) -> Option<Vec<&str>> {
        let items = value.as_array()?;
        (items.len() <= MAX_ITEMS)
            .then(|| items.iter().map(Value::as_str).collect())
            .flatten()
    }
}
