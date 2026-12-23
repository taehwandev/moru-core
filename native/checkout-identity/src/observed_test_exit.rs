//! owner: Claude test completion status; allowed imports: PythonText, serde_json, std;
//! forbidden imports: filesystem, process and network;
//! callers/tests: ObservedTestPolicy and test_agent_observed_tests; verification: exit status parity.
use crate::python_text::PythonText;
use serde_json::{Map, Value};

pub(super) fn claude_exit_code(root: &Map<String, Value>) -> Option<i64> {
    let yes = Value::Bool(true);
    if root
        .get("tool_input")
        .and_then(|ti| ti.get("run_in_background"))
        == Some(&yes)
    {
        return Some(1);
    }
    if root.get("is_interrupt") == Some(&yes) {
        return Some(130);
    }
    let response = root.get("tool_response");
    let field = |key: &str| response.and_then(|r| r.get(key));
    let failure = root.get("hook_event_name").and_then(Value::as_str) == Some("PostToolUseFailure");
    if !failure {
        if field("interrupted") == Some(&yes) {
            return Some(130);
        }
        if field("is_error") == Some(&yes) {
            return Some(1);
        }
    }
    // JSON integers outside i64 may arrive as u64 or float. Python still
    // holds the original integer, so defer instead of synthesizing success.
    if let Some(number) = field("exit_code").filter(|v| v.is_number()) {
        let code = number.as_i64()?;
        if !failure || code != 0 {
            return Some(code);
        }
    }
    if !failure {
        return Some(0);
    }
    failure_code(root.get("error").and_then(Value::as_str).unwrap_or(""))
}

fn failure_code(error: &str) -> Option<i64> {
    // Match the first Python re.IGNORECASE exit\s+code\s+(\d+).
    let lower: String = error
        .chars()
        .map(|c| match c {
            'İ' | 'ı' => 'i',
            _ => c.to_ascii_lowercase(),
        })
        .collect();
    for (start, _) in lower.match_indices("exit") {
        let suffix = &lower[start + 4..];
        let word = suffix.trim_start_matches(PythonText::whitespace);
        if word.len() == suffix.len() {
            continue;
        }
        let Some(after) = word.strip_prefix("code") else {
            continue;
        };
        let digits = after.trim_start_matches(PythonText::whitespace);
        if digits.len() == after.len() {
            continue;
        }
        let mut code = 0_i64;
        let mut count = 0;
        for c in digits.chars() {
            let Some(digit) = PythonText::decimal_value(c) else {
                break;
            };
            count += 1;
            if count > 640 {
                return None;
            }
            code = code.checked_mul(10)?.checked_add(i64::from(digit))?;
        }
        if count > 0 {
            return Some(code.max(1));
        }
    }
    Some(1)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn first_failure_and_overflow() {
        assert_eq!(failure_code("Exit\u{a0}Code\u{2003}２٣"), Some(23));
        assert_eq!(failure_code("EXİT code １２"), Some(12));
        assert_eq!(failure_code("exit code ０ exit code 7"), Some(1));
        assert_eq!(failure_code("exit code 9223372036854775808"), None);
        assert_eq!(failure_code("exit code x EXIT code 42"), Some(42));
    }

    #[test]
    fn unsafe_numbers_defer_and_interrupts_take_priority() {
        let code = |root: Value| claude_exit_code(root.as_object().unwrap());
        assert_eq!(code(json!({"tool_response":{"exit_code":u64::MAX}})), None);
        assert_eq!(code(json!({"tool_response":{"exit_code":1.0e25}})), None);
        assert_eq!(
            code(json!({"tool_response":{"exit_code":0,"interrupted":true}})),
            Some(130)
        );
        assert_eq!(
            code(
                json!({"hook_event_name":"PostToolUseFailure","error":"exit code 3",
            "tool_response":{"exit_code":-9}})
            ),
            Some(-9)
        );
        assert_eq!(code(json!({"tool_response":{}})), Some(0));
    }
}
