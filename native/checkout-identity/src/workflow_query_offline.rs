//! owner: offline workflow query result selection and facets.
//! allowed imports: prepared JSON and in-memory ordering and membership.
//! forbidden imports: filesystem access, retrieval, runtime and policy catalogs.
//! callers/tests: WorkflowQueryProcess and test_workflow_query_text.
//! verification: positive scores, global ordering, signed limits and facet parity.
use serde::de::DeserializeOwned;
use serde_json::Value;
use std::collections::HashSet;
use std::hash::Hash;

fn slice_limit(bound: &Value) -> Option<i64> {
    // Larger unsigned bounds exceed every possible result length.
    bound.as_i64().or_else(|| bound.as_u64().map(|_| i64::MAX))
}

fn merged_groups<K: Eq + Hash + DeserializeOwned>(
    value: Value,
) -> Option<Vec<(String, HashSet<K>)>> {
    let groups: Vec<(String, HashSet<K>, Vec<K>)> = serde_json::from_value(value).ok()?;
    Some(
        groups
            .into_iter()
            .map(|(name, mut paths, concerns)| {
                paths.extend(concerns);
                (name, paths)
            })
            .collect(),
    )
}

pub(super) fn select(payload: Value) -> Option<Vec<(usize, Vec<String>)>> {
    let Value::Object(mut payload) = payload else {
        return None;
    };
    let limit = slice_limit(payload.get("limit")?)?;
    if payload.contains_key("ordered_scores") || payload.contains_key("facet_slots") {
        if payload.len() != 3 {
            return None;
        }
        let scores: Vec<i64> = serde_json::from_value(payload.remove("ordered_scores")?).ok()?;
        let facets = merged_groups::<usize>(payload.remove("facet_slots")?)?;
        if facets
            .iter()
            .any(|(_, slots)| slots.iter().any(|&i| i >= scores.len()))
        {
            return None;
        }
        // Path order is already known, including the stable order of duplicates.
        let rows: Vec<_> = scores.into_iter().enumerate().collect();
        return rank(&rows, &facets, limit);
    }
    let rows: Vec<(String, i64)> = serde_json::from_value(payload.remove("rows")?).ok()?;
    let facets: Vec<(String, HashSet<String>)> =
        match (payload.remove("facet_groups"), payload.remove("facets")) {
            (Some(groups), None) => merged_groups(groups)?,
            (None, Some(legacy)) => serde_json::from_value(legacy).ok()?,
            _ => return None,
        };
    rank(&rows, &facets, limit)
}

fn rank<K: Ord + Hash>(
    rows: &[(K, i64)],
    facets: &[(String, HashSet<K>)],
    limit: i64,
) -> Option<Vec<(usize, Vec<String>)>> {
    let mut ranked: Vec<_> = rows
        .iter()
        .enumerate()
        .filter(|(_, (_, score))| *score > 0)
        .collect();
    let count = usize::try_from(limit.unsigned_abs()).unwrap_or(usize::MAX);
    let end = if limit < 0 {
        ranked.len().saturating_sub(count)
    } else {
        count.min(ranked.len())
    };
    if end == 0 {
        return Some(Vec::new());
    }
    // Carry input order through partitioning to match Python's stable sort.
    type Entry<'a, T> = (usize, &'a (T, i64));
    let order = |(i, (a, x)): &Entry<'_, K>, (j, (b, y)): &Entry<'_, K>| {
        y.cmp(x).then_with(|| a.cmp(b)).then_with(|| i.cmp(j))
    };
    if end < ranked.len() {
        ranked.select_nth_unstable_by(end, order);
        ranked.truncate(end);
    }
    ranked.sort_unstable_by(order);
    Some(
        ranked
            .into_iter()
            .map(|(index, (path, _))| {
                let names = facets
                    .iter()
                    .filter(|(_, paths)| paths.contains(path))
                    .map(|(name, _)| name.clone())
                    .collect();
                (index, names)
            })
            .collect(),
    )
}

#[cfg(test)]
mod tests {
    use super::select;
    use serde_json::json;

    #[test]
    fn ordered_scores_match_path_ties_signed_slices_and_overlapping_facets() {
        let mut compact = json!({"ordered_scores":[2,2,-1,3,0,2],
            "facet_slots":[["x",[0,1],[0,1,5]],["x",[0,1],[]]]});
        let mut legacy = json!({"rows":[["a",2],["a",2],["b",-1],["c",3],["d",0],["한",2]],
            "facet_groups":[["x",["a"],["a","한"]],["x",["a"],[]]]});
        for limit in [-5, -1, 0, 2, 4, 8] {
            compact["limit"] = json!(limit);
            legacy["limit"] = json!(limit);
            let expected = select(legacy.clone()).unwrap();
            assert_eq!(select(compact.clone()), Some(expected));
        }
    }

    #[test]
    fn compact_ranking_declines_invalid_slots_and_ambiguous_inputs() {
        let input = json!({"ordered_scores":[1],"limit":1,"facet_slots":[["x",[],[]]]});
        for slot in [json!(true), json!(-1), json!(1), json!("0")] {
            let mut bad = input.clone();
            bad["facet_slots"][0][2] = json!([slot]);
            assert!(select(bad).is_none());
        }
        for key in ["rows", "facet_groups", "facets"] {
            let mut bad = input.clone();
            bad[key] = json!([]);
            assert!(select(bad).is_none());
        }
        let mut bad = input;
        bad["ordered_scores"] = json!([true]);
        assert!(select(bad).is_none());
    }

    #[test]
    fn merges_per_facet_and_rejects_ambiguous_payloads() {
        let mut data = json!({"rows":[["a",1],["b",1]],"limit":2,
            "facet_groups":[["tag",["a"],["a","b"]]]});
        assert_eq!(
            select(data.clone()).unwrap(),
            vec![
                (0, vec![String::from("tag")]),
                (1, vec![String::from("tag")])
            ]
        );
        data["facets"] = json!([]);
        assert!(select(data).is_none());
    }

    #[test]
    fn unsigned_limits_preserve_the_full_positive_prefix() {
        let mut data = json!({"rows":[["a",1],["b",2],["c",0]],"facets":[],"limit":u64::MAX});
        assert_eq!(
            select(data.clone()).unwrap(),
            vec![(1, vec![]), (0, vec![])]
        );
        for invalid in [json!(true), json!(1.5), json!("2"), json!(null)] {
            data["limit"] = invalid;
            assert!(select(data.clone()).is_none());
        }
    }

    #[test]
    fn signed_prefix_keeps_duplicate_order_and_repeated_facets() {
        for (limit, expected) in [
            (i64::MIN, vec![]),
            (-2, vec![3, 1]),
            (0, vec![]),
            (2, vec![3, 1]),
            (i64::MAX, vec![3, 1, 4, 0]),
        ] {
            let selected = select(json!({
                "rows": [["한",2],["a",2],["x",0],["z",3],["a",2],["n",-1]],
                "facets": [["one",["a"]],["one",["a"]]], "limit":limit
            }))
            .unwrap();
            assert_eq!(selected.iter().map(|r| r.0).collect::<Vec<_>>(), expected);
            for (index, names) in selected {
                if index == 1 || index == 4 {
                    assert_eq!(names, vec!["one", "one"]);
                } else {
                    assert!(names.is_empty());
                }
            }
        }
        assert!(select(json!({"rows":[["a",false]],"facets":[],"limit":0})).is_none());
    }
}
