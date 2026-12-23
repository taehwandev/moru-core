//! owner: BehaviorReview offline journal export; allowed imports: std, serde,
//! PythonJson and BehaviorTrace; forbidden imports: providers, child processes,
//! workflow writes and Python fallback; callers/tests: launcher private export,
//! behavior_review_tests and immutable Python CLI oracle; verification: local IO,
//! privacy, byte output, invalid records and relocated empty-PATH checks.
use crate::{
    behavior_trace::BehaviorTrace,
    python_json::{PythonJson, Value},
};
use serde_json::json;
use std::{
    borrow::Cow,
    ffi::OsString,
    fs::File,
    io::{self, Read, Write},
};

const MAX_BYTES: u64 = 4 * 1024 * 1024;
const FAILURE: &str =
    "Observed trace export failed; inspect the local record and native candidate.\n";

pub(crate) struct BehaviorReview;
enum Failure {
    Api(&'static str),
    Invalid,
    Unsupported,
}

impl BehaviorReview {
    pub(crate) fn run(args: &[OsString]) -> i32 {
        let api = args.len() == 6 && args[5] == "--api-errors";
        let args = if api { &args[..5] } else { args };
        match Self::export(args) {
            Ok(value) => {
                let mut output = python_spacing(&value);
                output.push(b'\n');
                if io::stdout().lock().write_all(&output).is_ok() {
                    0
                } else {
                    Self::failed()
                }
            }
            Err(Failure::Unsupported) => 78,
            Err(Failure::Api(code)) if api => {
                if io::stdout().lock().write_all(code.as_bytes()).is_ok() {
                    65
                } else {
                    Self::failed()
                }
            }
            Err(_) => Self::failed(),
        }
    }

    fn failed() -> i32 {
        let _ = io::stderr().lock().write_all(FAILURE.as_bytes());
        1
    }

    fn export(args: &[OsString]) -> Result<serde_json::Value, Failure> {
        if args.len() != 5 {
            return Err(Failure::Invalid);
        }
        let digit_limit = args[4]
            .to_str()
            .and_then(|text| text.parse::<usize>().ok())
            .filter(|limit| *limit == 0 || (640..=i32::MAX as usize).contains(limit))
            .ok_or(Failure::Unsupported)?;
        let mut raw = Vec::new();
        File::open(&args[1])
            .map_err(|_| Failure::Invalid)?
            .take(MAX_BYTES + 1)
            .read_to_end(&mut raw)
            .map_err(|_| Failure::Invalid)?;
        if raw.len() as u64 > MAX_BYTES {
            return Err(Failure::Api("review_record_too_large"));
        }
        let text = json_bytes(&raw).ok_or(Failure::Unsupported)?;
        let journal = match PythonJson::parse_with_diagnostic(&text, Some(digit_limit), None) {
            Ok(Some(value)) => value,
            Ok(None) => return Err(Failure::Unsupported),
            // The CLI emits one fixed diagnostic for malformed JSON, including
            // integers rejected by the caller's own digit limit.
            Err(_) => return Err(Failure::Invalid),
        };
        let provider = args[2].to_str().ok_or(Failure::Invalid)?;
        let case_id = args[3].to_str().ok_or(Failure::Invalid)?;
        Self::normalize(&journal, provider, case_id)
    }

    fn verified_events(journal: &Value) -> Result<&[Value], Failure> {
        const INCOMPLETE: Failure = Failure::Api("review_evidence_incomplete");
        const MISMATCH: Failure = Failure::Api("review_receipt_mismatch");
        let object = journal.as_object().ok_or(INCOMPLETE)?;
        if object.get("phase").and_then(Value::as_str) != Some("finished")
            || !object.get("runtime_path").is_some_and(PythonJson::truthy)
            || !object.get("runtime_digest").is_some_and(PythonJson::truthy)
        {
            return Err(INCOMPLETE);
        }
        let events = object
            .get("events")
            .and_then(Value::as_array)
            .ok_or(INCOMPLETE)?;
        let last = events.last().and_then(Value::as_object).ok_or(MISMATCH)?;
        if last.get("event_type").and_then(Value::as_str) != Some("review.finished") {
            return Err(MISMATCH);
        }
        // Leave Python's non-string equality and error precedence to the caller.
        let status = last.get("status").and_then(Value::as_str);
        let recorded = object.get("status").and_then(Value::as_str);
        if status.is_none() || recorded.is_none() {
            return Err(Failure::Invalid);
        }
        if status != recorded {
            return Err(MISMATCH);
        }
        for event in events {
            if !event.as_object().is_some_and(|row| {
                row.iter()
                    .all(|(key, _)| key == "event_type" || key == "status")
            }) {
                return Err(Failure::Api("review_event_schema_invalid"));
            }
        }
        Ok(events)
    }

    fn normalize(
        journal: &Value,
        provider: &str,
        case_id: &str,
    ) -> Result<serde_json::Value, Failure> {
        let mut output = Vec::new();
        for event in Self::verified_events(journal)? {
            let event = event.as_object().ok_or(Failure::Invalid)?;
            let kind = event
                .get("event_type")
                .and_then(Value::as_str)
                .ok_or(Failure::Invalid)?;
            let mut row = json!({"event_type": kind});
            if let Some(status) = event.get("status") {
                row["status"] = json!(status.as_str().ok_or(Failure::Invalid)?);
            }
            output.push(row);
        }
        let input = json!({"schema_version": 1, "provider": provider,
            "case_id": case_id, "events": output});
        BehaviorTrace::normalize(&input).map_err(|_| {
            // The reference checks json.dumps byte length before invoking the probe.
            // Accepted traces have bounded ASCII labels. Only rejections need a size check.
            match ascii_request_size(&input) {
                Some(size) if size > MAX_BYTES => Failure::Api("review_trace_too_large"),
                Some(_) => Failure::Api("native_trace_rejected"),
                None => Failure::Invalid,
            }
        })
    }
}

// Match json.loads(bytes) encoding detection. Ill-formed code units keep the
// reference path, including surrogatepass for ignored journal metadata.
fn json_bytes(raw: &[u8]) -> Option<Cow<'_, str>> {
    let (bytes, width, little) = match raw {
        [0xff, 0xfe, 0, 0, tail @ ..] => (tail, 4, true),
        [0, 0, 0xfe, 0xff, tail @ ..] => (tail, 4, false),
        [0xff, 0xfe, tail @ ..] => (tail, 2, true),
        [0xfe, 0xff, tail @ ..] => (tail, 2, false),
        [0xef, 0xbb, 0xbf, tail @ ..] => (tail, 1, false),
        [0, 0, _, _, ..] => (raw, 4, false),
        [0, _, _, _, ..] | [0, _] => (raw, 2, false),
        [_, 0, 0, 0, ..] => (raw, 4, true),
        [_, 0, _, _, ..] | [_, 0] => (raw, 2, true),
        _ => (raw, 1, false),
    };
    if bytes.len() % width != 0 {
        return None;
    }
    match width {
        1 => std::str::from_utf8(bytes).ok().map(Cow::Borrowed),
        2 => char::decode_utf16(bytes.chunks_exact(2).map(|chunk| {
            let pair = [chunk[0], chunk[1]];
            if little {
                u16::from_le_bytes(pair)
            } else {
                u16::from_be_bytes(pair)
            }
        }))
        .collect::<Result<String, _>>()
        .ok()
        .map(Cow::Owned),
        _ => bytes
            .chunks_exact(4)
            .map(|chunk| {
                let word = [chunk[0], chunk[1], chunk[2], chunk[3]];
                char::from_u32(if little {
                    u32::from_le_bytes(word)
                } else {
                    u32::from_be_bytes(word)
                })
            })
            .collect::<Option<String>>()
            .map(Cow::Owned),
    }
}

// JSON punctuation, quotes and control escapes already match json.dumps. With
// ensure_ascii=True, DEL and each non-ASCII UTF-16 unit occupy six ASCII bytes.
fn ascii_request_size(input: &serde_json::Value) -> Option<u64> {
    let spaced = String::from_utf8(python_spacing(input)).ok()?;
    Some(
        spaced
            .encode_utf16()
            .map(|unit| if unit < 127 { 1 } else { 6 })
            .sum(),
    )
}

// Preserve key order and use the public Python CLI's json.dumps separators.
fn python_spacing(value: &serde_json::Value) -> Vec<u8> {
    let mut output = Vec::new();
    let (mut quoted, mut escaped) = (false, false);
    for byte in value.to_string().bytes() {
        output.push(byte);
        if escaped {
            escaped = false;
        } else if quoted && byte == b'\\' {
            escaped = true;
        } else if byte == b'"' {
            quoted = !quoted;
        } else if !quoted && matches!(byte, b',' | b':') {
            output.push(b' ');
        }
    }
    output
}

#[cfg(test)]
#[path = "behavior_review_tests.rs"]
mod tests;
