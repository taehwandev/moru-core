use std::env;
use std::ffi::OsString;
use std::io::{self, Write};
use std::os::unix::process::CommandExt;
use std::process::{exit, Command};

use moru_checkout_identity::CheckoutIdentity;

mod finish_context_usage;
mod goal_rollout_usage;
mod agy_hook_process;
mod agy_skill_read;
mod android_manifest;
mod argparse_help;
mod atomic_sibling;
mod behavior_trace;
mod behavior_eval;
mod behavior_eval_artifact;
mod behavior_eval_cli;
mod behavior_eval_input;
mod behavior_eval_process;
mod behavior_review;
mod behavior_trace_process;
mod callback_replay;
mod callback_state;
mod cards_bootstrap;
mod cards_identity;
mod cards_process;
mod cards_recall;
mod cards_resume;
mod cards_resume_child;
mod cards_resume_exec;
mod cards_resume_input;
mod cards_resume_output;
mod cards_resume_process;
mod cards_resume_signal;
mod cards_resume_signal_mask;
mod cards_resume_terminal;
mod cards_schema;
mod cards_store;
mod cards_transaction;
mod cards_write_process;
mod completion_process;
mod smoke_hook_suite;
#[cfg(unix)]
mod smoke_workspace;
mod quiet_hook_process;
mod mutation_check;
mod mutation_check_command;
mod route_identity;
mod completion_progress;
mod completion_quality;
mod completion_requirements;
mod codex_statusline;
mod context_budget;
mod core_profile_cli;
mod discovery_candidates;
mod discovery_fs;
mod discovery_groups;
mod discovery_paths;
mod discovery_process;
mod discovery_registry;
mod discovery_search;
mod doc_transcript;
mod doc_transcript_process;
mod wikimap_search;
#[path = "dispatch_guardian/mod.rs"]
mod dispatch_guardian;
mod figma_addon;
mod figma_coverage;
mod figma_handoff_entry;
mod figma_prepared_input;
mod figma_process;
mod figma_smoke_entry;
mod figma_validation;
mod figma_validation_report;
#[allow(dead_code)] // Shared source; this crate only uses the status adapter.
mod gitrun;
mod grok_offline_decisions;
mod launcher_backend;
mod literal_args;
mod live_web_check_lookup;
mod legacy_publication_head;
mod local_delivery_identity;
mod local_cli_help;
mod local_delivery_observation;
mod local_delivery_prepare;
mod local_delivery_search;
mod long_run_status;
mod mailbox_process;
mod observed_tests;
mod pretool_guard_layers;
mod workflow_core_profile;
mod mailbox_state;
mod finish_status;
mod mailbox_status_process;
mod mailbox_status_state;
mod memory_terms;
mod memory_recall;
mod memory_context;
mod memory_process;
mod memory_json;
mod memory_record;
mod memory_files;
mod memory_source;
mod memory_status;
mod memory_history;
mod memory_analysis;
mod memory_consolidation;
mod memory_upkeep;
mod memory_review;
mod manifest_process;
mod next_process;
mod gate_process;
mod next_verification;
mod observed_test_runners;
mod operator_review;
mod overhead_aggregate;
mod overhead_cli;
mod overhead_clock;
mod overhead_collection;
mod overhead_command;
mod overhead_format;
mod overhead_hooks;
mod overhead_process;
mod overhead_report;
mod overhead_report_text;
mod overhead_session;
mod overhead_stamp;
mod overhead_stats;
mod loop_status;
#[cfg(target_os = "macos")]
#[path = "next_owner_darwin.rs"]
mod darwin_process;
mod runtime_identity;
mod overhead_text;
mod overhead_timings;
mod path_claims_cli;
mod page_verify_offline;
mod pending_publication_partition;
mod pending_publication_cli;
mod skill_delivery;
mod pending_publication_receipt;
mod pending_publication_status;
mod pending_publication_transition;
mod pretool_files;
mod pretool_firewall;
mod pretool_guard;
mod pretool_process;
mod pretool_query;
mod pretool_scope;
mod pretool_transcript;
mod publication_evidence;
mod python_encoding;
mod python_float;
mod python_input_file;
mod python_json;
mod python_mean;
mod python_sum;
mod python_text;
mod react_manifest;
mod read_process;
mod registry_read;
mod status_process;
mod status_trend_cli;
mod status_snapshot;
mod status_state;
mod statusline;
mod statusline_chain;
mod statusline_process;
mod stop_process;
mod stop_state;
#[allow(dead_code)] // Git text decoding shares the library's text contract.
mod text;
mod worker_completion;
mod worker_completion_process;
mod worker_executable;
mod workflow_query_process;
mod workflow_index_descriptions;
mod decision_cache_plan;
mod decision_cached_result;
mod decision_cli;
mod decision_input;
mod decision_report;
mod doc_reference_summary;
mod review_attestation_binding;
mod review_packet_assembly;
mod review_packet_diff;
mod route_advisory_markdown;
mod review_packet_output;
mod review_packet_snapshot;
mod scoped_review_digest;
mod shell_run_process;
mod shell_run_state;
mod decision_response;
mod worker_status;
mod workflow_offline_score;
mod workflow_wikimap_rank;
mod unittest_admission;
use launcher_backend::Backend;

const USAGE: &str = "usage: moru-native-launcher PYTHON_LAUNCHER [ARGS...]\n       moru-native-launcher PYTHON_LAUNCHER checkout-identity [--help]\n";
const CHECKOUT_USAGE: &str = "usage: moru-hook checkout-identity < requests.ndjson\n";

// Native handler exits are softened only under the existing hook convention.
fn finish(code: i32) -> ! {
    let soft = env::var_os("MORU_HOOK_SOFT_FAIL").map_or(false, |v| v == "1");
    exit(if code != 0 && soft { 0 } else { code })
}

// Replace the process with the legacy Python launcher; never returns.
fn exec_python(launcher: &OsString, args: &[OsString]) -> ! {
    let err = Command::new("python3").arg(launcher).args(args).exec();
    eprintln!("moru-native-launcher: failed to exec python3: {err}");
    exit(127)
}

fn native_checkout_identity(extra: &[OsString]) -> i32 {
    match extra {
        [] => {
            let stdin = io::stdin();
            let stdout = io::stdout();
            match CheckoutIdentity::serve(stdin.lock(), stdout.lock()) {
                Ok(()) => 0,
                Err(err) => {
                    eprintln!("moru-native-launcher: checkout-identity I/O error: {err}");
                    1
                }
            }
        }
        [flag] if flag == "--help" => {
            let mut out = io::stdout().lock();
            match out
                .write_all(CHECKOUT_USAGE.as_bytes())
                .and_then(|_| out.flush())
            {
                Ok(()) => 0,
                Err(err) => {
                    eprintln!("moru-native-launcher: failed to write usage: {err}");
                    1
                }
            }
        }
        _ => {
            eprintln!("moru-native-launcher: checkout-identity accepts no arguments except --help");
            2
        }
    }
}

fn finish_status_native_only(launcher: &OsString, args: &[OsString]) -> i32 {
    if env::var_os("MORU_LAUNCHER_BACKEND").is_some_and(|mode| mode != "auto" && mode != "rust")
        || pretool_guard::CallbackGuard::root(launcher, "agent-finish-status").is_none()
    {
        return 125;
    }
    let Some(output) = finish_status::FinishStatusReader::render(args) else {
        return 125;
    };
    let mut stdout = io::stdout().lock();
    if writeln!(stdout, "{output}")
        .and_then(|_| stdout.flush())
        .is_ok()
    {
        0
    } else {
        1
    }
}

fn local_usage_probe(launcher: &OsString, args: &[OsString]) -> Option<i32> {
    if env::var_os("MORU_LAUNCHER_BACKEND").is_some_and(|mode| mode != "auto" && mode != "rust") {
        return None;
    }
    let output = match args {
        [op, path, work_type] if op == "--goal-rollout-usage-probe" => {
            pretool_guard::CallbackGuard::root(launcher, "agent-os-status")?;
            let work_type = work_type.to_str()?;
            if !matches!(
                work_type,
                "unknown" | "fix" | "feature" | "refactor" | "review" | "validation"
            ) {
                return None;
            }
            goal_rollout_usage::read(std::path::Path::new(path), work_type)
                .ok()??
                .to_string()
        }
        [op, path] if op == "--finish-context-usage-probe" => {
            pretool_guard::CallbackGuard::root(launcher, "agent-finish-status")?;
            finish_context_usage::read(std::path::Path::new(path))
                .ok()?
                .map_or_else(|| "null".to_owned(), |tokens| tokens.to_string())
        }
        _ => return None,
    };
    Some(if writeln!(io::stdout().lock(), "{output}").is_ok() {
        0
    } else {
        1
    })
}

fn direct_dispatch(launcher: &OsString, args: &[OsString]) -> Option<i32> {
    Some(match args.first().and_then(|arg| arg.to_str())? {
        "gate" | "gate-batch" => finish(gate_process::run(launcher, args)?),
        "--shell-run-v1" => shell_run_process::ShellRunProcess::run(launcher, &args[1..]),
        "--goal-rollout-usage-probe" | "--finish-context-usage-probe" => {
            local_usage_probe(launcher, args).unwrap_or(125)
        }
        "--setup-probe" => codex_statusline::CodexStatusLine::run(launcher, args),
        "workflow" => finish(workflow_query_process::advisory::Advisory::run(launcher, args)?),
        "context-budget" => finish(context_budget::run(launcher, &args[1..])?),
        "context-bundle" => {
            finish(memory_process::context_bundle_cli::run_cli(launcher, &args[1..])?)
        }
        "loop" => finish(loop_status::LoopStatus::run(launcher, &args[1..])?),
        "worker" => finish(worker_status::run(launcher, &args[1..])?),
        "path-claims" => finish(path_claims_cli::PathClaimsCli::run(launcher, args)?),
        "codex-statusline-setup" => {
            finish(codex_statusline::CodexStatusLine::setup(launcher, &args[1..])?)
        }
        "--memory-probe" => memory_process::MemoryProcess::run(launcher, args),
        "--doc-transcript-probe" => doc_transcript_process::DocTranscriptProcess::run(launcher, args),
        "--wikimap-search-probe" => wikimap_search::WikimapSearch::run(launcher, args),
        "--cards-write-probe" => cards_write_process::CardWriteProcess::run(launcher, args),
        "--cards-probe" => cards_process::CardsProcess::probe(launcher, args),
        "--overhead-probe" => overhead_process::OverheadProcess::run(launcher, args),
        "--registry-read-probe" => registry_read::RegistryRead::run(launcher, args),
        "--completion-probe" if args.get(1).is_some_and(|op| op == "finish-status-cli") => {
            finish_status_native_only(launcher, &args[2..])
        }
        "--completion-probe" => completion_process::CompletionProcess::run(launcher, args),
        "--smoke-hook-suite" => smoke_hook_suite::SmokeHookSuite::run(launcher, &args[1..]),
        "--workflow-query-probe" => workflow_query_process::WorkflowQueryProcess::run(launcher, args),
        "--decision-cache-probe" => decision_cache_plan::DecisionCachePlan::run(launcher, args),
        "--review-packet-probe" => review_packet_assembly::ReviewPacketAssembly::run(launcher, args),
        "agent-finish-status" => {
            let output = finish_status::FinishStatusReader::render(&args[1..])?;
            println!("{output}");
            0
        }
        "agent-hq-report" => finish(completion_process::hq_decision_ingress::run(launcher, args)),
        "figma-handoff" => finish(figma_handoff_entry::run(launcher, args)),
        "figma-live-smoke" => finish(figma_smoke_entry::run(launcher, args)),
        "microsoft-decision" => finish(decision_cache_plan::DecisionCachePlan::alias(launcher, &args[1..])?),
        "smoke-checks" => finish(smoke_hook_suite::SmokeHookSuite::alias(launcher, args)),
        _ => return None,
    })
}

fn dispatch_callback(launcher: &OsString, args: &[OsString]) {
    let code = match args.first().and_then(|arg| arg.to_str()) {
        Some("claude-stop-gate" | "codex-stop-gate") => stop_process::StopProcess::run(launcher, args),
        Some("mailbox-hook" | "claude-prompt-hook") => {
            mailbox_process::MailboxProcess::run(launcher, args)
        }
        Some("agy-hook") => agy_hook_process::AgyHookProcess::run(launcher, args),
        Some("muse-hook" | "grok-hook" | "claude-continuation-hook") => {
            quiet_hook_process::run(launcher, args)
        }
        Some("claude-pretool-scope-firewall") => pretool_firewall::Firewall::run(launcher, args),
        Some("claude-pretool-gate" | "codex-pretool-gate") => {
            pretool_process::PretoolProcess::run(launcher, args)
        }
        _ => return,
    };
    finish(code)
}

fn main() {
    let mut argv = env::args_os().skip(1);
    let launcher = match argv.next() {
        Some(l) => l,
        None => {
            eprint!("moru-native-launcher: missing PYTHON_LAUNCHER\n{USAGE}");
            exit(2);
        }
    };
    let args: Vec<OsString> = argv.collect();
    if args.first().is_some_and(|arg| arg == "--mutation-check") {
        exit(mutation_check::MutationCheck::run(&launcher, &args[1..]));
    }
    if args.first().is_some_and(|arg| arg == "--behavior-eval") {
        exit(behavior_eval_cli::BehaviorEvalCli::run(&args[1..]));
    }
    if args.first().is_some_and(|arg| arg == "--behavior-review-export") {
        exit(behavior_review::BehaviorReview::run(&args));
    }
    if args.first().is_some_and(|arg| arg == "--dispatch-guardian" || arg == "--dispatch-exec-gate") {
        exit(dispatch_guardian::DispatchGuardian::run(&launcher, &args));
    }
    if args.first().is_some_and(|arg| arg == "--unittest-admission") {
        // This private, source-verified path must never soften or replay failures.
        exit(unittest_admission::UnittestAdmission::run(&args[1..]));
    }
    behavior_trace_process::BehaviorTraceProcess::dispatch(&args);
    worker_completion_process::WorkerCompletionProcess::dispatch(&args);
    core_profile_cli::CoreProfileCli::dispatch(&args);

    if let Some(code) = direct_dispatch(&launcher, &args) {
        exit(code);
    }

    if args.first().is_some_and(|arg| arg == "runs-prune") {
        exit(registry_read::RegistryRead::runs_prune(&launcher, &args));
    }
    if args.first().is_some_and(|arg| arg == "lessons-compact") {
        exit(completion_process::lesson_compaction_cli::LessonCompactionCli::run(&launcher, &args));
    }
    operator_review::dispatch(&launcher, &args);
    if args.first().is_some_and(|a| a == "agent-mailbox") {
        finish(mailbox_status_process::MailboxStatusProcess::run(
            &launcher, &args,
        ));
    }

    if args.first().is_some_and(|a| a == "work-cards") {
        finish(cards_process::CardsProcess::run(&launcher, &args));
    }

    if args.first().is_some_and(|a| a == "figma-validate") {
        finish(figma_process::FigmaProcess::run(&launcher, &args));
    }
    if args.first().is_some_and(|a| a == "behavior-eval") {
        finish(behavior_eval_process::BehaviorEvalProcess::run(&launcher, &args));
    }
    mutation_check_command::MutationCheckCommand::dispatch(&launcher, &args);
    if args.first().is_some_and(|a| a == "experience-eval") {
        finish(memory_process::experience_cli::ExperienceCli::run(&launcher, &args));
    }
    skill_delivery::dispatch(&launcher, &args);
    if args.first().is_some_and(|a| a == "pending-publication") {
        exit(pending_publication_cli::PendingPublicationCli::run(&launcher, &args));
    }
    if args.first().is_some_and(|a| a == "execution-capsule") {
        if let Some(code) = completion_process::capsule_check_cli::CapsuleCheck::run(&launcher, &args) {
            finish(code);
        }
        if let Some(code) = completion_process::capsule_refresh_cli::CapsuleRefresh::run(&launcher, &args) {
            finish(code);
        }
    }
    if args.first().is_some_and(|a| a == "overhead-report") {
        finish(overhead_command::OverheadCommand::run(&launcher, &args));
    }

    if args.first().is_some_and(|a| {
        a == "check-android-skill-manifest" || a == "check-react-rn-skill-manifest"
    }) {
        finish(manifest_process::ManifestProcess::run(&launcher, &args));
    }

    if args.first().is_some_and(|a| a == "project-discover") {
        let code = discovery_process::DiscoveryProcess::run(&launcher, &args);
        if args.get(1).is_some_and(|a| a == "--native-probe") {
            exit(code);
        }
        finish(code);
    }

    if args.first().is_some_and(|a| a == "agent-os-status") {
        finish(status_process::StatusProcess::run(&launcher, &args));
    }

    if args.first().is_some_and(|a| a == "next") {
        finish(next_process::NextProcess::run(&launcher, &args));
    }

    dispatch_callback(&launcher, &args);

    if args.first().is_some_and(|a| {
        a == "claude-statusline" || a == "agy-statusline" || a == "grok-statusline"
    }) {
        finish(statusline_process::StatuslineProcess::run(&launcher, &args));
    }

    if args.first().map_or(false, |a| a == "checkout-identity") {
        match Backend::from_env() {
            Backend::Python => exec_python(&launcher, &args),
            Backend::Unknown => {
                eprintln!("moru-native-launcher: unknown MORU_CHECKOUT_IDENTITY_BACKEND");
                finish(2);
            }
            Backend::Native => finish(native_checkout_identity(&args[1..])),
        }
    }

    exec_python(&launcher, &args)
}
