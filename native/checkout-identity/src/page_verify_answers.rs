//! owner: offline checklist and judgement answer batches; allowed imports: JSON, collections, PythonText and page verdict helpers;
//! forbidden imports: prompts, browser, filesystem, providers and network;
//! callers/tests: derive_checklist, judge_loaded, judge_code, judge_any and test_page_verify_answer_batches;
//! verification: ordered coverage, duplicate IDs, grounded failures and Python fallback.

use crate::page_verify_offline::{self, AnswerSource::Original};
use serde_json::{json, Value};
use std::borrow::Cow;
use std::collections::HashSet;

#[path = "page_verify_answers/stream.rs"]
mod stream;
use stream::AnswerArray;

fn answer_body(payload: &Value) -> Option<&str> {
    let answer = payload.get("answer")?;
    let Some(table) = answer.get("claim_table") else {
        return AnswerArray::answer_text(payload);
    };
    let text = answer.get("definitions")?.as_str()?;
    let table = table.as_array()?;
    if payload["kind"] != "checklist-indexed"
        || answer.as_object()?.len() != 2
        || text.len() > 1024 * 1024
        || table.is_empty()
        || table.len() >= payload.get("order")?.as_array()?.len()
        || !table.iter().all(Value::is_string)
    {
        return None;
    }
    Some(text)
}

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let ids = payload.get("ids")?.as_array()?;
    if ids.is_empty() || ids.len() > 4096 {
        return None;
    }
    // Large answer sets cannot fan out one long citation across repeated IDs.
    // Combined verdicts still need a separate screen reason per occurrence.
    let combined = matches!(
        payload.get("kind")?.as_str()?,
        "code-combined" | "code-repeated"
    );
    let requested = if combined {
        ids.len()
            + payload
                .get("unmatched")
                .and_then(Value::as_array)
                .map_or(0, Vec::len)
    } else {
        ids.len()
    };
    let expanded = requested > 1024;
    if requested > 4096 || (expanded && payload.get("max_output_bytes")?.as_u64()? != 400_000) {
        return None;
    }
    if ids.len() > 128 && !combined {
        let mut seen = HashSet::new();
        if !matches!(
            payload.get("kind")?.as_str()?,
            "screen" | "screen-error" | "code"
        ) || !ids
            .iter()
            .all(|id| id.as_str().is_some_and(|key| seen.insert(key)))
            || payload
                .get("observer_error")
                .is_some_and(|v| !v.is_null() && v != "")
        {
            return None;
        }
    }
    if !ids.iter().all(Value::is_string) {
        return None;
    }
    let sparse = match payload.get("sparse") {
        None => false,
        Some(Value::Bool(true))
            if expanded
                && matches!(
                    payload["kind"].as_str()?,
                    "screen" | "screen-error" | "code"
                ) =>
        {
            true
        }
        _ => return None,
    };
    let fields = payload.as_object()?.len() - usize::from(expanded) - usize::from(sparse);
    if sparse && payload["answer"].get("decisions").is_some() {
        let (screen, field) = match (payload["kind"].as_str()?, fields) {
            ("code", 3) => (None, "evidence"),
            ("screen", 6) | ("screen-error", 3) => (Some(payload), "contradicting_step"),
            _ => return None,
        };
        let groups = AnswerArray::indexed_answers(&payload["answer"], ids, field)?;
        let result = grouped_decisions(ids, groups, screen)?;
        return (serde_json::to_vec(&result).ok()?.len() <= 400_000).then_some(result);
    }
    let answer = answer_body(payload)?;
    // As in parse_array, consume the first '[' through the last ']' even inside prose.
    let block = answer.get(answer.find('[')?..=answer.rfind(']')?)?;
    let result = match (payload.get("kind")?.as_str()?, fields) {
        ("checklist", 3) => checklist(ids, block, None, None),
        ("checklist-menu", 6) => checklist_menu(payload, ids, block, None),
        ("checklist-indexed", 7) if block == answer => {
            let order = payload.get("order")?.as_array()?;
            let mut plan = checklist_menu(payload, ids, block, Some(order))?;
            if payload["answer"].is_object() {
                plan["processed"] = json!(order.len());
            }
            if let Some(table) = payload["answer"].get("claim_table") {
                plan["claim_count"] = json!(table.as_array()?.len());
            }
            Some(plan)
        }
        ("code", 3) => adjudicate(ids, block, None, sparse),
        (kind @ ("code-combined" | "code-repeated"), count @ (4 | 5)) => combine_code(
            ids,
            block,
            payload.get("screens")?,
            kind == "code-repeated",
            if count == 5 {
                let rest = payload.get("unmatched")?.as_array()?;
                if rest.is_empty() {
                    return None;
                }
                rest.as_slice()
            } else {
                &[]
            },
        ),
        ("screen", 6) | ("screen-error", 3) => adjudicate(ids, block, Some(payload), sparse),
        _ => None,
    }?;
    // The bound also covers the gap records in a sparse answer.
    // combine_code already bounds the merged rows, including repeated citations.
    if expanded && !combined && serde_json::to_vec(&result).ok()?.len() > 400_000 {
        return None;
    }
    Some(result)
}

fn combine_code<'a>(
    ids: &'a [Value],
    block: &str,
    input: &Value,
    repeated: bool,
    unmatched: &'a [Value],
) -> Option<Value> {
    let planned = input.is_object();
    let screens = if planned {
        if input.as_object()?.len() != 1 || ids.len() + unmatched.len() <= 128 {
            return None;
        }
        input.get("lengths")?.as_array()?
    } else {
        input.as_array()?
    };
    if ids.len() != screens.len() {
        return None;
    }
    let mut results = Vec::with_capacity(ids.len());
    let mut seen = HashSet::new();
    let mut unique = Vec::new();
    for (id, screen) in ids.iter().zip(screens) {
        if seen.insert(id.as_str()?) {
            unique.push(id.clone());
        }
        let [verdict, reason] = screen.as_array()?.as_slice() else {
            return None;
        };
        if planned {
            if reason.as_u64()? > 591 {
                return None;
            }
            continue;
        }
        let reason = reason.as_str()?;
        if reason.chars().nth(4096).is_some() {
            return None;
        }
        // Bound the intermediate JSON for legacy callers as well as compact callers.
        let limit = 600 - "screens: ".len();
        let reason = reason
            .char_indices()
            .nth(limit)
            .map_or(reason, |(i, _)| &reason[..i]);
        results.push(json!({"id": id, "verdict": verdict, "reason": reason}));
    }
    // Ground the final reply once per ID, retaining every screen and its own reason.
    if repeated != (unique.len() != ids.len()) {
        return None;
    }
    // Check every requested answer, including IDs without a visual result.
    // Only actual screen rows contribute to the merged report.
    for id in unmatched {
        if !seen.insert(id.as_str()?) {
            return None;
        }
        unique.push(id.clone());
    }
    if planned {
        return plan_code(ids, &unique, screens, block);
    }
    let mut grounded = adjudicate(&unique, block, None, false)?;
    let mut code = serde_json::Map::new();
    for row in grounded.get_mut("rows")?.as_array_mut()? {
        let key = row.get("id")?.as_str()?.to_owned();
        if code.insert(key, row.take()).is_some() {
            return None;
        }
    }
    let merged = page_verify_offline::probe(
        "page-verify-combine-verdicts",
        &json!({"results": results, "code": code}),
    )?;
    // A single citation can be repeated across otherwise distinct screens.
    if ids.len() > 128 && serde_json::to_vec(&merged).ok()?.len() > 400_000 {
        return None;
    }
    Some(merged)
}

fn plan_code(ids: &[Value], unique: &[Value], screens: &[Value], block: &str) -> Option<Value> {
    let grounded = shared_decisions(unique, block, None, "evidence")?;
    let votes = grounded.get("rows")?.as_array()?;
    let mut facts = std::collections::HashMap::new();
    for vote in votes {
        let verdict = vote.get("verdict")?.as_str()?;
        let reason = vote.get("reason")?.as_str()?.chars().count();
        let evidence = vote.get("evidence")?.as_str()?.chars().count();
        for position in vote.get("indices")?.as_array()? {
            let index = usize::try_from(position.as_u64()?).ok()?;
            facts.insert(unique.get(index)?.as_str()?, (verdict, reason, evidence));
        }
    }
    // Every screen uses its own visual width, even when its ID is repeated.
    // Ground unmatched code answers above but never emit a visual row for one.
    let mut shapes = Vec::with_capacity(ids.len());
    for (id, screen) in ids.iter().zip(screens) {
        let (code, reason, evidence) = facts.get(id.as_str()?)?;
        shapes.push(json!([screen[0], code, screen[1], reason, evidence]));
    }
    let plan =
        page_verify_offline::probe("page-verify-combine-verdicts", &json!({"shapes":shapes}))?;
    let reply = json!({"rows":[{"votes":votes,"plan":plan.get("rows")?}]});
    (serde_json::to_vec(&reply).ok()?.len() <= 400_000).then_some(reply)
}

fn indexed_items(
    block: &str,
    order: &[Value],
    table: Option<&[Value]>,
) -> Option<Vec<serde_json::Map<String, Value>>> {
    if !(1..=4096).contains(&order.len()) {
        return None;
    }
    // Dictionary order is part of claim spelling and evidence iteration.
    // Validate every definition, including those first used past item ten.
    let mut slots = Vec::new();
    let input = AnswerArray(block);
    let mut budget = if table.is_some() {
        Some(65_536usize)
    } else {
        input.retained_budget()
    };
    let mut expanded = (1024 * 1024usize).checked_sub(block.len())?;
    let (mut next_claim, mut uses) = (0usize, 0usize);
    let mut kept = 0;
    input.visit(|mut row| {
        if slots.len() >= order.len() {
            return None;
        }
        // Restore just this definition, including those beyond the display
        // limit. A bad evidence list in the tail must still decline the plan.
        if let Some(table) = table {
            if !row.is_null() && !row.is_object() {
                return None;
            }
            if let Some(slot) = row.get_mut("claim") {
                let index = usize::try_from(slot.as_u64()?).ok()?;
                if index > next_claim {
                    return None;
                }
                next_claim += usize::from(index == next_claim);
                uses += 1;
                let claim = table.get(index)?;
                expanded = expanded
                    .checked_add(index.to_string().len())?
                    .checked_sub(serde_json::to_vec(claim).ok()?.len())?;
                *slot = claim.clone();
            }
        }
        let mut item = page_verify_offline::DerivedItems::new(Original);
        item.push(&row)?;
        // First uses must be in slot order (checked below), so the eleventh
        // valid definition cannot precede any of the first ten displayed rows.
        let slot = item.into_rows().pop().filter(|_| kept < 10);
        if let Some(row) = &slot {
            kept += 1;
            if let Some(remaining) = &mut budget {
                *remaining = remaining.checked_sub(serde_json::to_vec(row).ok()?.len())?;
            }
        }
        slots.push(slot);
        Some(())
    })?;
    if table.is_some_and(|claims| next_claim != claims.len() || uses <= next_claim) {
        return None;
    }
    let mut derived = Vec::new();
    let mut next = 0;
    let mut remaining = 400_000usize;
    for index in order {
        let index = usize::try_from(index.as_u64()?).ok()?;
        if index > next {
            return None;
        }
        next += usize::from(index == next);
        if let Some(row) = slots.get(index)? {
            if derived.len() < 10 {
                // A small template can carry a long phase or evidence list.
                remaining = remaining.checked_sub(serde_json::to_vec(row).ok()?.len())?;
                derived.push(row.clone());
            }
        }
    }
    (next == slots.len()).then_some(derived)
}

fn checklist(
    ids: &[Value],
    block: &str,
    order: Option<&[Value]>,
    table: Option<&[Value]>,
) -> Option<Value> {
    let derived = if let Some(order) = order {
        indexed_items(block, order, table)?
    } else {
        let mut items = page_verify_offline::DerivedItems::new(Original);
        AnswerArray(block).visit(|row| items.push(&row))?;
        items.into_rows()
    };
    let seen: HashSet<_> = derived
        .iter()
        .filter_map(|row| row["id"].as_str())
        .collect();
    let generic: Vec<_> = ids
        .iter()
        .enumerate()
        .filter_map(|(i, id)| (!seen.contains(id.as_str()?)).then_some(i))
        .collect();
    Some(json!({"generic": generic, "derived": derived}))
}

fn checklist_menu(
    payload: &Value,
    ids: &[Value],
    block: &str,
    order: Option<&[Value]>,
) -> Option<Value> {
    let request = payload.get("request")?.as_str()?;
    let claims = payload.get("claims")?.as_array()?;
    // The shared menu matcher checks the request limit for both entry points.
    if claims.len() != ids.len() || !claims.iter().all(Value::is_string) {
        return None;
    }
    let table = payload["answer"]
        .get("claim_table")
        .and_then(Value::as_array)
        .map(Vec::as_slice);
    let mut plan = checklist(ids, block, order, table)?;
    // Only the retained generic claims count towards coverage. A derived
    // replacement can discard the sole mention of a pointer or pitch.
    let mut parts = Vec::new();
    for index in plan["generic"].as_array()? {
        let i = usize::try_from(index.as_u64()?).ok()?;
        parts.extend([ids.get(i)?.as_str()?, claims.get(i)?.as_str()?]);
    }
    for row in plan["derived"].as_array()? {
        parts.extend([row["id"].as_str()?, row["claim"].as_str()?]);
    }
    let observed = parts.join(" ").to_lowercase();
    let coverage = page_verify_offline::probe(
        "page-verify-menu-coverage",
        &json!({"request":request, "observed":observed, "rules":payload.get("rules")?}),
    )?;
    plan["flags"] = coverage.get("flags")?.clone();
    Some(plan)
}

fn text<'a>(row: &'a Value, key: &str) -> Option<&'a str> {
    match row.get(key) {
        None | Some(Value::Null) => Some(""),
        Some(value) => value.as_str(),
    }
}

fn clipped(text: &str, limit: usize) -> String {
    text.chars().take(limit).collect()
}

fn adjudicate(ids: &[Value], block: &str, screen: Option<&Value>, sparse: bool) -> Option<Value> {
    let field = if screen.is_some() {
        "contradicting_step"
    } else {
        "evidence"
    };
    if let Some(by_id) = AnswerArray(block).last_answers(ids, field) {
        let entries = ids
            .iter()
            .map(|id| {
                let (answer, _) = by_id.get(id.as_str()?)?;
                Some((id, answer))
            })
            .collect::<Option<Vec<_>>>()?;
        let gaps = sparse && !screen.is_some_and(|context| context["kind"] == "screen-error");
        return decision_rows(entries, screen, gaps);
    }
    if !sparse {
        return None;
    }
    // Large repeated decisions can exceed the retained budget long before
    // the transport limit. Ground the original citation once per live group.
    shared_decisions(ids, block, screen, field)
}

fn shared_decisions(
    ids: &[Value],
    block: &str,
    screen: Option<&Value>,
    field: &str,
) -> Option<Value> {
    let groups = AnswerArray(block).shared_answers(ids, field)?;
    grouped_decisions(ids, groups, screen)
}

fn grouped_decisions(
    ids: &[Value],
    groups: Vec<(Value, Vec<usize>)>,
    screen: Option<&Value>,
) -> Option<Value> {
    let entries = groups
        .iter()
        .map(|(answer, positions)| Some((ids.get(*positions.first()?)?, answer)))
        .collect::<Option<Vec<_>>>()?;
    let mut reply = decision_rows(entries, screen, false)?;
    let rows = reply.get_mut("rows")?.as_array_mut()?;
    if rows.len() != groups.len() {
        return None;
    }
    for (row, (_, positions)) in rows.iter_mut().zip(groups) {
        row["indices"] = json!(positions);
    }
    Some(reply)
}

fn decision_rows(
    entries: Vec<(&Value, &Value)>,
    screen: Option<&Value>,
    sparse: bool,
) -> Option<Value> {
    // A failed observation overrides every usable answer. Keep checking the
    // last answer for each ID so Python still raises on unhashable verdicts.
    let observer_failed = screen.is_some_and(|context| context["kind"] == "screen-error");
    let mut rows = Vec::with_capacity(entries.len());
    let mut citations = Vec::with_capacity(entries.len());
    // Only a never-assigned slot can be missing. An explicit empty answer
    // still needs its own verdict and must pass all scalar validation.
    let mut missing = 0;
    for (id, answer) in entries {
        if sparse && answer.is_null() {
            missing += 1;
            continue;
        }
        if missing > 0 {
            rows.push(json!({"gap": missing}));
            citations.push(Cow::Borrowed(""));
            missing = 0;
        }
        let verdict = match answer.get("verdict") {
            Some(Value::String(v)) if matches!(v.as_str(), "pass" | "fail") => v.as_str(),
            Some(Value::Array(_) | Value::Object(_)) => return None,
            _ => "unobserved",
        };
        if observer_failed {
            rows.push(json!({"id":id, "verdict":"unobserved"}));
            continue;
        }
        let mut reason = Original.text(answer, "reason")?;
        if screen.is_some() && reason.is_empty() {
            reason = Cow::Borrowed("the judge gave no answer for this item");
        }
        let limit = if screen.is_some() { 400 } else { 300 };
        let mut row = json!({"id":id, "verdict":verdict, "reason":clipped(&reason, limit)});
        let citation = if screen.is_some() && verdict != "fail" {
            Cow::Borrowed("")
        } else if screen.is_some() {
            Original.text(answer, "contradicting_step")?
        } else {
            let cited = Original.text(answer, "evidence")?;
            row["evidence"] = json!(clipped(&cited, 300));
            cited
        };
        // Test the original evidence before truncating the displayed quote.
        citations.push(if verdict == "fail" {
            citation
        } else {
            Cow::Borrowed("")
        });
        rows.push(row);
    }
    if missing > 0 {
        rows.push(json!({"gap": missing}));
        citations.push(Cow::Borrowed(""));
    }
    if observer_failed {
        return Some(json!({"rows": rows}));
    }
    ground(rows, citations, screen)
}

fn ground(
    mut rows: Vec<Value>,
    citations: Vec<Cow<'_, str>>,
    screen: Option<&Value>,
) -> Option<Value> {
    let (error, result) = if let Some(context) = screen {
        let error = text(context, "observer_error")?;
        if !context.as_object()?.contains_key("observer_error") || error.len() > 4096 {
            return None;
        }
        let flags = page_verify_offline::probe(
            "page-verify-citation-flags",
            &json!({
                "citations":citations, "labels": context.get("labels")?,
                "has_timeline": context.get("has_timeline")?,
            }),
        )?;
        (error, flags)
    } else {
        (
            "",
            page_verify_offline::probe(
                "page-verify-code-citation-flags",
                &json!({"citations":citations}),
            )?,
        )
    };
    let flags = result.get("flags")?.as_array()?;
    if flags.len() != rows.len() {
        return None;
    }
    for (row, flag) in rows.iter_mut().zip(flags) {
        if row.get("gap").is_some() {
            continue;
        }
        if !error.is_empty() {
            row["verdict"] = json!("unobserved");
            row["reason"] = json!(format!("observer failed: {error}"));
        } else if row["verdict"] == "fail" && !flag.as_bool()? {
            row["verdict"] = json!("unobserved");
            if screen.is_some() {
                let reason = row["reason"].as_str()?;
                let message =
                    format!("downgraded: a fail needs a contradicting step; judge said: {reason}");
                row["reason"] = json!(clipped(&message, 400));
            }
        }
    }
    Some(json!({"rows":rows}))
}

#[cfg(test)]
#[path = "page_verify_checklist_tests.rs"]
mod checklist_tests;

#[cfg(test)]
#[path = "page_verify_code_merge_tests.rs"]
mod code_merge_tests;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn repeated_decisions_preserve_last_answer_grounding_and_malformed_tails() {
        let ids = (0..4095).map(|i| format!("rule-{i}")).collect::<Vec<_>>();
        let mut answers = ids[..4094]
            .iter()
            .map(|id| {
                json!({"id":id,"verdict":"fail",
            "evidence":"a.js:2","contradicting_step":"unknown","reason":"same failure ".repeat(6)})
            })
            .collect::<Vec<_>>();
        answers.push(json!({"id":ids[1],"verdict":"pass"}));
        let text = serde_json::to_string(&answers).unwrap();
        for kind in ["code", "screen", "screen-error"] {
            let mut payload =
                json!({"kind":kind,"answer":{"stream":text},"ids":ids,"max_output_bytes":400000});
            if kind == "screen" {
                payload["labels"] = json!([]);
                payload["has_timeline"] = json!(false);
                payload["observer_error"] = Value::Null;
            }
            assert!(probe(&payload).is_none());
            payload["sparse"] = json!(true);
            let result = probe(&payload).unwrap();
            let rows = result["rows"].as_array().unwrap();
            assert_eq!(rows.len(), 3);
            assert_eq!(rows[0]["indices"].as_array().unwrap().len(), 4093);
            assert_eq!(rows[1]["indices"], json!([1]));
            assert_eq!(rows[2]["indices"], json!([4094]));
            assert_eq!(
                rows[0]["verdict"],
                if kind == "code" { "fail" } else { "unobserved" }
            );
            assert_eq!(
                rows[1]["verdict"],
                if kind == "screen-error" {
                    "unobserved"
                } else {
                    "pass"
                }
            );
            for bad in [
                json!({"id":[]}),
                json!({"id":ids[0],"verdict":{}}),
                json!({"id":ids[1],"reason":"x".repeat(65536)}),
            ] {
                let mut broken = answers.clone();
                broken.push(bad);
                payload["answer"]["stream"] = json!(serde_json::to_string(&broken).unwrap());
                assert!(probe(&payload).is_none());
            }
        }
    }

    #[test]
    fn sparse_gaps_follow_the_last_answer_and_keep_coverage_bounded() {
        let ids = (0..4096)
            .map(|i| format!("candidate-requirement-{i}-화면-verification"))
            .collect::<Vec<_>>();
        let answer = json!([{"id":ids[1], "verdict":[]}, {"id":ids[1],"verdict":"fail",
            "evidence": "x".repeat(300) + " 화면.ts:٢", "contradicting_step":"invented"}]);
        for kind in ["code", "screen"] {
            let mut payload = json!({"kind":kind,"ids":ids,"answer":answer.to_string(),"max_output_bytes":400_000});
            if kind == "screen" {
                payload["observer_error"] = Value::Null;
                payload["has_timeline"] = json!(false);
                payload["labels"] = json!([]);
            }
            assert!(probe(&payload).is_none());
            payload["sparse"] = json!(true);
            let packed = probe(&payload).unwrap();
            let rows = packed["rows"].as_array().unwrap();
            assert_eq!(rows.len(), 3);
            assert_eq!(rows[0], json!({"gap":1}));
            assert_eq!(rows[1]["id"], ids[1]);
            assert_eq!(
                rows[1]["verdict"],
                if kind == "code" { "fail" } else { "unobserved" }
            );
            assert_eq!(rows[2], json!({"gap":4094}));
            payload["answer"] = json!(json!([{"id":ids[1],"verdict":[]}]).to_string());
            assert!(probe(&payload).is_none());
            payload["answer"] = json!("[]");
            assert_eq!(probe(&payload).unwrap()["rows"], json!([{"gap":4096}]));
            payload["sparse"] = json!(1);
            assert!(probe(&payload).is_none());
        }
    }

    #[test]
    fn sparse_answers_cover_distinct_ids_with_bounded_output() {
        let ids = (0..4096).map(|i| i.to_string()).collect::<Vec<_>>();
        let mut payload = json!({"kind":"code","ids":ids,"max_output_bytes":400000,
            "answer":r#"[{"id":"4095","verdict":"fail","evidence":"a.rs:1"}]"#});
        let result = probe(&payload).unwrap();
        assert_eq!(result["rows"][0]["verdict"], "unobserved");
        assert_eq!(result["rows"][4095]["verdict"], "fail");
        payload["ids"][0] = json!("1");
        assert!(probe(&payload).is_none());
        payload["ids"][0] = json!("x".repeat(400_000));
        assert!(probe(&payload).is_none());
        payload["ids"][0] = json!("0");
        payload["ids"].as_array_mut().unwrap().push(json!("4096"));
        assert!(probe(&payload).is_none());
    }

    #[test]
    fn answer_budget_counts_unicode_prose_around_the_array() {
        let mut input = json!({"kind":"checklist","ids":["loads-clean"],"answer":""});
        for symbol in ["한", "🚀", "a"] {
            let prefix = symbol.repeat(65_534);
            input["answer"] = json!(format!("{prefix}[]"));
            assert_eq!(probe(&input).unwrap()["generic"], json!([0]));
            input["answer"] = json!(format!("{prefix}[]!"));
            assert!(probe(&input).is_none());
        }
    }

    #[test]
    fn checklist_merges_after_normalization_and_declines_invalid_arrays() {
        let mut input = json!({"kind":"checklist","ids":["loads-clean","other"],
            "answer":"text [{\"id\":\"Loads Clean\",\"claim\":\"Chosen\"}]!"});
        let plan = probe(&input).unwrap();
        assert_eq!(plan["generic"], json!([1]));
        assert_eq!(plan["derived"][0]["id"], "loads-clean");
        input["answer"] = json!("[] []");
        assert!(probe(&input).is_none());
    }

    #[test]
    fn failed_observation_still_validates_last_answer_without_citations() {
        let mut input = json!({"kind":"screen-error","ids":["a","b"],
            "answer":r#"[{"id":"a","verdict":[]},{"id":"a","verdict":"pass"}]"#});
        assert_eq!(
            probe(&input).unwrap()["rows"],
            json!([
                {"id":"a","verdict":"unobserved"},{"id":"b","verdict":"unobserved"}
            ])
        );
        for invalid in [r#"[{"id":"a","verdict":[]}]"#, r#"[{"id":{}}]"#, "bad"] {
            input["answer"] = json!(invalid);
            assert!(probe(&input).is_none());
        }
    }

    #[test]
    fn screen_uses_last_answer_and_downgrades_invented_steps() {
        let answers = json!([{"id":"a","verdict":"pass"},
            {"id":"a","verdict":"fail","contradicting_step":"unknown","reason":"no"},
            {"id":"b","verdict":"fail","contradicting_step":"timeline@3s"}]);
        let mut input = json!({"kind":"screen","ids":["a","b","missing"],"answer":answers.to_string(),
                               "has_timeline":true,"labels":[],"observer_error":null});
        let rows = probe(&input).unwrap();
        assert_eq!(rows["rows"][0]["verdict"], "unobserved");
        assert!(rows["rows"][0]["reason"]
            .as_str()
            .unwrap()
            .starts_with("downgraded"));
        assert_eq!(rows["rows"][1]["verdict"], "fail");
        assert_eq!(rows["rows"][2]["verdict"], "unobserved");
        input["observer_error"] = json!("broken");
        assert_eq!(
            probe(&input).unwrap()["rows"][1]["reason"],
            "observer failed: broken"
        );
    }

    #[test]
    fn scalar_answer_fields_match_python_without_coercing_verdict_labels() {
        let answer = json!([{"id":"a","verdict":"fail","reason":true,"contradicting_step":42},
                            {"id":"b","verdict":"pass","reason":false,"evidence":-3}]);
        let mut input = json!({"kind":"screen","ids":["a","b"],"answer":answer.to_string(),
                               "labels":["42"],"has_timeline":false,"observer_error":null});
        let result = probe(&input).unwrap();
        assert_eq!(
            result["rows"][0],
            json!({"id":"a","verdict":"fail","reason":"True"})
        );
        assert_eq!(
            result["rows"][1]["reason"],
            "the judge gave no answer for this item"
        );
        let code = json!({"kind":"code","ids":["b"],"answer":answer.to_string()});
        assert_eq!(probe(&code).unwrap()["rows"][0]["evidence"], "-3");
        for reason in [
            json!(1.25),
            json!([1.25]),
            json!({"detail":true,"more":1.25}),
        ] {
            input["answer"] = json!(json!([{"id":"a","reason":reason}]).to_string());
            assert!(probe(&input).is_none());
        }
    }

    #[test]
    fn scalar_labels_do_not_alias_strings_or_suppress_python_errors() {
        let answer = json!([{"id":"1","verdict":"pass","contradicting_step":[42]},
                            {"id":1,"verdict":"fail"},{"id":true,"verdict":"fail"},
                            {"id":"a","verdict":true},{"id":"b","verdict":1}]);
        let mut input = json!({"kind":"screen","ids":["1","a","b"],"answer":answer.to_string(),
                               "labels":[],"has_timeline":false,"observer_error":null});
        let rows = probe(&input).unwrap();
        assert_eq!(rows["rows"][0]["verdict"], "pass");
        assert_eq!(rows["rows"][1]["verdict"], "unobserved");
        assert_eq!(rows["rows"][2]["verdict"], "unobserved");
        for bad in [json!([{"id":[]}]), json!([{"id":"a","verdict":{}}])] {
            input["answer"] = json!(bad.to_string());
            assert!(probe(&input).is_none());
        }
    }

    #[test]
    fn large_unique_answer_sets_ground_only_the_last_reply() {
        let ids: Vec<_> = (0..1024).map(|i| i.to_string()).collect();
        let answer = json!([{"id":"0","verdict":"pass"},
            {"id":"0","verdict":"fail","evidence":"file.js:4"},
            {"id":"1023","verdict":"fail","evidence":"none"}]);
        let mut request = json!({"kind":"code","ids":ids,"answer":answer.to_string()});
        let result = probe(&request).unwrap();
        assert_eq!(result["rows"][0]["verdict"], "fail");
        assert_eq!(result["rows"][1023]["verdict"], "unobserved");
        request["ids"][1] = json!("0");
        assert!(probe(&request).is_none());
        request["ids"][1] = json!("1");
        request["ids"].as_array_mut().unwrap().push(json!("1024"));
        assert!(probe(&request).is_none());
    }

    #[test]
    fn list_citations_use_python_quoting_before_grounding_and_clipping() {
        let answers = json!([{"id":"a","verdict":"fail","reason":["can't","한\n글"],
            "evidence":["x".repeat(320),"화면.ts:٢"]}]);
        let request = json!({"kind":"code","ids":["a"],"answer":answers.to_string()});
        let rows = probe(&request).unwrap();
        assert_eq!(rows["rows"][0]["verdict"], "fail");
        assert_eq!(rows["rows"][0]["reason"], r#"["can't", '한\n글']"#);
        assert_eq!(
            rows["rows"][0]["evidence"],
            format!("['{}", "x".repeat(298))
        );
        let nested = json!({"evidence":[{"source":["화면.ts:٢",false,0,null]},true,{},[]]});
        assert_eq!(
            Original.text(&nested, "evidence").unwrap(),
            "[{'source': ['화면.ts:٢', False, 0, None]}, True, {}, []]"
        );
        let deep = (0..9).fold(json!(1), |v, _| json!([v]));
        for invalid in [deep, json!(["a", 1.5]), json!(vec![""; 129])] {
            assert!(Original
                .text(&json!({"evidence":invalid}), "evidence")
                .is_none());
        }
    }

    #[test]
    fn code_checks_entire_citation_and_unicode_syntax() {
        let request = |quoted: &str| {
            let replies = json!([{"id":"a","verdict":"fail","evidence":quoted}]);
            probe(&json!({"kind":"code","ids":["a"],"answer":replies.to_string()}))
        };
        let result = request(&format!("{} app.js:3", "x".repeat(300))).unwrap();
        assert_eq!(result["rows"][0]["verdict"], "fail");
        assert_eq!(result["rows"][0]["evidence"], "x".repeat(300));
        assert_eq!(request("화면.ts:٢").unwrap()["rows"][0]["verdict"], "fail");
        assert_eq!(
            request("화면.ts:²").unwrap()["rows"][0]["verdict"],
            "unobserved"
        );
    }
}
