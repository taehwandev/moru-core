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
        let name = payload.get("name")?.as_str()?;
        let func_names: HashSet<&str> = payload
            .get("func_names")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;
        let candidates: Vec<&str> = payload
            .get("candidates")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;
        let mut found: Vec<&str> = Vec::new();
        let mut seen: HashSet<&str> = HashSet::new();
        for callee in candidates {
            if callee != name && func_names.contains(callee) && seen.insert(callee) {
                found.push(callee);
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
