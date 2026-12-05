//! Owner: all-project maintenance report rendering.
//! Allowed imports: serde and serde_json. Forbidden imports: state and runner modules.
//! Callers/tests: completion probe and maintenance report fixtures.
//! Verification: grouped report fixtures and the Python fallback tests.

use serde::Deserialize;
use serde_json::{json, Value};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Report {
    rows: Vec<Row>,
    errors: usize,
    #[serde(default)]
    applied: bool,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Row {
    Error(ErrorRow),
    Rollup(Rollup),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ErrorRow {
    checkout: String,
    error: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Rollup {
    checkout: String,
    settled: u64,
    pruned: u64,
    #[serde(rename = "removable", alias = "removed")]
    removal_count: u64,
    finished: u64,
    unfinished: u64,
    abandoned: u64,
    orphaned: u64,
    unclassified: u64,
    removable_bytes: u64,
}

pub(super) fn render(payload: &Value) -> Option<Value> {
    if payload.get("rows")?.as_array()?.len() > 1024 {
        return None;
    }
    let Report {
        rows,
        errors,
        applied,
    } = Report::deserialize(payload).ok()?;
    let (verb, mode) = if applied {
        ("removed", "applied")
    } else {
        ("removable", "dry run, nothing changed")
    };
    let mut lines = Vec::with_capacity(rows.len() + 1);
    for row in rows {
        lines.push(match row {
            Row::Error(row) => format!("{}: error={}", row.checkout, row.error),
            Row::Rollup(row) => format!(
                "{}: settle_runs={} registry_prune={} run_dirs {verb}={} \
                 (finished={} unfinished={} abandoned={} orphaned={} unclassified={}) bytes={}",
                row.checkout,
                row.settled,
                row.pruned,
                row.removal_count,
                row.finished,
                row.unfinished,
                row.abandoned,
                row.orphaned,
                row.unclassified,
                row.removable_bytes,
            ),
        });
    }
    lines.push(format!(
        "checkouts: {} errors: {errors} ({mode})",
        lines.len()
    ));
    Some(json!({"lines": lines}))
}
