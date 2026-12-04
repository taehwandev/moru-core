//! owner: offline evidence projections; allowed imports: serde and serde_json;
//! forbidden imports: I/O, browser, network, and admission policy;
//! callers/tests: page_verify completion probe and offline projection fixtures;
//! verification: bounded DTOs and exact Python-compatible report text.

use serde::Deserialize;
use serde_json::{json, Value};

const MAX_ROWS: usize = 1024;
const MAX_INPUT: usize = 400_000;
const SOURCE_LIMIT: usize = 150_000;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Source {
    name: String,
    lines: Vec<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Step {
    label: String,
    seconds: String,
    text: String,
    overflow: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ResultRow {
    id: String,
    verdict: String,
    reason: String,
}

pub(super) fn render(operation: &str, payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if payload.as_object()?.len() != 1
        || rows.len() > MAX_ROWS
        || serde_json::to_vec(rows).ok()?.len() > MAX_INPUT
    {
        return None;
    }
    let rows = Value::Array(rows.clone());
    let text = match operation {
        "page-verify-source-packet" => source_packet(serde_json::from_value(rows).ok()?),
        "page-verify-step-text" => step_text(serde_json::from_value(rows).ok()?)?,
        "page-verify-result-table" => result_table(serde_json::from_value(rows).ok()?),
        _ => return None,
    };
    Some(json!({"text": text}))
}

fn source_packet(rows: Vec<Source>) -> String {
    let mut chunks = Vec::new();
    let mut remaining = SOURCE_LIMIT;
    for row in rows {
        let body = row
            .lines
            .iter()
            .enumerate()
            .map(|(index, line)| format!("{}: {line}", index + 1))
            .collect::<Vec<_>>()
            .join("\n");
        let count = body.chars().count();
        if count <= remaining {
            remaining -= count;
            chunks.push(format!("=== {}\n{body}", row.name));
        }
    }
    chunks.join("\n")
}

fn step_text(rows: Vec<Step>) -> Option<String> {
    let mut lines = Vec::new();
    for row in rows {
        let text: String = row.text.chars().take(400).collect();
        let mut line = format!("- {} ({}s): {text}", row.label, row.seconds);
        if row.label.starts_with("mobile-") {
            line.push_str(&format!(" [overflowX={}]", row.overflow?));
        } else if row.overflow.is_some() {
            return None;
        }
        lines.push(line);
    }
    Some(lines.join("\n"))
}

fn result_table(rows: Vec<ResultRow>) -> String {
    let mut table = "| item | verdict | reason |\n| --- | --- | --- |".to_owned();
    for row in rows {
        table.push_str(&format!(
            "\n| {} | {} | {} |",
            row.id, row.verdict, row.reason
        ));
    }
    table
}

#[cfg(test)]
mod tests {
    use super::*;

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
