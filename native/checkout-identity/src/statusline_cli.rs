//! owner: shared Claude and AGY statusline arguments; allowed imports: std, ArgparseHelp, PythonText;
//! forbidden imports: providers, filesystem, stdin and subprocesses; callers/tests: StatuslineProcess,
//! test_claude_statusline and test_native_statusline; verification: exact help and error streams.
use crate::{argparse_help::ArgparseHelp, python_text::PythonText};
use std::{
    env,
    ffi::OsString,
    io::{self, IsTerminal, Write},
};

#[derive(Debug, PartialEq)]
pub(super) enum Selection<'a> {
    Render(&'a str),
    Help,
    MissingChain,
    Ambiguous(&'a str),
    Unknown(String),
}

fn plain_option(arg: &str) -> bool {
    arg == "-h"
        || arg.strip_prefix("--").is_some_and(|name| {
            !name.is_empty()
                && name
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
        })
}

fn chain_flag(flag: &str) -> bool {
    flag.len() > 2 && "--chain".starts_with(flag)
}

impl<'a> Selection<'a> {
    pub(super) fn parse(args: &'a [OsString]) -> Option<Self> {
        // Some argparse versions classify the entire option list before
        // acting on help or reporting a missing value. Only the empty long
        // prefix can match both --help and --chain. Stop at the literal --.
        if env!("MORU_ARGPARSE_AMBIGUITY") == "prescan" {
            for arg in args.iter().take_while(|arg| *arg != "--") {
                let text = arg.to_str()?;
                if text.starts_with("--=") {
                    return text
                        .bytes()
                        .all(|byte| byte.is_ascii_graphic())
                        .then_some(Self::Ambiguous(text));
                }
            }
        }
        let mut chain = "";
        let mut extras = Vec::new();
        let mut words = args.iter();
        while let Some(word) = words.next() {
            let arg = word.to_str()?;
            // Help and missing values act immediately. argparse reports extras
            // only after processing every recognized option.
            if matches!(arg, "-h" | "--h" | "--he" | "--hel" | "--help") {
                return Some(Self::Help);
            }
            let (flag, inline) = arg
                .split_once('=')
                .map_or((arg, None), |(f, v)| (f, Some(v)));
            if chain_flag(flag) {
                if let Some(value) = inline {
                    chain = value;
                    continue;
                }
                let Some(next) = words.next() else {
                    return Some(Self::MissingChain);
                };
                let value = next.to_str()?;
                if !PythonText::ordinary_option_value(value) {
                    let next_chain = value
                        .split_once('=')
                        .is_some_and(|(flag, _)| chain_flag(flag));
                    return (plain_option(value) || next_chain).then_some(Self::MissingChain);
                }
                chain = value;
            } else if plain_option(arg)
                || (!arg.is_empty()
                    && !arg.starts_with('-')
                    && arg.bytes().all(|c| c.is_ascii_graphic()))
            {
                extras.push(arg);
            } else {
                return None;
            }
        }
        Some(if extras.is_empty() {
            Self::Render(chain)
        } else {
            Self::Unknown(extras.join(" "))
        })
    }

    pub(super) fn standalone(self, agy: bool) -> Option<i32> {
        if io::stdout().is_terminal()
            || io::stderr().is_terminal()
            || ["FORCE_COLOR", "PYTHON_COLORS", "LANGUAGE"]
                .iter()
                .any(|key| env::var_os(key).is_some())
        {
            return None;
        }
        for key in ["LC_ALL", "LC_MESSAGES", "LANG"] {
            if let Some(locale) = env::var_os(key) {
                if !matches!(
                    locale.to_str()?,
                    "" | "C" | "POSIX" | "C.UTF-8" | "en_US.UTF-8"
                ) {
                    return None;
                }
            }
        }
        let columns = match env::var_os("COLUMNS") {
            Some(value) => value.to_str()?.trim().parse::<usize>().ok()?,
            None => 80,
        };
        if !(72..=512).contains(&columns) {
            return None;
        }
        let (status, text) = message(agy, self, columns - 2)?;
        let write = |out: &mut dyn Write| out.write_all(text.as_bytes()).and_then(|_| out.flush());
        let result = if status == 0 {
            write(&mut io::stdout().lock())
        } else {
            write(&mut io::stderr().lock())
        };
        Some(if result.is_ok() { status } else { 1 })
    }
}

fn message(agy: bool, selection: Selection<'_>, width: usize) -> Option<(i32, String)> {
    let (prog, runtime) = if agy {
        ("agy_statusline.py", "Antigravity (AGY)")
    } else {
        ("claude_statusline.py", "Claude Code")
    };
    let mut out = ArgparseHelp::usage(prog, &["[-h]", "[--chain CHAIN]"], width);
    if selection == Selection::Help {
        out.push_str(&format!(
            "\nRender the Moru status line for {runtime}.\n\n{}\n",
            env!("MORU_ARGPARSE_OPTIONS_TITLE")
        ));
        out.push_str("  -h, --help     show this help message and exit\n  --chain CHAIN ");
        // argparse uses the longest invocation plus four columns here.
        let mut column = 16;
        for word in "shell command that previously held the status line; it is given the same payload and its output is kept".split_ascii_whitespace() {
            if column + 1 + word.len() > width {
                out.push_str("\n                ");
                column = 16;
            }
            out.push(' ');
            out.push_str(word);
            column += 1 + word.len();
        }
        out.push('\n');
        return Some((0, out));
    }
    let reason = match selection {
        Selection::Ambiguous(arg) => format!("ambiguous option: {arg} could match --help, --chain"),
        Selection::MissingChain => "argument --chain: expected one argument".to_owned(),
        Selection::Unknown(args) => format!("unrecognized arguments: {args}"),
        _ => return None,
    };
    out.push_str(&format!("{prog}: error: {reason}\n"));
    Some((2, out))
}

#[cfg(test)]
mod tests {
    use super::{message, Selection};
    use std::ffi::OsString;

    #[test]
    fn chain_values_require_complete_arguments_and_the_last_one_wins() {
        for value in ["", "-", "-1", "-.25", "-٣.٤", "-12\n", "printf x=y"] {
            let words = ["--chain=unused", "--cha", value].map(OsString::from);
            assert_eq!(Selection::parse(&words), Some(Selection::Render(value)));
        }
        let words = ["--chain", "-1", "--c=--not-an-option=a"].map(OsString::from);
        assert_eq!(
            Selection::parse(&words),
            Some(Selection::Render("--not-an-option=a"))
        );
        for value in ["-1e3", "-1.", "-x", "--", "-h=extra"] {
            let words = ["--chain=unused", "--chain", value].map(OsString::from);
            assert!(Selection::parse(&words).is_none());
        }
    }

    #[test]
    fn ordered_diagnostics_never_select_a_prior_chain() {
        use Selection::{Help, MissingChain, Unknown};
        for (words, expected) in [
            (vec!["--chain=unused", "--he", "--chain"], Help),
            (vec!["--unknown", "--chain=unused", "-h"], Help),
            (vec!["--chain=unused", "--c", "--help"], MissingChain),
            (vec!["--chain=unused", "--cha"], MissingChain),
            (vec!["--chain", "--bad"], MissingChain),
            (vec!["--cha", "--c=printf ignored"], MissingChain),
            (
                vec!["--bad", "--chain=unused", "tail", "--other"],
                Unknown("--bad tail --other".to_owned()),
            ),
        ] {
            let args: Vec<_> = words.into_iter().map(OsString::from).collect();
            assert_eq!(Selection::parse(&args), Some(expected));
        }
    }

    #[test]
    fn ambiguity_follows_the_build_interpreter_and_respects_separator() {
        let args = ["--help", "--=first", "--=second"].map(OsString::from);
        let expected = if env!("MORU_ARGPARSE_AMBIGUITY") == "prescan" {
            Selection::Ambiguous("--=first")
        } else {
            Selection::Help
        };
        assert_eq!(Selection::parse(&args), Some(expected));
        let args = ["--help", "--", "--=first"].map(OsString::from);
        assert_eq!(Selection::parse(&args), Some(Selection::Help));
        let args = ["--chain=--=first"].map(OsString::from);
        assert_eq!(Selection::parse(&args), Some(Selection::Render("--=first")));
    }

    #[test]
    fn help_wraps_at_the_short_option_table_indent() {
        let (code, text) = message(false, Selection::Help, 78).unwrap();
        assert_eq!(code, 0);
        assert!(text
            .ends_with("it is\n                 given the same payload and its output is kept\n"));
        assert_eq!(message(true, Selection::MissingChain, 78).unwrap().0, 2);
        assert!(message(true, Selection::Render("value"), 78).is_none());
    }
}
