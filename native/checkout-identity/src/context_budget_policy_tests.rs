use super::ContextBudgetPolicy;
use serde_json::json;

#[test]
fn parses_usage_budgets_including_unicode_decimals_and_minimum_threshold() {
    assert_eq!(
        ContextBudgetPolicy::probe("context-budget-parse-usage", &json!({"value": "100000"})),
        Some(json!({
            "valid": true,
            "error": null,
            "budget": {"totalTokens": 100000, "modelCalls": 500},
        }))
    );
    assert_eq!(
        ContextBudgetPolicy::probe(
            "context-budget-parse-usage",
            &json!({"value": "５００００００:２００"})
        ),
        Some(json!({
            "valid": true,
            "error": null,
            "budget": {"totalTokens": 5000000, "modelCalls": 200},
        }))
    );
    assert_eq!(
        ContextBudgetPolicy::probe("context-budget-parse-usage", &json!({"value": "99999"})),
        Some(json!({
            "valid": false,
            "error": "minimum 100,000 tokens. Use TOKENS[:CALLS], for example 5000000:200",
            "budget": null,
        }))
    );
    for invalid in ["", "100000:0", "100000:10:5", "-100000", "abc"] {
        assert_eq!(
            ContextBudgetPolicy::probe("context-budget-parse-usage", &json!({"value": invalid})),
            Some(json!({
                "valid": false,
                "error": "budget must be TOKENS[:CALLS], both positive integers",
                "budget": null,
            }))
        );
    }
}

#[test]
fn measures_utf8_bytes_and_plans_abbreviation_on_utf8_boundaries() {
    assert_eq!(
        ContextBudgetPolicy::probe(
            "context-budget-measure",
            &json!({"kind": "text", "original": "한글🙂", "delivered": "한"})
        ),
        Some(json!({"originalBytes": 10, "injectedBytes": 3}))
    );
    assert_eq!(
        ContextBudgetPolicy::probe(
            "context-budget-truncate-plan",
            &json!({"kind": "fit", "original_bytes": 10, "limit": 10})
        ),
        Some(json!({"fits": true, "usage": {"originalBytes": 10, "injectedBytes": 10}}))
    );
    assert_eq!(
        ContextBudgetPolicy::probe(
            "context-budget-truncate-plan",
            &json!({
                "kind": "abbreviate",
                "original_bytes": 4096,
                "limit": 1,
                "path": "/tmp/a.txt",
                "preview_tail": [],
            })
        ),
        Some(json!({
            "valid": false,
            "error": "context budget is smaller than the reference path",
            "suffix": null,
            "consumed_bytes": 0,
            "usage": null,
        }))
    );
    let path = "/tmp/a.txt";
    let suffix = format!("\n\n[Context abbreviated; read the full text at {path}]");
    let suffix_len = suffix.len() as i64;
    // Cut 2 bytes into a 4-byte emoji (0xF0 0x9F) -> trims back 2 bytes.
    let plan = ContextBudgetPolicy::probe(
        "context-budget-truncate-plan",
        &json!({
            "kind": "abbreviate",
            "original_bytes": 4096,
            "limit": suffix_len + 6,
            "path": path,
            "preview_tail": [0x99, 0x82, 0xF0, 0x9F],
        }),
    )
    .expect("abbreviate plan");
    assert_eq!(plan["valid"], json!(true));
    assert_eq!(plan["consumed_bytes"], json!(4));
    assert_eq!(
        plan["usage"],
        json!({"originalBytes": 4096, "injectedBytes": suffix_len + 4})
    );
}
