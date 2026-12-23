//! owner: offline dispatch context; allowed imports: source guard, std IO, JSON;
//! forbidden imports: provider calls, capability policy, writes, worker launch;
//! callers/tests: workflow_dispatch through the launcher; profile and isolation fixtures.
use crate::pretool_guard::CallbackGuard;
use serde_json::{json, Value};
use std::{
    ffi::OsString,
    io::{self, Read},
};

pub(crate) struct DispatchContext;

impl DispatchContext {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        if args.len() != 2
            || args[1] != "select"
            || CallbackGuard::root(launcher, "dispatch-context-probe").is_none()
        {
            return 125;
        }
        let mut bytes = Vec::new();
        if io::stdin().take(8193).read_to_end(&mut bytes).is_err() || bytes.len() > 8192 {
            return 125;
        }
        let Some(result) = serde_json::from_slice::<Value>(&bytes)
            .ok()
            .and_then(|input| Self::select(&input))
        else {
            return 125;
        };
        if serde_json::to_writer(
            io::stdout().lock(),
            &json!({
                "schema_version": 1, "result": {"value": result}
            }),
        )
        .is_ok()
        {
            0
        } else {
            1
        }
    }

    fn select(input: &Value) -> Option<Value> {
        let parent: [&Value; 3] = input["parent"]
            .as_array()?
            .iter()
            .collect::<Vec<_>>()
            .try_into()
            .ok()?;
        let target: [&Value; 3] = input["target"]
            .as_array()?
            .iter()
            .collect::<Vec<_>>()
            .try_into()
            .ok()?;
        if parent.iter().chain(&target).any(|value| !value.is_string()) {
            return None;
        }
        let complete = parent.iter().all(|value| value.as_str() != Some(""));
        let isolated = input["isolated"].as_bool()?;
        let (mode, same, reason) = match input["phase"].as_str()? {
            "mechanical" if complete => {
                let same = parent[1] == "low" && parent[2] == target[2];
                let mode = match (isolated, same) {
                    (true, _) => "child",
                    (false, true) => "inline",
                    (false, false) => "native",
                };
                (mode, same, "resolved mechanical phase inherits the current model with low worker reasoning")
            }
            "reasoning" if isolated => (
                "child",
                parent == target,
                "explicit isolation requires a child process",
            ),
            "reasoning" => {
                let same = parent == target;
                let reason = match (complete, same) {
                    (false, _) => "parent profile is incomplete; continue inline",
                    (true, true) => "parent profile matches; continue inline",
                    (true, false) => {
                        "parent profile differs; continue inline without a nested Codex process"
                    }
                };
                ("inline", same, reason)
            }
            _ => return None,
        };
        Some(json!([mode, same, reason]))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dispatch_context_six_profiles() {
        let target = ["model", "low", "read-only"];
        for (phase, parent, isolated, mode, same, reason) in [
            (
                "reasoning",
                ["", "low", "read-only"],
                false,
                "inline",
                false,
                "parent profile is incomplete; continue inline",
            ),
            (
                "reasoning",
                target,
                false,
                "inline",
                true,
                "parent profile matches; continue inline",
            ),
            (
                "reasoning",
                ["other", "low", "read-only"],
                false,
                "inline",
                false,
                "parent profile differs; continue inline without a nested Codex process",
            ),
            (
                "mechanical",
                target,
                false,
                "inline",
                true,
                "resolved mechanical phase inherits the current model with low worker reasoning",
            ),
            (
                "mechanical",
                ["other", "high", "read-only"],
                false,
                "native",
                false,
                "resolved mechanical phase inherits the current model with low worker reasoning",
            ),
            (
                "mechanical",
                target,
                true,
                "child",
                true,
                "resolved mechanical phase inherits the current model with low worker reasoning",
            ),
        ] {
            assert_eq!(
                DispatchContext::select(&json!({
                    "phase": phase, "parent": parent, "target": target, "isolated": isolated,
                })),
                Some(json!([mode, same, reason]))
            );
        }
    }

    #[test]
    fn explicit_isolation_precedes_profile_completeness() {
        let target = ["model", "low", "read-only"];
        for parent in [target, ["", "", ""], ["other", "high", "workspace-write"]] {
            assert_eq!(
                DispatchContext::select(&json!({
                    "phase": "reasoning", "parent": parent, "target": target, "isolated": true,
                })),
                Some(json!([
                    "child",
                    parent == target,
                    "explicit isolation requires a child process"
                ]))
            );
        }
    }

    #[test]
    fn dispatch_context_declines_legacy_cases() {
        for (phase, isolated) in [
            ("mechanical", true),
            ("mechanical", false),
            ("unknown", false),
        ] {
            assert_eq!(
                DispatchContext::select(&json!({
                    "phase": phase, "parent": ["", "", ""],
                    "target": ["model", "low", "read-only"], "isolated": isolated,
                })),
                None
            );
        }
    }
}
