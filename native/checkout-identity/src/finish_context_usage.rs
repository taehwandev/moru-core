//! Owner: finish context usage reader; allowed imports: std and serde_json.
//! Forbidden imports: providers, transcript output, runtime writes.
//! Callers/tests: agent_finish_context.py and test_agent_finish_context.py.
//! Verification: synthetic local transcripts and rustfmt.

use serde_json::Value;
use std::{
    fs::File,
    io::{self, BufRead, BufReader, Read, Seek, SeekFrom},
    path::Path,
};

const MAX_TAIL_BYTES: u64 = 1024 * 1024;

pub(crate) fn read(path: &Path) -> io::Result<Option<u128>> {
    let mut stream = BufReader::new(File::open(path)?);
    let size = stream.seek(SeekFrom::End(0))?;
    let offset = size.saturating_sub(MAX_TAIL_BYTES);
    stream.seek(SeekFrom::Start(offset))?;
    let mut tail = Vec::new();
    if offset != 0 {
        stream
            .by_ref()
            .take(MAX_TAIL_BYTES)
            .read_until(b'\n', &mut tail)?;
        tail.clear();
    }
    stream.take(MAX_TAIL_BYTES).read_to_end(&mut tail)?;
    latest(&tail)
}

fn latest(tail: &[u8]) -> io::Result<Option<u128>> {
    for line in tail.rsplit(|&byte| byte == b'\n' || byte == b'\r') {
        let entry = match serde_json::from_slice::<Value>(line) {
            Ok(value) => value,
            Err(error) => {
                let reason = error.to_string();
                if [
                    "recursion limit",
                    "surrogate",
                    "unicode",
                    "number out of range",
                ]
                .iter()
                .any(|part| reason.contains(part))
                    || line.windows(3).any(|part| part == b"NaN")
                    || line.windows(8).any(|part| part == b"Infinity")
                {
                    return Err(io::ErrorKind::InvalidData.into());
                }
                continue;
            }
        };
        if truthy(&entry["isSidechain"]) {
            continue;
        }
        match entry["type"].as_str() {
            Some("system") if entry["subtype"] == "compact_boundary" => return Ok(None),
            Some("assistant") => return usage(&entry["message"]["usage"]),
            _ => {}
        }
    }
    Ok(None)
}

fn usage(value: &Value) -> io::Result<Option<u128>> {
    let fields = [
        &value["input_tokens"],
        value
            .get("cache_creation_input_tokens")
            .unwrap_or(&Value::Null),
        value.get("cache_read_input_tokens").unwrap_or(&Value::Null),
    ];
    if fields
        .into_iter()
        .any(|field| field.is_f64() && field.as_f64().is_some_and(|n| n >= u64::MAX as f64))
    {
        return Err(io::ErrorKind::InvalidData.into());
    }
    let Some(input) = value["input_tokens"].as_u64() else {
        return Ok(None);
    };
    let mut sum = u128::from(input);
    for key in ["cache_creation_input_tokens", "cache_read_input_tokens"] {
        if let Some(count) = value.get(key) {
            let Some(count) = count.as_u64() else {
                return Ok(None);
            };
            sum += u128::from(count);
        }
    }
    Ok(Some(sum))
}

fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(value) => *value,
        Value::Number(number) => number.as_f64().is_some_and(|value| value != 0.0),
        Value::String(value) => !value.is_empty(),
        Value::Array(value) => !value.is_empty(),
        Value::Object(value) => !value.is_empty(),
    }
}
