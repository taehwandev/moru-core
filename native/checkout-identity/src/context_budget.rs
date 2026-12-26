//! owner: Context byte measurement; allowed imports: budget summary, launcher guard, Python input and encoding, std;
//! forbidden imports: context storage, worker dispatch, network;
//! callers/tests: launcher_main and test_agent_context_budget; verification: byte and CLI parity.
use crate::{
    completion_process::context_budget_summary::ContextBudgetSummary, pretool_guard::CallbackGuard,
    python_encoding::PythonEncoding, python_input_file::PythonInputFile, python_text::PythonText,
};
use std::{
    env,
    ffi::{OsStr, OsString},
    io::{self, Read, Write},
};

const LIMIT: u64 = 8 * 1024 * 1024;
const CHUNK: usize = 16 * 1024;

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
    let output = measurement(PythonInputFile::bounded_reader(path, LIMIT)?)?;
    let mut stdout = io::stdout().lock();
    Some(i32::from(
        writeln!(stdout, "{output}")
            .and_then(|()| stdout.flush())
            .is_err(),
    ))
}

fn measurement(mut reader: impl Read) -> Option<String> {
    // A partial UTF-8 scalar needs at most three bytes from the previous chunk.
    let mut buffer = [0; CHUNK + 3];
    let mut pending = 0;
    let mut previous_cr = false;
    let mut raw = 0u64;
    let mut pairs = 0u64;
    loop {
        let count = match reader.read(&mut buffer[pending..pending + CHUNK]) {
            Ok(0) if pending == 0 => break,
            Ok(0) => return None,
            Ok(count) => count,
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(_) => return None,
        };
        raw += count as u64;
        if raw > LIMIT {
            return None;
        }
        let end = pending + count;
        let valid = match std::str::from_utf8(&buffer[..end]) {
            Ok(_) => end,
            Err(error) if error.error_len().is_none() => error.valid_up_to(),
            Err(_) => return None,
        };
        // Path.read_text replaces CRLF with LF. A lone CR keeps its byte width.
        for &byte in &buffer[pending..end] {
            if previous_cr && byte == b'\n' {
                pairs += 1;
            }
            previous_cr = byte == b'\r';
        }
        buffer.copy_within(valid..end, 0);
        pending = end - valid;
    }
    Some(ContextBudgetSummary::render(raw - pairs))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matches_python_utf8_and_universal_newlines() {
        for (text, size) in [("", 0), ("\u{feff}한🙂", 10), ("\r\r\n\r\n\n\r", 5)] {
            assert_eq!(
                measurement(text.as_bytes()).unwrap(),
                format!(r#"{{"originalBytes": {size}, "injectedBytes": {size}}}"#)
            );
        }
        assert!(measurement(&b"\xff"[..]).is_none());
    }

    #[test]
    fn every_utf8_and_crlf_split_counts_only_new_bytes() {
        let text = "é\r\n한\r🙂\n\r\r\n";
        for cut in 0..=text.len() {
            let (left, right) = text.as_bytes().split_at(cut);
            assert_eq!(
                measurement(left.chain(right)).unwrap(),
                r#"{"originalBytes": 14, "injectedBytes": 14}"#,
                "split at {cut}"
            );
        }
        let bytes = "🙂".as_bytes();
        let fragmented = (&bytes[..1])
            .chain(&bytes[1..2])
            .chain(&bytes[2..3])
            .chain(&bytes[3..]);
        assert_eq!(measurement(fragmented), measurement(bytes));
    }

    #[test]
    fn incomplete_or_invalid_utf8_and_growth_defer_before_output() {
        for bytes in [
            &b"\xf0\x9f\x99"[..],
            b"\xed\xa0\x80",
            b"\xc2\n",
            b"\xf4\x90\x80\x80",
        ] {
            for cut in 0..=bytes.len() {
                let (left, right) = bytes.split_at(cut);
                assert!(measurement(left.chain(right)).is_none());
            }
        }
        assert!(measurement(io::repeat(b'\r').take(LIMIT + 1)).is_none());
    }
}
