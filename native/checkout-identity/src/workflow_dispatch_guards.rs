//! owner: WorkflowDispatchGuards; allowed imports: serde_json and parent workflow_dispatch_policy helpers;
//! forbidden imports: filesystem, process, environment, clocks, worker launchers or state writers;
//! callers/tests: native/checkout-identity/src/workflow_dispatch_policy.rs, workflow_dispatch_policy_tests.rs;
//! verification: rustfmt --check and python3 -m unittest tests.test_workflow_dispatch tests.test_workflow_dispatch_cli tests.test_workflow_dispatch_policy_native.

use super::{opt_str, str_vec};
use serde_json::{json, Map, Value};

pub(super) struct WorkflowDispatchGuards;

impl WorkflowDispatchGuards {
    pub(super) fn capability_validate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "build_profile" => {
                let work_kind = obj.get("work_kind")?.as_str()?;
                let isolated = obj.get("isolation_required")?.as_bool()?;
                let profile = build_capability_profile(work_kind, isolated);
                Some(json!({"profile": profile}))
            }
            "validate_profile" => {
                let profile = obj.get("profile")?.as_object()?;
                let failures = validate_profile(profile);
                let valid = failures.is_empty();
                Some(json!({"valid": valid, "failures": failures}))
            }
            _ => None,
        }
    }

    pub(super) fn parent_route_reuse(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let identity_matches = obj.get("identity_matches")?.as_bool()?;
        let command = obj.get("command")?.as_str()?;
        let request = obj.get("request")?.as_str()?;
        let continuation_scope = obj.get("continuation_scope")?.as_str()?;
        let request_classified = obj.get("request_classified")?.as_bool()?;
        let classification_evidence = obj.get("classification_evidence")?.as_str()?;
        let platform = opt_str(obj, "platform")?;
        let concerns = str_vec(obj.get("concerns")?)?;

        if !identity_matches {
            return Some(reuse_reply(false, Some("identity_mismatch")));
        }
        let Some(route) = obj.get("route").and_then(Value::as_object) else {
            return Some(reuse_reply(false, Some("command_mismatch")));
        };
        if route.get("command").and_then(Value::as_str) != Some(command) {
            return Some(reuse_reply(false, Some("command_mismatch")));
        }
        if let Some(plat) = platform.filter(|p| !p.is_empty()) {
            if route.get("platform").and_then(Value::as_str) != Some(plat) {
                return Some(reuse_reply(false, Some("platform_mismatch")));
            }
        }
        let routed_concerns = match route.get("concerns") {
            None | Some(Value::Null) => Vec::new(),
            Some(v) => str_vec(v)?,
        };
        if concerns.iter().any(|c| {
            !routed_concerns
                .iter()
                .any(|rc| rc.trim() == *c || *rc == *c)
        }) {
            return Some(reuse_reply(false, Some("concerns_missing")));
        }
        let Some(intake) = obj.get("intake").and_then(Value::as_object) else {
            return Some(reuse_reply(false, Some("intake_missing")));
        };
        if request_classified {
            if !is_truthy_json(intake.get("request_classified")) {
                return Some(reuse_reply(false, Some("unclassified_intake")));
            }
            if intake
                .get("classification_evidence")
                .and_then(Value::as_str)
                != Some(classification_evidence)
            {
                return Some(reuse_reply(false, Some("classification_evidence_mismatch")));
            }
            let rec_req = intake.get("request").and_then(Value::as_str).unwrap_or("");
            if rec_req.is_empty() || rec_req != request {
                return Some(reuse_reply(false, Some("request_mismatch")));
            }
        } else if intake.get("request").and_then(Value::as_str) != Some(request) {
            return Some(reuse_reply(false, Some("request_mismatch")));
        }
        let rec_scope = opt_str(intake, "continuation_scope")?.unwrap_or("");
        if rec_scope != continuation_scope {
            return Some(reuse_reply(false, Some("continuation_scope_mismatch")));
        }
        Some(reuse_reply(true, None))
    }
}

fn reuse_reply(reusable: bool, reason: Option<&str>) -> Value {
    json!({"reusable": reusable, "reason": reason})
}

fn is_truthy_json(val: Option<&Value>) -> bool {
    match val {
        None | Some(Value::Null) | Some(Value::Bool(false)) => false,
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Number(n)) => n.as_i64() != Some(0),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(m)) => !m.is_empty(),
        Some(Value::Bool(true)) => true,
    }
}

fn build_capability_profile(work_kind: &str, isolation_required: bool) -> Value {
    if matches!(work_kind, "analysis" | "repetitive") {
        return json!({
            "work_kind": work_kind,
            "authoring_policy": "read-only non-authoring",
            "sandbox_mode": "read-only",
            "enforcement": "runtime-read-only",
            "enforcement_scope": "runtime-read-only",
            "filesystem": "read-only",
            "network": "deny",
            "child_process": "deny",
        });
    }
    json!({
        "work_kind": work_kind,
        "authoring_policy": "code authoring allowed",
        "sandbox_mode": "workspace-write",
        "isolation_mode": if isolation_required { "isolated-write" } else { "workspace" },
        "working_dir_kind": if isolation_required { "worktree" } else { "workspace" },
        "enforcement": if isolation_required { "filesystem-boundary" } else { "runtime-workspace-write" },
        "enforcement_scope": if isolation_required { "worker-evidence-and-state" } else { "project-workspace" },
        "filesystem": if isolation_required { "isolated-write" } else { "workspace-write" },
        "network": "runtime-policy",
        "child_process": "explicit-isolation-only",
    })
}

fn validate_profile(profile: &Map<String, Value>) -> Vec<&'static str> {
    let mut failures = Vec::new();
    let sandbox = profile.get("sandbox_mode").and_then(Value::as_str);
    let authoring = profile.get("authoring_policy").and_then(Value::as_str);
    let enforcement = profile.get("enforcement").and_then(Value::as_str);
    let filesystem = profile.get("filesystem").and_then(Value::as_str);
    let isolation_mode = match profile.get("isolation_mode") {
        None => Some("workspace"),
        Some(v) => v.as_str(),
    };
    let scope = profile.get("enforcement_scope").and_then(Value::as_str);
    let working_dir = profile.get("working_dir_kind");

    if !matches!(
        sandbox,
        Some("read-only" | "workspace-write" | "isolated-write")
    ) {
        failures.push("sandbox_mode must be read-only, workspace-write, or isolated-write");
    }
    if sandbox == Some("read-only") && authoring != Some("read-only non-authoring") {
        failures.push("read-only sandbox requires non-authoring policy");
    }
    if !matches!(
        enforcement,
        Some("runtime-read-only" | "runtime-workspace-write" | "filesystem-boundary")
    ) {
        failures.push("enforcement must identify the runtime or filesystem boundary");
    }
    if sandbox == Some("isolated-write") && filesystem != Some("isolated-write") {
        failures.push("isolated-write sandbox requires isolated filesystem capability");
    }
    if !matches!(isolation_mode, Some("workspace" | "isolated-write")) {
        failures.push("isolation_mode must be workspace or isolated-write");
    }
    if isolation_mode == Some("isolated-write") && filesystem != Some("isolated-write") {
        failures.push("isolated-write isolation requires isolated filesystem capability");
    }
    if sandbox == Some("read-only") && enforcement != Some("runtime-read-only") {
        failures.push("read-only sandbox requires runtime-read-only enforcement");
    }
    if isolation_mode == Some("isolated-write") && enforcement != Some("filesystem-boundary") {
        failures.push("isolated-write isolation requires filesystem-boundary enforcement");
    }
    if !matches!(
        scope,
        Some(
            "runtime-read-only"
                | "runtime-workspace-write"
                | "worker-evidence-and-state"
                | "project-workspace"
        )
    ) {
        failures.push("enforcement_scope is unsupported");
    }
    if isolation_mode == Some("isolated-write") && scope != Some("worker-evidence-and-state") {
        failures.push("isolated-write isolation requires worker-evidence-and-state scope");
    }
    if let Some(dir_val) = working_dir.filter(|v| !v.is_null()) {
        let dir = dir_val.as_str();
        if !matches!(dir, Some("workspace" | "worktree")) {
            failures.push("working_dir_kind must be workspace or worktree");
        }
        if dir == Some("worktree") && isolation_mode != Some("isolated-write") {
            failures.push("worktree working_dir requires isolated-write isolation");
        }
    }
    failures
}
