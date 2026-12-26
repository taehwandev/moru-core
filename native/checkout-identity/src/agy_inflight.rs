//! owner: AGY Stop non-daemon background task evaluation over latest transcript steps;
//! allowed imports: JSON and std collections; forbidden imports: transcript reads, commands and marker writes;
//! callers/tests: completion_process, agy_hook_state and test_agy_hook_adapter;
//! verification: FIFO daemon pairing, settlement, restart and malformed input decline.
use serde_json::{json, Value};
use std::collections::{BTreeSet, VecDeque};

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let events = payload.get("events")?.as_array()?;
    if payload.as_object()?.len() != 1 || events.len() > 4096 {
        return None;
    }
    let mut pending = VecDeque::new();
    let mut running = BTreeSet::new();
    for event in events {
        let [kind, data] = event.as_array()?.as_slice() else {
            return None;
        };
        match kind.as_str()? {
            "plan" => {
                pending.clear();
                for flag in data.as_array()? {
                    pending.push_back(flag.as_bool()?);
                }
            }
            "result" => {
                // Even foreground and completed results consume one planner slot.
                let daemon = pending.pop_front().unwrap_or(false);
                if !data.is_null() {
                    let id = data.as_u64()?;
                    if !daemon {
                        running.insert(id);
                    }
                }
            }
            "done" => {
                running.remove(&data.as_u64()?);
            }
            "reset" if data.is_null() => running.clear(),
            _ => return None,
        }
    }
    Some(json!({"running": running}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pairing_and_settlement_are_ordered() {
        let mut input = json!({"events":[["plan",[false,true,false]],["result",null],
            ["result",0],["result",1],["result",2],["done",1]]});
        assert_eq!(probe(&input), Some(json!({"running":[2]})));
        input["events"]
            .as_array_mut()
            .unwrap()
            .push(json!(["reset", null]));
        assert_eq!(probe(&input), Some(json!({"running":[]})));
        input["events"][0] = json!(["plan", [1]]);
        assert!(probe(&input).is_none());
    }
}
