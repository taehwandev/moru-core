//! owner: Codex Stop closeout guidance; allowed imports: serde_json;
//! forbidden imports: filesystem, environment, processes and evidence readers;
//! callers/tests: completion_process and test_codex_stop_gate;
//! verification: focused Stop tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 4 {
        return None;
    }
    let path = |key: &str| {
        let text = fields.get(key)?.as_str()?;
        ((1..=4096).contains(&text.len()) && !text.contains('\0')).then_some(text)
    };
    let launcher = path("launcher")?;
    let root = path("root")?;
    let rules = path("rules")?;
    let evidence = path("evidence")?;
    let reason = format!(
        "Moru Core closeout is incomplete for this Codex session. \
         Complete every missing route gate, review, and verification, then run \
         `{launcher} finish --project {root} --rules {rules} --evidence {evidence}`. \
         Do not call finish while a route gate or fresh user authority is still \
         pending; continue the task or obtain that authority first, then complete \
         the work and gate evidence. \
         Before acting on this continuation, confirm the evidence still owns an \
         active run for this session. If a later start superseded and cancelled \
         it so it no longer owns an active run, do not revive it or call finish; \
         continue the current active run instead. \
         If the retrospective outcome is reusable_gap, complete skill-draft, \
         skill-curate, skill-review, and skill-maintenance in this same closeout \
         before retrying finish."
    );
    Some(json!({"reason": reason}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_paths_and_declines_extra_fields() {
        let mut input = json!({"launcher":"hook","root":"a b","rules":"규칙","evidence":"ev"});
        let result = project(&input).unwrap();
        assert!(result["reason"]
            .as_str()
            .unwrap()
            .contains("`hook finish --project a b --rules 규칙 --evidence ev`"));
        input["session"] = json!("unexpected");
        assert_eq!(project(&input), None);
    }
}
