//! owner: analysis read parity; allowed imports: store profile, Unicode contract, JSON;
//! forbidden imports: real stores, Git, snapshots, providers; callers/tests: MemoryProcess;
//! verification: selection and analysis output expectations from the Python memory tests.
use super::analysis;

#[test]
fn store_selection_agrees_with_probe_positions_and_rejects_unknown_fields() {
    let mut input = packet(json!([candidate("z"), candidate("a")]));
    let probe = super::MemoryAnalysis::evaluate("analysis-recall", &input).unwrap();
    let store = analysis(input.clone()).unwrap();
    assert_eq!(probe["indices"], json!([1, 0]));
    assert_eq!(store["items"], json!([candidate("a"), candidate("z")]));
    assert_eq!(store["rows"], probe["rows"]);
    input["indices"] = json!([-1]);
    assert!(analysis(input).is_none());
}
use crate::memory_terms::MemoryTerms;
use serde_json::{json, Value};

fn candidate(id: &str) -> Value {
    json!({"id":id, "scope":"analysis", "status":"active", "review_on":"2099-01-01",
        "body":"answer", "digest":"d", "source":"checked",
        "analysis":{"question":"Q", "context":"C", "inputs":"snapshot"},
        "source_files":[{"path":"target.py", "blob":"a".repeat(40)}]})
}

fn packet(records: Value) -> Value {
    json!({"unicode":MemoryTerms::version(), "today":"2026-11-15", "scope":"analysis",
        "binding":{"question":"Q","context":"C"}, "records":records, "output":true})
}

#[test]
fn raw_store_query_trims_without_folding_and_declines_invalid_bindings() {
    let version = json!(MemoryTerms::version());
    let query = json!({"question":" Do NOT change X ", "context":" 한글 "});
    assert!(super::query_binding(query.clone(), &json!("wrong")).is_none());
    assert_eq!(
        super::query_binding(query, &version),
        Some(json!({"question":"Do NOT change X","context":"한글"}))
    );
    assert_eq!(
        super::query_binding(json!({"question":" Q ","context":" C "}), &version),
        Some(json!({"question":"Q","context":"C"}))
    );
    for bad in [
        json!({"question":"Q","context":""}),
        json!({"question":"","context":""}),
        json!({"question":"Q\n","context":"C"}),
        json!({"question":"Q","context":"C","unicode":"other"}),
    ] {
        assert!(super::query_binding(bad, &version).is_none());
    }
}

#[test]
fn raw_queries_partition_ranked_rows_without_reordering_or_losing_an_output() {
    let mut first = candidate("a");
    let mut third = candidate("c");
    first["analysis"]["inputs"] = json!("other");
    third["analysis"]["inputs"] = json!("other");
    let plain = analysis(packet(json!([third, candidate("b"), first]))).unwrap();
    let grouped = super::grouped_inputs(plain.clone()).unwrap();
    assert_eq!(grouped["items"], plain["items"]);
    assert_eq!(grouped["rows"]["values"], plain["rows"]);
    assert_eq!(
        grouped["rows"]["groups"],
        json!({"other":[0,2],"snapshot":[1]})
    );
    let one = analysis(packet(json!([first, third]))).unwrap();
    assert_eq!(super::grouped_inputs(one.clone()), Some(one));
    let mut large = plain;
    large["items"][0]["analysis"]["inputs"] = json!("a".repeat(530_000));
    assert!(super::MemoryJson::projection_fits(&large));
    assert_eq!(super::grouped_inputs(large.clone()), Some(large));
}

#[test]
fn partition_after_key_and_query_sharing_keeps_original_plan_indices() {
    let question = "한".repeat(300);
    let records = (0..900)
        .map(|i| {
            let mut row = candidate(&format!("{i:016x}"));
            row["body"] = json!("문".repeat(500));
            row["analysis"]["question"] = json!(question);
            row["analysis"]["context"] = json!(question);
            if i == 7 || i == 91 {
                row["analysis"]["inputs"] = json!("current");
            }
            row
        })
        .collect();
    let mut input = packet(Value::Array(records));
    input["binding"] = json!({"question":question,"context":question});
    let plain = analysis(input).unwrap();
    assert_eq!(plain["item_texts"]["queries"], json!([question]));
    assert!(plain["plans"].is_array());
    let reply = super::grouped_inputs(plain.clone()).unwrap();
    assert_eq!(reply["plans"]["values"], plain["plans"]);
    assert_eq!(reply["plans"]["groups"]["current"], json!([7, 91]));
    assert_eq!(
        reply["plans"]["groups"]["snapshot"]
            .as_array()
            .unwrap()
            .len(),
        898
    );
    assert!(super::MemoryJson::projection_fits(&reply));
}

#[test]
fn oversized_shared_query_keeps_ranked_evidence_and_output_costs() {
    let question = "문".repeat(300);
    let context = "답".repeat(300);
    let records = (0..1200)
        .rev()
        .map(|i| {
            let mut row = candidate(&format!("{i:016x}"));
            row["analysis"] =
                json!({"context":context,"inputs":format!("{i:064x}"),"question":question});
            row
        })
        .collect::<Vec<_>>();
    let mut input = packet(Value::Array(records));
    input["binding"] = json!({"question":question,"context":context});
    let output = analysis(input).unwrap();
    assert!(super::MemoryJson::projection_fits(&output));
    let table = &output["item_texts"];
    assert_eq!(table["queries"], json!([question, context]));
    assert_eq!(output["rows"].as_array().unwrap().len(), 1200);
    let keys = table["keys"][0].as_array().unwrap();
    let column = keys.iter().position(|key| key == "analysis").unwrap() + 1;
    for (i, row) in output["items"].as_array().unwrap().iter().enumerate() {
        assert_eq!(
            row[column].to_string(),
            json!({"context":1,"inputs":format!("{i:064x}"),"question":0}).to_string()
        );
    }
}

#[test]
fn trusted_query_projects_evidence_after_ranking_and_replacement_checks() {
    let mut first = candidate("a");
    first["opaque"] = json!("x".repeat(560_000));
    first["applies_when"] = json!("here");
    first["not_when"] = json!("later");
    first["analysis_status"] = json!("stored");
    let mut second = first.clone();
    second["id"] = json!("b");
    second["replaces"] = json!("old");
    second["analysis"]["inputs"] = json!("new");
    let mut input = packet(json!([second, candidate("old"), first]));
    assert!(analysis(input.clone()).is_none());
    input["recall_only"] = json!(true);
    let reply = super::grouped_inputs(analysis(input.clone()).unwrap()).unwrap();
    assert!(super::MemoryJson::projection_fits(&reply));
    assert_eq!(reply["rows"]["groups"], json!({"snapshot":[0],"new":[1]}));
    let items = reply["items"].as_array().unwrap();
    assert_eq!(items.len(), 2);
    for (index, original) in [first, second].iter().enumerate() {
        let item = &items[index];
        let output = &reply["rows"]["values"][index]["item"];
        assert_eq!(output["analysis_status"], "candidate_only");
        for name in ["analysis", "scope", "source_files"] {
            assert_eq!(item[name], original[name]);
        }
        for name in ["id", "digest", "body", "source", "applies_when", "not_when"] {
            assert_eq!(item[name], original[name]);
            assert_eq!(output[name], original[name]);
        }
        assert_eq!(item.as_object().unwrap().len(), 9);
    }
    input["recall_only"] = json!(false);
    assert!(analysis(input.clone()).is_none());
    input["recall_only"] = json!(true);
    input.as_object_mut().unwrap().remove("output");
    assert!(analysis(input).is_none());
}

#[test]
fn projection_retains_evidence_only_in_the_original_candidates() {
    let row = candidate("a");
    let result = analysis(packet(json!([row]))).unwrap();
    assert_eq!(result["items"][0], row);
    assert_eq!(
        result["rows"][0],
        json!({"item":{
        "id":"a", "digest":"d", "body":"answer", "source":"checked",
        "analysis_status":"candidate_only"
    }, "size":102})
    );
}

#[test]
fn size_counts_unicode_and_json_escapes_with_both_conditions() {
    let mut row = candidate("a");
    row["body"] = json!("한글😀\n\"\\");
    row["applies_when"] = json!("condition");
    row["not_when"] = json!("except");
    let result = analysis(packet(json!([row]))).unwrap();
    let projection = &result["rows"][0];
    assert_eq!(projection["size"], 156);
    assert_eq!(projection["item"]["applies_when"], "condition");
    assert_eq!(projection["item"]["not_when"], "except");
}

#[test]
fn ranked_positions_keep_each_body_with_its_own_snapshot() {
    let mut first = candidate("a");
    first["analysis"]["inputs"] = json!("older");
    first["body"] = json!("original");
    let result = analysis(packet(json!([candidate("z"), first, candidate("a")]))).unwrap();
    assert_eq!(result["items"][0]["analysis"]["inputs"], "older");
    assert_eq!(result["rows"][0]["item"]["body"], "original");
    assert_eq!(result["rows"][1]["item"]["body"], "answer");
    assert_eq!(result["items"][2]["id"], "z");
    assert_eq!(result["rows"][2]["item"]["id"], "z");
}

#[test]
fn exact_analysis_identity_excludes_general_scope_case_and_context_mismatches() {
    let mut general = candidate("all");
    general["scope"] = json!("all");
    let mut case = candidate("case");
    case["analysis"]["question"] = json!("q");
    let mut context = candidate("ctx");
    context["analysis"]["context"] = json!("other");
    let result = analysis(packet(json!([general, case, context]))).unwrap();
    assert_eq!(result, json!({"items":[], "rows":[]}));
}

#[test]
fn interrupted_replacement_stays_hidden_after_successor_retires() {
    let mut new = candidate("new");
    new["replaces"] = json!("old");
    new["status"] = json!("retired");
    let result = analysis(packet(json!([candidate("old"), new]))).unwrap();
    assert_eq!(result, json!({"items":[], "rows":[]}));
}

#[test]
fn review_boundary_precedes_projection_and_legacy_pending_remains_eligible() {
    let mut expired = candidate("expired");
    expired["review_on"] = json!("2026-11-15");
    let mut pending = candidate("pending");
    pending["status"] = json!("pending");
    let result = analysis(packet(json!([expired, pending]))).unwrap();
    assert_eq!(result["items"], json!([pending]));
    assert_eq!(result["rows"][0]["item"]["id"], "pending");
}

#[test]
fn all_candidates_survive_until_python_checks_sources_and_budget() {
    let rows: Vec<_> = (0..6)
        .map(|idx| {
            let mut row = candidate(&idx.to_string());
            row["body"] = json!("x".repeat(500));
            row
        })
        .collect();
    let result = analysis(packet(json!(rows))).unwrap();
    assert_eq!(result["items"], json!(rows));
    assert_eq!(result["rows"].as_array().unwrap().len(), 6);
}

#[test]
fn projection_decline_preserves_entire_selection_for_python() {
    let mut invalid = candidate("b");
    invalid["digest"] = Value::Null;
    let rows = json!([candidate("a"), invalid]);
    assert_eq!(analysis(packet(rows.clone())), Some(json!({"items":rows})));
}

#[test]
fn large_store_response_binds_plans_after_sharing_text_without_reprojecting_slots() {
    let body = "검".repeat(500);
    let mut rows = Vec::new();
    for i in (0..640).rev() {
        let mut row = candidate(&format!("{i:016x}"));
        row["body"] = json!(body);
        rows.push(row);
    }
    assert!(!super::MemoryJson::projection_fits(&json!({"items":rows})));
    let result = analysis(packet(json!(rows))).unwrap();
    assert!(super::MemoryJson::projection_fits(&result));
    assert_eq!(result["item_texts"], json!([body, "checked"]));
    assert_eq!(result["items"].as_array().unwrap().len(), 640);
    assert_eq!(result["plans"].as_array().unwrap().len(), 640);
    for (i, original) in rows.iter().rev().enumerate() {
        let item = &result["items"][i];
        assert_eq!(item["id"], original["id"]);
        assert_eq!(item["body"], 0);
        assert_eq!(item["analysis"], original["analysis"]);
        assert_eq!(item["source_files"], original["source_files"]);
        let expected = super::MemoryAnalysis::project_rows(std::iter::once(original)).unwrap();
        assert_eq!(
            result["plans"][i],
            json!([expected[0]["size"], ["id", "digest", "body", "source"]])
        );
    }
}

#[test]
fn response_limit_drops_only_projection_without_reselecting() {
    let mut row = candidate("a");
    row["body"] = json!("x".repeat(500));
    row["extra"] = json!("x".repeat(1024 * 1024 - 1100));
    let result = analysis(packet(json!([row]))).unwrap();
    assert!(result.get("rows").is_none());
    assert_eq!(result["items"][0], row);
    assert!(serde_json::to_vec(&result).unwrap().len() + 64 <= 1024 * 1024);
}

#[test]
fn optional_output_keeps_the_legacy_contract_and_rejects_numeric_flags() {
    let mut input = packet(json!([candidate("a")]));
    input.as_object_mut().unwrap().remove("output");
    assert_eq!(
        analysis(input.clone()),
        Some(json!({"items":[candidate("a")]}))
    );
    input["output"] = json!(1);
    assert!(analysis(input).is_none());
}
