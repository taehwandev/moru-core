//! Owner: compose the ordinary efficiency trend report from local project state.
//! Allowed imports: native trend readers, binding, summaries and Python text helpers.
//! Forbidden imports: process execution, database writes, clocks and providers.
//! Callers/tests: status CLI and its efficiency report fixtures.
use super::{
    status_trend_binding::TrendBinding, status_trend_metadata, status_trend_run_files,
    status_trend_sqlite::TrendSqlite, status_trends::StatusTrends,
};
use crate::{discovery_fs::DiscoveryFs, text::Text};
use serde_json::{json, Map, Value};
use std::{
    collections::{HashMap, HashSet},
    fs,
    path::{Path, PathBuf},
};

fn database_rows(dataset: &str, path: &Path, ids: HashSet<&str>) -> Option<Vec<Value>> {
    if ids.is_empty() {
        return Some(Vec::new());
    }
    match fs::metadata(path) {
        Ok(meta) if meta.is_file() => {}
        Ok(_) => return Some(Vec::new()),
        Err(error)
            if matches!(
                error.raw_os_error(),
                Some(libc::ENOENT | libc::ENOTDIR | libc::ELOOP)
            ) =>
        {
            return Some(Vec::new());
        }
        Err(_) => return None,
    }
    let mut result =
        TrendSqlite::read(&json!({"dataset": dataset, "path": path.to_str()?, "ids": ids}))?;
    Some(std::mem::take(result.get_mut("rows")?.as_array_mut()?))
}

fn keyed_row(row: Value, width: usize) -> Option<(String, Vec<Value>)> {
    let Value::Array(mut fields) = row else {
        return None;
    };
    if fields.len() != width || fields.is_empty() {
        return None;
    }
    let Value::String(id) = fields.remove(0) else {
        return None;
    };
    Some((id, fields))
}

fn strip_model(model: &mut Value) -> Option<()> {
    let raw = model.as_str()?;
    let stripped = Text::py_strip(raw);
    if stripped.len() != raw.len() {
        *model = Value::String(stripped.to_owned());
    }
    Some(())
}

fn codex_threads(rows: Vec<Value>) -> Option<Map<String, Value>> {
    let mut threads = Map::new();
    for row in rows {
        let (id, mut fields) = keyed_row(row, 3)?;
        strip_model(&mut fields[0])?;
        let effort = DiscoveryFs::lower(Text::py_strip(fields[1].as_str()?))?;
        fields[1] = Value::String(if effort.is_empty() {
            "unknown".into()
        } else {
            effort
        });
        threads.insert(id, Value::Array(fields));
    }
    Some(threads)
}

fn spill_events(rows: Vec<Value>) -> Option<HashMap<String, Vec<Value>>> {
    let mut events = HashMap::<String, Vec<Value>>::new();
    for row in rows {
        let (id, mut fields) = keyed_row(row, 6)?;
        if !fields[0].as_str()?.is_empty() {
            strip_model(&mut fields[1])?;
            events.entry(id).or_default().push(Value::Array(fields));
        }
    }
    for session in events.values_mut() {
        // Stable sorting retains SQLite row order for simultaneous events.
        session.sort_by(|a, b| a[0].as_str().cmp(&b[0].as_str()));
    }
    Some(events)
}

pub(crate) fn report(
    projects: &[PathBuf],
    spill: &Path,
    codex: &Path,
    month: &str,
) -> Option<Value> {
    let month = Text::py_strip(month);
    let mut runs = Vec::new();
    for project in projects {
        if !project.is_absolute() {
            return None;
        }
        let state = project.join(".moru");
        let sources = status_trend_run_files::read(&json!({"state_dir": state.to_str()?}))?;
        let mut result = status_trend_metadata::project(&sources)?;
        let rows = result.get_mut("runs")?.as_array_mut()?;
        if runs.len().checked_add(rows.len())? > 32768 {
            return None;
        }
        runs.append(rows);
    }
    let ids = |key: &str| {
        runs.iter()
            .filter_map(|r| r[key].as_str())
            .filter(|id| !id.is_empty())
            .collect::<HashSet<_>>()
    };
    let threads = codex_threads(database_rows("codex", codex, ids("session_id"))?)?;
    let events = spill_events(database_rows("spill", spill, ids("spill_run_id"))?)?;
    for run in &mut runs {
        run["session_bound"] =
            json!(!run["runtime"].as_str()?.is_empty() && !run["session_id"].as_str()?.is_empty());
    }
    let mut rows = TrendBinding::rows(&runs, month, &threads, |id| {
        Some(events.get(id).map(Vec::as_slice).unwrap_or_default())
    })?;
    for row in rows.iter_mut() {
        let fields = row.as_object_mut()?;
        for key in [
            "runtime_session",
            "session_id",
            "spill_run_id",
            "work_id",
            "run_id",
        ] {
            fields.remove(key);
        }
    }
    let mut request = json!({"month": month, "project_count": projects.len()});
    request["runs"] = Value::Array(rows);
    StatusTrends::report(&request)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalizes_fields_and_preserves_simultaneous_event_order() {
        let threads = codex_threads(vec![
            json!(["s", " model ", " HIGH "]),
            json!(["t", "m", " "]),
        ])
        .unwrap();
        assert_eq!(threads["s"], json!(["model", "high"]));
        assert_eq!(threads["t"], json!(["m", "unknown"]));
        let events = spill_events(vec![
            json!(["s", "b", " x ", 1.5, 3, 1]),
            json!(["s", "", "skip", 0, 0, 0]),
            json!(["s", "a", "first", 1, 2, 0]),
            json!(["s", "b", "y", 2, 4, 0]),
        ])
        .unwrap();
        assert_eq!(
            events["s"],
            vec![
                json!(["a", "first", 1, 2, 0]),
                json!(["b", "x", 1.5, 3, 1]),
                json!(["b", "y", 2, 4, 0])
            ]
        );
        assert!(codex_threads(vec![json!(["s", "m"])]).is_none());
        assert!(spill_events(vec![json!([false, "a", "x", 1, 2, 0])]).is_none());
    }
}
