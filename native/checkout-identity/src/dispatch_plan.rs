//! owner: dispatch plan validation over admitted worker records and text presence;
//! allowed imports: serde, serde_json, std collections and PythonText;
//! forbidden imports: workers, process execution, filesystem, authorization and state;
//! callers/tests: agent_delegation_plan, test_dispatch_plan_native;
//! verification: ordered diagnostics, isolation, scope and malformed-reply fixtures.
use crate::python_text::PythonText;
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::HashSet;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Plan {
    schema_version: Option<i64>,
    parallel: bool,
    workers: Vec<Worker>,
    worker_id: Option<String>,
    review: Review,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Worker {
    id: String,
    role: bool,
    owned_scope: Vec<String>,
    forbidden_scope: Vec<bool>,
    contract_text: bool,
    contract_object: bool,
    acceptance: Vec<bool>,
    verification: Vec<bool>,
    // None means shared, false means an invalid explicit declaration.
    isolation: Option<bool>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Review {
    owner: bool,
    integration_owner: bool,
    contract_drift_check: bool,
    final_verification: Vec<bool>,
}

pub(super) fn validate(payload: &Value) -> Option<Value> {
    let plan = Plan::deserialize(payload).ok()?;
    let count: usize = plan.workers.iter().map(|w| w.owned_scope.len()).sum();
    if !(1..=128).contains(&plan.workers.len()) || count > 256 {
        return None;
    }
    let mut failures = Vec::new();
    if plan.schema_version != Some(1) {
        failures.push("agent delegation plan has an unsupported schema_version".into());
    }
    if !plan.parallel {
        failures.push(
            "agent delegation plan mode must be parallel for delegated or multi-agent work".into(),
        );
    }

    let mut selected = None;
    let mut ids = HashSet::new();
    let mut scopes = Vec::new();
    for (index, worker) in plan.workers.iter().enumerate() {
        if worker.id.len() > 512 || worker.owned_scope.iter().any(|scope| scope.len() > 1024) {
            return None;
        }
        let number = index + 1;
        let label = format!("agent delegation plan worker {number}");
        let id = worker.id.trim_matches(PythonText::whitespace);
        if plan.worker_id.as_deref() == Some(id) {
            selected = Some((index, worker.isolation == Some(true)));
        }
        if id.is_empty() {
            failures.push(format!("{label} missing non-empty id"));
        }
        if !worker.role {
            failures.push(format!("{label} missing non-empty role"));
        }
        if worker.owned_scope.is_empty()
            || worker
                .owned_scope
                .iter()
                .any(|s| s.trim_matches(PythonText::whitespace).is_empty())
        {
            failures.push(format!("{label} missing non-empty owned_scope list"));
        }
        check_list(
            &label,
            "forbidden_scope",
            &worker.forbidden_scope,
            &mut failures,
        )?;
        if !(worker.contract_text || worker.contract_object) {
            failures.push(format!("{label} missing contract"));
        }
        check_list(&label, "acceptance", &worker.acceptance, &mut failures)?;
        check_list(&label, "verification", &worker.verification, &mut failures)?;
        if worker.isolation == Some(false) {
            failures.push(format!("{label} isolation must be \"worktree\" when set"));
        }
        if !id.is_empty() && !ids.insert(id) {
            failures.push(format!("{label} duplicates id {id}"));
        }
        for path in &worker.owned_scope {
            let scope = path.trim_matches(PythonText::whitespace);
            if scope.is_empty() {
                continue;
            }
            if scope.starts_with('/')
                || scope.contains('\\')
                || scope.contains("//")
                || scope.split('/').any(|part| matches!(part, "." | ".."))
            {
                failures.push(format!(
                    "{label} owned_scope {} must be a normalized repo-relative POSIX path or glob",
                    PythonText::repr(scope)
                ));
                continue;
            }
            scopes.push((number, scope, worker.isolation == Some(true)));
        }
    }
    conflicts(&scopes, &mut failures)?;
    let review = plan.review;
    let label = "agent delegation plan integration_review";
    if !(review.owner || review.integration_owner) {
        failures.push(format!("{label} missing non-empty owner/integration_owner"));
    }
    if !review.contract_drift_check {
        failures.push(format!("{label} missing non-empty contract_drift_check"));
    }
    check_list(
        label,
        "final_verification",
        &review.final_verification,
        &mut failures,
    )?;
    let mut reply = json!({"worker_count":plan.workers.len(), "failures":failures});
    if plan.worker_id.is_some() && failures.is_empty() {
        reply["selected"] = json!(selected);
    }
    Some(reply)
}

fn check_list(label: &str, key: &str, fields: &[bool], failures: &mut Vec<String>) -> Option<()> {
    if fields.len() > 256 {
        return None;
    }
    if fields.is_empty() || fields.contains(&false) {
        failures.push(format!("{label} missing non-empty {key} list"));
    }
    Some(())
}

// A direct glob match necessarily lies under the same wildcard-free directory.
// The Python fallback also treats every ancestor/descendant of that directory
// as overlapping, so comparing those anchors covers both cases.
fn anchor(path: &str) -> (&str, bool) {
    let path = path.trim_end_matches('/');
    match path.find(['*', '?', '[', ']']) {
        Some(offset) => (path[..offset].rsplit_once('/').map_or("", |p| p.0), true),
        None => (path, false),
    }
}

fn prefix(left: &str, right: &str) -> bool {
    left.is_empty()
        || left == right
        || right
            .strip_prefix(left)
            .is_some_and(|tail| tail.starts_with('/'))
}

fn conflicts(scopes: &[(usize, &str, bool)], failures: &mut Vec<String>) -> Option<()> {
    let anchors: Vec<_> = scopes
        .iter()
        .map(|row| {
            let (path, glob) = anchor(row.1);
            let spaces = !glob && path.chars().any(PythonText::whitespace);
            (path, glob, spaces)
        })
        .collect();
    for (i, &(left, a, isolated)) in scopes.iter().enumerate() {
        let (base, glob, spaces) = anchors[i];
        for j in i + 1..scopes.len() {
            let (right, b, other_isolated) = scopes[j];
            if left == right || (isolated && other_isolated) {
                continue;
            }
            let (other, other_glob, other_spaces) = anchors[j];
            let ambiguous_literal = !glob && !other_glob && (spaces || other_spaces);
            if ambiguous_literal || prefix(base, other) || prefix(other, base) {
                if failures.len() >= 256 {
                    return None;
                }
                failures.push(format!("agent delegation plan workers {left} and {right} have overlapping owned_scope: {a} <> {b}; overlap requires both workers to declare worktree isolation"));
            }
        }
    }
    Some(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scope_overlap_is_ordered_and_skips_only_joint_isolation() {
        let mut errors = Vec::new();
        conflicts(
            &[
                (1, "src/*.py", true),
                (2, "src/lib", true),
                (3, "src/lib/a", false),
                (4, "docs/**", false),
            ],
            &mut errors,
        )
        .unwrap();
        assert_eq!(errors.len(), 2);
        assert!(errors[0].contains("workers 1 and 3"));
        assert!(errors[1].contains("workers 2 and 3"));
    }

    #[test]
    fn plan_preserves_metadata_and_rejects_aliases() {
        let worker = json!({"id":"a", "role":true, "owned_scope":["docs/**"],
            "forbidden_scope":[true], "contract_text":false, "contract_object":true,
            "acceptance":[true], "verification":[true], "isolation":null});
        let mut plan = json!({"schema_version":1, "parallel":true, "workers":[worker],
            "review":{"owner":false, "integration_owner":true, "contract_drift_check":true,
                      "final_verification":[true]}});
        assert_eq!(validate(&plan).unwrap()["failures"], json!([]));
        plan["worker_id"] = json!("a");
        assert_eq!(validate(&plan).unwrap()["selected"], json!([0, false]));
        plan["workers"][0]["isolation"] = json!(true);
        assert_eq!(validate(&plan).unwrap()["selected"], json!([0, true]));
        plan["workers"][0]["owned_scope"] = json!(["src/../docs/**"]);
        assert!(validate(&plan).unwrap().get("selected").is_none());
        assert!(validate(&plan).unwrap()["failures"][0]
            .as_str()
            .unwrap()
            .contains("normalized"));
        plan["workers"][0]["owned_scope"] = json!([false]);
        assert!(validate(&plan).is_none());
    }
}
