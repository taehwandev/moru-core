//! owner: Pure Bash wrapper unwrapping and shell `-c` payload extraction for PretoolBashSyntaxPolicy.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: pretool_bash_syntax_policy and PreToolUse Bash syntax parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};

const ENV_VALUE_OPTIONS: &[&str] = &[
    "-u",
    "--unset",
    "-C",
    "--chdir",
    "-P",
    "--path",
    "-S",
    "--split-string",
];
const ENV_FLAGS: &[&str] = &[
    "-",
    "-i",
    "-0",
    "-v",
    "--ignore-environment",
    "--null",
    "--debug",
];
const OPAQUE_WRAPPERS: &[&str] = &[
    "chroot", "doas", "ionice", "nice", "script", "stdbuf", "sudo", "taskset", "timeout",
    "unbuffer", "xargs",
];

pub(super) struct PretoolBashWrapperPolicy;

impl PretoolBashWrapperPolicy {
    pub(super) fn command_behind_wrappers(tokens: &[String]) -> Value {
        let mut index = 0;
        for _ in 0..=tokens.len() {
            while index < tokens.len() && Self::is_assignment_prefix(&tokens[index]) {
                index += 1;
            }
            if index >= tokens.len() {
                return json!({"command": []});
            }
            let head = &tokens[index];
            let name = if head == "!" {
                "!"
            } else {
                Self::posix_basename(head)
            };
            let stepped = if name == "env" {
                Self::past_env_options(tokens, index + 1)
            } else if matches!(name, "!" | "command" | "exec" | "nohup" | "setsid" | "time") {
                Self::past_wrapper_options(tokens, index + 1, name)
            } else if OPAQUE_WRAPPERS.contains(&name) {
                return json!({"command": Value::Null});
            } else {
                return json!({"command": &tokens[index..]});
            };
            let Some(next) = stepped else {
                return json!({"command": Value::Null});
            };
            index = next;
        }
        json!({"command": Value::Null})
    }

    pub(super) fn shell_c_payload(tokens: &[String], mut index: usize) -> Value {
        let mut saw_option = false;
        while index < tokens.len() && tokens[index].starts_with('-') {
            let token = &tokens[index];
            if token == "--" {
                return json!({"payload": Value::Null, "readable": true});
            }
            saw_option = true;
            if !token.starts_with("--") && token[1..].contains('c') {
                return if index + 1 < tokens.len() {
                    json!({"payload": tokens[index + 1], "readable": true})
                } else {
                    json!({"payload": Value::Null, "readable": false})
                };
            }
            index += 1;
        }
        json!({"payload": Value::Null, "readable": !saw_option})
    }

    pub(super) fn valid_env_name(name: &str) -> bool {
        let bytes = name.as_bytes();
        !bytes.is_empty()
            && (bytes[0].is_ascii_alphabetic() || bytes[0] == b'_')
            && bytes[1..]
                .iter()
                .all(|&b| b.is_ascii_alphanumeric() || b == b'_')
    }

    fn past_env_options(tokens: &[String], mut index: usize) -> Option<usize> {
        while index < tokens.len() && tokens[index].starts_with('-') {
            let tok = &tokens[index];
            if tok == "--" {
                return Some(index + 1);
            }
            let opt = tok.split('=').next().unwrap_or(tok.as_str());
            if matches!(opt, "-S" | "--split-string") {
                return None;
            }
            if ENV_VALUE_OPTIONS.contains(&opt) {
                index += if tok.contains('=') { 1 } else { 2 };
            } else if ENV_FLAGS.contains(&opt) {
                index += 1;
            } else {
                return None;
            }
        }
        Some(index)
    }

    fn past_wrapper_options(tokens: &[String], mut index: usize, name: &str) -> Option<usize> {
        let (flags, values): (&[&str], &[&str]) = match name {
            "command" => (&["-p", "-v", "-V"], &[]),
            "exec" => (&["-c", "-l"], &["-a"]),
            "setsid" => (&["-c", "-f", "-w"], &[]),
            "time" => (
                &["-p", "-a", "-v", "--portability", "--verbose", "--append"],
                &["-o", "-f", "--output", "--format"],
            ),
            _ => (&[], &[]),
        };
        while index < tokens.len() && tokens[index].starts_with('-') {
            let tok = &tokens[index];
            if tok == "--" {
                return Some(index + 1);
            }
            let opt = tok.split('=').next().unwrap_or(tok.as_str());
            if values.contains(&opt) {
                index += if tok.contains('=') { 1 } else { 2 };
            } else if flags.contains(&opt) {
                index += 1;
            } else {
                return None;
            }
        }
        Some(index)
    }

    fn is_assignment_prefix(token: &str) -> bool {
        token
            .split_once('=')
            .map_or(false, |(name, _)| Self::valid_env_name(name))
    }

    fn posix_basename(path: &str) -> &str {
        let trimmed = path.trim_end_matches('/');
        if trimmed.is_empty() {
            ""
        } else {
            trimmed.rsplit('/').next().unwrap_or("")
        }
    }
}
