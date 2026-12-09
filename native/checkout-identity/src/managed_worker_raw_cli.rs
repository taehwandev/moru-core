//! Owner: literal managed-worker CLI launch classification.
//! Allowed imports: std and JSON. Forbidden: shell execution and filesystem access.
//! Callers/tests: completion probe and visible-worker hook. Verification: direct,
//! metadata and wrapper cases, plus shell-program deferral.

use serde_json::{json, Value};

pub(super) fn raw_cli(payload: &Value) -> Option<Value> {
    let command = payload.get("command")?.as_str()?;
    Some(json!({"raw": literal_raw_cli(command)?}))
}

fn literal_raw_cli(command: &str) -> Option<bool> {
    if command.len() > 4096
        || !command.is_ascii()
        || command
            .bytes()
            .any(|c| c.is_ascii_control() && c != b'\t' || b";|&()<>\"\\`".contains(&c))
    {
        return None;
    }
    let mut words = command.split_ascii_whitespace();
    while let Some(word) = words.next() {
        match word {
            "exec" | "nohup" | "setsid" | "env" | "command" | "time" | "then" | "do" => {}
            "timeout" => {
                words.next()?;
            }
            _ if shell_assignment(word) => {}
            _ => {
                if word.contains('\'') {
                    return None;
                }
                let runtime = word.rsplit('/').next()?;
                return Some(
                    matches!(runtime, "claude" | "codex" | "agy" | "agy-real" | "grok")
                        && !matches!(
                            words.next(),
                            Some("--help" | "-h" | "--version" | "-V" | "execpolicy")
                        ),
                );
            }
        }
    }
    Some(false)
}

fn shell_assignment(word: &str) -> bool {
    let Some((name, _)) = word.split_once('=') else {
        return false;
    };
    let mut name = name.bytes();
    name.next()
        .is_some_and(|first| first.is_ascii_alphabetic() || first == b'_')
        && name.all(|c| c.is_ascii_alphanumeric() || c == b'_')
}

#[cfg(test)]
mod tests {
    use super::literal_raw_cli;

    #[test]
    fn classifies_literal_worker_and_defers_shell_programs() {
        for command in [
            "agy -p ''",
            "codex exec ''",
            "env X=1 /bin/grok -p",
            "timeout 20 claude",
        ] {
            assert_eq!(literal_raw_cli(command), Some(true), "{command}");
        }
        for command in [
            "moru codex --harness -- exec",
            "grok --version",
            "echo grok",
            "codex execpolicy check",
        ] {
            assert_eq!(literal_raw_cli(command), Some(false), "{command}");
        }
        for command in ["cd . && agy -p ''", "grok -p \"hi\"", "echo x\nclaude -p"] {
            assert_eq!(literal_raw_cli(command), None, "{command}");
        }
    }
}
