//! owner: Context bundle local reads; allowed imports: JSON, bounded file and text readers;
//! forbidden imports: workflow mutations, worker dispatch, network;
//! callers/tests: private memory probe and test_agent_context_bundle;
//! verification: real-file context-bundle tests and Python compatibility fallback.
use crate::{
    memory_json::MemoryJson,
    python_input_file::{FileRead, PythonInputFile},
    python_text::PythonText,
};
use serde_json::{json, Value};
use std::path::Path;

pub(super) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
    let path = Path::new(payload.get("path")?.as_str()?);
    let document = match PythonInputFile::read(path.as_os_str(), 1024 * 1024, false)? {
        FileRead::Bytes(bytes) => {
            // Python propagates decoding errors, but treats invalid JSON as absent.
            std::str::from_utf8(&bytes).ok()?;
            MemoryJson::decode(&bytes)?.unwrap_or(Value::Null)
        }
        FileRead::Error(_) => Value::Null,
        FileRead::TooLarge => return None,
    };
    match operation {
        "bundle-worker" => Some(json!({"worker":worker(&document, payload["id"].as_str()?)?})),
        "bundle-memory" => Some(json!({"items":memory(
            &document, payload["terms"].as_array()?, payload["today"].as_str()?
        )?})),
        _ => None,
    }
}

fn worker(document: &Value, id: &str) -> Option<Value> {
    let Some(row) = document["workers"]
        .as_array()
        .and_then(|workers| workers.iter().find(|row| row["id"].as_str() == Some(id)))
    else {
        return Some(Value::Null);
    };
    let sequence = |field: &str| match &row[field] {
        Value::Null => Some(json!([])),
        values @ Value::Array(_) => Some(values.clone()),
        _ => None, // Retain Python list() semantics for other iterables.
    };
    Some(json!({
        "id": row["id"], "role": row["role"],
        "owned_scope": sequence("owned_scope")?, "forbidden_scope": sequence("forbidden_scope")?,
        "isolation": row["isolation"], "contract": row["contract"],
        "acceptance": sequence("acceptance")?, "verification": sequence("verification")?
    }))
}

fn memory(document: &Value, terms: &[Value], today: &str) -> Option<Vec<Value>> {
    let mut lowered = Vec::with_capacity(terms.len());
    for term in terms {
        let term = term.as_str()?;
        if !term.trim_matches(PythonText::whitespace).is_empty() {
            lowered.push(PythonText::lowercase(term));
        }
    }
    let terms = lowered;
    let rows = document
        .as_array()
        .or_else(|| document["records"].as_array());
    const LIMIT: usize = 3;
    let mut ranked: Vec<(usize, &Value, &str)> = Vec::with_capacity(LIMIT);
    for row in rows.into_iter().flatten() {
        if !row.is_object() || row["status"] == "archived" {
            continue;
        }
        if let Some(review) = row["review_on"].as_str() {
            let prefix = review.chars().take(10).collect::<String>();
            if prefix.chars().count() == 10 && prefix.as_str() < today {
                continue;
            }
        }
        let body = body(row)?.trim_matches(PythonText::whitespace);
        if body.is_empty() {
            continue;
        }
        let score = if terms.is_empty() {
            1
        } else {
            // Python interpolates an explicit None but defaults missing keys to "".
            let search_field = |field: &str| match row.get(field) {
                None => Some(""),
                Some(Value::Null) => Some("None"),
                Some(Value::Bool(true)) => Some("True"),
                Some(Value::Bool(false)) => Some("False"),
                Some(value) => value.as_str(),
            };
            let applies = search_field("applies_when")?;
            let source = search_field("source_path")?;
            let haystack = PythonText::lowercase(&format!("{body} {applies} {source}"));
            terms
                .iter()
                .filter(|term| haystack.contains(term.as_str()))
                .count()
        };
        if score > 0 {
            // Insert after equal scores to preserve Python's stable ordering.
            let index = ranked.partition_point(|entry| entry.0 >= score);
            if index < LIMIT {
                if ranked.len() == LIMIT {
                    ranked.pop();
                }
                ranked.insert(index, (score, row, body));
            }
        }
    }
    let mut items = Vec::new();
    let mut remaining = 1200;
    for (_, row, body) in ranked {
        let count = body.chars().count();
        let summary = if count <= remaining {
            remaining -= count;
            body.to_owned()
        } else if remaining >= 40 {
            let shortened: String = body.chars().take(remaining - 3).collect();
            remaining = 0;
            shortened + "..."
        } else {
            break;
        };
        items.push(json!({
            "id":row["id"], "review_on":row["review_on"], "source_path":row["source_path"],
            "summary":summary
        }));
    }
    Some(items)
}

fn body(row: &Value) -> Option<&str> {
    for field in ["summary", "lesson", "content"] {
        match &row[field] {
            Value::Null => {}
            Value::String(text) if text.is_empty() => {}
            Value::String(text) => return Some(text),
            _ => return None, // Python truthiness and string conversion remain on fallback.
        }
    }
    Some("")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn worker_slice_uses_first_match_and_keeps_cli_field_order() {
        let plan = json!({"workers":[
            {"id":"build","owned_scope":["src/"],"role":"builder"},
            {"id":"build","owned_scope":["other/"]}
        ]});
        let slice = worker(&plan, "build").unwrap();
        assert_eq!(slice["owned_scope"], json!(["src/"]));
        assert_eq!(slice["forbidden_scope"], json!([]));
        assert_eq!(
            slice
                .as_object()
                .unwrap()
                .keys()
                .map(String::as_str)
                .collect::<Vec<_>>(),
            [
                "id",
                "role",
                "owned_scope",
                "forbidden_scope",
                "isolation",
                "contract",
                "acceptance",
                "verification"
            ]
        );
        assert!(worker(
            &json!({"workers":[{"id":"build","owned_scope":"src/"}]}),
            "build"
        )
        .is_none());
    }

    #[test]
    fn search_distinguishes_null_bool_and_missing_metadata() {
        let rows = json!([
            {"id":"missing", "summary":"기록"},
            {"id":"applies", "summary":"기록", "applies_when":null},
            {"id":"source", "summary":"기록", "source_path":null},
            {"id":"flag", "summary":"기록", "applies_when":false}
        ]);
        let items = memory(&rows, &[json!("NONE")], "2026-12-23").unwrap();
        assert_eq!(items.len(), 2);
        assert_eq!(items[0]["id"], "applies");
        assert_eq!(items[1]["id"], "source");
        assert!(items[1]["source_path"].is_null());
        assert_eq!(
            memory(&rows, &[json!("false")], "2026-12-23").unwrap()[0]["id"],
            "flag"
        );
        let complex = json!([{"summary":"기록", "source_path":["x"]}]);
        assert!(memory(&complex, &[json!("기록")], "2026-12-23").is_none());
    }

    #[test]
    fn late_matches_displace_only_lower_scores_and_keep_earlier_ties() {
        let mut rows: Vec<Value> = (0..256)
            .map(|id| json!({"id":id, "summary":"alpha"}))
            .collect();
        for (id, summary) in ["alpha beta", "alpha beta", "alpha beta gamma", "alpha beta"]
            .iter()
            .enumerate()
        {
            rows.push(json!({"id":256+id, "summary":summary}));
        }
        let doc = Value::Array(rows);
        let terms = [json!("alpha"), json!("beta"), json!("gamma")];
        for (query, expected) in [
            (&terms[..], json!([258, 256, 257])),
            (&terms[..0], json!([0, 1, 2])),
        ] {
            let selected = memory(&doc, query, "2026-12-23").unwrap();
            let ids: Vec<Value> = selected.iter().map(|item| item["id"].clone()).collect();
            assert_eq!(Value::Array(ids), expected);
        }
    }

    #[test]
    fn unicode_scope_terms_preserve_punctuation_and_stable_ties() {
        let records = json!([
            {"id":"first","summary":"인증","applies_when":"i\u{307}","source_path":"src/한글.ts"},
            {"id":"second","summary":"Σ ΟΣ","source_path":"SRC/한글.ts"},
            {"id":"archived","status":"archived","summary":"ΟΣ İ src/한글.ts"},
            {"id":"old","review_on":"2025-11-15","summary":"ΟΣ İ src/한글.ts"},
            {"id":"third","summary":"ος"},
            {"id":"wrong","summary":"src 한글 ts"}
        ]);
        let selected = memory(
            &records,
            &[json!("src/한글.ts"), json!("İ"), json!("ΟΣ"), json!("  ")],
            "2026-12-23",
        )
        .unwrap();
        let ids: Vec<_> = selected
            .iter()
            .map(|row| row["id"].as_str().unwrap())
            .collect();
        assert_eq!(ids, ["first", "second", "third"]);
    }

    #[test]
    fn memory_ranking_filters_stale_entries_and_truncates_stable_ties() {
        let records = json!({"records":[
            {"id":"archive","status":"archived","summary":"AUTH CACHE"},
            {"id":"old","review_on":"2026-01-01T00:00:00","summary":"AUTH CACHE"},
            {"id":"cache","summary":"cache"},
            {"id":"first","summary":"auth cache ".to_owned()+&"x".repeat(670)},
            {"id":"second","lesson":"auth cache ".to_owned()+&"x".repeat(670)}
        ]});
        let items = memory(&records, &[json!("Auth"), json!("cache")], "2026-12-03").unwrap();
        assert_eq!(
            items
                .iter()
                .map(|item| item["id"].as_str().unwrap())
                .collect::<Vec<_>>(),
            ["first", "second"]
        );
        assert_eq!(
            items
                .iter()
                .map(|item| item["summary"].as_str().unwrap().chars().count())
                .sum::<usize>(),
            1200
        );
        assert!(items[1]["summary"].as_str().unwrap().ends_with("..."));
    }
}
