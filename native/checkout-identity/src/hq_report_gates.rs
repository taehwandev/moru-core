//! owner: successful HQ gate selection in first-success order.
//! allowed imports: serde_json and std collections.
//! forbidden imports: filesystem, environment, subprocesses and report writes.
//! callers/tests: completion_process, finish_report_output, test_agent_hq_report_policy_native.
//! verification: focused HQ report parity tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};
use std::collections::HashSet;

pub(super) struct ReportGates;

impl ReportGates {
    pub(super) fn probe(input: &Value) -> Option<Value> {
        let rows = input.get("signals")?.as_array()?;
        if input.as_object()?.len() != 1 || rows.len() > 4096 {
            return None;
        }
        Some(json!({"gates": Self::select(rows, true)?}))
    }

    pub(super) fn select(rows: &[Value], allow_numbers: bool) -> Option<Vec<&Value>> {
        let mut names = HashSet::new();
        let mut numbers = HashSet::new();
        let mut gates = Vec::new();
        for row in rows {
            let gate = row.get("gate")?;
            let passed = row.get("signal")?.as_str()? == "SUCCESS";
            let include = match gate.as_str() {
                Some(name) => passed && !name.is_empty() && names.insert(name),
                None if allow_numbers => {
                    let id = gate.as_i64()?;
                    passed && id != 0 && numbers.insert(id)
                }
                None => return None,
            };
            if include {
                gates.push(gate);
            }
        }
        Some(gates)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn failed_rows_do_not_reserve_positions() {
        let input = json!({"signals":[
            {"gate":1,"signal":"FAIL"}, {"gate":"1","signal":"SUCCESS"},
            {"gate":1,"signal":"SUCCESS"}, {"gate":1,"signal":"SUCCESS"},
            {"gate":0,"signal":"SUCCESS"}, {"gate":"","signal":"SUCCESS"}
        ]});
        assert_eq!(ReportGates::probe(&input), Some(json!({"gates":["1",1]})));
        assert!(ReportGates::select(input["signals"].as_array().unwrap(), false).is_none());
    }
}
