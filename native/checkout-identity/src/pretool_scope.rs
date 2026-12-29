//! Owner: closed Bash read sequences and stdin pipelines.
//! Allowed: query and executable checks and std paths. Forbidden: execution,
//! writes or authority. Callers/tests: PretoolProcess, pretool_bash and
//! test_native_pretool_queries. Verification: exact replay and no-Python checks.
use crate::{literal_args::LiteralArgs, pretool_files::FileQuery};
use std::path::{Component, Path, PathBuf};

/// Return a representative executable for the shared source guard only after
/// every stage has passed its own argument, operand and shadow checks.
pub(crate) fn read_sequence(command: &str, cwd: &Path) -> Option<&'static str> {
    if command.len() > 16 * 1024
        || command.contains(['<', '`', '\r', '\u{2028}', '\u{2029}'])
        || command.contains("=(")
        || command.contains("__moru_substitution__")
        // _removal_verdict consults session evidence under the registry
        // locks even when these tokens are arguments to an ordinary reader.
        || removal_arguments(command)
    {
        return None;
    }
    // Keep the previous operand policy for loops, expansions and cwd changes.
    let literal_inputs = !command.contains(['\n', '$'])
        && !command.contains("cd ")
        && !command.contains("cd\t")
        && !command.contains("for ");
    let mut directory = cwd.to_owned();
    let mut check_origin = false;
    let mut fallback = false;
    let mut first = None;
    let mut previous = "";
    let mut rest = command;
    for index in 0..32 {
        let (part, separator, tail) = split_stage(rest)?;
        if separator == "#" && part.trim_matches([' ', '\t']).is_empty() {
            if !matches!(previous, "" | "\n" | "#") || tail.is_empty() {
                return None;
            }
            rest = tail;
            continue;
        }
        // A failed leading cd can skip the whole && pipeline, then
        // resume at an alternative or the next independent command.
        fallback |= first == Some("cd") && matches!(previous, ";" | "||" | "\n" | "#");
        if part.trim_start_matches([' ', '\t']).starts_with("for ") {
            if fallback || previous == "|" || separator != ";" || index > 27 {
                return None;
            }
            let body = reader_loop(part, tail, &directory)?;
            return first.or(Some(body));
        }
        // An expanded filter can trigger filesystem checks even when the
        // next stage forces replay. Reject plain non-reader names first.
        // Leave prefixes, paths, comments and punctuation to the full parser.
        if let Some(next) = tail.split_ascii_whitespace().next() {
            if next
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b))
                && !matches!(next, "git" | "pwd" | "cd" | "for")
                && !FileQuery::READERS.contains(&next)
            {
                return None;
            }
        }
        let program = if first.is_none() && part.split_ascii_whitespace().next() == Some("cd") {
            // Only && normalizes Python's cwd. A failed cd followed by ;
            // leaves the shell at the origin. Keep this form literal.
            check_origin = separator == ";" && !part.contains(['\'', '"']);
            if (!check_origin && !matches!(separator, "&&" | "")) || !unshadowed(cwd, "cd") {
                return None;
            }
            directory = cd_target(part, cwd)?;
            "cd"
        } else {
            if check_origin {
                read_stage(part, cwd, previous == "|", separator == "#", literal_inputs)?;
            }
            let reader = read_stage(
                part,
                &directory,
                previous == "|",
                separator == "#",
                literal_inputs,
            )?;
            // Python resolves operands after leading cd && at the target.
            // A missing copy at the origin is harmless, a shadow is not.
            if fallback && !check_origin && !unshadowed(cwd, reader) {
                return None;
            }
            reader
        };
        first.get_or_insert(program);
        if separator.is_empty() || (separator == "#" && tail.is_empty()) {
            return first;
        }
        previous = separator;
        rest = tail;
    }
    None
}

// A terminal loop with an optional checked prefix. Never evaluate shell text. Only a
// whole double-quoted operand may vary, and every resulting stage must pass
// the same reader, path and shadow checks. No nested control flow or Git.
fn reader_loop(header: &str, tail: &str, cwd: &Path) -> Option<&'static str> {
    if header.contains(['\'', '"']) {
        return None;
    }
    let words = LiteralArgs::parse(header)?;
    let (_, args) = words.split_first()?;
    let [name, keyword, items @ ..] = args else {
        return None;
    };
    if !matches!(name.as_str(), "f" | "file" | "p" | "d" | "i")
        || keyword != "in"
        || !(1..=8).contains(&items.len())
        || !items.iter().all(|v| {
            FileQuery::literal_path(v)
                && !v.contains(' ')
                && !crate::pretool_firewall::Firewall::secret_command(v)
        })
    {
        return None;
    }
    let variable = format!("\"${name}\"");
    // Python also sees the unexpanded path before the shell runs.
    if !std::fs::symlink_metadata(cwd.join(format!("${name}")))
        .is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound)
    {
        return None;
    }
    let mut body = tail.trim_start_matches([' ', '\t']).strip_prefix("do ")?;
    let mut piped = false;
    let mut first = None;
    for _ in 0..5 {
        let (stage, separator, rest) = split_stage(body)?;
        let program = stage.split_ascii_whitespace().next()?;
        const BODY: &[&str] = &[
            "cat", "ls", "rg", "grep", "wc", "head", "tail", "nl", "echo", "date", "sleep",
            "printf",
        ];
        if !BODY.contains(&program) || !matches!(separator, "|" | ";" | "\n") {
            return None;
        }
        if stage.contains('$') {
            if matches!(program, "printf" | "date" | "sleep")
                || !stage
                    .trim_end_matches([' ', '\t'])
                    .strip_suffix(&variable)?
                    .ends_with([' ', '\t'])
                || stage.matches('$').count() != 1
            {
                return None;
            }
            for item in items {
                if program != "echo" {
                    FileQuery::input(cwd, item, false)?;
                    cwd.join(item).symlink_metadata().ok()?;
                }
                let expanded = stage.replace(&variable, &format!("\"{item}\""));
                first.get_or_insert(read_stage(&expanded, cwd, piped, false, false)?);
            }
        } else {
            first.get_or_insert(read_stage(stage, cwd, piped, false, false)?);
        }
        piped = separator == "|";
        if !piped && rest.trim_matches([' ', '\t']) == "done" {
            return first;
        }
        body = rest;
    }
    None
}

fn removal_arguments(command: &str) -> bool {
    if !command.contains("worktree") && !command.contains("branch") {
        return false;
    }
    // LiteralArgs refuses concatenated words and computed tokens. Include
    // quoted arguments and separators so a quoted keyword cannot be missed.
    let words = command.split([' ', '\t', '\n', '\'', '"', ';', '|', '&', '>', '<']);
    let has = |name: &str| words.clone().any(|word| word == name);
    (has("worktree") && has("remove"))
        || (has("branch") && (has("-d") || has("-D") || has("--delete")))
}

fn cd_target(part: &str, cwd: &Path) -> Option<PathBuf> {
    // Only an unquoted leading ~/ expands, never a username or a glob.
    if let Some(suffix) = part.trim_matches([' ', '\t']).strip_prefix("cd ~/") {
        if suffix.contains(char::is_whitespace) {
            return None;
        }
        return FileQuery::home_directory(suffix);
    }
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
    if path.is_absolute() {
        return FileQuery::query_directory(path.to_owned());
    }
    let path = cwd.join(path).canonicalize().ok()?;
    path.is_dir().then_some(path)
}

fn read_stage(
    part: &str,
    cwd: &Path,
    piped: bool,
    comment: bool,
    literal_inputs: bool,
) -> Option<&'static str> {
    let mut part = part.trim_matches([' ', '\t']);
    while let Some((prefix, rest)) = part.split_once([' ', '\t']) {
        let Some((name, value)) = prefix.split_once('=') else {
            break;
        };
        let value = match value.chars().next()? {
            quote @ ('\'' | '"') => value[1..].strip_suffix(quote)?,
            _ => value,
        };
        if !matches!(
            name,
            "LC_ALL"
                | "LC_CTYPE"
                | "LANG"
                | "NO_COLOR"
                | "TZ"
                | "LC_MESSAGES"
                | "LC_TIME"
                | "LC_COLLATE"
                | "LC_NUMERIC"
                | "LC_MONETARY"
                | "GREP_COLOR"
                | "GREP_COLORS"
                | "LANGUAGE"
                | "CLICOLOR"
                | "CLICOLOR_FORCE"
                | "COLUMNS"
                | "LINES"
                | "TERM"
        ) || value.is_empty()
            || !value
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || "_.-".contains(c))
        {
            return None;
        }
        part = rest.trim_start_matches([' ', '\t']);
    }
    // Python drops fd duplication but leaves the fd from 2>/dev/null and
    // keeps single-line comments as argv. Never invent a shorter exact argv.
    let mut extra = comment;
    for _ in 0..2 {
        let Some((head, redirect)) = part.rsplit_once([' ', '\t']) else {
            break;
        };
        if redirect == "2>&1" {
            part = head.trim_end_matches([' ', '\t']);
            continue;
        }
        let Some(operator) = redirect.strip_suffix("/dev/null") else {
            break;
        };
        let (head, operator) = if operator.is_empty() {
            let Some(pair) = head.trim_end_matches([' ', '\t']).rsplit_once([' ', '\t']) else {
                break;
            };
            pair
        } else {
            (head, operator)
        };
        match operator {
            ">" | ">>" => {}
            "1>" | "2>" | "1>>" | "2>>" => extra = true,
            _ => break,
        }
        part = head.trim_end_matches([' ', '\t']);
    }
    if part.contains('>') || (extra && ["branch", "uniq", "awk"].iter().any(|s| part.contains(s))) {
        return None;
    }
    if part.starts_with('/') {
        // Only exact installed paths, never a name borrowed by a project file
        // or symlink. Reuse the normal argument and executable-shadow checks.
        let path = part.split([' ', '\t']).next()?;
        let installed = Path::new(path);
        if !FileQuery::READERS.contains(&path)
            || installed.canonicalize().ok()? != installed
            || !crate::worker_executable::executable(installed)?
        {
            return None;
        }
        part = &part[path.rfind('/')? + 1..];
    }
    let program = if piped {
        let filter = FileQuery::stdin_filter(part)?;
        filter.ready(cwd, false).then(|| filter.executable())?
    } else {
        let name = crate::pretool_query::executable(part, cwd, literal_inputs)?;
        if !matches!(name, "git" | "pwd")
            && !FileQuery::command(part, literal_inputs)?.ready(cwd, literal_inputs)
        {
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

// Keep original spelling for LiteralArgs. Only accept plain prose in comments:
// shlex can still interpret single-line punctuation as a command or argument.
fn split_stage(command: &str) -> Option<(&str, &str, &str)> {
    let mut chars = command.char_indices();
    while let Some((index, ch)) = chars.next() {
        let tail = &command[index..];
        let separator = match ch {
            '\'' | '"' => {
                let end = index + 1 + LiteralArgs::quote_end(&tail[1..], ch)?;
                chars.find(|&(i, _)| i == end)?;
                // Python's shlex strips quotes before its policy splits tokens.
                // A standalone quoted operator can introduce another command.
                let value = &command[index + 1..end];
                if value.contains('>') || value.chars().all(|c| ";&|(){}".contains(c)) {
                    return None;
                }
                continue;
            }
            '#' if index == 0 || command[..index].ends_with([' ', '\t']) => {
                let (note, rest) = tail[1..].split_once('\n').unwrap_or((&tail[1..], ""));
                if !note
                    .chars()
                    .all(|c| c.is_alphanumeric() || " \t_".contains(c))
                {
                    return None;
                }
                return Some((&command[..index], "#", rest));
            }
            '&' if command[..index].ends_with("2>") && tail.starts_with("&1") => continue,
            '&' if tail.starts_with("&&") => "&&",
            '&' => return None,
            ';' => ";",
            '|' if tail.starts_with("||") => "||",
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

// Only positive proofs need the oracle. Every other input goes to that
// same Python gate in production.
#[test]
#[ignore = "explicit seeded Python differential"]
fn seeded_compound_implication() {
    differential(100_000, &[]);
}

#[test]
#[ignore = "explicit option and operand differential"]
fn reader_option_implication() {
    differential(200_000, &["--options"]);
}

#[test]
#[ignore = "explicit reader and Git inspection differential"]
fn inspection_implication() {
    differential(200_000, &["--inspections"]);
}

#[test]
#[ignore = "explicit weighted read-form differential, even indices"]
fn read_form_implication_even() {
    differential(100_000, &["--forms", "0"]);
}

#[test]
#[ignore = "explicit weighted read-form differential, odd indices"]
fn read_form_implication_odd() {
    differential(100_000, &["--forms", "1"]);
}

#[test]
#[ignore = "explicit input-path differential"]
fn reader_input_implication() {
    differential(200_000, &["--inputs"]);
}

#[cfg(test)]
fn differential(count: usize, args: &[&str]) {
    use std::io::{BufRead, BufReader, Write};
    use std::process::{Command, Stdio};
    let script =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("../../tests/native_pretool_compounds.py");
    let mut child = Command::new("python3")
        .args(["-B", "-I"])
        .arg(script)
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let mut lines = BufReader::new(child.stdout.take().unwrap()).lines();
    let cwd = PathBuf::from(lines.next().unwrap().unwrap());
    let mut admitted = Vec::new();
    for i in 0..count {
        let command: String = serde_json::from_str(&lines.next().unwrap().unwrap()).unwrap();
        // The reference fixture enables the same whole-command firewall
        // that PretoolProcess applies before any directory normalization.
        if !crate::pretool_firewall::Firewall::secret_command(&command)
            && read_sequence(&command, &cwd).is_some()
        {
            admitted.push(i);
        }
    }
    writeln!(child.stdin.take().unwrap(), "{admitted:?}").unwrap();
    assert!(child.wait().unwrap().success());
    assert!(admitted.len() > 500);
}
