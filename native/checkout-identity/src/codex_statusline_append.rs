//! owner: existing status_line array punctuation; allowed imports: serde_json;
//! forbidden imports: filesystem, environment, process; callers/tests: completion_process,
//! test_codex_statusline_setup_policy_native; verification: rustfmt and TOML fixtures.
use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let length = payload.get("length")?.as_u64()?;
    let last = match payload.get("last")? {
        Value::Null => None,
        index => Some(index.as_u64()?),
    };
    let comma = payload.get("comma")?.as_bool()?;
    let multiline = payload.get("multiline")?.as_bool()?;
    let blank = payload.get("blank")?.as_bool()?;
    if payload.as_object()?.len() != 5
        || last.is_some_and(|i| i >= length)
        || (comma && last.is_none())
        || (blank && !multiline)
    {
        return None;
    }
    let insert = last.filter(|_| !comma).map(|i| i + 1);
    let separator = match (multiline, blank, last) {
        (true, false, _) => "\n",
        (false, _, Some(_)) => " ",
        _ => "",
    };
    Some(json!({"insert": insert, "separator": separator}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn comma_before_comment_and_blank_line_reuse() {
        let mut p = json!({"length":20,"last":4,"comma":false,"multiline":true,"blank":true});
        assert_eq!(plan(&p), Some(json!({"insert":5,"separator":""})));
        p["last"] = json!(20);
        assert!(plan(&p).is_none());
    }
}
