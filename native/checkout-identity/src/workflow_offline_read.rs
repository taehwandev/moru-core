//! owner: bounded file-backed extraction and scoring for offline workflow search.
//! allowed imports: guarded document reader, offline Markdown extraction and scoring, serde_json and std.
//! forbidden imports: candidate selection, ranking, network, writes and authority.
//! callers/tests: workflow_search._offline_fields and workflow query text fixtures.
//! verification: contained paths, per-row decline, and retained Python decoding fallback.

use crate::{doc_transcript::DocTranscript, workflow_offline_score::OfflineScore};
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
    match payload.get("scoring") {
        Some(scoring) => score_files(scoring, ordered),
        None => Some(json!({"fields": ordered})),
    }
}

fn score_files(scoring: &Value, mut rows: Vec<Value>) -> Option<Value> {
    let scorer = OfflineScore::prepare(scoring)?;
    let metadata = scoring.get("metadata")?.as_array()?;
    if metadata.len() != rows.len() {
        return None;
    }
    for (row, meta) in rows.iter_mut().zip(metadata) {
        let [description, boost] = meta.as_array()?.as_slice() else {
            return None;
        };
        let (description, boost) = (description.as_str()?, boost.as_i64()?);
        if row.is_null() {
            continue;
        }
        let [title, headings, body] = row.as_array()?.as_slice() else {
            return None;
        };
        // Retain the original fields for Python when Unicode or arithmetic declines.
        let fields = [
            json!({"raw": description}),
            json!({"raw": title}),
            json!({"raw": headings}),
            json!({"raw": body}),
        ];
        if let Some(score) = scorer.score(boost, &fields) {
            *row = json!([title, score]);
        }
    }
    Some(json!({"scored": rows}))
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
        score_files(&query, rows.clone()),
        Some(json!({"scored": [["One", 12], null, ["Σ", "", "private"], ["ONE", "", ""]]}))
    );
    assert!(score_files(&query, vec![]).is_none());
    query["metadata"][1][1] = json!(false);
    assert!(score_files(&query, rows).is_none());
}
