//! owner: compact offline score ordinals; allowed imports: parent selection, serde, serde_json and std;
//! forbidden imports: files, retrieval, policy and scoring rules;
//! callers/tests: workflow_query_offline and WorkflowOfflineFileTests;
//! verification: dense parity, pending ordinals, malformed indices and signed slicing.
use super::Selection;
use serde_json::{json, Value};
use std::collections::BTreeMap;

#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Bases {
    size: usize,
    nonzero: Vec<(usize, i64)>,
}

pub(super) fn rank(mut payload: Value) -> Option<Selection> {
    if payload.get("ordered_scores")?.get("order").is_some() {
        // No remapping is needed. Boosts, deferred work and facets still
        // address the original ordinal, including every equal-score tie.
        payload["ordered_scores"] = dense(payload.get("ordered_scores")?)?;
        return super::select_rows(payload);
    }
    let order = project(&mut payload)?;
    let mut result = super::select_rows(payload)?;
    restore(&mut result, &order)?;
    Some(result)
}

fn dense(input: &Value) -> Option<Value> {
    let values = input.get("values")?.as_array()?;
    let order = input.get("order")?.as_str()?;
    if input.as_object()?.len() != 2
        || values.is_empty()
        || values.len() > 95
        || order.len() <= values.len()
    {
        return None;
    }
    let mut seen = std::collections::HashSet::new();
    for value in values {
        if !seen.insert(value.as_i64()?) {
            return None;
        }
    }
    // Allocation is proportional to the actual message, never a declared size.
    let mut rows = Vec::with_capacity(order.len());
    let mut used = 0;
    for byte in order.bytes() {
        let index = usize::from(byte.checked_sub(b' ')?);
        if index > used {
            return None;
        }
        rows.push(values.get(index)?.clone());
        used += usize::from(index == used);
    }
    (used == values.len()).then_some(Value::Array(rows))
}

// Absent rows start at zero. Only a pending field or boost can make one
// eligible. Keep their union in original order, without allocating by size.
fn project(payload: &mut Value) -> Option<Vec<usize>> {
    let bases: Bases = serde_json::from_value(payload.get_mut("ordered_scores")?.take()).ok()?;
    let mut scores = BTreeMap::new();
    let mut last = None;
    for (slot, value) in bases.nonzero {
        if slot >= bases.size || value == 0 || last.is_some_and(|old| old >= slot) {
            return None;
        }
        scores.insert(slot, value);
        last = Some(slot);
    }
    let joins = ["/boosts/members", "/deferred/fields"];
    for key in joins {
        if let Some(members) = payload.pointer(key) {
            for row in members.as_array()? {
                let slot = usize::try_from(row.get(0)?.as_u64()?).ok()?;
                if slot >= bases.size {
                    return None;
                }
                scores.entry(slot).or_insert(0);
            }
        }
    }
    let (order, values): (Vec<_>, Vec<_>) = scores.into_iter().unzip();
    payload["ordered_scores"] = json!(values);
    for key in joins {
        if let Some(members) = payload.pointer_mut(key) {
            for row in members.as_array_mut()? {
                let slot = usize::try_from(row.get(0)?.as_u64()?).ok()?;
                row[0] = json!(order.binary_search(&slot).ok()?);
            }
        }
    }
    // Facet keys address the boost plan, not the inventory. Only the
    // slot form needs translation. Validate even discarded memberships.
    if let Some(groups) = payload.get_mut("facet_slots") {
        for group in groups.as_array_mut()? {
            let [_, docs, concerns] = group.as_array_mut()?.as_mut_slice() else {
                return None;
            };
            for members in [docs, concerns] {
                let mut kept = Vec::new();
                for member in members.as_array()? {
                    let slot = usize::try_from(member.as_u64()?).ok()?;
                    if slot >= bases.size {
                        return None;
                    }
                    if let Ok(index) = order.binary_search(&slot) {
                        kept.push(Value::from(index));
                    }
                }
                *members = Value::Array(kept);
            }
        }
    }
    Some(order)
}

fn restore(result: &mut Selection, order: &[usize]) -> Option<()> {
    // Titles, deferred scores and pending masks already follow document
    // order. Translate only the rows that carry inventory ordinals.
    match result {
        Selection::Ranked(rows) | Selection::Mixed { ranked: rows, .. } => {
            for (index, _) in rows {
                *index = *order.get(*index)?;
            }
        }
        Selection::Weighted { weighted, .. } => {
            for (index, _, _) in weighted {
                *index = *order.get(*index)?;
            }
        }
        Selection::Partial {
            fixed, adjustable, ..
        } => {
            for (index, _, _) in fixed.iter_mut().chain(adjustable) {
                *index = *order.get(*index)?;
            }
        }
        Selection::Recovery(_) => {}
    }
    Some(())
}

#[test]
fn dense_ordinals_preserve_signed_ranking_and_pending_joins() {
    let mut input = json!({"ordered_scores":[8,8,1,-1,-4,0,-1], "limit":-1,
        "facet_slots":[["topic",[1],[6]]],
        "boosts":{"plan":{"facets":[[80,[0]]],"groups":[],"rank_base":80,"rank_step":5},
                  "members":[[6,0]]},
        "deferred":{"raw":[["x"],2],"expanded":[[],1],"unicode_version":"0.0.0",
            "partial_fields":true,"rank_partial":true,"fields":[[5,{"markdown":"# X","description":""}]]}
    });
    let compact = json!({"values":[8,1,-1,-4,0],"order":"  !\"#$\""});
    for body in ["# X", "# ΟΣ"] {
        input["deferred"]["fields"][0][1]["markdown"] = json!(body);
        let expected = json!(super::select(input.clone()).unwrap());
        let mut packed = input.clone();
        packed["ordered_scores"] = compact.clone();
        assert_eq!(json!(super::select(packed).unwrap()), expected);
    }
    for bad in [
        json!({"values":[1,1],"order":" ! "}),
        json!({"values":[1,2],"order":"!  "}),
        json!({"values":[1,2],"order":"   "}),
        json!({"values":[1],"order":" !"}),
        json!({"values":[false],"order":"  "}),
        json!({"values":[1],"order":"\n "}),
        json!({"values":[1],"order":"  ","size":2}),
    ] {
        assert!(dense(&bad).is_none());
    }
}

#[test]
fn sparse_ordinals_do_not_allocate_by_count_or_hide_bad_references() {
    let input = json!({"ordered_scores":{"size":1_000_000_000,"nonzero":[[999_999_999,2]]},
                       "facet_slots":[["unused",[1],[]]],"limit":1});
    assert_eq!(
        json!(super::select(input.clone()).unwrap()),
        json!([[999_999_999, []]])
    );
    for bad in [
        json!([[1, 2], [1, 1]]),
        json!([[2, 1], [1, 1]]),
        json!([[1, 0]]),
        json!([[true, 1]]),
        json!([[1_000_000_000, 2]]),
        json!([[1, false]]),
    ] {
        let mut value = input.clone();
        value["ordered_scores"]["nonzero"] = bad;
        assert!(super::select(value).is_none());
    }
    let mut value = input.clone();
    value["facet_slots"][0][1] = json!([1_000_000_000]);
    assert!(super::select(value).is_none());
    let mut value = input;
    value["boosts"] = json!({"members":[[1_000_000_000,0]]});
    assert!(project(&mut value).is_none());
}
