//! owner: changed-definition span matching, helper filtering and context section slicing.
//! allowed imports: std collections and serde_json.
//! forbidden imports: file reads, source execution, provider calls and Git operations.
//! callers/tests: agent_review_packet_context and packet context parity fixtures.
//! verification: smallest enclosing span selection, direct helper order and exact line slicing.
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

pub(super) struct ReviewPacketContextPlan;

impl ReviewPacketContextPlan {
    pub(super) fn plan(payload: &Value) -> Option<Value> {
        let mode = payload.get("mode")?.as_str()?;
        match mode {
            "changed_defs" => Self::changed_defs(payload),
            "helpers" => Self::helpers(payload),
            "sections" => Self::sections(payload),
            _ => None,
        }
    }

    fn changed_defs(payload: &Value) -> Option<Value> {
        let spans: Vec<(&str, usize, usize)> = payload
            .get("func_spans")?
            .as_array()?
            .iter()
            .map(|row| {
                let arr = row.as_array()?;
                if arr.len() != 3 {
                    return None;
                }
                Some((
                    arr[0].as_str()?,
                    usize::try_from(arr[1].as_u64()?).ok()?,
                    usize::try_from(arr[2].as_u64()?).ok()?,
                ))
            })
            .collect::<Option<_>>()?;
        let lines: Vec<usize> = payload
            .get("changed_lines")?
            .as_array()?
            .iter()
            .map(|v| usize::try_from(v.as_u64()?).ok())
            .collect::<Option<_>>()?;
        let mut names: Vec<&str> = Vec::new();
        let mut seen: HashSet<&str> = HashSet::new();
        let mut unindexed = false;
        for line in lines {
            let best = spans
                .iter()
                .filter(|&&(_, start, end)| start <= line && line <= end)
                .min_by_key(|&&(name, start, end)| (end.saturating_sub(start), name));
            match best {
                Some(&(name, _, _)) => {
                    if seen.insert(name) {
                        names.push(name);
                    }
                }
                None => unindexed = true,
            }
        }
        Some(json!({"names": names, "unindexed": unindexed}))
    }

    fn helpers(payload: &Value) -> Option<Value> {
        let mut available: HashSet<&str> = payload
            .get("func_names")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;
        let mut found = Vec::new();
        if let Some(calls) = payload.get("calls") {
            let calls = calls.as_array()?;
            // Exclude every changed definition, including later owners with no calls.
            for row in calls {
                available.remove(row.get(0)?.as_str()?);
            }
            for row in calls {
                let [name, candidates] = row.as_array()?.as_slice() else {
                    return None;
                };
                let owner = name
                    .as_str()?
                    .rsplit_once('.')
                    .map_or("", |(prefix, _)| prefix);
                for call in candidates.as_array()? {
                    let [member, target] = call.as_array()?.as_slice() else {
                        return None;
                    };
                    let target = target.as_str()?;
                    let qualified = member.as_bool()?.then(|| format!("{owner}.{target}"));
                    let callee = qualified.as_deref().unwrap_or(target);
                    if let Some(helper) = available.take(callee) {
                        found.push(helper);
                    }
                }
            }
        } else {
            // Older callers send a single owner and already qualified names.
            available.remove(payload.get("name")?.as_str()?);
            for candidate in payload.get("candidates")?.as_array()? {
                if let Some(helper) = available.take(candidate.as_str()?) {
                    found.push(helper);
                }
            }
        }
        Some(json!({"helpers": found}))
    }

    fn sections(payload: &Value) -> Option<Value> {
        let rel = payload.get("rel")?.as_str()?;
        let rows: Vec<&str> = payload
            .get("rows")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;
        let spans_map: HashMap<&str, (usize, usize)> = payload
            .get("spans")?
            .as_object()?
            .iter()
            .map(|(k, v)| {
                let arr = v.as_array()?;
                if arr.len() != 2 {
                    return None;
                }
                Some((
                    k.as_str(),
                    (
                        usize::try_from(arr[0].as_u64()?).ok()?,
                        usize::try_from(arr[1].as_u64()?).ok()?,
                    ),
                ))
            })
            .collect::<Option<_>>()?;
        let requests = payload.get("requests")?.as_array()?;
        let mut out = Vec::with_capacity(requests.len());
        for req in requests {
            let pair = req.as_array()?;
            if pair.len() != 2 {
                return None;
            }
            let (symbol, role) = (pair[0].as_str()?, pair[1].as_str()?);
            let &(start, end) = spans_map.get(symbol)?;
            if start == 0 || end < start || end > rows.len() {
                return None;
            }
            out.push(json!({
                "path": rel,
                "symbol": symbol,
                "role": role,
                "start_line": start,
                "end_line": end,
                "lines": &rows[(start - 1)..end],
            }));
        }
        Some(json!({"sections": out}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn direct_calls_exclude_all_changed_owners_and_share_first_seen_order() {
        let mut payload = json!({
            "mode": "helpers",
            "func_names": ["C.run", "C.next", "C.step", "shared", "D.run", "D.step", "step"],
            "calls": [
                ["C.run", [[true, "next"], [true, "step"], [false, "shared"], [true, "run"]]],
                ["D.run", [[false, "shared"], [true, "step"], [false, "unknown"]]],
                ["C.next", []]
            ]
        });
        assert_eq!(
            ReviewPacketContextPlan::plan(&payload),
            Some(json!({"helpers": ["C.step", "shared", "D.step"]}))
        );
        payload["calls"][0][1][0][0] = json!(1);
        assert!(ReviewPacketContextPlan::plan(&payload).is_none());
    }

    #[test]
    fn selects_smallest_enclosing_span_and_filters_direct_helpers() {
        let defs = ReviewPacketContextPlan::plan(&json!({
            "mode": "changed_defs",
            "func_spans": [["outer", 1, 20], ["outer.inner", 5, 10]],
            "changed_lines": [7, 25],
        }))
        .expect("changed_defs");
        assert_eq!(defs, json!({"names": ["outer.inner"], "unindexed": true}));

        let helpers = ReviewPacketContextPlan::plan(&json!({
            "mode": "helpers",
            "name": "run",
            "func_names": ["run", "helper_a", "helper_b"],
            "candidates": ["run", "helper_b", "unknown", "helper_b", "helper_a"],
        }))
        .expect("helpers");
        assert_eq!(helpers, json!({"helpers": ["helper_b", "helper_a"]}));
    }
}
