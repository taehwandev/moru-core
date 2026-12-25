//! owner: lesson-compaction report validation, resume continuation validation, deterministic report formatting, and write-receipt policy.
//! allowed imports: serde_json, std::cmp::Reverse, std::fmt::Write, and std::path::{Component, Path}.
//! forbidden imports: filesystem, locks, environment reads, credentials, clocks, and writes.
//! callers/tests: completion_process, lessons-compact, lesson_compaction_policy_tests, and test_lessons_compact_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};
use std::{
    cmp::Reverse,
    fmt::Write,
    path::{Component, Path},
};

pub(super) struct LessonCompactionPolicy;

impl LessonCompactionPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "lesson-compaction-validate-report" => Self::validate_report(payload),
            "lesson-compaction-validate-resume" => Self::validate_resume(payload),
            "lesson-compaction-format-report" => Self::format_report(payload),
            "lesson-compaction-write-receipt" => Self::write_receipt(payload),
            _ => None,
        }
    }

    fn validate_report(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 2)?;
        match obj.get("mode")?.as_str()? {
            "record_name" => {
                let valid = obj.get("name")?.as_str().is_some_and(is_safe_record_name);
                Some(json!({"valid": valid}))
            }
            "apply_report" => {
                let Some(native) = obj.get("native")?.as_object() else {
                    return Some(json!({"valid": false}));
                };
                if native.len() != 4 {
                    return Some(json!({"valid": false}));
                }
                let Some(_) = native.get("output").and_then(Value::as_str) else {
                    return Some(json!({"valid": false}));
                };
                let Some(stale) = native.get("stale").and_then(Value::as_array) else {
                    return Some(json!({"valid": false}));
                };
                if !stale.iter().all(Value::is_string) {
                    return Some(json!({"valid": false}));
                }
                let Some(removed) = native.get("removed").and_then(Value::as_u64) else {
                    return Some(json!({"valid": false}));
                };
                let Some((fold_count, expected_removed)) =
                    native.get("folds").and_then(validate_folds_rows)
                else {
                    return Some(json!({"valid": false}));
                };
                if expected_removed != removed {
                    return Some(json!({"valid": false}));
                }
                Some(json!({
                    "valid": true,
                    "fold_count": fold_count,
                    "removed": removed,
                }))
            }
            _ => None,
        }
    }

    fn validate_resume(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 1)?;
        let Some(job) = obj.get("job")?.as_object() else {
            return Some(json!({
                "valid": false,
                "error": "invalid compaction continuation",
            }));
        };
        let valid_header = job
            .get("inbox")
            .and_then(Value::as_str)
            .is_some_and(is_inbox_path)
            && job
                .get("stale")
                .and_then(Value::as_array)
                .is_some_and(|items| items.iter().all(Value::is_string))
            && job.get("written").and_then(Value::as_u64).is_some()
            && job.get("marked").and_then(Value::as_u64).is_some()
            && job.get("removed").and_then(Value::as_u64).is_some()
            && job.get("micros").and_then(Value::as_i64).is_some()
            && job.contains_key("folds");
        if !valid_header {
            return Some(json!({
                "valid": false,
                "error": "invalid compaction continuation",
            }));
        }
        let folds = job.get("folds")?;
        if folds.is_null() {
            return Some(json!({"valid": true, "has_folds": false}));
        }
        if validate_folds_rows(folds).is_some() {
            return Some(json!({"valid": true, "has_folds": true}));
        }
        Some(json!({
            "valid": false,
            "error": "invalid compaction continuation paths",
        }))
    }

    fn format_report(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 7)?;
        let inbox = obj.get("inbox")?.as_str()?;
        let records = obj.get("records")?.as_u64()?;
        let lessons = obj.get("lessons")?.as_u64()?;
        let stale_count = obj.get("stale_count")?.as_u64()?;
        let apply = obj.get("apply")?.as_bool()?;
        let unreadable = obj
            .get("unreadable_names")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        let raw_folds = obj.get("folds")?.as_array()?;
        let mut folds = Vec::with_capacity(raw_folds.len());
        let mut removed = 0u64;
        for item in raw_folds {
            let map = item.as_object().filter(|o| o.len() == 3)?;
            let lesson_id = map.get("lesson_id")?.as_str()?;
            let file_count = map.get("file_count")?.as_u64()?;
            if file_count == 0 {
                return None;
            }
            let occurrence_count = map.get("occurrence_count")?.as_str()?;
            removed = removed.checked_add(file_count - 1)?;
            folds.push((lesson_id, file_count, occurrence_count));
        }

        let mut output = String::new();
        writeln!(output, "inbox: {inbox}").ok()?;
        writeln!(output, "records: {records}  lessons: {lessons}").ok()?;
        writeln!(
            output,
            "lessons to fold: {}  files to remove: {removed}",
            folds.len()
        )
        .ok()?;
        writeln!(
            output,
            "lessons to mark stale (unseen 14+ days): {stale_count}"
        )
        .ok()?;
        if !unreadable.is_empty() {
            writeln!(output, "unreadable, left untouched: {}", unreadable.len()).ok()?;
            for name in unreadable.iter().take(5) {
                writeln!(output, "    {name}").ok()?;
            }
        }
        let mut displayed = folds;
        displayed.sort_by_key(|&(_, count, _)| Reverse(count));
        for (lesson_id, file_count, occurrence_count) in displayed.into_iter().take(5) {
            writeln!(
                output,
                "    {lesson_id}: {file_count} files -> 1, occurrences {occurrence_count}"
            )
            .ok()?;
        }
        if !apply {
            output.push_str("nothing written; pass --apply to fold\n");
        }
        Some(json!({"removed": removed, "output": output}))
    }

    fn write_receipt(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "batch" if obj.len() == 3 => {
                let chunk_len = obj.get("chunk_len")?.as_u64()?;
                let valid_pair = obj.get("receipt")?.as_object().and_then(|map| {
                    if map.len() != 2 {
                        return None;
                    }
                    let processed = map.get("processed")?.as_u64()?;
                    let changed = map.get("changed")?.as_u64()?;
                    (changed <= processed && processed <= chunk_len).then_some((processed, changed))
                });
                let Some((processed, changed)) = valid_pair else {
                    return Some(json!({"valid": false}));
                };
                Some(json!({
                    "valid": true,
                    "processed": processed,
                    "changed": changed,
                    "done": processed < chunk_len,
                }))
            }
            "single" if obj.len() == 3 => {
                let field = obj.get("field")?.as_str()?;
                if !matches!(field, "written" | "marked") {
                    return None;
                }
                let flag = obj.get("receipt")?.as_object().and_then(|map| {
                    (map.len() == 1)
                        .then(|| map.get(field).and_then(Value::as_bool))
                        .flatten()
                });
                let Some(flag) = flag else {
                    return Some(json!({"valid": false}));
                };
                Some(json!({"valid": true, "increment": u8::from(flag)}))
            }
            "summary" if obj.len() == 4 => {
                let written = obj.get("written")?.as_u64()?;
                let removed = obj.get("removed")?.as_u64()?;
                let marked = obj.get("marked")?.as_u64()?;
                Some(json!({
                    "folded_line": format!("folded {written} lessons; {removed} files removed"),
                    "stale_line": format!("marked {marked} lessons stale"),
                }))
            }
            _ => None,
        }
    }
}

fn is_safe_record_name(name: &str) -> bool {
    name.ends_with(".json")
        && !name.contains('/')
        && !name.contains('\0')
        && name != "."
        && name != ".."
        && Path::new(name).file_name().and_then(|n| n.to_str()) == Some(name)
}

fn is_inbox_path(inbox: &str) -> bool {
    if inbox.contains('\0') {
        return false;
    }
    let comps: Vec<Component<'_>> = Path::new(inbox).components().collect();
    if comps.len() < 3 || !matches!(comps.first(), Some(Component::RootDir)) {
        return false;
    }
    matches!(comps[comps.len() - 2], Component::Normal(s) if s.to_str() == Some("lessons"))
        && matches!(comps[comps.len() - 1], Component::Normal(s) if s.to_str() == Some("inbox"))
}

fn validate_folds_rows(value: &Value) -> Option<(u64, u64)> {
    let rows = value.as_array()?;
    let mut removed = 0u64;
    for row in rows {
        let pair = row.as_array()?;
        if pair.len() != 2 {
            return None;
        }
        pair[0].as_str()?;
        let names = pair[1].as_array()?;
        if names.is_empty() {
            return None;
        }
        if !names
            .iter()
            .all(|name| name.as_str().is_some_and(is_safe_record_name))
        {
            return None;
        }
        let extra: u64 = (names.len() - 1).try_into().ok()?;
        removed = removed.checked_add(extra)?;
    }
    let fold_count: u64 = rows.len().try_into().ok()?;
    Some((fold_count, removed))
}

#[cfg(test)]
#[path = "lesson_compaction_policy_tests.rs"]
mod tests;
