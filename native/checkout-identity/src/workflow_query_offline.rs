//! owner: offline workflow query result selection and facets.
//! allowed imports: prepared JSON, workflow metadata scores, offline extraction and in-memory ordering.
//! forbidden imports: filesystem access, retrieval, runtime and policy catalogs.
//! callers/tests: WorkflowQueryProcess and test_workflow_query_text.
//! verification: positive scores, global ordering, signed limits and facet parity.
use crate::workflow_offline_score::OfflineScore;
use serde::de::DeserializeOwned;
use serde_json::{json, Value};
use std::collections::HashSet;
use std::hash::Hash;

#[path = "workflow_query_offline_sparse.rs"]
mod sparse;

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

#[derive(serde::Serialize)]
#[serde(untagged)]
enum Selection {
    Ranked(Vec<(usize, Vec<String>)>),
    Recovery(DeferredScores),
    Partial {
        fixed: Vec<(usize, Vec<String>, i64)>,
        adjustable: Vec<(usize, Vec<String>, i64)>,
        titles: Vec<String>,
        pending: Vec<(usize, Value)>,
    },
    Weighted {
        weighted: Vec<(usize, Vec<String>, i64)>,
        titles: Vec<String>,
    },
    Mixed {
        ranked: Vec<(usize, Vec<String>)>,
        scores: Vec<i64>,
        #[serde(skip_serializing_if = "Vec::is_empty")]
        titles: Vec<String>,
    },
}

#[derive(Default, serde::Serialize)]
struct DeferredScores {
    scores: Vec<i64>,
    titles: Vec<String>,
    pending: Vec<(usize, Value)>,
    #[serde(skip)]
    adjustable: Vec<usize>,
}

fn markdown_scores(
    deferred: &Value,
    bases: &[Value],
    result: &mut DeferredScores,
) -> Option<Vec<i64>> {
    let mut texts = Vec::new();
    let mut metadata = Vec::new();
    let documents = deferred.get("document_pool");
    let rows = match documents {
        Some(pool) if deferred.get("field_pool").is_some() && !pool.as_array()?.is_empty() => pool,
        Some(_) => return None,
        None => deferred.get("fields")?,
    };
    for row in rows.as_array()? {
        let (doc, boost) = if documents.is_some() {
            // A shared source has one unboosted score, independent of its
            // positions in the ranking and of the pre-folded field table.
            (row.as_object()?, 0)
        } else {
            let Some(doc) = row.get(1)?.as_object() else {
                continue;
            };
            if deferred.get("field_pool").is_some() {
                return None;
            }
            let index = usize::try_from(row.get(0)?.as_u64()?).ok()?;
            (doc, bases.get(index)?.as_i64()?)
        };
        if doc.len() != 2 {
            return None;
        }
        texts.push(doc.get("markdown")?);
        metadata.push((doc.get("description")?.as_str()?, boost));
    }
    if texts.is_empty() {
        return Some(Vec::new());
    }
    let mut extracted = super::offline_fields::batch(&json!({
        "texts": texts,
        "scoring": {
            "metadata": metadata, "unicode_version": deferred.get("unicode_version"),
            "partial_fields": deferred.get("partial_fields").cloned().unwrap_or(Value::Bool(false)),
            "raw": deferred.get("raw")?, "expanded": deferred.get("expanded")?
        }
    }))?;
    let mut scores = Vec::new();
    for row in extracted.get_mut("scored")?.as_array_mut()? {
        if let Some(fields) = row.as_object_mut() {
            result
                .pending
                .push((result.titles.len(), fields.remove("pending")?));
            result
                .titles
                .push(fields.get("title")?.as_str()?.to_owned());
            scores.push(fields.get("score")?.as_i64()?);
        } else {
            // A three-field row cannot be partially recovered (e.g. overflow).
            let (title, score): (String, i64) = serde_json::from_value(row.take()).ok()?;
            result.titles.push(title);
            scores.push(score);
        }
    }
    Some(scores)
}

pub(super) fn select(payload: Value) -> Option<impl serde::Serialize> {
    if payload.get("ordered_scores").is_some_and(Value::is_object) {
        return sparse::rank(payload);
    }
    select_rows(payload)
}

fn select_rows(mut payload: Value) -> Option<Selection> {
    let rank_partial = match payload.pointer("/deferred/rank_partial") {
        Some(flag) => flag.as_bool()?,
        None => false,
    };
    let result = match payload.as_object_mut()?.remove("deferred") {
        Some(deferred) => score_deferred(&mut payload, &deferred)?,
        None => DeferredScores::default(),
    };
    if !result.pending.is_empty() && !rank_partial {
        return Some(Selection::Recovery(result));
    }
    let boosts = payload.as_object_mut()?.remove("boosts");
    if boosts.is_some() || !result.pending.is_empty() {
        return weighted_selection(payload, boosts, result);
    }
    let DeferredScores { scores, titles, .. } = result;
    let ranked = select_scored(payload)?;
    if scores.is_empty() {
        Some(Selection::Ranked(ranked))
    } else {
        Some(Selection::Mixed {
            ranked,
            scores,
            titles,
        })
    }
}

#[derive(Default)]
struct FacetKeys {
    count: Option<usize>,
    members: Vec<(usize, usize)>,
}

fn apply_boosts(payload: &mut Value, boosts: Value) -> Option<FacetKeys> {
    let plan = boosts.get("plan")?;
    if boosts.as_object()?.len() != 2 || plan.get("groups").is_none() {
        return None;
    }
    let weights = super::metadata::WorkflowQueryMetadata::merge_concern_boosts(plan)?;
    let mut keys = FacetKeys {
        count: payload.get("facet_keys").map(|_| weights.len()),
        members: Vec::new(),
    };
    let bases = payload.get_mut("ordered_scores")?.as_array_mut()?;
    let mut previous = None;
    // Keep repeated paths as separate score rows, but reject a second
    // contribution to the same row. Concern duplicates are handled above.
    for member in boosts.get("members")?.as_array()? {
        let [index, slot] = member.as_array()?.as_slice() else {
            return None;
        };
        let index = usize::try_from(index.as_u64()?).ok()?;
        let slot = usize::try_from(slot.as_u64()?).ok()?;
        if previous.is_some_and(|last| last >= index) {
            return None;
        }
        previous = Some(index);
        let base = bases.get_mut(index)?;
        *base = Value::from(base.as_i64()?.checked_add(*weights.get(slot)?)?);
        if keys.count.is_some() {
            keys.members.push((index, slot));
        }
    }
    Some(keys)
}

fn weighted_selection(
    mut payload: Value,
    boosts: Option<Value>,
    result: DeferredScores,
) -> Option<Selection> {
    let keys = match boosts {
        Some(boosts) => apply_boosts(&mut payload, boosts)?,
        None => FacetKeys::default(),
    };
    let mut limit = slice_limit(payload.get("limit")?)?;
    let (mut rows, facets) = ordered_inputs(payload.as_object_mut()?, keys.count)?;
    // Project names only for surviving rows. Repeated paths share a key
    // without expanding their memberships across the full inventory.
    let names = |index: usize| {
        if keys.count.is_none() {
            return facet_names(&facets, &index);
        }
        match keys.members.binary_search_by_key(&index, |&(row, _)| row) {
            Ok(i) => facet_names(&facets, &keys.members[i].1),
            Err(_) => Vec::new(),
        }
    };
    let mut adjustable = Vec::new();
    for index in result.adjustable {
        let (_, score) = rows.get_mut(index)?;
        adjustable.push((index, names(index), *score));
        // Retain ordinals for ties. Even a negative score can become positive.
        *score = 0;
    }
    // A fixed top-k prefix is sufficient for a positive limit. A negative
    // slice removes a suffix only once all corrections have been applied.
    if !adjustable.is_empty() && limit < 0 {
        limit = i64::MAX;
    }
    let weighted = rank(&rows, &[], limit)?
        .into_iter()
        .map(|(index, _)| (index, names(index), rows[index].1))
        .collect();
    let titles = result.titles;
    if adjustable.is_empty() {
        Some(Selection::Weighted { weighted, titles })
    } else {
        Some(Selection::Partial {
            fixed: weighted,
            adjustable,
            titles,
            pending: result.pending,
        })
    }
}

fn score_deferred(payload: &mut Value, deferred: &Value) -> Option<DeferredScores> {
    let bases = payload.get_mut("ordered_scores")?.as_array_mut()?;
    let mut result = DeferredScores::default();
    let documents = markdown_scores(deferred, bases, &mut result)?;
    let pooled = deferred.get("document_pool").is_some();
    let mut used = 0;
    let scorer = OfflineScore::prepare(deferred)?;
    let mut previous = None;
    for row in deferred.get("fields")?.as_array()? {
        let [slot, fields] = row.as_array()?.as_slice() else {
            return None;
        };
        let index = usize::try_from(slot.as_u64()?).ok()?;
        if previous.is_some_and(|last| index <= last) {
            return None;
        }
        previous = Some(index);
        let base = bases.get_mut(index)?;
        let score = if let Some(doc) = fields.as_object() {
            let slot = if pooled {
                let slot = usize::try_from(doc.get("document")?.as_u64()?).ok()?;
                if slot > used || doc.len() != 1 + usize::from(doc.contains_key("description")) {
                    return None;
                }
                slot
            } else {
                used
            };
            let score = *documents.get(slot)?;
            if result
                .pending
                .binary_search_by_key(&slot, |(id, _)| *id)
                .is_ok()
            {
                result.adjustable.push(index);
            }
            if slot == used {
                used += 1;
            }
            if pooled {
                let mut total = base.as_i64()?.checked_add(score)?;
                if let Some(description) = doc.get("description") {
                    let source = deferred.get("document_pool")?.get(slot)?;
                    if !source.get("description")?.as_str()?.is_empty() {
                        return None;
                    }
                    total = total.checked_add(scorer.pooled_description(description)?)?;
                }
                total
            } else {
                score
            }
        } else {
            let fields = fields.as_array()?;
            if deferred.get("field_pool").is_none() && !fields.iter().all(Value::is_string) {
                return None;
            }
            scorer.score(base.as_i64()?, fields)?
        };
        *base = Value::from(score);
        result.scores.push(score);
    }
    if result.scores.is_empty() || used != documents.len() {
        return None;
    }
    Some(result)
}

type OrderedInputs = (Vec<(usize, i64)>, Vec<(String, HashSet<usize>)>);

fn ordered_inputs(
    payload: &mut serde_json::Map<String, Value>,
    key_count: Option<usize>,
) -> Option<OrderedInputs> {
    if payload.len() != 3 {
        return None;
    }
    let scores: Vec<i64> = serde_json::from_value(payload.remove("ordered_scores")?).ok()?;
    let field = if key_count.is_some() {
        "facet_keys"
    } else {
        "facet_slots"
    };
    let facets = merged_groups::<usize>(payload.remove(field)?)?;
    let bound = key_count.unwrap_or(scores.len());
    if facets
        .iter()
        .any(|(_, slots)| slots.iter().any(|&i| i >= bound))
    {
        return None;
    }
    // Path order is already known, including the stable order of duplicates.
    Some((scores.into_iter().enumerate().collect(), facets))
}

fn select_scored(payload: Value) -> Option<Vec<(usize, Vec<String>)>> {
    let Value::Object(mut payload) = payload else {
        return None;
    };
    let limit = slice_limit(payload.get("limit")?)?;
    if payload.contains_key("ordered_scores") || payload.contains_key("facet_slots") {
        let (rows, facets) = ordered_inputs(&mut payload, None)?;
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

fn facet_names<K: Eq + Hash>(facets: &[(String, HashSet<K>)], path: &K) -> Vec<String> {
    facets
        .iter()
        .filter(|(_, paths)| paths.contains(path))
        .map(|(name, _)| name.clone())
        .collect()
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
            .map(|(index, (path, _))| (index, facet_names(facets, path)))
            .collect(),
    )
}

#[cfg(test)]
mod tests {
    use serde_json::{json, Value};

    fn select(payload: Value) -> Option<Vec<(usize, Vec<String>)>> {
        let reply = super::select(payload)?;
        serde_json::from_value(json!(reply)).ok()
    }

    #[test]
    fn sparse_scores_match_dense_ties_deferred_boosts_and_pending_ordinals() {
        let mut dense = json!({
            "ordered_scores":[0, 6, 0, 0, 0, -2, 0, 0], "limit":-1,
            "facet_slots":[["tag",[0,3],[4,5,7]],["tag",[7],[]]],
            "boosts":{"plan":{"facets":[[8,[0]]],"groups":[],"rank_base":80,"rank_step":5},
                      "members":[[5,0],[7,0]]},
            "deferred":{"raw":[["x"],2],"expanded":[[],1],"unicode_version":"0.0.0",
                "partial_fields":true,"rank_partial":true,"fields":[[3,{"markdown":"# X","description":""}]]}
        });
        let compact = |input: &Value| {
            let mut input = input.clone();
            input["ordered_scores"] = json!({"size":8,"nonzero":[[1,6],[5,-2]]});
            json!(super::select(input).unwrap())
        };
        assert_eq!(
            compact(&dense),
            json!({"weighted":[[7,["tag","tag"],8],[1,[],6],[3,["tag"],6]],"titles":["X"]})
        );
        dense["deferred"]["fields"][0][1]["markdown"] = json!("# ΟΣ");
        assert_eq!(
            compact(&dense),
            json!(super::select(dense.clone()).unwrap())
        );
        dense.as_object_mut().unwrap().remove("boosts");
        dense["deferred"]["fields"][0][1]["markdown"] = json!("# X");
        assert_eq!(
            compact(&dense),
            json!(super::select(dense.clone()).unwrap())
        );
        dense.as_object_mut().unwrap().remove("deferred");
        dense["limit"] = json!(10);
        assert_eq!(compact(&dense), json!([[1, []]]));
    }

    #[test]
    fn partial_rank_keeps_negative_candidates_and_defers_suffix_slicing() {
        let mut input = json!({
            "ordered_scores":[7,-6,3,8,-10], "facet_slots":[["topic",[1],[2]]], "limit":-1,
            "boosts":{"plan":{"facets":[[3,[0]]],"groups":[],"rank_base":80,"rank_step":5},
                      "members":[[1,0]]},
            "deferred":{"raw":[["ος"],2],"expanded":[[],1],"unicode_version":"0.0.0",
                "partial_fields":true,"rank_partial":true,"field_pool":[],
                "document_pool":[{"markdown":"# ΟΣ","description":""}],
                "fields":[[1,{"document":0}],[4,{"document":0}]]}
        });
        let mut expected = json!({"fixed":[[3,[],8],[0,[],7],[2,["topic"],3]],
            "adjustable":[[1,["topic"],-3],[4,[],-10]],
            "titles":["ΟΣ"],"pending":[[0,[false,true,null,null]]]});
        assert_eq!(json!(super::select(input.clone()).unwrap()), expected);
        input["limit"] = json!(1);
        expected["fixed"] = json!([[3, [], 8]]);
        assert_eq!(json!(super::select(input.clone()).unwrap()), expected);
        input["facet_slots"][0][1] = json!([5]);
        assert!(super::select(input).is_none());
    }

    #[test]
    fn incompatible_casing_returns_unranked_columns_once_per_document() {
        let mut input = json!({
            "ordered_scores":[-2,1,0,2],"facet_slots":[],"limit":-1,
            "deferred":{"raw":[["x","ος"],2],"expanded":[["οσ"],1],
                "unicode_version":"0.0.0","partial_fields":true,
                "field_pool":["","x"],"document_pool":[
                    {"description":"X","markdown":"# ΟΣ\n## X\nx"},
                    {"description":"ΟΣ","markdown":"# X\n## ΟΣΑ\nΟΣ"}
                ],
                "fields":[[0,{"document":0}],[1,[0,1,0,0]],[2,{"document":1}],[3,{"document":0}]]}
        });
        assert_eq!(
            json!(super::select(input.clone()).unwrap()),
            json!({"scores":[12,7,6,16],"titles":["ΟΣ","X"],
                "pending":[[0,[false,true,null,null]],[1,[true,false,"ΟΣΑ","ΟΣ"]]]})
        );
        input["deferred"]["partial_fields"] = json!(false);
        assert!(super::select(input.clone()).is_none());
        input["deferred"]["partial_fields"] = json!(true);
        input["ordered_scores"][3] = json!(i64::MAX);
        assert!(super::select(input).is_none());
    }

    #[test]
    fn weighted_keys_preserve_duplicate_paths_and_do_not_name_unbound_rows() {
        let mut input = json!({
            "ordered_scores":[0,0,0,1],
            "facet_keys":[["facet",[0],[]],["topic",[],[1,0,0,2]]],
            "limit":4, "boosts":{
                "plan":{"facets":[[30,[0]]],"groups":[[1,0,0,2]],"rank_base":80,"rank_step":5},
                "members":[[0,0],[1,0],[2,2]]}
        });
        assert_eq!(
            json!(super::select(input.clone()).unwrap()),
            json!({"weighted":[[0,["facet","topic"],75],[1,["facet","topic"],75],
                               [2,["topic"],65],[3,[],1]],"titles":[]})
        );
        for bad in [json!(3), json!(true), json!(-1)] {
            let mut invalid = input.clone();
            invalid["facet_keys"][0][1][0] = bad;
            assert!(super::select(invalid).is_none());
        }
        let mut invalid = input.clone();
        invalid["facet_slots"] = json!([]);
        assert!(super::select(invalid).is_none());
        input["deferred"] = json!({
            "raw":[["ος"],2],"expanded":[[],1],"partial_fields":true,"rank_partial":true,
            "fields":[[1,{"markdown":"# ΟΣ","description":""}]]
        });
        input["limit"] = json!(-1);
        assert_eq!(
            json!(super::select(input.clone()).unwrap()),
            json!({"fixed":[[0,["facet","topic"],75],[2,["topic"],65],[3,[],1]],
                   "adjustable":[[1,["facet","topic"],75]], "titles":["ΟΣ"],
                   "pending":[[0,[false,true,null,null]]]})
        );
        input.as_object_mut().unwrap().remove("boosts");
        assert!(super::select(input).is_none());
    }

    #[test]
    fn boosts_apply_after_markdown_before_signed_slicing() {
        let mut input = json!({
            "ordered_scores":[0,0,0,0], "facet_slots":[["facet",[0],[]],["topic",[],[1,2]]],
            "limit":-1, "boosts":{
                "plan":{"facets":[[30,[0]],[30,[0]],[30,[0]]],"groups":[[1,1,2,3]],"rank_base":80,"rank_step":5},
                "members":[[0,0],[1,3],[2,1]]},
            "deferred":{"raw":[["x"],2], "expanded":[[],1],
                "fields":[[1,{"markdown":"# X","description":""}]]}
        });
        assert_eq!(
            json!(super::select(input.clone()).unwrap()),
            json!({"weighted":[[0,["facet"],90],[2,["topic"],80]],"titles":["X"]})
        );
        input["limit"] = json!(4);
        assert_eq!(
            json!(super::select(input.clone()).unwrap())["weighted"][2],
            json!([1, ["topic"], 71])
        );
        for bad in [
            json!([1, 0]),
            json!([4, 0]),
            json!([2, 4]),
            json!([true, 0]),
        ] {
            let mut invalid = input.clone();
            invalid["boosts"]["members"][2] = bad;
            assert!(super::select(invalid).is_none());
        }
        input["ordered_scores"][0] = json!(i64::MAX);
        assert!(super::select(input).is_none());
    }

    #[test]
    fn common_description_contributes_once_to_each_distinct_title() {
        let mut input = json!({
            "ordered_scores":[-1,3,5],"facet_slots":[],"limit":-1,
            "deferred":{"raw":[["ος","x"],2],"expanded":[[],1],"partial_fields":true,
                "field_pool":["ος"],
                "document_pool":[{"markdown":"# X","description":""},
                                 {"markdown":"# Y","description":""},
                                 {"markdown":"# Z","description":""}],
                "fields":[[0,{"document":0,"description":0}],[1,{"document":1,"description":0}],
                          [2,{"document":2,"description":0}]]}
        });
        assert_eq!(
            json!(super::select(input.clone()).unwrap()),
            json!({"ranked":[[0,[]],[2,[]]],"scores":[13,11,13],"titles":["X","Y","Z"]})
        );
        input["deferred"]["fields"][2][1]["description"] = json!(1);
        assert!(super::select(input).is_none());
    }

    #[test]
    fn shared_source_applies_each_description_once_and_keeps_one_pending_title() {
        let mut input = json!({
            "ordered_scores":[-1,2,3], "facet_slots":[], "limit":2,
            "deferred":{"raw":[["ος","😀"],2], "expanded":[[],1], "partial_fields":true,
                "field_pool":["0 ος","1 other"],
                "document_pool":[{"markdown":"# ΟΣ\n한😀","description":""}],
                "fields":[[0,{"document":0,"description":0}], [1,{"document":0,"description":1}],
                          [2,{"document":0,"description":0}]]}
        });
        assert_eq!(
            json!(super::select(input.clone()).unwrap()),
            json!({"scores":[9,4,13],"titles":["ΟΣ"],"pending":[[0,[false,true,null,null]]]})
        );
        for bad in [json!(-1), json!(2), json!(true), Value::Null] {
            let mut invalid = input.clone();
            invalid["deferred"]["fields"][1][1]["description"] = bad;
            assert!(super::select(invalid).is_none());
        }
        let mut invalid = input.clone();
        invalid["deferred"]["document_pool"][0]["description"] = json!("x");
        assert!(super::select(invalid).is_none());
        let mut invalid = input.clone();
        invalid["deferred"]["raw"][0][0] = json!("");
        assert!(super::select(invalid).is_none());
        input["ordered_scores"][0] = json!(i64::MAX - 2);
        assert!(super::select(input).is_none());
    }

    #[test]
    fn one_large_source_preserves_description_boosts_and_signed_limit() {
        let markdown = format!("# X\n#### {}", "y".repeat(128 * 1024));
        let input = json!({
            "ordered_scores":[0,1,2,3], "facet_slots":[], "limit":-1,
            "deferred":{"raw":[["x"],2], "expanded":[[],1], "field_pool":["","x"],
                "document_pool":[{"markdown":markdown,"description":""}],
                "fields":[[0,{"document":0,"description":0}], [1,{"document":0,"description":1}],
                          [2,{"document":0,"description":0}], [3,{"document":0,"description":1}]]}
        });
        assert_eq!(
            json!(super::select(input).unwrap()),
            json!({"ranked":[[3,[]],[1,[]],[2,[]]], "scores":[6,15,8,17], "titles":["X"]})
        );
    }

    #[test]
    fn copies_charge_one_indexed_expansion_and_apply_independent_metadata() {
        let markdown = json!({"lines":["## A","### B","# X",""],
                              "order":format!("{}\"#"," !".repeat(60000))});
        let mut input = json!({
            "ordered_scores":[0,1,2,3], "facet_slots":[], "limit":-1,
            "deferred":{"raw":[["x"],2], "expanded":[[],1], "field_pool":["","x"],
                "document_pool":[{"markdown":markdown,"description":""}],
                "fields":[[0,{"document":0,"description":0}], [1,{"document":0,"description":1}],
                          [2,{"document":0,"description":0}], [3,{"document":0,"description":1}]]}
        });
        assert_eq!(
            json!(super::select(input.clone()).unwrap()),
            json!({"ranked":[[3,[]],[1,[]],[2,[]]], "scores":[6,15,8,17], "titles":["X"]})
        );
        // A second physical entry must still consume its full expansion.
        input["deferred"]["document_pool"]
            .as_array_mut()
            .unwrap()
            .push(json!({"markdown":markdown,"description":""}));
        input["deferred"]["fields"][3][1]["document"] = json!(1);
        assert!(super::select(input).is_none());
    }

    #[test]
    fn pooled_markdown_reuses_scores_but_keeps_row_boosts_and_unique_titles() {
        let input = json!({
            "ordered_scores":[-1,2,3,2], "facet_slots":[], "limit":4,
            "deferred":{"raw":[["ος","😀","x"],2], "expanded":[["i̇"],1],
                "field_pool":["","ος","i̇","한😀"],
                "document_pool":[
                    {"markdown":"# X\n한😀","description":""},
                    {"markdown":{"segments":["# X","한😀"]},"description":"X"}
                ],
                "fields":[[0,[0,1,2,3]], [1,{"document":0}], [2,{"document":0}], [3,{"document":1}]]}
        });
        assert_eq!(
            json!(super::select(input.clone()).unwrap()),
            json!({
                "ranked":[[3,[]],[2,[]],[1,[]],[0,[]]], "scores":[9,10,11,18], "titles":["X","X"]
            })
        );
        for bad in [json!(1), json!(2), json!(-1), json!(false)] {
            let mut invalid = input.clone();
            invalid["deferred"]["fields"][1][1]["document"] = bad;
            assert!(super::select(invalid).is_none());
        }
        let mut unused = input.clone();
        unused["deferred"]["fields"][3][1]["document"] = json!(0);
        assert!(super::select(unused).is_none());
        let mut overflow = input;
        overflow["ordered_scores"][2] = json!(i64::MAX);
        assert!(super::select(overflow).is_none());
    }

    #[test]
    fn sparse_runs_score_after_frontmatter_and_keep_the_last_heading() {
        let prefix = "한".repeat(2000);
        let mut input = json!({
            "ordered_scores":[0,4], "facet_slots":[], "limit":1,
            "deferred":{"raw":[["x"],2],"expanded":[[],1],
                "fields":[[0,{"description":"","markdown":{"segments":[
                    format!("---\n{prefix}"), format!("# X\n---\n{prefix}"), "# Late\n## X"
                ]}}]]}
        });
        assert_eq!(
            json!(super::select(input.clone()).unwrap()),
            json!({
                "ranked":[[0,[]]], "scores":[4], "titles":["Late"]
            })
        );
        for invalid in [json!([]), json!(["# X", false]), json!([null]), json!("x")] {
            input["deferred"]["fields"][0][1]["markdown"]["segments"] = invalid;
            assert!(super::select(input.clone()).is_none());
        }
    }

    #[test]
    fn decoded_batch_scores_all_documents_before_signed_selection() {
        let mut payload = json!({
            "ordered_scores":[-3,0], "facet_slots":[], "limit":-1,
            "deferred":{"raw":[["one"],2], "expanded":[["private"],1],
                "partial_fields":true, "rank_partial":true,
                "fields":[
                    [0,{"description":"One","markdown":"# One\nprivate"}],
                    [1,{"description":"","markdown":"---\n# One\n---\n# 한\n## One\nprivate"}]
                ]}
        });
        assert_eq!(
            json!(super::select(payload.clone()).unwrap()),
            json!({"ranked":[[0,[]]],"titles":["One","한"],"scores":[12,5]})
        );
        // A refused second document cannot publish the first title or score.
        payload["deferred"]["fields"][1][1]["markdown"] = Value::Null;
        assert!(super::select(payload).is_none());
    }

    #[test]
    fn markdown_and_lowered_fields_share_signed_selection() {
        let text = format!("---\n# hidden\n---\n# X\n{}x\n## X", "z".repeat(128 * 1024));
        let mut payload = json!({
            "ordered_scores":[6,-2,0], "facet_slots":[["tag",[1],[]]], "limit":-1,
            "deferred":{"raw":[["x"],2], "expanded":[[],1],
                "fields":[[1,{"description":"X","markdown":text}], [2,["","x","",""]]]}
        });
        assert_eq!(
            json!(super::select(payload.clone()).unwrap()),
            json!({
                "ranked":[[1,["tag"]],[0,[]]], "scores":[16,6], "titles":["X"]
            })
        );
        for bad in [
            json!({"markdown":"# X"}),
            json!({"markdown":false,"description":""}),
            json!({"markdown":"# Σ","description":""}),
            json!({"markdown":"# X","description":"","other":null}),
        ] {
            payload["deferred"]["fields"][0][1] = bad;
            assert!(super::select(payload.clone()).is_none());
        }
    }

    #[test]
    fn interleaved_fields_are_scored_before_signed_selection() {
        let mut input = json!({
            "ordered_scores": [-2,6,0,-1], "facet_slots": [["tag",[0],[2]]], "limit": -1,
            "deferred": {"raw": [["ος","x"],2], "expanded": [[],1],
                         "fields": [[0,["","ος","","x"]], [2,["","","x","x"]]]}
        });
        let reply = super::select(input.clone()).unwrap();
        assert_eq!(
            json!(reply),
            json!({"ranked": [[0,["tag"]],[1,[]]], "scores": [6,6]})
        );
        let mut pooled = input.clone();
        pooled["deferred"]["field_pool"] = json!(["", "ος", "x"]);
        pooled["deferred"]["fields"] = json!([[0, [0, 1, 0, 2]], [2, [0, 0, 2, 2]]]);
        assert_eq!(json!(super::select(pooled.clone()).unwrap()), json!(reply));
        pooled["deferred"]["fields"][1][1][3] = json!(3);
        assert!(super::select(pooled).is_none());
        for bad in [json!(0), json!(4), json!(false), json!(-1)] {
            input["deferred"]["fields"][1][0] = bad;
            assert!(super::select(input.clone()).is_none());
        }
        input["deferred"]["fields"][1][0] = json!(2);
        input["ordered_scores"][0] = json!(i64::MAX);
        assert!(super::select(input.clone()).is_none());
        input.as_object_mut().unwrap().remove("deferred");
        assert_eq!(json!(super::select(input).unwrap()), json!([[0, ["tag"]]]));
    }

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
