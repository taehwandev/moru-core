//! owner: workflow documentation reading budget.
//! allowed imports: bounded JSON and in-memory strings and sizes.
//! forbidden imports: filesystem, Git, network, and workflow mutation.
//! callers/tests: workflow_validate.py and test_workflow_validate.py.
//! verification: ordered diagnostics, threshold boundary, and Python fallback.
use serde_json::{json, Value};

pub(crate) fn reading_budget(input: &Value) -> Option<Value> {
    let sizes = input.get("sizes")?.as_array()?;
    if input.as_object()?.len() != 1 || sizes.len() > 1024 {
        return None;
    }
    let sizes = sizes
        .iter()
        .map(|size| u32::try_from(size.as_u64()?).ok())
        .collect::<Option<Vec<_>>>()?;
    let total: u64 = sizes.iter().map(|size| u64::from(*size)).sum();
    let mut order = Vec::new();
    if total >= 100_000 {
        order.extend(0..sizes.len());
        order.sort_by_key(|index| std::cmp::Reverse(sizes[*index]));
    }
    Some(json!({"total": total, "order": order}))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn batch(budget: Value) -> Value {
        let route = json!({
            "gates":["check"], "expected_gates":[], "ledger":[["check","done","",""]],
            "hooks":[], "expected_hooks":[], "review_required":false
        });
        super::super::WorkflowQueryProcess::dispatch("route-initial-contracts", || {
            Some(json!({"routes":[route], "budget":budget}))
        })
        .unwrap()
    }

    #[test]
    fn shared_cards_reach_the_boundary_in_first_seen_tie_order() {
        let result = batch(json!({"sizes":[12500,50000,25000],"uses":[0,1,2,0]}));
        assert_eq!(result["budget"], json!({"total":100000,"order":[1,0,2]}));
        assert_eq!(result["routes"][0]["ledger"], json!([2]));
    }

    #[test]
    fn no_contributors_are_reported_below_the_limit() {
        let result = batch(json!({"sizes":[33333],"uses":[0,0,0]}));
        assert_eq!(result["budget"], json!({"total":99999,"order":[]}));
    }

    #[test]
    fn every_occurrence_counts_and_zero_sizes_keep_their_positions() {
        let result = batch(json!({"sizes":[0,40000,70000,0],"uses":[0,1,1,2,3]}));
        assert_eq!(result["budget"], json!({"total":150000,"order":[1,2,0,3]}));
    }

    #[test]
    fn unused_skipped_or_unknown_ordinals_preserve_other_route_findings() {
        for uses in [json!([]), json!([0, 0]), json!([1, 0]), json!([0, 2, 1])] {
            let result = batch(json!({"sizes":[1,2],"uses":uses}));
            assert!(result.get("budget").is_none());
            assert_eq!(result["routes"][0]["gates_match"], false);
            assert_eq!(result["routes"][0]["ledger"], json!([2]));
        }
    }

    #[test]
    fn malformed_sizes_and_occurrences_decline_without_coercion() {
        for bad in [json!(null), json!(-1), json!(false), json!("0"), json!(0.5)] {
            assert!(batch(json!({"sizes":[bad],"uses":[0]}))
                .get("budget")
                .is_none());
            assert!(batch(json!({"sizes":[1],"uses":[bad]}))
                .get("budget")
                .is_none());
        }
        assert!(batch(json!({"sizes":[1],"uses":[0],"path":"x"}))
            .get("budget")
            .is_none());
    }

    #[test]
    fn contributor_overflow_declines_but_cross_card_totals_are_wide() {
        let max = u32::MAX;
        assert!(batch(json!({"sizes":[max],"uses":[0,0]}))
            .get("budget")
            .is_none());
        let result = batch(json!({"sizes":[max,1],"uses":[0,1]}));
        assert_eq!(
            result["budget"],
            json!({"total":4294967296_u64,"order":[0,1]})
        );
    }

    #[test]
    fn occurrence_cap_precedes_aggregation() {
        let accepted = batch(json!({"sizes":[2],"uses":vec![0;4096]}));
        assert_eq!(accepted["budget"]["total"], 8192);
        assert!(batch(json!({"sizes":[2],"uses":vec![0;4097]}))
            .get("budget")
            .is_none());
    }

    #[test]
    fn shared_cards_obey_the_standalone_document_cap() {
        for count in [1024usize, 1025] {
            let uses: Vec<_> = (0..count).collect();
            let result = batch(json!({"sizes":vec![1;count],"uses":uses}));
            assert_eq!(result.get("budget").is_some(), count == 1024);
        }
    }

    #[test]
    fn rejects_invalid_sizes_and_extra_fields() {
        for input in [
            json!({"sizes": [-1]}),
            json!({"sizes": [false]}),
            json!({"sizes": [4294967296_u64]}),
            json!({"sizes": vec![0; 1025]}),
            json!({"sizes": [], "extra": 0}),
        ] {
            assert!(reading_budget(&input).is_none());
        }
    }
}
