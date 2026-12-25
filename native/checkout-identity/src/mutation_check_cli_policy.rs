//! owner: MutationCheckCliPolicy; allowed imports: serde_json and crate::python_text::PythonText;
//! forbidden imports: filesystem, subprocesses, environment, or clocks;
//! callers/tests: mutation_check_policy.rs, scripts/mutation-check.py, mutation_check_policy_tests.rs, test_mutation_check_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_mutation_check tests.test_mutation_check_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Value};

const FLAGS: &[&str] = &["--help", "--spec", "--test", "--root"];

pub(super) struct MutationCheckCliPolicy;

impl MutationCheckCliPolicy {
    pub(super) fn parse(payload: &Value) -> Option<Value> {
        let argv = payload
            .as_object()?
            .get("argv")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<&str>>>()?;
        let (mut spec, mut test, mut root) = (None, None, None);
        let (mut extras, mut after_dd, mut idx) = (Vec::new(), false, 0usize);
        while idx < argv.len() {
            let tok = argv[idx];
            idx += 1;
            if after_dd {
                extras.push(tok);
                continue;
            }
            if tok == "--" {
                after_dd = true;
                continue;
            }
            if tok == "-h" || (tok.starts_with("-hh") && tok[1..].bytes().all(|byte| byte == b'h'))
            {
                return Some(reply("help", None, None, None, 0, None, None));
            }
            if tok.starts_with("-h") {
                return None;
            }
            let (name, inline) = tok
                .split_once('=')
                .map_or((tok, None), |(k, v)| (k, Some(v)));
            let option = match_flag(name);
            let Some(option) = option else {
                extras.push(tok);
                continue;
            };
            if option == "--help" {
                return Some(if inline.is_some() {
                    err("ignored_argument", "-h/--help")
                } else {
                    reply("help", None, None, None, 0, None, None)
                });
            }
            let value = match inline {
                Some(v) => v,
                None if idx < argv.len() && PythonText::ordinary_option_value(argv[idx]) => {
                    let v = argv[idx];
                    idx += 1;
                    v
                }
                None => return Some(err("expected_argument", option)),
            };
            match option {
                "--spec" => spec = Some(if value.is_empty() { "." } else { value }),
                "--test" => test = Some(value),
                "--root" => root = Some(if value.is_empty() { "." } else { value }),
                _ => return None,
            }
        }
        let mut missing = Vec::new();
        if spec.is_none() {
            missing.push("--spec");
        }
        if test.is_none() {
            missing.push("--test");
        }
        if !missing.is_empty() {
            return Some(err("missing_required", &missing.join(", ")));
        }
        if !extras.is_empty() {
            return Some(err("unrecognized_arguments", &extras.join(" ")));
        }
        Some(reply("ok", spec, test, root, 0, None, None))
    }
}

fn match_flag(name: &str) -> Option<&'static str> {
    if name.len() < 3 || !name.starts_with("--") {
        return None;
    }
    FLAGS.iter().copied().find(|flag| flag.starts_with(name))
}

fn reply(
    status: &str,
    spec: Option<&str>,
    test: Option<&str>,
    root: Option<&str>,
    exit_code: i64,
    kind: Option<&str>,
    detail: Option<&str>,
) -> Value {
    json!({
        "status": status, "spec": spec, "test": test, "root": root,
        "exit_code": exit_code, "error_kind": kind, "error_detail": detail,
    })
}

fn err(kind: &str, detail: &str) -> Value {
    reply("error", None, None, None, 2, Some(kind), Some(detail))
}
