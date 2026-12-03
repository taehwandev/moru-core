//! owner: captured timeline projection; allowed imports: typed JSON and arithmetic;
//! forbidden imports: browser, provider, filesystem and network I/O;
//! callers/tests: judge_loaded through timeline_text, offline page verifier fixtures;
//! verification: deduplication before truncation, bounded Unicode text and final sample retention.

use serde_json::{json, Value};

pub(super) fn render(samples: &[Value]) -> Option<Value> {
    if samples.len() > 4096 {
        return None;
    }
    let mut lines = Vec::new();
    let mut previous = None;
    for sample in samples {
        let fields = sample.as_object()?;
        if fields.len() != 2 {
            return None;
        }
        let seconds = fields.get("seconds")?.as_str()?;
        let text = match fields.get("text")? {
            Value::Null if previous.is_none() => continue,
            value => value.as_str()?,
        };
        if previous == Some(text) {
            continue;
        }
        let excerpt: String = text.chars().take(160).collect();
        lines.push(format!("- {seconds}s: {excerpt}"));
        previous = Some(text);
    }
    let rendered = match lines.len() {
        0 => "(none)".to_owned(),
        1..=70 => lines.join("\n"),
        length => (0..70)
            .map(|slot| {
                let index = ((slot * (length - 1)) as f64 / 69.0).round_ties_even() as usize;
                lines[index].as_str()
            })
            .collect::<Vec<_>>()
            .join("\n"),
    };
    Some(json!({"text": rendered}))
}
