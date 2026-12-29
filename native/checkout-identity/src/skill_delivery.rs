//! owner: skill-delivery CLI; allowed imports: source guard, argparse, read-only report;
//! forbidden imports: maintenance, writes, finish gates; callers/tests: launcher_main;
//! verification: test_native_skill_delivery with only Git on PATH.
mod history;
mod state;
use crate::{
    argparse_help::ArgparseHelp, pretool_guard::CallbackGuard, python_encoding::PythonEncoding,
};
use sha2::{Digest, Sha256};
use std::{
    env,
    ffi::OsString,
    io::{self, Write},
    path::PathBuf,
};

const NAME: &str = "agent_skill_delivery.py";
const PARTS: &[&str] = &["[-h]", "[--branch BRANCH]", "[--state-root STATE_ROOT]"];

fn digest(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}
fn hex(s: &str, n: usize) -> bool {
    s.len() == n
        && s.bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

pub(crate) fn dispatch(launcher: &OsString, args: &[OsString]) {
    if args.first().is_some_and(|a| a == "skill-delivery") {
        std::process::exit(run(launcher, args));
    }
}

fn run(launcher: &OsString, args: &[OsString]) -> i32 {
    if env::var_os("MORU_LAUNCHER_BACKEND").is_some_and(|v| v != "auto" && v != "rust")
        || CallbackGuard::root(launcher, "skill-delivery").is_none()
        || !PythonEncoding::utf8()
    {
        crate::exec_python(launcher, args)
    }
    let Some((code, text)) = render(&args[1..]) else {
        crate::exec_python(launcher, args)
    };
    let result = if code == 0 {
        writeln!(io::stdout().lock(), "{text}")
    } else {
        writeln!(io::stderr().lock(), "{text}")
    };
    if result.is_err() {
        1
    } else {
        code
    }
}

fn width() -> Option<usize> {
    if env!("MORU_NEXT_ARGPARSE_COLOR") == "true"
        && env::var_os("NO_COLOR").is_none()
        && unsafe { libc::isatty(1) == 1 || libc::isatty(2) == 1 }
    {
        return None;
    }
    if ["LANGUAGE", "FORCE_COLOR", "PYTHON_COLORS"]
        .iter()
        .any(|k| env::var_os(k).is_some_and(|v| !v.is_empty()))
    {
        return None;
    }
    for k in ["LC_ALL", "LC_MESSAGES", "LANG"] {
        if let Some(locale) = env::var_os(k).filter(|s| !s.is_empty()) {
            if !matches!(
                locale.to_str()?.split('.').next()?,
                "C" | "POSIX" | "en_US" | "en_GB"
            ) {
                return None;
            }
            break;
        }
    }
    let columns = match env::var_os("COLUMNS") {
        Some(v) => v.to_str()?.trim().parse::<usize>().ok()?,
        None => {
            let mut size: libc::winsize = unsafe { std::mem::zeroed() };
            if unsafe { libc::ioctl(1, libc::TIOCGWINSZ, &mut size) } == 0 && size.ws_col > 0 {
                size.ws_col.into()
            } else {
                80
            }
        }
    };
    (60..=512).contains(&columns).then(|| columns - 2)
}

fn error(reason: String) -> Option<(i32, String)> {
    let usage = ArgparseHelp::usage(NAME, PARTS, width()?);
    Some((2, format!("{usage}{NAME}: error: {reason}")))
}

fn help() -> Option<(i32, String)> {
    let width = width()?;
    let text = ArgparseHelp::help(
        NAME,
        PARTS,
        "Inspect pending skill reviews and compare verified bytes with local Git history.",
        env!("MORU_ARGPARSE_OPTIONS_TITLE"),
        &[
            ("-h, --help", "show this help message and exit"),
            ("--branch BRANCH", "local integration branch"),
            ("--state-root STATE_ROOT", ""),
        ],
        width,
    );
    let tail = ArgparseHelp::epilog(
        "integrated means exact bytes on the branch. changed_since needs review. \
         unconfirmed means no match from the verification base. unknown includes legacy \
         receipts and incomplete history. Repeated observations are hints, not proof of failure.",
        width,
    );
    Some((0, format!("{text}\n{tail}")))
}

fn render(args: &[OsString]) -> Option<(i32, String)> {
    let mut args = args
        .iter()
        .map(|s| s.to_str())
        .collect::<Option<Vec<_>>>()?
        .into_iter();
    let mut branch = "main";
    let mut root = PathBuf::from(env::var_os("HOME")?).join(".moru");
    let mut extra = vec![];
    while let Some(arg) = args.next() {
        if arg == "--" {
            extra.push(arg);
            extra.extend(args);
            break;
        }
        let (key, inline) = arg
            .split_once('=')
            .map_or((arg, None), |(k, v)| (k, Some(v)));
        let option = if key == "-h" {
            Some("--help")
        } else {
            ["--branch", "--state-root", "--help"]
                .into_iter()
                .find(|o| key.len() > 2 && o.starts_with(key))
        };
        let Some(option) = option else {
            if arg.starts_with("-h") {
                return None;
            }
            extra.push(arg);
            continue;
        };
        if option == "--help" {
            if let Some(v) = inline {
                if v.contains(['\'', '\\', '\n']) {
                    return None;
                }
                return error(format!(
                    "argument -h/--help: ignored explicit argument '{v}'"
                ));
            }
            return help();
        }
        let Some(value) = inline.or_else(|| args.next()) else {
            return error(format!("argument {option}: expected one argument"));
        };
        if inline.is_none() && value.starts_with('-') && value != "-" && !value.contains(' ') {
            if value.as_bytes()[1].is_ascii_digit() || value.starts_with("-.") {
                return None;
            }
            return error(format!("argument {option}: expected one argument"));
        }
        if option == "--branch" {
            branch = value
        } else {
            root = value.into()
        }
    }
    if !extra.is_empty() {
        return error(format!("unrecognized arguments: {}", extra.join(" ")));
    }
    Some((0, state::report(&root.join("skill-learning"), branch)?))
}
