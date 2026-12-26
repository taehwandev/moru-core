//! owner: review packet nested definition line ownership.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, Git, source reads, process execution and writes.
//! callers/tests: completion_process, agent_review_packet, test_agent_review_packet_policy_native.
//! verification: review packet Python tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if payload.as_object()?.len() != 1 || rows.len() > 512 {
        return None;
    }
    let mut owner: Option<(u64, u64, &[Value])> = None;
    let mut borrowed = Vec::with_capacity(rows.len());
    for row in rows {
        let fields = row.as_array()?;
        let [start, end, name] = fields.as_slice() else {
            return None;
        };
        let (start, end, name) = (start.as_u64()?, end.as_u64()?, name.as_array()?.as_slice());
        if start == 0 || start > end || name.is_empty() || !name.iter().all(Value::is_u64) {
            return None;
        }
        let share = owner.is_some_and(|(first, last, prefix)| {
            first < start && end <= last && name.len() > prefix.len() && name.starts_with(prefix)
        });
        borrowed.push(share);
        if !share {
            owner = Some((start, end, name));
        }
    }
    Some(json!({"borrowed": borrowed}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requires_both_containment_and_a_strict_qualified_prefix() {
        let request = json!({"rows":[
            [1,10,[0]], [2,7,[0,1]], [3,4,[0,1,2]], [8,9,[3]], [11,12,[3,4]]
        ]});
        assert_eq!(
            select(&request),
            Some(json!({"borrowed":[false,true,true,false,false]}))
        );
        assert_eq!(select(&json!({"rows":[[2,1,[0]]]})), None);
    }
}
