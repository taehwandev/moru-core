//! Closed file-query shapes and conservative filesystem eligibility.
#[path = "pretool_jq.rs"]
mod jq;
#[path = "pretool_bash_jq.rs"]
mod jq_filter;
#[path = "pretool_bash_paths.rs"]
pub(crate) mod sibling;
use sibling::SiblingPath;

use std::{
    fs,
    path::{Component, Path, PathBuf},
};

pub(crate) struct FileQuery {
    tokens: Vec<String>,
    paths: Vec<usize>,
}

impl FileQuery {
    // A missing absolute subtree cannot select a checkout or shadow an
    // executable. Keep its spelling for operand checks. A dangling link,
    // a single missing leaf, or a non-directory prefix still needs Python.
    pub(crate) fn query_directory(path: PathBuf) -> Option<PathBuf> {
        match path.canonicalize() {
            Ok(dir) => dir.is_dir().then_some(dir),
            Err(e)
                if e.kind() == std::io::ErrorKind::NotFound
                    && path.is_absolute()
                    && Self::literal_path(path.to_str()?)
                    && resolvable_prefix(&path)
                    && read_operand(&path) =>
            {
                Some(path)
            }
            _ => None,
        }
    }

    pub(crate) fn home_directory(suffix: &str) -> Option<PathBuf> {
        if suffix.is_empty() || !Self::literal_path(suffix) {
            return None;
        }
        Self::query_directory(PathBuf::from(home_operand(suffix)?))
    }

    pub(crate) fn literal_path(word: &str) -> bool {
        !word.is_empty()
            && !word.starts_with('-')
            && word
                .chars()
                .all(|c| c.is_alphanumeric() || "_./- ".contains(c))
            && !Path::new(word)
                .components()
                .any(|c| c == Component::ParentDir)
    }

    pub(crate) fn command(command: &str, literal_inputs: bool) -> Option<Self> {
        if let Some(tokens) = separator_label(command) {
            return Some(Self {
                tokens,
                paths: vec![],
            });
        }
        let (mut tokens, patterns) = crate::literal_args::LiteralArgs::with_patterns(command)?;
        for &index in &patterns {
            if let Some(suffix) = tokens[index].strip_prefix("~/") {
                tokens[index] = home_operand(suffix)?;
                // Expansion must not inherit the missing-leaf exception
                // reserved for explicitly qualified literal inputs.
                if !tokens[index].contains('*') && !read_operand(Path::new(&tokens[index])) {
                    return None;
                }
            }
        }
        let query = Self::parse(tokens, false, literal_inputs)?;
        let reader = query.tokens[0].as_str();
        const MULTI_INPUT: &[&str] = &[
            "grep", "rg", "cat", "ls", "head", "tail", "wc", "sed", "jq", "du", "file", "nl",
        ];
        // No expansion in a script, regex, option argument or program name.
        // A grep selector retains its fixed option prefix in every match.
        for i in &patterns {
            if reader == "grep" && grep_selector(&query.tokens[*i]) {
                continue;
            }
            if !query.paths.contains(i) || !MULTI_INPUT.contains(&reader) {
                return None;
            }
        }
        // Keep quoted literal filenames on the original path contract.
        query
            .paths
            .iter()
            .all(|i| !query.tokens[*i].contains(['*', '{']) || patterns.contains(i))
            .then_some(query)
    }

    pub(crate) fn stdin_filter(command: &str) -> Option<Self> {
        let tokens = crate::literal_args::LiteralArgs::parse(command)?;
        match tokens.first()?.as_str() {
            "rg" if tokens.get(1).is_some_and(|t| t == "--files") => return None,
            "rg" | "grep" | "sed" | "head" | "tail" | "wc" | "sort" | "uniq" | "cut" | "tr"
            | "jq" | "awk" | "nl" => {}
            _ => return None,
        }
        let query = Self::parse(tokens, true, false)?;
        query.paths.is_empty().then_some(query)
    }

    fn parse(tokens: Vec<String>, stdin: bool, literal_inputs: bool) -> Option<Self> {
        if tokens.len() > 20 {
            return None;
        }
        let values: Vec<_> = tokens.iter().map(String::as_str).collect();
        if values.first() == Some(&"rg") {
            let paths = rg_paths(&values)?;
            return Some(Self { tokens, paths });
        }
        let operands = match values.as_slice() {
            ["echo", args @ ..]
                if args.iter().all(|s| {
                    !s.starts_with(['-', '=']) || s.starts_with("---") || s.starts_with("===")
                }) =>
            {
                values.len()
            }
            ["grep", ..] => grep_operands(&values)?,
            ["cat", "-n", _, ..] => 2,
            ["cat", _, ..] => 1,
            ["nl", "-ba", ..] => 2,
            ["head" | "tail", arg, ..] if attached_limit(arg) && (stdin || literal_inputs) => 2,
            ["head" | "tail", arg, ..] if arg.strip_prefix('-').is_some_and(context_count) => 2,
            ["head" | "tail", "-c", count] if stdin && context_count(count) => 3,
            ["head" | "tail", "-c", count, path]
                if !stdin
                    && context_count(count)
                    && (literal_inputs || Path::new(path).is_absolute()) =>
            {
                3
            }
            ["head" | "tail", "-n", count, ..] if context_count(count) => 3,
            ["tail", "-n", count]
                if stdin && count.strip_prefix('+').is_some_and(context_count) =>
            {
                3
            }
            ["head" | "tail", ..] => 1,
            ["wc", "-l" | "-w" | "-c" | "-m", ..] => 2,
            ["wc", ..] => 1,
            ["sed", "-n", script, ..] if script.split(';').all(print_range) => 3,
            ["ls", "-R", path] if literal_inputs && Self::literal_path(path) => 2,
            ["ls", option, ..]
                if option.strip_prefix('-').is_some_and(|letters| {
                    !letters.is_empty() && letters.chars().all(|c| "latrh1AdTSF".contains(c))
                }) =>
            {
                2
            }
            ["ls", ..] => 1,
            ["find", args @ ..] => {
                let roots = args.iter().take_while(|s| Self::literal_path(s)).count();
                if roots == 0 || !find_tests(&args[roots..]) {
                    return None;
                }
                return Some(Self {
                    tokens,
                    paths: (1..=roots).collect(),
                });
            }
            [program, ..] => match OPTIONS.iter().find(|row| row.program == *program) {
                Some(row) => row.operands(&values, stdin)?,
                None => reader_operands(&values)?,
            },
            [] => return None,
        };
        const OPTIONAL: &[&str] = &[
            "ls", "echo", "date", "df", "du", "printf", "true", "test", "which", "basename",
            "dirname", "lsof", "ps", "sleep", "pgrep", "uname", "command", "type", "seq",
        ];
        if !stdin && operands == values.len() && !OPTIONAL.contains(&values[0]) {
            return None;
        }
        if matches!(values[0], "md5" | "cmp" | "diff") && !literal_inputs {
            return None;
        }
        match values[0] {
            "uname" if operands != values.len() => return None,
            "cmp" | "diff" if values.len() != operands + 2 => return None,
            "pgrep" => {
                let [pattern] = &values[operands..] else {
                    return None;
                };
                if pattern.is_empty() || pattern.starts_with(['-', '=']) {
                    return None;
                }
                return Some(Self {
                    tokens,
                    paths: vec![],
                });
            }
            _ => {}
        }
        let mut paths = Vec::new();
        let mut index = operands;
        while let Some(word) = values.get(index) {
            if values[0] == "grep" && word.starts_with('-') {
                index = grep_options(&values, index)?;
                continue;
            }
            if !Self::literal_path(word)
                && !((values[0] == "sed" || literal_inputs) && plus_path(word))
                && !directory_pattern(word)
                && !SiblingPath::parse(word).is_some_and(|p| p.input(values[0]))
            {
                return None;
            }
            paths.push(index);
            index += 1;
        }
        if values[0] == "grep" && !stdin && paths.is_empty() {
            return None;
        }
        Some(Self { tokens, paths })
    }

    pub(crate) const READERS: &'static [&'static str] = &[
        "echo",
        "grep",
        "rg",
        "cat",
        "head",
        "tail",
        "wc",
        "sed",
        "ls",
        "find",
        "sort",
        "uniq",
        "cut",
        "tr",
        "jq",
        "awk",
        "basename",
        "dirname",
        "stat",
        "file",
        "du",
        "df",
        "date",
        "which",
        "test",
        "true",
        "printf",
        "nl",
        "lsof",
        "ps",
        "pgrep",
        "uname",
        "md5",
        "cmp",
        "diff",
        "command",
        "type",
        "seq",
        "sleep",
        "/usr/bin/grep",
        "/usr/bin/sed",
        "/usr/bin/head",
        "/usr/bin/tail",
        "/bin/ls",
    ];

    pub(crate) fn executable(&self) -> &'static str {
        Self::READERS
            .iter()
            .copied()
            .find(|name| *name == self.tokens[0])
            .expect("validated reader")
    }

    pub(crate) fn ready(&self, cwd: &Path, literal_inputs: bool) -> bool {
        if (self.tokens[0] == "rg" && std::env::var_os("RIPGREP_CONFIG_PATH").is_some())
            || (self.tokens[0] == "grep" && std::env::var_os("GREP_OPTIONS").is_some())
            || (self.tokens[0] == "lsof" && std::env::var_os("LSOFDEVCACHE").is_some())
        {
            return false;
        }
        self.tokens
            .iter()
            .enumerate()
            .filter(|(_, p)| !p.starts_with('-'))
            .all(|(index, p)| {
                // Literal operands get the stronger component walk below.
                (literal_inputs && self.paths.contains(&index) && !p.contains(['*', '{']))
                    || resolvable_prefix(&cwd.join(p))
            })
            && self.paths.iter().all(|index| {
                let word = &self.tokens[*index];
                if !word.contains(['*', '{']) {
                    // Anchors, loops and multiline readers still need the
                    // same link and file type checks as literal commands.
                    if Self::input(cwd, word, false).is_none()
                        || (self.tokens[0] == "diff" && cwd.join(word).is_dir())
                    {
                        return false;
                    }
                    if literal_inputs {
                        return true;
                    }
                }
                if word.contains('+') {
                    // Do not expand the sibling, absolute or symlink contract.
                    let mut path = cwd.to_owned();
                    for part in word.split('/') {
                        path.push(part);
                        match path.symlink_metadata() {
                            Ok(meta) if !meta.is_symlink() => {}
                            Err(e) if e.kind() == std::io::ErrorKind::NotFound => break,
                            _ => return false,
                        }
                    }
                }
                if word.starts_with("../") {
                    // Search and print operands cannot become output paths. A missing
                    // sibling subtree is safe when no component was a link.
                    if matches!(
                        self.tokens[0].as_str(),
                        "rg" | "sed" | "grep" | "jq" | "nl" | "head" | "wc"
                    ) && SiblingPath::parse(word).is_some_and(|p| p.absent(cwd))
                    {
                        return true;
                    }
                    return SiblingPath::parse(word)
                        .and_then(|p| p.existing(cwd))
                        .is_some();
                }
                if word.contains('{') {
                    return brace_inputs(word).is_some_and(|inputs| {
                        inputs.iter().all(|name| {
                            let path = cwd.join(name);
                            resolvable_prefix(&path) && (name.contains('*') || read_operand(&path))
                        })
                    });
                }
                // Python checks the unexpanded token. Its resolvable prefix
                // above suffices for a reader with zero or more matches.
                // A qualified literal with a missing leaf remains an input.
                // Keep bare names, links and indeterminate errors on replay.
                let path = cwd.join(word);
                word.contains('*')
                    || read_operand(&path)
                    || (((self.tokens[0] == "cat" && Path::new(word).is_absolute())
                        || (matches!(
                            self.tokens[0].as_str(),
                            "ls" | "sed" | "rg" | "du" | "find" | "grep" | "nl" | "jq" | "wc"
                        ) && word.contains('/')))
                        && Self::literal_path(word)
                        && path
                            .symlink_metadata()
                            .is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound)
                        && path.parent().is_some_and(Path::is_dir))
            })
    }
}

// A single display label can begin with dashes. Keep quoted switches out of
// LiteralArgs and never accept a user-selected printf format in this path.
fn separator_label(command: &str) -> Option<Vec<String>> {
    let (printf, raw) = if let Some(raw) = command.strip_prefix("echo ") {
        (false, raw)
    } else {
        (true, command.strip_prefix("printf '%s\\n' ")?)
    };
    let quote = raw.chars().next().filter(|c| matches!(c, '\'' | '"'))?;
    let label = raw.strip_prefix(quote)?.strip_suffix(quote)?;
    if label.len() > 128
        || !["--", "=="].iter().any(|prefix| {
            label
                .strip_prefix(prefix)
                .is_some_and(|tail| tail.is_empty() || tail.starts_with([' ', '-', '=']))
        })
        || !label
            .chars()
            .all(|c| c.is_alphanumeric() || " -=_.:/#".contains(c))
    {
        return None;
    }
    Some(if printf {
        vec!["printf".into(), "%s\\n".into(), label.into()]
    } else {
        vec!["echo".into(), label.into()]
    })
}

// Python path_arguments expands ~/ from HOME. Only the unquoted form means
// the same to the shell. Keep a literal absolute prefix even for a glob or
// a basename that looks like a switch. No user lookup or link traversal.
fn home_operand(suffix: &str) -> Option<String> {
    let home = std::env::var("HOME").ok()?;
    let root = Path::new(&home);
    if !root.is_absolute()
        || !FileQuery::literal_path(&home)
        || !root.is_dir()
        || suffix.starts_with('/')
        || suffix.contains('~')
    {
        return None;
    }
    let path = root.join(suffix);
    if path.components().any(|c| c == Component::ParentDir) {
        return None;
    }
    for prefix in path.ancestors() {
        match fs::symlink_metadata(prefix) {
            Ok(meta) if !meta.is_symlink() => {}
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            _ => return None,
        }
    }
    path.into_os_string().into_string().ok()
}

// A fixed directory and slash survive shell expansion. Even a match named
// like an option is data. No shell qualifiers, parent traversal or globstar.
fn directory_pattern(word: &str) -> bool {
    if word.contains('{') {
        return brace_inputs(word).is_some();
    }
    directory_glob(word)
}

// One literal list in a multi-input file slot. Python sees the unexpanded
// operand. Check each shell alternative too, including the path formed at
// either join. A slash before the list prevents option injection.
fn brace_inputs(word: &str) -> Option<Vec<String>> {
    let (prefix, tail) = word.split_once('{')?;
    let (members, suffix) = tail.split_once('}')?;
    if !prefix.contains('/') || prefix.contains('*') || members.contains("..") {
        return None;
    }
    let mut inputs = Vec::new();
    for member in members.split(',') {
        if member.is_empty() || inputs.len() == 12 {
            return None;
        }
        let name = format!("{prefix}{member}{suffix}");
        if name.contains(".env") || !(FileQuery::literal_path(&name) || directory_glob(&name)) {
            return None;
        }
        inputs.push(name);
    }
    (inputs.len() > 1).then_some(inputs)
}

fn directory_glob(word: &str) -> bool {
    word.split_once('*')
        .is_some_and(|(prefix, _)| prefix.contains('/'))
        && !word.contains("**")
        && FileQuery::literal_path(&word.replace('*', "x"))
}

fn grep_selector(word: &str) -> bool {
    let Some(("--include" | "--exclude" | "--exclude-dir", glob)) = word.split_once('=') else {
        return false;
    };
    !glob.is_empty()
        && glob
            .chars()
            .all(|c| c.is_alphanumeric() || "*?._-".contains(c))
}

// Python's _owning_project walks absent targets up to a present ancestor.
// For a literal reader, an absent subtree cannot introduce another project.
// Keep single missing leaves in live directories on the existing replay path.
fn read_operand(path: &Path) -> bool {
    use std::io::ErrorKind::NotFound;

    match path.canonicalize() {
        Ok(_) => return true,
        Err(e) if e.kind() == NotFound => {}
        Err(_) => return false,
    }
    if path
        .components()
        .any(|c| c == Component::ParentDir || c.as_os_str().len() > 255)
    {
        return false;
    }
    // lstat distinguishes a missing component from a dangling link. Only
    // accept ENOENT all the way back to a directory we can actually resolve.
    for (missing, candidate) in path.ancestors().enumerate() {
        match fs::symlink_metadata(candidate) {
            Err(e) if e.kind() == NotFound => continue,
            Ok(_) => {
                return missing >= 2 && candidate.canonicalize().is_ok_and(|p| p.is_dir());
            }
            Err(_) => return false,
        }
    }
    false
}

fn grep_operands(words: &[&str]) -> Option<usize> {
    let end = words.iter().position(|s| *s == "-e").unwrap_or(words.len());
    let index = grep_options(&words[..end], 1)?;
    if words.get(index) == Some(&"-e") {
        let mut i = index;
        while words.get(i) == Some(&"-e") {
            let pattern = words.get(i + 1)?;
            if pattern.is_empty() || pattern.starts_with(['-', '=']) {
                return None;
            }
            i += 2;
        }
        return Some(i);
    }
    let pattern = words.get(index)?;
    (!pattern.is_empty() && !pattern.starts_with('=')).then_some(index + 1)
}

// Apply the same closed options on either side of the pattern. A separate
// numeric argument belongs to its flag and cannot hide another option.
fn grep_options(words: &[&str], mut index: usize) -> Option<usize> {
    while let Some(flags) = words.get(index).and_then(|s| s.strip_prefix('-')) {
        if let Some(number) = flags.strip_prefix(['A', 'B', 'C', 'm']) {
            let count = if number.is_empty() {
                index += 1;
                *words.get(index)?
            } else {
                number
            };
            if !context_count(count) {
                return None;
            }
        } else if !grep_selector(words[index])
            && (flags.is_empty() || !flags.chars().all(|c| "nEiFvwxlrcRohHaqsI".contains(c)))
        {
            return None;
        }
        index += 1;
    }
    Some(index)
}

// Only leading options. The caller validates every remaining operand as
// an input path, including after --. Do not pass option-looking filenames.
#[derive(Clone, Copy)]
struct Options {
    program: &'static str,
    flags: &'static str,
    numbers: &'static str,
    needs_input: bool,
}

const OPTIONS: &[Options] = &[
    Options {
        program: "pgrep",
        flags: "flxia",
        numbers: "",
        needs_input: true,
    },
    Options {
        program: "uname",
        flags: "amnprsv",
        numbers: "",
        needs_input: false,
    },
    Options {
        program: "md5",
        flags: "qr",
        numbers: "",
        needs_input: true,
    },
    Options {
        program: "cmp",
        flags: "sl",
        numbers: "",
        needs_input: true,
    },
    Options {
        program: "du",
        flags: "ahkmscHx",
        numbers: "dt",
        needs_input: false,
    },
    Options {
        program: "df",
        flags: "aghikmHP",
        numbers: "",
        needs_input: false,
    },
    Options {
        program: "lsof",
        flags: "nPla",
        numbers: "p",
        needs_input: false,
    },
    Options {
        program: "sort",
        flags: "nruhfVbg",
        numbers: "",
        needs_input: true,
    },
];

impl Options {
    fn operands(self, words: &[&str], stdin: bool) -> Option<usize> {
        let mut i = 1;
        while let Some(option) = words.get(i).and_then(|w| w.strip_prefix('-')) {
            i += 1;
            if self.program == "lsof" {
                match option {
                    "d" if words.get(i) == Some(&"cwd") => {
                        i += 1;
                        continue;
                    }
                    "iTCP" | "sTCP:LISTEN" => continue,
                    value
                        if value.strip_prefix("iTCP:").is_some_and(|port| {
                            context_count(port) && port.parse::<u16>().is_ok()
                        }) =>
                    {
                        continue
                    }
                    _ => {}
                }
            }
            if option == "-" {
                break;
            }
            if option.is_empty() {
                return None;
            }
            for (offset, ch) in option.char_indices() {
                if self.flags.contains(ch) {
                    continue;
                }
                if !self.numbers.contains(ch) {
                    return None;
                }
                let suffix = &option[offset + 1..];
                let value = if suffix.is_empty() {
                    i += 1;
                    *words.get(i - 1)?
                } else {
                    suffix
                };
                let number = if ch == 't' {
                    value.strip_suffix(['k', 'M', 'G']).unwrap_or(value)
                } else {
                    value
                };
                if !context_count(number) {
                    return None;
                }
                break;
            }
        }
        (stdin || !self.needs_input || i < words.len()).then_some(i)
    }
}

// Python permits unknown switches for some readers. Pin argv consumption
// independently so a missing value flag cannot silently pass that oracle.
#[test]
fn option_mutations() {
    let cases = [
        ("pgrep", "-fl", "seed", 2),
        ("uname", "-sm", "notes", 2),
        ("md5", "-q", "notes", 2),
        ("cmp", "-s", "notes", 2),
        ("du", "-hd", "2", 3),
        ("du", "-t", "3G", 3),
        ("df", "-hi", "notes", 2),
        ("lsof", "-nPp", "42", 3),
        ("sort", "-nr", "notes", 2),
    ];
    for &row in OPTIONS {
        let matches = |copy: Options| {
            cases.iter().any(|&(name, _, _, _)| name == copy.program)
                && cases.iter().filter(|c| c.0 == copy.program).all(
                    |&(name, flags, value, first)| {
                        copy.operands(&[name, flags, value, "notes"], false) == Some(first)
                            && copy.operands(&[name], false).is_some()
                                == !matches!(name, "sort" | "pgrep" | "md5" | "cmp")
                    },
                )
        };
        assert!(matches(row));
        let mut mutant = row;
        mutant.needs_input = !row.needs_input;
        assert!(!matches(mutant));
        for flag in row.numbers.chars() {
            let mut mutant = row;
            mutant.numbers = match flag {
                'd' => "t",
                't' => "d",
                _ => "",
            };
            assert!(!matches(mutant));
        }
    }
}

// Return the first file operand. Options with output paths or executable
// arguments never match, including abbreviations and combined short flags.
fn reader_operands(words: &[&str]) -> Option<usize> {
    let end = words.len();
    let fields =
        |s: &str| !s.is_empty() && s.bytes().all(|c| c.is_ascii_digit() || b",-".contains(&c));
    match words {
        ["sleep", seconds] if context_count(seconds) => Some(end),
        ["ps", "-p", pid, "-o", columns]
        | ["ps", "-o", columns, "-p", pid]
        | ["ps", "-ww", "-p", pid, "-o", columns]
            if pid.split(',').all(context_count) && ps_columns(columns) =>
        {
            Some(end)
        }
        ["ps", "-axo" | "-eo" | "-o" | "-Ao", columns]
        | ["ps", "-ax", "-o", columns]
        | ["ps", "-axo", columns, "-r" | "-m"]
        | ["ps", "-ww", "-axo", columns]
            if ps_columns(columns) =>
        {
            Some(end)
        }
        ["true"] | ["date"] | ["date", "-u" | "-R" | "-I" | "-Iseconds"] => Some(end),
        ["date", fmt] | ["date", "-u", fmt] if fmt.starts_with('+') => Some(end),
        ["seq", numbers @ ..]
            if (1..=3).contains(&numbers.len()) && numbers.iter().all(|s| context_count(s)) =>
        {
            Some(end)
        }
        ["command", "-v" | "-V", names @ ..] | ["type", names @ ..]
            if !names.is_empty()
                && names
                    .iter()
                    .all(|s| FileQuery::literal_path(s) && !s.contains(['/', ' '])) =>
        {
            Some(end)
        }
        ["diff", "-q" | "-u", _, _] => Some(2),
        ["diff", _, _] => Some(1),
        ["printf", fmt, args @ ..]
            if !fmt.starts_with('-')
                && !fmt.replace("%s", "").contains('%')
                && args.iter().all(|s| !s.starts_with(['-', '='])) =>
        {
            Some(end)
        }
        ["which" | "basename" | "dirname", name]
        | ["test", "-f" | "-d" | "-e" | "-s" | "-x" | "-r", name]
            if FileQuery::literal_path(name) =>
        {
            Some(end)
        }
        ["stat", "-f" | "-c", format, ..] if format.starts_with('%') => Some(3),
        ["file", "-b" | "-I", ..] => Some(2),
        ["stat" | "file", ..] => Some(1),
        // A second uniq operand is its output file.
        ["uniq", args @ ..] => {
            let flags = args
                .iter()
                .take_while(|s| matches!(**s, "-c" | "-d" | "-u" | "-i"))
                .count();
            (args.len() <= flags + 1).then_some(1 + flags)
        }
        ["cut", "-f" | "-c" | "-b", list, ..] if fields(list) => Some(3),
        ["cut", arg, ..]
            if ["-c", "-b", "-f"].iter().any(|p| {
                arg.strip_prefix(p)
                    .is_some_and(|list| list.split(',').all(cut_range))
            }) =>
        {
            Some(2)
        }
        ["cut", "-d", sep, "-f", list, ..] if sep.chars().count() == 1 && fields(list) => Some(5),
        ["cut", "-d:" | "-d," | "-d/" | "-d.", fields, ..]
            if fields
                .strip_prefix("-f")
                .is_some_and(|s| s.split(',').all(cut_range)) =>
        {
            Some(3)
        }
        ["tr", first, second]
            if (*first == "-d" || *first == "-s" || !first.starts_with('-'))
                && !second.starts_with('-') =>
        {
            Some(end)
        }
        ["jq", "-r" | "-c" | "-e" | "-rc" | "-cr" | "-s" | "-sr" | "-rs" | "-sc" | "-cs", filter, ..]
            if jq_filter::data_projection(filter) =>
        {
            Some(3)
        }
        ["jq", filter, ..] if jq_filter::data_projection(filter) => Some(2),
        ["awk", script] => {
            let body = script.strip_prefix('{')?.strip_suffix('}')?;
            let printed = body.trim_matches(' ').strip_prefix("print ")?;
            let field = printed.trim_start_matches(' ').strip_prefix('$')?;
            context_count(field).then_some(end)
        }
        _ => None,
    }
}

fn ps_columns(columns: &str) -> bool {
    columns.split(',').all(|s| {
        matches!(
            s.strip_suffix('=').unwrap_or(s),
            "pid"
                | "ppid"
                | "pgid"
                | "stat"
                | "state"
                | "etime"
                | "lstart"
                | "start"
                | "uid"
                | "tty"
                | "time"
                | "rss"
                | "vsz"
                | "user"
                | "comm"
                | "command"
                | "args"
                | "pcpu"
                | "pmem"
                | "%cpu"
                | "%mem"
        )
    })
}

fn find_tests(mut args: &[&str]) -> bool {
    while let Some((flag, rest)) = args.split_first() {
        args = match (*flag, rest) {
            ("-type", ["f" | "d" | "l", tail @ ..]) => tail,
            ("-name" | "-iname" | "-path" | "-ipath", [pattern, tail @ ..])
                if !pattern.is_empty() && !pattern.starts_with('-') =>
            {
                tail
            }
            ("-maxdepth" | "-mindepth" | "-mtime", [n, tail @ ..]) if context_count(n) => tail,
            ("-size", [size, tail @ ..])
                if context_count({
                    let n = size.strip_prefix('+').unwrap_or(size);
                    n.strip_suffix(['k', 'M', 'G', 'c']).unwrap_or(n)
                }) =>
            {
                tail
            }
            ("-not" | "-o" | "-or" | "-a" | "-print" | "-print0" | "-prune" | "-empty", _) => rest,
            _ => return false,
        };
    }
    true
}

// Never let a leading '+' introduce an option or expand the glob grammar.
fn plus_path(word: &str) -> bool {
    word.contains('+')
        && !word.starts_with(['+', '/'])
        && FileQuery::literal_path(&word.replace('+', "_"))
}

fn attached_limit(word: &str) -> bool {
    word.strip_prefix("-n")
        .or_else(|| word.strip_prefix("-c"))
        .is_some_and(context_count)
}

fn attached_count(word: &str) -> Option<&str> {
    [
        "-A",
        "-m",
        "-B",
        "-C",
        "--after-context=",
        "--before-context=",
        "--context=",
    ]
    .iter()
    .find_map(|prefix| word.strip_prefix(prefix))
}

fn rg_paths(tokens: &[&str]) -> Option<Vec<usize>> {
    // Hidden listings require explicit glob filters and no path operands.
    // LiteralArgs rejects shell expansion in these non-path slots.
    if let ["rg", "--files", "--hidden", filters @ ..] = tokens {
        return (!filters.is_empty()
            && filters.chunks(2).all(|pair| {
                let ["-g", pattern] = pair else { return false };
                let glob = pattern.strip_prefix('!').unwrap_or(pattern);
                !glob.starts_with(['-', '/'])
                    && glob.split('/').all(|part| !matches!(part, "" | "." | ".."))
                    && glob
                        .chars()
                        .all(|c| c.is_alphanumeric() || "*._/-".contains(c))
            }))
        .then(Vec::new);
    }
    let files = *tokens.get(1)? == "--files";
    let (mut index, mut pattern, mut literal) = (if files { 2 } else { 1 }, files, false);
    let mut paths = Vec::new();
    while index < tokens.len() {
        let word = tokens[index];
        if !literal && matches!(word, "-g" | "--glob") {
            index += 1;
            let glob = tokens.get(index)?;
            if glob.is_empty() || glob.starts_with('-') {
                return None;
            }
        } else if !literal && word.starts_with("--glob=") {
            let glob = word.strip_prefix("--glob=")?;
            if glob.is_empty() || glob.starts_with('-') {
                return None;
            }
        } else if !literal
            && !files
            && matches!(
                word,
                "-A" | "-B"
                    | "-C"
                    | "--after-context"
                    | "--before-context"
                    | "--context"
                    | "-m"
                    | "--max-count"
                    | "--max-columns"
            )
        {
            index += 1;
            if !context_count(tokens.get(index)?) {
                return None;
            }
        } else if !literal && !files && attached_count(word).is_some() {
            context_count(attached_count(word)?).then_some(())?;
        } else if !literal && word == "--" {
            literal = true;
        } else if !literal && !pattern && matches!(word, "-t" | "--type") {
            index += 1;
            let kind = tokens.get(index)?;
            if kind.is_empty() || !kind.bytes().all(|b| b.is_ascii_alphanumeric()) {
                return None;
            }
        } else if !literal && !files && word.starts_with('-') {
            let flags = &word[1..];
            let switch = matches!(
                word,
                "--hidden"
                    | "--no-ignore"
                    | "--no-filename"
                    | "--no-messages"
                    | "--no-heading"
                    | "--ignore-case"
                    | "--smart-case"
                    | "--files-with-matches"
                    | "--only-matching"
                    | "--count"
                    | "--line-number"
                    | "--fixed-strings"
            );
            if !switch && (flags.is_empty() || !flags.chars().all(|c| "NnisSFowlvcaq".contains(c)))
            {
                return None;
            }
        } else if !pattern {
            if word.is_empty() || word.starts_with('-') {
                return None;
            }
            pattern = true;
        } else {
            if !FileQuery::literal_path(word)
                && (!plus_path(word) || files)
                && !directory_pattern(word)
                && !SiblingPath::parse(word).is_some_and(|p| p.input("rg"))
            {
                return None;
            }
            paths.push(index);
        }
        index += 1;
    }
    pattern.then_some(paths)
}

fn context_count(word: &str) -> bool {
    !word.is_empty()
        && word.bytes().all(|b| b.is_ascii_digit())
        && word.parse::<u32>().is_ok_and(|n| n <= 1_000_000)
}

fn cut_range(text: &str) -> bool {
    positive_range(text, '-')
}

fn print_range(script: &str) -> bool {
    script
        .trim_matches(' ')
        .strip_suffix('p')
        .is_some_and(|s| positive_range(s, ','))
}

fn positive_range(address: &str, separator: char) -> bool {
    let number = |word: &str| {
        (!word.is_empty() && word.bytes().all(|c| c.is_ascii_digit()))
            .then(|| word.parse::<u32>().ok())
            .flatten()
            .filter(|n| (1..=1_000_000).contains(n))
    };
    match address.split_once(separator) {
        Some(("", n) | (n, "")) if separator == '-' => number(n).is_some(),
        Some((first, last)) => {
            matches!((number(first), number(last)), (Some(a), Some(b)) if a <= b)
        }
        None => number(address).is_some(),
    }
}

fn resolvable_prefix(path: &Path) -> bool {
    let mut prefix = PathBuf::new();
    for component in path.components() {
        prefix.push(component);
        match fs::symlink_metadata(&prefix) {
            Ok(_) if prefix.canonicalize().is_ok() => {}
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => return true,
            _ => return false,
        }
    }
    true
}
