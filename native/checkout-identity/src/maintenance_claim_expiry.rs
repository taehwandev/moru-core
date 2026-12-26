//! owner: ownerless registry claim expiry; allowed imports: overhead_stamp, serde_json;
//! forbidden imports: clocks, filesystem, process; callers/tests: agent_run_registry,
//! test_agent_os_maintenance_phase2_native; verification: boundary tests and rustfmt.
use crate::overhead_stamp::OverheadStamp;
use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 3 {
        return None;
    }
    let stamp = |key: &str| {
        let raw = payload.get(key)?.as_str()?;
        if !raw.is_ascii() || raw.len() > 40 {
            return None;
        }
        let parsed = OverheadStamp::parse(raw)??;
        parsed.aware().then(|| parsed.ticks())
    };
    let window = payload.get("seconds")?.as_u64()?;
    let micros = i64::try_from(window).ok()?.checked_mul(1_000_000)?;
    let cutoff = stamp("now")?.checked_sub(micros)?;
    let expired = stamp("updated")? < cutoff;
    Some(json!({"expired": expired}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strict_cutoff_across_offsets() {
        let mut row = json!({"now":"2026-01-01T00:01:00+00:00",
            "updated":"2026-01-01T09:00:00+09:00","seconds":60});
        assert_eq!(project(&row), Some(json!({"expired":false})));
        row["updated"] = json!("2025-12-31T23:59:59.999999+00:00");
        assert_eq!(project(&row), Some(json!({"expired":true})));
        row["seconds"] = json!(u64::MAX);
        assert_eq!(project(&row), None);
    }
}
