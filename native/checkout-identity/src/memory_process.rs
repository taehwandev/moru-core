//! owner: MemoryProcess; allowed imports: std/JSON/source guard/read-only memory owners;
//! forbidden imports: direct store IO, writes, providers; callers/tests: private
//! native protocol; verification: source/transport/schema/empty-PATH checks.
use crate::{
    memory_analysis::MemoryAnalysis, memory_consolidation::MemoryConsolidation,
    memory_context::MemoryContext, memory_files::MemoryFiles, memory_history::MemoryHistory,
    memory_recall::MemoryRecall, memory_record::MemoryRecord, memory_review::MemoryReview,
    memory_source::MemorySource, memory_status::MemoryStatus, memory_upkeep::MemoryUpkeep,
    pretool_guard::CallbackGuard,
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
                } else if matches!(operation, "record" | "scan") {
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
}
