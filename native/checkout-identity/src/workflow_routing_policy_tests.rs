use super::*;

#[test]
fn effect_floors_and_prohibitions_keep_the_highest_rank() {
    let probe = |required: Value, prohibited: Value| {
        WorkflowRoutingPolicy::probe(
            "workflow-effect-ranks",
            &json!({"required":required,"prohibited":prohibited}),
        )
    };
    for rank in 0..=4 {
        for required in [
            json!([rank, 0, 0]),
            json!([0, rank, 0]),
            json!([0, 0, rank]),
        ] {
            assert_eq!(
                probe(required, json!([1, 3, 2])),
                Some(json!({"effective":rank,"prohibited":3,"approval_required":rank >= 2}))
            );
        }
    }
    assert!(probe(json!([0, 0]), json!([])).is_none());
    assert!(probe(json!([0, 0, 5]), json!([])).is_none());
    assert!(probe(json!([0, 0, 0]), json!([false])).is_none());
    assert_eq!(
        probe(json!([1, 0, 0]), json!([])).unwrap()["prohibited"],
        Value::Null
    );
}

fn base_flags(overrides: &[(&str, bool)]) -> Value {
    let mut map = serde_json::Map::new();
    for key in [
        "has_broad",
        "has_exact",
        "has_scoped",
        "has_risky",
        "has_direct_question",
        "asks_agent_action",
        "has_branch_cleanup_action",
        "asks_drill",
        "has_review_action",
        "has_commit_action",
        "has_release_action",
        "has_refactor_action",
        "has_test_action",
        "has_workflow_setup_action",
        "has_ui_feature_action",
        "commit_release_substep",
        "commit_risk_blocked",
        "has_release_scope",
        "release_risk_blocked",
        "has_inspection",
        "inspection_lacks_target",
        "has_mutation_request",
        "has_follow_up_approval",
        "has_vague",
        "short_without_target",
        "underspecified_action",
    ] {
        map.insert(key.to_string(), Value::Bool(false));
    }
    for (key, value) in overrides {
        map.insert((*key).to_string(), Value::Bool(*value));
    }
    json!({"flags": Value::Object(map)})
}

#[test]
fn request_decision_covers_priority_branches_and_defaults() {
    let direct = WorkflowRoutingPolicy::probe(
        "workflow-request-decision",
        &base_flags(&[("has_direct_question", true)]),
    )
    .unwrap();
    assert_eq!(direct["route"], json!("none"));
    assert_eq!(direct["clarity"], json!("direct-question"));
    assert_eq!(direct["effort"], json!("quick"));
    assert_eq!(direct["response_mode"], json!("answer_first"));

    let broad_question = WorkflowRoutingPolicy::probe(
        "workflow-request-decision",
        &base_flags(&[("has_direct_question", true), ("has_broad", true)]),
    )
    .unwrap();
    assert_eq!(broad_question["route"], json!("product"));
    assert_eq!(broad_question["effort"], json!("standard"));

    let risky = WorkflowRoutingPolicy::probe(
        "workflow-request-decision",
        &base_flags(&[("has_risky", true)]),
    )
    .unwrap();
    assert_eq!(risky["route"], json!("ambiguity"));
    assert_eq!(risky["grill_me"], json!(true));
    assert_eq!(risky["clarity"], json!("risky-unclear"));

    let cleanup = WorkflowRoutingPolicy::probe(
        "workflow-request-decision",
        &base_flags(&[("has_branch_cleanup_action", true), ("has_risky", true)]),
    )
    .unwrap();
    assert_eq!(cleanup["route"], json!("cleanup"));
    assert_eq!(cleanup["effort"], json!("quick"));

    let review = WorkflowRoutingPolicy::probe(
        "workflow-request-decision",
        &base_flags(&[("has_review_action", true), ("has_risky", true)]),
    )
    .unwrap();
    assert_eq!(review["route"], json!("review"));

    let inspection = WorkflowRoutingPolicy::probe(
        "workflow-request-decision",
        &base_flags(&[("has_inspection", true)]),
    )
    .unwrap();
    assert_eq!(inspection["route"], json!("analysis"));

    let mutate_inspection = WorkflowRoutingPolicy::probe(
        "workflow-request-decision",
        &base_flags(&[("has_inspection", true), ("has_mutation_request", true)]),
    )
    .unwrap();
    assert_eq!(mutate_inspection["route"], json!("task"));
}

#[test]
fn request_decision_declines_missing_extra_or_non_bool_flags() {
    assert!(
        WorkflowRoutingPolicy::probe("workflow-request-decision", &json!({"flags": {}})).is_none()
    );
    let mut bad = base_flags(&[]);
    bad["flags"]["has_exact"] = json!(1);
    assert!(WorkflowRoutingPolicy::probe("workflow-request-decision", &bad).is_none());
    let mut extra = base_flags(&[]);
    extra["flags"]["extra"] = json!(false);
    assert!(WorkflowRoutingPolicy::probe("workflow-request-decision", &extra).is_none());
}

#[test]
fn auto_route_selects_catalog_answer_or_triage_and_populates_request() {
    let cmds = json!(["analysis", "review", "task", "triage"]);
    let review = WorkflowRoutingPolicy::probe(
        "workflow-auto-route",
        &json!({
            "recommended_shape": "review",
            "response_mode": "prepare_intent",
            "effort": "quick",
            "explicit_request": "",
            "prompt": "Review diff",
            "valid_commands": cmds,
        }),
    )
    .unwrap();
    assert_eq!(
        review,
        json!({"command": "review", "effort": "quick", "effective_request": "Review diff", "set_request": true})
    );

    let answer = WorkflowRoutingPolicy::probe(
        "workflow-auto-route",
        &json!({
            "recommended_shape": "none",
            "response_mode": "answer_first",
            "effort": "",
            "explicit_request": "",
            "prompt": "What does this do?",
            "valid_commands": ["analysis", "review", "task", "triage"],
        }),
    )
    .unwrap();
    assert_eq!(
        answer,
        json!({"command": "analysis", "effort": "standard", "effective_request": "What does this do?", "set_request": true})
    );

    let triage = WorkflowRoutingPolicy::probe(
        "workflow-auto-route",
        &json!({
            "recommended_shape": "unknown",
            "response_mode": "clarify_first",
            "effort": "standard",
            "explicit_request": "",
            "prompt": "do something",
            "valid_commands": ["analysis", "review", "task", "triage"],
        }),
    )
    .unwrap();
    assert_eq!(
        triage,
        json!({"command": "triage", "effort": "standard", "effective_request": "", "set_request": false})
    );
}

#[test]
fn route_flags_and_dual_run_compare_enforce_exact_contracts() {
    let conflict = WorkflowRoutingPolicy::probe(
        "workflow-route-flags",
        &json!({
            "action": "route",
            "advisory": true,
            "request_classified": true,
            "has_classification_evidence": true,
        }),
    )
    .unwrap();
    assert_eq!(conflict["ok"], json!(false));
    assert!(conflict["error"].as_str().unwrap().contains("--advisory"));

    let dispatch_missing = WorkflowRoutingPolicy::probe(
        "workflow-route-flags",
        &json!({
            "action": "dispatch",
            "advisory": false,
            "request_classified": true,
            "has_classification_evidence": false,
        }),
    )
    .unwrap();
    assert_eq!(dispatch_missing["ok"], json!(false));
    assert!(dispatch_missing["error"]
        .as_str()
        .unwrap()
        .starts_with("Dispatch --request-classified"));

    let no_legacy = WorkflowRoutingPolicy::probe(
        "workflow-dual-run-compare",
        &json!({
            "has_legacy": false,
            "legacy_response_mode": "",
            "envelope_mode": "work",
            "envelope_refused": false,
        }),
    )
    .unwrap();
    assert_eq!(no_legacy, json!({"status": "no_legacy_result"}));

    let refused = WorkflowRoutingPolicy::probe(
        "workflow-dual-run-compare",
        &json!({
            "has_legacy": true,
            "legacy_response_mode": "clarify_first",
            "envelope_mode": "work",
            "envelope_refused": true,
        }),
    )
    .unwrap();
    assert_eq!(refused["status"], json!("envelope_refused"));

    let agree = WorkflowRoutingPolicy::probe(
        "workflow-dual-run-compare",
        &json!({
            "has_legacy": true,
            "legacy_response_mode": "answer_first",
            "envelope_mode": "answer",
            "envelope_refused": false,
        }),
    )
    .unwrap();
    assert_eq!(agree["status"], json!("agree"));
}
