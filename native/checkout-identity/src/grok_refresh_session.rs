//! owner: refresh session formatting; allowed imports: serde_json, grok_refresh_line;
//! forbidden imports: filesystem, environment, process; callers/tests: completion_process,
//! test_grok_statusline_policy_native; verification: rustfmt and offline statusline tests.
use serde_json::{json, Value};

pub(super) fn compose(payload: &Value) -> Option<Value> {
    let mut segments = payload.get("segments")?.as_array()?.clone();
    let cost = payload.get("total")?.as_f64()?;
    let tokens = payload.get("tokens")?.as_f64()?;
    if payload.as_object()?.len() != 3 || segments.len() != 5 || tokens <= 0.0 {
        return None;
    }
    let count = if tokens >= 1_000_000.0 {
        format!("{:.1}M", tokens / 1_000_000.0)
    } else if tokens >= 1_000.0 {
        format!("{:.0}k", tokens / 1_000.0)
    } else {
        format!("{tokens:.0}")
    };
    let session = if cost >= 0.005 {
        format!("${cost:.2} {count} tok")
    } else {
        format!("{count} tok")
    };
    segments.insert(3, Value::String(session));
    super::grok_refresh_line::compose(&json!({"segments":segments}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rounds_ties_to_even_and_keeps_session_before_limit() {
        for (tokens, expected) in [(2500, "2k"), (3500, "4k"), (1250000, "1.2M")] {
            let p = json!({"segments":["G","","","limit",""],"total":0.004,"tokens":tokens});
            assert_eq!(
                compose(&p),
                Some(json!({"line":format!("G · {expected} tok · limit")}))
            );
        }
    }
}
