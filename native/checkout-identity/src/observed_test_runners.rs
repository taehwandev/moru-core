//! owner: observed test runner names and conservative exclusion;
//! allowed imports: PythonText and std; forbidden imports: shell execution and state writes;
//! callers/tests: observed_test_policy, claude_post_tool, test_native_claude_post;
//! verification: wrapped runner rejection and byte-identical non-test history.
use crate::python_text::PythonText;
use std::collections::HashSet;

pub(crate) const DIRECT_RUNNERS: &[&str] = &[
    "pytest",
    "py.test",
    "vitest",
    "jest",
    "mocha",
    "ava",
    "tap",
    "rspec",
    "phpunit",
    "xcodebuild",
    "mypy",
    "flake8",
    "eslint",
    "tsc",
    "detekt",
    "ktlint",
];
pub(crate) const SUBCOMMANDS: &[(&str, &[&str])] = &[
    ("moru-hook", &["verify"]),
    ("ruff", &["check"]),
    ("swift", &["test", "build"]),
    ("cargo", &["test", "check", "clippy"]),
    ("go", &["test", "vet"]),
    ("npx", &["vitest", "jest", "tsc", "eslint", "playwright"]),
    ("make", &["test", "check", "lint"]),
];
pub(crate) const PYTHON_MODS: &[&str] = &["unittest", "pytest", "mypy", "flake8"];
pub(crate) const PKG_MANAGERS: &[&str] = &["npm", "pnpm", "yarn", "bun"];

/// Both observers classify literal tokens, without expanding shell expressions.
/// A runner basename or required argument made of ASCII word characters can
/// only be joined across quotes and escapes. Look anywhere, even in comments,
/// masked commands and separate segments. A possible match always defers.
pub(crate) fn excludes_tests(command: &str) -> bool {
    // Kelvin sign can lowercase to ASCII k in Python.
    if command.contains(['\0', 'K']) || command.trim_matches(PythonText::whitespace).is_empty() {
        return false;
    }
    let mut text = command.replace(['\'', '"', '\\'], "");
    text.make_ascii_lowercase();
    let words: HashSet<_> = text
        .split(|c: char| !c.is_ascii_alphanumeric() && !matches!(c, '.' | '_' | '-'))
        .filter(|s| !s.is_empty())
        .collect();
    let any = |names: &[&str]| names.iter().any(|name| words.contains(name));
    !(any(DIRECT_RUNNERS)
        || any(PKG_MANAGERS)
        || any(&["gradlew"])
        || SUBCOMMANDS
            .iter()
            .any(|(name, args)| words.contains(name) && any(args))
        || (text.contains("python")
            && ((words.contains("-m") && (any(PYTHON_MODS) || words.contains("ruff")))
                || (words.contains("workflow.py") && words.contains("validate"))))
        || (words.contains("node") && words.contains("--test"))
        || (words.contains("git") && words.contains("--check")))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cannot_hide_a_runner_in_a_later_segment() {
        for name in DIRECT_RUNNERS {
            assert!(!excludes_tests(&format!("ls | env /bin/{name}")));
        }
        for (program, args) in SUBCOMMANDS {
            for arg in *args {
                assert!(!excludes_tests(&format!("pwd\n{program} {arg}")));
            }
        }
        for cmd in [
            r#"cd /tmp && p"y"'te's\t"#,
            "ls; env VAR=x timeout 3 /bin/PYTHON3 -m 'unittest'",
            "true || npm run test:ci",
            "echo '&&' pytest",
            "git diff --ch\\eck",
            "python3 scripts/workflow.py validate",
            "node '--test' || true",
            "./gradlew :app:test",
            "git status; maKe test",
            "ls\npython3 -m ruff check",
            " \t\u{1c}",
        ] {
            assert!(!excludes_tests(cmd), "{cmd}");
        }
    }

    #[test]
    fn unrelated_commands_need_no_shell_evaluation() {
        for cmd in [
            "git diff --stat | head -n 2",
            "cd src && rg name | sort; wc -l notes",
            "python3 - <<'PY'\nprint('한글')\nPY",
            "git -C project status --short 2>&1",
        ] {
            assert!(excludes_tests(cmd), "{cmd}");
        }
    }
}
