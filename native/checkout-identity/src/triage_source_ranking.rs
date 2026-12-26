//! owner: research source ranking; allowed imports: std, serde_json;
//! forbidden imports: providers, filesystem, environment, subprocesses;
//! callers/tests: completion_process, test_research_triage_policy_native;
//! verification: rustfmt and offline ranking fixtures.

use serde_json::{json, Value};

pub(super) fn rank(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if payload.as_object()?.len() != 1 || rows.len() > 16_384 {
        return None;
    }
    let mut ranked = Vec::with_capacity(rows.len());
    let mut unscored = 0usize;
    for (index, row) in rows.iter().enumerate() {
        let [required, missing, score] = row.as_array()?.as_slice() else {
            return None;
        };
        let required = required.as_bool()?;
        let missing = missing.as_bool()?;
        let score = score.as_f64()?;
        if !(0.0..=1.0).contains(&score) {
            return None;
        }
        unscored += usize::from(missing);
        ranked.push((!(required || missing), score, index));
    }
    // Stable sort keeps the original order for equal scores, including signed zero.
    ranked.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| b.1.partial_cmp(&a.1).unwrap()));
    let order: Vec<_> = ranked.into_iter().map(|row| row.2).collect();
    Some(json!({"order": order, "unscored": unscored}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn priority_ties_and_invalid_scores() {
        let mut facts =
            json!({"rows": [[false,false,1], [false,true,0], [true,false,-0.0], [true,false,0.5]]});
        assert_eq!(
            rank(&facts),
            Some(json!({"order": [3,1,2,0], "unscored": 1}))
        );
        facts["rows"][0][2] = json!(1.1);
        assert!(rank(&facts).is_none());
        facts["rows"][0][2] = json!(true);
        assert!(rank(&facts).is_none());
    }
}
