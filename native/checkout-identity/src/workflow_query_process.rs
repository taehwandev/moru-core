//! owner: prepared workflow search probes and plain-text reports.
//! allowed imports: bounded JSON transport, source guards and string formatting.
//! forbidden imports: retrieval, project writes and vendor source.
//! callers/tests: workflow_search.py and workflow query process parity.
//! verification: empty, ordinary, decorated and unsupported report inputs.
use crate::{
    pretool_guard::CallbackGuard, workflow_index_descriptions::IndexDescriptions,
    workflow_offline_score::OfflineScore, workflow_wikimap_rank::WikimapRank,
};
use serde_json::{json, Value};
use std::{
    ffi::OsString,
    fmt::Write as _,
    io::{self, Read, Write},
};

#[path = "workflow_query_offline.rs"]
mod offline;

#[path = "workflow_query_metadata.rs"]
mod metadata;

#[path = "workflow_offline_fields.rs"]
mod offline_fields;
#[path = "workflow_offline_read.rs"]
mod offline_read;

#[path = "workflow_doc_reading_budget.rs"]
mod doc_reading_budget;

#[path = "workflow_doc_removed_option.rs"]
mod doc_removed_option;

#[path = "workflow_doc_node_anatomy.rs"]
mod doc_node_anatomy;
#[path = "workflow_node_anatomy_batch.rs"]
mod node_anatomy_batch;

#[path = "workflow_doc_node_cycles.rs"]
mod doc_node_cycles;

#[path = "workflow_markdown_frontmatter.rs"]
mod markdown_frontmatter;

#[path = "workflow_strict_card_headings.rs"]
mod strict_card_headings;

#[path = "workflow_threshold_prose.rs"]
mod threshold_prose;

#[path = "workflow_markdown_local_targets.rs"]
mod markdown_local_targets;

#[path = "workflow_surface_doc_set_refs.rs"]
mod surface_doc_set_refs;

#[path = "workflow_doc_node_orphans.rs"]
mod doc_node_orphans;

#[path = "workflow_route_initial_contracts.rs"]
mod route_initial_contracts;

#[path = "workflow_retrospective_policy.rs"]
mod retrospective_policy;

#[path = "workflow_spill_label_coverage.rs"]
mod spill_label_coverage;

#[path = "workflow_raw_document_refs.rs"]
mod raw_document_refs;

#[path = "workflow_surface_rules_schema.rs"]
mod surface_rules_schema;

#[path = "workflow_doc_resolution.rs"]
mod doc_resolution;
#[path = "workflow_entrypoint_corpus.rs"]
mod entrypoint_corpus;
#[path = "workflow_guidance_batch.rs"]
mod guidance_batch;
#[path = "workflow_kmp_project_layout.rs"]
mod kmp_project_layout;
#[path = "workflow_project_signal_candidates.rs"]
mod project_signal_candidates;

#[path = "workflow_doc_graph_projection.rs"]
mod doc_graph_projection;

#[path = "workflow_catalog_projection.rs"]
mod catalog_projection;

#[path = "workflow_project_walk.rs"]
mod project_walk;

const MAX_MESSAGE: usize = 1024 * 1024;

pub(crate) struct WorkflowQueryProcess;

impl WorkflowQueryProcess {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        if args.len() != 2
            || !matches!(
                args[1].to_str(),
                Some(
                    "render-text"
                        | "rank-wikimap"
                        | "score-offline"
                        | "index-descriptions"
                        | "select-offline"
                        | "extract-offline"
                        | "merge-concern-boosts"
                        | "project-wikimap-facets"
                        | "doc-reading-budget"
                        | "removed-doc-cli-option"
                        | "guidance-node-anatomy"
                        | "guidance-node-cycles"
                        | "markdown-frontmatter"
                        | "strict-card-headings"
                        | "threshold-followup-prose"
                        | "markdown-local-targets"
                        | "surface-doc-set-refs"
                        | "guidance-node-orphans"
                        | "route-initial-contracts"
                        | "retrospective-policy"
                        | "static-spill-label-coverage"
                        | "raw-document-refs"
                        | "surface-rules-schema"
                        | "doc-graph-required-rows"
                        | "doc-graph-required-walk"
                        | "doc-modal-digest"
                        | "doc-first-seen"
                        | "doc-guidance-batch"
                        | "catalog-supported-values"
                        | "catalog-inferred-concern-note"
                        | "guided-sections-markdown"
                        | "project-walk-paths"
                        | "wikimap-index-signature"
                        | "doc-graph-cache-key"
                )
            )
            || CallbackGuard::root(launcher, "workflow-query-text").is_none()
        {
            return 125;
        }
        let mut message = Vec::new();
        if io::stdin()
            .take((MAX_MESSAGE + 1) as u64)
            .read_to_end(&mut message)
            .is_err()
            || message.len() > MAX_MESSAGE
        {
            return 125;
        }
        let Some(result) =
            serde_json::from_slice(&message)
                .ok()
                .and_then(|payload| match args[1].to_str()? {
                    "render-text" => Self::format(&payload).map(|text| json!({"text": text})),
                    "rank-wikimap" => WikimapRank::rank(&payload),
                    "score-offline" => {
                        OfflineScore::batch(&payload).map(|scores| json!({"scores": scores}))
                    }
                    "extract-offline" => offline_fields::batch(&payload),
                    "extract-offline-files" => offline_read::batch(&payload),
                    "merge-concern-boosts" => {
                        metadata::WorkflowQueryMetadata::merge_concern_boosts(&payload)
                            .map(|scores| json!({"scores": scores}))
                    }
                    "project-wikimap-facets" => {
                        metadata::WorkflowQueryMetadata::project_wikimap_facets(&payload)
                            .map(|slots| json!({"slots": slots}))
                    }
                    "doc-reading-budget" => doc_reading_budget::reading_budget(&payload),
                    "removed-doc-cli-option" => doc_removed_option::removed_cli_option(&payload),
                    "guidance-node-anatomy" => doc_node_anatomy::validate(&payload),
                    "guidance-node-anatomy-batch" => node_anatomy_batch::validate(&payload),
                    "guidance-node-cycles" => doc_node_cycles::validate(&payload),
                    op @ ("project-walk-paths"
                    | "wikimap-index-signature"
                    | "doc-graph-cache-key") => project_walk::probe(op, &payload),
                    "markdown-frontmatter" => markdown_frontmatter::validate(&payload),
                    "strict-card-headings" => strict_card_headings::validate(&payload),
                    "threshold-followup-prose" => threshold_prose::validate(&payload),
                    "markdown-local-targets" => markdown_local_targets::validate(&payload),
                    "surface-doc-set-refs" => surface_doc_set_refs::validate(&payload),
                    "guidance-node-orphans" => doc_node_orphans::validate(&payload),
                    "route-initial-contracts" => route_initial_contracts::validate(payload),
                    "retrospective-policy" => retrospective_policy::validate(&payload),
                    "static-spill-label-coverage" => spill_label_coverage::validate(&payload),
                    "raw-document-refs" => raw_document_refs::extract(&payload),
                    "doc-graph-required-rows" => doc_graph_projection::required_rows(&payload),
                    "doc-graph-required-walk" => raw_document_refs::walk::expand(&payload),
                    "surface-rules-schema" => surface_rules_schema::validate(&payload),
                    "kmp-project-nested-layout" => {
                        kmp_project_layout::has_nested_common_main(&payload)
                    }
                    "project-signal-candidates" => project_signal_candidates::candidates(&payload),
                    "doc-entrypoint-corpus" => entrypoint_corpus::digests(&payload),
                    "doc-guidance-batch" => guidance_batch::resolve(&payload),
                    operation @ ("doc-modal-digest" | "doc-first-seen") => {
                        doc_resolution::resolve(operation, &payload)
                    }
                    operation @ ("catalog-supported-values"
                    | "catalog-inferred-concern-note"
                    | "guided-sections-markdown") => {
                        catalog_projection::project(operation, &payload)
                    }
                    "select-offline" => {
                        offline::select(payload).map(|selected| json!({"selected": selected}))
                    }
                    "index-descriptions" => payload
                        .get("text")?
                        .as_str()
                        .map(|text| json!({"descriptions": IndexDescriptions::parse(text)})),
                    _ => None,
                })
        else {
            return 125;
        };
        let Ok(response) = serde_json::to_vec(&json!({"schema_version": 1, "result": result}))
        else {
            return 125;
        };
        if response.len() > MAX_MESSAGE {
            return 125;
        }
        i32::from(io::stdout().write_all(&response).is_err())
    }

    fn format(payload: &Value) -> Option<String> {
        let query = payload.get("query")?.as_str()?;
        let results = payload.get("results")?.as_array()?;
        let mut output = format!("# Moru Core Document Query: \"{query}\"\n\n");
        let Some(first) = results.first() else {
            output.push_str(
                "No matching documents found.\n\nTry broader terms or run `workflow.py list` to browse available concerns.\n",
            );
            return Some(output);
        };
        let backend = text(first.get("search_backend"))?;
        if !backend.is_empty() {
            writeln!(output, "Backend: {backend}\n").ok()?;
        }
        writeln!(output, "Top {} result(s):\n", results.len()).ok()?;
        for item in results {
            Self::row(&mut output, item)?;
            if output.len() > MAX_MESSAGE {
                return None;
            }
        }
        output.push_str("\nTo get a structured route:\n  python3 <MORU_ROOT>/scripts/workflow.py route <command> --request \"<request>\"\n");
        Some(output)
    }

    fn row(output: &mut String, item: &Value) -> Option<()> {
        let path = item.get("path")?.as_str()?;
        let description = text(item.get("description"))?;
        let title = text(item.get("title"))?;
        let label = [description, title, path]
            .into_iter()
            .find(|s| !s.is_empty())
            .unwrap_or(path);
        write!(output, "- `{path}").ok()?;
        match item.get("line") {
            Some(line) if line.as_i64() == Some(0) => {}
            Some(line) if line.is_i64() || line.is_u64() => write!(output, ":{line}").ok()?,
            None | Some(Value::Null | Value::Bool(false)) => {}
            _ => return None,
        }
        write!(output, "` — {label}").ok()?;
        for (key, prefix, limit) in [
            ("matched_facets", "matched facets", usize::MAX),
            ("graph_reasons", "graph", 2),
        ] {
            let Some(value) = item.get(key).filter(|value| !value.is_null()) else {
                continue;
            };
            let fields: Vec<_> = value
                .as_array()?
                .iter()
                .take(limit)
                .map(Value::as_str)
                .collect::<Option<_>>()?;
            if !fields.is_empty() {
                write!(output, " ({prefix}: {})", fields.join(", ")).ok()?;
            }
        }
        let heading = text(item.get("heading"))?;
        if !heading.is_empty() {
            write!(output, " (section: {heading})").ok()?;
        }
        output.push('\n');
        Some(())
    }
}

fn text(value: Option<&Value>) -> Option<&str> {
    match value {
        None | Some(Value::Null | Value::Bool(false)) => Some(""),
        Some(value) => value.as_str(),
    }
}
