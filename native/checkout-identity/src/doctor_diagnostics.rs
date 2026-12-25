//! owner: doctor CLI args, permission expansion, and diagnostic classification.
//! allowed imports: JSON and standard library collections.
//! forbidden imports: filesystem, process execution, environment, and writes.
//! callers/tests: completion probe, agent_doctor, project_type_detection, and doctor parity tests.
//! verification: exact CLI parsing, permission expansion, health classification, and decline bounds.
use serde_json::{json, Map, Value};
use std::collections::HashSet;

const MAX_GROUPS: usize = 4096;
const MAX_SCRIPT_NAMES: usize = 4096;
const MAX_SCRIPT_BYTES: usize = 256 * 1024;
const MAX_ARGV_LEN: usize = 64;

const SWIFT_CMDS: &[&str] = &["swift build", "swift test", "swift run", "swift package"];
const NODE_RUNNERS: &[&str] = &["npm run", "bun run", "yarn", "pnpm run"];
const NODE_INSTALL_CMDS: &[&str] = &[
    "npm install",
    "npm i",
    "npm ci",
    "bun install",
    "bun i",
    "yarn install",
    "yarn",
    "pnpm install",
    "pnpm i",
];
const GRADLE_CMDS: &[&str] = &["./gradlew", "gradle"];
const RUST_CMDS: &[&str] = &[
    "cargo build",
    "cargo test",
    "cargo check",
    "cargo run",
    "cargo clippy",
];
const GO_CMDS: &[&str] = &[
    "go build",
    "go test",
    "go run",
    "go vet",
    "go generate",
    "go mod download",
    "go get",
];
const PYTHON_CMDS: &[&str] = &[
    "uv run",
    "uv pip install",
    "uv sync",
    "poetry run",
    "poetry install",
    "pip install",
    "pip3 install",
];
const STACK_ORDER: &[&str] = &["swift", "node", "gradle", "rust", "go", "python"];

pub(super) struct DoctorDiagnostics;

impl DoctorDiagnostics {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "doctor-permission-expand" => Self::expand_permissions(payload),
            "doctor-cli-args" => Self::parse_cli_args(payload),
            "doctor-health-classify" => Self::classify_health(payload),
            _ => None,
        }
    }

    fn expand_permissions(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 2 {
            return None;
        }
        let markers = obj.get("markers")?.as_object()?;
        if markers.len() != 6 {
            return None;
        }
        let swift = Self::exact_bool(markers, "swift")?;
        let gradle = Self::exact_bool(markers, "gradle")?;
        let rust = Self::exact_bool(markers, "rust")?;
        let go = Self::exact_bool(markers, "go")?;
        let python_packaged = Self::exact_bool(markers, "python_packaged")?;
        let python_scripts = Self::exact_bool(markers, "python_scripts")?;

        let raw_groups = obj.get("node_scripts")?.as_array()?;
        if raw_groups.len() > MAX_GROUPS {
            return None;
        }
        let mut groups: Vec<Vec<&str>> = Vec::with_capacity(raw_groups.len());
        let mut total_names = 0usize;
        let mut total_bytes = 0usize;
        for raw_group in raw_groups {
            let raw_names = raw_group.as_array()?;
            total_names = total_names.checked_add(raw_names.len())?;
            if total_names > MAX_SCRIPT_NAMES {
                return None;
            }
            let mut names = Vec::with_capacity(raw_names.len());
            for raw_name in raw_names {
                let name = raw_name.as_str()?;
                total_bytes = total_bytes.checked_add(name.len())?;
                if total_bytes > MAX_SCRIPT_BYTES {
                    return None;
                }
                names.push(name);
            }
            groups.push(names);
        }

        let mut entries = Vec::new();
        Self::push_cmds(&mut entries, swift, SWIFT_CMDS);
        if !groups.is_empty() {
            let mut seen = HashSet::new();
            for group in &groups {
                for name in group {
                    for runner in NODE_RUNNERS {
                        Self::push_unique(
                            &mut entries,
                            &mut seen,
                            format!("Bash({runner} {name})"),
                        );
                        Self::push_unique(
                            &mut entries,
                            &mut seen,
                            format!("Bash({runner} {name} *)"),
                        );
                    }
                }
                for cmd in NODE_INSTALL_CMDS {
                    Self::push_unique(&mut entries, &mut seen, format!("Bash({cmd})"));
                    Self::push_unique(&mut entries, &mut seen, format!("Bash({cmd} *)"));
                }
            }
        }
        Self::push_cmds(&mut entries, gradle, GRADLE_CMDS);
        Self::push_cmds(&mut entries, rust, RUST_CMDS);
        Self::push_cmds(&mut entries, go, GO_CMDS);
        if python_packaged || python_scripts {
            entries.push("Edit(**/*.py)".to_string());
            Self::push_cmds(&mut entries, python_packaged, PYTHON_CMDS);
        }
        let count = entries.len();
        Some(json!({"entries": entries, "count": count}))
    }

    fn parse_cli_args(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 2 {
            return None;
        }
        let cwd = obj.get("cwd")?.as_str()?;
        if cwd.is_empty() {
            return None;
        }
        let raw_argv = obj.get("argv")?.as_array()?;
        if raw_argv.len() > MAX_ARGV_LEN {
            return None;
        }
        let tokens: Vec<&str> = raw_argv.iter().map(Value::as_str).collect::<Option<_>>()?;
        let (mut project, mut format, mut index) = (cwd, "markdown", 0usize);
        while index < tokens.len() {
            let token = tokens[index];
            if token == "--project" {
                let value = *tokens.get(index + 1)?;
                if value.starts_with('-') {
                    return None;
                }
                project = value;
                index += 2;
            } else if let Some(value) = token.strip_prefix("--project=") {
                project = value;
                index += 1;
            } else if token == "--format" {
                let value = *tokens.get(index + 1)?;
                if value != "markdown" && value != "json" {
                    return None;
                }
                format = value;
                index += 2;
            } else if let Some(value) = token.strip_prefix("--format=") {
                if value != "markdown" && value != "json" {
                    return None;
                }
                format = value;
                index += 1;
            } else {
                return None;
            }
        }
        Some(json!({"project": project, "format": format}))
    }

    fn classify_health(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 8 {
            return None;
        }
        let markers = obj.get("stack_markers")?.as_object()?;
        if markers.len() != STACK_ORDER.len() {
            return None;
        }
        let mut stacks = Vec::new();
        for &stack in STACK_ORDER {
            if Self::exact_bool(markers, stack)? {
                stacks.push(stack);
            }
        }
        let agents_md_present = Self::exact_bool(obj, "agents_md_present")?;
        let managed_routing_block = Self::exact_bool(obj, "managed_routing_block")?;
        let launcher_issue = obj.get("launcher_issue")?.as_str()?;
        let moru_launcher = obj.get("moru_launcher")?.as_str()?;
        let project = obj.get("project")?.as_str()?;
        let routing_template = obj.get("routing_template")?.as_str()?;
        let expired_or_due = obj.get("expired_or_due")?.as_u64()?;

        let status = if launcher_issue.is_empty() {
            "ok"
        } else {
            "attention"
        };
        let mut recommendations = Vec::new();
        let mut attention_reasons = Vec::new();
        if !launcher_issue.is_empty() {
            recommendations.push(launcher_issue.to_string());
            attention_reasons.push("launcher_issue");
        }
        if !agents_md_present {
            recommendations.push(format!(
                "No AGENTS.md; add the managed routing block from `{routing_template}`."
            ));
            attention_reasons.push("missing_agents_md");
        } else if !managed_routing_block {
            attention_reasons.push("missing_managed_routing_block");
        }
        if expired_or_due > 0 {
            recommendations.push(format!(
                "Project memory has {expired_or_due} record(s) due for review; run `{moru_launcher} project-memory consolidate --project {project}`."
            ));
            attention_reasons.push("project_memory_due");
        }
        let needs_routing_block = !agents_md_present || !managed_routing_block;
        let healthy = status == "ok" && recommendations.is_empty();
        Some(json!({
            "stacks": stacks,
            "status": status,
            "recommendations": recommendations,
            "attention_reasons": attention_reasons,
            "needs_routing_block": needs_routing_block,
            "healthy": healthy,
        }))
    }

    fn exact_bool(map: &Map<String, Value>, key: &str) -> Option<bool> {
        map.get(key)?.as_bool()
    }

    fn push_cmds(entries: &mut Vec<String>, enabled: bool, cmds: &[&str]) {
        if enabled {
            for base in cmds {
                entries.push(format!("Bash({base})"));
                entries.push(format!("Bash({base} *)"));
            }
        }
    }

    fn push_unique(entries: &mut Vec<String>, seen: &mut HashSet<String>, entry: String) {
        if seen.insert(entry.clone()) {
            entries.push(entry);
        }
    }
}

#[cfg(test)]
#[path = "doctor_diagnostics_tests.rs"]
mod tests;
