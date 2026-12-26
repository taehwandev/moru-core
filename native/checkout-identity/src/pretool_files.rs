//! Closed file-query shapes and conservative filesystem eligibility.
use std::{
    fs,
    path::{Component, Path, PathBuf},
};

pub(crate) struct FileQuery {
    tokens: Vec<String>,
    paths: Vec<usize>,
}

impl FileQuery {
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

    pub(crate) fn command(command: &str) -> Option<Self> {
        let tokens = crate::literal_args::LiteralArgs::parse(command)?;
        Self::parse(tokens, false)
    }

    pub(crate) fn stdin_filter(command: &str) -> Option<Self> {
        let mut tokens = crate::literal_args::LiteralArgs::parse(command)?;
        match tokens.first()?.as_str() {
            "rg" => {
                if tokens.get(1).is_some_and(|t| t == "--files") {
                    return None;
                }
                // The extra -n is validation metadata only.
                if !tokens.get(1).is_some_and(|t| t == "-n") {
                    tokens.insert(1, "-n".to_owned());
                }
            }
            "grep" | "sed" | "head" | "tail" | "wc" | "sort" | "uniq" | "cut" | "tr" | "jq"
            | "awk" => {}
            _ => return None,
        }
        let query = Self::parse(tokens, true)?;
        query.paths.is_empty().then_some(query)
    }

    fn parse(tokens: Vec<String>, stdin: bool) -> Option<Self> {
        if tokens.len() > 20 {
            return None;
        }
        let values: Vec<_> = tokens.iter().map(String::as_str).collect();
        if values.first() == Some(&"rg") {
            let paths = rg_paths(&values)?;
            return Some(Self { tokens, paths });
        }
        let operands = match values.as_slice() {
            ["echo", args @ ..] if args.iter().all(|s| !s.starts_with(['-', '='])) => values.len(),
            ["grep", ..] => grep_operands(&values)?,
            ["cat", "-n", _, ..] => 2,
            ["cat", _, ..] => 1,
            ["head" | "tail", "-n", count, ..] if context_count(count) => 3,
            ["head" | "tail", ..] => 1,
            ["wc", "-l" | "-w" | "-c" | "-m", ..] => 2,
            ["wc", ..] => 1,
            ["sed", "-n", script, ..] if script.split(';').all(print_range) => 3,
            ["ls", "-l" | "-a" | "-la" | "-al" | "-lh" | "-lah" | "-alh", ..] => 2,
            ["ls", ..] => 1,
            ["find", root, args @ ..] if Self::literal_path(root) && find_tests(args) => {
                return Some(Self {
                    tokens,
                    paths: vec![1],
                });
            }
            _ => reader_operands(&values)?,
        };
        const OPTIONAL: &[&str] = &[
            "ls", "echo", "date", "df", "du", "printf", "true", "test", "which", "basename",
            "dirname",
        ];
        if !stdin && operands == values.len() && !OPTIONAL.contains(&values[0]) {
            return None;
        }
        if !values[operands..]
            .iter()
            .all(|word| Self::literal_path(word))
        {
            return None;
        }
        Some(Self {
            paths: (operands..tokens.len()).collect(),
            tokens,
        })
    }

    pub(crate) fn executable(&self) -> &'static str {
        const READERS: &[&str] = &[
            "echo", "grep", "rg", "cat", "head", "tail", "wc", "sed", "ls", "find", "sort", "uniq",
            "cut", "tr", "jq", "awk", "basename", "dirname", "stat", "file", "du", "df", "date",
            "which", "test", "true", "printf",
        ];
        READERS
            .iter()
            .copied()
            .find(|name| *name == self.tokens[0])
            .expect("validated reader")
    }

    pub(crate) fn ready(&self, cwd: &Path) -> bool {
        self.tokens
            .iter()
            .filter(|p| !p.starts_with('-'))
            .all(|p| resolvable_prefix(&cwd.join(p)))
            && self
                .paths
                .iter()
                .all(|index| cwd.join(&self.tokens[*index]).canonicalize().is_ok())
    }
}

fn grep_operands(words: &[&str]) -> Option<usize> {
    let mut index = 1;
    while let Some(flags) = words.get(index)?.strip_prefix('-') {
        if flags.is_empty() || !flags.chars().all(|c| "nEiFvwxlrcR".contains(c)) {
            return None;
        }
        index += 1;
    }
    (!words[index].is_empty() && !words[index].starts_with('=')).then_some(index + 1)
}

// Return the first file operand. Options with output paths or executable
// arguments never match, including abbreviations and combined short flags.
fn reader_operands(words: &[&str]) -> Option<usize> {
    let end = words.len();
    let fields =
        |s: &str| !s.is_empty() && s.bytes().all(|c| c.is_ascii_digit() || b",-".contains(&c));
    match words {
        ["true"] | ["date"] | ["date", "-u"] => Some(end),
        ["date", fmt] | ["date", "-u", fmt] if fmt.starts_with('+') => Some(end),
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
        ["du" | "df", "-h" | "-k", ..]
        | ["du", "-sh" | "-hs" | "-s", ..]
        | ["file", "-b" | "-I", ..] => Some(2),
        ["stat" | "du" | "df" | "file", ..] => Some(1),
        ["sort", args @ ..] => Some(
            1 + args
                .iter()
                .take_while(|s| {
                    s.strip_prefix('-')
                        .is_some_and(|v| !v.is_empty() && v.chars().all(|c| "nruhfV".contains(c)))
                })
                .count(),
        ),
        // A second uniq operand is its output file.
        ["uniq", args @ ..] => {
            let flags = args
                .iter()
                .take_while(|s| matches!(**s, "-c" | "-d" | "-u" | "-i"))
                .count();
            (args.len() <= flags + 1).then_some(1 + flags)
        }
        ["cut", "-f" | "-c" | "-b", list, ..] if fields(list) => Some(3),
        ["cut", "-d", sep, "-f", list, ..] if sep.chars().count() == 1 && fields(list) => Some(5),
        ["tr", first, second]
            if (*first == "-d" || *first == "-s" || !first.starts_with('-'))
                && !second.starts_with('-') =>
        {
            Some(end)
        }
        ["jq", "-r" | "-c" | "-e", filter, ..] if jq_filter(filter) => Some(3),
        ["jq", filter, ..] if jq_filter(filter) => Some(2),
        ["awk", script] => {
            let body = script.strip_prefix('{')?.strip_suffix('}')?;
            let printed = body.trim_matches(' ').strip_prefix("print ")?;
            let field = printed.trim_start_matches(' ').strip_prefix('$')?;
            context_count(field).then_some(end)
        }
        _ => None,
    }
}

fn jq_filter(filter: &str) -> bool {
    filter.split('|').all(|item| {
        let expr = item.trim_matches(' ');
        matches!(expr, "keys" | "length" | "values")
            || (expr.starts_with('.')
                && expr
                    .chars()
                    .all(|c| c.is_ascii_alphanumeric() || "._[]?".contains(c)))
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
            ("-not" | "-o" | "-or" | "-a" | "-print" | "-print0" | "-prune" | "-empty", _) => rest,
            _ => return false,
        };
    }
    true
}

fn rg_paths(tokens: &[&str]) -> Option<Vec<usize>> {
    let files = match tokens.get(1)? {
        &"--files" => true,
        &"-n" => false,
        _ => return None,
    };
    let (mut index, mut pattern, mut literal) = (2, files, false);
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
                "-A" | "-B" | "-C" | "--after-context" | "--before-context" | "--context"
            )
        {
            index += 1;
            if !context_count(tokens.get(index)?) {
                return None;
            }
        } else if !literal
            && !files
            && [
                "-A",
                "-B",
                "-C",
                "--after-context=",
                "--before-context=",
                "--context=",
            ]
            .iter()
            .any(|prefix| word.starts_with(prefix))
        {
            let value = [
                "-A",
                "-B",
                "-C",
                "--after-context=",
                "--before-context=",
                "--context=",
            ]
            .iter()
            .find_map(|prefix| word.strip_prefix(prefix))?;
            if !context_count(value) {
                return None;
            }
        } else if !literal && word == "--" {
            literal = true;
        } else if !pattern {
            if word.is_empty() || word.starts_with('-') {
                return None;
            }
            pattern = true;
        } else {
            if !FileQuery::literal_path(word) {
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

fn print_range(script: &str) -> bool {
    let Some(address) = script.trim_matches(' ').strip_suffix('p') else {
        return false;
    };
    let number = |word: &str| {
        (!word.is_empty() && word.bytes().all(|c| c.is_ascii_digit()))
            .then(|| word.parse::<u32>().ok())
            .flatten()
            .filter(|n| (1..=1_000_000).contains(n))
    };
    match address.split_once(',') {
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
