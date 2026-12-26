// owner: compact experience case aggregation; allowed imports: serde_json, std;
// forbidden imports: filesystem, process, environment, network;
// callers/tests: completion_process.rs, test_agent_experience_eval_policy_native.py;
// verification: python3 -m unittest discover -s tests -p 'test_agent_experience_eval*.py'

use serde_json::{json, Value};

pub(super) struct ExperienceTotals;

impl ExperienceTotals {
    pub(super) fn aggregate(payload: &Value) -> Option<Value> {
        let rows = payload.get("rows")?.as_array()?;
        if payload.as_object()?.len() != 1 || rows.len() > 4096 {
            return None;
        }
        let mut retrieval = 0usize;
        let mut all_chars = 0u64;
        let mut totals = [0u64; 4];
        for row in rows {
            let [listing, hits, rendered, expected, chars] = row.as_array()?.as_slice() else {
                return None;
            };
            let counts = [
                hits.as_u64()?,
                rendered.as_u64()?,
                expected.as_u64()?,
                chars.as_u64()?,
            ];
            if counts[0] > counts[1].min(counts[2]) {
                return None;
            }
            all_chars = all_chars.checked_add(counts[3])?;
            if !listing.as_bool()? {
                retrieval += 1;
                for (total, count) in totals.iter_mut().zip(counts) {
                    *total = total.checked_add(count)?;
                }
            }
        }
        let [hits, rendered, expected, chars] = totals;
        Some(json!({
            "retrieval_case_count": retrieval, "total_payload_characters": all_chars,
            "metrics": {
                "relevant_rendered": hits, "rendered": rendered, "expected": expected,
                "irrelevant_selections": rendered - hits, "misses": expected - hits,
                "payload_characters": chars
            }
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn listing_only_contributes_to_all_characters() {
        let plan = |rows: Value| ExperienceTotals::aggregate(&json!({"rows":rows}));
        let result = plan(json!([[true, 1, 1, 1, 5], [false, 1, 2, 3, 7]])).unwrap();
        assert_eq!(result["total_payload_characters"], 12);
        assert_eq!(result["metrics"]["payload_characters"], 7);
        assert_eq!(result["metrics"]["misses"], 2);
        assert!(plan(json!([[false, 2, 1, 3, 7]])).is_none());
        assert!(plan(json!([[true, 0, 0, 0, u64::MAX], [false, 0, 0, 0, 1]])).is_none());
    }
}
