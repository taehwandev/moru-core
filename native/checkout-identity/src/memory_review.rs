//! owner: MemoryReview; allowed imports: std/serde_json/MemoryRecord/MemoryTerms/MemoryUpkeep;
//! forbidden imports: IO, process, stores, writes, providers, clock, authority;
//! callers/tests: MemoryProcess and memory_review_tests; verification: original date/report parity.
use crate::{memory_record::MemoryRecord, memory_terms::MemoryTerms, memory_upkeep::MemoryUpkeep};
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
        let live = match operation {
            "review-partition" if object.len() == 4 => {
                for row in records {
                    if row.as_object()?.len() != 2 {
                        return None;
                    }
                }
                (0..records.len()).collect::<Vec<_>>()
            }
            "review-findings" if object.len() == 5 => {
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
