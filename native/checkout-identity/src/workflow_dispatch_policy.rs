//! owner: WorkflowDispatchPolicy; allowed imports: serde_json, crate::python_text::PythonText, and child workflow_dispatch_guards;
//! forbidden imports: filesystem, process, environment, clocks, worker launchers or state writers;
//! callers/tests: scripts/workflow_dispatch.py, scripts/workflow_dispatch_profiles.py, scripts/agent_capability_policy.py, scripts/workflow_dispatch_cli.py, workflow_dispatch_policy_tests.rs, test_workflow_dispatch_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_workflow_dispatch tests.test_workflow_dispatch_cli tests.test_workflow_dispatch_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

#[path = "workflow_dispatch_guards.rs"]
mod guards;

const IMPLEMENTATION_COMMANDS: &[&str] = &[
    "build",
    "bugfix",
    "code-simplify",
    "docs",
    "editorial",
    "feature",
    "refactor",
    "workflow-setup",
    "writing",
];

pub(super) struct WorkflowDispatchPolicy;

impl WorkflowDispatchPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "dispatch-select-work-kind" => select_work_kind(payload),
            "dispatch-capability-validate" => {
                guards::WorkflowDispatchGuards::capability_validate(payload)
            }
            "dispatch-parent-route-reuse" => {
                guards::WorkflowDispatchGuards::parent_route_reuse(payload)
            }
            "dispatch-manifest-validate" => manifest_validate(payload),
            _ => None,
        }
    }
}

fn opt_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => Some(Some(s.as_str())),
        _ => None,
    }
}

fn str_vec(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn auto_work_kind(command: &str) -> Option<&'static str> {
    match command {
        "analysis" | "task" => Some("analysis"),
        "prd" | "spec" => Some("prd_design"),
        "plan" | "planning" => Some("research"),
        "review" | "docs-review" => Some("final_review"),
        _ => None,
    }
}

fn profile_spec(kind: &str) -> Option<(&'static str, &'static str)> {
    match kind {
        "prd_design" => Some(("frontier", "high")),
        "research" => Some(("balanced", "low")),
        "analysis" => Some(("balanced", "medium")),
        "implementation" => Some(("balanced", "medium")),
        "complex_implementation" => Some(("frontier", "high")),
        "repetitive" => Some(("fast", "low")),
        "final_review" => Some(("frontier", "xhigh")),
        _ => None,
    }
}

fn kind_err(message: String) -> Value {
    json!({
        "ok": false, "work_kind": Value::Null, "selection_reason": Value::Null,
        "profile": Value::Null, "error": message,
    })
}

fn select_work_kind(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let command = obj.get("command")?.as_str()?;
    let effort = obj.get("effort")?.as_str()?;
    let requested = obj.get("requested_kind")?.as_str()?;
    let evidence = opt_str(obj, "complexity_evidence")?.unwrap_or("");
    let authoring = obj.get("requires_code_authoring")?.as_bool()?;
    let models = obj.get("codex_models")?.as_object()?;

    let (selected, selection_reason) = if requested != "auto" {
        if requested == "complex_implementation" {
            let trimmed = evidence.trim_matches(PythonText::whitespace);
            if !matches!(effort, "deep" | "specialist") && trimmed.is_empty() {
                return Some(kind_err(
                    "Complex implementation requires deep/specialist classification or --complexity-evidence from local inspection."
                        .into(),
                ));
            }
            let detail = if trimmed.is_empty() {
                format!("{effort} effort is explicit complexity evidence")
            } else {
                trimmed.to_string()
            };
            (
                requested,
                format!("complex implementation evidence: {detail}"),
            )
        } else if requested == "repetitive" {
            if authoring {
                return Some(kind_err(
                    "Luna cannot write or modify code; select the Terra implementation profile instead."
                        .into(),
                ));
            }
            if command != "test" {
                return Some(kind_err(
                    "Luna is limited to read-only non-authoring repetitive work.".into(),
                ));
            }
            (requested, "explicit work kind `repetitive`".to_string())
        } else {
            (requested, format!("explicit work kind `{requested}`"))
        }
    } else if let Some(mapped) = auto_work_kind(command) {
        (mapped, format!("route `{command}` selects `{mapped}`"))
    } else if command == "test" && effort == "quick" && !authoring {
        (
            "repetitive",
            "quick non-authoring test route selects the read-only Luna profile".into(),
        )
    } else if IMPLEMENTATION_COMMANDS.contains(&command) && matches!(effort, "deep" | "specialist")
    {
        (
            "complex_implementation",
            format!("{effort} effort is explicit complexity evidence"),
        )
    } else {
        (
            "implementation",
            "normal implementation defaults to Terra medium".into(),
        )
    };

    let Some((tier, reasoning_effort)) = profile_spec(selected) else {
        return Some(kind_err(format!("Unsupported work kind `{selected}`")));
    };
    let codex_model = models.get(tier)?.as_str()?;
    Some(json!({
        "ok": true,
        "work_kind": selected,
        "selection_reason": selection_reason,
        "profile": {
            "work_kind": selected,
            "model_tier": tier,
            "codex_model": codex_model,
            "reasoning_effort": reasoning_effort,
        },
        "error": Value::Null,
    }))
}

fn manifest_validate(payload: &Value) -> Option<Value> {
    let manifest = payload.as_object()?.get("manifest")?.as_object()?;
    let mut failures: Vec<&'static str> = Vec::new();
    if manifest.get("schema_version").and_then(Value::as_i64) != Some(1) {
        failures.push("dispatch manifest has unsupported schema_version");
    }
    let exec_mode = manifest.get("execution_mode").and_then(Value::as_str);
    if !matches!(exec_mode, Some("inline" | "native" | "child")) {
        failures.push("dispatch manifest has invalid execution_mode");
    }
    let sandbox = manifest.get("sandbox_mode").and_then(Value::as_str);
    if !matches!(
        sandbox,
        Some("read-only" | "workspace-write" | "isolated-write")
    ) {
        failures.push("dispatch manifest has invalid sandbox_mode");
    }
    let isolated = manifest.get("isolation_required").and_then(Value::as_bool);
    if isolated.is_none() {
        failures.push("dispatch manifest isolation_required must be boolean");
    } else if isolated == Some(true) {
        if exec_mode != Some("child") {
            failures.push("isolated dispatch requires child execution_mode");
        }
        if sandbox != Some("read-only")
            && !manifest
                .get("worktree_path")
                .and_then(Value::as_str)
                .is_some_and(|p| !p.is_empty())
        {
            failures.push("isolated writable dispatch requires a worktree_path");
        }
    }
    if !manifest
        .get("heartbeat_interval_seconds")
        .and_then(Value::as_f64)
        .is_some_and(|v| v >= 0.0)
    {
        failures.push("dispatch manifest heartbeat_interval_seconds must be non-negative");
    }
    if manifest
        .get("max_retries")
        .and_then(Value::as_u64)
        .is_none()
    {
        failures.push("dispatch manifest max_retries must be a non-negative integer");
    }
    if !manifest
        .get("codex_exec_argv")
        .and_then(str_vec)
        .is_some_and(|argv| !argv.is_empty())
    {
        failures.push("dispatch manifest codex_exec_argv must be a non-empty string list");
    }
    let valid = failures.is_empty();
    Some(json!({"valid": valid, "failures": failures}))
}

#[cfg(test)]
#[path = "workflow_dispatch_policy_tests.rs"]
mod tests;
