//! owner: sub-run inbox delivery blockers; allowed imports: serde_json;
//! forbidden imports: filesystem, subprocesses, receipt writers;
//! callers/tests: agent_sub_run.py, test_agent_sub_run_policy_native.py;
//! verification: rustfmt and focused inbox closeout tests.

use serde_json::{json, Value};

pub(super) fn classify(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(1..=512).contains(&rows.len()) {
        return None;
    }
    let mut reasons = Vec::with_capacity(rows.len());
    for row in rows {
        let state = row.get("state")?.as_str()?;
        let reason = match state {
            "pending" => Some("not started yet"),
            "unpublished" => Some("status not published"),
            "starting" | "running" | "paused" | "permission_needed" | "decision_needed" => {
                Some(state)
            }
            "done" if !row.get("readonly")?.as_bool()? => match row.get("closeout")?.as_str()? {
                value @ ("unverified" | "not_finished") => Some(value),
                "missing" if row.get("continued")?.as_bool()? => Some("closeout not published"),
                "missing" | "other" => None,
                _ => return None,
            },
            "done" | "other" => None,
            _ => return None,
        };
        reasons.push(reason);
    }
    Some(json!({"reasons": reasons}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn continued_writes_need_closeout() {
        let input = json!({"rows":[
            {"state":"done","readonly":true},
            {"state":"done","readonly":false,"continued":true,"closeout":"missing"},
            {"state":"paused"}
        ]});
        assert_eq!(
            classify(&input),
            Some(json!({"reasons":[null,"closeout not published","paused"]}))
        );
        assert!(classify(&json!({"rows":[{"state":"done","readonly":1}]})).is_none());
    }
}
