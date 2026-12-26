//! Owner: start preflight option selection and ordering.
//! Allowed imports: serde_json. Forbidden imports: process, filesystem, environment.
//! Callers/tests: agent-hook.py and test_agent_hook_compact_start_authority.
//! Verification: Python option-plan fixtures and rustfmt.

use serde_json::{json, Value};

pub(super) struct HookPreflightOptions;

impl HookPreflightOptions {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let classified = payload.get("classified")?.as_bool()?;
        let request = payload.get("request_present")?.as_bool()?;
        let counts = payload.get("counts")?.as_object()?;
        let mut options = vec!["--project", "--rules", "--command"];
        if classified {
            options.extend(["--request-classified", "--classification-evidence"]);
        }
        if !classified || request {
            options.push("--request");
        }
        let names = [
            "--continuation-scope",
            "--intent-envelope",
            "--approval-record",
            "--runtime-session-id",
            "--runtime",
            "--owner-message-evidence",
            "--platform",
            "--concern",
            "--surface-path",
            "--read-only",
            "--evidence",
            "--worker-reservation-token",
        ];
        if counts.len() != names.len() {
            return None;
        }
        for name in names {
            let count = counts.get(name)?.as_u64()?;
            let repeated = matches!(name, "--platform" | "--concern" | "--surface-path");
            if count > 4096 || (!repeated && count > 1) {
                return None;
            }
            options.extend(std::iter::repeat(name).take(count as usize));
        }
        Some(json!({"options": options}))
    }
}
