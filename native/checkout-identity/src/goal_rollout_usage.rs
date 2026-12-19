//! Owner: Goal rollout usage; allowed imports: std, libc, serde_json, Python JSON numbers and report ratios.
//! Forbidden imports: providers, Spill, lifecycle writes.
//! Callers/tests: agent-os-status.py and test_agent_goal_usage.py.
//! Verification: local JSONL fixtures and rustfmt.

use crate::overhead_aggregate::OverheadAggregate;
use crate::python_json::{Number, ParseOutcome, PythonJson, Value as PythonValue};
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
    wide_ordinals: HashSet<String>,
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
        assert!(read_stream(&b"{}\rNaN\r"[..], "test").unwrap().is_some());
    }
}

// Python accepts only nonnegative integers here, excluding booleans and floats.
fn tokens(value: &PythonValue) -> Option<u64> {
    match value {
        PythonValue::Number(Number::Integer(raw)) if !raw.starts_with('-') => raw.parse().ok(),
        _ => Some(0),
    }
}

impl Rollout {
    fn record(&mut self, line: &str) -> bool {
        let entry = match PythonJson::parse_outcome(line) {
            ParseOutcome::Value(value) => value,
            ParseOutcome::Unsupported => return false,
            ParseOutcome::Invalid => {
                self.invalid += 1;
                self.active = None;
                return true;
            }
        };
        if entry["type"].as_str() != Some("event_msg") {
            return true;
        }
        let event = &entry["payload"];
        let kind = event["type"].as_str().unwrap_or_default();
        let ordinal = match &entry["ordinal"] {
            // JSON integers have a unique decimal spelling except for -0, which
            // fits the ordinary numeric set. Allocate only for wider identifiers.
            PythonValue::Number(Number::Integer(raw)) => Some(match raw.parse::<i128>() {
                Ok(key) => self.ordinals.insert(key),
                Err(_) => self.wide_ordinals.insert(raw.clone()),
            }),
            _ => None,
        };
        if ordinal == Some(false) {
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
            "token_count" => return self.usage(&event["info"], ordinal.is_some()).is_some(),
            _ => {}
        }
        true
    }

    fn start_turn(&mut self, id: &str, attribution: &PythonValue) {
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

    fn usage(&mut self, info: &PythonValue, keyed: bool) -> Option<()> {
        let last = &info["last_token_usage"];
        let input = tokens(&last["input_tokens"])?;
        let output = tokens(&last["output_tokens"])?;
        if input == 0 && output == 0 {
            return Some(());
        }
        if !keyed {
            self.unkeyed += 1;
            return Some(());
        }
        let total = tokens(&info["total_token_usage"]["total_tokens"])?;
        if total != 0 && total == self.cumulative {
            self.duplicate += 1;
            return Some(());
        }
        if total == 0 {
            self.without_totals += 1;
        } else {
            self.cumulative = total;
        }
        let Some((_, counts)) = self.active.as_ref().and_then(|id| self.turns.get_mut(id)) else {
            self.orphan += 1;
            return Some(());
        };
        let cached = input.min(tokens(&last["cached_input_tokens"])?);
        counts.records += 1;
        counts.fresh += u128::from(input - cached);
        counts.cached += u128::from(cached);
        counts.cache_write += u128::from(tokens(&last["cache_write_input_tokens"])?);
        counts.output += u128::from(output);
        Some(())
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
    fn accepts_nonfinite_metadata_but_refuses_unrepresentable_token_counts() {
        let mut rollout = Rollout::default();
        assert!(rollout
            .record(r#"{"type":"event_msg","payload":{"type":"task_started","turn_id":"t"}}"#));
        assert!(rollout.record(r#"{"extra":NaN,"more":Infinity}"#));
        assert_eq!(rollout.active.as_deref(), Some("t"));
        assert_eq!(rollout.invalid, 0);
        for raw in ["false", "-1", "1e400", "NaN", "Infinity", "2.0"] {
            assert_eq!(tokens(&PythonJson::parse(raw).unwrap()), Some(0));
        }
        assert!(!rollout.record(r#"{"type":"event_msg","ordinal":2,"payload":{"type":"token_count","info":{"last_token_usage":{"input_tokens":18446744073709551616}}}}"#));
    }

    #[test]
    fn distinguishes_integer_keys_from_json_floats() {
        let mut rollout = Rollout::default();
        let wide = "9".repeat(640);
        for raw in [
            "-0",
            "0",
            "-0.0",
            "1e25",
            "-9223372036854775809",
            "18446744073709551616",
            &wide,
            &wide,
            &format!("-{wide}"),
        ] {
            let line = format!(
                r#"{{"type":"event_msg","ordinal":{raw},"payload":{{"type":"token_count"}}}}"#
            );
            assert!(rollout.record(&line));
        }
        assert_eq!(rollout.ordinals.len(), 3);
        assert_eq!(rollout.wide_ordinals.len(), 2);
        assert_eq!(rollout.duplicate, 2);
    }
}
