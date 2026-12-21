//! owner: OverheadTimings; allowed imports: shared JSON/float/sum and pure stats;
//! forbidden imports: I/O, mutation and providers; callers/tests: OverheadProcess;
//! verification: skipped lines, empty-key ordering, coercions and numeric parity.
use super::overhead_stats::OverheadStats;
use crate::{
    python_float::PythonFloat,
    python_json::{Number, Object, ParseOutcome, PythonJson, Value},
    python_sum::PythonSum,
};
use std::{borrow::Cow, collections::HashMap};

// Keep insertion order even when a hook's first duration cannot be converted.
#[derive(Default)]
struct TimingGroups<T> {
    indices: HashMap<String, usize>,
    entries: Vec<(String, T)>,
}

impl<T: Default> TimingGroups<T> {
    fn slot(&mut self, name: &str) -> &mut T {
        let index = match self.indices.get(name) {
            Some(&index) => index,
            None => {
                let index = self.entries.len();
                self.entries.push((name.to_owned(), T::default()));
                self.indices.insert(name.to_owned(), index);
                index
            }
        };
        &mut self.entries[index].1
    }
}

pub(super) struct OverheadTimings;
impl OverheadTimings {
    fn label(value: &Value) -> Cow<'_, str> {
        match value {
            Value::String(text) => Cow::Borrowed(text),
            _ => Cow::Owned(PythonJson::string(value)),
        }
    }

    pub(super) fn read(text: &str) -> Option<Value> {
        Self::read_with(|visit| text.split('\n').try_for_each(visit))
    }

    pub(super) fn read_with(
        feed: impl FnOnce(&mut dyn FnMut(&str) -> Option<()>) -> Option<()>,
    ) -> Option<Value> {
        let mut per_hook = TimingGroups::<Vec<Value>>::default();
        let mut status = TimingGroups::<u64>::default();
        let mut key = String::new();
        let mut records = 0u64;
        let zero = Value::Number(Number::Integer("0".into()));
        let one = Value::Number(Number::Integer("1".into()));
        let empty = Value::Object(Object::new());
        feed(&mut |line| {
            let record = match PythonJson::parse_outcome(line) {
                ParseOutcome::Value(value) => value,
                ParseOutcome::Invalid => return Some(()),
                ParseOutcome::Unsupported => return None,
            };
            if !record.is_object() {
                return Some(());
            }
            let timings = &record["timings"];
            let timings = if PythonJson::truthy(timings) {
                timings
            } else {
                &empty
            };
            let Some(mapping) = timings.as_object() else {
                return Some(());
            };
            let explicit = &timings["hook_total"];
            let computed;
            let value = if matches!(explicit, Value::Null) && mapping.iter().next().is_some() {
                computed = PythonSum::sum(mapping.iter().filter_map(|(_, value)| match value {
                    Value::Number(_) => Some(value),
                    Value::Bool(true) => Some(&one),
                    Value::Bool(false) => Some(&zero),
                    _ => None,
                }))?;
                &computed
            } else {
                explicit
            };
            let hook = Self::label(&record["hook"]);
            // Subscription precedes float conversion in the Python reader.
            let samples = per_hook.slot(&hook);
            let float = match value {
                Value::Number(value) => Some(value.as_float()?),
                Value::Bool(value) => Some(if *value { 1.0 } else { 0.0 }),
                Value::String(value) => PythonFloat::parse(value),
                _ => None,
            };
            let Some(float) = float else {
                return Some(());
            };
            samples.push(Value::Number(Number::Float(float)));
            key.clear();
            key.push_str(&hook);
            key.push(':');
            key.push_str(&Self::label(&record["status"]));
            *status.slot(&key) += 1;
            records += 1;
            Some(())
        })?;
        let mut summarized = Object::new();
        for (hook, values) in per_hook.entries {
            summarized.insert(hook, OverheadStats::summarize(&values)?);
        }
        let mut result = Object::new();
        result.insert(
            "records".into(),
            Value::Number(Number::Integer(records.to_string())),
        );
        result.insert("per_hook_ms".into(), Value::Object(summarized));
        let mut counts = Object::new();
        for (key, count) in status.entries {
            counts.insert(key, Value::Number(Number::Integer(count.to_string())));
        }
        result.insert("status".into(), Value::Object(counts));
        Some(Value::Object(result))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn incomplete_stream_never_returns_earlier_samples() {
        let result = OverheadTimings::read_with(|visit| {
            visit(r#"{"hook":"start","timings":{"hook_total":2}}"#)?;
            None
        });
        assert!(result.is_none());
    }

    #[test]
    fn timing_keys_keep_literal_colons_and_python_coercions() {
        let report = OverheadTimings::read(
            r#"{"hook":"한:글","status":"ok","timings":{"hook_total":1}}
{"hook":"한","status":"글:ok","timings":{"hook_total":2}}
{"hook":true,"timings":{"hook_total":3}}
{"hook":false,"status":"ignored","timings":{"hook_total":"bad"}}"#,
        )
        .unwrap();
        assert_eq!(
            PythonJson::render(&report["status"], false, false).unwrap(),
            r#"{"한:글:ok": 2, "True:None": 1}"#
        );
        assert_eq!(
            PythonJson::string(&report["per_hook_ms"]["False"]["n"]),
            "0"
        );
    }

    #[test]
    fn components_include_bools_but_never_replace_invalid_explicit_totals() {
        let report = OverheadTimings::read(
            r#"{"hook":"a","timings":{"a":true,"b":false,"c":2.5,"d":"8"}}
{"hook":"a","timings":{"hook_total":false,"c":10}}
{"hook":"a","timings":{"hook_total":[],"c":10}}"#,
        )
        .unwrap();
        let stats = &report["per_hook_ms"]["a"];
        assert_eq!(OverheadStats::float(&stats["sum"]), Some(3.5));
        assert_eq!(OverheadStats::integer(&stats["n"]), Some(2));
    }

    #[test]
    fn first_seen_hook_order_precedes_successful_status_order() {
        let report = OverheadTimings::read(concat!(
            "{\"hook\":\"z\",\"timings\":{\"hook_total\":\"bad\"}}\n",
            "{\"hook\":\"한\",\"status\":\"ok\",\"timings\":{\"hook_total\":1}}\n",
            "{\"hook\":\"z\",\"status\":\"err\",\"timings\":{\"hook_total\":2}}\n",
            "{\"hook\":\"한\",\"status\":\"ok\",\"timings\":{\"hook_total\":3}}\n",
            "{\"hook\":\"empty\"}\n",
        ))
        .unwrap();
        let hooks = report["per_hook_ms"].as_object().unwrap();
        assert_eq!(
            hooks.iter().map(|(k, _)| k.as_str()).collect::<Vec<_>>(),
            ["z", "한", "empty"]
        );
        assert_eq!(
            PythonJson::string(&report["per_hook_ms"]["empty"]["n"]),
            "0"
        );
        assert_eq!(
            PythonJson::render(&report["status"], false, false).unwrap(),
            r#"{"한:ok": 2, "z:err": 1}"#
        );
    }
}
