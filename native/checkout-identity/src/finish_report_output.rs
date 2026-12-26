//! Owner: offline finish report projections.
//! Allowed imports: JSON and collections.
//! Forbidden imports: providers, Git, state writers.
//! Callers/tests: completion probe, HQ finish.
//! Verification: focused Python adapter tests and rustfmt.

use serde_json::{json, Value};
use std::collections::HashSet;

pub(super) fn probe(operation: &str, value: &Value) -> Option<Value> {
    match operation {
        "hq-finish-from-signals" => hq_finish(value),
        _ => None,
    }
}

fn signal(row: &Value) -> Option<(&str, &str)> {
    Some((row.get("gate")?.as_str()?, row.get("signal")?.as_str()?))
}

fn hq_finish(value: &Value) -> Option<Value> {
    let mut request = value.clone();
    let rows = request.as_object_mut()?.remove("signals")?;
    let mut seen = HashSet::new();
    let mut gates = Vec::new();
    for row in rows.as_array()? {
        let (gate, kind) = signal(row)?;
        if kind == "SUCCESS" && !gate.is_empty() && seen.insert(gate) {
            gates.push(gate);
        }
    }
    request["gates"] = json!(gates);
    super::hq_report_assembly::assemble(&request, false)
}
