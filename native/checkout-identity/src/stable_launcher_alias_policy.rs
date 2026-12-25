//! owner: StableLauncherAliasPolicy; allowed imports: serde_json, super::stable_launcher_policy::StableLauncherPolicy;
//! forbidden imports: filesystem reads/writes, network, subprocesses, environment, or clocks;
//! callers/tests: scripts/support/stable_launcher.py, stable_launcher_alias_policy_tests.rs, test_stable_launcher_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_stable_launcher_policy_native tests.test_stable_launcher tests.test_stable_launcher_help.

use super::stable_launcher_policy::StableLauncherPolicy;
use serde_json::{json, Value};

pub(super) struct StableLauncherAliasPolicy;

impl StableLauncherAliasPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "stable-launcher-alias-policy" => alias_policy(payload),
            _ => None,
        }
    }
}

fn script_alias(alias: &str) -> Option<&'static str> {
    Some(match alias {
        "workflow" => "workflow.py",
        "checkout-identity" => "checkout_identity.py",
        "agent-hook" => "agent-hook.py",
        "agent-preflight" => "agent-preflight.py",
        "agent-finish-check" => "agent-finish-check.py",
        "execution-capsule" => "agent_execution_capsule.py",
        "agent-entry" => "agent-entry.py",
        "project-discover" => "project-discover.py",
        "setup-agent-hooks" => "setup-agent-hooks.py",
        "agent-finish-status" => "agent_finish_status.py",
        "agent-os-status" => "agent-os-status.py",
        "agent-hq-report" => "agent_hq_report.py",
        "agent-os-watchdog" => "agent-os-watchdog.py",
        "agent-os-maintenance" => "agent-os-maintenance.py",
        "agent-mailbox" => "agent-mailbox.py",
        "mailbox-hook" => "agent_mailbox_hook.py",
        "project-memory" => "agent_project_memory.py",
        "work-cards" => "agent_work_cards.py",
        "check-android-skill-manifest" => "check_android_external_skill_manifest.py",
        "check-react-rn-skill-manifest" => "check_react_rn_external_skill_manifest.py",
        "figma-validate" => "figma-handoff/figma_validate.py",
        "figma-handoff" => "figma-handoff/figma-handoff.py",
        "figma-live-smoke" => "figma-handoff/live_smoke.py",
        "behavior-eval" => "agent_behavior_eval.py",
        "experience-eval" => "agent_experience_eval.py",
        "overhead-report" => "moru_overhead_report.py",
        "pending-publication" => "agent_pending_publication.py",
        "runs-prune" => "runs-prune.py",
        "lessons-compact" => "lessons-compact.py",
        "smoke-checks" => "run_smoke_checks.py",
        "mutation-check" => "mutation-check.py",
        "microsoft-decision" => "research-triage/microsoft_decision.py",
        "codex-statusline-setup" => "support/codex_statusline_setup.py",
        "loop" => "agent_loop.py",
        "path-claims" => "path_claims.py",
        "workflow-dispatch" => "workflow_dispatch.py",
        "workflow-dispatch-launch" => "workflow_dispatch_launch.py",
        "claude-pretool-gate" => "claude_pretool_gate.py",
        "claude-statusline" => "claude_statusline.py",
        "claude-continuation-hook" => "claude_continuation_hook.py",
        "claude-stop-gate" => "claude_stop_gate.py",
        "claude-prompt-hook" => "claude_prompt_hook.py",
        "codex-pretool-gate" => "codex_pretool_gate.py",
        "codex-stop-gate" => "codex_stop_gate.py",
        "operator-review" => "codex_operator_review.py",
        "agy-statusline" => "agy_statusline.py",
        "agy-hook" => "agy_hook_adapter.py",
        "grok-statusline" => "grok_statusline.py",
        "grok-hook" => "grok_hook_adapter.py",
        "muse-hook" => "muse_hook_adapter.py",
        "doctor" => "agent_doctor.py",
        "next" => "agent_next_action.py",
        "context-budget" => "agent_context_budget.py",
        "context-bundle" => "agent_context_bundle.py",
        "worker" => "agent_lab_worker.py",
        _ => return None,
    })
}

fn is_hook_alias(alias: &str) -> bool {
    const HOOKS: &[&str] = &[
        "start",
        "cancel",
        "fingerprint",
        "handoff",
        "resume",
        "checkpoint",
        "gate",
        "gate-batch",
        "verify",
        "review",
        "finish",
        "skill-feedback",
        "skill-draft",
        "skill-curate",
        "skill-review",
        "skill-maintenance",
        "repair-verify",
    ];
    HOOKS.contains(&alias)
}

fn valid_worker_id(id: &str) -> bool {
    let Some(hex) = id.strip_prefix("bgw-") else {
        return false;
    };
    hex.len() == 12 && hex.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn parse_argv<'a>(raw: &'a Value) -> Option<Vec<&'a str>> {
    let arr = raw.as_array()?;
    let mut out = Vec::with_capacity(arr.len());
    for item in arr {
        out.push(item.as_str()?);
    }
    Some(out)
}

fn alias_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "resolve_alias" => {
            let argv = parse_argv(obj.get("argv")?)?;
            let allow_direct_finish = obj.get("allow_direct_finish_check")?.as_bool()?;
            let soft_fail = obj.get("soft_fail")?.as_bool()?;
            let fail_code = if soft_fail { 0 } else { 1 };
            let Some(&alias) = argv.first() else {
                return Some(json!({
                    "kind": "soft_fail",
                    "message": "missing Moru Core script alias",
                    "exit_code": fail_code,
                }));
            };
            let passthrough = &argv[1..];
            if matches!(alias, "--help" | "-h" | "help") {
                return Some(json!({"kind": "help", "exit_code": 0}));
            }
            if alias == "codex-statusline-setup" && !passthrough.is_empty() {
                let help_only = passthrough == ["--help"] || passthrough == ["-h"];
                return Some(json!({
                    "kind": "codex_usage",
                    "help_only": help_only,
                    "exit_code": if help_only || soft_fail { 0 } else { 2 },
                }));
            }
            if is_hook_alias(alias) || alias == "--version" {
                return Some(json!({
                    "kind": "dispatch",
                    "script_name": "agent-hook.py",
                    "prepend_alias": true,
                    "force_python_backend": false,
                    "explicit_main": false,
                    "display_python": false,
                }));
            }
            if alias == "agent-finish-check" && !allow_direct_finish {
                return Some(json!({
                    "kind": "soft_fail",
                    "message": "direct agent-finish-check is a human-debugging fallback and skips the finish hook's repair-cycle checks; run 'moru-hook finish' instead, or set MORU_ALLOW_DIRECT_FINISH_CHECK=1 to use it directly on purpose",
                    "exit_code": fail_code,
                }));
            }
            let Some(script_name) = script_alias(alias) else {
                return Some(json!({
                    "kind": "soft_fail",
                    "message": format!("unsupported Moru Core script alias: {alias}"),
                    "exit_code": fail_code,
                }));
            };
            let force_python = alias == "agent-hq-report"
                || (alias == "path-claims" && passthrough.first() == Some(&"check"));
            let explicit_main = matches!(
                alias,
                "behavior-eval" | "checkout-identity" | "mutation-check" | "smoke-checks"
            );
            Some(json!({
                "kind": "dispatch",
                "script_name": script_name,
                "prepend_alias": false,
                "force_python_backend": force_python,
                "explicit_main": explicit_main,
                "display_python": alias == "mutation-check",
            }))
        }
        "backend_select" => StableLauncherPolicy::backend_select(obj, valid_worker_id),
        "exit_policy" => {
            let code = obj.get("code")?.as_i64()?;
            let soft_fail = obj.get("soft_fail")?.as_bool()?;
            Some(json!({"exit_code": if code != 0 && soft_fail { 0 } else { code }}))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "stable_launcher_alias_policy_tests.rs"]
mod tests;
