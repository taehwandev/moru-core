//! owner: Codex exec literal escapes; allowed imports: serde_json and std;
//! forbidden imports: filesystem, process and environment;
//! callers/tests: completion_process and test_codex_exec_workdir;
//! verification: focused transcript tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn decode(payload: &Value) -> Option<Value> {
    let runs = payload.get("runs")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(1..=128).contains(&runs.len()) {
        return None;
    }
    let mut budget = 4096usize;
    let mut decoded = Vec::with_capacity(runs.len());
    for run in runs {
        let raw = run.as_str()?;
        budget = budget.checked_sub(raw.len())?;
        if raw.is_empty() || !raw.is_ascii() {
            return None;
        }
        // Only escape tokens are admitted. Decode adjacent UTF-16 pairs together.
        let mut rest = raw.as_bytes();
        while !rest.is_empty() {
            if rest.first() != Some(&b'\\') {
                return None;
            }
            let width = if *rest.get(1)? == b'u' { 6 } else { 2 };
            rest = rest.get(width..)?;
        }
        decoded.push(serde_json::from_str::<String>(&format!("\"{raw}\"")).ok()?);
    }
    Some(json!({"decoded": decoded}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paired_and_invalid_escapes() {
        let input = json!({"runs":[r"\uD83D\uDE80",r"\n\t"]});
        assert_eq!(decode(&input), Some(json!({"decoded":["🚀","\n\t"]})));
        for invalid in ["plain", r"\uD800", r"\q", r"\ntext"] {
            assert_eq!(decode(&json!({"runs":[invalid]})), None);
        }
    }
}
