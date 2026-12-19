//! owner: ordered trend event windows; allowed: JSON and the shared Python sum;
//! forbidden: databases, filesystem reads, session identifiers and state effects;
//! callers/tests: observability time binding and synthetic boundary parity.
use crate::{
    python_json::{Number, Value as PythonValue},
    python_sum::PythonSum,
};
use serde_json::{json, Value};

pub(super) struct TrendWindows;

struct Run<'a> {
    start: &'a str,
    settled: &'a str,
}

impl<'a> Run<'a> {
    fn read(value: &'a Value) -> Option<Self> {
        let [start, settled] = value.as_array()?.as_slice() else {
            return None;
        };
        Some(Self {
            start: start.as_str()?,
            settled: settled.as_str()?,
        })
    }

    fn end(&self, next_start: Option<&'a str>) -> &'a str {
        if self.settled > self.start && next_start.is_none_or(|next| self.settled < next) {
            self.settled
        } else {
            next_start.unwrap_or("9999-99-99")
        }
    }
}

struct Event<'a> {
    stamp: &'a str,
    model: &'a str,
    weight: PythonValue,
    raw: i64,
    reasoning: i64,
}

impl<'a> Event<'a> {
    fn read(value: &'a Value) -> Option<Self> {
        let [stamp, model, weight, raw, reasoning] = value.as_array()?.as_slice() else {
            return None;
        };
        let weight = weight.as_number()?;
        if !weight.is_f64() {
            return None;
        }
        Some(Self {
            stamp: stamp.as_str()?,
            model: model.as_str()?,
            weight: PythonValue::Number(Number::Float(weight.as_f64()?)),
            raw: raw.as_i64()?,
            reasoning: reasoning.as_i64()?,
        })
    }
}

impl TrendWindows {
    pub(super) fn bind(request: &Value) -> Option<Value> {
        let month = request.get("month")?.as_str()?;
        let windows = request
            .get("sessions")?
            .as_array()?
            .iter()
            .map(|session| Self::session(session, month).map(Value::Array))
            .collect::<Option<Vec<_>>>()?;
        let mut result = json!({});
        result["windows"] = Value::Array(windows);
        Some(result)
    }

    fn session(session: &Value, month: &str) -> Option<Vec<Value>> {
        let runs = session
            .get("runs")?
            .as_array()?
            .iter()
            .map(Run::read)
            .collect::<Option<Vec<_>>>()?;
        Self::measure(&runs, session.get("events")?.as_array()?, month)
    }

    pub(super) fn bind_session<'a>(
        stamps: impl Iterator<Item = (&'a str, &'a str)>,
        events: &[Value],
        month: &str,
    ) -> Option<Vec<Value>> {
        let runs: Vec<_> = stamps
            .map(|(start, settled)| Run { start, settled })
            .collect();
        Self::measure(&runs, events, month)
    }

    fn measure(runs: &[Run<'_>], events: &[Value], month: &str) -> Option<Vec<Value>> {
        if !runs.windows(2).all(|pair| pair[0].start <= pair[1].start) {
            return None;
        }
        let mut previous = "";
        let mut events = events
            .iter()
            .map(|value| {
                let event = Event::read(value)?;
                if event.stamp < previous {
                    return None;
                }
                previous = event.stamp;
                Some(event)
            })
            .peekable();
        let mut results = Vec::with_capacity(runs.len());
        let mut window = Vec::new();
        for (index, run) in runs.iter().enumerate() {
            if !run.start.starts_with(month) {
                results.push(Value::Null);
                continue;
            }
            let end = run.end(runs.get(index + 1).map(|next| next.start));
            window.clear();
            if run.start < end {
                // Keep the exclusive boundary event for the next window.
                while let Some(next) = events.peek() {
                    if next.as_ref()?.stamp >= end {
                        break;
                    }
                    let event = events.next()??;
                    if event.stamp >= run.start {
                        window.push(event);
                    }
                }
            }
            results.push(Self::metrics(&window)?);
        }
        // Excluded months and post-settlement events still have to validate.
        for event in events {
            event?;
        }
        Some(results)
    }

    fn metrics(window: &[Event<'_>]) -> Option<Value> {
        let model = window
            .iter()
            .rev()
            .find(|event| !event.model.is_empty())
            .map_or("", |event| event.model);
        let raw = window
            .iter()
            .try_fold(0i64, |total, event| total.checked_add(event.raw))?;
        let reasoning = window
            .iter()
            .try_fold(0i64, |total, event| total.checked_add(event.reasoning))?;
        let weight = if window.is_empty() {
            json!(0)
        } else {
            let PythonValue::Number(Number::Float(sum)) =
                PythonSum::sum(window.iter().map(|event| &event.weight))?
            else {
                return None;
            };
            if !sum.is_finite() {
                return None;
            }
            json!(sum)
        };
        Some(json!({
            "turns": window.len(), "event_model": model, "weighted_tokens": weight,
            "raw_tokens": raw, "reasoning_tokens": reasoning,
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn gaps_and_duplicate_boundary_events_are_counted_once() {
        let runs = [("10", "12"), ("15", ""), ("20", ""), ("20", "22")];
        let mut events = ["09", "10", "12", "14", "15", "20", "20", "22"]
            .map(|stamp| json!([stamp, "m", 1.0, 1, 0]));
        let rows = TrendWindows::bind_session(runs.into_iter(), &events, "").unwrap();
        assert_eq!(
            rows.iter()
                .map(|row| row["turns"].as_u64().unwrap())
                .collect::<Vec<_>>(),
            vec![1, 1, 0, 2]
        );
        events.swap(0, 7);
        assert!(TrendWindows::bind_session(runs.into_iter(), &events, "").is_none());
    }

    #[test]
    fn skipped_months_and_unconsumed_tail_still_validate_every_event() {
        let runs = [("10", "11"), ("20", "21")];
        let mut events = vec![
            json!(["10", "m", 1.0, 2, 0]),
            json!(["15", "gap", 1.0, 1, 0]),
            json!(["20", "other", 1.0, 1, 0]),
        ];
        let result = TrendWindows::bind_session(runs.into_iter(), &events, "1").unwrap();
        assert_eq!(result[0]["turns"], 1);
        assert!(result[1].is_null());
        events.push(json!(["19", "late", 1.0, 1, 0]));
        assert!(TrendWindows::bind_session(runs.into_iter(), &events, "1").is_none());
        events[3] = Value::Null;
        assert!(TrendWindows::bind_session(runs.into_iter(), &events, "3").is_none());
    }

    #[test]
    fn borrowed_windows_match_probe_and_reject_reversed_inputs() {
        let runs = [("10", ""), ("10", "12"), ("20", "")];
        let events = [
            json!(["10", "m", 2.5, 3, 1]),
            json!(["12", "later", 1.0, 4, 0]),
        ];
        let direct = TrendWindows::bind_session(runs.into_iter(), &events, "1").unwrap();
        let probe = TrendWindows::bind(&json!({
            "month": "1", "sessions": [{"runs": runs, "events": events}]
        }))
        .unwrap();
        assert_eq!(probe["windows"][0], json!(direct));
        assert_eq!(direct[0]["turns"], 0);
        assert_eq!(direct[1]["turns"], 1);
        assert!(direct[2].is_null());
        assert!(TrendWindows::bind_session(runs.into_iter().rev(), &events, "").is_none());
        let mut reversed = events;
        reversed.reverse();
        assert!(TrendWindows::bind_session(runs.into_iter(), &reversed, "").is_none());
    }
}
