// owner: AGY statusline output; allowed imports: serde_json;
// forbidden imports: filesystem, network, subprocess, environment;
// callers/tests: completion_process.rs, agy_statusline_policy.rs, test_agy_statusline_policy_native.py;
// verification: python3 -m unittest discover -s tests -p 'test_agy_statusline*.py'

use serde_json::{json, Value};

pub(super) struct AgyStatuslineOutput;

impl AgyStatuslineOutput {
    pub(super) fn compose(mine: &str, chained: &str) -> String {
        match (mine.is_empty(), chained.is_empty()) {
            (true, _) => chained.to_owned(),
            (_, true) => mine.to_owned(),
            _ => format!("{mine}  {chained}"),
        }
    }

    pub(super) fn admission(line: &str) -> Value {
        json!({"write_stdout": !line.is_empty(), "exit_code": 0})
    }

    pub(super) fn plan(payload: &Value) -> Option<Value> {
        if payload.as_object()?.len() != 2 {
            return None;
        }
        let line = Self::compose(
            payload.get("mine")?.as_str()?,
            payload.get("chained")?.as_str()?,
        );
        let mut output = Self::admission(&line);
        output["line"] = Value::String(line);
        Some(output)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_separator_and_no_implicit_newline() {
        assert_eq!(AgyStatuslineOutput::compose("모델", "a\nb"), "모델  a\nb");
        assert_eq!(AgyStatuslineOutput::compose("", "only"), "only");
        assert_eq!(
            AgyStatuslineOutput::plan(&json!({"mine":"","chained":""})),
            Some(json!({"line":"","write_stdout":false,"exit_code":0}))
        );
        assert!(AgyStatuslineOutput::plan(&json!({"mine":"","chained":false})).is_none());
    }
}
