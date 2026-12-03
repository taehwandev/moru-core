//! owner: OverheadReport; allowed imports: CLI/clock, collection, aggregation, timing reader;
//! forbidden imports: providers, state/output writes; callers/tests: report command;
//! verification: complete report shape, partitioning, notes, source counts and chronology.
use crate::{
    overhead_aggregate::OverheadAggregate,
    overhead_cli::OverheadCli,
    overhead_clock::OverheadClock,
    overhead_collection::OverheadCollection,
    overhead_process::OverheadProcess,
    overhead_timings::OverheadTimings,
    python_json::{Number, Object, PythonJson, Value as ReportValue},
    text::Text,
};
use serde_json::{json, Value};
use std::{fs, path::Path};

pub(crate) struct OverheadReport;
impl OverheadReport {
    pub(crate) fn build(args: &OverheadCli, clock: &OverheadClock) -> Option<ReportValue> {
        let roots: Vec<_> = std::iter::once(&args.moru_root)
            .chain(args.alias_root.iter())
            .filter(|s| !s.is_empty())
            .map(|s| s.trim_end_matches('/').to_owned())
            .collect();
        let collection = OverheadCollection::read(args, &roots, clock)?;
        let mut payload = Object::new();
        payload.insert(
            "sessions".into(),
            PythonJson::parse(&json!(collection.sessions).to_string())?,
        );
        payload.insert(
            "hook_latency".into(),
            Self::hook_latency(&collection.shared["hook_latency"])?,
        );
        let analysis = OverheadAggregate::analyze_report(&ReportValue::Object(payload))?;
        let header = json!({"generated_at":clock.now,"window":{"since":clock.window()[0],"until":clock.window()[1]},
            "sources":{"transcript_files_in_window":collection.sessions.len(),"include_subagents":args.include_subagents},
            "notes":"tokens sum input, cache read, cache creation and output per unique assistant message; moru_injected_tokens_est is chars/4 of Moru hook context, plain-text hook stdout and Moru PreToolUse denial reasons, an approximation rather than a tokenizer count."});
        let ReportValue::Object(mut result) = PythonJson::parse(&header.to_string())? else {
            return None;
        };
        for (key, value) in analysis.as_object()?.iter() {
            result.insert(key.clone(), value.clone());
        }
        let timings = Path::new(&args.timings);
        let timings = match fs::metadata(timings) {
            Ok(metadata) => {
                let bytes = OverheadProcess::read_explicit(timings, &metadata)?;
                OverheadTimings::read(&Text::universal_newlines(&String::from_utf8_lossy(&bytes)))?
            }
            Err(_) => OverheadTimings::read("")?,
        };
        result.insert("timings_jsonl".into(), timings);
        let leaders = Self::leaders(&collection.shared);
        let leaders = PythonJson::parse(&leaders?.to_string())?;
        for (key, value) in leaders.as_object()?.iter() {
            result.insert(key.clone(), value.clone());
        }
        Some(ReportValue::Object(result))
    }
    fn hook_latency(hooks: &Value) -> Option<ReportValue> {
        let mut latency = Object::new();
        for (hook, values) in hooks.as_object()? {
            let samples = values
                .as_array()?
                .iter()
                .map(|value| {
                    let number = match value.as_str() {
                        Some("Infinity") => f64::INFINITY,
                        Some("-Infinity") => f64::NEG_INFINITY,
                        _ => value.as_f64()?,
                    };
                    Some(ReportValue::Number(Number::Float(number)))
                })
                .collect::<Option<Vec<_>>>()?;
            latency.insert(hook.clone(), ReportValue::Array(samples));
        }
        Some(ReportValue::Object(latency))
    }
    pub(crate) fn leaders(shared: &Value) -> Option<Value> {
        Some(json!({
            "top_policy_notes": Self::common(shared.get("notes")?)?,
            "top_hook_denials": Self::common(shared.get("denials")?)?,
        }))
    }

    fn common(counter: &Value) -> Option<Value> {
        let mut items: Vec<_> = counter.as_object()?.iter().collect();
        if items.iter().any(|(_, count)| !count.is_i64()) {
            return None;
        }
        items.sort_by(|a, b| b.1.as_i64().cmp(&a.1.as_i64()));
        Some(Value::Array(
            items
                .into_iter()
                .take(5)
                .map(|(message, count)| json!({"count":count,"message":message}))
                .collect(),
        ))
    }
}
