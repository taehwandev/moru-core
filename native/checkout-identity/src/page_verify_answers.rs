//! owner: offline checklist and judgement answer batches; allowed imports: JSON, collections, PythonText and page verdict helpers;
//! forbidden imports: prompts, browser, filesystem, providers and network;
//! callers/tests: derive_checklist, judge_loaded, judge_code, judge_any and test_page_verify_answer_batches;
//! verification: ordered coverage, duplicate IDs, grounded failures and Python fallback.

use crate::page_verify_offline;
use crate::python_text::PythonText;
use serde_json::{json, Value};
use std::borrow::Cow;
use std::collections::{HashMap, HashSet};

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let answer = payload.get("answer")?.as_str()?;
    let ids = payload.get("ids")?.as_array()?;
    // Python limits Unicode code points. Transport has its own byte budget.
    if (answer.len() > 65_536 && answer.chars().nth(65_536).is_some())
        || ids.is_empty()
        || ids.len() > 1024
    {
        return None;
    }
    // Large answer sets cannot fan out one long citation across repeated IDs.
    // Combined verdicts still need a separate screen reason per occurrence.
    let combined = matches!(
        payload.get("kind")?.as_str()?,
        "code-combined" | "code-repeated"
    );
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
    // As in parse_array, consume the first '[' through the last ']' even inside prose.
    let block = answer.get(answer.find('[')?..=answer.rfind(']')?)?;
    let raw: Vec<Value> = serde_json::from_str(block).ok()?;
    if raw.len() > 1024 || !ids.iter().all(Value::is_string) {
        return None;
    }
    match (payload.get("kind")?.as_str()?, payload.as_object()?.len()) {
        ("checklist", 3) => checklist(ids, raw),
        ("checklist-menu", 6) => checklist_menu(payload, ids, raw),
        ("code", 3) => adjudicate(ids, &raw, None),
        (kind @ ("code-combined" | "code-repeated"), 4) => combine_code(
            ids,
            &raw,
            payload.get("screens")?.as_array()?,
            kind == "code-repeated",
        ),
        ("screen", 6) => adjudicate(ids, &raw, Some(payload)),
        ("screen-error", 3) => adjudicate(ids, &raw, Some(payload)),
        _ => None,
    }
}

fn combine_code(ids: &[Value], raw: &[Value], screens: &[Value], repeated: bool) -> Option<Value> {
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
    let mut grounded = adjudicate(&unique, raw, None)?;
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

fn checklist(ids: &[Value], mut raw: Vec<Value>) -> Option<Value> {
    // Use the same bounded Python spelling as screen and code answers.
    for entry in &mut raw {
        if !entry.is_object() {
            continue;
        }
        for key in ["id", "claim", "phase"] {
            if entry
                .get(key)
                .is_some_and(|v| !v.is_string() && !v.is_null())
            {
                let value = answer_text(entry, key)?.into_owned();
                entry[key] = Value::String(value);
            }
        }
    }
    let cleaned = page_verify_offline::probe("page-verify-checklist-items", &json!({"items":raw}))?;
    let derived = cleaned.get("rows")?.as_array()?;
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

fn checklist_menu(payload: &Value, ids: &[Value], raw: Vec<Value>) -> Option<Value> {
    let request = payload.get("request")?.as_str()?;
    let claims = payload.get("claims")?.as_array()?;
    // The shared menu matcher checks the request limit for both entry points.
    if claims.len() != ids.len() || !claims.iter().all(Value::is_string) {
        return None;
    }
    let mut plan = checklist(ids, raw)?;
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

// Inside a container Python retains falsey values and quotes strings.
// Multi-key objects need the original insertion order, which may be lost.
fn nested_repr(value: &Value, depth: usize, out: &mut String) -> Option<()> {
    if depth > 8 {
        return None;
    }
    match value {
        Value::Null => out.push_str("None"),
        Value::Bool(flag) => out.push_str(if *flag { "True" } else { "False" }),
        Value::String(s) => out.push_str(&PythonText::repr(s)),
        Value::Number(n) if !n.is_f64() => out.push_str(&n.to_string()),
        Value::Array(items) if items.len() <= 128 => {
            out.push('[');
            for (index, item) in items.iter().enumerate() {
                if index != 0 {
                    out.push_str(", ");
                }
                nested_repr(item, depth + 1, out)?;
            }
            out.push(']');
        }
        Value::Object(fields) if fields.len() <= 1 => {
            out.push('{');
            if let Some((name, item)) = fields.iter().next() {
                out.push_str(&PythonText::repr(name));
                out.push_str(": ");
                nested_repr(item, depth + 1, out)?;
            }
            out.push('}');
        }
        _ => return None,
    }
    Some(())
}

// Top-level answer fields use str(value or "").
fn answer_text<'a>(answer: &'a Value, key: &str) -> Option<Cow<'a, str>> {
    let empty = Cow::Borrowed("");
    match answer.get(key) {
        None | Some(Value::Null | Value::Bool(false)) => Some(empty),
        Some(Value::String(value)) => Some(Cow::Borrowed(value)),
        Some(Value::Bool(true)) => Some(Cow::Borrowed("True")),
        Some(Value::Number(n)) if n.as_f64() == Some(0.0) => Some(empty),
        Some(Value::Number(n)) if !n.is_f64() => Some(Cow::Owned(n.to_string())),
        Some(Value::Array(values)) if values.is_empty() => Some(empty),
        Some(Value::Object(values)) if values.is_empty() => Some(empty),
        Some(value @ (Value::Array(_) | Value::Object(_))) => {
            let mut rendered = String::new();
            nested_repr(value, 0, &mut rendered)?;
            Some(Cow::Owned(rendered))
        }
        _ => None,
    }
}

fn adjudicate(ids: &[Value], raw: &[Value], screen: Option<&Value>) -> Option<Value> {
    let mut by_id = HashMap::new();
    for row in raw {
        // Requested IDs are strings. Other hashable scalars cannot match;
        // Python must still raise for unhashable list and dictionary keys.
        match row.get("id") {
            Some(Value::String(id)) => {
                by_id.insert(id.as_str(), row);
            }
            Some(Value::Array(_) | Value::Object(_)) => return None,
            _ => {}
        }
    }
    // A failed observation overrides every usable answer. Keep checking the
    // last answer for each ID so Python still raises on unhashable verdicts.
    let observer_failed = screen.is_some_and(|context| context["kind"] == "screen-error");
    let mut rows = Vec::with_capacity(ids.len());
    let mut citations = Vec::with_capacity(ids.len());
    for id in ids {
        let answer = by_id.get(id.as_str()?).copied().unwrap_or(&Value::Null);
        let verdict = match answer.get("verdict") {
            Some(Value::String(v)) if matches!(v.as_str(), "pass" | "fail") => v.as_str(),
            Some(Value::Array(_) | Value::Object(_)) => return None,
            _ => "unobserved",
        };
        if observer_failed {
            rows.push(json!({"id":id, "verdict":"unobserved"}));
            continue;
        }
        let mut reason = answer_text(answer, "reason")?;
        if screen.is_some() && reason.is_empty() {
            reason = Cow::Borrowed("the judge gave no answer for this item");
        }
        let limit = if screen.is_some() { 400 } else { 300 };
        let mut row = json!({"id":id, "verdict":verdict, "reason":clipped(&reason, limit)});
        let citation = if screen.is_some() && verdict != "fail" {
            Cow::Borrowed("")
        } else if screen.is_some() {
            answer_text(answer, "contradicting_step")?
        } else {
            let cited = answer_text(answer, "evidence")?;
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
            json!({"detail":true,"more":false}),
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
            answer_text(&nested, "evidence").unwrap(),
            "[{'source': ['화면.ts:٢', False, 0, None]}, True, {}, []]"
        );
        let deep = (0..9).fold(json!(1), |v, _| json!([v]));
        for invalid in [deep, json!(["a", 1.5]), json!(vec![""; 129])] {
            assert!(answer_text(&json!({"evidence":invalid}), "evidence").is_none());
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
