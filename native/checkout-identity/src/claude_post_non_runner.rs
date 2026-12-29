//! owner: literal non-runner exclusion for Bash observations;
//! allowed imports: observed runner names, PythonText and std;
//! forbidden imports: test attestation, shell execution and state;
//! callers/tests: claude_post_tool and test_native_post_bash;
//! verification: Python token boundaries, refusal before effects and history parity.
use crate::{
    observed_test_runners::{DIRECT_RUNNERS, PKG_MANAGERS, SUBCOMMANDS},
    python_text::PythonText,
};

// Python uses shlex with punctuation_chars=";&|\n". Its optional native
// observer also splits shell segments. Require the same tokens from both,
// even for quoted operators. No attempt to decide whether a test ran.
pub(super) fn excludes(command: &str) -> bool {
    if command.contains(['\0', 'K']) {
        return false;
    }
    let mut tail = command.trim_matches(PythonText::whitespace);
    if tail != command.trim() {
        return false;
    }
    let mut words = Vec::new();
    while !tail.is_empty() {
        if tail.starts_with([';', '&', '|', '\n']) {
            // Both observers can attach a single '&' to a preceding
            // redirect token, even when its '>' came from quotes.
            if (tail.starts_with('&') && !tail.starts_with("&&")) || !ordinary(&words) {
                return false;
            }
            words.clear();
            tail = tail
                .strip_prefix("&&")
                .or_else(|| tail.strip_prefix("||"))
                .unwrap_or(&tail[1..]);
        } else {
            let word;
            if tail.starts_with(['\'', '"']) {
                let quote = tail.as_bytes()[0] as char;
                let Some((value, rest)) = tail[1..].split_once(quote) else {
                    return false;
                };
                if (quote == '"' && value.contains('\\'))
                    || matches!(value, ";" | "&&" | "||" | "&" | "|" | "\n")
                {
                    return false;
                }
                (word, tail) = (value, rest);
            } else {
                let len = tail
                    .bytes()
                    .take_while(|b| b.is_ascii_alphanumeric() || b"_-./~*?=".contains(b))
                    .count();
                if len == 0 {
                    return false;
                }
                (word, tail) = tail.split_at(len);
            }
            if !tail.is_empty() && !tail.starts_with([' ', '\t', '\r', ';', '&', '|', '\n']) {
                return false;
            }
            words.push(word);
        }
        tail = tail.trim_start_matches([' ', '\t', '\r']);
    }
    ordinary(&words)
}

// No wrappers or assignments. Check subcommands in their actual slot,
// ignoring runner names in filenames, script arguments and messages.
fn ordinary(words: &[&str]) -> bool {
    let Some((program, args)) = words.split_first() else {
        return false;
    };
    if !program.is_ascii()
        || program.contains('=')
        || matches!(
            *program,
            "env" | "time" | "command" | "exec" | "timeout" | "uv" | "poetry" | "pipenv"
        )
    {
        return false;
    }
    let name = program
        .rsplit('/')
        .next()
        .unwrap_or_default()
        .to_ascii_lowercase();
    let name = name.as_str();
    if name.is_empty()
        || DIRECT_RUNNERS.contains(&name)
        || PKG_MANAGERS.contains(&name)
        || name == "gradlew"
    {
        return false;
    }
    if name.starts_with("python") {
        return !args.contains(&"-m") && !args.contains(&"validate");
    }
    if name == "git" {
        return args.first() != Some(&"diff") || !args.contains(&"--check");
    }
    if name == "node" {
        return !args.contains(&"--test");
    }
    !SUBCOMMANDS.iter().any(|(runner, commands)| {
        name == *runner
            && args
                .first()
                .is_some_and(|arg| commands.iter().any(|sub| arg.eq_ignore_ascii_case(sub)))
    })
}
