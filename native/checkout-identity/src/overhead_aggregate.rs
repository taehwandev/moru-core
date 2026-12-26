//! owner: OverheadAggregate; allowed imports: pure stats, ordered JSON/std;
//! forbidden imports: transcript/file/state/provider I/O; callers/tests: OverheadProcess;
//! verification: group counts, exact statistics, stable Counter ties and refusal parity.
use super::overhead_stats::OverheadStats;
use crate::python_json::{Number, Object, PythonJson, Value};
use serde_json::Value as Json;
use std::{cmp::Reverse, collections::HashMap};

// Preserve Python Counter insertion order independently of hash iteration.
type Counts<'a> = HashMap<&'a str, (i64, usize)>;

pub(super) struct OverheadAggregate;
impl OverheadAggregate {
    const NUMERIC: [&'static str; 16] = [
        "assistant_turns",
        "user_prompts",
        "tool_calls",
        "lifecycle_total",
        "policy_notes",
        "hook_denials",
        "moru_hook_denials",
        "stop_hook_blocks",
        "guidance_reads",
        "guidance_bash_reads",
        "tok_total",
        "tok_output",
        "tok_cache_read",
        "tok_cache_create",
        "moru_injected_tokens_est",
        "moru_injected_events",
    ];
    pub(super) fn session_fields(row: &Json) -> Option<Value> {
        let mut fields = Object::new();
        for key in Self::NUMERIC.into_iter().chain(["tok_input"]) {
            fields.insert(
                key.into(),
                Self::exact_integer(i128::from(row[key].as_i64()?)),
            );
        }
        for key in ["tools", "lifecycle_calls"] {
            let mut counter = Object::new();
            for (name, count) in row[key].as_object()? {
                counter.insert(
                    name.clone(),
                    Self::exact_integer(i128::from(count.as_i64()?)),
                );
            }
            fields.insert(key.into(), Value::Object(counter));
        }
        fields.insert("moru_core".into(), Value::Bool(row["moru_core"].as_bool()?));
        Some(Value::Object(fields))
    }

    pub(super) fn analyze(payload: &Value) -> Option<Value> {
        Self::with_header(payload, Object::new()).map(Value::Object)
    }

    pub(super) fn with_header(payload: &Value, mut result: Object) -> Option<Object> {
        let rows = payload["sessions"].as_array()?;
        let mut core = Vec::new();
        let mut other = Vec::new();
        for row in rows {
            match row["moru_core"] {
                Value::Bool(true) => core.push(row),
                Value::Bool(false) => other.push(row),
                _ => return None,
            }
        }
        let mut hooks: Vec<_> = payload["hook_latency"].as_object()?.iter().collect();
        hooks.sort_unstable_by(|a, b| a.0.cmp(b.0));
        let mut latency = Object::new();
        for (key, samples) in hooks {
            latency.insert(key.clone(), OverheadStats::summarize(samples.as_array()?)?);
        }
        result.insert("all".into(), Self::aggregate(rows)?);
        result.insert("moru_core".into(), Self::group(&core)?);
        result.insert("other_projects".into(), Self::group(&other)?);
        result.insert(
            "moru_hook_latency_ms_from_transcripts".into(),
            Value::Object(latency),
        );
        Some(result)
    }
    pub(super) fn aggregate(rows: &[Value]) -> Option<Value> {
        Self::group(&rows.iter().collect::<Vec<_>>())
    }

    fn group(rows: &[&Value]) -> Option<Value> {
        let mut result = Object::new();
        result.insert(
            "sessions".into(),
            Value::Number(Number::Integer(rows.len().to_string())),
        );
        for field in Self::NUMERIC {
            let wide = field.starts_with("tok_");
            let numbers = rows
                .iter()
                .map(|row| {
                    let value = row.get(field)?;
                    if wide {
                        Self::token(value)
                    } else {
                        OverheadStats::integer(value).map(i128::from)
                    }
                })
                .collect::<Option<Vec<_>>>()?;
            result.insert(field.into(), Self::integer_summary(numbers, wide)?);
        }
        let mut tools = Counts::new();
        let mut lifecycle = Counts::new();
        for row in rows {
            Self::update(&mut tools, &row["tools"])?;
            Self::update(&mut lifecycle, &row["lifecycle_calls"])?;
        }
        let reads = tools.get("Read").map_or(0, |entry| entry.0);
        result.insert("tool_calls_by_name_total".into(), Self::common(tools, 25));
        result.insert(
            "lifecycle_calls_by_subcommand_total".into(),
            Self::common(lifecycle, usize::MAX),
        );
        let sessions_with_lifecycle_calls = rows
            .iter()
            .filter(|row| PythonJson::truthy(&row["lifecycle_total"]))
            .count();
        result.insert(
            "sessions_with_lifecycle_calls".into(),
            Value::Number(Number::Integer(sessions_with_lifecycle_calls.to_string())),
        );
        if !rows.is_empty() {
            result.insert(
                "lifecycle_share_of_tool_calls_pct".into(),
                Self::share(
                    Self::total(rows, "lifecycle_total")?,
                    i128::from(Self::total(rows, "tool_calls")?),
                )?,
            );
            result.insert(
                "guidance_read_share_of_reads_pct".into(),
                Self::share(Self::total(rows, "guidance_reads")?, i128::from(reads))?,
            );
            result.insert(
                "injected_tokens_vs_new_input_pct".into(),
                Self::input_share(rows)?,
            );
        }
        Some(Value::Object(result))
    }
    fn integer_summary(mut numbers: Vec<i128>, wide: bool) -> Option<Value> {
        let count = numbers.len() as i128;
        let mut summary = Object::new();
        summary.insert("n".into(), Self::exact_integer(count));
        if numbers.is_empty() {
            return Some(Value::Object(summary));
        }
        let sum = numbers.iter().sum::<i128>();
        let exact = sum.unsigned_abs() <= (1u128 << 53);
        if !wide && !exact {
            return None;
        }
        let mean = if sum % count == 0 {
            Self::exact_integer(sum / count)
        } else {
            OverheadStats::rounded(if exact {
                sum as f64 / count as f64
            } else {
                Self::integer_ratio(sum, count)
            })?
        };
        let mut percentile = |quantile: f64| {
            let position = (numbers.len() - 1) as f64 * quantile;
            let low = position as usize;
            let fraction = position - low as f64;
            let (_, pivot, right) = numbers.select_nth_unstable(low);
            if fraction == 0.0 {
                return OverheadStats::rounded(*pivot as f64);
            }
            // The least value in the upper partition is the next sorted rank.
            // Subtract in integer space before converting wide token counts.
            let delta = (*right.iter().min()? - *pivot) as f64;
            OverheadStats::rounded(*pivot as f64 + delta * fraction)
        };
        summary.insert("median".into(), percentile(0.5)?);
        summary.insert("p90".into(), percentile(0.9)?);
        summary.insert("mean".into(), mean);
        summary.insert("sum".into(), Self::exact_integer(sum));
        Some(Value::Object(summary))
    }
    fn token(value: &Value) -> Option<i128> {
        let Value::Number(Number::Integer(text)) = value else {
            return None;
        };
        // Session collection produces i64 counts. The wider accumulator holds
        // any sum of those counts in a vector, including mixed signs.
        text.parse::<i64>().ok().map(i128::from)
    }
    fn exact_integer(value: i128) -> Value {
        Value::Number(Number::Integer(value.to_string()))
    }
    fn input_share(rows: &[&Value]) -> Option<Value> {
        let numerator = Self::total(rows, "moru_injected_tokens_est")?;
        let denominator = rows.iter().try_fold(0i128, |sum, row| {
            Some(sum + Self::token(&row["tok_input"])? + Self::token(&row["tok_cache_create"])?)
        })?;
        Self::share(numerator, denominator)
    }
    /// Exact integer ratio for report inputs. The denominator must be nonzero.
    pub(super) fn integer_ratio(numerator: i128, denominator: i128) -> f64 {
        assert_ne!(denominator, 0);
        // Python's integer true division rounds the exact ratio to binary64
        // before decimal rounding. Casting both operands can round twice.
        let negative = (numerator < 0) != (denominator < 0);
        let mut num = numerator.unsigned_abs();
        let mut den = denominator.unsigned_abs();
        let mut exponent = 0;
        if num == 0 {
            return if negative { -0.0 } else { 0.0 };
        }
        while num < den {
            num *= 2;
            exponent -= 1;
        }
        while num / 2 >= den {
            den *= 2;
            exponent += 1;
        }
        let mut significand = 1u64;
        let mut remainder = num - den;
        for _ in 0..52 {
            significand <<= 1;
            let complement = den - remainder;
            if remainder >= complement {
                remainder -= complement;
                significand |= 1;
            } else {
                remainder *= 2;
            }
        }
        let complement = den - remainder;
        if remainder > complement || (remainder == complement && significand % 2 != 0) {
            significand += 1;
        }
        let quotient = significand as f64 * 2.0_f64.powi(exponent - 52);
        if negative {
            -quotient
        } else {
            quotient
        }
    }
    fn total(rows: &[&Value], field: &str) -> Option<i64> {
        rows.iter().try_fold(0i64, |sum, row| {
            sum.checked_add(OverheadStats::integer(row.get(field)?)?)
        })
    }
    fn share(numerator: i64, denominator: i128) -> Option<Value> {
        let numerator = i128::from(numerator) * 100;
        let denominator = if denominator == 0 { 1 } else { denominator };
        // Python divides the scaled integers before converting the result to
        // binary64. Only cast both operands when neither loses precision.
        let exact = 1u128 << 53;
        OverheadStats::rounded(
            if numerator.unsigned_abs() <= exact && denominator.unsigned_abs() <= exact {
                numerator as f64 / denominator as f64
            } else {
                Self::integer_ratio(numerator, denominator)
            },
        )
    }
    fn update<'a>(counter: &mut Counts<'a>, value: &'a Value) -> Option<()> {
        for (key, value) in value.as_object()?.iter() {
            let count = OverheadStats::integer(value)?;
            let position = counter.len();
            let entry = counter.entry(key.as_str()).or_insert((0, position));
            entry.0 = entry.0.checked_add(count)?;
        }
        Some(())
    }
    // First-seen position breaks count ties before the partition boundary.
    pub(super) fn rank_counts<T: Ord>(
        mut values: Vec<(Reverse<i64>, usize, T)>,
        limit: usize,
    ) -> Vec<(Reverse<i64>, usize, T)> {
        if values.len() > limit {
            values.select_nth_unstable(limit);
            values.truncate(limit);
        }
        values.sort_unstable();
        values
    }
    fn common(counter: Counts<'_>, limit: usize) -> Value {
        let values = counter
            .into_iter()
            .map(|(key, (count, position))| (Reverse(count), position, key))
            .collect();
        let mut result = Object::new();
        for (Reverse(count), _, key) in Self::rank_counts(values, limit) {
            result.insert(key.to_owned(), Self::exact_integer(i128::from(count)));
        }
        Value::Object(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn analysis_preserves_order_after_header_and_rejects_invalid_timings() {
        let payload =
            PythonJson::parse(r#"{"sessions":[],"hook_latency":{"z":[2],"a":[1]}}"#).unwrap();
        let mut header = Object::new();
        header.insert("window".into(), Value::Null);
        let report = OverheadAggregate::with_header(&payload, header).unwrap();
        assert_eq!(report.iter().next().unwrap().0, "window");
        let latency = report
            .get("moru_hook_latency_ms_from_transcripts")
            .unwrap()
            .as_object()
            .unwrap();
        assert_eq!(
            latency.iter().map(|(k, _)| k.as_str()).collect::<Vec<_>>(),
            ["a", "z"]
        );
        let bad = PythonJson::parse(r#"{"sessions":[],"hook_latency":{"a":false}}"#).unwrap();
        assert!(OverheadAggregate::with_header(&bad, Object::new()).is_none());
    }

    #[test]
    fn partitions_require_boolean_membership_and_accept_empty_groups() {
        let empty = PythonJson::parse(r#"{"sessions":[],"hook_latency":{}}"#).unwrap();
        let report = OverheadAggregate::analyze(&empty).unwrap();
        for key in ["all", "moru_core", "other_projects"] {
            assert_eq!(PythonJson::string(&report[key]["sessions"]), "0");
        }
        let invalid =
            PythonJson::parse(r#"{"sessions":[{"moru_core":1}],"hook_latency":{}}"#).unwrap();
        assert!(OverheadAggregate::analyze(&invalid).is_none());
    }

    #[test]
    fn wide_report_shares_round_after_integer_division() {
        for (n, d, expected) in [
            (382355608363755, 9007199254740991, 4.24),
            (63500754745924, 9007199254740993, 0.70),
            (-382355608363755, 9007199254740991, -4.24),
            (3, 0, 300.0),
            (1, 8, 12.5),
        ] {
            let value = OverheadAggregate::share(n, d).unwrap();
            assert_eq!(OverheadStats::float(&value), Some(expected));
        }
    }

    #[test]
    fn selected_integer_percentiles_match_sorted_interpolation() {
        for n in 1..=129 {
            let mut values: Vec<i128> = (0..n).map(|i| (i * 37 % 19) as i128 - 9).collect();
            if n % 3 == 0 {
                values[0] = i128::from(i64::MAX);
                values[1] = i128::from(i64::MIN);
            }
            let summary = OverheadAggregate::integer_summary(values.clone(), true).unwrap();
            values.sort_unstable();
            for (key, q) in [("median", 0.5), ("p90", 0.9)] {
                let rank = (n - 1) as f64 * q;
                let i = rank as usize;
                let delta = values[(i + 1).min(n - 1)] - values[i];
                let expected =
                    OverheadStats::rounded(values[i] as f64 + delta as f64 * (rank - i as f64))
                        .unwrap();
                assert_eq!(
                    PythonJson::string(&summary[key]),
                    PythonJson::string(&expected)
                );
            }
        }
    }

    #[test]
    fn integer_columns_preserve_empty_and_decline_ordinary_overflow() {
        let empty = OverheadAggregate::integer_summary(vec![], true).unwrap();
        assert_eq!(empty.as_object().unwrap().len(), 1);
        assert_eq!(PythonJson::string(&empty["n"]), "0");
        let values = vec![1 << 53, 1];
        assert!(OverheadAggregate::integer_summary(values.clone(), false).is_none());
        let wide = OverheadAggregate::integer_summary(values, true).unwrap();
        assert_eq!(PythonJson::string(&wide["sum"]), "9007199254740993");
    }

    #[test]
    fn counter_ties_keep_first_seen_keys_and_reject_nonintegers() {
        let mut values = Counts::new();
        let first = PythonJson::parse(r#"{"z\n한":1,"a":1,"b":1}"#).unwrap();
        let next = PythonJson::parse(r#"{"b":1}"#).unwrap();
        OverheadAggregate::update(&mut values, &first).unwrap();
        OverheadAggregate::update(&mut values, &next).unwrap();
        let ordered = OverheadAggregate::common(values, 2);
        let keys: Vec<_> = ordered
            .as_object()
            .unwrap()
            .iter()
            .map(|(k, _)| k.as_str())
            .collect();
        assert_eq!(keys, ["b", "z\n한"]);
        let bad = PythonJson::parse(r#"{"bad":true}"#).unwrap();
        assert!(OverheadAggregate::update(&mut Counts::new(), &bad).is_none());
        let mut full = Counts::from([("b", (i64::MAX, 0))]);
        assert!(OverheadAggregate::update(&mut full, &next).is_none());
    }

    #[test]
    fn session_projection_keeps_exact_counts_and_excludes_paths() {
        let mut row = json!({"file":"secret.jsonl", "cwd":"/private", "tools":{"Read":2},
            "lifecycle_calls":{}, "tok_input":i64::MAX, "moru_core":true});
        for key in OverheadAggregate::NUMERIC {
            row[key] = json!(0);
        }
        let projected = OverheadAggregate::session_fields(&row).unwrap();
        assert!(projected.get("file").is_none() && projected.get("cwd").is_none());
        assert_eq!(
            PythonJson::string(&projected["tok_input"]),
            i64::MAX.to_string()
        );
        assert_eq!(PythonJson::string(&projected["tools"]["Read"]), "2");
        row["tools"]["Read"] = json!(true);
        assert!(OverheadAggregate::session_fields(&row).is_none());
    }

    #[test]
    fn exact_boundary_survives_scaled_shares_without_admitting_inexact_counters() {
        let limit = 1i128 << 53;
        let mut row = Object::new();
        for field in OverheadAggregate::NUMERIC.into_iter().chain(["tok_input"]) {
            row.insert(field.into(), OverheadAggregate::exact_integer(limit));
        }
        let mut tools = Object::new();
        tools.insert("Read".into(), OverheadAggregate::exact_integer(limit));
        row.insert("tools".into(), Value::Object(tools));
        row.insert("lifecycle_calls".into(), Value::Object(Object::new()));
        let result = OverheadAggregate::aggregate(&[Value::Object(row.clone())]).unwrap();
        assert_eq!(
            OverheadStats::float(&result["guidance_read_share_of_reads_pct"]),
            Some(100.0)
        );
        assert_eq!(
            OverheadStats::float(&result["injected_tokens_vs_new_input_pct"]),
            Some(50.0)
        );
        row.insert(
            "guidance_reads".into(),
            OverheadAggregate::exact_integer(limit + 1),
        );
        assert!(OverheadAggregate::aggregate(&[Value::Object(row)]).is_none());
    }

    #[test]
    fn exact_wide_token_fields_do_not_widen_ordinary_counters() {
        let wide = (1i128 << 53) + 1;
        let mut row = Object::new();
        for field in OverheadAggregate::NUMERIC {
            row.insert(field.into(), OverheadAggregate::exact_integer(0));
        }
        row.insert("tok_total".into(), OverheadAggregate::exact_integer(wide));
        row.insert("tok_input".into(), OverheadAggregate::exact_integer(wide));
        row.insert("tools".into(), Value::Object(Object::new()));
        row.insert("lifecycle_calls".into(), Value::Object(Object::new()));
        let item = Value::Object(row.clone());
        let result = OverheadAggregate::aggregate(&[item.clone(), item]).unwrap();
        assert_eq!(
            PythonJson::string(&result["tok_total"]["sum"]),
            (wide * 2).to_string()
        );
        assert_eq!(
            PythonJson::string(&result["tok_total"]["mean"]),
            wide.to_string()
        );
        row.insert("tool_calls".into(), OverheadAggregate::exact_integer(wide));
        assert!(OverheadAggregate::aggregate(&[Value::Object(row)]).is_none());
    }
}
