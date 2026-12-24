//! owner: Context bundle local reads; allowed imports: JSON, bounded file and text readers;
//! forbidden imports: workflow mutations, worker dispatch, network;
//! callers/tests: private memory probe and test_agent_context_bundle;
//! verification: real-file context-bundle tests and Python compatibility fallback.
use crate::{
    python_input_file::{FileRead, PythonInputFile},
    python_json::{ParseOutcome, PythonJson, Value as PyValue},
    python_text::PythonText,
};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::Path;

pub(super) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
    let path = Path::new(payload.get("path")?.as_str()?);
    let document = match PythonInputFile::read(path.as_os_str(), 1024 * 1024, false)? {
        FileRead::Bytes(bytes) => {
            // Python propagates decoding errors, but treats invalid JSON as absent.
            match PythonJson::parse_outcome(std::str::from_utf8(&bytes).ok()?) {
                ParseOutcome::Value(document) => document,
                ParseOutcome::Invalid => PyValue::Null,
                ParseOutcome::Unsupported => return None,
            }
        }
        FileRead::Error(_) => PyValue::Null,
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

fn worker(document: &PyValue, id: &str) -> Option<Value> {
    let Some(row) = document["workers"]
        .as_array()
        .and_then(|workers| workers.iter().find(|row| row["id"].as_str() == Some(id)))
    else {
        return Some(Value::Null);
    };
    // Only project fields from the requested worker. An unrelated worker's
    // number may be valid in Python while unrepresentable by the wire format.
    // Python list(value or []) iterates Unicode scalars or ordered object keys.
    // Bound the new expansion across all four fields before allocating rows.
    let mut remaining = 4096usize;
    let mut sequence = |field: &str| match &row[field] {
        value if !PythonJson::truthy(value) => Some(json!([])),
        values @ PyValue::Array(_) => PythonJson::into_wire(values.clone()),
        PyValue::String(text) => {
            let count = text.chars().take(remaining + 1).count();
            remaining = remaining.checked_sub(count)?;
            Some(Value::Array(
                text.chars().map(|c| Value::String(c.to_string())).collect(),
            ))
        }
        PyValue::Object(object) => {
            remaining = remaining.checked_sub(object.len())?;
            Some(Value::Array(
                object
                    .iter()
                    .map(|(key, _)| Value::String(key.clone()))
                    .collect(),
            ))
        }
        _ => None, // Python raises for truthy numbers and true.
    };
    Some(json!({
        "id": id, "role": PythonJson::into_wire(row["role"].clone())?,
        "owned_scope": sequence("owned_scope")?, "forbidden_scope": sequence("forbidden_scope")?,
        "isolation": PythonJson::into_wire(row["isolation"].clone())?,
        "contract": PythonJson::into_wire(row["contract"].clone())?,
        "acceptance": sequence("acceptance")?, "verification": sequence("verification")?
    }))
}

fn memory(document: &PyValue, terms: &[Value], today: &str) -> Option<Vec<Value>> {
    let rows = document
        .as_array()
        .or_else(|| document["records"].as_array());
    select_items(rows.into_iter().flatten(), terms, today)
}

fn select_items<'a>(
    rows: impl Iterator<Item = &'a PyValue>,
    terms: &[Value],
    today: &str,
) -> Option<Vec<Value>> {
    // Python counts every query occurrence, even when two terms lowercase alike.
    let mut weights = HashMap::<String, usize>::new();
    for term in terms {
        let term = term.as_str()?;
        if !term.trim_matches(PythonText::whitespace).is_empty() {
            *weights.entry(PythonText::lowercase(term)).or_default() += 1;
        }
    }
    let max_score = weights.values().sum::<usize>().max(1);
    const LIMIT: usize = 3;
    const MAX_CHARS: usize = 1200;
    let mut perfect_chars = 0;
    let mut ranked: Vec<(usize, &PyValue, String)> = Vec::with_capacity(LIMIT);
    for row in rows {
        if !row.is_object() || row["status"].as_str() == Some("archived") {
            continue;
        }
        if let Some(review) = row["review_on"].as_str() {
            let prefix = review.chars().take(10).collect::<String>();
            if prefix.chars().count() == 10 && prefix.as_str() < today {
                continue;
            }
        }
        let text = body(row);
        let body = text.trim_matches(PythonText::whitespace);
        if body.is_empty() {
            continue;
        }
        let score = if weights.is_empty() {
            1
        } else {
            // Python interpolates an explicit None but defaults missing keys to "".
            let search_field =
                |field: &str| row.get(field).map(PythonJson::string).unwrap_or_default();
            let applies = search_field("applies_when");
            let source = search_field("source_path");
            let haystack = PythonText::lowercase(&format!("{body} {applies} {source}"));
            weights
                .iter()
                .filter(|(term, _)| haystack.contains(term.as_str()))
                .map(|(_, weight)| weight)
                .sum::<usize>()
        };
        if score > 0 {
            // Insert after equal scores to preserve Python's stable ordering.
            let index = ranked.partition_point(|entry| entry.0 >= score);
            if index < LIMIT {
                if ranked.len() == LIMIT {
                    ranked.pop();
                }
                // Score the entire body first. One extra character distinguishes
                // a summary that fits exactly from one requiring an ellipsis.
                let prefix = if body.len() > MAX_CHARS + 1 {
                    body.char_indices()
                        .nth(MAX_CHARS + 1)
                        .map_or(body, |(end, _)| &body[..end])
                } else {
                    body
                };
                ranked.insert(index, (score, row, prefix.to_owned()));
                // Earlier perfect scores cannot be displaced. Until their
                // budget is full, even a one-character item might still fit.
                if score == max_score {
                    perfect_chars += prefix.chars().count();
                }
                if perfect_chars >= MAX_CHARS
                    || (ranked.len() == LIMIT && ranked[LIMIT - 1].0 == max_score)
                {
                    break;
                }
            }
        }
    }
    let mut items = Vec::new();
    let mut remaining = MAX_CHARS;
    for (_, row, body) in ranked {
        let count = body.chars().count();
        let summary = if count <= remaining {
            remaining -= count;
            body
        } else if remaining >= 40 {
            let shortened: String = body.chars().take(remaining - 3).collect();
            remaining = 0;
            shortened + "..."
        } else {
            break;
        };
        items.push(json!({
            "id": PythonJson::into_wire(row["id"].clone())?,
            "review_on": PythonJson::into_wire(row["review_on"].clone())?,
            "source_path": PythonJson::into_wire(row["source_path"].clone())?,
            "summary":summary
        }));
    }
    Some(items)
}

fn body(row: &PyValue) -> std::borrow::Cow<'_, str> {
    use std::borrow::Cow;
    for field in ["summary", "lesson", "content"] {
        let value = &row[field];
        if PythonJson::truthy(value) {
            return match value {
                PyValue::String(text) => Cow::Borrowed(text),
                _ => Cow::Owned(PythonJson::string(value)),
            };
        }
    }
    Cow::Borrowed("")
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
        let slice = worker(&PyValue::from(plan), "build").unwrap();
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
    }

    #[test]
    fn worker_sequences_keep_scalars_and_first_key_positions_without_reading_values() {
        let plan = PythonJson::parse(
            r#"{"workers":[{"id":"me","owned_scope":"한 🙂글끝",
                "forbidden_scope":{"z":true,"a":1234567890123456789012345,"z":null},
                "acceptance":0,"verification":null}]}"#,
        )
        .unwrap();
        let slice = worker(&plan, "me").unwrap();
        assert_eq!(slice["owned_scope"], json!(["한", " ", "🙂", "글", "끝"]));
        assert_eq!(slice["forbidden_scope"], json!(["z", "a"]));
        assert_eq!(slice["acceptance"], json!([]));
        assert_eq!(slice["verification"], json!([]));
    }

    #[test]
    fn new_sequence_expansions_share_one_limit_and_decline_non_iterables() {
        let select = |acceptance: Value| {
            let plan = json!({"workers":[{"id":"me", "owned_scope":"한".repeat(4095),
                "forbidden_scope":{"one":null}, "acceptance":acceptance}]});
            worker(&PyValue::from(plan), "me")
        };
        assert_eq!(select(json!(["ok"])).unwrap()["acceptance"], json!(["ok"]));
        for value in [json!(""), json!({}), json!(false)] {
            assert_eq!(select(value).unwrap()["acceptance"], json!([]));
        }
        for value in [json!("a"), json!({"x":0}), json!(true), json!(1)] {
            assert!(select(value).is_none());
        }
    }

    #[test]
    fn search_distinguishes_null_bool_and_missing_metadata() {
        let rows = PyValue::from(json!([
            {"id":"missing", "summary":"기록"},
            {"id":"applies", "summary":"기록", "applies_when":null},
            {"id":"source", "summary":"기록", "source_path":null},
            {"id":"flag", "summary":"기록", "applies_when":false}
        ]));
        let items = memory(&rows, &[json!("NONE")], "2026-12-23").unwrap();
        assert_eq!(items.len(), 2);
        assert_eq!(items[0]["id"], "applies");
        assert_eq!(items[1]["id"], "source");
        assert!(items[1]["source_path"].is_null());
        assert_eq!(
            memory(&rows, &[json!("false")], "2026-12-23").unwrap()[0]["id"],
            "flag"
        );
        let complex = PyValue::from(json!([{"summary":"기록","source_path":["x"]}]));
        let rows = memory(&complex, &[json!("['x']")], "2026-12-23").unwrap();
        assert_eq!(rows[0]["source_path"], json!(["x"]));
    }

    #[test]
    fn projects_only_chosen_values_and_uses_python_interpolation() {
        let doc = PythonJson::parse(
            r#"[
            {"summary":"skip","id":1234567890123456789012345},
            {"summary":false,"lesson":["한글",null],"applies_when":{"ready":true}},
            {"summary":"   ","lesson":"never"}
        ]"#,
        )
        .unwrap();
        let rows = memory(&doc, &[json!("'ready': True")], "2026-12-24").unwrap();
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0]["summary"], "['한글', None]");
        assert!(memory(&doc, &[json!("never")], "2026-12-24")
            .unwrap()
            .is_empty());
        assert!(memory(&doc, &[json!("skip")], "2026-12-24").is_none());
        let plan = PythonJson::parse(
            r#"{"workers":[
            {"id":"other","contract":1234567890123456789012345},
            {"id":"me","owned_scope":["src"],"acceptance":false}
        ]}"#,
        )
        .unwrap();
        assert_eq!(worker(&plan, "me").unwrap()["acceptance"], json!([]));
        assert!(worker(&plan, "other").is_none());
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
        let doc = PyValue::from(Value::Array(rows));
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
    fn repeated_terms_keep_weight_and_stop_at_three_short_perfect_scores() {
        let doc = PyValue::from(json!([
            {"id":"expired","review_on":"2026-12-23","summary":"src 한글"},
            {"id":"archived","status":"archived","summary":"src 한글"},
            {"id":"empty","summary":"  "},
            {"id":"single","summary":"한글"},
            {"id":"a","summary":"src"},
            {"id":"b","summary":"src"},
            {"id":"c","summary":"src"},
            {"id":"first","summary":"한글","source_path":"SRC"},
            {"id":"second","summary":"src 한글","review_on":"2026-12-24"},
            {"id":"third","summary":"src","applies_when":"한글"},
            {"id":"later","summary":"src 한글"}
        ]));
        let terms = [json!("한글"), json!("src"), json!("SRC"), json!("  ")];
        let rows = doc.as_array().unwrap();
        let today = "2026-12-24";
        let ids = |items: Vec<Value>| {
            Value::Array(items.into_iter().map(|item| item["id"].clone()).collect())
        };
        let partial = select_items(rows.iter().take(7), &terms, today).unwrap();
        assert_eq!(ids(partial), json!(["a", "b", "c"]));
        let mut pending = rows.iter();
        let matches = select_items(pending.by_ref(), &terms, today).unwrap();
        assert_eq!(ids(matches), json!(["first", "second", "third"]));
        assert_eq!(pending.next().unwrap()["id"].as_str(), Some("later"));
        for query in [&terms[..0], &terms[3..]] {
            let mut pending = rows.iter();
            let first = select_items(pending.by_ref(), query, today).unwrap();
            assert_eq!(ids(first), json!(["single", "a", "b"]));
            assert_eq!(pending.next().unwrap()["id"].as_str(), Some("c"));
        }
        assert!(memory(&doc, &[json!("src"), Value::Null], today).is_none());
    }

    #[test]
    fn perfect_prefix_stops_at_the_character_budget_but_keeps_short_items() {
        for (first, second, expected) in [
            (1201, 1, vec!["한".repeat(1197) + "..."]),
            (1200, 1, vec!["한".repeat(1200)]),
            (1199, 1, vec!["한".repeat(1199), "🧪".to_owned()]),
            (1161, 39, vec!["한".repeat(1161), "🧪".repeat(39)]),
            (1161, 40, vec!["한".repeat(1161)]),
            (1160, 41, vec!["한".repeat(1160), "🧪".repeat(37) + "..."]),
        ] {
            let doc = PyValue::from(json!([
                {"id":"first","summary":"한".repeat(first)},
                {"id":"second","summary":"🧪".repeat(second)},
                {"id":"third","summary":"x"}
            ]));
            let blank = [json!("  ")];
            for terms in [&blank[..0], &blank[..]] {
                let mut rows = doc.as_array().unwrap().iter();
                let selected = select_items(rows.by_ref(), terms, "2026-12-24").unwrap();
                let summaries: Vec<_> = selected
                    .iter()
                    .map(|row| row["summary"].as_str().unwrap())
                    .collect();
                assert_eq!(summaries, expected);
                let next = if first >= 1200 { "second" } else { "third" };
                assert_eq!(rows.next().unwrap()["id"].as_str(), Some(next));
            }
        }
    }

    #[test]
    fn long_partial_matches_do_not_hide_tail_terms_or_later_perfect_scores() {
        let doc = PyValue::from(json!([
            {"id":"partial","summary":"x".repeat(4000),"source_path":"src"},
            {"id":"short","summary":"🧪","source_path":"SRC","applies_when":"alpha"},
            {"id":"long","lesson":format!("  {} src ALPHA ", "한".repeat(4000))},
            {"id":"tie","summary":"alpha src"}
        ]));
        let terms = [json!("src"), json!("SRC"), json!("alpha")];
        let mut rows = doc.as_array().unwrap().iter();
        let selected = select_items(rows.by_ref(), &terms, "2026-12-24").unwrap();
        assert_eq!(selected.len(), 2);
        assert_eq!(selected[0]["id"], "short");
        assert_eq!(selected[1]["id"], "long");
        assert_eq!(selected[1]["summary"], "한".repeat(1196) + "...");
        assert_eq!(rows.next().unwrap()["id"].as_str(), Some("tie"));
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
            &PyValue::from(records),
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
        let items = memory(
            &PyValue::from(records),
            &[json!("Auth"), json!("cache")],
            "2026-12-03",
        )
        .unwrap();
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
