//! owner: MemoryReview; allowed imports: std/serde_json/MemoryJson/MemoryRecord/MemoryTerms/MemoryUpkeep;
//! forbidden imports: IO, process, stores, writes, providers, clock, authority;
//! callers/tests: MemoryProcess and memory_review_tests; verification: original date/report parity.
use crate::{
    memory_json::MemoryJson, memory_record::MemoryRecord, memory_terms::MemoryTerms,
    memory_upkeep::MemoryUpkeep,
};
use serde_json::{json, Value};
use std::collections::HashMap;

pub(crate) struct MemoryReview;
impl MemoryReview {
    pub(crate) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
        let object = payload.as_object()?;
        if object.get("unicode")?.as_str()? != MemoryTerms::version() {
            return None;
        }
        let today = object.get("today")?.as_str()?;
        let horizon = object.get("horizon")?.as_str()?;
        let records = object.get("records")?.as_array()?;
        let encoded = object.get("id_bytes");
        let fields = object.len() - usize::from(encoded.is_some());
        let expanded;
        let records = if let Some(column) = encoded {
            expanded = Self::date_rows(records, column, object.get("statuses"))?;
            &expanded
        } else {
            records
        };
        let live = match operation {
            "review-partition" if fields == 4 => {
                for row in records {
                    if row.as_object()?.len() != 2 {
                        return None;
                    }
                }
                (0..records.len()).collect::<Vec<_>>()
            }
            "review-findings" if fields == 5 => {
                for item in records {
                    let row = item.as_object()?;
                    if row.len() == 1 && row.contains_key("status") {
                        // live_indices still requires an id for every selected row.
                        continue;
                    }
                    if row.len() != 3 {
                        return None;
                    }
                    let review = row.get("review")?;
                    if !review.is_null() && !review.is_string() {
                        return None;
                    }
                }
                MemoryUpkeep::live_indices(records, object.get("statuses")?)?
            }
            _ => return None,
        };
        let (live, expired, expiring) = Self::classify(
            records,
            live,
            "review",
            today,
            horizon,
            operation == "review-findings",
        )?;
        Some(json!({"live":live,"expired":expired,"expiring":expiring}))
    }

    // An eight-byte canonical id and a two-byte profile index for every
    // original position. Inactive rows retain their status alone.
    fn date_rows(
        profiles: &[Value],
        encoded: &Value,
        statuses: Option<&Value>,
    ) -> Option<Vec<Value>> {
        let bytes = MemoryJson::base64_bytes(encoded.as_str()?)?;
        if bytes.is_empty() || bytes.len() % 10 != 0 || profiles.len() > bytes.len() / 10 {
            return None;
        }
        let allowed = match statuses {
            Some(value) => Some(
                value
                    .as_array()?
                    .iter()
                    .map(Value::as_str)
                    .collect::<Option<std::collections::HashSet<_>>>()?,
            ),
            None => None,
        };
        for entry in profiles {
            let profile = entry.as_object()?;
            let live = if let Some(allowed) = &allowed {
                let status = profile.get("status")?.as_str()?;
                if status.chars().count() > 41 {
                    return None;
                }
                allowed.contains(status)
            } else {
                true
            };
            if profile.len() != usize::from(allowed.is_some()) + usize::from(live)
                || (live && !MemoryRecord::date(profile.get("review")?.as_str()?))
            {
                return None;
            }
        }
        let mut rows = Vec::with_capacity(bytes.len() / 10);
        let mut seen = 0;
        for cell in bytes.chunks_exact(10) {
            let slot = usize::from(u16::from_be_bytes([cell[8], cell[9]]));
            if slot > seen {
                return None;
            }
            seen = seen.max(slot + 1);
            let id = u64::from_be_bytes(cell[..8].try_into().ok()?);
            let mut row = profiles.get(slot)?.clone();
            if row.get("review").is_some() {
                row["id"] = Value::String(format!("{id:016x}"));
            } else if id != 0 {
                return None;
            }
            rows.push(row);
        }
        (seen == profiles.len()).then_some(rows)
    }

    pub(crate) fn findings(
        records: &[Value],
        date_key: &str,
        review: &serde_json::Map<String, Value>,
    ) -> Option<(Vec<usize>, Vec<usize>, Vec<usize>)> {
        let live = MemoryUpkeep::live_indices(records, review.get("statuses")?)?;
        Self::classify(
            records,
            live,
            date_key,
            review.get("today")?.as_str()?,
            review.get("horizon")?.as_str()?,
            true,
        )
    }

    fn classify(
        records: &[Value],
        live: Vec<usize>,
        date_key: &str,
        today: &str,
        horizon: &str,
        sorted: bool,
    ) -> Option<(Vec<usize>, Vec<usize>, Vec<usize>)> {
        if !MemoryRecord::date(today) || !MemoryRecord::date(horizon) {
            return None;
        }
        let mut expired = Vec::new();
        let mut expiring = Vec::new();
        let mut emit = |review: &str, indices: &[usize]| {
            if review <= today {
                expired.extend_from_slice(indices);
            } else if review <= horizon {
                expiring.extend_from_slice(indices);
            }
        };
        let mut dates = HashMap::new();
        let mut start = 0;
        for (position, &index) in live.iter().enumerate() {
            let row = &records[index];
            let review = row.get(date_key)?.as_str()?;
            if !MemoryRecord::date(review) {
                return None;
            }
            let id = row.get("id")?.as_str()?;
            if !sorted {
                dates.insert(id, review);
                continue;
            }
            // live_indices sorts stably by id. Validate every date, then use
            // the final one for the entire run, including earlier duplicates.
            let next = live
                .get(position + 1)
                .and_then(|&i| records[i]["id"].as_str());
            if next != Some(id) {
                emit(review, &live[start..=position]);
                start = position + 1;
            }
        }
        if !sorted {
            for index in &live {
                emit(
                    dates.get(records[*index].get("id")?.as_str()?)?,
                    std::slice::from_ref(index),
                );
            }
        }
        Some((live, expired, expiring))
    }
}

#[cfg(test)]
#[path = "memory_review_tests.rs"]
mod tests;
