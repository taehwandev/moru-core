//! owner: offline workflow query result selection and facets.
//! allowed imports: prepared JSON and in-memory ordering and membership.
//! forbidden imports: filesystem access, retrieval, runtime and policy catalogs.
//! callers/tests: WorkflowQueryProcess and test_workflow_query_text.
//! verification: positive scores, global ordering, signed limits and facet parity.
use serde_json::Value;
use std::collections::HashSet;

pub(super) fn select(payload: Value) -> Option<Vec<(usize, Vec<String>)>> {
    let Value::Object(mut payload) = payload else {
        return None;
    };
    let rows: Vec<(String, i64)> = serde_json::from_value(payload.remove("rows")?).ok()?;
    let facets: Vec<(String, HashSet<String>)> =
        serde_json::from_value(payload.remove("facets")?).ok()?;
    let limit = payload.get("limit")?.as_i64()?;
    let mut ranked: Vec<_> = rows
        .iter()
        .enumerate()
        .filter(|(_, (_, score))| *score > 0)
        .collect();
    ranked.sort_by(|(_, (path_a, score_a)), (_, (path_b, score_b))| {
        score_b.cmp(score_a).then_with(|| path_a.cmp(path_b))
    });
    let count = usize::try_from(limit.unsigned_abs()).unwrap_or(usize::MAX);
    let end = if limit < 0 {
        ranked.len().saturating_sub(count)
    } else {
        count
    };
    Some(
        ranked
            .into_iter()
            .take(end)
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
