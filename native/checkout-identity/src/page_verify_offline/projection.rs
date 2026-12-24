//! owner: offline evidence projections; allowed imports: serde, serde_json and std formatting;
//! forbidden imports: I/O, browser, network, and admission policy;
//! callers/tests: page_verify completion probe and offline projection fixtures;
//! verification: bounded DTOs and exact Python-compatible report text.

use serde::Deserialize;
use serde_json::{json, Value};
use std::fmt::Write;

const MAX_ROWS: usize = 1024;
const MAX_INPUT: usize = 400_000;
const SOURCE_LIMIT: usize = 150_000;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Step {
    label: String,
    seconds: Value,
    text: Value,
    overflow: Option<Value>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ResultRow {
    id: String,
    verdict: String,
    reason: Value,
}

pub(super) fn render(operation: &str, payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    let prefix = operation == "page-verify-source-packet"
        && payload.get("prefix") == Some(&Value::Bool(true));
    let prior = match payload.get("prior") {
        Some(value) if prefix => usize::try_from(value.as_u64()?).ok()?,
        Some(_) => return None,
        None => 0,
    };
    if payload.as_object()?.len() != 1 + usize::from(prefix) + usize::from(prior > 0)
        || rows.len()
            > if matches!(
                operation,
                "page-verify-result-table" | "page-verify-step-text" | "page-verify-evidence-view"
            ) {
                4096
            } else {
                MAX_ROWS
            }
        || serde_json::to_vec(rows).ok()?.len() > MAX_INPUT
    {
        return None;
    }
    if prefix && rows.first().is_some_and(Value::is_array) {
        return source_line_plan(rows, prior);
    }
    let text = match operation {
        "page-verify-source-packet" => return source_packet(rows, prefix, prior),
        "page-verify-evidence-view" => return Some(json!({"frames": step_frames(rows)?})),
        "page-verify-step-text" if rows.first().is_some_and(Value::is_array) => {
            return Some(json!({"frames": step_frames(rows)?}));
        }
        "page-verify-step-text" => {
            if rows.iter().any(Value::is_array) {
                return None;
            }
            step_text(serde_json::from_value(payload["rows"].clone()).ok()?)?
        }
        "page-verify-result-table" => {
            result_table(serde_json::from_value(payload["rows"].clone()).ok()?)?
        }
        _ => return None,
    };
    Some(json!({"text": text}))
}

// A file can fit the character budget even when UTF-8 or ASCII escaping
// exceeds the transport. Share line numbers and cumulative charges across
// those files, stopping at the first prefix that proves a file cannot fit.
fn source_line_plan(rows: &[Value], prior: usize) -> Option<Value> {
    let mut remaining = SOURCE_LIMIT.checked_sub(prior)?;
    let mut retained = MAX_INPUT;
    let mut numbers = Vec::new();
    let mut costs = vec![0usize];
    let mut included = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        // A single length proves this complete body cannot fit even in an
        // empty packet. Charge the retained input, never the numbered output.
        if let [length] = row.as_array()?.as_slice() {
            let length = usize::try_from(length.as_u64()?).ok()?;
            if length <= SOURCE_LIMIT {
                return None;
            }
            retained = retained.checked_sub(length)?;
            continue;
        }
        let [lines, content] = row.as_array()?.as_slice() else {
            return None;
        };
        let lines = usize::try_from(lines.as_u64()?).ok()?;
        let content = usize::try_from(content.as_u64()?).ok()?;
        if lines == 0 && content != 0 {
            return None;
        }
        retained = retained.checked_sub(content.checked_add(lines.saturating_sub(1))?)?;
        if content > remaining {
            continue;
        }
        while numbers.len() < lines {
            let n = numbers.len() + 1;
            let prefix = format!("{n}: ");
            let cost = costs[n - 1] + prefix.len() + usize::from(n > 1);
            numbers.push(prefix);
            costs.push(cost);
            if cost > remaining - content {
                break;
            }
        }
        if let Some(&cost) = costs.get(lines) {
            if let Some(left) = remaining.checked_sub(cost + content) {
                remaining = left;
                included.push(index);
            }
        }
    }
    Some(json!({"numbers":numbers, "included":included, "used":SOURCE_LIMIT-prior-remaining}))
}

fn source_packet(rows: &[Value], prefix: bool, prior: usize) -> Option<Value> {
    let mut included = Vec::new();
    let mut packet = String::new();
    let mut remaining = SOURCE_LIMIT.checked_sub(prior)?;
    for (index, row) in rows.iter().enumerate() {
        if row.as_object()?.len() != 2 {
            return None;
        }
        let name = row.get("name")?.as_str()?;
        let body = if let Some(raw) = row.get("text") {
            let text = raw.as_str()?;
            // Python splitlines treats CRLF as one break and omits a final empty line.
            let normalized = text.contains("\r\n").then(|| text.replace("\r\n", "\n"));
            let text = normalized.as_deref().unwrap_or(text);
            let lines = text.split_terminator([
                '\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}',
                '\u{2029}',
            ]);
            numbered(lines, &mut remaining)
        } else {
            let lines = row
                .get("lines")?
                .as_array()?
                .iter()
                .map(Value::as_str)
                .collect::<Option<Vec<_>>>()?;
            numbered(lines.into_iter(), &mut remaining)
        };
        if let Some(body) = body {
            if prefix {
                included.push(index);
            }
            if !packet.is_empty() {
                packet.push('\n');
            }
            write!(packet, "=== {name}\n{body}").ok()?;
        }
    }
    if prefix {
        Some(
            json!({"text": packet, "included": included, "used": SOURCE_LIMIT - prior - remaining}),
        )
    } else {
        Some(json!({"text": packet}))
    }
}

fn numbered<'a>(lines: impl Iterator<Item = &'a str>, remaining: &mut usize) -> Option<String> {
    // Commit the charge only if the entire file fits. A later file may be smaller.
    let mut left = *remaining;
    let mut body = String::new();
    for (index, line) in lines.enumerate() {
        let before = body.len();
        if index > 0 {
            body.push('\n');
        }
        write!(body, "{}: ", index + 1).ok()?;
        left = left.checked_sub(body.len() - before + line.chars().count())?;
        body.push_str(line);
    }
    *remaining = left;
    Some(body)
}

// Older callers supply exact Python spelling. Common observer numbers need
// neither string allocation in Python nor a general float representation here.
fn observation_number(value: Value) -> Option<String> {
    match value {
        Value::String(label) => Some(label),
        Value::Number(number) if number.is_f64() => {
            let n = number.as_f64()?;
            (n.abs() <= 86_400.0 && (n * 10.0).round() / 10.0 == n).then(|| format!("{n:.1}"))
        }
        Value::Number(number) => Some(number.to_string()),
        _ => None,
    }
}

fn step_parts(label: &str, seconds: Value, overflow: Option<Value>) -> Option<[String; 2]> {
    let head = format!("- {label} ({}s): ", observation_number(seconds)?);
    let tail = if label.starts_with("mobile-") {
        format!(" [overflowX={}]", observation_number(overflow?)?)
    } else if overflow.is_some() {
        return None;
    } else {
        String::new()
    };
    Some([head, tail])
}

fn step_frames(rows: &[Value]) -> Option<Vec<[String; 2]>> {
    let slots = rows.first().is_some_and(Value::is_array);
    rows.iter()
        .map(|row| {
            if slots {
                let [label, seconds, text, overflow] = row.as_array()?.as_slice() else {
                    return None;
                };
                let label = label.as_str()?;
                if label.chars().count() > "default-view".len()
                    || !matches!(text.as_str()?, "" | "+")
                {
                    return None;
                }
                return step_parts(
                    label,
                    seconds.clone(),
                    (!overflow.is_null()).then(|| overflow.clone()),
                );
            }
            row.as_object()?;
            let step: Step = serde_json::from_value(row.clone()).ok()?;
            if !matches!(step.text.as_str()?, "" | "+") {
                return None;
            }
            step_parts(&step.label, step.seconds, step.overflow)
        })
        .collect()
}

#[test]
fn local_step_slots_preserve_numeric_spelling_and_reject_incomplete_frames() {
    let op = "page-verify-step-text";
    let mut rows = vec![json!(["mobile-long-", -0.0, "+", "1.25"]); 4096];
    rows[1] = json!(["initial-extr", "1e-07", "", null]);
    let mut request = json!({"rows":rows});
    let reply = render(op, &request).unwrap();
    assert_eq!(reply["frames"].as_array().unwrap().len(), 4096);
    assert_eq!(
        reply["frames"][0],
        json!(["- mobile-long- (-0.0s): ", " [overflowX=1.25]"])
    );
    assert_eq!(reply["frames"][1], json!(["- initial-extr (1e-07s): ", ""]));
    request["rows"]
        .as_array_mut()
        .unwrap()
        .push(json!(["late-x", 1, "+", null]));
    assert!(render(op, &request).is_none());
    let mixed = json!({"rows":[{"label":"first","seconds":0,"text":"ok"},["late",1,"+",null]]});
    assert!(render(op, &mixed).is_none());
    for bad in [
        json!(["mobile-x", 1, "+", null]),
        json!(["late-x", 2, "", 0]),
        json!(["default-view-", 1, "", null]),
        json!(["late-x", 1, "raw", null]),
        json!(["late", false, "", null]),
        json!(["late", 1, ""]),
        json!({"label":"late","seconds":1,"text":"+"}),
    ] {
        assert!(render(op, &json!({"rows":[["initial",0,"",null],bad]})).is_none());
    }
}

fn step_text(rows: Vec<Step>) -> Option<String> {
    let mut lines = Vec::new();
    let mut excerpts: Vec<Option<String>> = Vec::with_capacity(rows.len());
    let mut repeated_bytes = 0usize;
    for row in rows {
        // A reference must point directly to an earlier literal. Keep total
        // expansion bounded even when a single excerpt is reused many times.
        let text = match row.text {
            Value::String(value) => {
                excerpts.push(Some(value.chars().take(400).collect()));
                excerpts.last()?.as_deref()?
            }
            Value::Object(reference) if reference.len() == 1 => {
                let index = usize::try_from(reference.get("excerpt")?.as_u64()?).ok()?;
                excerpts.push(None);
                let text = excerpts.get(index)?.as_deref()?;
                repeated_bytes = repeated_bytes.checked_add(text.len())?;
                if repeated_bytes > MAX_INPUT {
                    return None;
                }
                text
            }
            _ => return None,
        };
        let [mut line, suffix] = step_parts(&row.label, row.seconds, row.overflow)?;
        line.push_str(text);
        line.push_str(&suffix);
        lines.push(line);
    }
    Some(lines.join("\n"))
}

#[test]
fn repeated_step_excerpts_only_refer_to_preceding_literals() {
    let mut data = json!({"rows":[
        {"label":"first","seconds":0,"text":"한".repeat(401)},
        {"label":"mobile-a","seconds":1,"overflow":2,"text":{"excerpt":0}},
        {"label":"last","seconds":2,"text":{"excerpt":0}}
    ]});
    let op = "page-verify-step-text";
    let excerpt = "한".repeat(400);
    assert_eq!(render(op,&data).unwrap()["text"],
        format!("- first (0s): {excerpt}\n- mobile-a (1s): {excerpt} [overflowX=2]\n- last (2s): {excerpt}"));
    for bad in [
        json!({"excerpt":1}),
        json!({"excerpt":2}),
        json!({"excerpt":false}),
        json!(0),
    ] {
        data["rows"][2]["text"] = bad;
        assert!(render(op, &data).is_none());
    }
}

const TABLE_HEADER: &str = "| item | verdict | reason |\n| --- | --- | --- |";

fn append_result(table: &mut String, id: &str, verdict: &str, reason: &str) -> Option<()> {
    if table.len() + id.len() + verdict.len() + reason.len() + 11 > MAX_INPUT {
        return None;
    }
    write!(table, "\n| {id} | {verdict} | {reason} |").ok()
}

#[path = "slot_table.rs"]
mod slots;
pub(crate) use slots::slot_table;

fn result_table(rows: Vec<ResultRow>) -> Option<String> {
    let mut table = TABLE_HEADER.to_owned();
    for (index, row) in rows.iter().enumerate() {
        let reason = match &row.reason {
            Value::String(s) => s.as_str(),
            Value::Object(reference) if reference.len() == 1 => {
                let origin = usize::try_from(reference.get("reason_ref")?.as_u64()?).ok()?;
                rows[..index].get(origin)?.reason.as_str()?
            }
            _ => return None,
        };
        append_result(&mut table, &row.id, &row.verdict, reason)?;
    }
    Some(table)
}

#[cfg(test)]
#[path = "source_line_tests.rs"]
mod source_line_tests;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn slot_and_literal_tables_keep_row_and_byte_boundaries() {
        assert!(slot_table(std::iter::empty()).is_none());
        assert!(slot_table(vec![false; 4097].into_iter()).is_none());
        let mut table = TABLE_HEADER.to_owned();
        let reason = "x".repeat(MAX_INPUT - TABLE_HEADER.len() - 17);
        append_result(&mut table, "id", "pass", &reason).unwrap();
        assert_eq!(table.len(), MAX_INPUT);
        assert!(append_result(&mut table, "", "", "").is_none());
        assert_eq!(table.len(), MAX_INPUT);
    }

    #[test]
    fn table_references_require_prior_literals_and_bound_expansion() {
        let mut input = json!({"rows":[
            {"id":"a","verdict":"pass","reason":"확인"},
            {"id":"b","verdict":"fail","reason":{"reason_ref":0}},
            {"id":"c","verdict":"pass","reason":{"reason_ref":0}}
        ]});
        let op = "page-verify-result-table";
        let view = render(op, &input).unwrap();
        assert_eq!(view["text"].as_str().unwrap().matches("확인").count(), 3);
        for invalid in [json!(1), json!(2), json!(true), json!(-1)] {
            input["rows"][2]["reason"]["reason_ref"] = invalid;
            assert!(render(op, &input).is_none());
        }
        input["rows"][2]["reason"]["reason_ref"] = json!(0);
        input["rows"][0]["reason"] = json!("x".repeat(140_000));
        assert!(render(op, &input).is_none());
    }

    #[test]
    fn source_keeps_later_small_files_and_numbers_blank_lines() {
        let rows = json!({"rows": [
            {"name": "huge.ts", "lines": ["x".repeat(SOURCE_LIMIT)]},
            {"name": "small.ts", "lines": ["α", "", "ω"]},
        ]});
        assert_eq!(
            render("page-verify-source-packet", &rows),
            Some(json!({"text": "=== small.ts\n1: α\n2: \n3: ω"}))
        );
    }

    #[test]
    fn step_projection_truncates_by_character_and_checks_mobile_overflow() {
        let rows = json!({"rows": [
            {"label": "mobile-1", "seconds": "0.0", "text": "界".repeat(401), "overflow": "2"},
        ]});
        let expected = format!("- mobile-1 (0.0s): {} [overflowX=2]", "界".repeat(400));
        assert_eq!(
            render("page-verify-step-text", &rows),
            Some(json!({"text": expected}))
        );
        let mut missing = rows;
        missing["rows"][0]["overflow"] = Value::Null;
        assert!(render("page-verify-step-text", &missing).is_none());
    }

    #[test]
    fn observer_decimals_and_legacy_strings_keep_python_spelling() {
        let rows = json!({"rows":[
            {"label":"initial","seconds":-0.0,"text":"ready"},
            {"label":"mobile-x","seconds":2.0,"text":"","overflow":-12},
            {"label":"late","seconds":"1e-07","text":"end"}
        ]});
        assert_eq!(
            render("page-verify-step-text", &rows).unwrap()["text"],
            "- initial (-0.0s): ready\n- mobile-x (2.0s):  [overflowX=-12]\n- late (1e-07s): end"
        );
        for bad in [json!(false), json!(0.125), json!(86400.5), Value::Null] {
            assert!(observation_number(bad).is_none());
        }
    }

    #[test]
    fn result_table_preserves_literal_text_and_rejects_other_types() {
        let rows = json!({"rows": [{"id": "a|b", "verdict": "fail", "reason": "x\ny"}]});
        assert_eq!(
            render("page-verify-result-table", &rows),
            Some(
                json!({"text": "| item | verdict | reason |\n| --- | --- | --- |\n| a|b | fail | x\ny |"})
            )
        );
        assert!(render(
            "page-verify-result-table",
            &json!({"rows": [
                {"id": 1, "verdict": "fail", "reason": "x"},
            ]})
        )
        .is_none());
    }
}
