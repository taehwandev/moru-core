//! owner: Bash words and separators; allowed imports: std, LiteralArgs;
//! forbidden imports: execution, filesystem, authority; callers/tests: bound Bash, test_native_pretool_bound;
//! verification: bash_invocation differential, quoted separators, malformed input.
use crate::literal_args::LiteralArgs;
pub(in crate::pretool_process) struct Words;

fn push(words: &mut Vec<String>, word: &mut String) -> Option<()> {
    if word.is_empty() {
        return Some(());
    }
    // A quoted operator is still punctuation in the kind reader but not
    // in the publication splitter. Do not conflate these two views.
    if word.chars().all(|c| ";&|<>()".contains(c)) || word.starts_with('#') {
        return None;
    }
    words.push(std::mem::take(word));
    Some(())
}

impl Words {
    // The process guard recurses into shells, opaque wrappers and substitutions.
    // Prove every stage starts with a direct program and shlex cannot fail.
    pub(in crate::pretool_process) fn direct_stages(command: &str, reader: bool) -> bool {
        const DIRECT: &str = "git rg sed cat grep cd pwd echo printf wc ls head tail sort nl find \
                              awk python3 jq diff test true date stat uname du cut tr";
        // split only accepts backslashes inside single quotes. A quoted
        // punctuation-only argument has already been rejected by push.
        (reader || !command.contains('\\'))
            && Self::split(command).is_some_and(|tokens| {
                tokens.iter().all(|s| !s.contains('\n'))
                    && tokens.split(|s| Self::separator(s)).all(|stage| {
                        stage.first().is_some_and(|head| match head.as_str() {
                            "python3" => !reader,
                            "ps" | "pgrep" | "df" | "which" => reader,
                            _ => DIRECT.split_ascii_whitespace().any(|name| name == head),
                        })
                    })
            })
    }

    // agent_build_queue checks args[:2] on the outer Python process.
    // Neither a runner payload nor -B -m matches that build condition.
    pub(in crate::pretool_process) fn module_arguments(command: &str) -> bool {
        if !command.contains("-m")
            || !command.contains("unittest")
            || command.contains(['$', '`', '\\', '#', '<', '>'])
            || command.contains(".env")
        {
            return false;
        }
        Self::split(command).is_some_and(|words| {
            words.split(|s| Self::separator(s)).all(|part| {
                let args = part.iter().map(String::as_str).collect::<Vec<_>>();
                match args.as_slice() {
                    ["PYTHONPATH=scripts:tests", "python3", "-B", "-m", "unittest", tail @ ..] => {
                        targets(tail)
                    }
                    _ => supervised(&args),
                }
            })
        })
    }

    pub(super) fn split(text: &str) -> Option<Vec<String>> {
        for tail in text.split("${").skip(1) {
            let (name, _) = tail.split_once('}')?;
            if !name.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_')
                || !name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
            {
                return None;
            }
        }
        if text
            .trim_end()
            .rsplit_once('\n')
            .is_some_and(|(prefix, _)| prefix.lines().any(|l| l.trim_end().ends_with(';')))
            || text.len() > 16384
            || text.contains(['\0', '\r', '\u{2028}', '\u{2029}', '\x60'])
            || [
                "$(",
                "<(",
                ">(",
                "=(",
                "<<",
                "\\\n",
                "__moru_substitution__",
                "__moru_substituted__",
            ]
            .iter()
            .any(|s| text.contains(s))
        {
            return None;
        }
        if text
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b" \t_./-:=%,+@".contains(&b))
        {
            return LiteralArgs::parse(text);
        }
        let mut words = Vec::new();
        let mut word = String::new();
        let mut chars = text.trim_matches([' ', '\t', '\n']).chars().peekable();
        while let Some(c) = chars.next() {
            match c {
                ' ' | '\t' => push(&mut words, &mut word)?,
                '\n' => {
                    push(&mut words, &mut word)?;
                    if !words.is_empty() && words.last()?.as_str() != ";" {
                        words.push(";".into());
                    }
                }
                '\'' | '"' => {
                    let start = word.len();
                    // shlex preserves embedded newlines in a quoted script.
                    // Keep it one operand for the ordinary path and owner checks.
                    let script = word.is_empty() && words == ["python3", "-c"];
                    loop {
                        let x = chars.next()?;
                        if c == x {
                            break;
                        }
                        if (x == '\n' && !script) || (x == '\\' && c == '"') {
                            return None;
                        }
                        word.push(x);
                    }
                    if word.len() == start {
                        return None;
                    }
                }
                ';' | '&' | '|' | '>' | '<' => {
                    push(&mut words, &mut word)?;
                    let mut op = c.to_string();
                    while chars.peek().is_some_and(|v| ";&|<>".contains(*v)) {
                        op.push(chars.next()?);
                    }
                    if !matches!(op.as_str(), ";" | "&&" | "||" | "|" | ">" | ">>" | "<") {
                        return None;
                    }
                    words.push(op);
                }
                '(' | ')' | '#' | '\\' => return None,
                _ if c.is_whitespace() || c.is_control() => return None,
                _ => word.push(c),
            }
        }
        push(&mut words, &mut word)?;
        if words.last()?.as_str() == ";" {
            words.pop();
        }
        (words.len() <= 512).then_some(words)
    }

    pub(super) fn separator(token: &str) -> bool {
        matches!(token, ";" | "&&" | "||" | "|")
    }

    // A runner payload is inspected for publication only. The build guard
    // classifies the outer supervisor. Never treat a wrapper as an opaque leaf.
    pub(super) fn publication(words: &[&str], depth: usize) -> Option<()> {
        if depth >= 3 {
            return None;
        }
        let (head, args) = words.split_first()?;
        if head.contains(['=', '$', '*', '?', '[', '{']) || head.starts_with('-') {
            return None;
        }
        if head.starts_with(['{', '(']) || head.contains("__moru_substituted__") {
            return None;
        }
        let program = head.rsplit('/').next()?;
        match program {
            "env" => {
                let mut tail = args;
                while let [word, rest @ ..] = tail {
                    let Some((name, _)) = word.split_once('=') else {
                        break;
                    };
                    if !name.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_')
                        || !name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
                    {
                        return None;
                    }
                    tail = rest;
                }
                return Self::publication(tail, depth + 1);
            }
            "python" | "python3" => {
                let script = args
                    .iter()
                    .find(|a| !a.starts_with('-'))
                    .and_then(|a| std::path::Path::new(a).file_name()?.to_str());
                if matches!(
                    script,
                    Some("package-release.py" | "xcrun" | "notarytool" | "altool")
                ) {
                    return None;
                }
                let idx = args
                    .iter()
                    .take_while(|a| matches!(**a, "-B" | "-u"))
                    .count();
                if args
                    .get(idx)
                    .and_then(|a| std::path::Path::new(a).file_name()?.to_str())
                    == Some("agent_shell_run.py")
                {
                    return runner(&args[idx + 1..], depth);
                }
            }
            "sh" | "bash" | "zsh" if matches!(args.first(), Some(&"-c" | &"-lc")) => {
                let nested = Self::split(args.get(1)?)?;
                for part in nested.split(|t| Self::separator(t)) {
                    if part.iter().any(|t| matches!(t.as_str(), ">" | ">>" | "<")) {
                        return None;
                    }
                    Self::publication(
                        &part.iter().map(String::as_str).collect::<Vec<_>>(),
                        depth + 1,
                    )?;
                }
            }
            "git"
                if matches!(
                    args.first(),
                    Some(&"status" | &"diff" | &"log" | &"show" | &"rev-parse")
                ) => {}
            "cargo" | "swift" | "swiftc" | "make" | "gradle" | "gradlew" | "xcodebuild"
            | "pytest" | "rustfmt" | "npm" | "pnpm" | "yarn" | "node" | "npx" | "go" | "cmake"
            | "ninja" | "rustc" | "envsubst" | "cd" | "ls" | "cat" | "sed" | "rg" | "grep"
            | "head" | "tail" | "echo" | "printf" | "wc" | "pwd" | "date" | "sleep" | "true"
            | "false" => {}
            // Other literal wrapped tools can only reach project-defined
            // prefixes, excluded by the strict checkout policy.
            _ if super::program::Program::ordinary(program) => {}
            _ => return None,
        }
        Some(())
    }
}

fn supervised(argv: &[&str]) -> bool {
    let ["python3", script, "start" | "run", rest @ ..] = argv else {
        return false;
    };
    if !literal(script) || script.rsplit('/').next() != Some("agent_shell_run.py") {
        return false;
    }
    let options = match rest {
        ["--heavy" | "--passthrough", tail @ ..] => tail,
        _ => rest,
    };
    let ["--name", name, "--", nested @ ..] = options else {
        return false;
    };
    if !literal(name) {
        return false;
    }
    let nested = match nested {
        ["env", "PYTHONPATH=scripts:tests" | "PYTHONPATH=tests:scripts", tail @ ..] => tail,
        _ => nested,
    };
    let args = match nested {
        ["python3", "-B", "-m", "unittest", tail @ ..]
        | ["python3", "-m", "unittest", tail @ ..] => tail,
        _ => return false,
    };
    targets(args)
}

fn literal(s: &str) -> bool {
    !s.starts_with('-')
        && !s.is_empty()
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"./_-:".contains(&b))
}

pub(super) fn targets(args: &[&str]) -> bool {
    match args {
        ["discover", "-s", dir] => literal(dir),
        ["discover", "-s", dir, "-p", pattern] => literal(dir) && literal(pattern),
        ["discover", ..] => false,
        _ => !args.is_empty() && args.iter().all(|s| literal(s)),
    }
}

fn runner(args: &[&str], depth: usize) -> Option<()> {
    if args.is_empty() || matches!(args[0], "step" | "stop" | "wait") {
        return Some(());
    }
    if !matches!(args[0], "run" | "start") {
        return None;
    }
    let mut rest = &args[1..];
    loop {
        let (word, tail) = rest.split_first()?;
        if !word.starts_with('-') {
            break;
        }
        rest = tail;
        if *word == "--" {
            break;
        }
        if matches!(*word, "--heavy" | "--passthrough") {
            continue;
        }
        let (key, value) = word
            .split_once('=')
            .map_or((*word, None), |(k, v)| (k, Some(v)));
        if !matches!(
            key,
            "--project" | "--name" | "--timeout" | "--quota-exit-code"
        ) {
            return None;
        }
        if let Some(value) = value {
            if value.is_empty() {
                return None;
            }
        } else {
            if rest.first()?.starts_with('-') {
                return None;
            }
            rest = &rest[1..];
        }
    }
    if rest.iter().any(|s| s.contains(['$', '\x60'])) {
        return None;
    }
    Words::publication(rest, depth + 1)
}
