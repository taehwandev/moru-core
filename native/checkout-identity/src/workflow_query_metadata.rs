//! owner: ranked workflow query scoring and Wikimap facet metadata.
//! allowed imports: bounded JSON and in-memory integer projections.
//! forbidden imports: document text, filesystem, retrieval and access decisions.
//! callers/tests: WorkflowQueryProcess and WorkflowQueryMetadataTests.
//! verification: signed boost maxima, ordered facet ordinals and malformed input rejection.
use serde_json::Value;

pub(super) struct WorkflowQueryMetadata;

impl WorkflowQueryMetadata {
    pub(super) fn merge_concern_boosts(payload: &Value) -> Option<Vec<i64>> {
        if payload.get("groups").is_some() {
            return Self::rank_concerns(payload);
        }
        // Earlier search callers supply already weighted scores per document.
        payload
            .get("rows")?
            .as_array()?
            .iter()
            .map(|row| {
                let (base, boosts) = row.as_array()?.split_first()?;
                boosts.iter().try_fold(base.as_i64()?, |best, score| {
                    Some(best.max(score.as_i64()?))
                })
            })
            .collect()
    }

    fn rank_concerns(payload: &Value) -> Option<Vec<i64>> {
        if payload.as_object()?.len() != 4 {
            return None;
        }
        let first = payload.get("rank_base")?.as_i64()?;
        let step = payload.get("rank_step")?.as_i64()?;
        let mut scores = payload
            .get("bases")?
            .as_array()?
            .iter()
            .map(Value::as_i64)
            .collect::<Option<Vec<_>>>()?;
        for group in payload.get("groups")?.as_array()? {
            for (rank, slot) in group.as_array()?.iter().enumerate() {
                let index = usize::try_from(slot.as_u64()?).ok()?;
                let best = scores.get_mut(index)?;
                let offset = step.checked_mul(i64::try_from(rank).ok()?)?;
                *best = (*best).max(first.checked_sub(offset)?);
            }
        }
        Some(scores)
    }

    pub(super) fn project_wikimap_facets(payload: &Value) -> Option<Vec<Vec<usize>>> {
        let row_count = usize::try_from(payload.get("row_count")?.as_u64()?).ok()?;
        // Bound the empty rows that can be allocated from a small request.
        if row_count > 16_384 {
            return None;
        }
        let mut slots = vec![Vec::new(); row_count];
        for (facet, members) in payload.get("members")?.as_array()?.iter().enumerate() {
            for member in members.as_array()? {
                let index = usize::try_from(member.as_u64()?).ok()?;
                let row = slots.get_mut(index)?;
                if row.last() == Some(&facet) {
                    return None;
                }
                row.push(facet);
            }
        }
        Some(slots)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn ranks_reset_and_duplicate_slots_consume_positions() {
        let mut data = json!({
            "bases": [93, 0, 0, -10], "groups": [[0, 0, 1, 2], [], [2, 3]],
            "rank_base": 80, "rank_step": 5,
        });
        assert_eq!(
            WorkflowQueryMetadata::merge_concern_boosts(&data),
            Some(vec![93, 70, 80, 75])
        );
        data["groups"] = json!([[2, 3]]);
        data["rank_base"] = json!(0);
        assert_eq!(
            WorkflowQueryMetadata::merge_concern_boosts(&data),
            Some(vec![93, 0, 0, -5])
        );
        for invalid in [json!(false), json!(4), json!(-1), json!("1")] {
            data["groups"] = json!([[0, invalid]]);
            assert!(WorkflowQueryMetadata::merge_concern_boosts(&data).is_none());
        }
        data["groups"] = json!([[0, 1]]);
        data["rank_base"] = json!(i64::MIN);
        assert!(WorkflowQueryMetadata::merge_concern_boosts(&data).is_none());
        data["rank_base"] = json!(80);
        data["rows"] = json!([[1, 2]]);
        assert!(WorkflowQueryMetadata::merge_concern_boosts(&data).is_none());
    }

    #[test]
    fn merges_prepared_signed_boosts() {
        assert_eq!(
            WorkflowQueryMetadata::merge_concern_boosts(
                &json!({"rows": [[90, 75, 80], [0, -5], [-10, -3]]})
            ),
            Some(vec![90, 0, -3])
        );
        assert_eq!(
            WorkflowQueryMetadata::merge_concern_boosts(&json!({"rows": [[]]})),
            None
        );
        assert_eq!(
            WorkflowQueryMetadata::merge_concern_boosts(&json!({"rows": [[0, true]]})),
            None
        );
    }

    #[test]
    fn projects_facet_ordinals_in_order() {
        assert_eq!(
            WorkflowQueryMetadata::project_wikimap_facets(
                &json!({"row_count": 3, "members": [[1, 0], [], [1]]})
            ),
            Some(vec![vec![0], vec![0, 2], vec![]])
        );
        for members in [json!([[2]]), json!([[1, 1]]), json!([[-1]])] {
            assert_eq!(
                WorkflowQueryMetadata::project_wikimap_facets(
                    &json!({"row_count": 2, "members": members})
                ),
                None
            );
        }
    }
}
