//! Owner: closed Bash read sequences and stdin pipelines.
//! Allowed: literal/file/Git query helpers and std paths. Forbidden: execution,
//! writes or authority. Callers/tests: PretoolProcess, pretool_bash and
//! test_native_pretool_queries. Verification: exact replay and no-Python checks.
use crate::{literal_args::LiteralArgs, pretool_files::FileQuery};
use std::path::{Component, Path, PathBuf};

/// Return a representative executable for the shared source guard only after
/// every stage has passed its own argument, operand and shadow checks.
pub(crate) fn read_sequence(command: &str, cwd: &Path) -> Option<&'static str> {
    if command.len() > 16 * 1024
        || command.contains(['<', '>', '$', '`', '\u{2028}', '\u{2029}'])
        || command.contains("=(")
        || command.contains("__moru_substitution__")
    {
        return None;
    }
    let mut directory = cwd.to_owned();
    let mut first = None;
    let mut piped = false;
    let mut rest = command;
    for _ in 0..32 {
        let (part, separator, tail) = split_stage(rest)?;
        let program = if first.is_none() && part.split_ascii_whitespace().next() == Some("cd") {
            // Python normalizes only a leading cd joined with &&. Later or
            // conditional directory changes leave more than one possible cwd.
            if !matches!(separator, "&&" | "") || !unshadowed(cwd, "cd") {
                return None;
            }
            directory = cd_target(part, cwd)?;
            "cd"
        } else {
            read_stage(part, &directory, piped)?
        };
        first.get_or_insert(program);
        if separator.is_empty() {
            return first;
        }
        piped = separator == "|";
        rest = tail;
    }
    None
}

fn cd_target(part: &str, cwd: &Path) -> Option<PathBuf> {
    let words = LiteralArgs::parse(part)?;
    let [_, target] = words.as_slice() else {
        return None;
    };
    let path = Path::new(target);
    if target.is_empty()
        || target.starts_with(['-', '~', '='])
        || path.components().any(|c| c == Component::ParentDir)
        || (path.is_relative() && std::env::var_os("CDPATH").is_some())
    {
        return None;
    }
    let path = cwd.join(path).canonicalize().ok()?;
    path.is_dir().then_some(path)
}

fn read_stage(part: &str, cwd: &Path, piped: bool) -> Option<&'static str> {
    let program = if piped {
        let filter = FileQuery::stdin_filter(part)?;
        filter.ready(cwd).then(|| filter.executable())?
    } else {
        let name = crate::pretool_query::executable(part)?;
        if !matches!(name, "git" | "pwd") && !FileQuery::command(part)?.ready(cwd) {
            return None;
        }
        name
    };
    unshadowed(cwd, program).then_some(program)
}

fn unshadowed(cwd: &Path, executable: &str) -> bool {
    let Ok(actual) = std::env::current_dir() else {
        return false;
    };
    // Python resolves bare aliases against the process cwd and PATH. A link
    // to the launcher can change even a reader's verdict (e.g. echo verify).
    let absent = [cwd, actual.as_path()].iter().all(|path| {
        std::fs::symlink_metadata(path.join(executable))
            .is_err_and(|error| error.kind() == std::io::ErrorKind::NotFound)
    });
    let path = std::env::var_os("PATH").unwrap_or_default();
    absent
        && std::env::split_paths(&path).all(|dir| {
            let candidate = dir.join(executable);
            match candidate.canonicalize() {
                Ok(target) => target.file_name().is_some_and(|name| name == executable),
                Err(error) => error.kind() == std::io::ErrorKind::NotFound,
            }
        })
}

// Keep original spelling for LiteralArgs, which rejects escapes outside single
// quotes, concatenation, unquoted shell syntax and malformed words.
fn split_stage(command: &str) -> Option<(&str, &str, &str)> {
    let mut chars = command.char_indices();
    while let Some((index, ch)) = chars.next() {
        let tail = &command[index..];
        let separator = match ch {
            '\'' | '"' => {
                let (end, _) = chars.find(|&(_, c)| c == ch)?;
                // Python's shlex strips quotes before its policy splits tokens.
                // A standalone quoted operator can introduce another command.
                let value = &command[index + 1..end];
                if value.chars().all(|c| ";&|(){}".contains(c)) {
                    return None;
                }
                continue;
            }
            '&' if tail.starts_with("&&") => "&&",
            '&' => return None,
            ';' => ";",
            '|' => "|",
            '\n' => "\n",
            _ => continue,
        };
        let rest = &tail[separator.len()..];
        let rest = if ch == '\n' {
            rest.trim_start_matches([' ', '\t', '\n'])
        } else {
            rest
        };
        return Some((&command[..index], separator, rest));
    }
    Some((command, "", ""))
}
