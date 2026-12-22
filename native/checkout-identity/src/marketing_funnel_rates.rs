//! owner: offline funnel conversion rates; allowed imports: serde_json and std;
//! forbidden imports: I/O, providers, campaign text and random sampling;
//! callers/tests: marketing_decisions and test_marketing_optimizer;
//! verification: four ratios per validated cohort, decimal half ties and rollback.
use serde_json::{json, Value};

pub(super) fn project(counts: &Value, paid: &Value) -> Option<Value> {
    // The stage projection has already bounded and validated the four counts.
    let counts = counts.as_array()?;
    let paid = paid.as_array()?;
    if paid.len() != counts.len() {
        return None;
    }
    let mut rates = Vec::with_capacity(counts.len());
    for (row, paid) in counts.iter().zip(paid) {
        let [views, engaged, activated, connected] = row.as_array()?.as_slice() else {
            return None;
        };
        let views = views.as_u64()? as f64;
        let paid = paid.as_i64()?;
        if views < 1.0 || paid.unsigned_abs() > 1 << 53 {
            return None;
        }
        // Round the binary quotient directly. Scaling by 10000 first can
        // manufacture a half tie. Fixed decimals also preserve negative zero.
        let values = [
            engaged.as_i64()?,
            activated.as_i64()?,
            connected.as_i64()?,
            paid,
        ];
        rates.push(values.map(|n| format!("{:.4}", n as f64 / views)));
    }
    Some(json!(rates))
}

#[cfg(test)]
mod tests {
    use super::super::probe;
    use serde_json::json;

    #[test]
    fn rates_share_mature_and_exploration_batches() {
        let op = "marketing-funnel-stage";
        let mut data = json!({"version":4,"counts":[[128,4,12,130],[100000,1,2,3]],
            "thresholds":[[0.2,0.3,0.4],[0.2,0.3,0.4]],"paid":[-4,-1]});
        let mature = probe(op, &data).unwrap();
        assert_eq!(
            mature["rates"],
            json!([
                ["0.0312", "0.0938", "1.0156", "-0.0312"],
                ["0.0000", "0.0000", "0.0000", "-0.0000"]
            ])
        );
        assert_eq!(mature["beta"][0], json!([13, 117]));
        data.as_object_mut().unwrap().remove("version");
        data["allocation"] = json!([[1, 9], 10, "0.1"]);
        let explored = probe(op, &data).unwrap();
        assert_eq!(explored["rates"], mature["rates"]);
        assert_eq!(explored["weights"], json!([0.1, 0.9]));
        for bad in [
            json!([0]),
            json!([0, true]),
            json!([0, 9007199254740993_i64]),
        ] {
            data["paid"] = bad;
            assert!(probe(op, &data).is_none());
        }
    }
}
