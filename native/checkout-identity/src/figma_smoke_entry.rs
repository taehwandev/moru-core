//! owner: Figma live smoke argument admission; allowed imports: callback guard,
//! encoding, smoke bundle inspection, process environment and stdout;
//! forbidden imports: network and extraction;
//! callers/tests: public launcher and native Figma smoke entry fixtures;
//! verification: CLI skip bytes and pre-effect Python delegation.
use crate::{
    argparse_help::ArgparseHelp, pretool_guard::CallbackGuard, python_encoding::PythonEncoding,
    python_float::PythonFloat, python_text::PythonText,
};
use std::{
    ffi::OsString,
    io,
    io::{IsTerminal, Write},
    path::Path,
};

#[path = "figma_smoke_bundle.rs"]
mod bundle;

#[path = "figma_smoke_orchestration.rs"]
mod orchestration;

struct Options<'a> {
    name: &'a str,
    url: Option<&'a str>,
    quick: bool,
    scale: f64,
}

fn options(args: &[OsString]) -> Option<Options<'_>> {
    let mut options = Options {
        name: "FIGMA_TOKEN",
        url: None,
        quick: false,
        scale: 3.0,
    };
    let mut args = args.iter();
    while let Some(arg) = args.next() {
        let arg = arg.to_str()?;
        let (spelling, attached) = arg
            .split_once('=')
            .map_or((arg, None), |(key, value)| (key, Some(value)));
        if !spelling.starts_with("--") || spelling.len() <= 2 {
            return None;
        }
        let key = ["--url", "--token-env", "--scale", "--quick"]
            .into_iter()
            .find(|option| option.starts_with(spelling))?;
        if key == "--quick" {
            attached.is_none().then_some(())?;
            options.quick = true;
            continue;
        }
        let value = match attached {
            Some(value) => value,
            None => {
                let value = args.next()?.to_str()?;
                if value.starts_with('-') {
                    return None;
                }
                value
            }
        };
        match key {
            "--url" => options.url = Some(value),
            "--token-env"
                if !value.is_empty()
                    && value
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b == b'_') =>
            {
                options.name = value
            }
            "--scale" => options.scale = PythonFloat::parse(value)?,
            _ => return None,
        }
    }
    Some(options)
}

fn help(args: &[OsString]) -> Option<String> {
    let [arg] = args else { return None };
    if !matches!(
        arg.to_str(),
        Some("-h" | "--h" | "--he" | "--hel" | "--help")
    ) || io::stdout().is_terminal()
        || ["FORCE_COLOR", "PYTHON_COLORS", "LANGUAGE"]
            .iter()
            .any(|name| std::env::var_os(name).is_some())
    {
        return None;
    }
    for name in ["LC_ALL", "LC_MESSAGES", "LANG"] {
        if let Some(locale) = std::env::var_os(name).filter(|locale| !locale.is_empty()) {
            if !matches!(locale.to_str()?, "C" | "POSIX" | "C.UTF-8" | "en_US.UTF-8") {
                return None;
            }
            break;
        }
    }
    let width = match std::env::var_os("COLUMNS") {
        Some(value) => value.to_str()?.trim().parse::<usize>().ok()?,
        None => 80,
    };
    if !(40..=10_000).contains(&width) {
        return None;
    }
    Some(ArgparseHelp::help(
        "live_smoke.py",
        &["[-h]", "[--url URL]", "[--scale SCALE]", "[--token-env TOKEN_ENV]", "[--quick]"],
        "figma-handoff live smoke harness",
        env!("MORU_ARGPARSE_OPTIONS_TITLE"),
        &[
            ("-h, --help", "show this help message and exit"),
            ("--url URL", ""),
            ("--scale SCALE", ""),
            ("--token-env TOKEN_ENV", ""),
            ("--quick", "Schema + frame PNG + layout coverage only; skip asset export (fast on large flows)."),
        ],
        width - 2,
    ))
}

fn inspect_fixture(args: &[OsString]) -> Option<io::Result<()>> {
    let [path, quick, scale] = args else {
        return None;
    };
    let path = Path::new(path);
    if !path.is_absolute() || !(quick == "0" || quick == "1") {
        return None;
    }
    let scale = scale.to_str()?.parse::<f64>().ok()?;
    if !scale.is_finite() {
        return None;
    }
    let receipt = match bundle::inspect_bundle(path, quick == "1", scale)? {
        Ok(receipt) => receipt,
        Err(error) => return Some(Err(error)),
    };
    let before = PythonText::json_ascii(receipt["stdout"].as_str()?)?;
    let after = PythonText::json_ascii(receipt["after_cleanup"].as_str()?)?;
    let code = receipt["code"].as_i64()?;
    Some(writeln!(
        io::stdout().lock(),
        "{{\"stdout\": {before}, \"code\": {code}, \"after_cleanup\": {after}}}"
    ))
}

pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
    let Some(root) = CallbackGuard::root(launcher, "git") else {
        crate::exec_python(launcher, args)
    };
    if !PythonEncoding::utf8() {
        crate::exec_python(launcher, args);
    }
    if let Some(text) = help(&args[1..]) {
        return i32::from(io::stdout().lock().write_all(text.as_bytes()).is_err());
    }
    if args
        .get(1)
        .is_some_and(|arg| arg == "--moru-inspect-bundle")
    {
        return match inspect_fixture(&args[2..]) {
            Some(Ok(())) => 0,
            Some(Err(error)) => report_error(error),
            None => crate::exec_python(launcher, args),
        };
    }
    let Some(options) = options(&args[1..]) else {
        crate::exec_python(launcher, args)
    };
    if !options.scale.is_finite() {
        crate::exec_python(launcher, args);
    }
    if !std::env::var_os(options.name).is_some_and(|value| !value.is_empty()) {
        let output = format!(
            "SKIP: {} is not set — live smoke needs network + token.\n",
            options.name
        );
        return i32::from(
            std::io::stdout()
                .lock()
                .write_all(output.as_bytes())
                .is_err(),
        );
    }
    let fallback = match std::env::var("FIGMA_SMOKE_URL") {
        Ok(value) => Some(value),
        Err(std::env::VarError::NotPresent) => None,
        Err(std::env::VarError::NotUnicode(_)) => crate::exec_python(launcher, args),
    };
    let Some(url) = options
        .url
        .or(fallback.as_deref())
        .filter(|s| !s.is_empty())
    else {
        return missing_url();
    };
    let Some(code) = orchestration::run(&root, &options, url) else {
        crate::exec_python(launcher, args)
    };
    code
}

fn missing_url() -> i32 {
    let usage = concat!(
        "usage: live_smoke.py [-h] [--url URL] [--scale SCALE] [--token-env TOKEN_ENV]\n",
        "                     [--quick]\n",
        "live_smoke.py: error: --url or FIGMA_SMOKE_URL is required when a token is available\n",
    );
    let _ = io::stderr().lock().write_all(usage.as_bytes());
    2
}

fn report_error(error: io::Error) -> i32 {
    let _ = writeln!(io::stderr().lock(), "figma-live-smoke: {error}");
    1
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn figma_smoke_parses_python_scale_spelling() {
        let args = [OsString::from("--scale"), OsString::from(" １_２.５ ")];
        assert_eq!(options(&args).map(|options| options.scale), Some(12.5));
        assert!(options(&[OsString::from("--scale=1__2")]).is_none());
    }
}
