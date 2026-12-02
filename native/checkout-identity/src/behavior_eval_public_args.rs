//! owner: offline evaluator public argv admission; allowed imports: std paths
//! and argument strings; forbidden imports: file reads, subprocesses, runtime
//! options; callers/tests: BehaviorEvalCli and public CLI differential tests.

use std::ffi::OsString;

pub(super) struct BehaviorEvalPublicArgs;

impl BehaviorEvalPublicArgs {
    const OPTIONS: [&str; 4] = ["--cases", "--traces", "--artifact-root", "--providers"];
    const REQUIRED: usize = 3;

    pub(super) fn normalize(args: &[OsString]) -> Result<Option<Vec<OsString>>, String> {
        let Some(args) = args
            .iter()
            .map(|arg| arg.to_str())
            .collect::<Option<Vec<_>>>()
        else {
            return Ok(None);
        };
        let mut words = args.into_iter().peekable();
        let mut normalized = Vec::new();
        let mut seen = [false; Self::REQUIRED];
        let mut extra = Vec::new();
        let value = |word: &&str| {
            !word.starts_with('-')
                || *word == "-"
                || word.strip_prefix('-').is_some_and(|digits| {
                    !digits.is_empty() && digits.bytes().all(|byte| byte.is_ascii_digit())
                })
        };
        while let Some(word) = words.next() {
            if matches!(word, "-h" | "--h" | "--he" | "--hel" | "--help") {
                return Ok(Some(vec![OsString::from("--help")]));
            }
            let (option, inline) = word
                .split_once('=')
                .map_or((word, None), |(key, text)| (key, Some(text)));
            let Some(index) = Self::option_index(option) else {
                // Attached help values have argparse-specific diagnostics.
                if word.starts_with("--")
                    && word.len() > 2
                    && !"--help".starts_with(option)
                    && word
                        .bytes()
                        .all(|byte| byte.is_ascii_alphanumeric() || b"-_=".contains(&byte))
                {
                    extra.push(word);
                    continue;
                }
                return Ok(None);
            };
            let name = Self::OPTIONS[index];
            let argument = if let Some(text) = inline {
                text.to_owned()
            } else {
                let Some(first) = words.next_if(value) else {
                    if words.peek().is_some_and(|word| {
                        Self::option_index(word.split('=').next().unwrap_or(word)).is_none()
                    }) {
                        // A dash-prefixed value or help can change argparse precedence.
                        return Ok(None);
                    }
                    let count = if name == "--providers" {
                        "at least one"
                    } else {
                        "one"
                    };
                    return Err(format!("argument {name}: expected {count} argument"));
                };
                if name == "--providers" {
                    let mut values = vec![first];
                    while let Some(text) = words.next_if(value) {
                        values.push(text);
                    }
                    values.join(",")
                } else {
                    first.to_owned()
                }
            };
            normalized.push(OsString::from(format!("{name}={argument}")));
            if let Some(slot) = seen.get_mut(index) {
                *slot = true;
            }
        }
        let missing: Vec<_> = seen
            .into_iter()
            .zip(Self::OPTIONS)
            .filter_map(|(present, name)| (!present).then_some(name))
            .collect();
        if !missing.is_empty() {
            Err(format!(
                "the following arguments are required: {}",
                missing.join(", ")
            ))
        } else if !extra.is_empty() {
            Err(format!("unrecognized arguments: {}", extra.join(" ")))
        } else {
            Ok(Some(normalized))
        }
    }

    fn option_index(option: &str) -> Option<usize> {
        if !option.starts_with("--") || option.len() <= 2 {
            return None;
        }
        let mut matches = Self::OPTIONS
            .iter()
            .enumerate()
            .filter(|(_, name)| name.starts_with(option));
        let (index, _) = matches.next()?;
        matches.next().is_none().then_some(index)
    }
}
