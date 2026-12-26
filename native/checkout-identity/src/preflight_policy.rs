//! owner: preflight worker capability, evidence boundary, route argv, evidence projection, and read-only mode policy.
//! allowed imports: JSON and standard library only.
//! forbidden imports: filesystem, process execution, environment, and writes.
//! callers/tests: completion probe, agent-preflight, and preflight parity tests.
//! verification: exact worker env/evidence fail-closed guards, route argv order, and read-only floor parity.
use serde_json::{json, Map, Value};

const MAX_LIST_ITEMS: usize = 256;
const MAX_CMD_LEN: usize = 128;

pub(super) struct PreflightPolicy;

impl PreflightPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "preflight-evidence-plan" => Self::evidence_plan(payload),
            "preflight-worker-env" => Self::worker_env(payload),
            "preflight-worker-evidence" => Self::worker_evidence(payload),
            "preflight-route-command" => Self::route_command(payload),
            "preflight-read-only-mode" => Self::read_only_mode(payload),
            _ => None,
        }
    }

    fn evidence_plan(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 4 {
            return None;
        }
        let success = obj.get("status")?.as_i64()? == 0;
        let fields = Self::str_list(obj.get("fields")?)?;
        let failed = Self::b(obj, "failed")?;
        let parsed = match obj.get("route")?.as_str()? {
            "absent" => false,
            "empty" | "present" if success => true,
            _ => return None,
        };
        // An empty object still accounts for stdout but cannot bind a snapshot.
        let retained: Vec<_> = fields
            .into_iter()
            .filter(|field| !parsed || *field != "stdout")
            .collect();
        Some(json!({
            "fields": retained,
            "snapshot": parsed && !failed && obj["route"] == "present",
        }))
    }

    fn worker_env(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 6 {
            return None;
        }
        let enforcement = obj.get("enforcement")?.as_str()?;
        let parent_readonly = obj.get("parent_readonly")?.as_str()?;
        let expected_evidence = obj.get("expected_evidence")?.as_str()?;
        let actual_raw = obj.get("actual_evidence")?;
        let actual_evidence = if actual_raw.is_null() {
            None
        } else {
            Some(actual_raw.as_str()?)
        };
        let expected_token = obj.get("expected_token")?.as_str()?;
        let actual_token = obj.get("actual_token")?.as_str()?;

        let error = if parent_readonly == "1" {
            if enforcement != "parent-evidence-readonly" {
                "reusable worker is missing parent-evidence-readonly enforcement"
            } else {
                "this worker received a reusable parent capsule and cannot create or overwrite parent evidence"
            }
        } else if expected_evidence.is_empty() {
            if !enforcement.is_empty() && enforcement != "worker-evidence-and-state" {
                "worker capability enforcement scope is unsupported"
            } else {
                ""
            }
        } else if enforcement != "worker-evidence-and-state" {
            "isolated worker is missing worker-evidence-and-state enforcement"
        } else if actual_evidence != Some(expected_evidence) {
            "worker start must use the launcher-issued isolated evidence path"
        } else if expected_token.is_empty() || actual_token != expected_token {
            "worker start must use the launcher-issued single-use reservation token"
        } else {
            ""
        };
        Some(json!({"ok": error.is_empty(), "error": error}))
    }

    fn worker_evidence(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 8 {
            return None;
        }
        let under_root = Self::b(obj, "under_worker_root")?;
        let parts_len = obj.get("relative_parts_len")?.as_u64()?;
        let filename = obj.get("filename")?.as_str()?;
        let root_symlink = Self::b(obj, "root_is_symlink")?;
        let parent_dir = Self::b(obj, "parent_is_dir")?;
        let parent_symlink = Self::b(obj, "parent_is_symlink")?;
        let has_token = Self::b(obj, "has_token")?;
        let token_matches = Self::b(obj, "token_matches")?;

        let error = if !under_root {
            if has_token {
                "worker reservation tokens are valid only under the project worker evidence root"
            } else {
                ""
            }
        } else if parts_len != 2 || filename != "preflight.json" {
            "worker evidence must use one reserved worker directory and preflight.json"
        } else if root_symlink {
            "worker evidence root must not resolve through a symlink"
        } else if !parent_dir || parent_symlink {
            "worker evidence directory must already be exclusively reserved and must not be a symlink"
        } else if !has_token {
            "worker evidence requires a single-use worker reservation token"
        } else if !token_matches {
            "worker reservation token does not match this evidence path"
        } else {
            ""
        };
        Some(json!({"ok": error.is_empty(), "error": error}))
    }

    fn route_command(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 14 {
            return None;
        }
        let script = obj.get("script")?.as_str()?;
        let command = obj.get("command")?.as_str()?;
        let project = obj.get("project")?.as_str()?;
        if script.is_empty() || command.is_empty() || project.is_empty() {
            return None;
        }
        let request = obj.get("request")?.as_str()?;
        let request_classified = Self::b(obj, "request_classified")?;
        let classification_evidence = obj.get("classification_evidence")?.as_str()?;
        let continuation_scope = obj.get("continuation_scope")?.as_str()?;
        let intent_envelope = obj.get("intent_envelope")?.as_str()?;
        let approval_record = obj.get("approval_record")?.as_str()?;
        let runtime_session_id = obj.get("runtime_session_id")?.as_str()?;
        let parent_evidence = obj.get("parent_evidence")?.as_str()?;
        let platforms = Self::str_list(obj.get("platforms")?)?;
        let concerns = Self::str_list(obj.get("concerns")?)?;
        let surface_paths = Self::str_list(obj.get("surface_paths")?)?;

        let mut argv = vec![
            "python3",
            script,
            "route",
            command,
            "--format",
            "json",
            "--project",
            project,
        ];
        if request_classified {
            argv.extend([
                "--request-classified",
                "--classification-evidence",
                classification_evidence,
            ]);
            if !request.is_empty() {
                argv.extend(["--request", request]);
            }
        } else {
            argv.extend(["--request", request]);
        }
        for (flag, value) in [
            ("--continuation-scope", continuation_scope),
            ("--intent-envelope", intent_envelope),
            ("--approval-record", approval_record),
            ("--runtime-session-id", runtime_session_id),
            ("--parent-evidence", parent_evidence),
        ] {
            if !value.is_empty() {
                argv.extend([flag, value]);
            }
        }
        for (flag, items) in [
            ("--platform", &platforms),
            ("--concern", &concerns),
            ("--surface-path", &surface_paths),
        ] {
            for item in items {
                argv.extend([flag, *item]);
            }
        }
        Some(json!({"argv": argv}))
    }

    fn read_only_mode(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 2 {
            return None;
        }
        let command = obj.get("command")?.as_str()?;
        if command.is_empty() || command.len() > MAX_CMD_LEN {
            return None;
        }
        let requested = Self::b(obj, "requested_read_only")?;
        let floor = match command {
            "ambiguity" | "analysis" | "docs-review" | "review" | "triage" | "plan"
            | "planning" => "read",
            "small-change" | "bugfix" | "build" | "code-simplify" | "docs" | "writing"
            | "editorial" | "feature" | "multi-agent" | "prd" | "product" | "refactor"
            | "retrospective" | "spec" | "task" | "test" | "webperf" | "workflow-setup" => {
                "local_write"
            }
            "cleanup" | "commit" | "git_commit" => "git_write",
            "release" | "ship" | "pr" | "pull-request" => "external_write",
            _ => "external_write",
        };
        let read_only = requested || floor == "read";
        Some(json!({
            "route_minimum_effect": floor,
            "read_only": read_only,
            "skip_vibeguard": read_only,
        }))
    }

    fn b(map: &Map<String, Value>, key: &str) -> Option<bool> {
        map.get(key)?.as_bool()
    }

    fn str_list(value: &Value) -> Option<Vec<&str>> {
        let arr = value.as_array()?;
        if arr.len() > MAX_LIST_ITEMS {
            return None;
        }
        arr.iter().map(Value::as_str).collect()
    }
}

#[cfg(test)]
#[path = "preflight_policy_tests.rs"]
mod tests;
