//! Owner: private bounded completion-policy JSON protocol.
//! Allowed: existing source guard, completion owners, receipt identity, std/JSON.
//! Forbidden: shells, providers, policy/state writes or public authority.
//! Callers/tests: thin completion adapter; native completion and bundle tests.
#[path = "agent_input_normalizer.rs"]
mod agent_input_normalizer;
#[path = "agent_entry_assembly.rs"]
mod agent_entry_assembly;
#[path = "agent_entry_cli_policy.rs"]
mod agent_entry_cli_policy;
#[path = "agent_entry_source_plan.rs"]
mod agent_entry_source_plan;
#[path = "agent_entry_text_result.rs"]
mod agent_entry_text_result;
#[path = "agent_entry_scope_policy.rs"]
mod agent_entry_scope_policy;
#[path = "agent_entry_discovery_policy.rs"]
mod agent_entry_discovery_policy;
#[path = "behavior_eval_matrix.rs"]
mod behavior_eval_matrix;
#[path = "behavior_eval_output.rs"]
mod behavior_eval_output;
#[path = "behavior_trace_outcome.rs"]
mod behavior_trace_outcome;
#[path = "behavior_trace_render.rs"]
mod behavior_trace_render;
#[path = "build_probe_sequence.rs"]
mod build_probe_sequence;
#[path = "build_publication_plan.rs"]
mod build_publication_plan;
#[path = "capsule_check_report.rs"]
mod capsule_check_report;
#[path = "capsule_identity_drift.rs"]
mod capsule_identity_drift;
#[path = "claude_compile_paths.rs"]
mod claude_compile_paths;
#[path = "claude_scope_denial.rs"]
mod claude_scope_denial;
#[path = "claude_scope_prefix.rs"]
mod claude_scope_prefix;
#[path = "claude_start_read_only.rs"]
mod claude_start_read_only;
#[path = "claude_stop_edit_reason.rs"]
mod claude_stop_edit_reason;
#[path = "claude_stop_projects.rs"]
mod claude_stop_projects;
#[path = "codex_lookup_recovery.rs"]
mod codex_lookup_recovery;
#[path = "codex_operator_input.rs"]
mod codex_operator_input;
#[path = "codex_operator_review.rs"]
mod codex_operator_review;
#[path = "codex_statusline_append.rs"]
mod codex_statusline_append;
#[path = "codex_statusline_insert.rs"]
mod codex_statusline_insert;
#[path = "codex_stop_closeout.rs"]
mod codex_stop_closeout;
#[path = "codex_stop_retry.rs"]
mod codex_stop_retry;
#[path = "codex_transcript_escapes.rs"]
mod codex_transcript_escapes;
#[path = "codex_workdir_selection.rs"]
mod codex_workdir_selection;
#[path = "continuation_resume_outcome.rs"]
mod continuation_resume_outcome;
#[path = "dispatch_launch_evidence.rs"]
mod dispatch_launch_evidence;
#[path = "dispatch_packet_decision.rs"]
mod dispatch_packet_decision;
#[path = "doctor_diagnostics.rs"]
mod doctor_diagnostics;
#[path = "doctor_check_admission.rs"]
mod doctor_check_admission;
#[path = "doctor_fact_recovery.rs"]
mod doctor_fact_recovery;
#[path = "doctor_state_policy.rs"]
mod doctor_state_policy;
#[path = "doctor_remediation_policy.rs"]
mod doctor_remediation_policy;
#[path = "doctor_validation_policy.rs"]
mod doctor_validation_policy;
#[path = "exhaustive_branch_candidates.rs"]
mod exhaustive_branch_candidates;
#[path = "exhaustive_remaining_plan.rs"]
mod exhaustive_remaining_plan;
#[path = "figma_recovery_report.rs"]
mod figma_recovery_report;
#[path = "figma_validation_output.rs"]
mod figma_validation_output;
#[path = "finish_required_signals.rs"]
mod finish_required_signals;
#[path = "grok_pretool_response.rs"]
mod grok_pretool_response;
#[path = "grok_refresh_line.rs"]
mod grok_refresh_line;
#[path = "grok_refresh_session.rs"]
mod grok_refresh_session;
#[path = "live_device_active.rs"]
mod live_device_active;
#[path = "live_device_ready_selection.rs"]
mod live_device_ready_selection;
#[path = "loop_activity.rs"]
mod loop_activity;
#[path = "loop_attempt_totals.rs"]
mod loop_attempt_totals;
#[path = "mailbox_hook_json.rs"]
mod mailbox_hook_json;
#[path = "mailbox_pending_results.rs"]
mod mailbox_pending_results;
#[path = "mailbox_status_totals.rs"]
mod mailbox_status_totals;
#[path = "maintenance_claim_expiry.rs"]
mod maintenance_claim_expiry;
#[path = "maintenance_scan_children.rs"]
mod maintenance_scan_children;
#[path = "marketing_stage_advice.rs"]
mod marketing_stage_advice;
#[path = "muse_gate_failure.rs"]
mod muse_gate_failure;
#[path = "mutation_spec_fields.rs"]
mod mutation_spec_fields;
#[path = "native_bundle.rs"]
mod native_bundle;
#[path = "page_verify_large_round.rs"]
mod page_verify_large_round;
#[path = "page_verify_round_outcomes.rs"]
mod page_verify_round_outcomes;
#[path = "path_claim_blockers.rs"]
mod path_claim_blockers;
#[path = "path_claim_edit_target.rs"]
mod path_claim_edit_target;
#[path = "pending_publication_notice.rs"]
mod pending_publication_notice;
#[path = "pending_publication_owed.rs"]
mod pending_publication_owed;
#[path = "native_bundle_cli.rs"]
mod native_bundle_cli;
#[path = "native_bundle_member.rs"]
mod native_bundle_member;
#[path = "preflight_gate_outcome.rs"]
mod preflight_gate_outcome;
#[path = "preflight_policy.rs"]
mod preflight_policy;
#[path = "react_rn_entry_checks.rs"]
mod react_rn_entry_checks;
#[path = "react_rn_manifest_inventory.rs"]
mod react_rn_manifest_inventory;
#[path = "retire_archive_batches.rs"]
mod retire_archive_batches;
#[path = "retire_archive_discard.rs"]
mod retire_archive_discard;
#[path = "runs_prune_finished_order.rs"]
mod runs_prune_finished_order;
#[path = "runs_prune_report_reads.rs"]
mod runs_prune_report_reads;
#[path = "setup_hook_retention.rs"]
mod setup_hook_retention;
#[path = "shell_wait_outcome.rs"]
mod shell_wait_outcome;
#[path = "triage_source_ranking.rs"]
mod triage_source_ranking;
#[path = "triage_source_validation.rs"]
mod triage_source_validation;
#[path = "unittest_empty_receipt.rs"]
mod unittest_empty_receipt;
#[path = "unittest_run_outcome.rs"]
mod unittest_run_outcome;
#[path = "workflow_review_gates.rs"]
mod workflow_review_gates;
#[path = "workflow_doc_attribution.rs"]
mod workflow_doc_attribution;
#[path = "workflow_doc_edge_order.rs"]
mod workflow_doc_edge_order;
#[path = "workflow_gate_order.rs"]
mod workflow_gate_order;
#[path = "workflow_platform_hint.rs"]
mod workflow_platform_hint;
#[path = "workflow_routing_policy.rs"]
mod workflow_routing_policy;
#[path = "workflow_validation_report.rs"]
mod workflow_validation_report;

#[path = "finish_drift_receipts.rs"]
mod finish_drift_receipts;
#[path = "finish_exempt_route.rs"]
mod finish_exempt_route;
#[path = "finish_failure_plan.rs"]
mod finish_failure_plan;
#[path = "finish_pending_verification.rs"]
mod finish_pending_verification;
#[path = "finish_review_freshness.rs"]
mod finish_review_freshness;
#[path = "finish_skill_followup.rs"]
mod finish_skill_followup;

use self::capsule_doc_drift::CapsuleDocDrift;
use crate::pending_publication_partition::PendingPublicationPartition;
use crate::pending_publication_status::PendingPublicationStatus;
use crate::publication_evidence::PublicationEvidence;
use crate::{
    completion_progress::Progress, completion_quality::Quality,
    completion_requirements::Requirements, legacy_publication_head::LegacyPublicationHead,
    live_web_check_lookup, local_delivery_identity::LocalDeliveryIdentity,
    local_delivery_observation::LocalDeliveryObservation,
    local_delivery_prepare::LocalDeliveryPrepare,
    pending_publication_receipt::PendingPublicationReceipt,
    pending_publication_transition::PendingPublicationTransition, pretool_guard::CallbackGuard,
    route_identity::RouteIdentity,
};
use serde_json::{json, Value};
use std::{
    ffi::OsString,
    io::{Read, Write},
    os::fd::AsFd,
};

#[path = "pending_publication_packet.rs"]
mod pending_publication_packet;
#[path = "review_doc_metadata.rs"]
mod review_doc_metadata;
#[path = "app_worker_availability.rs"]
mod app_worker_availability;
#[path = "app_worker_policy.rs"]
mod app_worker_policy;
#[path = "app_worker_start_result.rs"]
mod app_worker_start_result;
#[path = "app_worker_response.rs"]
mod app_worker_response;
#[path = "managed_worker_launch.rs"]
mod managed_worker_launch;
pub(crate) use managed_worker_launch::launcher as managed_worker_launcher;
#[path = "managed_worker_raw_cli.rs"]
mod managed_worker_raw_cli;
use crate::worker_executable;
#[path = "dispatch_result_projection.rs"]
mod dispatch_result_projection;
#[path = "dispatch_launch_outputs.rs"]
mod dispatch_launch_outputs;
#[path = "dispatch_launch_policy.rs"]
mod dispatch_launch_policy;
#[path = "dispatch_guardian_launch.rs"]
mod dispatch_guardian_launch;
#[path = "dispatch_guardian_policy.rs"]
mod dispatch_guardian_policy;
#[path = "dispatch_manifest_argv.rs"]
mod dispatch_manifest_argv;
#[path = "dispatch_plan.rs"]
mod dispatch_plan;
#[path = "workflow_dispatch_policy.rs"]
mod workflow_dispatch_policy;
#[path = "dispatch_verification_probe.rs"]
mod dispatch_verification_probe;
#[path = "page_verify_answers.rs"]
mod page_verify_answers;
#[path = "page_verify_fingerprint.rs"]
mod page_verify_fingerprint;
#[path = "page_verify_output.rs"]
mod page_verify_output;
#[path = "page_verify_scope.rs"]
mod page_verify_scope;
#[path = "stage_timing_json.rs"]
mod stage_timing_json;
#[path = "handoff_timing_read.rs"]
mod handoff_timing_read;
#[path = "dispatch_verification_spec.rs"]
mod dispatch_verification_spec;
#[path = "parallel_plan_validation.rs"]
mod parallel_plan_validation;
#[path = "route_policy_batch.rs"]
mod route_policy_batch;
#[path = "runtime_adapter_validation.rs"]
mod runtime_adapter_validation;
#[path = "finish_evidence_phrases.rs"]
mod finish_evidence_phrases;
#[path = "finish_gate_guard_rules.rs"]
mod finish_gate_guard_rules;
#[path = "finish_gate_doc_rules.rs"]
mod finish_gate_doc_rules;
#[path = "finish_gate_learning_rules.rs"]
mod finish_gate_learning_rules;
#[path = "finish_gate_policy_batch.rs"]
mod finish_gate_policy_batch;
#[path = "finish_retrospective_default_policy.rs"]
mod finish_retrospective_default_policy;
#[path = "finish_status_read_probe.rs"]
mod finish_status_read_probe;
#[path = "finish_status_policy.rs"]
mod finish_status_policy;
#[path = "finish_status_early.rs"]
mod finish_status_early;
#[path = "finish_status_projection.rs"]
mod finish_status_projection;
#[path = "next_verify_advice_policy.rs"]
mod next_verify_advice_policy;
#[path = "observed_test_policy.rs"]
mod observed_test_policy;
#[path = "repair_verification_policy.rs"]
mod repair_verification_policy;
#[path = "finish_gate_evidence.rs"]
mod finish_gate_evidence;
#[path = "finish_doc_gate_validator.rs"]
mod finish_doc_gate_validator;
#[path = "finish_test_gate_validator.rs"]
mod finish_test_gate_validator;
#[path = "finish_documentation.rs"]
mod finish_documentation;
#[path = "finish_context_nudge.rs"]
mod finish_context_nudge;
#[path = "finish_final_checks.rs"]
mod finish_final_checks;
#[path = "finish_admission_policy.rs"]
mod finish_admission_policy;
#[path = "finish_check_steps.rs"]
mod finish_check_steps;
#[path = "gate_record_template.rs"]
mod gate_record_template;
#[path = "hook_gate_field_summary.rs"]
mod hook_gate_field_summary;
#[path = "hook_gate_validation.rs"]
mod hook_gate_validation;
#[path = "hook_gate_records.rs"]
mod hook_gate_records;
#[path = "hook_lifecycle_policy.rs"]
mod hook_lifecycle_policy;
#[path = "hook_preflight_options.rs"]
mod hook_preflight_options;
#[path = "hook_transfer_cancel_policy.rs"]
mod hook_transfer_cancel_policy;
#[path = "hook_resume_policy.rs"]
mod hook_resume_policy;
#[path = "hook_checkpoint_policy.rs"]
mod hook_checkpoint_policy;
#[path = "hook_closeout_gates.rs"]
mod hook_closeout_gates;
#[path = "hook_review_prerequisites.rs"]
mod hook_review_prerequisites;
#[path = "hook_review_scope_rules.rs"]
mod hook_review_scope_rules;
#[path = "hook_review_attestation_projection.rs"]
mod hook_review_attestation_projection;
#[path = "hook_review_guidance_policy.rs"]
mod hook_review_guidance_policy;
#[path = "hook_skill_state_policy.rs"]
mod hook_skill_state_policy;
#[path = "hook_skill_feedback_policy.rs"]
mod hook_skill_feedback_policy;
#[path = "hook_skill_maintenance_policy.rs"]
mod hook_skill_maintenance_policy;

#[path = "hq_archive_closure.rs"]
mod hq_archive_closure;
#[path = "hq_archive_subrequest_links.rs"]
mod hq_archive_subrequest_links;
#[path = "hq_archive_subrequests.rs"]
mod hq_archive_subrequests;
#[path = "hq_archive_policy.rs"]
mod hq_archive_policy;
#[path = "hq_sub_run_read.rs"]
mod hq_sub_run_read;
#[path = "sub_run_policy.rs"]
mod sub_run_policy;
#[path = "sub_run_delivery.rs"]
mod sub_run_delivery;
#[path = "sub_run_queue_health.rs"]
mod sub_run_queue_health;
#[path = "sub_run_stop_policy.rs"]
mod sub_run_stop_policy;
#[path = "checkout_retirement.rs"]
mod checkout_retirement;
#[path = "retire_archives_policy.rs"]
mod retire_archives_policy;
#[path = "retire_delivery_byte_registration.rs"]
mod retire_delivery_byte_registration;
#[path = "retire_delivery_plan.rs"]
mod retire_delivery_plan;
#[path = "retire_delivery_policy.rs"]
mod retire_delivery_policy;
#[path = "aux_worktree_archive.rs"]
mod aux_worktree_archive;
#[path = "aux_worktree_inspection.rs"]
mod aux_worktree_inspection;
#[path = "aux_worktrees_policy.rs"]
mod aux_worktrees_policy;
#[path = "context_budget_summary.rs"]
pub(crate) mod context_budget_summary;
#[path = "context_budget_policy.rs"]
mod context_budget_policy;
#[path = "context_budget_preview.rs"]
mod context_budget_preview;
#[path = "context_bundle_policy.rs"]
mod context_bundle_policy;
#[path = "context_bundle_term_weights.rs"]
mod context_bundle_term_weights;
#[path = "context_bundle_selection.rs"]
mod context_bundle_selection;
#[path = "hq_decision_ingress.rs"]
pub(crate) mod hq_decision_ingress;
#[path = "hq_decision_cli.rs"]
mod hq_decision_cli;
#[path = "hq_report_replace.rs"]
mod hq_report_replace;
#[path = "hq_report_option_budget.rs"]
mod hq_report_option_budget;
#[path = "hq_report_gates.rs"]
mod hq_report_gates;
#[path = "hq_report_policy.rs"]
mod hq_report_policy;
#[path = "hq_lead_wait_observe.rs"]
mod hq_lead_wait_observe;
#[path = "hq_delegation_status.rs"]
mod hq_delegation_status;
#[path = "skill_backlog.rs"]
mod skill_backlog;
#[path = "lab_continuation_task.rs"]
mod lab_continuation_task;
#[path = "skill_catalog.rs"]
mod skill_catalog;
#[path = "skill_curator_latest_gaps.rs"]
mod skill_curator_latest_gaps;
#[path = "skill_curator_recurrence.rs"]
mod skill_curator_recurrence;
#[path = "marketing_decisions.rs"]
mod marketing_decisions;
#[path = "marketing_policy.rs"]
mod marketing_policy;
#[path = "skill_curator_probe.rs"]
mod skill_curator_probe;
#[path = "skill_history.rs"]
mod skill_history;
#[path = "lesson_repair_selection.rs"]
mod lesson_repair_selection;
#[path = "hq_report_run_id.rs"]
mod hq_report_run_id;
#[path = "finish_report_output.rs"]
mod finish_report_output;
#[path = "hq_report_assembly.rs"]
mod hq_report_assembly;
#[path = "hq_report_encoding.rs"]
mod hq_report_encoding;
#[path = "skill_delivery_recurrence.rs"]
mod skill_delivery_recurrence;
#[path = "skill_delivery_state.rs"]
mod skill_delivery_state;
#[path = "skill_bundle_candidates.rs"]
mod skill_bundle_candidates;
#[path = "skill_bundle_manifest.rs"]
mod skill_bundle_manifest;
#[path = "skill_bundle_links.rs"]
mod skill_bundle_links;
#[path = "skill_bundle_target.rs"]
mod skill_bundle_target;
#[path = "skill_bundle_render.rs"]
mod skill_bundle_render;
#[path = "skill_bundle_sources.rs"]
mod skill_bundle_sources;
#[path = "skill_bundle_policy.rs"]
mod skill_bundle_policy;
#[path = "admitted_gate_fold.rs"]
mod admitted_gate_fold;
#[path = "capsule_artifact.rs"]
mod capsule_artifact;
#[path = "capsule_binding.rs"]
mod capsule_binding;
#[path = "capsule_check_cli.rs"]
pub(crate) mod capsule_check_cli;
#[path = "capsule_cli_args.rs"]
mod capsule_cli_args;
#[path = "capsule_refresh_cli.rs"]
pub(crate) mod capsule_refresh_cli;
#[path = "capsule_directory.rs"]
mod capsule_directory;
#[path = "capsule_doc_drift.rs"]
mod capsule_doc_drift;
#[path = "capsule_ledger.rs"]
mod capsule_ledger;
#[path = "capsule_shape.rs"]
mod capsule_shape;
#[path = "capsule_policy.rs"]
mod capsule_policy;
#[path = "capsule_outbound_policy.rs"]
mod capsule_outbound_policy;
#[path = "capsule_state_policy.rs"]
mod capsule_state_policy;
#[path = "capsule_worktree_policy.rs"]
mod capsule_worktree_policy;
#[path = "capsule_workspace_doc_policy.rs"]
mod capsule_workspace_doc_policy;
#[path = "capsule_validation_batch.rs"]
mod capsule_validation_batch;
#[path = "capsule_worktree_signature.rs"]
mod capsule_worktree_signature;
#[path = "incremental_finish_scope.rs"]
mod incremental_finish_scope;

#[path = "workspace_scope_manifest.rs"]
mod workspace_scope_manifest;
#[path = "workspace_project_manifest.rs"]
mod workspace_project_manifest;
#[path = "local_report_text.rs"]
mod local_report_text;
#[path = "org_status_report.rs"]
mod org_status_report;

pub(crate) struct CompletionProcess;

#[path = "doctor_launcher.rs"]
mod doctor_launcher;
#[path = "doctor_memory.rs"]
mod doctor_memory;
#[path = "doctor_node_manifests.rs"]
mod doctor_node_manifests;
#[path = "doctor_permission_count.rs"]
mod doctor_permission_count;
#[path = "doctor_project.rs"]
mod doctor_project;
#[path = "doctor_project_facts.rs"]
mod doctor_project_facts;
#[path = "doctor_report.rs"]
mod doctor_report;
#[path = "verification_coverage.rs"]
mod verification_coverage;

#[path = "pending_publication_settlement.rs"]
pub(super) mod pending_publication_settlement;
#[path = "pending_publication_policy.rs"]
mod pending_publication_policy;
#[path = "preflight_failures.rs"]
mod preflight_failures;
#[path = "structure_diff.rs"]
mod structure_diff;
#[path = "structure_check_policy.rs"]
mod structure_check_policy;
#[path = "structure_block_candidates.rs"]
mod structure_block_candidates;
#[path = "structure_block_findings.rs"]
mod structure_block_findings;
#[path = "structure_block_spans.rs"]
mod structure_block_spans;
#[path = "structure_python_blocks.rs"]
mod structure_python_blocks;
#[path = "structure_style_blocks.rs"]
mod structure_style_blocks;
#[path = "structure_code_blocks.rs"]
mod structure_code_blocks;
#[path = "structure_file_size.rs"]
mod structure_file_size;
#[path = "structure_source_layout.rs"]
mod structure_source_layout;
#[path = "structure_package_roles.rs"]
mod structure_package_roles;
#[path = "structure_owner_findings.rs"]
mod structure_owner_findings;
#[path = "structure_owner_facts.rs"]
mod structure_owner_facts;
#[path = "structure_removal_matching.rs"]
mod structure_removal_matching;
#[path = "structure_removal_inputs.rs"]
mod structure_removal_inputs;
#[path = "structure_removal_analysis.rs"]
mod structure_removal_analysis;
#[path = "structure_removal_redaction.rs"]
mod structure_removal_redaction;
#[path = "structure_move_matching.rs"]
mod structure_move_matching;
#[path = "structure_merge_baseline.rs"]
mod structure_merge_baseline;
#[path = "review_merge_baseline_scan.rs"]
mod review_merge_baseline_scan;
#[path = "review_rules_inputs.rs"]
mod review_rules_inputs;
#[path = "review_scope_inputs.rs"]
mod review_scope_inputs;
#[path = "review_purpose_batch.rs"]
mod review_purpose_batch;
#[path = "review_reuse_snapshot.rs"]
mod review_reuse_snapshot;
#[path = "review_reuse_verify.rs"]
mod review_reuse_verify;
#[path = "review_packet_guard_load.rs"]
mod review_packet_guard_load;
#[path = "review_packet_contracts_plan.rs"]
mod review_packet_contracts_plan;
#[path = "review_packet_context_plan.rs"]
mod review_packet_context_plan;
#[path = "structure_deletion_selection.rs"]
mod structure_deletion_selection;
#[path = "structure_check_preview.rs"]
mod structure_check_preview;
#[path = "structure_report.rs"]
mod structure_report;
#[path = "structure_action_delta.rs"]
mod structure_action_delta;
#[path = "kotlin_literal_mask.rs"]
mod kotlin_literal_mask;
#[path = "kotlin_compose_bodies.rs"]
mod kotlin_compose_bodies;
#[path = "kotlin_compose_aliases.rs"]
mod kotlin_compose_aliases;
#[path = "kotlin_compose_callbacks.rs"]
mod kotlin_compose_callbacks;
#[path = "kotlin_compose_viewmodels.rs"]
mod kotlin_compose_viewmodels;
#[path = "kotlin_compose_source_findings.rs"]
mod kotlin_compose_source_findings;
#[path = "kotlin_compose_action_findings.rs"]
mod kotlin_compose_action_findings;
#[path = "structure_net_deletions.rs"]
mod structure_net_deletions;
#[path = "structure_source_paths.rs"]
mod structure_source_paths;
#[path = "structure_source_read.rs"]
mod structure_source_read;
#[path = "structure_go_declarations.rs"]
mod structure_go_declarations;
#[path = "structure_ts_text.rs"]
mod structure_ts_text;
#[path = "structure_js_declarations.rs"]
mod structure_js_declarations;
#[path = "structure_kotlin_declarations.rs"]
mod structure_kotlin_declarations;
#[path = "structure_brace_declarations.rs"]
mod structure_brace_declarations;
#[path = "structure_rust_declarations.rs"]
mod structure_rust_declarations;
#[path = "structure_declaration_roles.rs"]
mod structure_declaration_roles;
#[path = "structure_declaration_records.rs"]
mod structure_declaration_records;
#[path = "structure_review_baseline.rs"]
mod structure_review_baseline;
#[path = "structure_unstaged_match.rs"]
mod structure_unstaged_match;
#[path = "structure_diff_acquisition.rs"]
mod structure_diff_acquisition;
#[path = "lesson_compaction_inbox.rs"]
mod lesson_compaction_inbox;
#[path = "lesson_compaction_apply.rs"]
mod lesson_compaction_apply;
#[path = "lesson_compaction_cli.rs"]
pub(crate) mod lesson_compaction_cli;
#[path = "lesson_compaction_merge.rs"]
mod lesson_compaction_merge;
#[path = "lesson_compaction_preview.rs"]
mod lesson_compaction_preview;
#[path = "lesson_compaction_timeline.rs"]
mod lesson_compaction_timeline;
#[path = "lesson_compaction_plan.rs"]
mod lesson_compaction_plan;
#[path = "lesson_compaction_policy.rs"]
mod lesson_compaction_policy;
#[path = "live_web_edit_log.rs"]
pub(crate) mod live_web_edit_log;
#[path = "device_mcp_registration_plan.rs"]
mod device_mcp_registration_plan;
#[path = "device_mcp_ensure.rs"]
mod device_mcp_ensure;
#[path = "device_mcp_registration.rs"]
mod device_mcp_registration;
#[path = "device_mcp_policy.rs"]
mod device_mcp_policy;
#[path = "live_device_report.rs"]
mod live_device_report;
#[path = "live_device_policy.rs"]
mod live_device_policy;
#[path = "mutation_check_policy.rs"]
mod mutation_check_policy;
#[path = "behavior_eval_policy.rs"]
mod behavior_eval_policy;
#[path = "behavior_trace_policy.rs"]
mod behavior_trace_policy;
#[path = "smoke_hook_command.rs"]
mod smoke_hook_command;
#[path = "smoke_suite_outcome.rs"]
mod smoke_suite_outcome;
#[path = "smoke_checks_policy.rs"]
mod smoke_checks_policy;
#[path = "experience_eval_differences.rs"]
mod experience_eval_differences;
#[path = "experience_eval_totals.rs"]
mod experience_eval_totals;
#[path = "experience_eval_policy.rs"]
mod experience_eval_policy;
#[path = "overhead_sample_order.rs"]
mod overhead_sample_order;
#[path = "overhead_tool_ranking.rs"]
mod overhead_tool_ranking;
#[path = "overhead_report_policy.rs"]
mod overhead_report_policy;
#[path = "page_verify_policy.rs"]
mod page_verify_policy;
#[path = "judge_archive_layouts.rs"]
mod judge_archive_layouts;
#[path = "judge_service_envelope.rs"]
mod judge_service_envelope;
#[path = "judge_service_policy.rs"]
mod judge_service_policy;
#[path = "figma_fallback_assets.rs"]
mod figma_fallback_assets;
#[path = "figma_asset_bindings.rs"]
mod figma_asset_bindings;
#[path = "figma_handoff_policy.rs"]
mod figma_handoff_policy;
#[path = "figma_smoke_frames.rs"]
mod figma_smoke_frames;
#[path = "figma_smoke_receipt.rs"]
mod figma_smoke_receipt;
#[path = "figma_live_smoke_policy.rs"]
mod figma_live_smoke_policy;
#[path = "figma_validate_policy.rs"]
mod figma_validate_policy;
#[path = "android_manifest_inventory.rs"]
mod android_manifest_inventory;
#[path = "android_manifest_output.rs"]
mod android_manifest_output;
#[path = "android_manifest_policy.rs"]
mod android_manifest_policy;
#[path = "react_rn_manifest_policy.rs"]
mod react_rn_manifest_policy;
#[path = "codex_statusline_policy.rs"]
mod codex_statusline_policy;
#[path = "build_runtime_policy.rs"]
mod build_runtime_policy;
#[path = "statusline_output.rs"]
mod statusline_output;
#[path = "agy_statusline_draw.rs"]
mod agy_statusline_draw;
#[path = "agy_statusline_policy.rs"]
mod agy_statusline_policy;
#[path = "claude_statusline_policy.rs"]
mod claude_statusline_policy;
#[path = "claude_statusline_quota.rs"]
mod claude_statusline_quota;
#[path = "live_web_edit_hook.rs"]
mod live_web_edit_hook;
#[path = "project_relative_path.rs"]
pub(crate) mod project_relative_path;
#[path = "bounded_glob.rs"]
mod bounded_glob;
#[path = "scope_firewall_verdicts.rs"]
mod scope_firewall_verdicts;
#[path = "sub_run_worker_header.rs"]
mod sub_run_worker_header;
#[path = "sub_run_worker_guidance.rs"]
mod sub_run_worker_guidance;
#[path = "sub_run_preflight.rs"]
mod sub_run_preflight;
#[path = "codex_stop_context.rs"]
mod codex_stop_context;
#[path = "codex_stop_verdict.rs"]
mod codex_stop_verdict;
#[path = "claude_stop_context.rs"]
mod claude_stop_context;
#[path = "claude_stop_continuation.rs"]
mod claude_stop_continuation;
#[path = "agy_pretool_response.rs"]
mod agy_pretool_response;
#[path = "agy_stop_request.rs"]
mod agy_stop_request;
#[path = "agy_delivery_order.rs"]
mod agy_delivery_order;
#[path = "agy_delivery_reuse.rs"]
mod agy_delivery_reuse;
#[path = "agy_invocation_context.rs"]
mod agy_invocation_context;
#[path = "agy_inflight.rs"]
mod agy_inflight;
#[path = "loop_budget.rs"]
mod loop_budget;
#[path = "loop_enrollment_config.rs"]
mod loop_enrollment_config;
#[path = "loop_input_paths.rs"]
mod loop_input_paths;
#[path = "loop_input_verification.rs"]
mod loop_input_verification;
#[path = "loop_candidate_acceptance.rs"]
mod loop_candidate_acceptance;
#[path = "loop_frozen_selection.rs"]
mod loop_frozen_selection;
#[path = "loop_lifecycle_policy.rs"]
mod loop_lifecycle_policy;
#[path = "discovery_cli_options.rs"]
mod discovery_cli_options;
#[path = "discovery_cli_roots.rs"]
mod discovery_cli_roots;
#[path = "discovery_policy_probe.rs"]
mod discovery_policy_probe;
#[path = "unittest_discovery_validation.rs"]
mod unittest_discovery_validation;
#[path = "unittest_named_validation.rs"]
mod unittest_named_validation;
#[path = "loop_scan_consistency.rs"]
mod loop_scan_consistency;
#[path = "repair_command_eligibility.rs"]
mod repair_command_eligibility;
#[path = "observed_test_history.rs"]
mod observed_test_history;
#[path = "observed_test_shell_chain.rs"]
mod observed_test_shell_chain;
#[path = "repair_target_owner.rs"]
mod repair_target_owner;
#[path = "active_verify_batch.rs"]
mod active_verify_batch;
#[path = "evidence_reference_freshness.rs"]
mod evidence_reference_freshness;
#[path = "loop_unittest_observation.rs"]
mod loop_unittest_observation;
#[path = "loop_verdict.rs"]
mod loop_verdict;
#[path = "maintenance_report.rs"]
mod maintenance_report;
#[path = "maintenance_projects.rs"]
mod maintenance_projects;
#[path = "maintenance_owner.rs"]
mod maintenance_owner;
#[path = "maintenance_retention.rs"]
mod maintenance_retention;
#[path = "runs_prune_policy.rs"]
mod runs_prune_policy;
#[path = "maintenance_policy.rs"]
mod maintenance_policy;
#[path = "maintenance_registry_policy.rs"]
mod maintenance_registry_policy;
#[path = "maintenance_skill_retention_policy.rs"]
mod maintenance_skill_retention_policy;
#[path = "maintenance_delivery_retention_policy.rs"]
mod maintenance_delivery_retention_policy;
#[path = "maintenance_scheduler_policy.rs"]
mod maintenance_scheduler_policy;
#[path = "scheduler_recovery.rs"]
mod scheduler_recovery;
#[path = "watchdog_policy_probe.rs"]
mod watchdog_policy_probe;
#[path = "watchdog_cli_health_policy.rs"]
mod watchdog_cli_health_policy;
#[path = "watchdog_owner_policy.rs"]
mod watchdog_owner_policy;
#[path = "watchdog_ipc_policy.rs"]
mod watchdog_ipc_policy;
#[path = "watchdog_scheduler_state_policy.rs"]
mod watchdog_scheduler_state_policy;
#[path = "grok_hook_policy.rs"]
mod grok_hook_policy;
#[path = "grok_pretool_fields.rs"]
mod grok_pretool_fields;
#[path = "grok_statusline_policy.rs"]
mod grok_statusline_policy;
#[path = "grok_statusline_setup_policy.rs"]
mod grok_statusline_setup_policy;
#[path = "continuation_edit_identity.rs"]
mod continuation_edit_identity;
#[path = "continuation_hook_policy.rs"]
mod continuation_hook_policy;
#[path = "codex_pretool_auto_start.rs"]
mod codex_pretool_auto_start;
#[path = "codex_pretool_policy.rs"]
mod codex_pretool_policy;
#[path = "pretool_worktree_policy.rs"]
mod pretool_worktree_policy;
#[path = "pretool_publication_policy.rs"]
mod pretool_publication_policy;
#[path = "pretool_finish_readiness_policy.rs"]
mod pretool_finish_readiness_policy;
#[path = "pretool_bash_git_policy.rs"]
mod pretool_bash_git_policy;
#[path = "pretool_bash_syntax_policy.rs"]
mod pretool_bash_syntax_policy;
#[path = "pretool_bash_readonly_policy.rs"]
mod pretool_bash_readonly_policy;
#[path = "claude_prompt_policy.rs"]
mod claude_prompt_policy;
#[path = "claude_prompt_siblings.rs"]
mod claude_prompt_siblings;
#[path = "claude_prompt_delivery.rs"]
mod claude_prompt_delivery;
#[path = "muse_hook_policy.rs"]
mod muse_hook_policy;
#[path = "lab_worker_eligibility.rs"]
mod lab_worker_eligibility;
#[path = "lab_worker_launch.rs"]
mod lab_worker_launch;
#[path = "lab_worker_wait.rs"]
mod lab_worker_wait;
#[path = "lab_worker_policy.rs"]
mod lab_worker_policy;
#[path = "bg_worker_policy.rs"]
mod bg_worker_policy;
#[path = "bg_worker_failure.rs"]
mod bg_worker_failure;
#[path = "bg_worker_resume.rs"]
mod bg_worker_resume;
#[path = "bg_worker_start.rs"]
mod bg_worker_start;
#[path = "shell_run_policy.rs"]
mod shell_run_policy;
#[path = "shell_run_stop.rs"]
mod shell_run_stop;
#[path = "os_status_policy.rs"]
mod os_status_policy;
#[path = "os_status_adapter_catalog.rs"]
mod os_status_adapter_catalog;
#[path = "os_status_long_runs.rs"]
mod os_status_long_runs;
#[path = "os_status_cli_policy.rs"]
mod os_status_cli_policy;
#[path = "os_status_goal_usage_policy.rs"]
mod os_status_goal_usage_policy;
#[path = "os_status_trend_helpers.rs"]
mod os_status_trend_helpers;
#[path = "research_triage_policy.rs"]
mod research_triage_policy;
#[path = "memory_recall_window.rs"]
mod memory_recall_window;
#[path = "memory_scope_admission.rs"]
mod memory_scope_admission;
#[path = "memory_scoped_recall.rs"]
mod memory_scoped_recall;
#[path = "project_memory_policy.rs"]
mod project_memory_policy;
#[path = "work_cards_policy.rs"]
mod work_cards_policy;
#[path = "watchdog_worker_routes.rs"]
mod watchdog_worker_routes;
#[path = "watchdog_requeue_target.rs"]
mod watchdog_requeue_target;
#[path = "work_cards_lifecycle_policy.rs"]
mod work_cards_lifecycle_policy;
#[path = "work_cards_liveness_plan.rs"]
mod work_cards_liveness_plan;
#[path = "work_cards_partition.rs"]
mod work_cards_partition;
#[path = "work_cards_read_plan.rs"]
mod work_cards_read_plan;
#[path = "work_cards_resume_policy.rs"]
mod work_cards_resume_policy;
#[path = "next_action_policy.rs"]
mod next_action_policy;
#[path = "next_action_cli_gate_policy.rs"]
mod next_action_cli_gate_policy;
#[path = "next_runtime_identity_policy.rs"]
mod next_runtime_identity_policy;
#[path = "next_owned_evidence.rs"]
mod next_owned_evidence;
#[path = "next_binding_coverage.rs"]
mod next_binding_coverage;
#[path = "next_session_resolution_policy.rs"]
mod next_session_resolution_policy;
#[path = "review_packet_diff_runs.rs"]
mod review_packet_diff_runs;
#[path = "review_packet_priority.rs"]
mod review_packet_priority;
#[path = "review_packet_nested.rs"]
mod review_packet_nested;
#[path = "review_packet_policy.rs"]
mod review_packet_policy;
#[path = "mailbox_policy_probe.rs"]
mod mailbox_policy_probe;
#[path = "mailbox_task_binding_policy.rs"]
mod mailbox_task_binding_policy;
#[path = "mailbox_store_validation.rs"]
mod mailbox_store_validation;
#[path = "mailbox_delivery_claim_policy.rs"]
mod mailbox_delivery_claim_policy;
#[path = "mailbox_hook_policy.rs"]
mod mailbox_hook_policy;
#[path = "setup_hooks_policy.rs"]
mod setup_hooks_policy;
#[path = "setup_result_report.rs"]
mod setup_result_report;
#[path = "stable_launcher_preview.rs"]
mod stable_launcher_preview;
#[path = "stable_launcher_status.rs"]
mod stable_launcher_status;
#[path = "stable_launcher_policy.rs"]
mod stable_launcher_policy;
#[path = "stable_launcher_alias_policy.rs"]
mod stable_launcher_alias_policy;
#[path = "status_trends.rs"]
mod status_trends;
#[path = "status_trend_windows.rs"]
mod status_trend_windows;
#[path = "status_trend_sqlite.rs"]
mod status_trend_sqlite;
#[path = "status_trend_projects.rs"]
pub(crate) mod status_trend_projects;
#[path = "status_trend_pipeline.rs"]
pub(crate) mod status_trend_pipeline;
#[path = "status_trend_snapshot.rs"]
mod status_trend_snapshot;
#[path = "status_trend_route.rs"]
mod status_trend_route;
#[path = "status_trend_binding.rs"]
mod status_trend_binding;
#[path = "status_trend_metadata.rs"]
mod status_trend_metadata;
#[path = "status_trend_stamp.rs"]
mod status_trend_stamp;
#[path = "status_trend_run_files.rs"]
mod status_trend_run_files;
use self::status_trend_run_files::read as trend_files;
#[path = "path_claim_scan.rs"]
pub(crate) mod path_claim_scan;
#[path = "path_claim_wait.rs"]
mod path_claim_wait;
#[path = "path_claim_release.rs"]
pub(crate) mod path_claim_release;
#[path = "path_claim_filename.rs"]
mod path_claim_filename;
#[path = "path_claim_write.rs"]
mod path_claim_write;
#[path = "path_claim_policy.rs"]
mod path_claim_policy;

#[path = "exhaustive_scope.rs"]
mod exhaustive_scope;
#[path = "exhaustive_record_policy.rs"]
mod exhaustive_record_policy;
#[path = "review_attestation_policy.rs"]
mod review_attestation_policy;
#[path = "review_findings_normalize.rs"]
mod review_findings_normalize;
#[path = "review_commit_range_policy.rs"]
mod review_commit_range_policy;
#[path = "review_generated_attrs.rs"]
mod review_generated_attrs;
#[path = "review_integration_reuse.rs"]
mod review_integration_reuse;
#[path = "review_doc_reference_scan.rs"]
mod review_doc_reference_scan;
#[path = "review_boundary_policy.rs"]
mod review_boundary_policy;
#[path = "review_journal_state.rs"]
mod review_journal_state;
#[path = "review_acp_protocol.rs"]
mod review_acp_protocol;
#[path = "review_acp_policy.rs"]
mod review_acp_policy;
#[path = "review_acp_cancel.rs"]
mod review_acp_cancel;
#[path = "review_acp_requests.rs"]
mod review_acp_requests;
#[path = "review_hook_policy.rs"]
mod review_hook_policy;
#[path = "review_hook_details.rs"]
mod review_hook_details;
#[path = "review_structure_policy.rs"]
mod review_structure_policy;
#[path = "review_structure_path_policy.rs"]
mod review_structure_path_policy;
#[path = "review_structure_advisory.rs"]
mod review_structure_advisory;
#[path = "review_subject_policy.rs"]
mod review_subject_policy;
#[path = "unittest_selection_encode.rs"]
mod unittest_selection_encode;
#[path = "unittest_result_policy.rs"]
mod unittest_result_policy;
#[path = "verification_target_resolve.rs"]
mod verification_target_resolve;
#[path = "verification_target_change.rs"]
mod verification_target_change;
#[path = "verification_hook_receipt.rs"]
mod verification_hook_receipt;
#[path = "verification_receipt_binding.rs"]
mod verification_receipt_binding;
#[path = "dispatch_verification_assess.rs"]
mod dispatch_verification_assess;
#[path = "repair_receipt_validation.rs"]
mod repair_receipt_validation;

impl CompletionProcess {
    fn checkout_field(operation: &str, payload: &Value) -> Option<Value> {
        use moru_checkout_identity::CheckoutIdentity;

        let fields = payload.as_object()?;
        let root = fields.get("root")?.as_str()?;
        if fields.len() != 1 || !root.starts_with('/') || root.contains('\0') {
            return None;
        }
        match operation {
            "checkout-common-dir" => Some(json!({"value": CheckoutIdentity::common_dir(root).ok()?})),
            "checkout-current-branch" => Some(json!({"value": CheckoutIdentity::branch(root).ok()?})),
            _ => None,
        }
    }

    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        if args.len() != 2 {
            return 125;
        }
        let Some(root) = CallbackGuard::root(launcher, "completion-probe") else {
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
        if args[1] == "capsule-identities" {
            return Self::respond(RouteIdentity::probe(&bytes));
        }
        if args[1] == "codex-operator-review-prepare" {
            return Self::respond(codex_operator_review::CodexOperatorReview::prepare(&bytes));
        }
        if args[1] == "loop-state-encode" {
            return Self::write_encoded(crate::loop_status::LoopStatus::encode_persisted(&bytes));
        }
        let Ok(payload) = serde_json::from_slice::<Value>(&bytes) else {
            return 125;
        };
        if args[1] == "review-attestation-binding" {
            return Self::respond(crate::review_attestation_binding::probe(&payload));
        }
        if args[1] == "org-status-report" {
            return Self::respond(org_status_report::org_status(&payload));
        }
        if args[1] == "agent-entry-report" {
            return Self::respond(local_report_text::agent_entry(&payload));
        }
        if args[1] == "workspace-scope-manifest" {
            return Self::respond(workspace_scope_manifest::compose(&payload));
        }
        if args[1] == "workspace-project-manifest" {
            return Self::respond(workspace_project_manifest::compose(payload));
        }
        if args[1] == "hq-decision-cli" {
            return match hq_decision_cli::run(&payload) {
                Some(Ok(result)) => Self::respond(Some(result)),
                Some(Err(_)) => 1,
                None => 125,
            };
        }
        if args[1] == "hq-report-replace" {
            return match hq_report_replace::replace(&payload) {
                Some(Ok(receipt)) => Self::respond(Some(receipt)),
                Some(Err(_)) => 1,
                None => 125,
            };
        }
        if args[1] == "live-web-edit-hook" {
            return match live_web_edit_hook::LiveWebEditHook::record(&payload) {
                Some(Ok(receipt)) => Self::respond(Some(receipt)),
                Some(Err(_)) => 1,
                None => 125,
            };
        }
        if args[1] == "path-claim-expire" {
            return match path_claim_release::PathClaimRelease::expire(&payload) {
                Some(Ok(line)) => Self::respond(Some(json!({"line": line}))),
                Some(Err(_)) => 1,
                None => 125,
            };
        }
        if args[1] == "path-claim-expire-batch" {
            return match path_claim_release::PathClaimRelease::expire_batch(&payload) {
                Some(Ok(receipt)) => Self::respond(Some(receipt)),
                Some(Err(_)) => 1,
                None => 125,
            };
        }
        if args[1] == "path-claim-release" {
            return match path_claim_release::PathClaimRelease::release(&payload) {
                Some(Ok(())) => Self::respond(Some(json!({"handled": true}))),
                Some(Err(_)) => 1,
                None => 125,
            };
        }
        if args[1] == "lesson-compaction-apply" {
            return match lesson_compaction_apply::LessonCompactionApply::apply(&payload) {
                Some(Ok(written)) => Self::respond(Some(json!({"written": written}))),
                Some(Err(_)) => 1,
                None => 125,
            };
        }
        if args[1] == "lesson-compaction-write-batch" {
            return match lesson_compaction_apply::LessonCompactionApply::batch(&payload) {
                Some(Ok(receipt)) => Self::respond(Some(receipt)),
                Some(Err(_)) => 1,
                None => 125,
            };
        }
        if args[1] == "lesson-compaction-mark-stale" {
            return match lesson_compaction_apply::LessonCompactionApply::mark_stale(&payload) {
                Some(Ok(marked)) => Self::respond(Some(json!({"marked": marked}))),
                Some(Err(_)) => 1,
                None => 125,
            };
        }
        if args[1] == "path-claim-release-selected" {
            return match path_claim_release::PathClaimRelease::release_selected(&payload) {
                Some(Ok(receipt)) => Self::respond(Some(receipt)),
                Some(Err(_)) => 1,
                None => 125,
            };
        }
        if args[1] == "path-claim-write" {
            return match path_claim_write::PathClaimWrite::write(&payload) {
                Some(Ok(written)) => Self::respond(Some(json!({"written": written}))),
                Some(Err(_)) => 1,
                None => 125,
            };
        }
        if args[1] == "path-claim-write-batch" {
            return match path_claim_write::PathClaimWrite::batch(&payload) {
                Some(Ok(receipt)) => Self::respond(Some(receipt)),
                Some(Err(_)) => 1,
                None => 125,
            };
        }
        if args[1] == "live-web-edit-append" {
            return match live_web_edit_log::LiveWebEditLog::append(&payload) {
                Some(Ok(receipt)) => Self::respond(Some(receipt)),
                Some(Err(_)) => 1,
                None => 125,
            };
        }
        if args[1] == "live-web-edit-record" {
            return match live_web_edit_log::LiveWebEditLog::record(&payload) {
                Some(Ok(receipt)) => Self::respond(Some(receipt)),
                Some(Err(_)) => 1,
                None => 125,
            };
        }
        if args[1] == "pending-publication-encode" {
            return Self::write_encoded(PendingPublicationReceipt::encode(payload));
        }
        if args[1] == "review-journal-update" {
            return match review_journal_state::ReviewJournalState::update(&payload) {
                Some(Ok(receipt)) => Self::respond(Some(receipt)),
                Some(Err(_)) => 1,
                None => 125,
            };
        }
        let result = match args[1].to_str() {
            Some(
                operation @ ("input-normalizer-intent-slug"
                | "input-normalizer-decision-source-alias"),
            ) => agent_input_normalizer::probe(operation, &payload),
            Some(
                operation @ ("page-verify-basic-results"
                | "page-verify-basic-round"
                | "page-verify-floor-results"
                | "page-verify-normalize-verdicts"
                | "page-verify-settle-input-items"
                | "page-verify-combine-verdicts"
                | "page-verify-citation-flags"
                | "page-verify-blocking-flags"
                | "page-verify-screenshot-sample"
                | "page-verify-evidence-view"
                | "page-verify-timeline-text"
                | "page-verify-code-citation-flags"
                | "page-verify-checklist-items"
                | "page-verify-observer-error"
                | "page-verify-failure-lines"
                | "page-verify-menu-coverage"
                | "page-verify-pointer-occlusion"
                | "page-verify-unverified-plan"
                | "page-verify-effect-summary"
                | "page-verify-source-packet"
                | "page-verify-step-text"
                | "page-verify-result-table"),
            ) => crate::page_verify_offline::probe(operation, &payload),
            Some("page-verify-answers") => page_verify_answers::probe(&payload),
            Some("page-verify-output") => page_verify_output::probe(&payload),
            Some("page-verify-shell-scope") => page_verify_scope::probe(&payload),
            Some("page-verify-project-fingerprint") => page_verify_fingerprint::probe(&payload),
            Some(
                operation @ ("grok-session-totals"
                | "grok-statusline-batch"
                | "grok-cached-windows"
                | "grok-window-display"
                | "grok-limit-marker"
                | "grok-setup-keep-statusline"
                | "grok-setup-table-conflict"),
            ) => crate::grok_offline_decisions::probe(operation, &payload),
            Some(
                operation @ ("marketing-funnel-stage"
                | "marketing-bot-score"
                | "marketing-copy-claims"
                | "marketing-profile-ledger"
                | "marketing-keyword-templates"),
            ) => marketing_decisions::probe(operation, &payload),
            Some("marketing-stage-advice") => marketing_stage_advice::plan(&payload),
            Some(
                operation @ ("marketing-cli-parse"
                | "marketing-keyword-table"
                | "marketing-diagnosis-policy"
                | "marketing-allocation-policy"
                | "marketing-report-policy"),
            ) => marketing_policy::MarketingPolicy::probe(operation, &payload),
            Some(
                operation @ ("exhaustive-worktree-porcelain"
                | "exhaustive-merged-branches"
                | "exhaustive-manifest-batch"),
            ) => exhaustive_scope::decide(operation, &payload),
            Some(
                operation @ ("exhaustive-request-classify"
                | "exhaustive-reconcile-manifest"
                | "exhaustive-completion-report"
                | "exhaustive-record-policy"),
            ) => exhaustive_record_policy::ExhaustiveRecordPolicy::probe(operation, &payload),
            Some("exhaustive-branch-candidates") => exhaustive_branch_candidates::select(&payload),
            Some("exhaustive-remaining-plan") => exhaustive_remaining_plan::plan(&payload),
            Some("app-worker-available") => app_worker_availability::availability(&payload),
            Some("app-worker-start-result") => app_worker_start_result::project(&payload),
            Some("app-worker-cli-response") => app_worker_response::project(&payload),
            Some(
                operation @ ("app-worker-validate-start"
                | "app-worker-plan-command"
                | "app-worker-parse-output"
                | "app-worker-pick-id"),
            ) => app_worker_policy::AppWorkerPolicy::probe(operation, &payload),
            Some("managed-worker-launcher") => managed_worker_launch::launcher(&payload),
            Some("managed-worker-raw-cli") => managed_worker_raw_cli::raw_cli(&payload),
            Some(operation @ ("dispatch-packet-status" | "dispatch-recovery-message")) => {
                dispatch_result_projection::project(operation, &payload)
            }
            Some("dispatch-preview-summary") => {
                dispatch_result_projection::project("dispatch-preview-summary", &payload)
            }
            Some("dispatch-guardian-launch-plan") => dispatch_guardian_launch::plan(&payload),
            Some(
                operation @ ("dispatch-guardian-profile-validate"
                | "dispatch-guardian-ownership-check"
                | "dispatch-guardian-outcome-classify"
                | "dispatch-guardian-replay-check"),
            ) => dispatch_guardian_policy::DispatchGuardianPolicy::probe(operation, &payload),
            Some("dispatch-launch-evidence") => dispatch_launch_evidence::plan(&payload),
            Some(
                operation @ ("dispatch-launch-admit"
                | "dispatch-worker-env"
                | "dispatch-retry-decision"
                | "dispatch-cli-isolation"),
            ) => dispatch_launch_policy::DispatchLaunchPolicy::probe(operation, &payload),
            Some("dispatch-packet-decision") => dispatch_packet_decision::decide(&payload),
            Some("dispatch-launch-outputs") => dispatch_launch_outputs::project(&payload),
            Some("dispatch-plan-validate") => dispatch_plan::validate(&payload),
            Some(
                operation @ ("dispatch-select-work-kind"
                | "dispatch-capability-validate"
                | "dispatch-parent-route-reuse"
                | "dispatch-manifest-validate"),
            ) => workflow_dispatch_policy::WorkflowDispatchPolicy::probe(operation, &payload),
            Some("dispatch-manifest-argv") => dispatch_manifest_argv::prefix(&payload),
            Some("dispatch-verification-classify") => dispatch_verification_probe::classify(&payload),
            Some("dispatch-verification-spec") => dispatch_verification_spec::spec(&payload),
            Some(operation @ ("dispatch-verification-plan" | "dispatch-verification-verdict")) => {
                dispatch_verification_assess::evaluate(operation, &payload)
            }
            Some("parallel-plan-validate") => parallel_plan_validation::validate(&payload),
            Some("route-policy-batch") => route_policy_batch::validate(&payload),
            Some(operation @ ("runtime-adapter-validate" | "runtime-adapter-catalog-validate")) => {
                runtime_adapter_validation::evaluate(operation, &payload)
            }
            Some("finish-ambiguity-evidence") => finish_evidence_phrases::missing(&payload, 1),
            Some("finish-alignment-evidence") => finish_evidence_phrases::missing(&payload, 4),
            Some("finish-gate-guard-validate") => finish_gate_guard_rules::FinishGateGuardRules::evaluate(&payload),
            Some("finish-gate-doc-validate") => finish_gate_doc_rules::FinishGateDocRules::evaluate(&payload),
            Some("finish-gate-learning-validate") => finish_gate_learning_rules::FinishGateLearningRules::evaluate(&payload),
            Some("finish-gate-policy-batch") => finish_gate_policy_batch::FinishGatePolicyBatch::evaluate(&payload),
            Some("finish-retrospective-default-plan") => finish_retrospective_default_policy::FinishRetrospectiveDefaultPolicy::evaluate(&payload),
            Some("finish-status-early") => finish_status_early::project(&payload),
            Some("finish-status-project") => {
                finish_status_projection::FinishStatusProjection::project(&payload)
            }
            Some("finish-status-read") => finish_status_read_probe::FinishStatusReadProbe::read(&payload),
            Some(
                operation @ ("finish-status-cli-parse"
                | "finish-status-select-run"
                | "finish-status-classify"),
            ) => finish_status_policy::FinishStatusPolicy::probe(operation, &payload),
            Some("finish-exempt-route") => finish_exempt_route::probe(&payload),
            Some("finish-pending-verification") => finish_pending_verification::probe(&payload),
            Some("finish-skill-followup") => finish_skill_followup::probe(&payload),
            Some("finish-failure-plan") => finish_failure_plan::probe(&payload),
            Some("finish-drift-receipts") => finish_drift_receipts::probe(&payload),
            Some("finish-review-freshness") => finish_review_freshness::probe(&payload),
            Some("finish-gate-evidence") => finish_gate_evidence::validate(&payload),
            Some("finish-doc-gate-validate") => finish_doc_gate_validator::validate(&payload),
            Some("finish-test-gate-validate") => finish_test_gate_validator::validate(&payload),
            Some(operation @ ("finish-doc-target-check" | "finish-doc-required-updates")) => {
                finish_documentation::FinishDocumentation::probe(operation, &payload)
            }
            Some("finish-context-nudge") => {
                finish_context_nudge::FinishContextNudge::evaluate(&payload)
            }
            Some(
                operation @ ("finish-final-plan"
                | "finish-final-signals"
                | "finish-non-git-audit-report"
                | "finish-review-validation-record"),
            ) => finish_final_checks::FinishFinalChecks::probe(operation, &payload),
            Some(
                operation @ ("finish-request-intake-check"
                | "finish-grill-me-check"
                | "finish-readonly-and-vibeguard"
                | "finish-reconcile-signals"
                | "finish-gate-bindings-check"),
            ) => finish_check_steps::FinishCheckSteps::probe(operation, &payload),
            Some("gate-record-template") => {
                gate_record_template::GateRecordTemplate::probe(&payload)
            }
            Some("hook-review-prerequisites") => hook_review_prerequisites::select(&payload),
            Some("hook-closeout-gates") => hook_closeout_gates::select(&payload),
            Some("hook-gate-field-summary") => hook_gate_field_summary::render(&payload),
            Some("hook-gate-validation") => hook_gate_validation::routes(&payload),
            Some("hook-preflight-options") => {
                hook_preflight_options::HookPreflightOptions::probe(&payload)
            }
            Some("hook-gate-records") => hook_gate_records::HookGateRecords::probe(&payload),
            Some(
                operation @ ("hook-failure-policy"
                | "hook-worker-boundary"
                | "hook-validate-args"
                | "hook-compact-start-effects"),
            ) => hook_lifecycle_policy::HookLifecyclePolicy::probe(operation, &payload),
            Some("hook-transfer-cancel-policy") => {
                hook_transfer_cancel_policy::HookTransferCancelPolicy::probe(
                    "hook-transfer-cancel-policy",
                    &payload,
                )
            }
            Some("hook-resume-policy") => {
                hook_resume_policy::HookResumePolicy::probe("hook-resume-policy", &payload)
            }
            Some("hook-checkpoint-policy") => {
                hook_checkpoint_policy::HookCheckpointPolicy::probe(
                    "hook-checkpoint-policy",
                    &payload,
                )
            }
            Some("hq-archive-subrequest-links") => hq_archive_subrequest_links::plan(&payload),
            Some("hq-archive-subrequest-groups") => {
                hq_archive_subrequests::SubrequestGroups::plan(&payload)
            }
            Some("hq-archive-closure") => hq_archive_closure::witness(&payload),
            Some(
                operation @ ("hq-archive-cli-validate"
                | "hq-archive-classify-eligibility"
                | "hq-archive-index-plan"
                | "hq-archive-project-report"),
            ) => hq_archive_policy::HqArchivePolicy::probe(operation, &payload),
            Some("hq-delegation-status") => hq_delegation_status::select(&payload),
            Some("hq-lead-wait-observe") => hq_lead_wait_observe::observe(&payload),
            Some(operation @ ("skill-curator-latest-gaps" | "skill-curator-recurrence")) => {
                skill_curator_probe::project(operation, &payload)
            }
            Some(
                operation @ ("skill-history-first"
                | "skill-history-current"
                | "skill-history-order"
                | "skill-history-count"
                | "skill-history-curate"
                | "skill-history-newest"
                | "skill-history-expired"
                | "skill-history-retained"),
            ) => skill_history::read(operation, &payload),
            Some("lesson-repair-selection") => lesson_repair_selection::select(&payload),
            Some("skill-backlog-summary") => skill_backlog::SkillBacklog::summary(&payload),
            Some("retire-archives-preview-batches") => retire_archive_batches::plan(&payload),
            Some("retire-archives-discard") => retire_archive_discard::classify(&payload),
            Some("checkout-retirement") => checkout_retirement::inspect(&payload),
            Some(
                operation @ ("retire-archives-cli-validate"
                | "retire-archives-classify-item"
                | "retire-archives-runtime-proof"
                | "retire-archives-project-report"),
            ) => retire_archives_policy::RetireArchivesPolicy::probe(operation, &payload),
            Some("retire-delivery-byte-registration") => {
                retire_delivery_byte_registration::select(&payload)
            }
            Some("retire-delivery-plan") => {
                retire_delivery_plan::RetirementPlan::evaluate(&payload)
            }
            Some(
                operation @ ("retire-delivery-cli-validate"
                | "retire-delivery-validate-target"
                | "retire-delivery-forge-remote-policy"
                | "retire-delivery-registered-checkout"),
            ) => retire_delivery_policy::RetireDeliveryPolicy::probe(operation, &payload),
            Some("aux-worktree-archive-select") => aux_worktree_archive::select(&payload),
            Some("aux-worktree-inspection") => {
                aux_worktree_inspection::AuxWorktreeInspection::evaluate(&payload)
            }
            Some(
                operation @ ("aux-worktree-owner-policy"
                | "aux-worktree-guard-policy"
                | "aux-worktree-cwd-policy"
                | "aux-worktree-cli-policy"),
            ) => aux_worktrees_policy::AuxWorktreesPolicy::probe(operation, &payload),
            Some("context-budget-preview") => context_budget_preview::probe(&payload),
            Some("context-budget-summary") => {
                context_budget_summary::ContextBudgetSummary::probe(&payload)
            }
            Some(
                operation @ ("context-budget-parse-usage"
                | "context-budget-measure"
                | "context-budget-truncate-plan"),
            ) => context_budget_policy::ContextBudgetPolicy::probe(operation, &payload),
            Some("context-bundle-term-weights") => context_bundle_term_weights::plan(&payload),
            Some("context-bundle-selection") => {
                context_bundle_selection::ContextBundleSelection::plan(&payload)
            }
            Some(
                operation @ ("context-bundle-cli-parse"
                | "context-bundle-terms-policy"
                | "context-bundle-budget-policy"
                | "context-bundle-validate-bundle"),
            ) => context_bundle_policy::ContextBundlePolicy::probe(operation, &payload),
            Some("claude-prompt-sibling-index") => claude_prompt_siblings::index(&payload),
            Some("claude-prompt-delivery") => {
                claude_prompt_delivery::ClaudePromptDelivery::plan(&payload)
            }
            Some("claude-prompt-idle") => {
                crate::mailbox_state::Mailboxes::claude_idle(&root, &payload)
            }
            Some(
                operation @ ("claude-prompt-request-policy"
                | "claude-prompt-quota-decision"
                | "claude-prompt-continuity-policy"),
            ) => claude_prompt_policy::ClaudePromptPolicy::probe(operation, &payload),
            Some("muse-gate-failure" | "muse-hook-gate-failure") => {
                muse_gate_failure::MuseGateFailure::envelope(&payload)
            }
            Some(
                operation @ ("muse-hook-pretool-plan"
                | "muse-hook-pretool-verdict"
                | "muse-hook-stop-verdict"),
            ) => muse_hook_policy::MuseHookPolicy::probe(operation, &payload),
            Some(
                operation @ ("mailbox-packet-build"
                | "mailbox-delivery-policy"
                | "mailbox-dedupe-packets"
                | "mailbox-cli-format"),
            ) => mailbox_policy_probe::MailboxPolicyProbe::probe(operation, &payload),
            Some("mailbox-task-binding-policy") => {
                mailbox_task_binding_policy::MailboxTaskBindingPolicy::probe(
                    "mailbox-task-binding-policy",
                    &payload,
                )
            }
            Some("mailbox-store-packet-validate") => {
                mailbox_store_validation::MailboxStoreValidation::probe(
                    "mailbox-store-packet-validate",
                    &payload,
                )
            }
            Some("mailbox-pending-results") => mailbox_pending_results::select(&payload),
            Some("mailbox-status-totals") => mailbox_status_totals::combine(&payload),
            Some("mailbox-delivery-claim-policy") => {
                mailbox_delivery_claim_policy::MailboxDeliveryClaimPolicy::probe(
                    "mailbox-delivery-claim-policy",
                    &payload,
                )
            }
            Some(
                operation @ ("mailbox-hook-cli-policy"
                | "mailbox-hook-output-policy"
                | "mailbox-hook-task-policy"),
            ) => mailbox_hook_policy::MailboxHookPolicy::probe(operation, &payload),
            Some("mailbox-hook-json") => mailbox_hook_json::render(&payload),
            Some("stable-launcher-preview") => stable_launcher_preview::preview(&payload),
            Some("stable-launcher-status") => stable_launcher_status::evaluate(&payload),
            Some(
                operation @ ("stable-launcher-root-guard"
                | "stable-launcher-install-plan"),
            ) => stable_launcher_policy::StableLauncherPolicy::probe(operation, &payload),
            Some("stable-launcher-alias-policy") => {
                stable_launcher_alias_policy::StableLauncherAliasPolicy::probe(
                    "stable-launcher-alias-policy",
                    &payload,
                )
            }
            Some(
                operation @ ("watchdog-cycle-plan"
                | "watchdog-cycle-summary"
                | "watchdog-scheduler-policy"
                | "watchdog-maintenance-roots"),
            ) => watchdog_policy_probe::WatchdogPolicyProbe::probe(operation, &payload),
            Some("watchdog-cli-health-policy") => {
                watchdog_cli_health_policy::WatchdogCliHealthPolicy::probe(&payload)
            }
            Some("watchdog-owner-policy") => {
                watchdog_owner_policy::WatchdogOwnerPolicy::probe(&payload)
            }
            Some("watchdog-worker-routes") => watchdog_worker_routes::project(&payload),
            Some("watchdog-requeue-target") => watchdog_requeue_target::select(&payload),
            Some("watchdog-ipc-policy") => watchdog_ipc_policy::WatchdogIpcPolicy::probe(&payload),
            Some("watchdog-scheduler-state-policy") => {
                watchdog_scheduler_state_policy::WatchdogSchedulerStatePolicy::probe(&payload)
            }
            Some("grok-pretool-fields") => grok_pretool_fields::select(&payload),
            Some(
                operation @ ("grok-hook-tool-map"
                | "grok-hook-event-classify"
                | "grok-hook-verdict-policy"),
            ) => grok_hook_policy::GrokHookPolicy::probe(operation, &payload),
            Some("grok-pretool-response") => grok_pretool_response::compose(&payload),
            Some("grok-refresh-line") => grok_refresh_line::compose(&payload),
            Some("grok-refresh-session") => grok_refresh_session::compose(&payload),
            Some(
                operation @ ("grok-statusline-render-policy"
                | "grok-statusline-segment-policy"),
            ) => grok_statusline_policy::GrokStatuslinePolicy::probe(operation, &payload),
            Some("grok-statusline-setup-plan") => {
                grok_statusline_setup_policy::GrokStatuslineSetupPolicy::probe(
                    "grok-statusline-setup-plan",
                    &payload,
                )
            }
            Some("continuation-edit-identity") => continuation_edit_identity::identity(&payload),
            Some(
                operation @ ("continuation-hook-event"
                | "continuation-unresumed-context"
                | "continuation-resume-brief"),
            ) => continuation_hook_policy::ContinuationHookPolicy::probe(operation, &payload),
            Some("continuation-resume-outcome") => continuation_resume_outcome::plan(&payload),
            Some("codex-transcript-escapes") => codex_transcript_escapes::decode(&payload),
            Some("codex-workdir-selection") => codex_workdir_selection::select(&payload),
            Some("codex-pretool-auto-start") => codex_pretool_auto_start::decide(&payload),
            Some(
                operation @ ("codex-pretool-verdict-shape"
                | "codex-pretool-git-hazard"
                | "codex-pretool-scope-firewall"),
            ) => codex_pretool_policy::CodexPretoolPolicy::probe(operation, &payload),
            Some(
                operation @ ("pretool-worktree-policy-validate"
                | "pretool-worktree-policy-eval"),
            ) => pretool_worktree_policy::PretoolWorktreePolicy::probe(operation, &payload),
            Some("pretool-publication-policy") => {
                pretool_publication_policy::PretoolPublicationPolicy::probe(
                    "pretool-publication-policy",
                    &payload,
                )
            }
            Some("pretool-finish-readiness-policy") => {
                pretool_finish_readiness_policy::PretoolFinishReadinessPolicy::probe(
                    "pretool-finish-readiness-policy",
                    &payload,
                )
            }
            Some("pretool-start-read-only") => claude_start_read_only::classify(&payload),
            Some("pretool-compile-paths") => claude_compile_paths::probe(&payload),
            Some("pretool-bash-git-policy") => {
                pretool_bash_git_policy::PretoolBashGitPolicy::probe(
                    "pretool-bash-git-policy",
                    &payload,
                )
            }
            Some("pretool-bash-syntax-policy") => {
                pretool_bash_syntax_policy::PretoolBashSyntaxPolicy::probe(
                    "pretool-bash-syntax-policy",
                    &payload,
                )
            }
            Some("pretool-bash-readonly-policy") => {
                pretool_bash_readonly_policy::PretoolBashReadonlyPolicy::probe(
                    "pretool-bash-readonly-policy",
                    &payload,
                )
            }
            Some(
                operation @ ("os-status-snapshot-validate"
                | "os-status-goal-schema"
                | "os-status-snapshot-rollup"
                | "os-status-long-run-row"),
            ) => os_status_policy::OsStatusPolicy::probe(operation, &payload),
            Some(operation @ "os-status-cli-policy") => {
                os_status_cli_policy::OsStatusCliPolicy::probe(operation, &payload)
            }
            Some(operation @ "os-status-goal-usage-policy") => {
                os_status_goal_usage_policy::OsStatusGoalUsagePolicy::probe(operation, &payload)
            }
            Some("os-status-adapter-catalog") => os_status_adapter_catalog::project(&payload),
            Some("os-status-long-runs") => os_status_long_runs::project(&payload),
            Some(operation @ "os-status-trend-helpers") => {
                os_status_trend_helpers::OsStatusTrendHelpers::probe(operation, &payload)
            }
            Some("triage-source-ranking") => triage_source_ranking::rank(&payload),
            Some("triage-source-validation") => triage_source_validation::validate(&payload),
            Some(
                operation @ ("triage-cli-policy"
                | "triage-item-gate"
                | "triage-error-classify"
                | "triage-report-assemble"),
            ) => research_triage_policy::ResearchTriagePolicy::probe(operation, &payload),
            Some("memory-recall-window") => memory_recall_window::evaluate(&payload),
            Some("memory-scope-admission") => memory_scope_admission::evaluate(&payload),
            Some("memory-scoped-recall") => memory_scoped_recall::evaluate(&payload),
            Some(
                operation @ ("memory-retire-policy"
                | "memory-cli-guard"
                | "memory-analysis-freshness"
                | "memory-summary-notice"),
            ) => project_memory_policy::ProjectMemoryPolicy::probe(operation, &payload),
            Some(
                operation @ ("work-cards-validate-inputs"
                | "work-cards-stale-state"
                | "work-cards-context-lines"
                | "work-cards-cli-close"),
            ) => work_cards_policy::WorkCardsPolicy::probe(operation, &payload),
            Some(operation @ "work-cards-lifecycle-policy") => {
                work_cards_lifecycle_policy::WorkCardsLifecyclePolicy::probe(operation, &payload)
            }
            Some("work-cards-liveness-plan") => work_cards_liveness_plan::plan(&payload),
            Some("work-cards-partition") => work_cards_partition::plan(&payload),
            Some("work-cards-read-plan") => work_cards_read_plan::plan(&payload),
            Some(operation @ "work-cards-resume-policy") => {
                work_cards_resume_policy::WorkCardsResumePolicy::probe(operation, &payload)
            }
            Some(
                operation @ ("next-action-porcelain-paths"
                | "next-action-no-active"
                | "next-action-step-decision"
                | "next-action-render-markdown"),
            ) => next_action_policy::NextActionPolicy::probe(operation, &payload),
            Some("next-action-cli-gate-policy") => {
                next_action_cli_gate_policy::NextActionCliGatePolicy::probe(&payload)
            }
            Some("next-runtime-identity-policy") => {
                next_runtime_identity_policy::NextRuntimeIdentityPolicy::probe(&payload)
            }
            Some("next-owned-evidence") => next_owned_evidence::select(&payload),
            Some("next-binding-coverage") => next_binding_coverage::evaluate(&payload),
            Some("next-session-resolution-policy") => {
                next_session_resolution_policy::NextSessionResolutionPolicy::probe(&payload)
            }
            Some("review-packet-diff-runs") => review_packet_diff_runs::pack(&payload),
            Some("review-packet-priority") => review_packet_priority::plan(&payload),
            Some("review-packet-nested-lines") => review_packet_nested::select(&payload),
            Some(
                operation @ ("review-packet-validate-inputs"
                | "review-packet-validate-checks"
                | "review-packet-path-guard"
                | "review-packet-cli-error"),
            ) => review_packet_policy::ReviewPacketPolicy::probe(operation, &payload),
            Some(
                operation @ ("codex-operator-review-evaluate" | "codex-operator-review-resolve"),
            ) => codex_operator_review::CodexOperatorReview::probe(operation, &payload),
            Some("codex-operator-input") => codex_operator_input::validate(&payload),
            Some("codex-lookup-recovery") => codex_lookup_recovery::advisory(&payload),
            Some("native-bundle-cli-plan") => native_bundle_cli::plan(&payload),
            Some("native-bundle-member") => native_bundle_member::plan(&payload),
            Some(
                operation @ ("native-bundle-validate-manifest"
                | "native-bundle-pack-plan"
                | "native-bundle-install-plan"),
            ) => native_bundle::NativeBundle::probe(operation, &payload),
            Some(
                operation @ ("agent-entry-target-scope"
                | "agent-entry-runtime-launch"
                | "agent-entry-manifest-assemble"),
            ) => agent_entry_assembly::AgentEntryAssembly::probe(operation, &payload),
            Some("agent-entry-cli-policy") => {
                agent_entry_cli_policy::AgentEntryCliPolicy::probe(&payload)
            }
            Some("agent-entry-source-plan") => agent_entry_source_plan::plan(&payload),
            Some("agent-entry-text-result") => agent_entry_text_result::project(&payload),
            Some("agent-entry-scope-policy") => {
                agent_entry_scope_policy::AgentEntryScopePolicy::probe(&payload)
            }
            Some("agent-entry-discovery-policy") => {
                agent_entry_discovery_policy::AgentEntryDiscoveryPolicy::probe(&payload)
            }
            Some("lab-continuation-task") => lab_continuation_task::select(&payload),
            Some("lab-worker-eligibility") => lab_worker_eligibility::select(&payload),
            Some("lab-worker-wait-action") => lab_worker_wait::select(&payload),
            Some("lab-worker-launch-argv") => lab_worker_launch::plan(&payload),
            Some(
                operation @ ("lab-worker-context-policy"
                | "lab-worker-reuse-rank"
                | "lab-worker-turn-policy"
                | "lab-worker-open-report"),
            ) => lab_worker_policy::LabWorkerPolicy::probe(operation, &payload),
            Some("project-discover-cli-roots") => discovery_cli_roots::plan(&payload),
            Some("bg-worker-runner-failure") => bg_worker_failure::project(&payload),
            Some("bg-worker-resume-turn") => bg_worker_resume::project(&payload),
            Some("bg-worker-start-plan") => bg_worker_start::plan(&payload),
            Some(
                operation @ ("bg-worker-resume-command"
                | "bg-worker-parse-stream"
                | "bg-worker-child-env"
                | "bg-worker-turn-summary"),
            ) => bg_worker_policy::BgWorkerPolicy::probe(operation, &payload),
            Some("shell-wait-outcome") => shell_wait_outcome::classify(&payload),
            Some("shell-run-stop-admission") => shell_run_stop::decide(&payload),
            Some(
                operation @ ("shell-run-label-validate"
                | "shell-run-admission-plan"
                | "shell-run-exit-classify"
                | "shell-run-cli-validate"),
            ) => shell_run_policy::ShellRunPolicy::probe(operation, &payload),
            Some("skill-catalog-canonical") => skill_catalog::SkillCatalog::canonical(&payload),
            Some("skill-catalog-doc-paths") => skill_catalog::SkillCatalog::doc_paths(&payload),
            Some(
                operation @ ("hq-sub-run-status"
                | "hq-sub-run-keep-exclusions"
                | "hq-sub-run-inbox"
                | "hq-sub-run-inbox-show"
                | "hq-sub-run-handoffs"
                | "hq-sub-run-runs-for"),
            ) => {
                hq_sub_run_read::read(operation, &payload)
            }
            Some("sub-run-delivery") => sub_run_delivery::classify(&payload),
            Some("sub-run-queue-health") => sub_run_queue_health::classify(&payload),
            Some("sub-run-stop-policy") => sub_run_stop_policy::decide(&payload),
            Some(
                operation @ ("sub-run-validate-effects"
                | "sub-run-validate-start"
                | "sub-run-followup-policy"
                | "sub-run-intake-discuss"),
            ) => sub_run_policy::SubRunPolicy::probe(operation, &payload),
            Some(operation @ ("checkout-common-dir" | "checkout-current-branch")) => {
                Self::checkout_field(operation, &payload)
            }
            Some("figma-smoke-frames") => crate::figma_process::FigmaProcess::frames(&payload, &root),
            Some("figma-smoke-file-result") => crate::figma_process::FigmaProcess::smoke_file_result(&payload, &root),
            Some("figma-smoke-result") => crate::figma_process::FigmaProcess::smoke_result(&payload, &root),
            Some("figma-smoke-verdict") => crate::figma_process::FigmaProcess::smoke_verdict(&payload, &root),
            Some("figma-smoke-analysis") => crate::figma_process::FigmaProcess::smoke_analysis(&payload, &root),
            Some("figma-summary-schema") => crate::figma_process::FigmaProcess::schema(&payload, &root),
            Some("figma-bundle-prepare") => crate::figma_process::FigmaProcess::bundle_prepare(&payload, &root),
            Some("figma-bundle-manifest") => crate::figma_process::FigmaProcess::bundle_manifest(&payload, &root),
            Some("figma-plan") => crate::figma_process::FigmaProcess::plan(&payload, &root),
            Some("figma-target") => crate::figma_process::FigmaProcess::target(&payload, &root),
            Some("figma-prototype-interactions") => crate::figma_process::FigmaProcess::prototype_interactions(&payload, &root),
            Some("figma-component-catalog") => crate::figma_process::FigmaProcess::component_catalog(&payload, &root),
            Some("figma-component-blueprints") => crate::figma_process::FigmaProcess::component_blueprints(&payload, &root),
            Some("figma-referenced-styles") => crate::figma_process::FigmaProcess::referenced_styles(&payload, &root),
            Some("figma-variables") => crate::figma_process::FigmaProcess::variables(&payload, &root),
            Some("figma-asset-candidates") => crate::figma_process::FigmaProcess::asset_candidates(&payload, &root),
            Some("figma-asset-inventory") => crate::figma_process::FigmaProcess::asset_inventory(&payload, &root),
            Some("figma-layout-metrics") => crate::figma_process::FigmaProcess::layout_metrics(&payload, &root),
            Some("figma-layout-nodes") => crate::figma_process::FigmaProcess::layout_nodes(&payload, &root),
            Some("figma-screen-dimensions") => crate::figma_process::FigmaProcess::screen_dimensions(&payload, &root),
            Some("figma-text-styles") => crate::figma_process::FigmaProcess::text_styles(&payload, &root),
            Some("figma-text-runs") => crate::figma_process::FigmaProcess::text_runs(&payload, &root),
            Some("figma-paint-candidates") => crate::figma_process::FigmaProcess::paint_candidates(&payload, &root),
            Some("figma-visibility-inventory") => crate::figma_process::FigmaProcess::visibility_inventory(&payload, &root),
            Some(operation @ ("figma-named-fill" | "figma-named-text" | "figma-named-effect"
                | "figma-render-group" | "figma-render-fallbacks" | "figma-render-propagate"
                | "figma-nodes-partition" | "figma-render-cap"
                | "figma-flow-admission" | "figma-flow-frontier"
                | "figma-render-response" | "figma-render-warnings" | "figma-frame-eligibility"
                | "figma-style-missing" | "figma-flow-edges" | "figma-bundle-projection")) => crate::figma_process::FigmaProcess::extraction(operation, &payload, &root),
            Some(operation @ ("figma-asset-signature" | "figma-retry-delay" | "figma-render-node-id")) => {
                crate::figma_process::FigmaProcess::prepared_input(operation, &payload, &root)
            }
            Some("figma-flow-tree") => crate::figma_process::FigmaProcess::flow_tree(&payload, &root),
            Some("figma-validate-cli") => crate::figma_process::FigmaProcess::probe(&payload, &root),
            Some("hq-report-run-id") => hq_report_run_id::HqReportRunId::resolve(&payload),
            Some("finish-required-signals") => finish_required_signals::project(&payload),
            Some(
                operation @ ("finish-worker-boundary"
                | "finish-retrospective-decision"
                | "finish-read-only-mode"
                | "finish-no-change-exemption"),
            ) => finish_admission_policy::FinishAdmissionPolicy::probe(operation, &payload),
            Some(
                operation @ ("finish-console-report"
                | "finish-friction-report"
                | "hq-finish-from-signals"),
            ) => finish_report_output::probe(operation, &payload),
            Some("hq-finish-assemble") => hq_report_assembly::assemble(&payload, false),
            Some("hq-decision-assemble") => hq_report_assembly::assemble(&payload, true),
            Some("skill-delivery-recurrence") => skill_delivery_recurrence::classify(&payload),
            Some("skill-delivery-state") => skill_delivery_state::classify(&payload),
            Some("skill-bundle-candidates") => {
                skill_bundle_candidates::LinkCandidates::plan(&payload)
            }
            Some("skill-bundle-manifest") => skill_bundle_manifest::validate(&payload),
            Some("skill-bundle-links") => skill_bundle_links::payload(&payload),
            Some("skill-bundle-render") => skill_bundle_render::render(&payload),
            Some("skill-bundle-sources") => skill_bundle_sources::discover(&payload),
            Some(
                operation @ ("skill-bundle-cli-parse"
                | "skill-bundle-validate-plan"
                | "skill-bundle-report-policy"),
            ) => skill_bundle_policy::SkillBundlePolicy::probe(operation, &payload),
            Some("hq-report-encode") => hq_report_encoding::encode(&payload),
            Some("hq-report-option-budget") => hq_report_option_budget::plan(&payload),
            Some("hq-report-successful-gates") => hq_report_gates::ReportGates::probe(&payload),
            Some(
                operation @ ("hq-report-cli-validate"
                | "hq-report-normalize-fields"
                | "hq-report-overwrite-guard"
                | "hq-report-validate-envelope"),
            ) => hq_report_policy::HqReportPolicy::probe(operation, &payload),
            Some("loop-activity") => loop_activity::project(&payload),
            Some("loop-attempt-totals") => loop_attempt_totals::project(&payload),
            Some("loop-budget") => loop_budget::LoopBudget::decide(&payload),
            Some("loop-enrollment-config") => loop_enrollment_config::validate(&payload),
            Some("loop-unittest-observation") => loop_unittest_observation::verify(&payload),
            Some("loop-input-paths") => loop_input_paths::input_paths(&payload),
            Some("loop-verify-scope") => loop_input_verification::verify(&payload, false),
            Some("loop-verify-restored") => loop_input_verification::verify(&payload, true),
            Some("loop-verify-candidate") => loop_candidate_acceptance::verify(&payload),
            Some("loop-frozen-verifier-selection") => loop_frozen_selection::select(&payload),
            Some(
                operation @ ("loop-cli-policy"
                | "loop-state-transition"
                | "loop-binding-admission"),
            ) => loop_lifecycle_policy::LoopLifecyclePolicy::probe(operation, &payload),
            Some(
                operation @ ("project-discover-normalize-registry"
                | "project-discover-match-name"
                | "project-discover-rank-candidates"
                | "project-discover-format-output"),
            ) => discovery_policy_probe::DiscoveryPolicyProbe::probe(operation, &payload),
            Some("project-discover-cli-options") => {
                discovery_cli_options::project_options(&payload)
            }
            Some("unittest-discovery-validate") => unittest_discovery_validation::validate(&payload),
            Some("unittest-named-validate") => unittest_named_validation::validate(&payload),
            Some("unittest-selection-encode") => unittest_selection_encode::encode(&payload),
            Some("unittest-empty-receipt") => unittest_empty_receipt::project(&payload),
            Some("unittest-run-outcome") => unittest_run_outcome::project(&payload),
            Some(
                operation @ ("unittest-result-cli-validate"
                | "unittest-result-sys-path-filter"
                | "unittest-result-verdict"
                | "unittest-result-bound-report"),
            ) => unittest_result_policy::UnittestResultPolicy::probe(operation, &payload),
            Some("verification-target-resolve") => verification_target_resolve::resolve(&payload),
            Some("verification-target-changed") => verification_target_change::target_changed(&payload),
            Some("verification-hook-receipt-eval") => verification_hook_receipt::evaluate(&payload),
            Some("loop-double-scan-consistency") => loop_scan_consistency::compare(&payload),
            Some("repair-command-eligibility") => repair_command_eligibility::validate(&payload),
            Some("observed-test-shell-chain") => observed_test_shell_chain::classify(&payload),
            Some("observed-test-diagnostic") => observed_test_history::decide(&payload, false),
            Some("observed-test-promotion") => observed_test_history::decide(&payload, true),
            Some("observed-test-claude-record") => observed_test_policy::ObservedTestPolicy::claude_record(&payload),
            Some("observed-test-enforce-plan") => observed_test_policy::ObservedTestPolicy::enforce_plan(&payload),
            Some("repair-target-owner") => repair_target_owner::select(&payload),
            Some("repair-verification-plan") => repair_verification_policy::RepairVerificationPolicy::evaluate(&payload),
            Some("active-verify-batch") => active_verify_batch::plan(&payload),
            Some("next-verification-targets") => crate::next_verification::probe::targets(&payload),
            Some("next-verification-advice") => next_verify_advice_policy::NextVerifyAdvicePolicy::evaluate(&payload),
            Some("evidence-reference-freshness") => evidence_reference_freshness::check(&payload),
            Some("loop-verdict") => loop_verdict::LoopVerdict::decide(&payload),
            Some("maintenance-report") => maintenance_report::render(&payload),
            Some("maintenance-projects") => maintenance_projects::MaintenanceProjects::scan(&payload),
            Some("maintenance-retention") => maintenance_retention::MaintenanceRetention::plan(&payload),
            Some("maintenance-retention-counts") => maintenance_retention::MaintenanceRetention::counts(&payload),
            Some("maintenance-settlement") => maintenance_retention::MaintenanceRetention::expired_runs(&payload),
            Some("maintenance-protected-runs") => maintenance_retention::MaintenanceRetention::protected_runs(&payload),
            Some("maintenance-recover-runs") => maintenance_retention::MaintenanceRetention::recover_runs(&payload),
            Some("runs-prune-finished-order") => runs_prune_finished_order::rank(&payload),
            Some("runs-prune-report-reads") => runs_prune_report_reads::plan(&payload),
            Some(
                operation @ ("runs-prune-cli-parse"
                | "runs-prune-report-format"
                | "runs-prune-classify"
                | "runs-prune-apply-guard"),
            ) => runs_prune_policy::RunsPrunePolicy::probe(operation, &payload),
            Some("maintenance-claim-expiry") => maintenance_claim_expiry::project(&payload),
            Some("maintenance-scan-children") => maintenance_scan_children::select(&payload),
            Some(
                operation @ ("maintenance-cli-validate"
                | "maintenance-retention-options"
                | "maintenance-checkout-sweep-admit"
                | "maintenance-batch-summary"),
            ) => maintenance_policy::MaintenancePolicy::probe(operation, &payload),
            Some("maintenance-registry-policy") => {
                maintenance_registry_policy::MaintenanceRegistryPolicy::probe(&payload)
            }
            Some("maintenance-skill-retention-policy") => {
                maintenance_skill_retention_policy::MaintenanceSkillRetentionPolicy::probe(&payload)
            }
            Some("maintenance-delivery-retention-policy") => {
                maintenance_delivery_retention_policy::MaintenanceDeliveryRetentionPolicy::probe(
                    &payload,
                )
            }
            Some("maintenance-scheduler-policy") => {
                maintenance_scheduler_policy::MaintenanceSchedulerPolicy::probe(&payload)
            }
            Some("scheduler-stale-tasks") => scheduler_recovery::SchedulerRecovery::stale(&payload),
            Some("scheduler-next-attempt") => scheduler_recovery::SchedulerRecovery::next_attempt(&payload),
            Some("setup-hook-retention") => setup_hook_retention::plan(&payload),
            Some(
                operation @ ("setup-cli-plan"
                | "setup-permissions-allow-plan"
                | "setup-codex-rules-plan"
                | "setup-bridge-cleanup-plan"),
            ) => setup_hooks_policy::SetupHooksPolicy::probe(operation, &payload),
            Some("setup-result-report") => setup_result_report::render(&payload),
            Some("status-trend-groups") => status_trends::StatusTrends::summarize(&payload),
            Some("status-trend-windows") => status_trend_windows::TrendWindows::bind(&payload),
            Some("status-trend-db" | "status-trend-db-utc") => status_trend_sqlite::TrendSqlite::read(&payload),
            Some("status-trend-report") => status_trends::StatusTrends::report(&payload),
            Some("status-trend-snapshot") => status_trend_snapshot::snapshot(&payload),
            Some("status-trend-projects") => status_trend_projects::discover(&payload),
            Some("status-trend-metadata") => status_trend_metadata::read(&payload, trend_files),
            Some("status-trend-binding") => status_trend_binding::TrendBinding::bind(&payload),
            Some("status-trend-run-files") => trend_files(&payload),
            Some("structure-diff") => structure_diff::StructureDiff::decode(&payload),
            Some("structure-diff-acquisition") => structure_diff_acquisition::StructureDiffAcquisition::probe(&payload),
            Some("structure-file-size") => structure_file_size::StructureFileSize::batch(&payload),
            Some("structure-removal-matching") => structure_removal_matching::StructureRemovalMatching::compare(&payload),
            Some("structure-removal-inputs") => structure_removal_inputs::StructureRemovalInputs::probe(&payload),
            Some("structure-removal-analysis") => structure_removal_analysis::StructureRemovalAnalysis::probe(&payload),
            Some("device-mcp-registration-plan") => device_mcp_registration_plan::plan(&payload),
            Some("device-mcp-ensure") => device_mcp_ensure::plan(&payload),
            Some("device-mcp-registration") => device_mcp_registration::probe(&payload),
            Some(
                operation @ ("device-mcp-cli-parse"
                | "device-mcp-status-policy"
                | "device-mcp-spec-validate"
                | "device-mcp-install-plan"),
            ) => device_mcp_policy::DeviceMcpPolicy::probe(operation, &payload),
            Some("live-device-status-snapshot") => {
                live_device_report::LiveDeviceReport::status(&payload)
            }
            Some("live-device-check-selection") => {
                live_device_report::LiveDeviceReport::check(&payload)
            }
            Some("live-device-active") => live_device_active::select(&payload),
            Some("live-device-ready-selection") => live_device_ready_selection::select(&payload),
            Some(
                operation @ ("live-device-cli-parse"
                | "live-device-outcome-policy"
                | "live-device-describe-policy"
                | "live-device-arm-policy"),
            ) => live_device_policy::LiveDevicePolicy::probe(operation, &payload),
            Some(
                operation @ ("mutation-check-cli-parse"
                | "mutation-check-summary"
                | "mutation-check-validate-spec"
                | "mutation-check-plan-apply"
                | "mutation-check-classify-report"),
            ) => mutation_check_policy::MutationCheckPolicy::probe(operation, &payload),
            Some(
                operation @ ("behavior-eval-cli-parse"
                | "behavior-eval-validate-rubric"
                | "behavior-eval-grade-trace"
                | "behavior-eval-project-report"),
            ) => behavior_eval_policy::BehaviorEvalPolicy::probe(operation, &payload),
            Some("mutation-check-spec-fields") => mutation_spec_fields::validate(&payload),
            Some("behavior-eval-matrix") => behavior_eval_matrix::grade(&payload),
            Some("behavior-eval-output") => behavior_eval_output::render(&payload),
            Some(
                operation @ ("behavior-trace-cli-parse"
                | "behavior-trace-validate-journal"
                | "behavior-trace-normalize-export"
                | "behavior-trace-privacy-guard"),
            ) => behavior_trace_policy::BehaviorTracePolicy::probe(operation, &payload),
            Some("behavior-trace-outcome") => behavior_trace_outcome::classify(&payload),
            Some("behavior-trace-render") => behavior_trace_render::render(&payload),
            Some("smoke-hook-command") => smoke_hook_command::plan(&payload),
            Some("smoke-checks-suite-outcome") => {
                smoke_suite_outcome::SmokeSuiteOutcome::project(&payload)
            }
            Some(
                operation @ ("smoke-checks-cli-parse"
                | "smoke-checks-eval-assertion"
                | "smoke-checks-validate-fixture"
                | "smoke-checks-project-report"),
            ) => smoke_checks_policy::SmokeChecksPolicy::probe(operation, &payload),
            Some("experience-eval-differences") => experience_eval_differences::evaluate(&payload),
            Some("experience-eval-totals") => {
                experience_eval_totals::ExperienceTotals::aggregate(&payload)
            }
            Some(
                operation @ ("experience-eval-cli-parse"
                | "experience-eval-validate-observation"
                | "experience-eval-validate-report-packet"
                | "experience-eval-classify-report"),
            ) => experience_eval_policy::ExperienceEvalPolicy::probe(operation, &payload),
            Some("overhead-report-sample-order") => overhead_sample_order::plan(&payload),
            Some("overhead-report-tool-ranking") => {
                overhead_tool_ranking::ToolRanking::plan(&payload)
            }
            Some(
                operation @ ("overhead-report-cli-plan"
                | "overhead-report-filter-candidates"
                | "overhead-report-budget-classify"
                | "overhead-report-project-summary"),
            ) => overhead_report_policy::OverheadReportPolicy::probe(operation, &payload),
            Some("page-verify-large-round") => page_verify_large_round::plan(&payload),
            Some("page-verify-round-outcomes") => page_verify_round_outcomes::summarize(&payload),
            Some(
                operation @ ("page-verify-cli-parse"
                | "page-verify-remote-url-guard"
                | "page-verify-backend-policy"
                | "page-verify-effect-record"),
            ) => page_verify_policy::PageVerifyPolicy::probe(operation, &payload),
            Some("judge-archive-layouts") => judge_archive_layouts::project(&payload),
            Some("judge-service-envelope") => judge_service_envelope::project(&payload),
            Some(
                operation @ ("judge-service-cli-parse"
                | "judge-service-request-guard"
                | "judge-service-state-policy"
                | "judge-service-response-policy"),
            ) => judge_service_policy::JudgeServicePolicy::probe(operation, &payload),
            Some("figma-fallback-assets") => figma_fallback_assets::select(&payload),
            Some("figma-asset-bindings") => figma_asset_bindings::project(&payload),
            Some(
                operation @ ("figma-cli-validate-args"
                | "figma-api-url-guard"
                | "figma-api-download-guard"
                | "figma-bundle-output-policy"),
            ) => figma_handoff_policy::FigmaHandoffPolicy::probe(operation, &payload),
            Some("figma-smoke-frame-list") => figma_smoke_frames::validate(&payload),
            Some("figma-smoke-receipt") => figma_smoke_receipt::validate(&payload),
            Some(
                operation @ ("figma-smoke-cli-plan"
                | "figma-smoke-coverage-policy"
                | "figma-smoke-report-policy"),
            ) => figma_live_smoke_policy::FigmaLiveSmokePolicy::probe(operation, &payload),
            Some("figma-recovery-report") => figma_recovery_report::render(&payload),
            Some("figma-validation-output") => figma_validation_output::render(&payload),
            Some(
                operation @ ("figma-validate-cli-policy"
                | "figma-validate-classify-problems"
                | "figma-validate-coverage-metrics"),
            ) => figma_validate_policy::FigmaValidatePolicy::probe(operation, &payload),
            Some("android-manifest-inventory") => android_manifest_inventory::project(&payload),
            Some("android-manifest-output") => android_manifest_output::project(&payload),
            Some(
                operation @ ("android-manifest-delegation-policy"
                | "android-manifest-filter-policy"
                | "android-manifest-drift-report"),
            ) => android_manifest_policy::AndroidManifestPolicy::probe(operation, &payload),
            Some("react-rn-entry-checks") => react_rn_entry_checks::validate(&payload),
            Some("react-rn-manifest-inventory") => react_rn_manifest_inventory::validate(&payload),
            Some(
                operation @ ("react-rn-manifest-delegation-policy"
                | "react-rn-manifest-provenance-policy"
                | "react-rn-manifest-report-policy"),
            ) => react_rn_manifest_policy::ReactRnManifestPolicy::probe(operation, &payload),
            Some("codex-statusline-append") => codex_statusline_append::plan(&payload),
            Some("codex-statusline-insert") => codex_statusline_insert::plan(&payload),
            Some(
                operation @ ("codex-statusline-setup-plan"
                | "codex-statusline-merge-policy"
                | "codex-statusline-cli-report"),
            ) => codex_statusline_policy::CodexStatuslinePolicy::probe(operation, &payload),
            Some("build-runtime-probe-sequence") => build_probe_sequence::plan(&payload),
            Some("build-runtime-publication-plan") => build_publication_plan::plan(&payload),
            Some(
                operation @ ("build-runtime-preflight-plan"
                | "build-runtime-source-inputs"
                | "build-runtime-receipt-project"),
            ) => build_runtime_policy::BuildRuntimePolicy::probe(operation, &payload),
            Some("agy-statusline-draw") => agy_statusline_draw::plan(&payload),
            Some("claude-statusline-quota") => claude_statusline_quota::plan(&payload),
            Some("agy-statusline-output" | "claude-statusline-output") => {
                statusline_output::StatuslineOutput::plan(&payload)
            }
            Some(
                operation @ ("agy-statusline-render-policy"
                | "agy-statusline-merge-policy"
                | "agy-statusline-cli-policy"),
            ) => agy_statusline_policy::AgyStatuslinePolicy::probe(operation, &payload),
            Some(
                operation @ ("claude-statusline-render-policy"
                | "claude-statusline-merge-policy"
                | "claude-statusline-cli-policy"),
            ) => claude_statusline_policy::ClaudeStatuslinePolicy::probe(operation, &payload),
            Some("live-web-check") => live_web_check_lookup::LiveWebCheckLookup::probe(&payload),
            Some("lesson-compaction-inbox") => lesson_compaction_inbox::LessonCompactionInbox::probe(&payload),
            Some("lesson-compaction-merge") => lesson_compaction_merge::LessonCompactionMerge::probe(&payload),
            Some("lesson-compaction-preview") => lesson_compaction_preview::LessonCompactionPreview::probe(&payload),
            Some("lesson-compaction-apply-report") => lesson_compaction_preview::LessonCompactionPreview::apply_report(&payload),
            Some("lesson-compaction-timeline") => lesson_compaction_timeline::plan(&payload),
            Some("lesson-compaction-plan") => {
                lesson_compaction_plan::LessonCompactionPlan::select(&payload)
            }
            Some(
                operation @ ("lesson-compaction-validate-report"
                | "lesson-compaction-validate-resume"
                | "lesson-compaction-format-report"
                | "lesson-compaction-write-receipt"),
            ) => lesson_compaction_policy::LessonCompactionPolicy::probe(operation, &payload),
            Some("live-web-check-history") => live_web_check_lookup::LiveWebCheckLookup::history(&payload),
            Some("path-claim-arguments") => project_relative_path::ProjectRelativePath::claim_arguments(&payload),
            Some("claude-scope-denial") => claude_scope_denial::render(&payload),
            Some("claude-scope-prefix") => claude_scope_prefix::verdict(&payload),
            Some("scope-firewall-verdicts") => scope_firewall_verdicts::ScopeFirewallVerdicts::probe(&payload),
            Some("agy-stop-request") => agy_stop_request::project(&payload),
            Some("agy-pretool-response") => agy_pretool_response::select(&payload),
            Some("agy-inflight") => agy_inflight::probe(&payload),
            Some("agy-pretool-plan") => crate::agy_hook_process::AgyHookProcess::pretool_plan(&payload),
            Some("agy-delivery-order") => agy_delivery_order::plan(&payload),
            Some("agy-delivery-reuse") => agy_delivery_reuse::plan(&payload),
            Some("agy-delivery-runs") => {
                agy_invocation_context::AgyInvocationContext::delivery_runs(&payload)
            }
            Some("agy-invocation-context") => agy_invocation_context::AgyInvocationContext::probe(&payload),
            Some("claude-stop-edit-reason") => claude_stop_edit_reason::project(&payload),
            Some("claude-stop-projects") => claude_stop_projects::select(&payload),
            Some("claude-stop-context") => claude_stop_context::ClaudeStopContext::probe(&payload),
            Some("codex-stop-closeout") => codex_stop_closeout::project(&payload),
            Some("codex-stop-retry") => codex_stop_retry::decide(&payload),
            Some("claude-stop-continuation" | "codex-stop-continuation") => {
                claude_stop_continuation::probe(&payload)
            }
            Some("codex-stop-verdict") => codex_stop_verdict::probe(&payload),
            Some("codex-stop-context") => codex_stop_context::CodexStopContext::probe(&payload),
            Some("sub-run-worker-header") => sub_run_worker_header::project(&payload),
            Some("sub-run-worker-guidance") => sub_run_worker_guidance::select(&payload),
            Some("sub-run-preflight-plan") => sub_run_preflight::SubRunPreflight::plan(&payload),
            Some("sub-run-preflight-evidence") => sub_run_preflight::SubRunPreflight::evidence(&payload),
            Some("path-claim-blockers") => path_claim_blockers::select(&payload),
            Some("path-claim-edit-target") => path_claim_edit_target::select(&payload),
            Some("path-claim-scan") => path_claim_scan::PathClaimScan::probe(&payload),
            Some("path-claim-wait") => path_claim_wait::PathClaimWait::probe(&payload),
            Some(
                operation @ ("path-claim-cli-parse"
                | "path-claim-overlap-classify"
                | "path-claim-lease-policy"
                | "path-claim-report-format"),
            ) => path_claim_policy::PathClaimPolicy::probe(operation, &payload),
            Some("structure-move-matching") => structure_move_matching::StructureMoveMatching::compare(&payload),
            Some("structure-merge-baseline") => structure_merge_baseline::StructureMergeBaseline::classify(&payload),
            Some("review-merge-baseline-scan") => review_merge_baseline_scan::ReviewMergeBaselineScan::scan(&payload),
            Some("review-rules-digests") => review_rules_inputs::ReviewRulesInputs::digests(&payload),
            Some("review-scope-binding") => review_scope_inputs::ReviewScopeInputs::binding(&payload),
            Some("review-scope-unit-matches") => review_scope_inputs::ReviewScopeInputs::unit_matches(&payload),
            Some("review-purpose-owner-findings") => review_purpose_batch::ReviewPurposeBatch::owner_findings(&payload),
            Some("review-purpose-package-roles") => review_purpose_batch::ReviewPurposeBatch::package_roles(&payload),
            Some("review-reuse-capture") => review_reuse_snapshot::ReviewReuseSnapshot::capture(&payload),
            Some("review-reuse-verify") => review_reuse_verify::ReviewReuseVerify::verify(&payload),
            Some("review-packet-guard-load") => review_packet_guard_load::ReviewPacketGuardLoad::run(&payload),
            Some("review-packet-contracts-plan") => review_packet_contracts_plan::ReviewPacketContractsPlan::plan(&payload),
            Some("review-packet-context-plan") => review_packet_context_plan::ReviewPacketContextPlan::plan(&payload),
            Some(
                operation @ ("review-doc-path-roles"
                | "review-doc-frontmatter"
                | "review-doc-frontmatter-batch"),
            ) => review_doc_metadata::classify(operation, &payload),
            Some(operation @ ("review-attestation-shape" | "review-attestation-inputs")) => {
                review_attestation_policy::evaluate(operation, &payload)
            }
            Some(operation @ ("review-findings-normalize" | "review-findings-summary")) => {
                review_findings_normalize::evaluate(operation, &payload)
            }
            Some(operation @ ("review-commit-range-parse" | "review-commit-range-classify")) => {
                review_commit_range_policy::evaluate(operation, &payload)
            }
            Some("review-generated-attrs-eval") => review_generated_attrs::evaluate(&payload),
            Some("review-integration-reuse-match") => review_integration_reuse::evaluate(&payload),
            Some(operation @ ("review-doc-link-scan" | "review-doc-orphan-scan")) => {
                review_doc_reference_scan::evaluate(operation, &payload)
            }
            Some("review-boundary-policy") => review_boundary_policy::evaluate(&payload),
            Some("review-journal-binding") => review_journal_state::ReviewJournalState::binding(&payload),
            Some(operation @ ("review-acp-setup-validate" | "review-acp-turn-verdict")) => {
                review_acp_protocol::evaluate(operation, &payload)
            }
            Some("review-acp-cancel-plan") => review_acp_cancel::plan(&payload),
            Some("review-acp-setup-requests") => review_acp_requests::plan(&payload),
            Some(
                operation @ ("review-acp-cli-validate"
                | "review-acp-frame-policy"
                | "review-acp-retry-cleanup"
                | "review-acp-cli-output"),
            ) => review_acp_policy::ReviewAcpPolicy::probe(operation, &payload),
            Some(operation @ ("review-hook-input-policy" | "review-hook-scope-policy")) => {
                review_hook_policy::evaluate(operation, &payload)
            }
            Some("review-hook-verdict-details") => review_hook_details::evaluate(&payload),
            Some("hook-review-scope-rules") => {
                hook_review_scope_rules::HookReviewScopeRules::probe(
                    "hook-review-scope-rules",
                    &payload,
                )
            }
            Some("hook-review-attestation-projection") => {
                hook_review_attestation_projection::HookReviewAttestationProjection::probe(
                    "hook-review-attestation-projection",
                    &payload,
                )
            }
            Some("hook-review-guidance-policy") => {
                hook_review_guidance_policy::HookReviewGuidancePolicy::probe(
                    "hook-review-guidance-policy",
                    &payload,
                )
            }
            Some("hook-skill-state-policy") => {
                hook_skill_state_policy::HookSkillStatePolicy::probe(
                    "hook-skill-state-policy",
                    &payload,
                )
            }
            Some("hook-skill-feedback-policy") => {
                hook_skill_feedback_policy::HookSkillFeedbackPolicy::probe(
                    "hook-skill-feedback-policy",
                    &payload,
                )
            }
            Some("hook-skill-maintenance-policy") => {
                hook_skill_maintenance_policy::HookSkillMaintenancePolicy::probe(
                    "hook-skill-maintenance-policy",
                    &payload,
                )
            }
            Some("structure-block-candidates") => structure_block_candidates::select(&payload),
            Some("structure-deletion-selection") => structure_deletion_selection::select(&payload),
            Some("structure-check-preview") => structure_check_preview::project(&payload),
            Some("structure-report") => structure_report::StructureReport::render(&payload),
            Some(
                operation @ ("structure-check-cli-parse"
                | "structure-config-guard"
                | "structure-limits-validate"
                | "structure-glob-policy"),
            ) => structure_check_policy::StructureCheckPolicy::probe(operation, &payload),
            Some("review-structure-policy-resolve") => review_structure_policy::resolve_policy(&payload),
            Some("review-structure-path-batch") => review_structure_path_policy::classify_paths(&payload),
            Some("review-structure-preview-advisory") => review_structure_advisory::render(&payload),
            Some("review-subject-check") => review_subject_policy::evaluate(&payload),
            Some("structure-action-delta") => structure_action_delta::StructureActionDelta::classify(&payload),
            Some("kotlin-literal-mask") => kotlin_literal_mask::KotlinLiteralMask::mask(&payload),
            Some("structure-block-spans") => structure_block_spans::StructureBlockSpans::batch(&payload),
            Some("structure-python-classes") => structure_python_blocks::StructurePythonBlocks::top_level_classes(&payload),
            Some("structure-go-declarations") => structure_go_declarations::StructureGoDeclarations::scan(&payload),
            Some("structure-ts-text") => structure_ts_text::StructureTsText::process(&payload),
            Some("structure-js-declarations") => structure_js_declarations::StructureJsDeclarations::request(&payload),
            Some("structure-kotlin-declarations") => structure_kotlin_declarations::StructureKotlinDeclarations::scan(&payload),
            Some("structure-brace-declarations") => structure_brace_declarations::StructureBraceDeclarations::scan(&payload),
            Some("structure-rust-declarations") => structure_rust_declarations::StructureRustDeclarations::scan(&payload),
            Some("structure-declaration-roles") => structure_declaration_roles::StructureDeclarationRoles::classify(&payload),
            Some("structure-declaration-records") => structure_declaration_records::StructureDeclarationRecords::scan(&payload),
            Some("structure-declaration-batch") => {
                structure_declaration_records::StructureDeclarationRecords::batch(payload)
            }
            Some("structure-review-baseline") => structure_review_baseline::StructureReviewBaseline::batch(&payload),
            Some("structure-unstaged-match") => structure_unstaged_match::StructureUnstagedMatch::probe(&payload),
            Some("structure-unstaged-plan") => structure_unstaged_match::StructureUnstagedMatch::plan(&payload),
            Some("structure-boundary-reasons") => structure_declaration_roles::StructureDeclarationRoles::boundary_reasons(&payload),
            Some("structure-source-paths") => structure_source_paths::StructureSourcePaths::filter(&payload),
            Some("structure-source-read") => structure_source_read::StructureSourceRead::batch(&payload),
            Some("preflight-gate-outcome") => preflight_gate_outcome::decide(&payload),
            Some("preflight-failures") => preflight_failures::PreflightFailures::collect(&payload),
            Some(
                operation @ ("preflight-worker-env"
                | "preflight-worker-evidence"
                | "preflight-route-command"
                | "preflight-evidence-plan"
                | "preflight-read-only-mode"),
            ) => preflight_policy::PreflightPolicy::probe(operation, &payload),
            Some("doctor-launcher") => doctor_launcher::DoctorLauncher::inspect(&payload),
            Some("doctor-memory") => doctor_memory::DoctorMemory::summarize(&payload),
            Some("doctor-node-manifests") => doctor_node_manifests::DoctorNodeManifests::inspect(&payload),
            Some("doctor-active-runs") => crate::status_process::StatusProcess::active_runs(&payload),
            Some("doctor-project") => doctor_project::DoctorProject::inspect(&payload),
            Some("doctor-project-facts") => doctor_project_facts::DoctorProjectFacts::collect(&payload),
            Some("doctor-project-checks") => {
                doctor_project_facts::DoctorProjectFacts::checks(&payload)
            }
            Some("doctor-permission-markers") => doctor_project::DoctorProject::permission_markers(&payload),
            Some("doctor-permission-count") => doctor_permission_count::DoctorPermissionCount::inspect(&payload),
            Some(
                operation @ ("doctor-permission-expand"
                | "doctor-cli-args"
                | "doctor-health-classify"),
            ) => doctor_diagnostics::DoctorDiagnostics::probe(operation, &payload),
            Some("doctor-check-admission") => doctor_check_admission::plan(&payload),
            Some("doctor-fact-recovery") => doctor_fact_recovery::plan(&payload),
            Some("doctor-state-policy") => {
                doctor_state_policy::DoctorStatePolicy::probe(&payload)
            }
            Some("doctor-remediation-policy") => {
                doctor_remediation_policy::DoctorRemediationPolicy::probe(&payload)
            }
            Some("doctor-validation-policy") => {
                doctor_validation_policy::DoctorValidationPolicy::probe(&payload)
            }
            Some("workflow-review-gates") => workflow_review_gates::place(&payload),
            Some(
                operation @ ("workflow-request-decision"
                | "workflow-auto-route"
                | "workflow-route-flags"
                | "workflow-effect-ranks"
                | "workflow-dual-run-compare"),
            ) => workflow_routing_policy::WorkflowRoutingPolicy::probe(operation, &payload),
            Some("workflow-doc-attribution") => workflow_doc_attribution::select(&payload),
            Some("workflow-doc-edge-order") => workflow_doc_edge_order::order(&payload),
            Some("workflow-gate-order") => workflow_gate_order::order(&payload),
            Some("workflow-platform-hint") => workflow_platform_hint::select(&payload),
            Some("workflow-validation-report") => workflow_validation_report::report(&payload),
            Some("stage-timing-json") => stage_timing_json::encode(&payload),
            Some("handoff-timing-count") => handoff_timing_read::count(&payload),
            Some("doctor-report") => doctor_report::DoctorReport::build(&payload),
            Some("verification-receipt-fact") => verification_coverage::VerificationCoverage::project_fact(&payload),
            Some("verification-receipt-timeline") => verification_coverage::VerificationCoverage::pair_timeline(&payload),
            Some("verification-receipt-selection") => {
                verification_coverage::VerificationCoverage::selection(&payload)
            }
            Some("verification-coverage") => verification_coverage::VerificationCoverage::collect(&payload),
            Some("verification-receipt-binding") => verification_receipt_binding::evaluate(&payload),
            Some("repair-receipt-validate") => repair_receipt_validation::evaluate(&payload),
            Some("capsule-binding") => capsule_binding::CapsuleBinding::fingerprint(&payload),
            Some("capsule-replace") => capsule_artifact::CapsuleArtifact::replace(&payload),
            Some("capsule-refresh") => capsule_artifact::CapsuleArtifact::refresh(&payload),
            Some("capsule-check") => capsule_check_cli::CapsuleCheck::probe(launcher, &payload),
            Some("capsule-read") => capsule_artifact::CapsuleArtifact::read(&payload),
            Some("dispatch-ready-capsule") => {
                capsule_artifact::CapsuleArtifact::observe_dispatch_ready(&payload)
            }
            Some("admitted-gate-fold") => admitted_gate_fold::fold(&payload),
            Some("capsule-snapshot") => CapsuleDocDrift::snapshot(&bytes, &payload),
            Some("capsule-doc-drift") => CapsuleDocDrift::compare(&payload),
            Some("capsule-directory") => capsule_directory::CapsuleDirectory::capture(&payload),
            Some("capsule-worktree-signature") => {
                capsule_worktree_signature::WorktreeSignature::capture(&payload)
            }
            Some("capsule-ledger") => capsule_ledger::CapsuleLedger::check(&payload),
            Some("capsule-shape") => capsule_shape::CapsuleShape::validate(&payload),
            Some("capsule-validate-full") => {
                capsule_validation_batch::CapsuleValidationBatch::validate_full(&payload)
            }
            Some("capsule-validate-source-docs") => {
                capsule_validation_batch::CapsuleValidationBatch::validate_source_docs(&payload)
            }
            Some("capsule-validate-preflight-snapshot") => {
                capsule_validation_batch::CapsuleValidationBatch::validate_preflight_snapshot(
                    &payload,
                )
            }
            Some(
                operation @ ("capsule-policy-cli-parse"
                | "capsule-doc-receipt-policy"
                | "capsule-binding-checks"
                | "capsule-refresh-policy"),
            ) => capsule_policy::CapsulePolicy::probe(operation, &payload),
            Some("capsule-outbound-policy") => {
                capsule_outbound_policy::CapsuleOutboundPolicy::probe(&payload)
            }
            Some("capsule-state-policy") => {
                capsule_state_policy::CapsuleStatePolicy::probe(&payload)
            }
            Some("capsule-worktree-policy") => {
                capsule_worktree_policy::CapsuleWorktreePolicy::probe(&payload)
            }
            Some("capsule-check-report") => capsule_check_report::project(&payload),
            Some("capsule-identity-drift") => capsule_identity_drift::project(&payload),
            Some("capsule-workspace-doc-policy") => {
                capsule_workspace_doc_policy::CapsuleWorkspaceDocPolicy::probe(&payload)
            }
            Some("incremental-scope-hashes") => {
                incremental_finish_scope::IncrementalFinishScope::hashes(&payload)
            }
            Some("incremental-scope-verify") => {
                incremental_finish_scope::IncrementalFinishScope::verify(&payload)
            }
            Some("quality") => Quality::inspect(&payload),
            Some("requirements") => Requirements::validate(&payload),
            Some("coverage") => Requirements::coverage(&payload),
            Some("progress") => Progress::inspect(&payload),
            Some("staged-v1") => LocalDeliveryIdentity::capture(&payload),
            Some("staged-v1-observe") => LocalDeliveryObservation::probe(&payload),
            Some("legacy-publication-head") => LegacyPublicationHead::probe(&payload),
            Some("publication-upstream-config") => LegacyPublicationHead::upstream(&payload),
            Some("publication-pr-proof") => PublicationEvidence::pull_request(&payload),
            Some("publication-upstream-proof") => PublicationEvidence::upstream(&payload),
            Some("staged-v1-prepare") => LocalDeliveryPrepare::probe(&payload),
            Some("pending-publication-read") => PendingPublicationReceipt::probe(&payload),
            Some("pending-publication-replace") => PendingPublicationReceipt::replace(&payload),
            Some("pending-publication-status") => PendingPublicationStatus::probe(&payload),
            Some("pending-publication-packet-read") => {
                pending_publication_packet::PendingPublicationPacket::read(&payload)
            }
            Some("pending-publication-partition") => PendingPublicationPartition::probe(&payload),
            Some("pending-publication-prepare") => PendingPublicationTransition::prepare(&payload),
            Some("pending-publication-observe") => PendingPublicationTransition::observe(&payload),
            Some("pending-publication-local-settlement") => {
                pending_publication_settlement::LocalSettlement::prepare(&payload)
            }
            Some(
                operation @ ("pending-publication-cli-validate"
                | "pending-publication-admission-policy"
                | "pending-publication-external-block"
                | "pending-publication-closeout-policy"),
            ) => pending_publication_policy::PendingPublicationPolicy::probe(operation, &payload),
            Some("pending-publication-notice") => pending_publication_notice::classify(&payload),
            Some("pending-publication-owed") => pending_publication_owed::project(&payload),
            _ => None,
        };
        Self::respond(result)
    }

    fn write_encoded(encoded: Option<String>) -> i32 {
        let Some(encoded) = encoded else {
            return 125;
        };
        // Stdout's console wrapper can suppress EBADF. Report descriptor
        // failures so the caller can reset its owned temporary.
        let Ok(descriptor) = std::io::stdout().as_fd().try_clone_to_owned() else {
            return 1;
        };
        let mut output = std::fs::File::from(descriptor);
        i32::from(
            output
                .write_all(encoded.as_bytes())
                .and_then(|_| output.flush())
                .is_err(),
        )
    }

    fn respond(result: Option<Value>) -> i32 {
        let Some(result) = result else {
            return 125;
        };
        let Ok(mut output) = serde_json::to_vec(&json!({"schema_version":1,"result":result}))
        else {
            return 1;
        };
        output.push(b'\n');
        if std::io::stdout().write_all(&output).is_ok() {
            0
        } else {
            1
        }
    }
}

fn capsule_json_integers(value: &Value) -> bool {
    match value {
        // serde_json can represent a large integer as a float.
        Value::Number(number) => number.is_i64() || number.is_u64(),
        Value::Array(items) => items.iter().all(capsule_json_integers),
        Value::Object(items) => items.values().all(capsule_json_integers),
        _ => true,
    }
}
