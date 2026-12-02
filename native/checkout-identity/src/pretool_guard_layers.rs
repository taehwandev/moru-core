//! owner: Hard Safety Guard vs Optional PreToolUse layer fault-isolation contract;
//! allowed imports: Rust stdlib and workflow_core_profile;
//! forbidden imports: subprocess execution, network access, file mutation, or
//! bypassing any hard safety guard;
//! callers/tests: core_profile_cli, unit tests in this module;
//! verification: cargo test pretool_guard_layers.

use std::path::Path;

use crate::workflow_core_profile::WorkflowCoreProfile;

pub struct PretoolGuardLayers;

impl PretoolGuardLayers {
    #[allow(dead_code)]
    pub const HARD_SAFETY_GUARDS: &'static [&'static str] = &[
        "checkout_removal",
        "read_only_mutation",
        "worktree_isolation",
        "publication_hold",
        "workflow_entry",
    ];

    #[allow(dead_code)]
    pub const OPTIONAL_PRETOOL_LAYERS: &'static [&'static str] = &[
        "hidden_worker",
        "unread_required_docs",
        "scope_firewall",
        "file_sprawl_budget",
        "auto_start",
    ];

    pub fn should_skip_optional_sprawl(env_val: Option<&str>, project: Option<&Path>) -> bool {
        WorkflowCoreProfile::is_core_profile(env_val, project)
    }

    #[allow(dead_code)]
    pub fn run_optional_advisory<F, E>(layer: &str, f: F, mut on_error: E) -> bool
    where
        F: FnOnce() -> Result<(), String>,
        E: FnMut(&str, String),
    {
        match f() {
            Ok(()) => true,
            Err(err) => {
                on_error(layer, format!("optional {layer} check was skipped: {err}"));
                false
            }
        }
    }

    #[allow(dead_code)]
    pub fn run_optional_denial<T, F, E>(layer: &str, f: F, mut on_error: E) -> Option<T>
    where
        F: FnOnce() -> Result<Option<T>, String>,
        E: FnMut(&str, String),
    {
        match f() {
            Ok(val) => val,
            Err(err) => {
                on_error(layer, format!("optional {layer} check was skipped: {err}"));
                None
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashSet;

    #[test]
    fn guard_layers_are_disjoint_and_fault_isolated() {
        let hard: HashSet<&str> = PretoolGuardLayers::HARD_SAFETY_GUARDS.iter().copied().collect();
        let opt: HashSet<&str> = PretoolGuardLayers::OPTIONAL_PRETOOL_LAYERS.iter().copied().collect();
        assert!(hard.is_disjoint(&opt));

        let mut logged = Vec::new();
        let ok = PretoolGuardLayers::run_optional_advisory(
            "unread_required_docs",
            || Err("boom".to_owned()),
            |layer, msg| logged.push((layer.to_owned(), msg)),
        );
        assert!(!ok);
        assert_eq!(logged.len(), 1);
        assert!(logged[0].1.contains("optional unread_required_docs"));

        let denied: Option<String> = PretoolGuardLayers::run_optional_denial(
            "hidden_worker",
            || Err("crash".to_owned()),
            |layer, msg| logged.push((layer.to_owned(), msg)),
        );
        assert!(denied.is_none());
        assert_eq!(logged.len(), 2);

        assert!(PretoolGuardLayers::should_skip_optional_sprawl(Some("core"), None));
        assert!(!PretoolGuardLayers::should_skip_optional_sprawl(Some("standard"), None));
    }
}
