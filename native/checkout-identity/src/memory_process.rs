//! owner: MemoryProcess; allowed imports: std/JSON/source guard/read-only memory owners;
//! forbidden imports: direct store IO, writes, providers; callers/tests: private
//! native protocol; verification: source/transport/schema/empty-PATH checks.
use crate::{
    memory_analysis::MemoryAnalysis, memory_consolidation::MemoryConsolidation,
    memory_context::MemoryContext, memory_files::MemoryFiles, memory_history::MemoryHistory,
    memory_json::MemoryJson, memory_recall::MemoryRecall, memory_record::MemoryRecord,
    memory_review::MemoryReview, memory_source::MemorySource, memory_status::MemoryStatus,
    memory_upkeep::MemoryUpkeep, pretool_guard::CallbackGuard,
};
use serde_json::{json, Value};
use std::{
    ffi::OsString,
    io::{Read, Write},
};
#[path = "context_bundle_cli.rs"]
pub(crate) mod context_bundle_cli;
#[path = "context_bundle_compile.rs"]
mod context_bundle_compile;
#[path = "context_bundle_reads.rs"]
mod context_bundle_reads;
#[path = "memory_experience.rs"]
mod experience;
#[path = "memory_experience_cli.rs"]
pub(crate) mod experience_cli;
#[path = "memory_experience_fixture.rs"]
mod experience_fixture;
#[path = "memory_experience_records.rs"]
mod experience_records;
#[cfg(test)]
#[path = "memory_experience_tests.rs"]
mod experience_tests;
#[path = "memory_local_date.rs"]
mod memory_local_date;

#[path = "shared_bucket_recall.rs"]
mod shared_bucket_recall;
#[path = "memory_store_profiles.rs"]
mod store_profiles;

enum ReplyText {
    Record,
    Previous,
    Query(Vec<Option<usize>>),
}

pub(crate) struct MemoryProcess;
impl MemoryProcess {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        if args.len() != 2 {
            return 125;
        }
        let Some(root) = CallbackGuard::root(launcher, "memory-probe") else {
            return 125;
        };
        let Some(operation) = args[1].to_str() else {
            return 125;
        };
        let mut bytes = Vec::new();
        if std::io::stdin()
            .take(1024 * 1024 + 1)
            .read_to_end(&mut bytes)
            .is_err()
            || bytes.len() > 1024 * 1024
        {
            return 125;
        }
        let Some(result) = serde_json::from_slice::<Value>(&bytes)
            .ok()
            .and_then(|payload| {
                if operation == "capture-inputs" {
                    MemoryRecord::capture_inputs(&payload)
                } else if operation == "bundle-compile" {
                    context_bundle_compile::compile(&payload)
                } else if matches!(operation, "bundle-worker" | "bundle-memory") {
                    context_bundle_reads::evaluate(operation, &payload)
                } else if operation == "shared-bucket-recall" {
                    shared_bucket_recall::evaluate(&payload)
                } else if operation.starts_with("store-") {
                    let result = store_profiles::evaluate(operation, payload)?;
                    if matches!(operation, "store-recall" | "store-analysis")
                        && result.get("items").is_some()
                        && result.as_object()?.len() == 1
                    {
                        Self::record_reply(result)
                    } else {
                        Some(result)
                    }
                } else if operation == "experience-metrics" {
                    experience::ExperienceMetrics::evaluate(&payload)
                } else if operation == "experience-evaluate" {
                    experience_cli::ExperienceCli::evaluate(payload)
                } else if operation == "experience-report" {
                    experience_cli::ExperienceCli::complete(&root, payload)
                } else if operation == "experience-recall-metrics" {
                    experience::ExperienceMetrics::recall(&payload)
                } else if operation == "experience-fixture" {
                    experience_fixture::ExperienceFixture::evaluate(&payload)
                } else if operation == "experience-records" {
                    experience_records::ExperienceRecords::evaluate(&payload)
                } else if operation == "experience-input-provenance" {
                    experience_cli::ExperienceCli::input_provenance(&payload)
                } else if operation == "experience-report-text" {
                    experience_cli::ExperienceCli::report_text(&payload)
                } else if operation == "recall-context" {
                    MemoryContext::evaluate(&payload)
                } else if matches!(operation, "review-partition" | "review-findings") {
                    MemoryReview::evaluate(operation, &payload)
                } else if matches!(
                    operation,
                    "upkeep-live"
                        | "upkeep-replacements"
                        | "upkeep-startup"
                        | "upkeep-startup-dates"
                        | "upkeep-startup-text"
                ) {
                    MemoryUpkeep::evaluate(operation, &payload)
                } else if matches!(
                    operation,
                    "duplicate-groups"
                        | "shared-source-groups"
                        | "duplicate-text-groups"
                        | "shared-source-text-groups"
                        | "report-text-groups"
                ) {
                    MemoryConsolidation::evaluate(operation, &payload)
                } else if matches!(
                    operation,
                    "analysis-binding"
                        | "analysis-candidates"
                        | "analysis-recall"
                        | "analysis-output"
                ) {
                    MemoryAnalysis::evaluate(operation, &payload)
                } else if operation == "history" {
                    MemoryHistory::evaluate(&payload)
                } else if operation == "source-status" {
                    MemoryStatus::evaluate(&payload)
                } else if operation == "blob" {
                    MemorySource::evaluate(&payload)
                } else if operation == "scan" {
                    Self::record_reply(MemoryFiles::evaluate(operation, &payload)?)
                } else if operation == "record" {
                    MemoryFiles::evaluate(operation, &payload)
                } else {
                    MemoryRecall::evaluate(operation, &payload)
                }
            })
        else {
            return 125;
        };
        let Ok(mut bytes) = serde_json::to_vec(&json!({"schema_version":1,"result":result})) else {
            return 125;
        };
        bytes.push(b'\n');
        if std::io::stdout().write_all(&bytes).is_ok() {
            0
        } else {
            1
        }
    }

    // Share text only after selection. CLI pairs keep their predecessor data
    // alongside each ranked item, and internal scans still see whole rows.
    fn record_reply(mut result: Value) -> Option<Value> {
        if MemoryJson::projection_fits(&result) {
            return Some(result);
        }
        let (column, table) = if result.get("records").is_some() {
            ("records", "scan_texts")
        } else {
            ("items", "item_texts")
        };
        let texts = Self::share_text(&mut result, column, ReplyText::Record)?;
        result[table] = texts;
        if MemoryJson::projection_fits(&result) {
            return Some(result);
        }
        Self::share_record_keys(&mut result, column, table)?;
        if MemoryJson::projection_fits(&result) {
            return Some(result);
        }
        Self::share_source_files(&mut result, column, table)?;
        if result[table].get("files").is_some() {
            if MemoryJson::projection_fits(&result) {
                return Some(result);
            }
            // Even identical queries can refer to different evidence. Keep
            // the inputs fingerprint and the nested field order on each row.
            let columns = Self::field_columns(&result[table], "analysis")?;
            if columns.iter().any(Option::is_some) {
                let queries = Self::share_text(&mut result, column, ReplyText::Query(columns))?;
                result[table]["queries"] = queries;
                if MemoryJson::projection_fits(&result) {
                    return Some(result);
                }
            }
        }
        // Forks can repeat one clipped predecessor across thousands of CLI
        // pairs. Keep empty overrides and any previously stored fields intact.
        if column == "items"
            && result[column].as_array()?.iter().any(|item| {
                item.get(0).is_some_and(Value::is_array)
                    && item.get(1).and_then(|v| v.get("previously")).is_some()
            })
        {
            let previous = Self::share_text(&mut result, column, ReplyText::Previous)?;
            result[table]["previous"] = previous;
            if MemoryJson::projection_fits(&result) {
                return Some(result);
            }
        }
        Self::share_profiles(&mut result, column, table)?;
        MemoryJson::projection_fits(&result).then_some(result)
    }

    // Keep validated fields in their original columns. Status changes need
    // not duplicate the scope or review date, even across different layouts.
    fn share_profiles(result: &mut Value, column: &str, table: &str) -> Option<()> {
        let mut profiles = json!({});
        let mut remaining = crate::memory_json::PROJECTION_BYTES;
        for name in ["status", "scope", "review_on"] {
            let columns = Self::field_columns(&result[table], name)?;
            let mut slots = std::collections::BTreeMap::new();
            let mut values = Vec::new();
            for item in result.get_mut(column)?.as_array_mut()? {
                let row = Self::packed_record(item)?;
                let layout = usize::try_from(row.get(0)?.as_u64()?).ok()?;
                let index = (*columns.get(layout)?)?;
                let cell = row.get_mut(index + 1)?;
                let text = cell.as_str()?;
                let slot = *slots.entry(text.to_owned()).or_insert(values.len());
                if slot == values.len() {
                    remaining = remaining.checked_sub(text.len())?;
                    values.push(cell.take());
                }
                *cell = json!(slot);
            }
            profiles[name] = Value::Array(values);
        }
        result[table]["profiles"] = profiles;
        Some(())
    }

    fn share_text(result: &mut Value, column: &str, source: ReplyText) -> Option<Value> {
        let keys: &[&str] = match &source {
            ReplyText::Record => &["body", "source", "applies_when", "not_when"],
            ReplyText::Previous => &["previously"],
            ReplyText::Query(_) => &["question", "context"],
        };
        let mut slots = std::collections::BTreeMap::new();
        let mut remaining = crate::memory_json::PROJECTION_BYTES;
        for item in result.get_mut(column)?.as_array_mut()? {
            let row = match &source {
                ReplyText::Record => Self::reply_record(item, column)?,
                ReplyText::Previous => {
                    item.get(0)?.as_array()?;
                    item.get_mut(1)?
                }
                ReplyText::Query(columns) => {
                    let row = Self::packed_record(item)?;
                    let layout = usize::try_from(row.get(0)?.as_u64()?).ok()?;
                    let Some(index) = *columns.get(layout)? else {
                        continue;
                    };
                    row.get_mut(index + 1)?
                }
            };
            row.as_object()?;
            for &key in keys {
                let Some(field) = row.get_mut(key) else {
                    continue;
                };
                let Value::String(text) = field.take() else {
                    return None;
                };
                let next = slots.len();
                let size = text.len();
                let slot = *slots.entry(text).or_insert(next);
                if slot == next {
                    remaining = remaining.checked_sub(size)?;
                }
                *field = json!(slot);
            }
        }
        if slots.is_empty() {
            return None;
        }
        let mut texts = vec![Value::Null; slots.len()];
        for (text, index) in slots {
            texts[index] = Value::String(text);
        }
        Some(Value::Array(texts))
    }

    fn field_columns(table: &Value, field: &str) -> Option<Vec<Option<usize>>> {
        table
            .get("keys")?
            .as_array()?
            .iter()
            .map(|keys| Some(keys.as_array()?.iter().position(|key| key == field)))
            .collect()
    }

    fn packed_record(item: &mut Value) -> Option<&mut Value> {
        // Flat records start with a numeric layout. Only CLI pairs have
        // another array in the first position.
        if item.get(0)?.is_array() {
            item.get_mut(0)
        } else {
            Some(item)
        }
    }

    // File order, key order and the expected blob per record are significant.
    fn share_source_files(result: &mut Value, column: &str, table: &str) -> Option<()> {
        let columns = Self::field_columns(&result[table], "source_files")?;
        let mut slots = std::collections::BTreeMap::new();
        let mut files = Vec::new();
        let mut remaining = crate::memory_json::PROJECTION_BYTES;
        for item in result.get_mut(column)?.as_array_mut()? {
            let row = Self::packed_record(item)?;
            let layout = usize::try_from(row.get(0)?.as_u64()?).ok()?;
            let Some(index) = *columns.get(layout)? else {
                continue;
            };
            for file in row.get_mut(index + 1)?.as_array_mut()? {
                let key = serde_json::to_string(file).ok()?;
                let size = key.len();
                let slot = *slots.entry(key).or_insert(files.len());
                if slot == files.len() {
                    remaining = remaining.checked_sub(size)?;
                    files.push(file.take());
                }
                *file = json!(slot);
            }
        }
        if !files.is_empty() {
            result[table]["files"] = Value::Array(files);
        }
        Some(())
    }

    fn reply_record<'a>(item: &'a mut Value, column: &str) -> Option<&'a mut Value> {
        if column != "items" || !item.is_array() {
            return Some(item);
        }
        let [record, previous] = item.as_array_mut()?.as_mut_slice() else {
            return None;
        };
        previous.as_object()?;
        Some(record)
    }

    // Distinct short bodies can leave field names as the main wire cost.
    // Share only the ordered keys. Each nested value stays with its row.
    fn share_record_keys(result: &mut Value, column: &str, table: &str) -> Option<()> {
        let mut layouts = std::collections::BTreeMap::new();
        let mut remaining = crate::memory_json::PROJECTION_BYTES;
        for item in result.get_mut(column)?.as_array_mut()? {
            let row = Self::reply_record(item, column)?;
            let Value::Object(fields) = row.take() else {
                return None;
            };
            let mut keys = Vec::with_capacity(fields.len());
            let mut values = Vec::with_capacity(fields.len() + 1);
            values.push(Value::Null);
            for (key, value) in fields {
                remaining = remaining.checked_sub(key.len())?;
                keys.push(key);
                values.push(value);
            }
            let next = layouts.len();
            values[0] = Value::from(*layouts.entry(keys).or_insert(next));
            *row = Value::Array(values);
        }
        let mut keys = vec![Value::Null; layouts.len()];
        for (names, index) in layouts {
            keys[index] = Value::Array(names.into_iter().map(Value::String).collect());
        }
        let texts = result[table].take();
        result[table] = json!({});
        result[table]["keys"] = Value::Array(keys);
        result[table]["values"] = texts;
        Some(())
    }
}

#[cfg(test)]
mod scan_tests {
    use super::*;

    #[test]
    fn only_large_standalone_scans_share_validated_text() {
        let body = "검".repeat(500);
        let small = json!({"records":[{"body":body,"source":"Guide!"}],"unreadable":1});
        assert_eq!(MemoryProcess::record_reply(small.clone()), Some(small));
        let mut rows = Vec::new();
        for i in 0..800 {
            rows.push(
                json!({"id":format!("{i:016x}"),"source":"Guide!","body":body,
                "applies_when":"오늘","not_when":"Guide!","extra":{"index":i}}),
            );
        }
        rows[0].as_object_mut().unwrap().remove("not_when");
        let scan = json!({"records":rows,"unreadable":2});
        assert!(!MemoryJson::projection_fits(&scan));
        let reply = MemoryProcess::record_reply(scan).unwrap();
        assert!(MemoryJson::projection_fits(&reply));
        assert_eq!(reply["scan_texts"], json!([body, "Guide!", "오늘"]));
        assert_eq!(reply["unreadable"], 2);
        assert!(reply["records"][0].get("not_when").is_none());
        assert_eq!(reply["records"].as_array().unwrap().len(), 800);
        assert_eq!(
            reply["records"][799],
            json!({"id":"000000000000031f", "source":1,
            "body":0,"applies_when":2,"not_when":1,"extra":{"index":799}})
        );
    }

    #[test]
    fn distinct_bodies_preserve_each_record_field_order_and_prior_pair() {
        let mut items = Vec::new();
        for i in 0..3300 {
            let mut row = json!({"schema_version":1, "id":format!("{i:016x}"),
                "status":"active", "scope":"task", "source":"Guide!",
                "body":format!("{i:016x} synthetic distinct source text"),
                "review_on":"2099-01-01", "applies_when":"오늘",
                "extra":{"index":i,"nested":[true,null]},"not_when":"Guide!","digest":"b".repeat(64)});
            if i % 2 == 1 {
                row["replaces"] = json!(format!("{:016x}", i - 1));
            }
            items.push(json!([row,{"previously":i.to_string()}]));
        }
        let input = json!({"items":items});
        let result = MemoryProcess::record_reply(input).unwrap();
        assert!(MemoryJson::projection_fits(&result));
        let layouts = result["item_texts"]["keys"].as_array().unwrap();
        assert_eq!(layouts.len(), 2);
        for (i, pair) in items.iter().enumerate() {
            let values = result["items"][i][0].as_array().unwrap();
            let keys = layouts[i % 2].as_array().unwrap();
            assert_eq!(values[0], i % 2);
            assert_eq!(values.len(), keys.len() + 1);
            assert_eq!(result["items"][i][1], pair[1]);
            for ((key, value), (name, cell)) in pair[0]
                .as_object()
                .unwrap()
                .iter()
                .zip(keys.iter().zip(&values[1..]))
            {
                assert_eq!(name.as_str(), Some(key.as_str()));
                if matches!(
                    key.as_str(),
                    "body" | "source" | "applies_when" | "not_when"
                ) {
                    assert_eq!(
                        &result["item_texts"]["values"][cell.as_u64().unwrap() as usize],
                        value
                    );
                } else {
                    assert_eq!(cell, value);
                }
            }
        }
    }

    #[test]
    fn repeated_source_files_preserve_nested_order_and_pair_positions() {
        let a = json!({"path":"docs/메".repeat(42),"blob":"a".repeat(40)});
        let b = json!({"blob":"b".repeat(64),"path":"other"});
        let c = json!({"blob":"a".repeat(40),"path":"docs/메".repeat(42)});
        let mut rows = Vec::new();
        for i in 0..3000 {
            let mut row = json!({"id":format!("{i:016x}"),"body":"text","source":"docs"});
            if i % 3 != 0 {
                row["source_files"] = if i % 3 == 1 {
                    json!([a, b])
                } else {
                    json!([b, c])
                };
            }
            rows.push(row);
        }
        for paired in [false, true] {
            let input = if paired {
                let pairs = rows
                    .iter()
                    .map(|row| json!([row,{"previously":"old"}]))
                    .collect::<Vec<_>>();
                json!({"items":pairs})
            } else {
                json!({"records":rows,"unreadable":3})
            };
            let (column, table) = if paired {
                ("items", "item_texts")
            } else {
                ("records", "scan_texts")
            };
            let output = MemoryProcess::record_reply(input).unwrap();
            assert!(MemoryJson::projection_fits(&output));
            assert_eq!(
                output[table]["files"].to_string(),
                json!([a, b, c]).to_string()
            );
            for (i, item) in output[column].as_array().unwrap().iter().enumerate() {
                let row = if paired {
                    assert_eq!(item[1]["previously"], "old");
                    &item[0]
                } else {
                    item
                };
                assert_eq!(row[1], rows[i]["id"]);
                match i % 3 {
                    0 => assert_eq!(row.as_array().unwrap().len(), 4),
                    1 => assert_eq!(row[4], json!([0, 1])),
                    _ => assert_eq!(row[4], json!([1, 2])),
                }
            }
        }
    }

    #[test]
    fn oversized_forks_share_only_resolved_predecessor_snippets() {
        let old = format!("{}…", "이".repeat(159));
        let other = "😀".repeat(160);
        for with_files in [false, true] {
            let pairs = (0..2400).map(|i| {
                let mut row = json!({"id":format!("{i:016x}"),"body":"now","source":"docs","previously":"stored"});
                if with_files {
                    row["source_files"] = json!([{"path":"a","blob":"a".repeat(40)}]);
                }
                let previous = match i%5 {
                    0 => json!({}),
                    1 => json!({"previously":old}),
                    _ => json!({"previously":other}),
                };
                json!([row,previous])
            }).collect::<Vec<_>>();
            let result = MemoryProcess::record_reply(json!({"items":pairs})).unwrap();
            assert!(MemoryJson::projection_fits(&result));
            assert_eq!(result["item_texts"]["previous"], json!([old, other]));
            assert_eq!(result["item_texts"].get("files").is_some(), with_files);
            for (i, pair) in result["items"].as_array().unwrap().iter().enumerate() {
                assert_eq!(pair[0][4], "stored");
                assert_eq!(
                    pair[1],
                    match i % 5 {
                        0 => json!({}),
                        1 => json!({"previously":0}),
                        _ => json!({"previously":1}),
                    }
                );
            }
        }
    }

    #[test]
    fn common_profiles_fit_after_text_and_layout_tables_overflow() {
        let scope = format!("project-{}", "x".repeat(32));
        let rows = (0..6000)
            .map(|i| {
                let mut row = json!({"schema_version":1,"id":format!("{i:016x}"),
                "status":if i%2 == 0 {"active"} else {"approved"},"scope":scope,
                "source":"guide","body":format!("body{i}"),"review_on":"2099-01-01",
                "digest":"d".repeat(64),"extra":{"test":i}});
                if i % 3 == 0 {
                    row["review_on"] = json!("2099-02-01");
                }
                row
            })
            .collect::<Vec<_>>();
        let scan = MemoryProcess::record_reply(json!({"records":rows,"unreadable":15})).unwrap();
        assert!(MemoryJson::projection_fits(&scan));
        assert_eq!(scan["unreadable"], 15);
        let profiles = &scan["scan_texts"]["profiles"];
        assert_eq!(profiles["scope"], json!([scope]));
        assert_eq!(profiles["status"], json!(["active", "approved"]));
        assert_eq!(profiles["review_on"], json!(["2099-02-01", "2099-01-01"]));
        assert_eq!(scan["records"].as_array().unwrap().len(), 6000);
        let pairs = rows
            .into_iter()
            .rev()
            .map(|row| json!([row,{"previously":"prior"}]))
            .collect::<Vec<_>>();
        let reply = MemoryProcess::record_reply(json!({"items":pairs})).unwrap();
        assert!(MemoryJson::projection_fits(&reply));
        assert_eq!(reply["item_texts"]["previous"], json!(["prior"]));
        assert_eq!(
            reply["item_texts"]["profiles"]["status"],
            json!(["approved", "active"])
        );
        assert_eq!(reply["items"][0][0][2], "000000000000176f");
        assert_eq!(reply["items"][0][1], json!({"previously":0}));
    }

    #[test]
    fn oversized_distinct_text_or_metadata_declines_without_dropping_rows() {
        let rows = (0..800)
            .map(|i| {
                json!({"body":format!("{}{i}", "검".repeat(490)),
            "source":"Guide!"})
            })
            .collect::<Vec<_>>();
        assert!(MemoryProcess::record_reply(json!({"records":rows,"unreadable":0})).is_none());
        let row = json!({"body":"a","source":"b","extra":"x".repeat(600_000)});
        assert!(MemoryProcess::record_reply(json!({"records":[row,row],"unreadable":0})).is_none());
    }

    #[test]
    fn selections_keep_relevance_order_and_previous_bodies_with_their_records() {
        let body = "검".repeat(500);
        for paired in [false, true] {
            let items = (0..800)
                .rev()
                .map(|i| {
                    let row = json!({"body":body, "source":"guide", "id":format!("{i:016x}")});
                    if paired {
                        json!([row, {"previously":format!("previous {i}")}])
                    } else {
                        row
                    }
                })
                .collect::<Vec<_>>();
            let packet = json!({"items":items});
            assert!(!MemoryJson::projection_fits(&packet));
            let reply = MemoryProcess::record_reply(packet).unwrap();
            assert!(MemoryJson::projection_fits(&reply));
            assert_eq!(reply["item_texts"], json!([body, "guide"]));
            let selected = reply["items"].as_array().unwrap();
            assert_eq!(selected.len(), 800);
            for (i, item) in (0..800).rev().zip(selected) {
                let row = if paired {
                    assert_eq!(item[1], json!({"previously":format!("previous {i}")}));
                    &item[0]
                } else {
                    item
                };
                assert_eq!(
                    row,
                    &json!({"body":0, "source":1, "id":format!("{i:016x}")})
                );
            }
        }
    }
}
