//! owner: SkillBundlePlanGuard; allowed imports: serde_json and crate::python_text::PythonText;
//! forbidden imports: filesystem, process, environment, or clocks;
//! callers/tests: skill_bundle_policy.rs, scripts/migrate_skill_bundles.py, skill_bundle_policy_tests.rs, test_migrate_skill_bundles_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_migrate_skill_bundles tests.test_migrate_skill_bundles_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

const STUB_MARKER: &str = "moru_skill_bundle_stub: true";

pub(super) struct SkillBundlePlanGuard;

impl SkillBundlePlanGuard {
    pub(super) fn validate(obj: &Map<String, Value>) -> Option<Value> {
        let identity = obj.get("identity")?.as_object()?;
        let source = identity.get("source")?.as_str()?;
        let skill_id = identity.get("skill")?.as_str()?;
        let ref_id = identity.get("reference")?.as_str()?;
        let current = obj.get("current")?.as_str()?;
        let preserved = match obj.get("preserved") {
            None | Some(Value::Null) => None,
            Some(Value::String(s)) => Some(s.as_str()),
            _ => return None,
        };
        let keep_stub = obj.get("keep_stub")?.as_bool()?;
        let Some(plan) = obj.get("plan").and_then(Value::as_object) else {
            return Some(reject("not_a_dict"));
        };
        if plan.len() != 6
            || ![
                "source",
                "skill",
                "reference",
                "skill_text",
                "stub_text",
                "reference_text",
            ]
            .iter()
            .all(|k| plan.contains_key(*k))
        {
            return Some(reject("missing_or_extra_keys"));
        }
        if plan.get("source").and_then(Value::as_str) != Some(source)
            || plan.get("skill").and_then(Value::as_str) != Some(skill_id)
            || plan.get("reference").and_then(Value::as_str) != Some(ref_id)
        {
            return Some(reject("identity_mismatch"));
        }
        let Some(skill_text) = plan.get("skill_text").and_then(Value::as_str) else {
            return Some(reject("invalid_text_types"));
        };
        let stub_text = match (keep_stub, plan.get("stub_text")) {
            (true, Some(Value::String(s))) => Some(s.as_str()),
            (false, Some(Value::Null)) => None,
            _ => return Some(reject("invalid_text_types")),
        };
        let ref_text = match (preserved.is_none(), plan.get("reference_text")) {
            (true, Some(Value::String(s))) => Some(s.as_str()),
            (false, Some(Value::Null)) => None,
            _ => return Some(reject("invalid_text_types")),
        };
        let original = preserved.unwrap_or(current);
        let stem = source
            .rsplit('/')
            .next()
            .and_then(|name| name.strip_suffix(".md"))?;
        let title = extract_title(original, stem)?;
        let heading = format!("# {title}\n");
        if !skill_text.contains(&heading) {
            return Some(reject("missing_skill_heading"));
        }
        if let Some(stub) = stub_text {
            if !stub.contains(STUB_MARKER) {
                return Some(reject("missing_stub_marker"));
            }
            if !stub.contains(&heading) {
                return Some(reject("missing_stub_heading"));
            }
        }
        if let Some(rewritten) = ref_text {
            if !preserves_body(current, rewritten) {
                return Some(reject("body_not_preserved"));
            }
        }
        Some(json!({"valid": true, "reason": Value::Null}))
    }
}

fn reject(reason: &str) -> Value {
    json!({"valid": false, "reason": reason})
}

fn extract_title(text: &str, fallback: &str) -> Option<String> {
    for line in PythonText::splitlines(text) {
        if let Some(rest) = line.strip_prefix("# ") {
            return Some(rest.trim_matches(PythonText::whitespace).to_owned());
        }
    }
    if !fallback.is_ascii() {
        return None;
    }
    let mut prev_cased = false;
    Some(
        fallback
            .chars()
            .map(|ch| {
                let out = if ch == '-' {
                    ' '
                } else if prev_cased {
                    ch.to_ascii_lowercase()
                } else {
                    ch.to_ascii_uppercase()
                };
                prev_cased = ch.is_ascii_alphabetic();
                out
            })
            .collect(),
    )
}

fn split_target(link: &str) -> (&str, &str) {
    match link.find('#') {
        Some(idx) => (&link[..idx], &link[idx..]),
        None => (link, ""),
    }
}

fn has_uri_scheme(path: &str) -> bool {
    let mut bytes = path.bytes();
    let Some(first) = bytes.next() else {
        return false;
    };
    if !first.is_ascii_alphabetic() {
        return false;
    }
    for byte in bytes {
        if byte == b':' {
            return true;
        }
        if !(byte.is_ascii_alphanumeric() || matches!(byte, b'+' | b'.' | b'-')) {
            return false;
        }
    }
    false
}

fn next_markdown_link(text: &str, mut from: usize) -> Option<(usize, usize, usize)> {
    while let Some(rel) = text[from..].find('[') {
        let open = from + rel;
        let close_rel = text[open + 1..].find(']')?;
        let close = open + 1 + close_rel;
        if close > open + 1 && text[close + 1..].starts_with('(') {
            let dest_start = close + 2;
            let end_rel = text[dest_start..].find(')')?;
            if end_rel > 0 {
                let dest_end = dest_start + end_rel;
                return Some((dest_start, dest_end, dest_end + 1));
            }
        }
        from = open + 1;
    }
    None
}

fn preserves_body(current: &str, rewritten: &str) -> bool {
    if current == rewritten {
        return true;
    }
    let (mut start, mut cursor) = (0usize, 0usize);
    while let Some((dest_start, dest_end, match_end)) = next_markdown_link(current, start) {
        let prefix = &current[start..dest_start];
        if !rewritten[cursor..].starts_with(prefix) {
            return false;
        }
        cursor += prefix.len();
        let Some(end_rel) = rewritten[cursor..].find(')') else {
            return false;
        };
        if end_rel == 0 {
            return false;
        }
        let raw = &current[dest_start..dest_end];
        let changed = &rewritten[cursor..cursor + end_rel];
        if raw != changed {
            let (target, anchor) = split_target(raw.trim_matches(PythonText::whitespace));
            let (replacement, suffix) = split_target(changed);
            if suffix != anchor
                || replacement.starts_with(['/', '<', '\\'])
                || replacement != replacement.trim_matches(PythonText::whitespace)
                || replacement
                    .chars()
                    .any(|c| matches!(c, '\r' | '\n' | '\t' | '\0'))
                || target.is_empty()
                || replacement.is_empty()
                || has_uri_scheme(target)
                || has_uri_scheme(replacement)
            {
                return false;
            }
        }
        start = match_end;
        cursor += end_rel + 1;
    }
    current[start..] == rewritten[cursor..]
}
