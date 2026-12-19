//! owner: efficiency trend grouping and summaries; allowed: typed metrics, JSON, exact mean;
//! forbidden: database reads, filesystem access, clocks, session IDs and state changes;
//! callers/tests: status trend report and synthetic Python/Rust parity.
use crate::{overhead_aggregate::OverheadAggregate, python_mean::PythonMean};
use serde_json::{json, Map, Value};
use std::collections::BTreeMap;

#[path = "status_trend_report.rs"]
mod report;

const COHORT: &[&str; 4] = &["runtime", "model", "reasoning_effort", "same_work_mode"];
const ROUTE: &[&str; 2] = &["route", "same_work_mode"];
const PERIOD: &[&str; 5] = &[
    "period_bucket",
    "runtime",
    "model",
    "reasoning_effort",
    "same_work_mode",
];

pub(super) struct StatusTrends;

struct Metric<'a> {
    row: &'a Value,
    turns: i64,
    weighted_m: f64,
    reasoning: i64,
    docs: i64,
    reused: i64,
    completed: bool,
}

impl<'a> Metric<'a> {
    fn read(row: &'a Value) -> Option<Self> {
        let turns = row.get("turns")?.as_i64()?;
        let weighted_m = row.get("weighted_tokens")?.as_f64()? / 1_000_000.0;
        if turns <= 0 || !weighted_m.is_finite() {
            return None;
        }
        Some(Self {
            row,
            turns,
            weighted_m,
            reasoning: row.get("reasoning_tokens")?.as_i64()?,
            docs: row.get("required_docs_count")?.as_i64()?,
            reused: row.get("reused_gate_count")?.as_i64()?,
            completed: row.get("state")?.as_str()? == "completed",
        })
    }
}

impl StatusTrends {
    pub(super) fn report(request: &Value) -> Option<Value> {
        report::assemble(request)
    }

    pub(super) fn summarize(request: &Value) -> Option<Value> {
        let metrics = request
            .get("matched")?
            .as_array()?
            .iter()
            .map(Metric::read)
            .collect::<Option<Vec<_>>>()?;
        Self::groups(&metrics)
    }

    fn groups(metrics: &[Metric<'_>]) -> Option<Value> {
        let mut result = Map::new();
        result.insert(
            "cohorts".into(),
            Value::Array(Self::group(metrics, COHORT, false)?),
        );
        result.insert(
            "route_cohorts".into(),
            Value::Array(Self::group(metrics, ROUTE, false)?),
        );
        result.insert(
            "period_trends".into(),
            Value::Array(Self::group(metrics, PERIOD, true)?),
        );
        Some(Value::Object(result))
    }

    fn group<const N: usize>(
        metrics: &[Metric<'_>],
        labels: &[&str; N],
        chronological: bool,
    ) -> Option<Vec<Value>> {
        let mut groups = BTreeMap::<[&str; N], (usize, Vec<&Metric<'_>>)>::new();
        for (index, metric) in metrics.iter().enumerate() {
            let mut key = [""; N];
            for (field, name) in key.iter_mut().zip(labels) {
                *field = metric.row.get(*name)?.as_str()?;
            }
            // Keep the original position for ties within the same period.
            let (_, rows) = groups.entry(key).or_insert_with(|| (index, Vec::new()));
            rows.push(metric);
        }
        let mut groups: Vec<_> = groups.into_iter().collect();
        groups.sort_by(|(left, (first_a, a)), (right, (first_b, b))| {
            if chronological {
                left[0]
                    .cmp(right[0])
                    .then_with(|| b.len().cmp(&a.len()))
                    .then_with(|| first_a.cmp(first_b))
            } else {
                b.len().cmp(&a.len()).then_with(|| left.cmp(right))
            }
        });
        groups
            .into_iter()
            .map(|(key, (_, rows))| {
                let mut summary = Self::summary(&rows)?;
                for (label, value) in labels.iter().zip(key) {
                    let name = if *label == "period_bucket" {
                        "period"
                    } else {
                        label
                    };
                    summary.insert(name.to_string(), json!(value));
                }
                Some(Value::Object(summary))
            })
            .collect()
    }

    fn summary(rows: &[&Metric<'_>]) -> Option<Map<String, Value>> {
        let (mut total_turns, mut reasoning, mut docs, mut reused) = (0i128, 0i128, 0i128, 0i128);
        let mut completed = 0usize;
        for row in rows {
            total_turns = total_turns.checked_add(i128::from(row.turns))?;
            reasoning = reasoning.checked_add(i128::from(row.reasoning))?;
            docs = docs.checked_add(i128::from(row.docs))?;
            reused = reused.checked_add(i128::from(row.reused))?;
            completed += usize::from(row.completed);
        }
        let turns = Self::measure(rows.iter().map(|row| row.turns as f64), 1)?;
        let weighted = Self::measure(rows.iter().map(|row| row.weighted_m), 3)?;
        let value = json!({
            "run_count": rows.len(),
            "completed_runs": completed,
            "turns_p50": turns[0], "turns_p90": turns[1], "turns_mean": turns[2],
            "weighted_tokens_m_p50": weighted[0], "weighted_tokens_m_p90": weighted[1],
            "weighted_tokens_m_mean": weighted[2],
            "avg_required_docs": Self::integer_mean(docs, rows.len())?,
            "avg_reused_gates": Self::integer_mean(reused, rows.len())?,
            "reasoning_tokens_per_turn": Self::rounded(Self::ratio(reasoning, total_turns), 1)?,
        });
        match value {
            Value::Object(map) => Some(map),
            _ => None,
        }
    }

    fn measure(values: impl Iterator<Item = f64>, digits: usize) -> Option<[f64; 3]> {
        let mut values: Vec<_> = values.collect();
        values.sort_by(|left, right| left.partial_cmp(right).unwrap());
        let length = values.len();
        let middle = length / 2;
        let median = if length % 2 == 0 {
            (values[middle - 1] + values[middle]) / 2.0
        } else {
            values[middle]
        };
        let rank = (((length - 1) as f64) * 0.9).round_ties_even() as usize;
        Some([
            Self::rounded(median, digits)?,
            Self::rounded(values[rank], digits)?,
            Self::rounded(PythonMean::calculate(&values)?, digits)?,
        ])
    }

    fn integer_mean(total: i128, length: usize) -> Option<Value> {
        let length = i128::try_from(length).ok()?;
        if length == 0 {
            return None;
        }
        if total % length == 0 {
            return Some(json!(i64::try_from(total / length).ok()?));
        }
        Some(json!(Self::rounded(Self::ratio(total, length), 2)?))
    }

    fn ratio(total: i128, divisor: i128) -> f64 {
        if total.unsigned_abs() <= (1 << 53) && divisor <= (1 << 53) {
            total as f64 / divisor as f64
        } else {
            OverheadAggregate::integer_ratio(total, divisor)
        }
    }

    fn rounded(value: f64, digits: usize) -> Option<f64> {
        value.is_finite().then_some(())?;
        format!("{value:.digits$}").parse().ok()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tied_periods_keep_encounter_order_and_require_complete_keys() {
        let row = |model| {
            json!({
                "period_bucket": "2026-10", "runtime":"codex", "model": model,
                "reasoning_effort":"high", "same_work_mode":"fresh", "route":"fix",
                "turns":1, "weighted_tokens":1, "reasoning_tokens":0, "state":"completed",
                "required_docs_count":1, "reused_gate_count":0
            })
        };
        let mut request = json!({"matched":[row("z"), row("a"), row("a"), row("z")]});
        let result = StatusTrends::summarize(&request).unwrap();
        assert_eq!(result["cohorts"][0]["model"], "a");
        assert_eq!(result["period_trends"][0]["model"], "z");
        assert_eq!(result["route_cohorts"][0]["run_count"], 4);
        request["matched"][3]["required_docs_count"] = json!(4);
        request["matched"][3]["state"] = json!("paused");
        let mixed = StatusTrends::summarize(&request).unwrap();
        assert_eq!(mixed["route_cohorts"][0]["completed_runs"], 3);
        assert_eq!(mixed["route_cohorts"][0]["avg_required_docs"], 1.75);
        request["matched"][3]["route"] = json!(false);
        assert!(StatusTrends::summarize(&request).is_none());
    }

    #[test]
    fn large_counters_round_once_and_integral_means_stay_integers() {
        let n = (1i128 << 53) + 1;
        assert_eq!(StatusTrends::ratio(n, 3), 3002399751580331.0);
        assert_ne!(StatusTrends::ratio(n, 3), n as f64 / 3.0);
        assert_eq!(
            StatusTrends::integer_mean(i128::from(i64::MAX) * 2, 2),
            Some(json!(i64::MAX))
        );
        assert!(StatusTrends::integer_mean(0, 0).is_none());
    }
}
