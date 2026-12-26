//! owner: Private Codex Goal cohort summary and median/percentile helpers for os_status_goal_usage_policy.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, process execution, environment reads, credentials, clocks, locks, and writes.
//! callers/tests: os_status_goal_usage_policy and goal-usage parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};

#[derive(Default, Clone, Copy)]
pub(super) struct TurnCounts {
    pub(super) usage_records: u64,
    pub(super) fresh_input: u64,
    pub(super) cached_input: u64,
    pub(super) cache_write_input: u64,
    pub(super) output: u64,
}

impl TurnCounts {
    pub(super) const EXACT_F64_INT_LIMIT: u128 = 1u128 << 53;

    pub(super) fn summarize(turns: &[Self]) -> Option<Value> {
        let mut costs: Vec<u128> = Vec::with_capacity(turns.len());
        let mut calls: Vec<u64> = Vec::with_capacity(turns.len());
        let (mut fresh, mut cached, mut write, mut out, mut total_calls) =
            (0u64, 0u64, 0u64, 0u64, 0u64);
        for t in turns {
            let cost = u128::from(t.fresh_input).checked_add(u128::from(t.output))?;
            if cost > u128::from(u64::MAX) {
                return None;
            }
            costs.push(cost);
            calls.push(t.usage_records);
            fresh = fresh.checked_add(t.fresh_input)?;
            cached = cached.checked_add(t.cached_input)?;
            write = write.checked_add(t.cache_write_input)?;
            out = out.checked_add(t.output)?;
            total_calls = total_calls.checked_add(t.usage_records)?;
        }
        costs.sort_unstable();
        calls.sort_unstable();
        let n = turns.len();
        let zero_turns = calls.iter().filter(|&&c| c == 0).count() as u64;
        let total_cost: u128 = costs.iter().copied().sum();
        let share = if total_cost == 0 {
            Value::Null
        } else if total_cost > Self::EXACT_F64_INT_LIMIT {
            return None;
        } else {
            let top = (n + 9) / 10;
            let top_sum: u128 = costs[n - top..].iter().copied().sum();
            json!((top_sum as f64) / (total_cost as f64))
        };
        let p90_idx = if n == 0 { 0 } else { (n * 9 + 9) / 10 - 1 };
        Some(json!({
            "turns": n as u64,
            "zeroUsageRecordTurns": zero_turns,
            "usageRecords": total_calls,
            "freshInput": fresh,
            "cachedInput": cached,
            "cacheWriteInput": write,
            "output": out,
            "freshInputPlusOutputMedian": median_u128(&costs)?,
            "freshInputPlusOutputP90": if n == 0 { Value::Null } else { json!(costs[p90_idx] as u64) },
            "usageRecordsMedian": median_u64(&calls),
            "usageRecordsP90": if n == 0 { Value::Null } else { json!(calls[p90_idx]) },
            "topDecileTokenShare": share,
        }))
    }
}

fn median_u128(sorted: &[u128]) -> Option<Value> {
    let n = sorted.len();
    if n == 0 {
        return Some(Value::Null);
    }
    if n % 2 == 1 {
        Some(json!(u64::try_from(sorted[n / 2]).ok()?))
    } else {
        let sum = sorted[n / 2 - 1].checked_add(sorted[n / 2])?;
        if sum > TurnCounts::EXACT_F64_INT_LIMIT {
            return None;
        }
        Some(json!((sum as f64) / 2.0))
    }
}

fn median_u64(sorted: &[u64]) -> Value {
    let n = sorted.len();
    if n == 0 {
        Value::Null
    } else if n % 2 == 1 {
        json!(sorted[n / 2])
    } else {
        json!(((u128::from(sorted[n / 2 - 1]) + u128::from(sorted[n / 2])) as f64) / 2.0)
    }
}
