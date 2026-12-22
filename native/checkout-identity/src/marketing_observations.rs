//! owner: repeated funnel observation posteriors and exploration;
//! allowed imports: serde_json and the numeric posterior function;
//! forbidden imports: randomness, I/O, providers and campaign text;
//! callers/tests: marketing_decisions and test_marketing_optimizer;
//! verification: multiplicity, custom trial counts, clamping and malformed groups.
use serde_json::{json, Value};

pub(super) fn project(observations: &Value, stages: Vec<usize>) -> Option<Value> {
    // The caller has already bounded and checked every corresponding funnel row.
    let rows = observations.as_array()?;
    if rows.len() != stages.len() {
        return None;
    }
    let mut population = 0u64;
    let mut under_sampled = false;
    let mut beta = Vec::with_capacity(rows.len());
    for row in rows {
        let [trials, hits, frequency] = row.as_array()?.as_slice() else {
            return None;
        };
        let trials = trials.as_i64()?;
        let frequency = frequency.as_u64()?;
        if frequency == 0 {
            return None;
        }
        population = population.checked_add(frequency)?;
        under_sampled |= trials < 100;
        beta.push(super::posterior(trials, hits.as_i64()?)?);
    }
    // One repeated group can still represent many independent experiments.
    if population <= rows.len() as u64 || population > 1 << 53 {
        return None;
    }
    Some(
        json!({"stages": stages, "beta": beta, "population": population,
                "explore": population > 1 && under_sampled}),
    )
}

#[cfg(test)]
mod tests {
    use super::super::probe;
    use serde_json::json;

    #[test]
    fn grouped_observations_keep_custom_trials_separate_from_views() {
        let op = "marketing-funnel-stage";
        let mut packet = json!({"version":5,"counts":[[200,60,25,15]],"paid":[-1],
            "thresholds":[[0.25,0.28,0.4]],"observations":[[99,140,513]]});
        let result = probe(op, &packet).unwrap();
        assert_eq!(result["population"], 513);
        assert_eq!(result["beta"], json!([[100, 1]]));
        assert_eq!(result["explore"], true);
        assert_eq!(result["stages"], json!([3]));
        assert_eq!(result["rates"][0][3], "-0.0050");
        packet["observations"] = json!([[100, -1, 513]]);
        let mature = probe(op, &packet).unwrap();
        assert_eq!(mature["explore"], false);
        assert_eq!(mature["beta"], json!([[1, 101]]));
        for bad in [
            json!([]),
            json!([[0, 0, 513], [0, 0, 2]]),
            json!([[0, 0]]),
            json!([[1, 2, 0]]),
            json!([[0, 1, true]]),
            json!([[0, 1, 1]]),
            json!([[0, 1, 9007199254740993_u64]]),
            json!([[9007199254740992_i64, 0, 513]]),
        ] {
            packet["observations"] = bad;
            assert!(probe(op, &packet).is_none());
        }
    }
}
