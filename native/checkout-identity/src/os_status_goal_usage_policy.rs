//! owner: Pure Codex Goal rollout turn accounting and cohort dispatch policy for Unit #8.
//! allowed imports: serde_json, std::collections::{HashMap, HashSet}, and private os_status_goal_cohort submodule.
//! forbidden imports: filesystem, process execution, environment reads, credentials, clocks, locks, and writes.
//! callers/tests: completion_process, agent_goal_usage, os_status_goal_usage_policy_tests, and test_agent_os_status_phase2_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "os_status_goal_cohort.rs"]
mod os_status_goal_cohort;

use os_status_goal_cohort::TurnCounts;
use serde_json::{json, Map, Value};
use std::collections::{HashMap, HashSet};

const MAX_LINES: usize = 4096;

#[derive(Default)]
struct RolloutState {
    turn_index: HashMap<String, usize>,
    turns: Vec<(&'static str, TurnCounts)>,
    active: Option<usize>,
    ordinals: HashSet<i128>,
    cumulative: Option<u64>,
    invalid: u64,
    dup: u64,
    orphan: u64,
    unkeyed: u64,
    no_totals: u64,
    superseded: u64,
}

pub(super) struct OsStatusGoalUsagePolicy;

impl OsStatusGoalUsagePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "os-status-goal-usage-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "aggregate_rollout" if obj.len() == 3 => Self::aggregate_rollout(obj),
            "summarize_cohort" if obj.len() == 2 => Self::summarize_cohort(obj),
            _ => None,
        }
    }

    fn aggregate_rollout(obj: &Map<String, Value>) -> Option<Value> {
        let lines = obj.get("lines")?.as_array()?;
        let work_type = obj.get("work_type")?.as_str()?;
        if lines.len() > MAX_LINES {
            return None;
        }
        let mut st = RolloutState::default();
        for item in lines {
            Self::process_line(&mut st, item.as_str()?)?;
        }
        let mut goal = Vec::new();
        let (mut m_turns, mut m_recs, mut u_turns, mut u_recs) = (0u64, 0u64, 0u64, 0u64);
        for (cohort, counts) in st.turns {
            match cohort {
                "goal" => goal.push(counts),
                "manual" => {
                    m_turns += 1;
                    m_recs = m_recs.checked_add(counts.usage_records)?;
                }
                _ => {
                    u_turns += 1;
                    u_recs = u_recs.checked_add(counts.usage_records)?;
                }
            }
        }
        Some(json!({
            "schemaVersion": 1,
            "workType": work_type,
            "goal": TurnCounts::summarize(&goal)?,
            "coverage": {
                "invalidLines": st.invalid,
                "duplicateRecords": st.dup,
                "orphanUsageRecords": st.orphan,
                "unkeyedUsageRecords": st.unkeyed,
                "usageWithoutTotals": st.no_totals,
                "supersededTurns": st.superseded,
                "openTurns": u64::from(st.active.is_some()),
                "manualTurns": m_turns,
                "manualUsageRecords": m_recs,
                "unknownTurns": u_turns,
                "unknownUsageRecords": u_recs,
            },
        }))
    }

    fn process_line(st: &mut RolloutState, line: &str) -> Option<()> {
        if line.contains("NaN") || line.contains("Infinity") {
            return None;
        }
        let Ok(parsed) = serde_json::from_str::<Value>(line) else {
            st.invalid += 1;
            st.active = None;
            return Some(());
        };
        let Some(entry) = parsed.as_object() else {
            return Some(());
        };
        if entry.get("type").and_then(Value::as_str) != Some("event_msg") {
            return Some(());
        }
        let event = entry.get("payload").and_then(Value::as_object);
        let kind = event.and_then(|e| e.get("type")).and_then(Value::as_str);
        let ordinal = match entry.get("ordinal") {
            Some(v) => parse_exact_ordinal(v)?,
            None => None,
        };
        if let Some(ord) = ordinal {
            if !st.ordinals.insert(ord) {
                if kind == Some("token_count") {
                    st.dup += 1;
                }
                return Some(());
            }
        }
        let Some(ev) = event else { return Some(()) };
        let turn_id = ev.get("turn_id").and_then(Value::as_str);
        match kind {
            Some("task_started") if turn_id.is_some_and(|t| !t.is_empty()) => {
                let tid = turn_id.unwrap();
                let attr = ev.get("turn_attribution").and_then(Value::as_object);
                let trigger = attr
                    .filter(|a| a.get("turn_id").and_then(Value::as_str) == Some(tid))
                    .and_then(|a| a.get("turn_trigger"));
                let cohort = match trigger.and_then(Value::as_str) {
                    Some("goal") => "goal",
                    Some("user") => "manual",
                    _ => "unknown",
                };
                if !st.turn_index.contains_key(tid) {
                    if st.active.is_some() {
                        st.superseded += 1;
                    }
                    let idx = st.turns.len();
                    st.turn_index.insert(tid.to_owned(), idx);
                    st.turns.push((cohort, TurnCounts::default()));
                    st.active = Some(idx);
                }
            }
            Some("task_complete" | "turn_aborted") if turn_id.is_some() => {
                if st.turn_index.get(turn_id.unwrap()).copied() == st.active {
                    st.active = None;
                }
            }
            Some("token_count") => Self::record_token_count(st, ev, ordinal)?,
            _ => {}
        }
        Some(())
    }

    fn record_token_count(
        st: &mut RolloutState,
        ev: &Map<String, Value>,
        ordinal: Option<i128>,
    ) -> Option<()> {
        let info = ev.get("info").and_then(Value::as_object);
        let last = info
            .and_then(|i| i.get("last_token_usage"))
            .and_then(Value::as_object);
        let input_tok = parse_token(last, "input_tokens")?;
        let output_tok = parse_token(last, "output_tokens")?;
        if input_tok == 0 && output_tok == 0 {
            return Some(());
        }
        if ordinal.is_none() {
            st.unkeyed += 1;
            return Some(());
        }
        let tot_obj = info
            .and_then(|i| i.get("total_token_usage"))
            .and_then(Value::as_object);
        let total_tok = parse_token(tot_obj, "total_tokens")?;
        if total_tok > 0 && st.cumulative == Some(total_tok) {
            st.dup += 1;
            return Some(());
        }
        if total_tok > 0 {
            st.cumulative = Some(total_tok);
        } else {
            st.no_totals += 1;
        }
        let Some(idx) = st.active else {
            st.orphan += 1;
            return Some(());
        };
        let cached = input_tok.min(parse_token(last, "cached_input_tokens")?);
        let cache_write = parse_token(last, "cache_write_input_tokens")?;
        let c = &mut st.turns[idx].1;
        c.usage_records = c.usage_records.checked_add(1)?;
        c.fresh_input = c.fresh_input.checked_add(input_tok - cached)?;
        c.cached_input = c.cached_input.checked_add(cached)?;
        c.cache_write_input = c.cache_write_input.checked_add(cache_write)?;
        c.output = c.output.checked_add(output_tok)?;
        Some(())
    }

    fn summarize_cohort(obj: &Map<String, Value>) -> Option<Value> {
        let arr = obj.get("turns")?.as_array()?;
        if arr.len() > MAX_LINES {
            return None;
        }
        let mut list = Vec::with_capacity(arr.len());
        for item in arr {
            let row = item.as_object()?;
            list.push(TurnCounts {
                usage_records: strict_u64(row.get("usageRecords")?)?,
                fresh_input: strict_u64(row.get("freshInput")?)?,
                cached_input: strict_u64(row.get("cachedInput")?)?,
                cache_write_input: strict_u64(row.get("cacheWriteInput")?)?,
                output: strict_u64(row.get("output")?)?,
            });
        }
        TurnCounts::summarize(&list)
    }
}

fn parse_exact_ordinal(val: &Value) -> Option<Option<i128>> {
    let Value::Number(n) = val else {
        return Some(None);
    };
    if let Some(i) = n.as_i64() {
        return Some(Some(i128::from(i)));
    }
    if let Some(u) = n.as_u64() {
        return Some(Some(i128::from(u)));
    }
    if n.as_f64()
        .is_some_and(|v| v.abs() >= TurnCounts::EXACT_F64_INT_LIMIT as f64)
    {
        return None;
    }
    Some(None)
}

fn parse_token(obj: Option<&Map<String, Value>>, key: &str) -> Option<u64> {
    let Some(val) = obj.and_then(|m| m.get(key)) else {
        return Some(0);
    };
    let Value::Number(n) = val else {
        return Some(0);
    };
    if let Some(u) = n.as_u64() {
        return Some(u);
    }
    if n.as_i64().is_some() {
        return Some(0);
    }
    if n.as_f64()
        .is_some_and(|v| v.abs() >= TurnCounts::EXACT_F64_INT_LIMIT as f64)
    {
        return None;
    }
    Some(0)
}

fn strict_u64(val: &Value) -> Option<u64> {
    (!val.is_boolean()).then(|| val.as_u64()).flatten()
}

#[cfg(test)]
#[path = "os_status_goal_usage_policy_tests.rs"]
mod tests;
