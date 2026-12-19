//! owner: standalone Claude and AGY statusline diagnostics; allowed imports: std, ArgparseHelp;
//! forbidden imports: providers, filesystem, stdin and subprocesses; callers/tests: StatuslineProcess,
//! test_claude_statusline and test_native_statusline; verification: exact help and error streams.
use crate::argparse_help::ArgparseHelp;
use std::{
    env,
    ffi::OsString,
    io::{self, IsTerminal, Write},
};

pub(super) fn standalone(agy: bool, args: &[OsString]) -> Option<i32> {
    let [arg] = args else { return None };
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
    let (status, text) = message(agy, arg.to_str()?, columns - 2)?;
    let write = |out: &mut dyn Write| out.write_all(text.as_bytes()).and_then(|_| out.flush());
    let result = if status == 0 {
        write(&mut io::stdout().lock())
    } else {
        write(&mut io::stderr().lock())
    };
    Some(if result.is_ok() { status } else { 1 })
}

fn message(agy: bool, arg: &str, width: usize) -> Option<(i32, String)> {
    let (prog, runtime) = if agy {
        ("agy_statusline.py", "Antigravity (AGY)")
    } else {
        ("claude_statusline.py", "Claude Code")
    };
    let mut out = ArgparseHelp::usage(prog, &["[-h]", "[--chain CHAIN]"], width);
    if matches!(arg, "-h" | "--h" | "--he" | "--hel" | "--help") {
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
    let name = arg.strip_prefix("--")?;
    if name.is_empty() || !name.bytes().all(|c| c.is_ascii_alphabetic() || c == b'-') {
        return None;
    }
    let reason = if "--chain".starts_with(arg) {
        "argument --chain: expected one argument".to_owned()
    } else {
        format!("unrecognized arguments: {arg}")
    };
    out.push_str(&format!("{prog}: error: {reason}\n"));
    Some((2, out))
}

#[cfg(test)]
mod tests {
    use super::message;

    #[test]
    fn help_wraps_at_the_short_option_table_indent() {
        let (code, text) = message(false, "--he", 78).unwrap();
        assert_eq!(code, 0);
        assert!(text
            .ends_with("it is\n                 given the same payload and its output is kept\n"));
        assert_eq!(message(true, "--cha", 78).unwrap().0, 2);
        assert!(message(true, "--chain=value", 78).is_none());
    }
}
