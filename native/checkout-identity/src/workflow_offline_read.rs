//! owner: bounded file-backed extraction for offline workflow search.
//! allowed imports: guarded document reader, offline Markdown extraction, serde_json and std.
//! forbidden imports: candidate selection, ranking, network, writes and authority.
//! callers/tests: workflow_search._offline_fields and workflow query text fixtures.
//! verification: contained paths, per-row decline, and retained Python decoding fallback.

use crate::doc_transcript::DocTranscript;
use serde_json::{json, Value};
use std::path::Path;

pub(super) fn batch(payload: &Value) -> Option<Value> {
    let root = Path::new(payload.get("root")?.as_str()?);
    let rows = payload.get("paths")?.as_array()?;
    if !root.is_absolute() || rows.is_empty() || rows.len() > 16 {
        return None;
    }
    let paths = rows.iter().map(Value::as_str).collect::<Option<Vec<_>>>()?;
    if paths.iter().any(|path| {
        !path.ends_with(".md")
            || path
                .split('/')
                .any(|component| matches!(component, "" | "." | ".."))
    }) {
        return None;
    }
    let Some(texts) = DocTranscript::read_documents(root, &paths) else {
        return Some(json!({"fields": vec![Value::Null; paths.len()]}));
    };
    let contents = paths
        .iter()
        .filter_map(|path| texts.get(*path))
        .collect::<Vec<_>>();
    let extracted = super::offline_fields::batch(&json!({"texts": contents}))?;
    let mut fields = extracted.get("fields")?.as_array()?.iter();
    let ordered = paths
        .iter()
        .map(|path| {
            if texts.get(*path).is_some() {
                fields.next().cloned().unwrap_or(Value::Null)
            } else {
                Value::Null
            }
        })
        .collect::<Vec<_>>();
    Some(json!({"fields": ordered}))
}
