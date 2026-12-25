//! owner: Codex pending publication and legacy closeout verdicts after signal checks;
//! allowed imports: PythonText and JSON; forbidden imports: state reads, writes and session selection;
//! callers/tests: completion_process, codex_stop_gate and test_codex_stop_gate;
//! verification: first and repeated Stop wire parity, invalid input decline.
use crate::python_text::PythonText;
use serde_json::{json, Value};

const STOPPED: &str = "The turn was stopped without reporting completion. ";
const LEGACY: &str = "Moru Core closeout is still incomplete after one continuation. ";

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let active = fields.get("active")?.as_bool()?;
    let reason = fields.get("reason")?.as_str()?;
    if fields.len() != 3 || reason.is_empty() || reason.len() > 32 * 1024 {
        return None;
    }
    let prefix = match fields.get("source")?.as_str()? {
        "legacy" => LEGACY,
        "publication" => "",
        _ => return None,
    };
    let output = if active {
        let text = PythonText::json_ascii(&format!("{prefix}{STOPPED}{reason}"))?;
        format!(r#"{{"continue": false, "stopReason": {text}}}"#)
    } else {
        let text = PythonText::json_ascii(reason)?;
        format!(r#"{{"decision": "block", "reason": {text}}}"#)
    };
    Some(json!({"output": output}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_repeat_ends_the_turn_without_a_second_block() {
        let mut args = json!({"source":"publication","active":false,"reason":"é"});
        assert_eq!(
            probe(&args).unwrap()["output"],
            r#"{"decision": "block", "reason": "\u00e9"}"#
        );
        args["active"] = json!(true);
        for (source, prefix) in [("publication", ""), ("legacy", LEGACY)] {
            args["source"] = json!(source);
            let reply = probe(&args).unwrap();
            let wire: Value = serde_json::from_str(reply["output"].as_str().unwrap()).unwrap();
            assert_eq!(
                wire,
                json!({"continue":false,"stopReason":format!("{prefix}{STOPPED}é")})
            );
        }
        args["active"] = json!(1);
        assert!(probe(&args).is_none());
    }
}
