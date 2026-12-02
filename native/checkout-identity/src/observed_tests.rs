//! owner: shell test-command verification and observed-test record evaluation;
//! allowed imports: Rust stdlib only;
//! forbidden imports: subprocess execution, network access, or file mutation;
//! callers/tests: core_profile_cli, unit tests in this module;
//! verification: cargo test observed_tests.

const NON_EXEC_FLAGS: &[&str] = &[
    "--version",
    "-V",
    "--help",
    "-h",
    "--collect-only",
    "--co",
    "--list-tests",
    "--dry-run",
];

const DIRECT_TEST_RUNNERS: &[&str] = &[
    "pytest",
    "py.test",
    "vitest",
    "jest",
    "mocha",
    "ava",
    "tap",
    "rspec",
    "phpunit",
    "ctest",
    "nosetests",
    "tox",
    "nox",
    "bats",
    "playwright",
    "cypress",
];

const NON_TEST_BUILTINS: &[&str] = &[
    "echo", "printf", "cat", "grep", "rg", "sed", "awk", "head", "tail", "ls", "pwd", "true",
    "false", "exit", "export", "unset", "cd", "set",
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ShellSegment {
    pub tokens: Vec<String>,
    pub sep_after: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ObservedRecord {
    pub command: String,
    pub exit_code: i64,
    pub worktree_fingerprint: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ObservedVerdict {
    Passed(String),
    Failed(String),
    Stale(String),
    Missing,
}

pub fn split_shell_segments(command: &str) -> Option<Vec<ShellSegment>> {
    let mut segments = Vec::new();
    let mut tokens: Vec<String> = Vec::new();
    let mut cur = String::new();
    let mut in_token = false;
    let mut quote: Option<char> = None;
    let chars: Vec<char> = command.chars().collect();
    let mut i = 0;

    let flush_token = |cur: &mut String, in_token: &mut bool, tokens: &mut Vec<String>| {
        if *in_token {
            tokens.push(std::mem::take(cur));
            *in_token = false;
        }
    };

    while i < chars.len() {
        let ch = chars[i];
        if let Some(q) = quote {
            if q == '\'' {
                if ch == '\'' {
                    quote = None;
                } else {
                    cur.push(ch);
                }
            } else if ch == '\\' && i + 1 < chars.len() {
                i += 1;
                cur.push(chars[i]);
            } else if ch == '"' {
                quote = None;
            } else {
                cur.push(ch);
            }
            i += 1;
            continue;
        }
        match ch {
            '\'' | '"' => {
                quote = Some(ch);
                in_token = true;
            }
            '\\' if i + 1 < chars.len() => {
                i += 1;
                cur.push(chars[i]);
                in_token = true;
            }
            '#' if !in_token => {
                while i < chars.len() && chars[i] != '\n' {
                    i += 1;
                }
                continue;
            }
            ' ' | '\t' | '\r' => {
                flush_token(&mut cur, &mut in_token, &mut tokens);
            }
            '\n' | ';' => {
                flush_token(&mut cur, &mut in_token, &mut tokens);
                if !tokens.is_empty() {
                    segments.push(ShellSegment {
                        tokens: std::mem::take(&mut tokens),
                        sep_after: ";".to_owned(),
                    });
                }
            }
            '&' | '|' => {
                flush_token(&mut cur, &mut in_token, &mut tokens);
                let sep = if i + 1 < chars.len() && chars[i + 1] == ch {
                    i += 1;
                    format!("{ch}{ch}")
                } else {
                    ch.to_string()
                };
                if !tokens.is_empty() {
                    segments.push(ShellSegment {
                        tokens: std::mem::take(&mut tokens),
                        sep_after: sep,
                    });
                } else if !segments.is_empty() {
                    return None;
                }
            }
            _ => {
                cur.push(ch);
                in_token = true;
            }
        }
        i += 1;
    }
    if quote.is_some() {
        return None;
    }
    flush_token(&mut cur, &mut in_token, &mut tokens);
    if !tokens.is_empty() {
        segments.push(ShellSegment {
            tokens,
            sep_after: String::new(),
        });
    }
    Some(segments)
}

fn strip_env_and_wrappers(tokens: &[String]) -> &[String] {
    let mut idx = 0;
    while idx < tokens.len() {
        let tok = tokens[idx].as_str();
        if tok == "env" || tok == "time" || tok == "command" {
            idx += 1;
            continue;
        }
        if tok.contains('=') && !tok.starts_with('-') && !tok.starts_with('/') {
            idx += 1;
            continue;
        }
        break;
    }
    &tokens[idx..]
}

fn is_test_segment(tokens: &[String]) -> bool {
    let effective = strip_env_and_wrappers(tokens);
    let Some(first) = effective.first() else {
        return false;
    };
    if first == "!" {
        return false;
    }
    let bin = first.rsplit('/').next().unwrap_or(first).to_ascii_lowercase();
    if NON_TEST_BUILTINS.contains(&bin.as_str()) {
        return false;
    }
    if effective.iter().skip(1).any(|a| NON_EXEC_FLAGS.contains(&a.as_str())) {
        return false;
    }
    if DIRECT_TEST_RUNNERS.contains(&bin.as_str()) {
        return true;
    }
    let rest: Vec<String> = effective.iter().skip(1).map(|s| s.to_ascii_lowercase()).collect();
    match bin.as_str() {
        "python" | "python3" | "py" => {
            rest.windows(2).any(|w| w[0] == "-m" && matches!(w[1].as_str(), "unittest" | "pytest"))
        }
        "cargo" | "go" | "swift" | "dotnet" | "mix" | "deno" | "bun" => {
            rest.first().is_some_and(|s| s == "test")
        }
        "npm" | "pnpm" | "yarn" => {
            matches!(rest.first().map(String::as_str), Some("test"))
                || rest.windows(2).any(|w| w[0] == "run" && w[1].starts_with("test"))
        }
        "npx" => rest.first().is_some_and(|s| DIRECT_TEST_RUNNERS.contains(&s.as_str())),
        "gradle" | "gradlew" | "mvn" | "mvnw" => rest.iter().any(|a| a == "test" || a.ends_with(":test")),
        _ => false,
    }
}

pub fn is_verifiable_test_command(command: &str) -> bool {
    let Some(segments) = split_shell_segments(command) else {
        return false;
    };
    if segments.is_empty() {
        return false;
    }
    let mut pipefail = false;
    let mut saw_test = false;
    for (idx, seg) in segments.iter().enumerate() {
        let effective = strip_env_and_wrappers(&seg.tokens);
        if effective.first().is_some_and(|t| t == "!") {
            return false;
        }
        if effective.first().is_some_and(|t| t == "set")
            && effective.windows(2).any(|w| w[0] == "-o" && w[1] == "pipefail")
        {
            pipefail = true;
        }
        let has_next = idx + 1 < segments.len();
        if has_next {
            match seg.sep_after.as_str() {
                "&&" => {}
                "|" if pipefail => {}
                _ => return false,
            }
        } else if matches!(seg.sep_after.as_str(), "&" | "||" | "|") {
            return false;
        }
        if is_test_segment(&seg.tokens) {
            saw_test = true;
        }
    }
    saw_test
}

#[allow(dead_code)]
pub fn evaluate_observed_records(
    records: &[ObservedRecord],
    current_fingerprint: &str,
) -> ObservedVerdict {
    if current_fingerprint.trim().is_empty() {
        return ObservedVerdict::Missing;
    }
    for rec in records.iter().rev() {
        if !is_verifiable_test_command(&rec.command) {
            continue;
        }
        if rec.worktree_fingerprint != current_fingerprint {
            return ObservedVerdict::Stale(rec.command.clone());
        }
        return if rec.exit_code == 0 {
            ObservedVerdict::Passed(rec.command.clone())
        } else {
            ObservedVerdict::Failed(rec.command.clone())
        };
    }
    ObservedVerdict::Missing
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_command_parser_blocks_bypasses_and_allows_real_tests() {
        assert!(is_verifiable_test_command("pytest -v tests/"));
        assert!(is_verifiable_test_command("python3 -m unittest tests/test_a.py"));
        assert!(is_verifiable_test_command("cd /tmp/repo && cargo test --lib"));
        assert!(is_verifiable_test_command("set -o pipefail && pytest tests/ | tail -n 20"));

        // Bypass negative controls
        assert!(!is_verifiable_test_command("pytest\necho ok"));
        assert!(!is_verifiable_test_command("pytest tests/ || true"));
        assert!(!is_verifiable_test_command("pytest tests/; echo ok"));
        assert!(!is_verifiable_test_command("pytest tests/ &"));
        assert!(!is_verifiable_test_command("! pytest tests/"));
        assert!(!is_verifiable_test_command("pytest tests/ | tail -n 20"));
        assert!(!is_verifiable_test_command("pytest --version"));
        assert!(!is_verifiable_test_command("pytest --collect-only"));
        assert!(!is_verifiable_test_command("echo pytest"));
    }

    #[test]
    fn evaluate_observed_records_uses_latest_test_and_fresh_fingerprint() {
        let recs = vec![
            ObservedRecord {
                command: "pytest tests/".into(),
                exit_code: 0,
                worktree_fingerprint: "fp1".into(),
            },
            ObservedRecord {
                command: "ls -la".into(),
                exit_code: 0,
                worktree_fingerprint: "fp1".into(),
            },
        ];
        assert_eq!(
            evaluate_observed_records(&recs, "fp1"),
            ObservedVerdict::Passed("pytest tests/".into())
        );
        assert_eq!(
            evaluate_observed_records(&recs, "fp2"),
            ObservedVerdict::Stale("pytest tests/".into())
        );
        assert_eq!(evaluate_observed_records(&recs, ""), ObservedVerdict::Missing);
    }
}
