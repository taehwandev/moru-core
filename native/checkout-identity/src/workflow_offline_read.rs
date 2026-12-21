//! owner: bounded file-backed extraction and scoring for offline workflow search.
//! allowed imports: guarded document reader, offline Markdown extraction and scoring, serde_json and std.
//! forbidden imports: candidate selection, ranking, network, writes and authority.
//! callers/tests: workflow_search._offline_fields and workflow query text fixtures.
//! verification: contained paths, per-row decline, and retained Python decoding fallback.

use crate::{doc_transcript::DocTranscript, workflow_offline_score::OfflineScore};
use serde_json::{json, Value};
use std::path::Path;

// Plan against the guarded reader's existing limit. It rechecks the actual bytes.
const READ_BUDGET: u64 = 128 * 1024;

fn read_prefix<'a>(root: &Path, paths: &[&'a str]) -> Option<(usize, Vec<&'a str>)> {
    let root = root.canonicalize().ok()?;
    let mut remaining = READ_BUDGET;
    let mut admitted = Vec::new();
    for (index, &name) in paths.iter().enumerate() {
        let path = root.join(name);
        let Ok(stat) = path.symlink_metadata() else {
            continue;
        };
        // Isolate unusable files as null rows. Never defer a file that cannot
        // fit even on its own, or the caller could retry it indefinitely.
        if !stat.is_file()
            || stat.len() > READ_BUDGET
            || !path.canonicalize().is_ok_and(|p| p.starts_with(&root))
        {
            continue;
        }
        let Some(next) = remaining.checked_sub(stat.len()) else {
            return Some((index, admitted));
        };
        remaining = next;
        admitted.push(name);
    }
    Some((paths.len(), admitted))
}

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
    let (count, admitted) = match payload.get("allow_prefix") {
        Some(Value::Bool(true)) if payload.get("scoring").is_some() => read_prefix(root, &paths)?,
        None => (paths.len(), paths.clone()),
        _ => return None,
    };
    let ordered = extract_files(root, &paths[..count], &admitted)?;
    match payload.get("scoring") {
        Some(scoring) => OfflineScore::score_rows(scoring, ordered, paths.len()),
        None => Some(json!({"fields": ordered})),
    }
}

fn extract_files(root: &Path, paths: &[&str], admitted: &[&str]) -> Option<Vec<Value>> {
    let Some(texts) = DocTranscript::read_documents(root, admitted) else {
        return Some(vec![Value::Null; paths.len()]);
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
    Some(ordered)
}

#[test]
fn compact_scores_preserve_positions_and_defer_unsupported_rows() {
    let mut query = json!({
        "raw": [["one"], 2], "expanded": [["private"], 1],
        "metadata": [["One", -3], ["", 0], ["", 0], ["", i64::MAX]]
    });
    let rows = vec![
        json!(["One", "", "private"]),
        Value::Null,
        json!(["Σ", "", "private"]),
        json!(["ONE", "", ""]),
    ];
    assert_eq!(
        OfflineScore::score_rows(&query, rows.clone(), 4),
        Some(json!({"scored": [["One", 12], null, ["Σ", "", "private"], ["ONE", "", ""]]}))
    );
    assert!(OfflineScore::score_rows(&query, vec![], 4).is_none());
    assert!(OfflineScore::score_rows(&query, rows.clone(), 5).is_none());
    query["metadata"][1][1] = json!(false);
    assert!(OfflineScore::score_rows(&query, rows, 4).is_none());
}
