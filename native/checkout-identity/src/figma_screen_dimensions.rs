//! owner: Figma bundle screen geometry; allowed imports: bounded JSON and
//! shared rounding; forbidden imports: network and filesystem; callers/tests:
//! FigmaProcess screen probe and synthetic dimension tests; verification:
//! offline native and Python reference parity.
use super::number::round_number;
use crate::python_json::{PythonJson, Value};
use serde_json::{json, Value as Receipt};

pub(super) fn calculate(text: &str) -> Option<Receipt> {
    let input = PythonJson::parse(text)?;
    let mut pairs = Vec::new();
    for row in input.as_array()? {
        let [width, height] = row.as_array()?.as_slice() else {
            return None;
        };
        pairs.push(format!("[{},{}]", dimension(width)?, dimension(height)?));
    }
    Some(json!({"dimensions_json": format!("[{}]", pairs.join(","))}))
}

fn dimension(value: &Value) -> Option<String> {
    match value {
        Value::Number(number) => Some(round_number(number)?.text()),
        _ => Some("null".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_order_and_python_rounding() {
        let result =
            calculate(r#"[[2.675,7.9998],[true,null],[-1.125,9007199254740993],[0.001,"32"]]"#);
        assert_eq!(
            result,
            Some(
                json!({"dimensions_json":"[[2.67,8],[null,null],[-1.12,9007199254740993],[0.0,null]]"})
            )
        );
    }

    #[test]
    fn integral_floats_keep_their_represented_value() {
        assert_eq!(
            calculate("[[9007199254740992.0,-9223372036854775808.0],[9.223372036854775e18,-0.0]]"),
            Some(
                json!({"dimensions_json":"[[9007199254740992,-9223372036854775808],[9223372036854774784,0]]"})
            )
        );
        assert!(calculate("[[NaN,1]]").is_none());
    }

    #[test]
    fn unsupported_input_defers_the_whole_batch() {
        assert!(calculate("[[3,4],[1]]").is_none());
        assert!(calculate("[[3,4],[9223372036854775808.0,1]]").is_none());
    }
}
