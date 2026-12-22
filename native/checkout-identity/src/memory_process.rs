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
                    store_profiles::evaluate(operation, payload)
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
                    Self::scan_reply(MemoryFiles::evaluate(operation, &payload)?)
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

    // Only the standalone scan crosses the wire here. Store-backed queries
    // and doctor still consume full validated records directly in memory.
    fn scan_reply(mut scan: Value) -> Option<Value> {
        if MemoryJson::projection_fits(&scan) {
            return Some(scan);
        }
        let mut slots = std::collections::BTreeMap::new();
        let mut remaining = crate::memory_json::PROJECTION_BYTES;
        for row in scan.get_mut("records")?.as_array_mut()? {
            for key in ["body", "source", "applies_when", "not_when"] {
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
        let mut texts = vec![Value::Null; slots.len()];
        for (text, index) in slots {
            texts[index] = Value::String(text);
        }
        scan["scan_texts"] = Value::Array(texts);
        MemoryJson::projection_fits(&scan).then_some(scan)
    }
}

#[cfg(test)]
mod scan_tests {
    use super::*;

    #[test]
    fn only_large_standalone_scans_share_validated_text() {
        let body = "검".repeat(500);
        let small = json!({"records":[{"body":body,"source":"Guide!"}],"unreadable":1});
        assert_eq!(MemoryProcess::scan_reply(small.clone()), Some(small));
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
        let reply = MemoryProcess::scan_reply(scan).unwrap();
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
    fn oversized_distinct_text_or_metadata_declines_without_dropping_rows() {
        let rows = (0..800)
            .map(|i| {
                json!({"body":format!("{}{i}", "검".repeat(490)),
            "source":"Guide!"})
            })
            .collect::<Vec<_>>();
        assert!(MemoryProcess::scan_reply(json!({"records":rows,"unreadable":0})).is_none());
        let row = json!({"body":"a","source":"b","extra":"x".repeat(600_000)});
        assert!(MemoryProcess::scan_reply(json!({"records":[row,row],"unreadable":0})).is_none());
    }
}
