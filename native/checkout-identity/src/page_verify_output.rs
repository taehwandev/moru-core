//! owner: page verification round outcomes; allowed imports: JSON, collections and pure page verdict helpers;
//! forbidden imports: state, Git, browser, providers or other I/O;
//! callers/tests: verify_project, CLI, AGY stop hook and test_page_verify_output_batches;
//! verification: pointer settlement before normalization, round table order, unchecked items and notice priority.

use crate::page_verify_offline::{disclosure_slots, probe as offline, slot_table};
use serde_json::{json, Value};
use std::collections::HashMap;

#[path = "page_verify_output/archive_row.rs"]
mod archive_row;
#[path = "page_verify_verdict_groups.rs"]
mod verdict_groups;

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let mode = payload.get("mode")?.as_str()?;
    let mut fields = payload.as_object()?.len();
    let mut blocked;
    let mut occlusion = None;
    let payload =
        if matches!(mode, "basic" | "floor" | "observer") && payload.get("report").is_some() {
            let report = offline(
                "page-verify-pointer-occlusion",
                &json!({"report":payload.get("report")?}),
            )?;
            if report.get("count")?.as_u64()? == 0 || payload.get("groups").is_some() {
                return None;
            }
            blocked = payload.clone();
            let floor = if mode == "observer" {
                &mut blocked
            } else {
                blocked.get_mut("floor")?
            };
            if !floor
                .get("items")?
                .as_array()?
                .iter()
                .any(|item| item["id"] == "input-reaches-controls")
                || !floor.get("invisible_blockers")?.as_array()?.is_empty()
            {
                return None;
            }
            // A private slot drives the existing failure and skip rules. The
            // caller binds the corresponding local text after validating both.
            floor["invisible_blockers"] = json!(["\0"]);
            fields -= 1;
            occlusion = Some(report);
            &blocked
        } else {
            payload
        };
    if let Some(groups) = payload.get("groups") {
        // An occlusion needs a local description. Never settle a clear
        // round when any of the six groups contains a blocked point.
        let groups = groups.as_array()?;
        let floor = match mode {
            "floor" | "basic" => payload.get("floor")?,
            "finalized" | "verdict_groups" | "observer" => payload,
            _ => return None,
        };
        if !groups.iter().all(Value::is_string)
            || !floor.get("invisible_blockers")?.as_array()?.is_empty()
        {
            return None;
        }
        let hits = offline("page-verify-pointer-occlusion", &json!({"groups":groups}))?;
        if !hits
            .get("indices")?
            .as_array()?
            .iter()
            .all(|row| row.as_array().is_some_and(Vec::is_empty))
        {
            return None;
        }
        fields -= 1;
    }
    let mut result = match (mode, fields) {
        ("basic", 2) if payload.get("groups").is_some() || occlusion.is_some() => {
            offline("page-verify-basic-round", payload.get("floor")?)
        }
        ("floor", 3) => floor_round(payload),
        ("observer", 5) => {
            let items = payload.get("items")?.as_array()?;
            let error = payload.get("observer_error")?.as_str()?;
            let visible = 400 - "unverified: observer failed: ".len();
            if !(1..=128).contains(&items.len())
                || error.is_empty()
                || error.chars().count() > visible
            {
                return None;
            }
            // An observation error overrides basic failures, but independent
            // input evidence still settles the pointer item before normalization.
            let reason = format!("observer failed: {error}");
            let mut rows = Vec::with_capacity(items.len());
            for item in items {
                if item.as_object()?.len() != 1 {
                    return None;
                }
                rows.push(
                    json!({"id":item.get("id")?.as_str()?, "verdict":"unobserved","reason":reason}),
                );
            }
            settle_and_normalize(&rows, payload)
        }
        ("skipped", 5) => skipped(payload),
        ("finalized", 4) => finalized(payload),
        ("verdict_groups" | "blocked_verdicts", 4) => verdict_groups::resolve(payload),
        ("cli_plan" | "cli_slots", 2) => {
            cli_plan(payload.get("rows")?.as_array()?, mode == "cli_slots")
        }
        ("archive_row", 2) => archive_row::render(payload.get("shape")?.as_array()?),
        ("round_slots", 2) => slotted_round(payload.get("rows")?.as_array()?),
        ("large_round" | "round" | "cli" | "retry" | "final", 2) => {
            let rows = payload.get("rows")?.as_array()?;
            match (mode, rows.len()) {
                ("large_round", 1025..=4096) | ("round", 1..=1024) => round_report(rows),
                ("cli" | "retry" | "final", 1..=1024) => report(rows, mode),
                _ => None,
            }
        }
        _ => None,
    }?;
    if let Some(report) = occlusion {
        result["report"] = report;
    }
    Some(result)
}

fn cli_plan(rows: &[Value], include_table: bool) -> Option<Value> {
    if !(1..=4096).contains(&rows.len()) {
        return None;
    }
    let mut indices = Vec::new();
    let mut blocked = false;
    let mut failures = Vec::with_capacity(if include_table { rows.len() } else { 0 });
    for (index, row) in rows.iter().enumerate() {
        let [fail, unverified, unchecked, observer] = row.as_array()?.as_slice() else {
            return None;
        };
        let fail = fail.as_bool()?;
        let unverified = unverified.as_bool()?;
        let unchecked = unchecked.as_bool()?;
        let observer = observer.as_bool()?;
        if unverified && unchecked {
            return None;
        }
        if include_table {
            failures.push(fail);
        }
        if fail && unverified {
            indices.push(index);
            blocked |= observer;
        } else if fail && !unchecked {
            blocked = true;
        }
    }
    let failed = blocked || indices.len() == rows.len();
    let mut result = json!({"indices":indices, "failed":failed});
    if include_table {
        result["table"] = Value::String(slot_table(failures.into_iter())?);
        result["summary"] = if indices.is_empty() {
            json!("")
        } else {
            Value::String(disclosure_slots(result["indices"].as_array()?, None)?)
        };
    }
    Some(result)
}

fn slotted_round(effects: &[Value]) -> Option<Value> {
    if !(1..=4096).contains(&effects.len())
        || effects.iter().any(|v| !v.is_null() && !v.is_string())
    {
        return None;
    }
    // Use the same effect buckets and table renderer as a literal report.
    // Only the verdict and its position are needed for either projection.
    let summary = offline("page-verify-effect-summary", &json!({"rows": effects}))?;
    let table = slot_table(effects.iter().map(|basis| !basis.is_null()))?;
    let mut result = json!({});
    result["table"] = Value::String(table);
    result["summary"] = summary;
    Some(result)
}

fn round_report(rows: &[Value]) -> Option<Value> {
    let mut effects = Vec::with_capacity(rows.len());
    for row in rows {
        let fields = row.as_object()?;
        let basis = match fields.get("basis") {
            Some(value) if fields.len() == 4 => value.as_str()?,
            None if fields.len() == 3 => "contradicted",
            _ => return None,
        };
        effects.push(match row.get("verdict")?.as_str()? {
            "pass" => Value::Null,
            "fail" => json!(basis),
            _ => return None,
        });
    }
    let mut summary = offline("page-verify-effect-summary", &json!({"rows": effects}))?;
    for position in summary.get_mut("failing")?.as_array_mut()? {
        let index = usize::try_from(position.as_u64()?).ok()?;
        *position = json!(rows.get(index)?.get("id")?.as_str()?);
    }
    Some(json!({"table": table_text(rows)?, "summary": summary}))
}

fn floor_round(payload: &Value) -> Option<Value> {
    let floor = payload.get("floor")?;
    let items = floor.get("items")?.as_array()?;
    let probed = payload.get("probed")?.as_bool()?;
    if !(1..=128).contains(&items.len()) || floor.get("steps")?.as_array()?.len() > 4096 {
        return None;
    }
    let result = offline("page-verify-floor-results", floor)?;
    let failures = result.get("rows")?.as_array()?;
    if failures.is_empty() {
        return Some(result);
    }
    let rows = skipped_rows(items, failures)?;
    settle_and_normalize(
        &rows,
        &json!({
            "probed": probed, "invisible_blockers": floor.get("invisible_blockers")?,
        }),
    )
}

fn skipped(payload: &Value) -> Option<Value> {
    let rows = skipped_rows(
        payload.get("items")?.as_array()?,
        payload.get("failures")?.as_array()?,
    )?;
    settle_and_normalize(&rows, payload)
}

fn skipped_rows(items: &[Value], failures: &[Value]) -> Option<Vec<Value>> {
    if items.is_empty() || items.len() > 128 || failures.is_empty() || failures.len() > 512 {
        return None;
    }
    let mut by_id = HashMap::new();
    for failure in failures {
        by_id.insert(failure.get("id")?.as_str()?, failure);
    }
    let mut rows = Vec::with_capacity(items.len());
    let mut bytes = 0;
    for item in items {
        let id = item.get("id")?.as_str()?;
        let row = if let Some(failure) = by_id.get(id) {
            (*failure).clone()
        } else {
            let mut row = item.clone();
            row["verdict"] = json!("fail");
            row["basis"] = json!("unchecked");
            row["reason"] = json!("not checked yet: a basic check failed, fix that first");
            row
        };
        bytes += serde_json::to_vec(&row).ok()?.len();
        if bytes > 400_000 {
            return None;
        }
        rows.push(row);
    }
    Some(rows)
}

fn finalized(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if rows.is_empty() || rows.len() > 128 || serde_json::to_vec(rows).ok()?.len() > 400_000 {
        return None;
    }
    for row in rows {
        let fields = row.as_object()?;
        let size = if fields.contains_key("basis") { 4 } else { 3 };
        if fields.len() != size
            || !fields.values().all(Value::is_string)
            || !fields.contains_key("id")
            || !fields.contains_key("reason")
            || !matches!(
                row.get("verdict")?.as_str()?,
                "pass" | "fail" | "unobserved"
            )
        {
            return None;
        }
    }
    settle_and_normalize(rows, payload)
}

fn settle_and_normalize(rows: &[Value], payload: &Value) -> Option<Value> {
    // Most skipped checklists have no input item. Keep admission strict
    // without rebuilding every verdict through the pointer operation.
    if rows.iter().all(|row| {
        row.get("id")
            .and_then(Value::as_str)
            .is_some_and(|id| id != "input-reaches-controls")
    }) {
        payload.get("probed")?.as_bool()?;
        if !payload
            .get("invisible_blockers")?
            .as_array()?
            .iter()
            .all(Value::is_string)
        {
            return None;
        }
        return offline("page-verify-normalize-verdicts", &json!({"settled": rows}));
    }
    let settled = offline(
        "page-verify-settle-input-items",
        &json!({
            "results": rows, "invisible_blockers":payload.get("invisible_blockers")?,
            "probed":payload.get("probed")?,
        }),
    )?;
    offline(
        "page-verify-normalize-verdicts",
        &json!({"settled": settled.get("rows")?}),
    )
}

fn report(rows: &[Value], mode: &str) -> Option<Value> {
    let input = json!({"results":rows});
    let observer = offline("page-verify-observer-error", &input)?;
    let error = observer.get("reason")?.as_str()?;
    if mode != "cli" {
        let response = offline(
            "page-verify-failure-lines",
            &json!({"results":rows,"message":mode}),
        )?;
        let feedback = response.get("text")?.as_str()?;
        if !feedback.is_empty() {
            return Some(json!({"feedback":feedback, "observer":"", "summary":""}));
        }
        if !error.is_empty() {
            return Some(json!({"feedback":"", "observer":error, "summary":""}));
        }
    }
    let mut unverified = Vec::new();
    for row in rows {
        if row["verdict"] == "fail" && row["basis"] == "unverified" {
            unverified.push(json!({
                "id":row.get("id")?, "claim":row.get("claim").cloned().unwrap_or(json!("")),
                "reason":row.get("reason").cloned().unwrap_or(json!("unverified")),
            }));
        }
    }
    let summary = if unverified.is_empty() {
        json!("")
    } else {
        offline(
            "page-verify-unverified-plan",
            &json!({"report_rows":unverified}),
        )?
        .get("text")?
        .clone()
    };
    if mode != "cli" {
        return Some(json!({"feedback":"", "observer":"", "summary":summary}));
    }
    let table = table_text(rows)?;
    let flags = offline("page-verify-blocking-flags", &input)?;
    let blocked = flags.get("flags")?.as_array()?.contains(&Value::Bool(true));
    let failed = blocked || !error.is_empty() || unverified.len() == rows.len();
    Some(json!({"table":table, "summary":summary, "failed":failed}))
}

fn table_text(rows: &[Value]) -> Option<Value> {
    let mut table = Vec::with_capacity(rows.len());
    for row in rows {
        table.push(json!({"id":row.get("id")?, "verdict":row.get("verdict")?, "reason":row.get("reason")?}));
    }
    let mut rendered = offline("page-verify-result-table", &json!({"rows":table}))?;
    Some(rendered.get_mut("text")?.take())
}

#[cfg(test)]
#[path = "page_verify_finalized_tests.rs"]
mod finalized_tests;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn both_slot_modes_match_literal_tables_across_round_sizes() {
        for count in [1, 1024, 1025, 4096] {
            let mut literals = Vec::new();
            let mut effects = Vec::new();
            let mut signals = Vec::new();
            for i in 0..count {
                let fail = i % 4 != 0;
                let verdict = if fail { "fail" } else { "pass" };
                literals.push(json!({"id":"\0","verdict":verdict,"reason":"\0"}));
                effects.push(match i % 4 {
                    0 => Value::Null,
                    1 => json!("contradicted"),
                    2 => json!("unverified"),
                    _ => json!("unchecked"),
                });
                signals.push(json!([fail, i % 4 == 2, i % 4 == 3, false]));
            }
            let expected = table_text(&literals).unwrap();
            let round = probe(&json!({"mode":"round_slots","rows":effects})).unwrap();
            let cli = probe(&json!({"mode":"cli_slots","rows":signals})).unwrap();
            assert_eq!(round["table"], expected);
            assert_eq!(cli["table"], expected);
            let plan = probe(&json!({"mode":"cli_plan","rows":signals})).unwrap();
            assert_eq!(cli["indices"], plan["indices"]);
            assert_eq!(cli["failed"], plan["failed"]);
        }
    }

    #[test]
    fn both_cli_modes_require_four_boolean_signals_even_for_passes() {
        for mode in ["cli_plan", "cli_slots"] {
            for bad in [
                json!([false, false, false]),
                json!([false, false, false, false, false]),
                json!([false, false, false, 0]),
                json!([false, true, true, false]),
                Value::Null,
            ] {
                assert!(
                    probe(&json!({"mode":mode,"rows":[[true,false,false,false],bad]})).is_none()
                );
            }
        }
    }

    #[test]
    fn cli_slots_share_order_and_status_across_both_reports() {
        let run = |rows: Value| probe(&json!({"mode":"cli_slots","rows":rows}));
        let pass = json!([false, false, false, true]);
        let unknown = json!([true, true, false, false]);
        let skipped = json!([true, false, true, true]);
        let result = run(json!([pass, unknown, skipped])).unwrap();
        assert_eq!(result["indices"], json!([1]));
        assert_eq!(result["failed"], false);
        assert!(result["table"]
            .as_str()
            .unwrap()
            .ends_with("\n| \0 | pass | \0 |\n| \0 | fail | \0 |\n| \0 | fail | \0 |"));
        assert!(result["summary"]
            .as_str()
            .unwrap()
            .contains("\n- \0: \0 (\0)\n"));
        assert_eq!(run(json!([pass])).unwrap()["summary"], "");
        let full = run(json!(vec![unknown; 4096])).unwrap();
        assert_eq!(full["failed"], true);
        let summary = full["summary"].as_str().unwrap();
        assert_eq!(summary.matches('\0').count(), 4096 * 3);
        assert!(run(json!(vec![pass; 4097])).is_none());
        assert!(run(json!([[true, true, true, false]])).is_none());
    }

    #[test]
    fn compact_cli_preserves_observer_and_unchecked_precedence() {
        let plan = |rows: Value| probe(&json!({"mode":"cli_plan","rows":rows}));
        let unknown = json!([true, true, false, false]);
        let skipped = json!([true, false, true, true]);
        assert_eq!(
            plan(json!([skipped, unknown])),
            Some(json!({"indices":[1],"failed":false}))
        );
        assert_eq!(plan(json!([unknown])).unwrap()["failed"], true);
        for row in [
            json!([true, true, false, true]),
            json!([true, false, false, false]),
        ] {
            assert_eq!(plan(json!([skipped, row])).unwrap()["failed"], true);
        }
        for row in [
            json!([true, true, true, false]),
            json!([0, false, false, false]),
        ] {
            assert!(plan(json!([row])).is_none());
        }
        assert!(plan(json!(vec![unknown; 4097])).is_none());
    }

    #[test]
    fn slotted_tables_keep_positions_and_buckets_without_source_text() {
        let run = |rows: Value| probe(&json!({"mode":"round_slots","rows":rows}));
        let result = run(json!([null, "unchecked"])).unwrap();
        assert_eq!(result["summary"], json!({"counts":[1,0,0,1],"failing":[1]}));
        assert!(result["table"]
            .as_str()
            .unwrap()
            .ends_with("\n| \0 | pass | \0 |\n| \0 | fail | \0 |"));
        assert!(run(json!(vec![Value::Null; 4096])).is_some());
        for rows in [
            json!([]),
            json!([[null, null]]),
            json!(["pass"]),
            json!(vec![Value::Null; 4097]),
        ] {
            assert!(run(rows).is_none());
        }
    }

    fn round(rows: Value) -> Option<Value> {
        probe(&json!({"mode":"round", "rows":rows}))
    }

    #[test]
    fn round_matches_logged_buckets_and_markdown_order() {
        let result = round(json!([
            {"id":"a","verdict":"pass","reason":"ok"},
            {"id":"b","verdict":"fail","reason":"unverified: missing","basis":"unverified"}
        ]))
        .unwrap();
        assert_eq!(
            result,
            json!({
                "summary":{"counts":[1,0,1,0],"failing":["b"]},
                "table":"| item | verdict | reason |\n| --- | --- | --- |\n| a | pass | ok |\n| b | fail | unverified: missing |"
            })
        );
    }

    #[test]
    fn missing_basis_is_contradicted_and_unchecked_stays_separate() {
        let result = round(json!([
            {"id":"load","verdict":"fail","reason":"error"},
            {"id":"later","verdict":"fail","basis":"unchecked","reason":"skipped"}
        ]))
        .unwrap();
        assert_eq!(
            result["summary"],
            json!({"counts":[0,1,0,1],"failing":["load","later"]})
        );
    }

    #[test]
    fn final_settlement_rejects_occlusion_even_when_probed() {
        let mut payload = json!({"mode":"finalized","probed":true,"groups":["1","","","","",""],
            "rows":[{"id":"input-reaches-controls","verdict":"fail","reason":""}],"invisible_blockers":[]});
        assert_eq!(probe(&payload).unwrap()["rows"][0]["verdict"], "pass");
        payload["groups"][4] = json!("2");
        assert!(probe(&payload).is_none());
        payload["groups"][4] = json!("");
        payload["invisible_blockers"] = json!(["conflict"]);
        assert!(probe(&payload).is_none());
    }

    #[test]
    fn occluded_rounds_settle_the_report_before_skip_and_observer_normalization() {
        let items = json!([{"id":"input-reaches-controls"},{"id":"other"}]);
        let report = json!(["", "", "", "2".repeat(16384), "", ""]);
        let floor = json!({"items":items,"steps":[],"first_console_error":null,
            "invisible_blockers":[],"has_primary_action":false,"has_secondary_controls":false});
        let mut basic = floor.clone();
        basic["probed"] = json!(false);
        basic["observer_error"] = Value::Null;
        for (mut packet, basis) in [
            (
                json!({"mode":"floor","floor":floor,"probed":false,"report":report}),
                json!("unchecked"),
            ),
            (
                json!({"mode":"basic","floor":basic,"report":report}),
                Value::Null,
            ),
            (
                json!({"mode":"observer","items":items,"probed":false,"observer_error":"lost",
                "invisible_blockers":[],"report":report}),
                json!("unverified"),
            ),
        ] {
            let result = probe(&packet).unwrap();
            assert_eq!(result["report"]["count"], 16384);
            assert_eq!(
                result["rows"][0],
                json!({"id":"input-reaches-controls",
                "verdict":"fail","basis":"contradicted","reason":"\0"})
            );
            assert_eq!(result["rows"][1]["basis"], basis);
            for bad in [
                json!(["1", "", "", "", "", ""]),
                json!(["x", "", "", "", "", ""]),
                json!([]),
            ] {
                packet["report"] = bad;
                assert!(probe(&packet).is_none());
            }
            packet["report"] = report.clone();
            packet["groups"] = json!(["1", "", "", "", "", ""]);
            assert!(probe(&packet).is_none());
        }
    }

    #[test]
    fn pointer_groups_must_be_clear_before_floor_settlement() {
        let mut payload = json!({"mode":"floor","probed":true,"groups":["13","","","","","0"],
            "floor":{"items":[{"id":"input-reaches-controls"}],"steps":[],"first_console_error":null,
                "invisible_blockers":[],"has_primary_action":false,"has_secondary_controls":false}});
        assert_eq!(probe(&payload).unwrap()["rows"], json!([]));
        payload["mode"] = json!("basic");
        payload.as_object_mut().unwrap().remove("probed");
        payload["floor"]["probed"] = json!(true);
        payload["floor"]["observer_error"] = Value::Null;
        assert_eq!(probe(&payload).unwrap()["rows"][0]["verdict"], "pass");
        for bad in ["02", "x"] {
            payload["groups"][5] = json!(bad);
            assert!(probe(&payload).is_none());
        }
    }

    #[test]
    fn long_judged_floor_skips_only_on_unchanged_frames() {
        let mut input = json!({"mode":"floor","probed":false,"floor":{
            "steps":vec![json!({"text":0,"shotHash":0});1025],
            "items":[{"id":"action-responds"}],"first_console_error":null,
            "invisible_blockers":[],"has_primary_action":true,"has_secondary_controls":true}});
        input["floor"]["steps"][1024]["label"] = json!("end");
        assert_eq!(probe(&input).unwrap()["rows"][0]["basis"], "contradicted");
        input["floor"]["steps"][1024]["shotHash"] = json!(1024);
        assert_eq!(probe(&input).unwrap()["rows"], json!([]));
        input["floor"]["steps"][1024]["shotHash"] = json!(1025);
        assert!(probe(&input).is_none());
    }

    #[test]
    fn repeated_ids_remain_in_failure_order_across_buckets() {
        let result = round(json!([
            {"id":"x","verdict":"fail","basis":"unchecked","reason":"first"},
            {"id":"z","verdict":"pass","reason":"ok"},
            {"id":"y","verdict":"fail","basis":"contradicted","reason":"second"},
            {"id":"x","verdict":"fail","basis":"unverified","reason":"third"}
        ]))
        .unwrap();
        assert_eq!(
            result["summary"],
            json!({"counts":[1,1,1,1],"failing":["x","y","x"]})
        );
    }

    #[test]
    fn pass_takes_precedence_over_an_inherited_basis() {
        let result =
            round(json!([{"id":"input","verdict":"pass","basis":"unchecked","reason":"clear"}]))
                .unwrap();
        assert_eq!(result["summary"], json!({"counts":[1,0,0,0],"failing":[]}));
    }

    #[test]
    fn table_keeps_literal_pipes_line_breaks_and_unicode() {
        let rows = json!([{"id":"a|b","verdict":"fail","reason":"줄\n🧪"}]);
        let result = round(rows.clone()).unwrap();
        let cli = probe(&json!({"mode":"cli","rows":rows})).unwrap();
        assert_eq!(result["table"], cli["table"]);
        assert!(result["table"]
            .as_str()
            .unwrap()
            .ends_with("| a|b | fail | 줄\n🧪 |"));
    }

    #[test]
    fn nonfinal_verdict_cannot_produce_a_round_summary() {
        assert!(round(json!([{"id":"x","verdict":"unobserved","reason":"unknown"}])).is_none());
    }

    #[test]
    fn unknown_failure_bucket_declines_the_whole_batch() {
        assert!(round(json!([
            {"id":"ok","verdict":"pass","reason":"seen"},
            {"id":"x","verdict":"fail","basis":"invented","reason":"unknown"}
        ]))
        .is_none());
    }

    #[test]
    fn malformed_or_unrequested_fields_cannot_produce_partial_output() {
        for row in [
            json!({"id":"a","verdict":"pass","reason":null}),
            json!({"id":"b","verdict":"fail","reason":"bad","claim":"not requested"}),
            json!({"id":"c","verdict":"fail","basis":"unchecked"}),
        ] {
            assert!(round(json!([row])).is_none());
        }
    }

    #[test]
    fn large_round_rehydrates_duplicate_failures_by_position() {
        let mut rows = vec![json!({"id":"x","verdict":"pass","reason":"ok"}); 4096];
        rows[1] = json!({"id":"y","verdict":"fail","reason":"error"});
        rows[4095] = json!({"id":"y","verdict":"fail","basis":"unchecked","reason":"later"});
        let input = json!({"mode":"large_round","rows":rows});
        let report = probe(&input).unwrap();
        assert_eq!(
            report["summary"],
            json!({"counts":[4094,1,0,1],"failing":["y","y"]})
        );
        assert!(report["table"]
            .as_str()
            .unwrap()
            .ends_with("| y | fail | later |"));
        rows.push(Value::Null);
        assert!(probe(&json!({"mode":"large_round","rows":rows})).is_none());
    }

    #[test]
    fn only_nonempty_bounded_rounds_are_admitted() {
        let row = json!({"id":"x","verdict":"pass","reason":"ok"});
        assert!(round(json!([])).is_none());
        let within = round(Value::Array(vec![row.clone(); 1024])).unwrap();
        assert_eq!(within["summary"]["counts"], json!([1024, 0, 0, 0]));
        assert!(round(Value::Array(vec![row; 1025])).is_none());
    }

    #[test]
    fn oversized_table_declines_instead_of_returning_only_counts() {
        let row = json!({"id":"x","verdict":"pass","reason":"界".repeat(140_000)});
        assert!(round(json!([row])).is_none());
    }

    #[test]
    fn mixed_reports_distinguish_missing_observer_and_confirmed_failure() {
        let mut rows = json!([
            {"id":"a","verdict":"pass","reason":"seen","claim":"works"},
            {"id":"b","verdict":"fail","basis":"unverified","reason":"missed"}
        ]);
        let cli = |rows: &Value| probe(&json!({"mode":"cli","rows":rows})).unwrap();
        assert_eq!(cli(&rows)["failed"], false);
        assert_eq!(cli(&json!([rows[1]]))["failed"], true);
        rows[1]["reason"] = json!("observer failed: timeout");
        assert_eq!(cli(&rows)["failed"], true);
        let notice = |rows: &Value| probe(&json!({"mode":"retry","rows":rows})).unwrap();
        assert_eq!(notice(&rows)["observer"], "observer failed: timeout");
        rows[0]["verdict"] = json!("fail");
        // Blocking feedback needs a claim on every reported failure.
        assert!(probe(&json!({"mode":"retry","rows":rows})).is_none());
        rows[1]["claim"] = json!("responds");
        assert_eq!(notice(&rows)["observer"], "");
        assert!(notice(&rows)["feedback"]
            .as_str()
            .unwrap()
            .contains("responds"));
        assert!(notice(&rows)["feedback"]
            .as_str()
            .unwrap()
            .contains("works"));
    }

    #[test]
    fn skipped_without_controls_still_validates_pointer_inputs() {
        let mut input = json!({"mode":"skipped","items":[{"id":"a"},{"id":"other"}],
            "failures":[{"id":"a","verdict":"fail","reason":"broken"}],
            "invisible_blockers":["unused"],"probed":false});
        let rows = probe(&input).unwrap();
        assert_eq!(rows["rows"][0]["basis"], "contradicted");
        assert_eq!(rows["rows"][1]["basis"], "unchecked");
        input["invisible_blockers"] = json!([1]);
        assert!(probe(&input).is_none());
        input["invisible_blockers"] = json!([]);
        input["probed"] = json!(0);
        assert!(probe(&input).is_none());
    }

    #[test]
    fn skipped_round_keeps_last_failure_and_settles_input() {
        let result = probe(&json!({"mode":"skipped","items":[{"id":"a"},{"id":"b"},{"id":"input-reaches-controls"}],
            "failures":[{"id":"a","verdict":"fail","reason":"first"},{"id":"a","verdict":"fail","reason":"last"}],
            "probed":true,"invisible_blockers":[]})).unwrap();
        assert_eq!(result["rows"][0]["reason"], "last");
        assert_eq!(result["rows"][1]["basis"], "unchecked");
        assert_eq!(result["rows"][2]["verdict"], "pass");
    }
}
