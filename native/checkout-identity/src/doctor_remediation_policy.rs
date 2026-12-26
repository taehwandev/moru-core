//! owner: DoctorRemediationPolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, clocks, or state writers;
//! callers/tests: native/checkout-identity/src/completion_process.rs, scripts/agent_doctor.py, scripts/support/project_type_detection.py, doctor_remediation_policy_tests.rs, tests/test_agent_doctor_phase2_native.py;
//! verification: rustfmt --check and focused Python unittest suites.

use serde_json::{json, Map, Value};

const NODE_SCAN_EXCLUDED: &[&str] = &["node_modules", ".git", "dist", ".next", "build"];

pub(super) struct DoctorRemediationPolicy;

impl DoctorRemediationPolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "plan_remediation" => plan_remediation(obj),
            "filter_scan_dirs" => filter_scan_dirs(obj),
            _ => None,
        }
    }
}

fn plan_remediation(obj: &Map<String, Value>) -> Option<Value> {
    let report = obj.get("report")?.as_object()?;
    let routing_template = obj.get("routing_template")?.as_str()?;
    let project = report.get("project")?.as_str()?;
    let instr = report.get("instructions")?.as_object()?;
    let agents_present = instr.get("agents_md_present")?.as_bool()?;
    let managed_block = instr.get("managed_routing_block")?.as_bool()?;
    let launchers = report.get("launchers")?.as_object()?;
    let moru_launcher = launchers.get("moru_launcher")?.as_str()?;
    let launcher_issue = launchers.get("launcher_issue")?.as_str()?;
    let state = report.get("state")?.as_object()?;
    let mem = state.get("project_memory")?.as_object()?;
    let expired_or_due = mem.get("expired_or_due")?.as_u64()?;
    let unreadable = mem.get("unreadable")?.as_u64()?;

    let mut findings: Vec<Value> = Vec::new();
    let mut attention_count = 0u64;
    let mut advisory_count = 0u64;

    if !launcher_issue.is_empty() {
        attention_count += 1;
        findings.push(json!({
            "code": "launcher_issue",
            "severity": "attention",
            "summary": launcher_issue,
            "command": Value::Null,
        }));
    }
    if !agents_present {
        advisory_count += 1;
        findings.push(json!({
            "code": "missing_agents_md",
            "severity": "advisory",
            "summary": format!("No AGENTS.md; add the managed routing block from `{routing_template}`."),
            "command": Value::Null,
        }));
    } else if !managed_block {
        advisory_count += 1;
        findings.push(json!({
            "code": "missing_managed_routing_block",
            "severity": "advisory",
            "summary": format!("AGENTS.md is missing the managed routing block from `{routing_template}`."),
            "command": Value::Null,
        }));
    }
    if expired_or_due > 0 {
        advisory_count += 1;
        let cmd = format!("{moru_launcher} project-memory consolidate --project {project}");
        findings.push(json!({
            "code": "project_memory_due",
            "severity": "advisory",
            "summary": format!("Project memory has {expired_or_due} record(s) due for review; run `{cmd}`."),
            "command": cmd,
        }));
    }
    if unreadable > 0 {
        attention_count += 1;
        findings.push(json!({
            "code": "project_memory_unreadable",
            "severity": "attention",
            "summary": format!("Project memory has {unreadable} unreadable record(s) that need inspection."),
            "command": Value::Null,
        }));
    }

    let overall_severity = if attention_count > 0 {
        "attention"
    } else if advisory_count > 0 {
        "advisory"
    } else {
        "healthy"
    };
    Some(json!({
        "overall_severity": overall_severity,
        "healthy": findings.is_empty(),
        "needs_routing_block": !agents_present || !managed_block,
        "finding_count": findings.len(),
        "attention_count": attention_count,
        "advisory_count": advisory_count,
        "findings": findings,
    }))
}

fn filter_scan_dirs(obj: &Map<String, Value>) -> Option<Value> {
    let submode = obj.get("submode")?.as_str()?;
    let entries = obj.get("entries")?.as_array()?;
    let mut eligible: Vec<String> = Vec::new();
    for item in entries {
        let row = item.as_object()?;
        let name = row.get("name")?.as_str()?;
        let is_dir = row.get("is_dir")?.as_bool()?;
        if !is_dir {
            continue;
        }
        let keep = match submode {
            "node_monorepo" => !NODE_SCAN_EXCLUDED.contains(&name),
            "python_sources" => !name.starts_with('.'),
            _ => return None,
        };
        if keep {
            eligible.push(name.to_string());
        }
    }
    Some(json!({"eligible_dirs": eligible}))
}

#[cfg(test)]
#[path = "doctor_remediation_policy_tests.rs"]
mod tests;
