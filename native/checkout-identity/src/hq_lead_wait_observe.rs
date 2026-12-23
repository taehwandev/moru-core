//! owner: bounded HQ lead wait observations; allowed imports: bounded file reader, Python text, JSON, std;
//! forbidden imports: clocks, polling decisions, state writes and terminal actions;
//! callers/tests: agent_lead_handoff, test_agent_sub_run; verification: wait observation fixtures.
use crate::{
    python_input_file::{FileRead, PythonInputFile},
    python_text::PythonText,
};
use serde_json::{json, Map, Value};
use std::{fs, io::ErrorKind, path::Path};

const MAX_PERMISSION_BYTES: u64 = 256 * 1024;
const SUMMARY_CHARS: usize = 400;

fn permission(path: &Path) -> Option<Map<String, Value>> {
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_file() && meta.len() <= MAX_PERMISSION_BYTES => {}
        Ok(meta) if meta.is_symlink() || meta.is_dir() || meta.len() > MAX_PERMISSION_BYTES => {
            return Some(Map::new());
        }
        Err(error) if error.kind() == ErrorKind::NotFound => return Some(Map::new()),
        _ => return None,
    }
    let FileRead::Bytes(bytes) =
        PythonInputFile::read(path.as_os_str(), MAX_PERMISSION_BYTES, false)?
    else {
        return None;
    };
    match serde_json::from_slice::<Value>(&bytes).ok()? {
        Value::Object(fields) if fields.values().all(lossless) => Some(fields),
        Value::Object(_) => None,
        _ => Some(Map::new()),
    }
}

fn lossless(value: &Value) -> bool {
    match value {
        Value::Number(number) => !number.is_f64(),
        Value::Array(items) => items.iter().all(lossless),
        Value::Object(fields) => fields.values().all(lossless),
        _ => true,
    }
}

fn clip(text: &str) -> String {
    let compact = text
        .split(PythonText::whitespace)
        .filter(|word| !word.is_empty())
        .collect::<Vec<_>>()
        .join(" ");
    if compact.chars().count() <= SUMMARY_CHARS {
        return compact;
    }
    let mut clipped: String = compact.chars().take(SUMMARY_CHARS - 1).collect();
    clipped.push('…');
    clipped
}

fn read_tail(project: &Path, tail: &str) -> Option<Map<String, Value>> {
    let mut bytes = tail.bytes();
    let first = bytes.next()?;
    if !project.is_absolute()
        || tail.len() > 128
        || !(first.is_ascii_alphanumeric() || first == b'_')
        || !bytes.all(|byte| byte.is_ascii_alphanumeric() || b"_.:-".contains(&byte))
    {
        return None;
    }
    let path = project
        .join(".moru/hq/runs")
        .join(tail)
        .join("permission.json");
    permission(&path)
}

pub(super) fn observe(payload: &Value) -> Option<Value> {
    let project = Path::new(payload.get("project")?.as_str()?);
    let Some(batch) = payload.get("rows") else {
        return Some(json!({
            "permission": read_tail(project, payload.get("tail")?.as_str()?)?,
            "summary": clip(payload.get("summary")?.as_str()?),
        }));
    };
    let rows = batch.as_array()?;
    let poll = payload.get("poll")?.as_str()?;
    let metrics = payload.get("metrics")?.as_bool()?;
    if !(1..=32).contains(&rows.len())
        || poll.len() != 32
        || !poll.bytes().all(|byte| byte.is_ascii_hexdigit())
    {
        return None;
    }
    let mut seen = std::collections::HashSet::new();
    let mut output = Vec::with_capacity(rows.len());
    let mut remaining = 1024 * 1024usize - 256;
    for row in rows {
        let tail = row.get("tail")?.as_str()?;
        if !seen.insert(tail) {
            return None;
        }
        let permission = read_tail(project, tail)?;
        let mut item = json!({"tail": tail, "summary": clip(row.get("summary")?.as_str()?)});
        if metrics {
            item["permission"] = Value::Object(permission);
            remaining = remaining.checked_sub(serde_json::to_vec(&item).ok()?.len() + 1)?;
        } else {
            // Ordinary polling needs no permission inputs or private commands.
            item["waiting"] =
                Value::Bool(permission.get("state").and_then(Value::as_str) == Some("waiting"));
        }
        output.push(item);
    }
    Some(json!({"poll": poll, "rows": output}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bounded_batch_keeps_order_and_refreshes_without_exposing_inputs() {
        let root = std::env::temp_dir().join(format!("lead-wait-batch-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let run = root.join(".moru/hq/runs/a");
        fs::create_dir_all(&run).unwrap();
        let path = run.join("permission.json");
        let permission = json!({"state":"waiting","input":"private"});
        fs::write(&path, permission.to_string()).unwrap();
        let mut request = json!({
            "project": root, "poll": "a".repeat(32), "metrics": false,
            "rows": [{"tail":"b", "summary":" b\n c "}, {"tail":"a", "summary":"한".repeat(401)}],
        });
        let result = observe(&request).unwrap();
        assert_eq!(result["poll"], request["poll"]);
        assert_eq!(
            result["rows"][0],
            json!({"tail":"b","summary":"b c","waiting":false})
        );
        assert_eq!(result["rows"][1]["waiting"], true);
        assert_eq!(result["rows"][1]["summary"], "한".repeat(399) + "…");
        assert!(!result.to_string().contains("private"));
        request["metrics"] = json!(true);
        assert_eq!(
            observe(&request).unwrap()["rows"][1]["permission"],
            permission
        );
        fs::remove_file(path).unwrap();
        assert_eq!(
            observe(&request).unwrap()["rows"][1]["permission"],
            json!({})
        );
        request["rows"][0]["tail"] = json!("a");
        assert!(observe(&request).is_none());
        request["rows"][0]["tail"] = json!("../b");
        assert!(observe(&request).is_none());
        for count in [0, 1, 32, 33] {
            request["rows"] = Value::Array(
                (0..count)
                    .map(|i| json!({"tail":i.to_string(),"summary":""}))
                    .collect(),
            );
            assert_eq!(observe(&request).is_some(), matches!(count, 1 | 32));
        }
        fs::remove_dir_all(root).unwrap();
    }
}
