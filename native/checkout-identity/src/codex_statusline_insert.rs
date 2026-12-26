//! owner: Codex unset status line insertion; allowed imports: std, serde_json;
//! forbidden imports: filesystem, process, environment; callers/tests: completion_process,
//! test_codex_statusline_setup_policy_native; verification: rustfmt and layout fixtures.

use serde_json::{json, Value};

pub(super) fn plan(input: &Value) -> Option<Value> {
    let len = input.get("length")?.as_u64()?;
    let first = input.get("first_table")?.as_u64()?;
    let newline = input.get("newline")?.as_bool()?;
    let conflict = input.get("conflict")?.as_bool()?;
    let nested = input.get("nested")?.as_bool()?;
    if input.as_object()?.len() != 6 || first > len {
        return None;
    }
    let (offset, prefix) = match input.get("tui_end")? {
        Value::Null if conflict => return Some(json!({"offset": null, "prefix": ""})),
        Value::Null if nested => (first, "tui."),
        Value::Null if len == 0 => (len, "[tui]\n"),
        Value::Null if newline => (len, "\n[tui]\n"),
        Value::Null => (len, "\n\n[tui]\n"),
        end => {
            let end = end.as_u64()?;
            if end <= first || end > len {
                return None;
            }
            if end == len {
                (len, "\n")
            } else {
                (end + 1, "")
            }
        }
    };
    Some(json!({"offset": offset, "prefix": prefix}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn conflict_precedes_dotted_insertion() {
        let mut facts = json!({"length":12,"first_table":2,"tui_end":null,
            "newline":false,"nested":true,"conflict":true});
        assert_eq!(plan(&facts), Some(json!({"offset":null,"prefix":""})));
        facts["conflict"] = json!(false);
        assert_eq!(plan(&facts), Some(json!({"offset":2,"prefix":"tui."})));
        facts["tui_end"] = json!(13);
        assert!(plan(&facts).is_none());
    }
}
