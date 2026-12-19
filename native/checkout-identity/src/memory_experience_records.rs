//! owner: synthetic experience record preparation; allowed imports: existing
//! calendar arithmetic and canonical memory digest; forbidden imports: file
//! I/O, store writes, engine selection and ranking; callers/tests: private
//! memory probe and byte-for-byte Python preparation parity.
use crate::{memory_json::MemoryJson, overhead_clock::OverheadClock};
use serde_json::{json, Value};
use std::collections::btree_map::{BTreeMap, Entry};

pub(super) struct ExperienceRecords;

#[test]
fn repeated_offsets_shift_once_per_batch_and_invalid_days_decline() {
    let mut calls = Vec::new();
    for today in ["2024-02-29", "2025-02-28"] {
        let mut rows = vec![json!({"body":"test","source":"fixture"}); 4];
        rows[1]["review_in_days"] = json!(-1);
        rows[2]["review_in_days"] = json!(30);
        ExperienceRecords::prepare_with(&mut rows, today, |date, days| {
            calls.push((date.to_owned(), days));
            OverheadClock::date_plus_days(date, days)
        })
        .unwrap();
        assert_eq!(rows[0], rows[2]);
        assert_eq!(rows[0], rows[3]);
        assert_ne!(rows[0]["digest"], rows[1]["digest"]);
        assert_eq!(
            rows[1]["review_on"],
            if today.starts_with("2024") {
                "2024-02-28"
            } else {
                "2025-02-27"
            }
        );
        rows[3]["review_in_days"] = json!(false);
        assert!(ExperienceRecords::prepare_rows(&mut rows, today).is_none());
    }
    assert_eq!(calls.len(), 4);
}

impl ExperienceRecords {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let fields = payload.as_object()?;
        if fields.len() != 2 {
            return None;
        }
        let today = fields.get("today")?.as_str()?;
        let mut records = fields.get("records")?.as_array()?.clone();
        Self::prepare_rows(&mut records, today)?;
        let mut result = json!({});
        result["records"] = Value::Array(records);
        Some(result)
    }

    pub(super) fn prepare_rows(records: &mut [Value], today: &str) -> Option<()> {
        Self::prepare_with(records, today, OverheadClock::date_plus_days)
    }

    fn prepare_with(
        records: &mut [Value],
        today: &str,
        mut shift: impl FnMut(&str, i64) -> Option<String>,
    ) -> Option<()> {
        let mut dates = BTreeMap::new();
        let created_at = format!("{today}T00:00:00+00:00");
        for item in records {
            let record = item.as_object_mut()?;
            // Ordered removal keeps the original field order used when rendering.
            let days = match record.shift_remove("review_in_days") {
                Some(days) => days.as_i64()?,
                None => 30,
            };
            let review_on = match dates.entry(days) {
                Entry::Occupied(date) => date.into_mut(),
                Entry::Vacant(date) => date.insert(shift(today, days)?),
            };
            record.insert("schema_version".into(), 1.into());
            record.entry("status").or_insert_with(|| "active".into());
            record.entry("scope").or_insert_with(|| "task".into());
            record.insert("created_at".into(), created_at.clone().into());
            record.insert("review_on".into(), Value::String(review_on.clone()));
            let digest = MemoryJson::digest(item)?;
            item["digest"] = digest.into();
        }
        Some(())
    }
}
