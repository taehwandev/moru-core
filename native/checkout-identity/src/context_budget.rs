//! owner: Context byte measurement; allowed imports: launcher guard, Python input and encoding, std;
//! forbidden imports: context storage, worker dispatch, network;
//! callers/tests: launcher_main and test_agent_context_budget; verification: byte and CLI parity.
use crate::{
    pretool_guard::CallbackGuard,
    python_encoding::PythonEncoding,
    python_input_file::{FileRead, PythonInputFile},
    python_text::PythonText,
};
use std::{
    env,
    ffi::{OsStr, OsString},
    io::{self, Write},
};

pub(crate) fn run(launcher: &OsStr, args: &[OsString]) -> Option<i32> {
    if env::var_os("MORU_LAUNCHER_BACKEND").is_some_and(|mode| mode != "auto" && mode != "rust")
        || !PythonEncoding::utf8()
    {
        return None;
    }
    let path = match args {
        [path] if PythonText::ordinary_option_value(path.to_str()?) => path,
        [separator, path] if separator == "--" => path,
        _ => return None,
    };
    CallbackGuard::root(launcher, "context-budget")?;
    let FileRead::Bytes(bytes) = PythonInputFile::read(path, 1024 * 1024, false)? else {
        return None;
    };
    let output = measurement(&bytes)?;
    let mut stdout = io::stdout().lock();
    Some(i32::from(
        writeln!(stdout, "{output}")
            .and_then(|()| stdout.flush())
            .is_err(),
    ))
}

fn measurement(bytes: &[u8]) -> Option<String> {
    std::str::from_utf8(bytes).ok()?;
    // Path.read_text uses universal newlines. A lone CR keeps its byte width.
    let size = bytes.len() - bytes.windows(2).filter(|pair| *pair == b"\r\n").count();
    Some(format!(
        r#"{{"originalBytes": {size}, "injectedBytes": {size}}}"#
    ))
}

#[cfg(test)]
mod tests {
    use super::measurement;

    #[test]
    fn matches_python_utf8_and_universal_newlines() {
        for (text, size) in [("", 0), ("\u{feff}한🙂", 10), ("\r\r\n\r\n\n\r", 5)] {
            assert_eq!(
                measurement(text.as_bytes()).unwrap(),
                format!(r#"{{"originalBytes": {size}, "injectedBytes": {size}}}"#)
            );
        }
        assert!(measurement(b"\xff").is_none());
    }
}
