//! owner: Live Device log row selection; allowed imports: serde and bounded read-only log projection;
//! forbidden imports: device state, filesystem writes, and workflow;
//! callers/tests: live_device.py status and check, tests/test_live_device.py;
//! verification: offline synthetic log parity and Rust formatting.

use serde::Deserialize;
use serde_json::{json, Value};

#[path = "live_device_status_log.rs"]
mod status_log;

const MAX_ROWS: usize = 4096;

fn bounded<T>(groups: &[Vec<T>]) -> bool {
    groups.iter().map(Vec::len).sum::<usize>() <= MAX_ROWS
}

#[derive(Deserialize)]
struct StatusQuery {
    groups: Vec<Vec<StatusRow>>,
}

#[derive(Deserialize)]
struct StatusRow(String, bool);

#[derive(Deserialize)]
struct CheckQuery {
    groups: Vec<Vec<SaveRow>>,
    files: Vec<String>,
    since: Option<f64>,
    prepare_failed: Option<Vec<Vec<bool>>>,
}

#[derive(Deserialize)]
struct SaveRow(String, Option<f64>, Vec<String>);

pub(crate) struct LiveDeviceReport;

impl LiveDeviceReport {
    pub(crate) fn status(payload: &Value) -> Option<Value> {
        if let Some(project) = payload.get("project") {
            return status_log::snapshot(project.as_str()?);
        }
        let query = StatusQuery::deserialize(payload).ok()?;
        if !bounded(&query.groups) {
            return None;
        }
        let indices: Vec<_> = query
            .groups
            .iter()
            .map(|rows| {
                let ready = rows.iter().rposition(|row| row.0 == "ready");
                let preparation = rows
                    .iter()
                    .rposition(|row| row.0 == "preparing" || (row.0 == "failed" && row.1))
                    .filter(|&index| ready.is_none_or(|ready| index > ready));
                [ready, preparation]
            })
            .collect();
        Some(json!({"indices": indices}))
    }

    pub(crate) fn check(payload: &Value) -> Option<Value> {
        let query = CheckQuery::deserialize(payload).ok()?;
        if !bounded(&query.groups) {
            return None;
        }
        if let Some(flags) = &query.prepare_failed {
            if flags.len() != query.groups.len() {
                return None;
            }
            let mut indices = Vec::with_capacity(flags.len());
            for (rows, failed) in query.groups.iter().zip(flags) {
                if rows.len() != failed.len() {
                    return None;
                }
                // A new preparation takes precedence even outside the save window.
                let mut preparation = None;
                for (i, row) in rows.iter().enumerate().rev() {
                    if row.0 == "ready" {
                        break;
                    }
                    if row.0 == "preparing" || (row.0 == "failed" && failed[i]) {
                        preparation = Some(i);
                        break;
                    }
                }
                let save = if preparation.is_none() {
                    matching_save(rows, &query.files, query.since)
                } else {
                    None
                };
                indices.push([preparation, save]);
            }
            return Some(json!({"indices": indices}));
        }
        // Older callers have already removed preparing devices.
        let indices: Vec<_> = query
            .groups
            .iter()
            .map(|rows| [matching_save(rows, &query.files, query.since)])
            .collect();
        Some(json!({"indices": indices}))
    }
}

fn matching_save(rows: &[SaveRow], files: &[String], since: Option<f64>) -> Option<usize> {
    for (index, SaveRow(kind, moment, touched)) in rows.iter().enumerate().rev() {
        if since.is_some_and(|floor| moment.is_none_or(|time| time < floor)) {
            break;
        }
        if !matches!(
            kind.as_str(),
            "applying" | "applied" | "unchanged" | "failed" | "needs_rebuild"
        ) {
            continue;
        }
        if files.is_empty()
            || touched
                .iter()
                .any(|have| files.iter().any(|want| same_file(have, want)))
        {
            return Some(index);
        }
    }
    None
}

fn same_file(first: &str, second: &str) -> bool {
    let first = first.trim_matches('/');
    let second = second.trim_matches('/');
    !first.is_empty()
        && !second.is_empty()
        && (first == second
            || first
                .strip_suffix(second)
                .is_some_and(|prefix| prefix.ends_with('/'))
            || second
                .strip_suffix(first)
                .is_some_and(|prefix| prefix.ends_with('/')))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preparation_precedes_file_and_time_filters_until_ready() {
        let mut query = json!({
            "files": ["View.kt"], "since": 10,
            "groups": [
                [["ready", 0, []], ["failed", 1, []], ["applied", 11, ["View.kt"]]],
                [["preparing", 0, []], ["ready", 1, []], ["applied", 10, ["View.kt"]]],
                [["preparing", null, []]]
            ],
            "prepare_failed": [[false, true, false], [false, false, false], [false]]
        });
        assert_eq!(
            LiveDeviceReport::check(&query),
            Some(json!({"indices": [[1, null], [null, 2], [0, null]]}))
        );
        query["prepare_failed"][0] = json!([]);
        assert_eq!(LiveDeviceReport::check(&query), None);
        query.as_object_mut().unwrap().remove("prepare_failed");
        assert_eq!(
            LiveDeviceReport::check(&query),
            Some(json!({"indices": [[2], [2], [null]]}))
        );
    }
}
