//! Owner: Goal rollout usage; allowed imports: std, libc, serde_json, Python JSON numbers and report ratios.
//! Forbidden imports: providers, Spill, lifecycle writes.
//! Callers/tests: agent-os-status.py and test_agent_goal_usage.py.
//! Verification: local JSONL fixtures and rustfmt.

use crate::overhead_aggregate::OverheadAggregate;
use crate::python_json::{Number, ParseOutcome, PythonJson, Value as PythonValue};
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    fs::File,
    io::{self, BufRead, BufReader},
    path::Path,
    rc::Rc,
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
    turns: HashSet<Rc<str>>,
    active: Option<(Rc<str>, Cohort)>,
    goals: Vec<Counts>,
    manual_turns: u64,
    manual_records: u64,
    unknown_turns: u64,
    unknown_records: u64,
    ordinals: HashSet<i128>,
    wide_ordinals: HashSet<String>,
    cumulative: String,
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
                    let fragment = &bytes[start..index];
                    let record = if line.is_empty() {
                        fragment
                    } else {
                        line.extend_from_slice(fragment);
                        line.as_slice()
                    };
                    if !rollout.record(&String::from_utf8_lossy(record)) {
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
    fn complete_and_fragmented_records_have_identical_coverage() {
        let stream = b"{}\r\n{\"name\":\"\xed\x95\x9c\"}\n\xff\r{}\r\n{}\n{}";
        let expected = read_stream(&stream[..], "test").unwrap().unwrap();
        assert_eq!(expected["coverage"]["invalidLines"], 1);
        for capacity in 1..=stream.len() {
            let input = BufReader::with_capacity(capacity, &stream[..]);
            assert_eq!(read_stream(input, "test").unwrap().unwrap(), expected);
        }
    }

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
fn tokens(value: &PythonValue) -> Option<u128> {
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
                if turn_id.is_some()
                    && turn_id == self.active.as_ref().map(|(id, _)| id.as_ref()) =>
            {
                self.active = None;
            }
            "token_count" => return self.usage(&event["info"], ordinal.is_some()).is_some(),
            _ => {}
        }
        true
    }

    fn start_turn(&mut self, id: &str, attribution: &PythonValue) {
        if self.turns.contains(id) {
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
        match cohort {
            Cohort::Goal => self.goals.push(Counts::default()),
            Cohort::Manual => self.manual_turns += 1,
            Cohort::Unknown => self.unknown_turns += 1,
        }
        let id = Rc::<str>::from(id);
        self.turns.insert(Rc::clone(&id));
        self.active = Some((id, cohort));
    }

    fn usage(&mut self, info: &PythonValue, keyed: bool) -> Option<()> {
        let last = &info["last_token_usage"];
        // None denotes a positive integer beyond u128. It is still evidence
        // of usage for records that contribute only to coverage.
        let input = tokens(&last["input_tokens"]);
        let output = tokens(&last["output_tokens"]);
        if input == Some(0) && output == Some(0) {
            return Some(());
        }
        if !keyed {
            self.unkeyed += 1;
            return Some(());
        }
        // Cumulative totals are equality keys only. Positive JSON integers
        // have one decimal spelling, including those wider than output fields.
        match &info["total_token_usage"]["total_tokens"] {
            PythonValue::Number(Number::Integer(raw)) if !raw.starts_with('-') && raw != "0" => {
                if raw == &self.cumulative {
                    self.duplicate += 1;
                    return Some(());
                }
                self.cumulative.clone_from(raw);
            }
            _ => self.without_totals += 1,
        }
        // A repeated start never reopens a turn. The only active goal
        // therefore owns the final row, even across duplicate starts.
        match &self.active {
            Some((_, Cohort::Goal)) => {}
            Some((_, Cohort::Manual)) => {
                self.manual_records += 1;
                return Some(());
            }
            Some((_, Cohort::Unknown)) => {
                self.unknown_records += 1;
                return Some(());
            }
            None => {
                self.orphan += 1;
                return Some(());
            }
        }
        let (input, output) = (input?, output?);
        let cache_write = tokens(&last["cache_write_input_tokens"])?;
        // An overflowing positive integer is necessarily above the input cap.
        let cached = input.min(tokens(&last["cached_input_tokens"]).unwrap_or(input));
        let fresh = input - cached;
        if fresh.max(cached).max(output).max(cache_write) > u128::from(u64::MAX) {
            return None;
        }
        let counts = self.goals.last_mut()?;
        counts.records += 1;
        counts.fresh += fresh;
        counts.cached += cached;
        counts.cache_write += cache_write;
        counts.output += output;
        Some(())
    }

    fn report(&self, work_type: &str) -> Option<Value> {
        let goal = summarize(&self.goals)?;
        Some(json!({
            "schemaVersion": 1,
            "workType": work_type,
            "goal": goal,
            "coverage": {
                "invalidLines": self.invalid,
                "duplicateRecords": self.duplicate,
                "orphanUsageRecords": self.orphan,
                "unkeyedUsageRecords": self.unkeyed,
                "usageWithoutTotals": self.without_totals,
                "supersededTurns": self.superseded,
                "openTurns": u8::from(self.active.is_some()),
                "manualTurns": self.manual_turns,
                "manualUsageRecords": self.manual_records,
                "unknownTurns": self.unknown_turns,
                "unknownUsageRecords": self.unknown_records,
            },
        }))
    }
}

fn summarize(turns: &[Counts]) -> Option<Value> {
    let mut sums = Counts::default();
    let mut cost = Vec::with_capacity(turns.len());
    let mut calls = Vec::with_capacity(turns.len());
    let mut empty = 0usize;
    for turn in turns {
        sums.records += turn.records;
        sums.fresh += turn.fresh;
        sums.cached += turn.cached;
        sums.cache_write += turn.cache_write;
        sums.output += turn.output;
        // Only goal tokens reach the output. Bound the combined cost
        // independently of the cached and cache-write columns.
        if (sums.fresh + sums.output)
            .max(sums.cached)
            .max(sums.cache_write)
            > u128::from(u64::MAX)
        {
            return None;
        }
        empty += usize::from(turn.records == 0);
        cost.push(turn.fresh + turn.output);
        calls.push(turn.records);
    }
    let (cost_median, cost_p90) = ranks(&mut cost)?;
    let (calls_median, calls_p90) = ranks(&mut calls)?;
    let top = cost.len().div_ceil(10);
    let total = sums.fresh + sums.output;
    Some(json!({
        "turns": turns.len(),
        "zeroUsageRecordTurns": empty,
        "usageRecords": sums.records,
        "freshInput": sums.fresh,
        "cachedInput": sums.cached,
        "cacheWriteInput": sums.cache_write,
        "output": sums.output,
        "freshInputPlusOutputMedian": cost_median,
        "freshInputPlusOutputP90": cost_p90,
        "usageRecordsMedian": calls_median,
        "usageRecordsP90": calls_p90,
        "topDecileTokenShare": (total != 0).then(|| {
            let largest = cost.iter().rev().take(top).sum::<u128>();
            OverheadAggregate::integer_ratio(largest as i128, total as i128)
        }),
    }))
}

// The final partition puts the top ceil(n/10) values in the suffix.
fn ranks(samples: &mut [u128]) -> Option<(Value, Option<u128>)> {
    let n = samples.len();
    if n == 0 {
        return Some((Value::Null, None));
    }
    let mid = n / 2;
    let (lower, center, _) = samples.select_nth_unstable(mid);
    let median = if n % 2 == 0 {
        json!((*lower.iter().max()? + *center) as f64 / 2.0)
    } else {
        json!(*center)
    };
    let rank = ((n as f64 * 0.9).ceil() as usize).checked_sub(1)?;
    // With exact tenths P90 is the first included or last excluded
    // element. Decline if floating rank arithmetic ever breaks this invariant.
    let boundary = n - n.div_ceil(10);
    if !(boundary == rank || boundary == rank + 1) || rank >= n {
        return None;
    }
    let (_, p90, _) = samples[mid..].select_nth_unstable(rank.checked_sub(mid)?);
    Some((median, Some(*p90)))
}

#[cfg(test)]
mod ordinal_tests {
    use super::*;

    #[test]
    fn repeated_start_does_not_redirect_usage() {
        let mut rollout = Rollout::default();
        for line in [
            r#"{"type":"event_msg","payload":{"type":"task_started","turn_id":"a"}}"#,
            r#"{"type":"event_msg","payload":{"type":"task_started","turn_id":"b","turn_attribution":{"turn_id":"b","turn_trigger":"goal"}}}"#,
            r#"{"type":"event_msg","payload":{"type":"task_started","turn_id":"a"}}"#,
            r#"{"type":"event_msg","ordinal":4,"payload":{"type":"token_count","info":{"last_token_usage":{"output_tokens":1}}}}"#,
        ] {
            assert!(rollout.record(line));
        }
        let report = rollout.report("test").unwrap();
        assert_eq!(report["goal"]["usageRecords"], 1);
        assert_eq!(report["coverage"]["unknownUsageRecords"], 0);
        assert_eq!(rollout.superseded, 1);
    }

    #[test]
    fn cumulative_keys_are_exact_and_cache_never_exceeds_input() {
        let mut rollout = Rollout::default();
        rollout.start_turn(
            "t",
            &PythonJson::parse(r#"{"turn_id":"t","turn_trigger":"goal"}"#).unwrap(),
        );
        for total in [
            "18446744073709551616",
            "0",
            "-0",
            "18446744073709551616",
            "18446744073709551617",
        ] {
            let text = format!(
                r#"{{"last_token_usage":{{"input_tokens":5,"cached_input_tokens":18446744073709551616}},"total_token_usage":{{"total_tokens":{total}}}}}"#
            );
            rollout
                .usage(&PythonJson::parse(&text).unwrap(), true)
                .unwrap();
        }
        assert_eq!((rollout.duplicate, rollout.without_totals), (1, 2));
        assert_eq!((rollout.goals[0].cached, rollout.goals[0].fresh), (20, 0));
    }

    #[test]
    fn only_emitted_token_totals_limit_the_report() {
        let mut rollout = Rollout::default();
        let limit = u128::from(u64::MAX);
        rollout.manual_turns = 1;
        rollout.manual_records = 2;
        rollout.goals.push(Counts {
            fresh: limit,
            cached: limit,
            cache_write: limit,
            records: 2,
            output: 0,
        });
        let report = rollout.report("test").unwrap();
        assert_eq!(report["goal"]["freshInput"].as_u64(), Some(u64::MAX));
        assert_eq!(report["coverage"]["manualUsageRecords"], 2);
        rollout.goals.push(Counts::default());
        assert_eq!(
            rollout.report("test").unwrap()["goal"]["zeroUsageRecordTurns"],
            1
        );
        rollout.goals[1].output = 1;
        assert!(rollout.report("test").is_none());
    }

    #[test]
    fn ranks_keep_top_suffix_for_ties_and_decile_boundaries() {
        for n in 1usize..=128 {
            let mut values: Vec<_> = (0..n).map(|i| ((i * 17) % 23) as u128).collect();
            let mut ordered = values.clone();
            ordered.sort_unstable();
            let (median, p90) = ranks(&mut values).unwrap();
            assert_eq!(
                median.as_f64(),
                Some((ordered[n / 2] + ordered[(n - 1) / 2]) as f64 / 2.0)
            );
            assert_eq!(p90, Some(ordered[(n * 9).div_ceil(10) - 1]));
            let from = n - n.div_ceil(10);
            assert_eq!(
                values[from..].iter().sum::<u128>(),
                ordered[from..].iter().sum::<u128>()
            );
        }
        assert_eq!(ranks(&mut []), Some((Value::Null, None)));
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
        let report = summarize(&[high, low]).unwrap();
        assert_eq!(
            report["topDecileTokenShare"].as_f64(),
            Some(0.9999999999999999)
        );
        assert!(summarize(&[Counts::default()]).unwrap()["topDecileTokenShare"].is_null());
    }

    #[test]
    fn accepts_nonfinite_metadata_but_refuses_unrepresentable_token_counts() {
        let mut rollout = Rollout::default();
        assert!(rollout
            .record(r#"{"type":"event_msg","payload":{"type":"task_started","turn_id":"t"}}"#));
        assert!(rollout.record(r#"{"extra":NaN,"more":Infinity}"#));
        assert_eq!(
            rollout.active.as_ref().map(|(id, _)| id.as_ref()),
            Some("t")
        );
        assert_eq!(rollout.invalid, 0);
        for raw in ["false", "-1", "1e400", "NaN", "Infinity", "2.0"] {
            assert_eq!(tokens(&PythonJson::parse(raw).unwrap()), Some(0));
        }
        assert!(rollout.record(r#"{"type":"event_msg","ordinal":2,"payload":{"type":"token_count","info":{"last_token_usage":{"input_tokens":340282366920938463463374607431768211456}}}}"#));
        assert_eq!(rollout.unknown_records, 1);
        rollout.start_turn(
            "goal",
            &PythonJson::parse(r#"{"turn_id":"goal","turn_trigger":"goal"}"#).unwrap(),
        );
        assert!(rollout.record(r#"{"type":"event_msg","ordinal":3,"payload":{"type":"token_count","info":{"last_token_usage":{"input_tokens":18446744073709551616,"cached_input_tokens":1}}}}"#));
        let report = rollout.report("test").unwrap();
        assert_eq!(report["goal"]["freshInput"].as_u64(), Some(u64::MAX));
        assert_eq!(report["goal"]["cachedInput"], 1);
        assert!(!rollout.record(r#"{"type":"event_msg","ordinal":4,"payload":{"type":"token_count","info":{"last_token_usage":{"input_tokens":18446744073709551616}}}}"#));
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
