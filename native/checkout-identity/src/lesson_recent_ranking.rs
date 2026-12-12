//! Owner: lesson inbox recurrence classification and ranking.
//! Allowed: JSON facts and standard library. Forbidden: disk, network, writes,
//! lesson identifiers, prose or provider access. Callers/tests: registry read
//! and lesson recurrence notice tests. Verification: bounded input fixtures.

use serde_json::Value;
use std::{cmp::Reverse, collections::HashSet};

pub(super) fn rank(
    payload: &Value,
    inbox_size: usize,
    open_offsets: Option<&[Option<i64>]>,
) -> Option<Vec<(usize, u64)>> {
    let [first, last] = payload.get("recent_window")?.as_array()?.as_slice() else {
        return None;
    };
    let (first, last) = (day(first.as_str()?)?, day(last.as_str()?)?);
    let limit = usize::try_from(payload.get("recurrence_limit")?.as_u64()?).ok()?;
    let threshold = payload.get("recent_threshold")?.as_u64()?;
    let rows = payload.get("recent_rows")?.as_array()?;
    if rows.len() > 4096 || limit > 32 || threshold < 2 || first > last {
        return None;
    }
    let mut indices = HashSet::new();
    let mut ranked = Vec::new();
    for row in rows {
        let [index, rest @ ..] = row.as_array()?.as_slice() else {
            return None;
        };
        let index = usize::try_from(index.as_u64()?).ok()?;
        if index >= inbox_size || !indices.insert(index) {
            return None;
        }
        let (seen, buckets) = match (open_offsets, rest) {
            (Some(offsets), [buckets]) => {
                let Some(seen) = *offsets.get(index)? else {
                    continue;
                };
                (seen, buckets)
            }
            (None, [seen, buckets]) => (seen.as_i64()?, buckets),
            _ => return None,
        };
        let buckets = buckets.as_object()?;
        if buckets.len() > 32 {
            return None;
        }
        let mut count = 0u64;
        for (candidate, value) in buckets {
            let date = day(candidate)?;
            let value = value.as_u64()?;
            if (first..=last).contains(&date) {
                count = count.checked_add(value)?;
            }
        }
        if count >= threshold {
            ranked.push((Reverse(count), Reverse(seen), index));
        }
    }
    ranked.sort_unstable();
    Some(
        ranked
            .into_iter()
            .take(limit)
            .map(|(Reverse(count), _, index)| (index, count))
            .collect(),
    )
}

fn day(text: &str) -> Option<&str> {
    (text.len() == 10
        && text.bytes().enumerate().all(|(index, byte)| {
            if index == 4 || index == 7 {
                byte == b'-'
            } else {
                byte.is_ascii_digit()
            }
        }))
    .then_some(text)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn counts_only_window_buckets_then_breaks_ties_by_time_and_scan_order() {
        let request = json!({
            "recent_window": ["2026-12-01", "2026-12-07"],
            "recurrence_limit": 3,
            "recent_threshold": 3,
            "recent_rows": [
                [0, 100, {"2026-12-01": 2, "2026-12-07": 2, "2026-11-30": 300}],
                [1, 120, {"2026-12-05": 4}],
                [2, 120, {"2026-12-07": 4}],
                [3, 500, {"2026-12-08": 200, "2026-12-07": 2}]
            ],
        });
        assert_eq!(rank(&request, 4, None), Some(vec![(1, 4), (2, 4), (0, 4)]));
        assert_eq!(rank(&request, 3, None), None);
    }
}
