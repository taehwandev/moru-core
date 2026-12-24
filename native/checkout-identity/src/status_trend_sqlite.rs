//! Owner: read-only status trend SQLite input and bounded projections.
//! Allowed: std, bundled rusqlite and serde_json. Forbidden: writes, network,
//! arbitrary queries and report policy. Callers: the private completion probe.
use rusqlite::{types::ValueRef, Connection, OpenFlags};
use serde_json::{json, Value};
use std::{collections::HashSet, fs, io, path::Path, time::Duration};

#[path = "status_trend_codex_db.rs"]
mod codex;
use super::status_trend_run_files::projection_budget::ProjectionBudget;
use super::status_trend_stamp as stamp;

pub(super) struct TrendSqlite;

impl TrendSqlite {
    pub(super) fn read(request: &Value) -> Option<Value> {
        let dataset = request.get("dataset")?.as_str()?;
        let wanted = request
            .get("ids")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<HashSet<_>>>()?;
        Self::rows(dataset, request.get("path")?.as_str()?, &wanted).map(response)
    }

    pub(super) fn rows(dataset: &str, path: &str, wanted: &HashSet<&str>) -> Option<Vec<Value>> {
        match dataset {
            "codex" => codex::read(&Self::open(path)?, wanted),
            "spill" => Self::spill_rows(path, wanted, None),
            _ => None,
        }
    }

    pub(super) fn spill_rows(
        path: &str,
        wanted: &HashSet<&str>,
        selected: Option<&HashSet<&str>>,
    ) -> Option<Vec<Value>> {
        Self::spill(&Self::open(path)?, wanted, selected)
    }

    fn open(raw: &str) -> Option<Connection> {
        // The reference interpolates this path into a SQLite URI.
        if raw.contains(['?', '#', '%', '\0']) {
            return None;
        }
        let path = Path::new(raw).canonicalize().ok()?;
        if !fs::metadata(&path).ok()?.is_file() {
            return None;
        }
        let name = path.file_name()?.to_str()?;
        for suffix in ["-wal", "-shm", "-journal"] {
            match fs::symlink_metadata(path.with_file_name(format!("{name}{suffix}"))) {
                Ok(metadata) if metadata.is_file() => {}
                Err(error) if error.kind() == io::ErrorKind::NotFound => {}
                _ => return None,
            }
        }
        let connection = Connection::open_with_flags(
            path,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
        )
        .ok()?;
        connection.busy_timeout(Duration::ZERO).ok()?;
        Some(connection)
    }

    fn spill(
        connection: &Connection,
        wanted: &HashSet<&str>,
        selected: Option<&HashSet<&str>>,
    ) -> Option<Vec<Value>> {
        // Keep exactly the reference query and row order. Equal event timestamps
        // are stable-sorted by the caller, so scan order affects the final model.
        let mut statement = match connection.prepare(
                "SELECT run_id, created_at, COALESCE(model, ''), \
                 (COALESCE(accounting_uncached_input_tokens, 0)*1.0 + COALESCE(accounting_cache_creation_input_tokens, 0)*1.25 + \
                 COALESCE(accounting_cache_read_input_tokens, 0)*0.1 + COALESCE(output_tokens, 0)*1.0), \
                 COALESCE(total_tokens, 0), COALESCE(accounting_reasoning_output_tokens, 0) \
                 FROM token_usage_events WHERE run_id IS NOT NULL",
            ) {
            Ok(statement) => statement,
            Err(error) => return missing_schema(error),
        };
        let mut query = statement.query([]).ok()?;
        let mut rows = Vec::new();
        let mut budget = ProjectionBudget::new(MAX_ROW_BYTES);
        while let Some(row) = query.next().ok()? {
            let id = text(row.get_ref(0).ok()?)?;
            let stamp = text(row.get_ref(1).ok()?)?;
            let model = text(row.get_ref(2).ok()?)?;
            // Python fetchall decodes TEXT even in unselected events.
            for index in 3..6 {
                if let ValueRef::Text(bytes) = row.get_ref(index).ok()? {
                    std::str::from_utf8(bytes).ok()?;
                }
            }
            if !wanted.contains(id) {
                continue;
            }
            let stamp = stamp::utc(stamp)?;
            if stamp.is_empty() {
                continue;
            }
            let weighted = row.get::<_, Option<f64>>(3).ok()?.unwrap_or(0.0);
            let total = token_count(row.get_ref(4).ok()?)?;
            let reasoning = token_count(row.get_ref(5).ok()?)?;
            if !weighted.is_finite() {
                return None;
            }
            // The report month only limits projection. The reference still
            // decodes and converts events for every known session.
            if selected.is_some_and(|ids| !ids.contains(id)) {
                continue;
            }
            push_row(
                &mut rows,
                &mut budget,
                json!([id, stamp, model, weighted, total, reasoning]),
            )?;
        }
        Some(rows)
    }
}

fn missing_schema(error: rusqlite::Error) -> Option<Vec<Value>> {
    // Older optional stores may predate these tables or columns. Python's
    // SQLite reader reports an empty dataset for that SQL error.
    match error {
        rusqlite::Error::SqliteFailure(_, Some(message))
        | rusqlite::Error::SqlInputError { msg: message, .. }
            if message.starts_with("no such table: ")
                || message.starts_with("no such column: ") =>
        {
            Some(Vec::new())
        }
        _ => None,
    }
}

fn text(cell: ValueRef<'_>) -> Option<&str> {
    match cell {
        ValueRef::Null => Some(""),
        ValueRef::Text(bytes) if bytes.len() <= MAX_ROW_BYTES => std::str::from_utf8(bytes).ok(),
        _ => None,
    }
}

// Python uses int(value or 0). Keep unusual spellings and wide integers on
// its path. The upper bound excludes 2^63 because i64::MAX rounds up in f64.
fn token_count(cell: ValueRef<'_>) -> Option<i64> {
    match cell {
        ValueRef::Null => Some(0),
        ValueRef::Integer(value) => Some(value),
        ValueRef::Real(value) if value >= i64::MIN as f64 && value < -(i64::MIN as f64) => {
            Some(value.trunc() as i64)
        }
        ValueRef::Text(bytes) if bytes.is_empty() => Some(0),
        ValueRef::Text(bytes) if bytes.len() <= 20 => std::str::from_utf8(bytes).ok()?.parse().ok(),
        _ => None,
    }
}

const MAX_ROW_BYTES: usize = 512 * 1024;

fn response(rows: Vec<Value>) -> Value {
    let mut result = json!({});
    result["rows"] = Value::Array(rows);
    result
}

fn push_row(rows: &mut Vec<Value>, budget: &mut ProjectionBudget, row: Value) -> Option<()> {
    budget.reserve_row(&row)?;
    rows.push(row);
    Some(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn spill_counter_casts_never_saturate_or_coerce_unsupported_input() {
        assert_eq!(token_count(ValueRef::Integer(i64::MAX)), Some(i64::MAX));
        assert_eq!(token_count(ValueRef::Real(i64::MIN as f64)), Some(i64::MIN));
        assert_eq!(
            token_count(ValueRef::Text(b"-9223372036854775808")),
            Some(i64::MIN)
        );
        for value in [
            f64::NAN,
            f64::INFINITY,
            f64::NEG_INFINITY,
            i64::MAX as f64,
            -1e20,
        ] {
            assert_eq!(token_count(ValueRef::Real(value)), None);
        }
        for raw in [
            "9223372036854775808",
            "000000000000000000000",
            "1.0",
            " 1",
            "1_1",
            "２",
        ] {
            assert_eq!(token_count(ValueRef::Text(raw.as_bytes())), None);
        }
        assert_eq!(token_count(ValueRef::Blob(b"3")), None);
    }

    #[test]
    fn spill_casts_only_dated_rows_but_decodes_all_text() {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(
            "CREATE TABLE token_usage_events(run_id, created_at, model,
             accounting_uncached_input_tokens, accounting_cache_creation_input_tokens,
             accounting_cache_read_input_tokens, output_tokens, total_tokens,
             accounting_reasoning_output_tokens);
             INSERT INTO token_usage_events VALUES
             ('s','2026-11-01','a',1,0,0,0,12.75,'-03'),
             ('s','  ','ignored',1,0,0,0,'invalid',1e400),
             ('s','2026-11-01','b',2,0,0,0,'+14',-1.9),
             ('s','2026-11-01','c',0,0,0,0,'',NULL),
             ('other','2026-11-01','d',0,0,0,0,'invalid',NULL);",
        )
        .unwrap();
        let wanted = HashSet::from(["s"]);
        let rows = TrendSqlite::spill(&db, &wanted, None).unwrap();
        let stamp = "2026-11-01T00:00:00+00:00";
        assert_eq!(
            rows,
            vec![
                json!(["s", stamp, "a", 1.0, 12, -3]),
                json!(["s", stamp, "b", 2.0, 14, -1]),
                json!(["s", stamp, "c", 0.0, 0, 0]),
            ]
        );
        db.execute(
            "UPDATE token_usage_events SET total_tokens=CAST(x'ff' AS TEXT) WHERE run_id='other'",
            [],
        )
        .unwrap();
        assert!(TrendSqlite::spill(&db, &wanted, None).is_none());
    }

    #[test]
    fn session_projection_limits_output_without_skipping_validation() {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(
            "CREATE TABLE token_usage_events(run_id, created_at, model,
             accounting_uncached_input_tokens, accounting_cache_creation_input_tokens,
             accounting_cache_read_input_tokens, output_tokens, total_tokens,
             accounting_reasoning_output_tokens);
             INSERT INTO token_usage_events VALUES
             ('cross','2026-11-01','first',1,0,0,0,1,0),
             ('cross','2026-11-01','last',2,0,0,0,2,0);",
        )
        .unwrap();
        let large = "x".repeat(MAX_ROW_BYTES / 2);
        for _ in 0..2 {
            db.execute(
                "INSERT INTO token_usage_events VALUES ('old','2026-09-30',?1,1,0,0,0,1,0)",
                [&large],
            )
            .unwrap();
        }
        let all = HashSet::from(["old", "cross"]);
        let cross = HashSet::from(["cross"]);
        assert!(TrendSqlite::spill(&db, &all, None).is_none());
        assert!(TrendSqlite::spill(&db, &all, Some(&all)).is_none());
        let rows = TrendSqlite::spill(&db, &all, Some(&cross)).unwrap();
        assert_eq!(rows, TrendSqlite::spill(&db, &cross, None).unwrap());
        assert_eq!(rows.len(), 2);
        assert_eq!(rows[0][2], "first");
        assert_eq!(rows[1][2], "last");
        let empty = HashSet::new();
        assert!(TrendSqlite::spill(&db, &all, Some(&empty))
            .unwrap()
            .is_empty());
        for change in [
            "UPDATE token_usage_events SET total_tokens='invalid' WHERE run_id='old'",
            "UPDATE token_usage_events SET total_tokens=1, created_at='bad' WHERE run_id='old'",
            "UPDATE token_usage_events SET created_at='2026-09-30', model=CAST(x'ff' AS TEXT) WHERE run_id='old'",
        ] {
            db.execute(change, []).unwrap();
            assert!(TrendSqlite::spill(&db, &all, Some(&cross)).is_none());
            assert!(TrendSqlite::spill(&db, &all, Some(&empty)).is_none());
        }
    }

    #[test]
    fn unknown_dataset_and_unsafe_paths_decline_for_both_entrypoints() {
        let wanted = HashSet::from(["a", "b"]);
        for (dataset, path) in [("other", "unused"), ("spill", "a?b"), ("codex", "c#d")] {
            assert!(TrendSqlite::rows(dataset, path, &wanted).is_none());
            let request = json!({"dataset":dataset, "path":path, "ids":["a","b","a"]});
            assert!(TrendSqlite::read(&request).is_none());
        }
    }

    #[test]
    fn escaped_columns_count_before_publication() {
        for row in [
            json!(["id", "한\n\"", "high"]),
            json!(["id", "t", "한\n\"", 0.1, 3, 2]),
        ] {
            let size = serde_json::to_vec(&row).unwrap().len() + 1;
            let mut rows = Vec::new();
            let mut budget = ProjectionBudget::new(2 * size - 1);
            assert!(push_row(&mut rows, &mut budget, row.clone()).is_some());
            assert!(push_row(&mut rows, &mut budget, row.clone()).is_none());
            assert_eq!(response(rows), json!({"rows": [row]}));
        }
    }
}
