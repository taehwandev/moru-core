//! Owner: Goal rollout usage; allowed imports: std, libc, serde_json, Python JSON numbers and report ratios.
//! Forbidden imports: providers, Spill, lifecycle writes.
//! Callers/tests: agent-os-status.py and test_agent_goal_usage.py.
//! Verification: local JSONL fixtures and rustfmt.

use crate::overhead_aggregate::OverheadAggregate;
use crate::python_json::{Number, PythonJson, Value as PythonValue};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, HashSet},
    fs::File,
    io::{self, BufRead, BufReader},
    path::Path,
};

#[derive(Default)]
struct Counts {
    records: u128,
    fresh: u128,
    cached: u128,
    cache_write: u128,
    output: u128,
}

#[derive(PartialEq)]
enum Cohort {
    Goal,
    Manual,
    Unknown,
}

#[derive(Default)]
struct Rollout {
    turns: BTreeMap<String, (Cohort, Counts)>,
    active: Option<String>,
    ordinals: HashSet<i128>,
    cumulative: u64,
    invalid: u64,
    duplicate: u64,
    orphan: u64,
    unkeyed: u64,
    without_totals: u64,
    superseded: u64,
}

pub(crate) fn read(path: &Path, work_type: &str) -> io::Result<Option<Value>> {
    use std::os::unix::fs::OpenOptionsExt;
    // Only replayable regular files may fall back after a native parse.
    let path = path.canonicalize()?;
    if path.starts_with("/dev") || path.starts_with("/proc") || !path.is_file() {
        return Ok(None);
    }
    let file = File::options()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_NOCTTY)
        .open(path)?;
    if !file.metadata()?.is_file() {
        return Ok(None);
    }
    read_stream(BufReader::new(file), work_type)
}

fn read_stream(mut input: impl BufRead, work_type: &str) -> io::Result<Option<Value>> {
    let mut rollout = Rollout::default();
    let mut line = Vec::new();
    let mut after_cr = false;
    loop {
        let bytes = input.fill_buf()?;
        if bytes.is_empty() {
            break;
        }
        // Match Python's universal newlines even across buffer boundaries.
        let mut start = 0;
        for (index, &byte) in bytes.iter().enumerate() {
            let paired = after_cr && byte == b'\n';
            after_cr = byte == b'\r';
            if after_cr || byte == b'\n' {
                if !paired {
                    line.extend_from_slice(&bytes[start..index]);
                    if !rollout.record(&String::from_utf8_lossy(&line)) {
                        return Ok(None);
                    }
                    line.clear();
                }
                start = index + 1;
            }
        }
        line.extend_from_slice(&bytes[start..]);
        let consumed = bytes.len();
        input.consume(consumed);
    }
    if !line.is_empty() && !rollout.record(&String::from_utf8_lossy(&line)) {
        return Ok(None);
    }
    Ok(rollout.report(work_type))
}

#[cfg(test)]
mod newline_tests {
    use super::*;

    #[test]
    fn split_crlf_and_empty_records_match_lf() {
        let stream = "{}\r\n{}\r\r{}\n한글";
        for size in 1..=stream.len() {
            let input = BufReader::with_capacity(size, stream.as_bytes());
            let report = read_stream(input, "test").unwrap().unwrap();
            assert_eq!(report["coverage"]["invalidLines"], 2);
        }
        assert!(read_stream(&b"{}\rNaN\r"[..], "test").unwrap().is_none());
    }
}

// Serde can represent integer -0 and integers beyond i64/u64 as floats.
// Recover their original JSON type before using them as deduplication keys.
fn ordinal_key(line: &str, value: &Value) -> Option<Option<i128>> {
    if value.is_f64() {
        let parsed = PythonJson::parse(line)?;
        return match &parsed["ordinal"] {
            PythonValue::Number(Number::Integer(raw)) => Some(Some(raw.parse().ok()?)),
            PythonValue::Number(Number::Float(_)) => Some(None),
            _ => None,
        };
    }
    Some(
        value
            .as_i64()
            .map(i128::from)
            .or_else(|| value.as_u64().map(i128::from)),
    )
}

impl Rollout {
    fn record(&mut self, line: &str) -> bool {
        let entry = match serde_json::from_str::<Value>(line) {
            Ok(value) => value,
            Err(error) => {
                let reason = error.to_string();
                if [
                    "recursion limit",
                    "surrogate",
                    "unicode",
                    "number out of range",
                ]
                .iter()
                .any(|part| reason.contains(part))
                    || line.contains("NaN")
                    || line.contains("Infinity")
                {
                    return false;
                }
                self.invalid += 1;
                self.active = None;
                return true;
            }
        };
        if entry["type"] != "event_msg" {
            return true;
        }
        let event = &entry["payload"];
        let kind = event["type"].as_str().unwrap_or_default();
        let Some(ordinal) = ordinal_key(line, &entry["ordinal"]) else {
            return false;
        };
        let info = &event["info"];
        let last = &info["last_token_usage"];
        if [
            &last["input_tokens"],
            &last["output_tokens"],
            &last["cached_input_tokens"],
            &last["cache_write_input_tokens"],
            &info["total_token_usage"]["total_tokens"],
        ]
        .into_iter()
        .any(|value| {
            value
                .as_f64()
                .is_some_and(|n| value.is_f64() && n.abs() >= u64::MAX as f64)
        }) {
            return false;
        }
        if ordinal.is_some_and(|key| !self.ordinals.insert(key)) {
            self.duplicate += u64::from(kind == "token_count");
            return true;
        }
        let turn_id = event["turn_id"].as_str();
        match kind {
            "task_started" => {
                if let Some(id) = turn_id.filter(|id| !id.is_empty()) {
                    self.start_turn(id, &event["turn_attribution"]);
                }
            }
            "task_complete" | "turn_aborted"
                if turn_id.is_some() && turn_id == self.active.as_deref() =>
            {
                self.active = None;
            }
            "token_count" => self.usage(&event["info"], ordinal.is_some()),
            _ => {}
        }
        true
    }

    fn start_turn(&mut self, id: &str, attribution: &Value) {
        if self.turns.contains_key(id) {
            return;
        }
        let cohort = match (
            attribution["turn_id"].as_str() == Some(id),
            attribution["turn_trigger"].as_str(),
        ) {
            (true, Some("goal")) => Cohort::Goal,
            (true, Some("user")) => Cohort::Manual,
            _ => Cohort::Unknown,
        };
        self.superseded += u64::from(self.active.is_some());
        self.active = Some(id.to_owned());
        self.turns
            .insert(id.to_owned(), (cohort, Counts::default()));
    }

    fn usage(&mut self, info: &Value, keyed: bool) {
        let last = &info["last_token_usage"];
        let input = last["input_tokens"].as_u64().unwrap_or_default();
        let output = last["output_tokens"].as_u64().unwrap_or_default();
        if input == 0 && output == 0 {
            return;
        }
        if !keyed {
            self.unkeyed += 1;
            return;
        }
        let total = info["total_token_usage"]["total_tokens"]
            .as_u64()
            .unwrap_or_default();
        if total != 0 && total == self.cumulative {
            self.duplicate += 1;
            return;
        }
        if total == 0 {
            self.without_totals += 1;
        } else {
            self.cumulative = total;
        }
        let Some((_, counts)) = self.active.as_ref().and_then(|id| self.turns.get_mut(id)) else {
            self.orphan += 1;
            return;
        };
        let cached = input.min(last["cached_input_tokens"].as_u64().unwrap_or_default());
        counts.records += 1;
        counts.fresh += u128::from(input - cached);
        counts.cached += u128::from(cached);
        counts.cache_write += u128::from(
            last["cache_write_input_tokens"]
                .as_u64()
                .unwrap_or_default(),
        );
        counts.output += u128::from(output);
    }

    fn report(&self, work_type: &str) -> Option<Value> {
        let cohort = |name| {
            self.turns
                .values()
                .filter_map(move |(kind, counts)| (*kind == name).then_some(counts))
        };
        let goal: Vec<_> = cohort(Cohort::Goal).collect();
        // Each usage record consumes at least one input byte, so record
        // counts fit the file length. Only goal tokens reach the output.
        let mut cost = 0u128;
        let mut cached = 0u128;
        let mut writes = 0u128;
        for counts in &goal {
            cost += counts.fresh + counts.output;
            cached += counts.cached;
            writes += counts.cache_write;
            if cost.max(cached).max(writes) > u128::from(u64::MAX) {
                return None;
            }
        }
        Some(json!({
            "schemaVersion": 1,
            "workType": work_type,
            "goal": summarize(&goal),
            "coverage": {
                "invalidLines": self.invalid,
                "duplicateRecords": self.duplicate,
                "orphanUsageRecords": self.orphan,
                "unkeyedUsageRecords": self.unkeyed,
                "usageWithoutTotals": self.without_totals,
                "supersededTurns": self.superseded,
                "openTurns": u8::from(self.active.is_some()),
                "manualTurns": cohort(Cohort::Manual).count(),
                "manualUsageRecords": cohort(Cohort::Manual).map(|c| c.records).sum::<u128>(),
                "unknownTurns": cohort(Cohort::Unknown).count(),
                "unknownUsageRecords": cohort(Cohort::Unknown).map(|c| c.records).sum::<u128>(),
            },
        }))
    }
}

fn summarize(turns: &[&Counts]) -> Value {
    let mut cost: Vec<_> = turns.iter().map(|c| c.fresh + c.output).collect();
    let mut calls: Vec<_> = turns.iter().map(|c| c.records).collect();
    cost.sort_unstable();
    calls.sort_unstable();
    let top = cost.len().div_ceil(10);
    let total: u128 = cost.iter().sum();
    json!({
        "turns": turns.len(),
        "zeroUsageRecordTurns": calls.iter().take_while(|&&n| n == 0).count(),
        "usageRecords": calls.iter().sum::<u128>(),
        "freshInput": turns.iter().map(|c| c.fresh).sum::<u128>(),
        "cachedInput": turns.iter().map(|c| c.cached).sum::<u128>(),
        "cacheWriteInput": turns.iter().map(|c| c.cache_write).sum::<u128>(),
        "output": turns.iter().map(|c| c.output).sum::<u128>(),
        "freshInputPlusOutputMedian": median(&cost),
        "freshInputPlusOutputP90": p90(&cost),
        "usageRecordsMedian": median(&calls),
        "usageRecordsP90": p90(&calls),
        "topDecileTokenShare": (total != 0).then(|| {
            // Rollout::report bounds the combined fresh and output cost.
            let largest = cost.iter().rev().take(top).sum::<u128>();
            OverheadAggregate::integer_ratio(largest as i128, total as i128)
        }),
    })
}

fn median(sorted: &[u128]) -> Value {
    let mid = sorted.len() / 2;
    match sorted.get(mid) {
        None => Value::Null,
        Some(&value) if sorted.len() % 2 == 0 => json!((sorted[mid - 1] + value) as f64 / 2.0),
        Some(&value) => json!(value),
    }
}

fn p90(sorted: &[u128]) -> Option<u128> {
    (!sorted.is_empty()).then(|| sorted[(sorted.len() as f64 * 0.9).ceil() as usize - 1])
}

#[cfg(test)]
mod ordinal_tests {
    use super::*;

    #[test]
    fn only_emitted_token_totals_limit_the_report() {
        let mut rollout = Rollout::default();
        let limit = u128::from(u64::MAX);
        rollout.turns.insert(
            "m".into(),
            (
                Cohort::Manual,
                Counts {
                    fresh: limit + 1,
                    records: 2,
                    ..Counts::default()
                },
            ),
        );
        rollout.turns.insert(
            "g".into(),
            (
                Cohort::Goal,
                Counts {
                    fresh: limit,
                    cached: limit,
                    cache_write: limit,
                    records: 2,
                    output: 0,
                },
            ),
        );
        let report = rollout.report("test").unwrap();
        assert_eq!(report["goal"]["freshInput"].as_u64(), Some(u64::MAX));
        assert_eq!(report["coverage"]["manualUsageRecords"], 2);
        rollout.turns.get_mut("g").unwrap().1.output = 1;
        assert!(rollout.report("test").is_none());
    }

    #[test]
    fn token_share_rounds_once_and_omits_empty_costs() {
        let high = Counts {
            fresh: (1 << 53) + 1,
            ..Counts::default()
        };
        let low = Counts {
            output: 1,
            ..Counts::default()
        };
        let report = summarize(&[&high, &low]);
        assert_eq!(
            report["topDecileTokenShare"].as_f64(),
            Some(0.9999999999999999)
        );
        assert!(summarize(&[&Counts::default()])["topDecileTokenShare"].is_null());
    }

    #[test]
    fn distinguishes_integer_keys_from_json_floats() {
        let key = |raw: &str| {
            let line = format!(r#"{{"ordinal":{raw}}}"#);
            ordinal_key(
                &line,
                &serde_json::from_str::<Value>(&line).unwrap()["ordinal"],
            )
        };
        assert_eq!(key("-0"), Some(Some(0)));
        assert_eq!(key("-0.0"), Some(None));
        assert_eq!(key("1e25"), Some(None));
        assert_eq!(
            key("-9223372036854775809"),
            Some(Some(-9223372036854775809))
        );
        assert_eq!(key("18446744073709551616"), Some(Some(1_i128 << 64)));
        assert_eq!(key(&u128::MAX.to_string()), None);
    }
}
