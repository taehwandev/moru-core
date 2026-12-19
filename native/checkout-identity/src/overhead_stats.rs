//! owner: OverheadStats; allowed imports: shared numeric owners, std/JSON;
//! forbidden imports: I/O and Python processes; callers/tests: report aggregates/timings;
//! verification: exact means, percentiles, sum profiles and decimal rounding parity.
use crate::{
    python_json::{Number, Object, Value},
    python_mean::PythonMean,
    python_sum::PythonSum,
};
pub(super) struct OverheadStats;
impl OverheadStats {
    pub(super) fn summarize(values: &[Value]) -> Option<Value> {
        let numbers: Vec<_> = values
            .iter()
            .filter(|v| !matches!(v, Value::Null))
            .collect();
        let mut summary = Object::new();
        summary.insert(
            "n".into(),
            Value::Number(Number::Integer(numbers.len().to_string())),
        );
        if numbers.is_empty() {
            return Some(Value::Object(summary));
        }
        let mut floats = numbers
            .iter()
            .map(|v| Self::float(v))
            .collect::<Option<Vec<_>>>()?;
        if floats.iter().any(|value| value.is_nan()) {
            Self::order_with_nan(&mut floats)?;
            summary.insert("median".into(), Self::percentile(&floats, 0.5)?);
            summary.insert("p90".into(), Self::percentile(&floats, 0.9)?);
            for key in ["mean", "sum"] {
                summary.insert(key.into(), Value::Number(Number::Float(f64::NAN)));
            }
            return Some(Value::Object(summary));
        }
        let integer = numbers
            .iter()
            .all(|v| matches!(v, Value::Number(Number::Integer(_))));
        let total = PythonSum::sum(numbers.iter().copied())?;
        let (mean, sum) = if integer {
            let sum = Self::integer(&total)?;
            let count = numbers.len() as i64;
            let mean = if sum % count == 0 {
                Value::Number(Number::Integer((sum / count).to_string()))
            } else {
                Self::rounded(sum as f64 / count as f64)?
            };
            (mean, total)
        } else {
            let mean = floats
                .iter()
                .copied()
                .filter(|value| value.is_infinite())
                .reduce(|left, right| left + right);
            let Value::Number(sum) = total else {
                return None;
            };
            (
                Self::rounded(match mean {
                    Some(nonfinite) => nonfinite,
                    None => PythonMean::calculate(&floats)?,
                })?,
                Self::rounded(sum.as_float()?)?,
            )
        };
        // Stable equality includes +0/-0, preserving Python's sorted input order.
        floats.sort_by(|a, b| a.partial_cmp(b).unwrap());
        summary.insert("median".into(), Self::percentile(&floats, 0.5)?);
        summary.insert("p90".into(), Self::percentile(&floats, 0.9)?);
        summary.insert("mean".into(), mean);
        summary.insert("sum".into(), sum);
        Some(Value::Object(summary))
    }
    fn order_with_nan(floats: &mut [f64]) -> Option<()> {
        // CPython tests adjacent items with <. A NaN can therefore separate
        // decreasing finite values without ending the initial run.
        let Some(drop) = floats.windows(2).position(|pair| pair[1] < pair[0]) else {
            return Some(());
        };
        // A nondecreasing prefix can start with ties. A strict increase across
        // it rules out a descending run with a leading plateau. Keep ambiguous
        // prefixes and sequences requiring merges on the Python path.
        if floats.len() >= 64
            || floats[0].partial_cmp(&floats[drop]) != Some(std::cmp::Ordering::Less)
            || floats[..=drop].iter().any(|value| value.is_nan())
        {
            return None;
        }
        for index in drop + 1..floats.len() {
            let pivot = floats[index];
            let (mut left, mut right) = (0, index);
            while left < right {
                let middle = (left + right) / 2;
                if pivot < floats[middle] {
                    right = middle;
                } else {
                    left = middle + 1;
                }
            }
            floats[left..=index].rotate_right(1);
        }
        Some(())
    }

    pub(super) fn integer(value: &Value) -> Option<i64> {
        let Value::Number(Number::Integer(text)) = value else {
            return None;
        };
        // These integers and every accumulated total have an exact f64 representation.
        text.parse::<i64>()
            .ok()
            .filter(|v| v.unsigned_abs() <= (1u64 << 53))
    }
    pub(super) fn float(value: &Value) -> Option<f64> {
        match value {
            Value::Number(Number::Integer(_)) => Self::integer(value).map(|v| v as f64),
            Value::Number(Number::Float(v)) => Some(*v),
            _ => None,
        }
    }
    pub(super) fn rounded(value: f64) -> Option<Value> {
        if !value.is_finite() {
            return Some(Value::Number(Number::Float(value)));
        }
        // Fixed precision formats the binary value directly with ties-to-even,
        // unlike multiplying by 100, which introduces an extra rounding step.
        let rounded: f64 = format!("{value:.2}").parse().ok()?;
        rounded
            .is_finite()
            .then_some(Value::Number(Number::Float(rounded)))
    }
    fn percentile(sorted: &[f64], quantile: f64) -> Option<Value> {
        let position = (sorted.len() - 1) as f64 * quantile;
        let low = position as usize;
        let high = (low + 1).min(sorted.len() - 1);
        // Every accepted integer is exactly representable. Subtraction rounds
        // the exact difference once, including when it exceeds 2^53.
        let delta = sorted[high] - sorted[low];
        Self::rounded(sorted[low] + delta * (position - low as f64))
    }
}

#[cfg(test)]
mod nan_tests {
    use super::*;

    #[test]
    fn exact_integer_extremes_and_unsupported_inputs() {
        let int = |n: i64| Value::Number(Number::Integer(n.to_string()));
        let bound = 1i64 << 53;
        let result = OverheadStats::summarize(&[int(bound), int(1 - bound)]).unwrap();
        assert_eq!(OverheadStats::float(&result["median"]), Some(1.0));
        assert!(OverheadStats::summarize(&[int(bound + 1)]).is_none());
    }

    #[test]
    fn mixed_nan_runs_keep_python_order_or_decline() {
        let summary = |values: &[f64]| {
            let input: Vec<_> = values
                .iter()
                .map(|&x| Value::Number(Number::Float(x)))
                .collect();
            OverheadStats::summarize(&input)
        };
        let nan = f64::NAN;
        let run = summary(&[5., nan, 1., 2., 4.]).unwrap();
        assert_eq!(OverheadStats::float(&run["p90"]), Some(3.2));
        let inserted = summary(&[1., 5., 2., nan, 3., 4., 0.]).unwrap();
        assert_eq!(OverheadStats::float(&inserted["median"]), Some(3.));
        let tied = summary(&[1., 1., 5., 2., nan, 3., 4., 0.]).unwrap();
        assert_eq!(OverheadStats::float(&tied["median"]), Some(3.));
        assert!(OverheadStats::float(&tied["p90"]).unwrap().is_nan());
        assert!(summary(&[3., 3., 2., nan]).is_none());
        assert!(summary(&[3., 2., nan, 1.]).is_none());
        let mut large = [nan; 64];
        large[..3].copy_from_slice(&[1., 3., 2.]);
        assert!(summary(&large).is_none());
    }
}
