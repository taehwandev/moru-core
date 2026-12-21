//! owner: MemoryJson; allowed imports: shared PythonJson, serde_json, SHA256, std::io::Write;
//! forbidden imports: filesystem/process/store authority; callers/tests: memory readers and projections;
//! verification: original byte decoder, metadata types, digest and projection byte limits.
use crate::python_json::{Number, ParseOutcome, PythonJson, Value as Source};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::io::{self, Write};

// Reserve the transport envelope and count compact UTF-8 without retaining
// a second copy of a memory projection.
pub(crate) const PROJECTION_BYTES: usize = 1024 * 1024 - 64;

struct ProjectionBudget(usize);

impl Write for ProjectionBudget {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        self.0 = self
            .0
            .checked_sub(bytes.len())
            .ok_or(io::ErrorKind::WriteZero)?;
        Ok(bytes.len())
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

pub(crate) struct MemoryJson;
impl MemoryJson {
    // Unpadded base64 is a single ASCII JSON string with canonical trailing bits.
    pub(super) fn base64_bytes(encoded: &str) -> Option<Vec<u8>> {
        let mut bytes = Vec::with_capacity(encoded.len() * 3 / 4);
        let (mut buffer, mut bits) = (0u16, 0);
        for c in encoded.bytes() {
            let digit = match c {
                b'A'..=b'Z' => c - b'A',
                b'a'..=b'z' => c - b'a' + 26,
                b'0'..=b'9' => c - b'0' + 52,
                b'+' => 62,
                b'/' => 63,
                _ => return None,
            };
            buffer = (buffer << 6) | u16::from(digit);
            bits += 6;
            if bits >= 8 {
                bits -= 8;
                bytes.push((buffer >> bits) as u8);
                buffer &= (1 << bits) - 1;
            }
        }
        if bits == 6 || buffer != 0 {
            return None;
        }
        Some(bytes)
    }

    // Only accept a flat UTF-8 array, never a nested probe or profile.
    pub(super) fn utf8_texts(encoded: &str, limit: usize) -> Option<Vec<String>> {
        let texts: Vec<String> = serde_json::from_slice(&Self::base64_bytes(encoded)?).ok()?;
        texts
            .iter()
            .all(|s| s.chars().count() <= limit)
            .then_some(texts)
    }

    // Only ASCII spaces are factored out. An empty part retains a leading,
    // trailing or repeated separator. Check expansion before joining or scoring.
    pub(super) fn text_fragments(value: &Value, limit: usize) -> Option<Vec<Vec<&str>>> {
        if value.as_object()?.len() != 2 {
            return None;
        }
        let parts = value
            .get("parts")?
            .as_array()?
            .iter()
            .map(|part| {
                let text = part.as_str()?;
                let size = text.chars().count();
                (size <= limit && !text.contains(' ')).then_some((text, size))
            })
            .collect::<Option<Vec<_>>>()?;
        value
            .get("entries")?
            .as_array()?
            .iter()
            .map(|entry| {
                let indices = entry.as_array()?;
                let mut remaining = limit.checked_sub(indices.len().checked_sub(1)?)?;
                indices
                    .iter()
                    .map(|index| {
                        let &(text, size) = parts.get(usize::try_from(index.as_u64()?).ok()?)?;
                        remaining = remaining.checked_sub(size)?;
                        Some(text)
                    })
                    .collect()
            })
            .collect()
    }

    pub(crate) fn projection_fits(packet: &Value) -> bool {
        serde_json::to_writer(ProjectionBudget(PROJECTION_BYTES), packet).is_ok()
    }

    pub(crate) fn decode(bytes: &[u8]) -> Option<Option<Value>> {
        let text = match std::str::from_utf8(bytes) {
            Ok(text) => text,
            Err(_) => return Some(None),
        };
        match PythonJson::parse_outcome(text) {
            ParseOutcome::Invalid => Some(None),
            ParseOutcome::Unsupported => None,
            ParseOutcome::Value(value) => Self::convert(value).map(Some),
        }
    }
    fn convert(value: Source) -> Option<Value> {
        Some(match value {
            Source::Null => Value::Null,
            Source::Bool(v) => Value::Bool(v),
            Source::String(v) => Value::String(v),
            Source::Number(Number::Integer(v)) => {
                if let Ok(number) = v.parse::<i64>() {
                    Value::from(number)
                } else {
                    Value::from(v.parse::<u64>().ok()?)
                }
            }
            Source::Number(Number::Float(v)) => Value::Number(serde_json::Number::from_f64(v)?),
            Source::Array(v) => {
                Value::Array(v.into_iter().map(Self::convert).collect::<Option<_>>()?)
            }
            Source::Object(v) => {
                let mut result = serde_json::Map::new();
                for (key, value) in v.iter() {
                    result.insert(key.clone(), Self::convert(value.clone())?);
                }
                Value::Object(result)
            }
        })
    }
    pub(crate) fn digest(record: &Value) -> Option<String> {
        let mut fields = serde_json::Map::new();
        for key in ["body", "source", "scope", "review_on"] {
            fields.insert(key.into(), record.get(key)?.clone());
        }
        for key in ["source_files", "analysis", "applies_when", "not_when"] {
            if let Some(value) = record.get(key) {
                fields.insert(key.into(), value.clone());
            }
        }
        let text = Self::canonical(&Value::Object(fields))?;
        Some(format!("{:x}", Sha256::digest(text.as_bytes())))
    }
    pub(crate) fn command_output(value: &Value) -> Option<String> {
        Self::render(value, true)
    }

    fn canonical(value: &Value) -> Option<String> {
        Self::render(value, false)
    }

    fn render(value: &Value, command_output: bool) -> Option<String> {
        match value {
            Value::String(text) => serde_json::to_string(text).ok(),
            Value::Array(values) => Some(format!(
                "[{}]",
                values
                    .iter()
                    .map(|value| Self::render(value, command_output))
                    .collect::<Option<Vec<_>>>()?
                    .join(", ")
            )),
            Value::Object(values) => {
                let mut keys: Vec<_> = values.keys().collect();
                keys.sort();
                Some(format!(
                    "{{{}}}",
                    keys.into_iter()
                        .map(|key| Some(format!(
                            "{}: {}",
                            serde_json::to_string(key).ok()?,
                            Self::render(&values[key], command_output)?
                        )))
                        .collect::<Option<Vec<_>>>()?
                        .join(", ")
                ))
            }
            Value::Null | Value::Bool(_) if command_output => Some(value.to_string()),
            Value::Number(number) if command_output && !number.is_f64() => Some(number.to_string()),
            _ => None, // Digest fields use strings and containers; command output also declines floats.
        }
    }
}
