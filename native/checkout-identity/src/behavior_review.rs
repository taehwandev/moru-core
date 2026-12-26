//! owner: BehaviorReview offline journal export; allowed imports: std, serde,
//! PythonJson and BehaviorTrace; forbidden imports: providers, child processes,
//! workflow writes and Python fallback; callers/tests: launcher private export,
//! behavior_review_tests and immutable Python CLI oracle; verification: local IO,
//! privacy, byte output, invalid records and relocated empty-PATH checks.
use crate::{
    behavior_trace::BehaviorTrace,
    python_json::{PythonJson, Value},
};
use serde::Serialize;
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
    pub(crate) fn python_spacing(value: &serde_json::Value) -> serde_json::Result<Vec<u8>> {
        let mut output = Vec::new();
        let mut serializer = serde_json::Serializer::with_formatter(&mut output, TraceFormatter);
        value.serialize(&mut serializer)?;
        Ok(output)
    }

    pub(crate) fn run(args: &[OsString]) -> i32 {
        let api = args.len() == 6 && args[5] == "--api-errors";
        let args = if api { &args[..5] } else { args };
        match Self::export(args) {
            Ok(value) => {
                let Ok(mut output) = Self::python_spacing(&value) else {
                    return Self::failed();
                };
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
        let events = Self::verified_events(journal)?;
        let fields = events
            .iter()
            .map(|event| event_fields(event).ok_or("invalid_event"));
        BehaviorTrace::from_events(Some(provider), Some(case_id), fields).map_err(|_| {
            // The reference checks json.dumps byte length before invoking the probe.
            // Accepted traces have bounded ASCII labels. Only rejections need a size check.
            match ascii_request_size(provider, case_id, events) {
                Some(size) if size > MAX_BYTES => Failure::Api("review_trace_too_large"),
                Some(_) => Failure::Api("native_trace_rejected"),
                None => Failure::Invalid,
            }
        })
    }
}

fn event_fields(event: &Value) -> Option<(&str, Option<&str>)> {
    let row = event.as_object()?;
    let kind = row.get("event_type")?.as_str()?;
    let status = match row.get("status") {
        None => None,
        Some(value) => Some(value.as_str()?),
    };
    Some((kind, status))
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

// Count json.dumps' default separators and ensure_ascii escapes in place.
// Check even late fields for non-string values before reporting a size error.
fn ascii_request_size(provider: &str, case_id: &str, events: &[Value]) -> Option<u64> {
    let header = r#"{"schema_version": 1, "provider": "", "case_id": "", "events": []}"#;
    let mut size = header.len() as u64 + ascii_content_size(provider) + ascii_content_size(case_id);
    for (index, event) in events.iter().enumerate() {
        let (kind, status) = event_fields(event)?;
        if index > 0 {
            size += 2; // ", "
        }
        size += ascii_content_size(kind);
        size += match status {
            None => r#"{"event_type": ""}"#.len() as u64,
            Some(status) => {
                r#"{"event_type": "", "status": ""}"#.len() as u64 + ascii_content_size(status)
            }
        };
    }
    Some(size)
}

fn ascii_content_size(text: &str) -> u64 {
    text.chars()
        .map(|ch| match ch {
            '\\' | '"' | '\x08' | '\t' | '\n' | '\x0c' | '\r' => 2,
            ' '..='~' => 1,
            _ => 6 * ch.len_utf16() as u64,
        })
        .sum()
}

// Normalized labels are ASCII. Match json.dumps separators during encoding,
// leaving escaping, key order and punctuation inside strings to serde_json.
struct TraceFormatter;

impl serde_json::ser::Formatter for TraceFormatter {
    fn begin_array_value<W: Write + ?Sized>(
        &mut self,
        writer: &mut W,
        first: bool,
    ) -> io::Result<()> {
        if !first {
            writer.write_all(b", ")?;
        }
        Ok(())
    }

    fn begin_object_key<W: Write + ?Sized>(
        &mut self,
        writer: &mut W,
        first: bool,
    ) -> io::Result<()> {
        self.begin_array_value(writer, first)
    }

    fn begin_object_value<W: Write + ?Sized>(&mut self, writer: &mut W) -> io::Result<()> {
        writer.write_all(b": ")
    }
}

#[cfg(test)]
#[path = "behavior_review_tests.rs"]
mod tests;
