//! owner: OverheadTimings; allowed imports: shared JSON/float/sum and pure stats;
//! forbidden imports: I/O, mutation and providers; callers/tests: OverheadProcess;
//! verification: skipped lines, empty-key ordering, coercions and numeric parity.
use super::overhead_stats::OverheadStats;
use crate::{
    python_float::PythonFloat,
    python_json::{Number, Object, ParseOutcome, PythonJson, Value},
    python_sum::PythonSum,
};
use std::collections::HashMap;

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
    pub(super) fn read(text: &str) -> Option<Value> {
        let mut per_hook = TimingGroups::<Vec<Value>>::default();
        let mut status = TimingGroups::<u64>::default();
        let mut records = 0u64;
        for line in text.split('\n') {
            let record = match PythonJson::parse_outcome(line) {
                ParseOutcome::Value(value) => value,
                ParseOutcome::Invalid => continue,
                ParseOutcome::Unsupported => return None,
            };
            if !record.is_object() {
                continue;
            }
            let timings = &record["timings"];
            let empty = Value::Object(crate::python_json::Object::new());
            let timings = if PythonJson::truthy(timings) {
                timings
            } else {
                &empty
            };
            let Some(mapping) = timings.as_object() else {
                continue;
            };
            let mut value = timings["hook_total"].clone();
            if matches!(value, Value::Null) && mapping.iter().next().is_some() {
                let numeric: Vec<_> = mapping
                    .iter()
                    .filter_map(|(_, value)| match value {
                        Value::Number(_) => Some(value.clone()),
                        Value::Bool(value) => Some(Value::Number(Number::Integer(
                            i32::from(*value).to_string(),
                        ))),
                        _ => None,
                    })
                    .collect();
                value = PythonSum::sum(numeric.iter())?;
            }
            let hook = PythonJson::string(&record["hook"]);
            // Subscription precedes float conversion in the Python reader.
            let samples = per_hook.slot(&hook);
            let float = match value {
                Value::Number(ref value) => Some(value.as_float()?),
                Value::Bool(value) => Some(if value { 1.0 } else { 0.0 }),
                Value::String(ref value) => PythonFloat::parse(value),
                _ => None,
            };
            let Some(float) = float else {
                continue;
            };
            samples.push(Value::Number(Number::Float(float)));
            let key = format!("{hook}:{}", PythonJson::string(&record["status"]));
            *status.slot(&key) += 1;
            records += 1;
        }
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
