//! owner: efficiency trend run and metric binding; allowed imports: JSON, PythonText and trend windows;
//! forbidden imports: filesystem, SQLite and process execution; callers/tests: trend report parity.
use super::status_trend_windows::TrendWindows;
use crate::python_text::PythonText;
use serde_json::{json, Map, Value};
use std::collections::HashMap;

pub(super) struct TrendBinding;

struct Run<'a> {
    fields: &'a Map<String, Value>,
    start: &'a str,
    settled: &'a str,
    runtime: &'a str,
    session: &'a str,
    spill: &'a str,
    model: &'a str,
    effort: &'a str,
}

impl<'a> Run<'a> {
    fn read(value: &'a Value) -> Option<Self> {
        Some(Self {
            fields: value.as_object()?,
            start: value.get("started_at")?.as_str()?,
            settled: match value.get("settled_at") {
                None | Some(Value::Null) => "",
                Some(stamp) => stamp.as_str()?,
            },
            runtime: value.get("runtime")?.as_str()?,
            session: value.get("session_id")?.as_str()?,
            spill: value.get("spill_run_id")?.as_str()?,
            model: value.get("stamped_model")?.as_str()?,
            effort: value.get("stamped_effort")?.as_str()?,
        })
    }

    fn output(
        &self,
        model: &str,
        effort: &str,
        metrics: Value,
        single_month: bool,
        report_only: bool,
    ) -> Option<Value> {
        let period = period_bucket(self.start, single_month)?;
        let mut fields = if report_only {
            let mut fields = Map::new();
            for key in [
                "runtime",
                "route",
                "state",
                "same_work_mode",
                "required_docs_count",
                "reused_gate_count",
            ] {
                fields.insert(key.into(), self.fields.get(key)?.clone());
            }
            fields.insert(
                "session_bound".into(),
                Value::Bool(!self.runtime.is_empty() && !self.session.is_empty()),
            );
            fields
        } else {
            self.fields.clone()
        };
        fields.insert("model".into(), json!(model));
        fields.insert("reasoning_effort".into(), json!(effort));
        fields.insert("period_bucket".into(), json!(period));
        let Value::Object(metrics) = metrics else {
            return None;
        };
        fields.extend(metrics);
        Some(Value::Object(fields))
    }
}

fn period_bucket(stamp: &str, single_month: bool) -> Option<String> {
    // Python indexes code points. Look only at the ten relevant characters.
    let mut chars = stamp.char_indices();
    let Some((index, last)) = chars.nth(6) else {
        return Some("unknown".into());
    };
    let ym = &stamp[..index + last.len_utf8()];
    if single_month {
        if let (Some((_, a)), Some((_, b))) = (chars.nth(1), chars.next()) {
            if (a.is_ascii() && !a.is_ascii_digit()) || (b.is_ascii() && !b.is_ascii_digit()) {
                return Some(ym.to_owned());
            }
            // Some isdigit characters (e.g. superscripts) fail int(). Defer
            // nondecimal pairs to Python rather than inventing a bucket.
            let day = i32::from(PythonText::decimal_value(a)?) * 10
                + i32::from(PythonText::decimal_value(b)?);
            return Some(format!("{ym}-W{}", (1 + (day - 1).div_euclid(7)).min(4)));
        }
    }
    Some(ym.to_owned())
}

impl TrendBinding {
    pub(super) fn bind(request: &Value) -> Option<Value> {
        let month = request.get("month")?.as_str()?;
        let events = request.get("spill_events")?.as_object()?;
        let threads = request.get("codex_threads")?.as_object()?;
        let rows = Self::rows(
            request.get("runs")?.as_array()?,
            month,
            threads,
            false,
            |id| match events.get(id) {
                Some(value) => Some(value.as_array()?.as_slice()),
                None => Some(&[]),
            },
        )?;
        let mut response = json!({});
        response["runs"] = Value::Array(rows);
        Some(response)
    }

    pub(super) fn rows<'a>(
        source: &[Value],
        month: &str,
        threads: &Map<String, Value>,
        report_only: bool,
        events: impl Fn(&str) -> Option<&'a [Value]>,
    ) -> Option<Vec<Value>> {
        let mut indices = HashMap::new();
        let mut sessions: Vec<Vec<Run>> = Vec::new();
        let mut unbound = Vec::new();
        for value in source {
            let run = Run::read(value)?;
            if run.runtime.is_empty() || run.session.is_empty() {
                unbound.push(run);
            } else {
                let index = *indices
                    .entry((run.runtime, run.session))
                    .or_insert_with(|| {
                        sessions.push(Vec::new());
                        sessions.len() - 1
                    });
                sessions[index].push(run);
            }
        }
        let mut bound = Vec::new();
        for mut runs in sessions {
            runs.sort_by_key(|run| run.start);
            let first = runs.first()?;
            let (model, effort) = match threads.get(first.session) {
                None => ("", "unknown"),
                Some(thread) => {
                    let [model, effort] = thread.as_array()?.as_slice() else {
                        return None;
                    };
                    (model.as_str()?, effort.as_str()?)
                }
            };
            let selected = events(first.spill)?;
            let windows = TrendWindows::bind_session(
                runs.iter().map(|r| (r.start, r.settled)),
                selected,
                month,
            )?;
            for (run, mut metrics) in runs.iter().zip(windows) {
                if metrics.is_null() {
                    continue;
                }
                let event_model = metrics.as_object_mut()?.remove("event_model")?;
                let model = [run.model, model, event_model.as_str()?]
                    .into_iter()
                    .find(|s| !s.is_empty())
                    .unwrap_or("unknown");
                let effort = [run.effort, if run.runtime == "codex" { effort } else { "" }]
                    .into_iter()
                    .find(|s| !s.is_empty())
                    .unwrap_or("unknown");
                bound.push(run.output(model, effort, metrics, !month.is_empty(), report_only)?);
            }
        }
        for run in unbound
            .into_iter()
            .filter(|run| run.start.starts_with(month))
        {
            let metrics =
                json!({"turns": 0, "weighted_tokens": 0.0, "raw_tokens": 0, "reasoning_tokens": 0});
            let model = if run.model.is_empty() {
                "unknown"
            } else {
                run.model
            };
            let effort = if run.effort.is_empty() {
                "unknown"
            } else {
                run.effort
            };
            bound.push(run.output(model, effort, metrics, !month.is_empty(), report_only)?);
        }
        Some(bound)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn buckets_use_character_offsets_and_decimal_days() {
        for (stamp, expected) in [
            ("한2026-1-０٨", "한2026-1-W2"),
            ("2026-10-00", "2026-10-W0"),
            ("2026-10-٣١", "2026-10-W4"),
            ("한2026", "unknown"),
        ] {
            assert_eq!(super::period_bucket(stamp, true).as_deref(), Some(expected));
        }
        assert!(super::period_bucket("2026-10-²²", true).is_none());
    }

    #[test]
    fn report_projection_keeps_coverage_without_identifiers() {
        let mut runs = vec![
            json!({"started_at":"2026-10-01","runtime":"codex","session_id":"private",
            "spill_run_id":"private","work_id":"private","stamped_model":"","stamped_effort":"",
            "route":"fix","state":"completed","same_work_mode":"fresh","required_docs_count":2,"reused_gate_count":1}),
        ];
        let project =
            |runs: &[Value]| TrendBinding::rows(runs, "", &Map::new(), true, |_| Some(&[]));
        let result = project(&runs).unwrap();
        assert_eq!(result[0]["session_bound"], true);
        assert!(!result[0].to_string().contains("private"));
        runs[0]["session_id"] = json!("");
        assert_eq!(project(&runs).unwrap()[0]["session_bound"], false);
        runs[0].as_object_mut().unwrap().remove("route");
        assert!(project(&runs).is_none());
    }

    #[test]
    fn absent_events_keep_the_thread_model_and_malformed_events_decline() {
        let mut request = json!({
            "runs": [{"started_at": "2026-10-01", "runtime": "codex", "session_id": "s",
                "spill_run_id": "k", "stamped_model": "", "stamped_effort": ""}],
            "month": "", "codex_threads": {"s": ["thread", "high"]}, "spill_events": {}
        });
        let result = TrendBinding::bind(&request).unwrap();
        assert_eq!(result["runs"][0]["model"], "thread");
        assert_eq!(result["runs"][0]["session_id"], "s");
        assert_eq!(result["runs"][0]["turns"], 0);
        request["spill_events"]["k"] = json!(false);
        assert!(TrendBinding::bind(&request).is_none());
    }
}
