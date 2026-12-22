//! owner: merged checklist coverage fixtures; allowed imports: the answer probe and serde_json;
//! forbidden imports: filesystem, providers, browser and network;
//! callers/tests: page_verify_answers and Python DeriveTests, AnswerBatchTests, OfflineProbeCallerTests;
//! verification: rule signatures, retained claims, ASCII boundaries and declines.

use super::probe;
use serde_json::{json, Value};

fn input(request: &str) -> Value {
    // These are the Python MENU_ITEMS signatures sent by the caller.
    json!({
        "kind":"checklist-menu", "ids":["loads-clean", "input-reaches-controls"],
        "claims":["Loads without errors.", "Pointer reaches controls."],
        "request":request, "answer":"[]",
        "rules":[[
            r"take.?off|landing|\bland\b|lift.?off|hover|ascen|descen|vtol|\bfl(?:y|ies|ight)\b|aircraft|spaceship|drone",
            "level|pitch|nose|attitude|tail",
            r"\brockets?\b|booster|launch vehicle|capsule|saturn|falcon|artemis|starship",
        ],[
            r"orbit|zoom|\bdrag|rotate|\bpan\b|camera control|touch|swipe|mouse",
            "drag|wheel|pointer|swipe", "",
        ]],
    })
}

fn uncovered(request: &str) -> Value {
    let mut data = input(request);
    data["answer"] = json!(r#"Here: [{"id":"Input Reaches Controls!", "claim":"Ready"}]"#);
    probe(&data).unwrap()
}

#[test]
fn original_fields_preserve_dictionary_order_and_duplicate_key_position() {
    let answer = r#"[{"id":"a","verdict":"fail",
        "reason":{"z":0,"a":{"y":false,"b":null},"z":true},
        "evidence":{"z":"first","a":"file.rs:2"},
        "contradicting_step":{"z":1,"a":2}}]"#;
    let code = json!({"kind":"code","answer":answer,"ids":["a"]});
    let rows = probe(&code).unwrap();
    assert_eq!(
        rows["rows"][0]["reason"],
        "{'z': True, 'a': {'y': False, 'b': None}}"
    );
    assert_eq!(
        rows["rows"][0]["evidence"],
        "{'z': 'first', 'a': 'file.rs:2'}"
    );
    assert_eq!(rows["rows"][0]["verdict"], "fail");
    let mut screen = json!({"kind":"screen","answer":answer,"ids":["a"],
        "labels":["{'z': 1, 'a': 2}"],"observer_error":null,"has_timeline":false});
    assert_eq!(probe(&screen).unwrap()["rows"][0]["verdict"], "fail");
    screen["labels"] = json!(["{'a': 2, 'z': 1}"]);
    assert_eq!(probe(&screen).unwrap()["rows"][0]["verdict"], "unobserved");

    let mut data = input("hover");
    data["answer"] = json!(
        r#"[{"id":"a","claim":{"z":"pitch","a":1},
        "evidence":{"text":false,"unknown":[],"code":true}}]"#
    );
    let plan = probe(&data).unwrap();
    assert_eq!(plan["derived"][0]["claim"], "{'z': 'pitch', 'a': 1}");
    assert_eq!(plan["derived"][0]["evidence"], json!(["text", "code"]));
    assert_eq!(plan["flags"], json!([false, false]));
}

#[test]
fn indexed_checklist_preserves_repetitions_and_validates_all_definitions() {
    let mut data = input("hover and mouse");
    let definitions = json!([null,
        {"id":"Loads Clean","claim":{"z":1,"a":false},"evidence":{"text":0,"code":1}},
        {"id":"input-reaches-controls","claim":"pitch"}]);
    let mut order = vec![0; 2500];
    order.extend([1; 10]);
    order.push(2);
    data["kind"] = json!("checklist-indexed");
    data["answer"] = json!(definitions.to_string());
    data["order"] = json!(order);
    let plan = probe(&data).unwrap();
    assert_eq!(plan["generic"], json!([1]));
    assert_eq!(plan["flags"], json!([true, false]));
    let items = plan["derived"].as_array().unwrap();
    assert_eq!(items.len(), 10);
    assert!(items
        .iter()
        .all(|row| row["claim"] == "{'z': 1, 'a': False}"
            && row["evidence"] == json!(["text", "code"])));
    for bad in [
        json!([]),
        json!([0, 1]),
        json!([1, 0, 2]),
        json!([0, 1, 2, 3]),
        json!([0, 1, 2, false]),
        json!(vec![0; 4097]),
    ] {
        data["order"] = bad;
        assert!(probe(&data).is_none());
    }
    data["order"] = json!(order);
    let mut malformed = definitions;
    malformed[2]["evidence"] = json!([{}]);
    data["answer"] = json!(malformed.to_string());
    assert!(probe(&data).is_none());
    data["answer"] = json!(json!([{"id":"a","claim":"x","phase":"p".repeat(41000)}]).to_string());
    data["order"] = json!([0, 0, 0, 0, 0, 0, 0, 0, 0, 0]);
    assert!(probe(&data).is_none());
}

#[test]
fn streamed_definitions_bound_retained_rows_and_validate_the_unused_tail() {
    let mut data = input("hover and mouse");
    let mut rows = vec![
        Value::Null,
        json!({"id":"Loads Clean","claim":"x".repeat(300)+"pitch"}),
    ];
    rows.extend((0..200).map(|i| json!({"id":format!("row-{i}"),"claim":"x".repeat(400)})));
    rows.push(json!({"id":"input-reaches-controls","claim":"pitch","phase":"p".repeat(70000)}));
    let mut order = vec![0, 1];
    order.extend(1..rows.len());
    data["kind"] = json!("checklist-indexed");
    data["answer"] = json!({"stream":json!(rows).to_string()});
    data["order"] = json!(order);
    let plan = probe(&data).unwrap();
    assert_eq!(plan["processed"], json!(order.len()));
    assert_eq!(plan["generic"], json!([1]));
    assert_eq!(plan["flags"], json!([true, false]));
    assert_eq!(plan["derived"][0], plan["derived"][1]);
    assert_eq!(plan["derived"][9]["id"], "row-7");
    let mut bad = data.clone();
    bad["order"][3] = json!(3);
    assert!(probe(&bad).is_none());
    bad = data.clone();
    bad["answer"] = json!(json!(rows).to_string());
    assert!(probe(&bad).is_none());
    rows.last_mut().unwrap()["evidence"] = json!([{}]);
    data["answer"] = json!({"stream":json!(rows).to_string()});
    assert!(probe(&data).is_none());
    rows.last_mut().unwrap()["evidence"] = json!(["code"]);
    rows[1]["phase"] = json!("a".repeat(65536));
    data["answer"] = json!({"stream":json!(rows).to_string()});
    assert!(probe(&data).is_none());
}

#[test]
fn shared_claims_are_charged_and_all_definitions_are_checked() {
    let mut data = input("hover");
    let mut rows = (0..800)
        .map(|i| {
            json!({"id":format!("step-{i}"),"claim":i%2,
        "evidence":{"text":0,"code":1}})
        })
        .collect::<Vec<_>>();
    rows[0]["id"] = json!("Loads Clean");
    data["kind"] = json!("checklist-indexed");
    data["order"] = json!((0..800).collect::<Vec<_>>());
    data["answer"] = json!({"claim_table":[format!("{}pitch","눈".repeat(300)), "🙂".repeat(250)],
        "definitions":json!(rows).to_string()});
    let plan = probe(&data).unwrap();
    assert_eq!(plan["claim_count"], 2);
    assert_eq!(plan["processed"], 800);
    assert_eq!(plan["generic"], json!([1]));
    assert_eq!(plan["derived"][0]["claim"], "눈".repeat(300));
    assert_eq!(plan["derived"][1]["evidence"], json!(["text", "code"]));
    assert_eq!(plan["flags"], json!([true, false]));
    for bad in [json!(true), json!(2), json!(-1), json!("0")] {
        rows[799]["claim"] = bad;
        data["answer"]["definitions"] = json!(json!(rows).to_string());
        assert!(probe(&data).is_none());
    }
    rows[799]["claim"] = json!(1);
    rows[799]["evidence"] = json!([[]]);
    data["answer"]["definitions"] = json!(json!(rows).to_string());
    assert!(probe(&data).is_none());
    rows[799]["evidence"] = json!([]);
    rows[0]["claim"] = json!(1);
    data["answer"]["definitions"] = json!(json!(rows).to_string());
    assert!(probe(&data).is_none());
    rows[0]["claim"] = json!(0);
    data["answer"]["definitions"] = json!(json!(rows).to_string());
    data["answer"]["claim_table"][1] = json!("x".repeat(3000));
    assert!(probe(&data).is_none());
}

#[test]
fn dense_checklist_counts_valid_rows_but_validates_the_tail() {
    let mut data = input("hover");
    let mut rows = vec![Value::Null; 1500];
    rows.push(json!({"id":"Loads Clean","claim":"ready"}));
    rows.extend((1..10).map(|i| json!({"id":i,"claim":"ready"})));
    rows.push(json!({"id":"input-reaches-controls","claim":"pitch"}));
    data["answer"] = json!(rows).to_string().into();
    let plan = probe(&data).unwrap();
    assert_eq!(plan["generic"], json!([1]));
    assert_eq!(plan["derived"].as_array().unwrap().len(), 10);
    assert_eq!(plan["derived"][9]["id"], "9");
    assert_eq!(plan["flags"], json!([true, false]));
    let mut plain = json!({"kind":"checklist","ids":data["ids"],"answer":data["answer"]});
    assert_eq!(probe(&plain).unwrap()["derived"], plan["derived"]);
    rows.push(json!({"id":"bad","claim":"late","evidence":[{}]}));
    data["answer"] = json!(rows).to_string().into();
    plain["answer"] = data["answer"].clone();
    assert!(probe(&data).is_none());
    assert!(probe(&plain).is_none());
}

#[test]
fn retained_generic_pointer_covers_the_mouse() {
    let plan = probe(&input("Landing and mouse")).unwrap();
    assert_eq!(plan["generic"], json!([0, 1]));
    assert_eq!(plan["flags"], json!([true, false]));
}

#[test]
fn normalized_replacement_no_longer_supplies_pointer_coverage() {
    let plan = uncovered("TAKE-OFF and orbit");
    assert_eq!(plan["generic"], json!([0]));
    assert_eq!(plan["derived"][0]["id"], "input-reaches-controls");
    assert_eq!(plan["flags"], json!([true, true]));
}

#[test]
fn drag_requires_only_a_word_start() {
    for term in ["drag", "DRAGGING", "by-dragging", "overdrag / drag2"] {
        assert_eq!(uncovered(term)["flags"], json!([false, true]));
    }
    assert_eq!(
        uncovered("overdrag _drag 2drag")["flags"],
        json!([false, false])
    );
}

#[test]
fn pan_still_requires_both_boundaries() {
    assert_eq!(uncovered("panorama")["flags"], json!([false, false]));
    assert_eq!(uncovered("camera: pan!")["flags"], json!([false, true]));
}

#[test]
fn optional_gap_cannot_cross_a_newline() {
    assert_eq!(uncovered("take\noff")["flags"], json!([false, false]));
    assert_eq!(uncovered("lift off")["flags"], json!([true, false]));
}

#[test]
fn rocket_exclusion_applies_only_to_attitude() {
    assert_eq!(
        uncovered("ROCKETS landing, zoom")["flags"],
        json!([false, true])
    );
    assert_eq!(uncovered("rocketry flight")["flags"], json!([true, false]));
}

#[test]
fn derived_ids_and_claims_are_both_searched_case_insensitively() {
    let mut data = input("hover, swipe");
    data["answer"] = json!(
        r#"[{"id":"Input Reaches Controls", "claim":"WHEEL"},
                                {"id":"Level Body", "claim":"Visible"}]"#
    );
    assert_eq!(probe(&data).unwrap()["flags"], json!([false, false]));
}

#[test]
fn truncated_claim_does_not_cover_a_rule_past_the_cutoff() {
    let mut data = input("hover");
    data["answer"] = json!([{"id":"body","claim":"x".repeat(300) + "pitch"}])
        .to_string()
        .into();
    assert_eq!(probe(&data).unwrap()["flags"], json!([true, false]));
}

#[test]
fn mixed_script_requests_preserve_python_boundaries_and_literal_gaps() {
    for (request, expected) in [
        ("비행land 화면drag", [false, false]),
        ("비행 land・dragging", [true, true]),
        ("take✈off・pan글", [true, false]),
        ("take✈✈off・pan", [false, true]),
        ("flİght and ſwipe", [true, true]),
        ("lıft off rocKet", [false, false]),
        ("²land pan²", [false, false]),
    ] {
        assert_eq!(uncovered(request)["flags"], json!(expected), "{request}");
    }
    let mut data = input("flight");
    data["answer"] = json!(r#"[{"id":"x","claim":"\ud55c"}]"#);
    assert_eq!(probe(&data).unwrap()["flags"], json!([true, false]));
    data["answer"] = json!(r#"[{"id":"x","claim":"한글 PITCH"}]"#);
    assert_eq!(probe(&data).unwrap()["flags"], json!([false, false]));
}

#[test]
fn multilingual_ids_replace_generic_rows_after_lowercasing() {
    let mut data = input("hover");
    data["answer"] = json!([
        {"id":"한글 Loads🌎Clean!","claim":"로딩"},
        {"id":"İK--한글 2","claim":"번호"},
        {"id":"화면","claim":"표시"},
        {"id":format!("{}界x","A".repeat(47)),"claim":"cut"}
    ])
    .to_string()
    .into();
    let plan = probe(&data).unwrap();
    assert_eq!(plan["generic"], json!([1]));
    let rows = &plan["derived"];
    assert_eq!(rows[0]["id"], "loads-clean");
    assert_eq!(rows[1]["id"], "i-k---2");
    assert_eq!(rows[2]["id"], "");
    assert_eq!(rows[3]["id"], json!(format!("{}-", "a".repeat(47))));
}

#[test]
fn scalar_checklist_fields_keep_python_spelling_and_default_phase() {
    let mut data = input("page");
    data["answer"] = json!([
        {"id":0,"claim":"ignore"},
        {"id":true,"claim":false},
        {"id":-7,"claim":true,"phase":0,"evidence":[false,null,1,"text","text"]},
        {"id":true,"claim":42,"phase":-1}
    ])
    .to_string()
    .into();
    let plan = probe(&data).unwrap();
    assert_eq!(
        plan["derived"],
        json!([
            {"id":"7","claim":"True","phase":"any","evidence":["text","text"],"source":"derived"},
            {"id":"true","claim":"42","phase":"-1","evidence":["screenshots"],"source":"derived"}
        ])
    );
    for bad in [
        json!({"id":"a","claim":1.5}),
        json!({"id":"a","claim":"x","evidence":[[]]}),
    ] {
        data["answer"] = json!([bad]).to_string().into();
        assert!(probe(&data).is_none());
    }
}

#[test]
fn stale_signature_or_missing_generic_claim_declines() {
    let mut data = input("drag");
    data["rules"][1][0] = json!(r"\bdrag\b");
    assert!(probe(&data).is_none());
    let mut data = input("hover");
    data["claims"] = json!(["Loads"]);
    assert!(probe(&data).is_none());
}
