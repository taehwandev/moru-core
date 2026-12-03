//! owner: route retrospective hook and feedback policy validation.
//! allowed imports: bounded JSON and prepared policy values.
//! forbidden imports: filesystem, Git, network, and workflow state writes.
//! callers/tests: workflow_validate.py and workflow policy tests.
//! verification: strict Boolean identity, thresholds, and ordered findings.
use serde_json::{json, Value};

pub(crate) fn validate(input: &Value) -> Option<Value> {
    if input.as_object()?.len() != 4 {
        return None;
    }
    let hooks = input.get("optional_hooks")?.as_array()?;
    let [enabled, evaluation, gate, blocking, scope, threshold] =
        input.get("feedback")?.as_array()?.as_slice()
    else {
        return None;
    };
    if hooks.len() != 4 {
        return None;
    }
    let evaluation_gate = input.get("evaluation_gate")?.as_str()?;
    let blocking_scope = input.get("blocking_scope")?.as_str()?;
    let passed = hooks
        .iter()
        .map(|hook| hook.as_bool() == Some(false))
        .chain([
            enabled.as_bool() == Some(true),
            evaluation.as_bool() == Some(true),
            gate.as_str() == Some(evaluation_gate),
            blocking.as_bool() == Some(true),
            scope.as_str() == Some(blocking_scope),
            threshold.as_bool() == Some(true),
        ]);
    let invalid: Vec<_> = passed
        .enumerate()
        .filter_map(|(index, valid)| (!valid).then_some(index))
        .collect();
    Some(json!({"invalid": invalid}))
}
