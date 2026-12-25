use super::MarketingPolicy;
use serde_json::json;

#[test]
fn cli_parse_covers_subcommands_abbreviations_ambiguity_and_funnel_mode() {
    let funnel = MarketingPolicy::probe(
        "marketing-cli-parse",
        &json!({"argv": ["funnel", "--arch", "game", "--raw", "5000", "--bot-s", "0.99", "--demo"]}),
    )
    .expect("funnel ok");
    assert_eq!(funnel["status"], "ok");
    assert_eq!(funnel["cmd"], "funnel");
    assert_eq!(funnel["effective_archetype"], "game");
    assert_eq!(funnel["funnel_mode"], "dual_lane");
    assert_eq!(funnel["raw_visits"], 5000);
    assert_eq!(funnel["bot_share"], 0.99);
    assert_eq!(funnel["demo"], true);

    let discover = MarketingPolicy::probe("marketing-cli-parse", &json!({"argv": ["discover"]}))
        .expect("discover default");
    assert_eq!(discover["effective_archetype"], "saas");
    assert_eq!(discover["funnel_mode"], serde_json::Value::Null);

    let ambig = MarketingPolicy::probe(
        "marketing-cli-parse",
        &json!({"argv": ["optimize", "--b", "foo"]}),
    )
    .expect("ambiguous --b");
    assert_eq!(ambig["error_kind"], "ambiguous_option");
    assert_eq!(ambig["error_detail"], "--b");

    let bad_arch = MarketingPolicy::probe(
        "marketing-cli-parse",
        &json!({"argv": ["keywords", "--archetype", "unknown"]}),
    )
    .expect("bad archetype");
    assert_eq!(bad_arch["error_kind"], "invalid_choice");
}

#[test]
fn diagnosis_and_allocation_policies_enforce_thresholds_and_constraints() {
    let diag = MarketingPolicy::probe(
        "marketing-diagnosis-policy",
        &json!({
            "mode": "diagnose",
            "counts": [100, 25, 7, 2],
            "thresholds": [0.25, 0.28, 0.40]
        }),
    )
    .expect("diagnosis");
    assert_eq!(diag["stage"], 2);
    assert_eq!(diag["bottleneck_code"], "onboarding_signup_drop");

    assert!(MarketingPolicy::probe(
        "marketing-diagnosis-policy",
        &json!({
            "mode": "diagnose",
            "counts": [100, 25, 7, 2],
            "thresholds": [0.25, 0.28, 0.40],
            "stage": 3
        }),
    )
    .is_none());

    let explore = MarketingPolicy::probe(
        "marketing-allocation-policy",
        &json!({
            "mode": "explore_check",
            "pairs": [[50, 10], [200, 80]],
            "draws": 4000,
            "min_explore_floor": 0.10
        }),
    )
    .expect("explore check");
    assert_eq!(explore["explore"], true);
    assert_eq!(explore["effective_floor"], 0.10);
    assert_eq!(explore["beta"], json!([[11, 41], [81, 121]]));

    let norm = MarketingPolicy::probe(
        "marketing-allocation-policy",
        &json!({
            "mode": "normalize_shares",
            "wins": [0, 4000],
            "draws": 4000,
            "explore": true,
            "min_explore_floor": 0.10
        }),
    )
    .expect("normalize");
    assert_eq!(norm["shares"], json!([0.0909, 0.9091]));
    assert_eq!(norm["sum_shares"], 1.0);

    let bad = MarketingPolicy::probe(
        "marketing-allocation-policy",
        &json!({
            "mode": "validate_constraints",
            "variants": [
                {"thompson_traffic_share": 0.2, "bottleneck_code": "healthy_funnel",
                 "engaged_rate": 0.3, "activation_cvr": 0.1, "account_cvr": 0.05, "paid_cvr": -0.01}
            ]
        }),
    )
    .expect("constraints");
    assert_eq!(bad["valid"], false);
    assert_eq!(
        bad["violations"],
        json!(["negative_rate:paid_cvr:0", "share_sum_mismatch"])
    );
}

#[test]
fn report_policy_formats_slug_keywords_table_and_bot_summary() {
    let slug = MarketingPolicy::probe(
        "marketing-report-policy",
        &json!({"mode": "slug", "name": "Desk Craft! 2.0"}),
    )
    .expect("slug");
    assert_eq!(slug["slug"], "desk_craft_2_0");

    let table = MarketingPolicy::probe(
        "marketing-report-policy",
        &json!({
            "mode": "keywords_table",
            "rows": [{
                "archetype": "ecommerce",
                "tier": "comparison",
                "lang": "ko",
                "keyword": "best desk",
                "utm_url": "https://example.com/?utm_source=google"
            }]
        }),
    )
    .expect("table");
    assert_eq!(
        table["lines"],
        json!(["[ECOMMERCE|comparison|ko] best desk -> https://example.com/?utm_source=google"])
    );
}
