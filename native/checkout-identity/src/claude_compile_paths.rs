//! owner: Claude Python compile command operands.
//! allowed imports: serde_json and std.
//! forbidden imports: filesystem, environment, process execution.
//! callers/tests: completion_process and test_claude_bash_policy_native.
//! verification: focused operand parity tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let module = payload.get("module")?.as_str()?;
    let args = payload.get("arguments")?.as_array()?;
    if payload.as_object()?.len() != 2 || !matches!(module, "py_compile" | "compileall") {
        return None;
    }
    let mut words = args.iter().map(Value::as_str);
    let mut paths = Vec::new();
    let mut operands = false;
    while let Some(word) = words.next() {
        let word = word?;
        if operands || !word.starts_with('-') {
            paths.push(word);
        } else if word == "--" {
            operands = true;
        } else if module == "py_compile" {
            if !matches!(word, "-q" | "--quiet" | "--help" | "-h") {
                return None;
            }
        } else if word.starts_with("--") {
            let (name, value) = word
                .split_once('=')
                .map_or((word, None), |(k, v)| (k, Some(v)));
            match name {
                "--hardlink-dupes" | "--help" if value.is_none() => (),
                "--workers" | "--invalidation-mode" => {
                    if value.is_none() {
                        words.next()??;
                    }
                }
                _ => return None,
            }
        } else {
            match *word.as_bytes().get(1)? {
                flag @ (b'd' | b's' | b'p' | b'e' | b'r' | b'x' | b'j' | b'o') => {
                    let value = if word.len() == 2 {
                        words.next()??
                    } else {
                        &word[2..]
                    };
                    if matches!(flag, b'd' | b's' | b'p' | b'e') {
                        paths.push(value);
                    }
                }
                _ if word[1..].bytes().all(|b| b"lfqb".contains(&b)) => (),
                _ => return None,
            }
        }
    }
    Some(json!({"paths": paths}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_named_paths_and_declines_hidden_inputs() {
        let parse = |args: Value| probe(&json!({"module":"compileall","arguments":args}));
        assert_eq!(
            parse(json!(["-fq", "-dout", "--workers", "2", "src", "--", "-x"])),
            Some(json!({"paths":["out","src","-x"]}))
        );
        for args in [
            json!(["-"]),
            json!(["-i", "list"]),
            json!(["-d"]),
            json!(["-λ"]),
        ] {
            assert_eq!(parse(args), None);
        }
    }
}
