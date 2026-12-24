//! owner: bounded source reads and path facts for structural review.
//! allowed imports: read-only filesystem access, UTF-8, supplied path rules, review_structure_path_policy and JSON.
//! forbidden imports: writes, Git execution and review outcomes.
//! callers/tests: structural review through the private completion protocol.
//! verification: compare with Python UTF-8 universal newlines and splitlines.
use crate::python_text::PythonText;
use serde_json::{json, Value};
use std::{
    fs::{self, File},
    io::Read,
    path::{Component, Path},
};

pub(super) struct StructureSourceRead;

const FILE_BYTES: u64 = 128 * 1024;
const BATCH_BYTES: u64 = 2 * FILE_BYTES;
const REPLY_BYTES: usize = 1024 * 1024;

struct TestPathRules<'a> {
    parts: Vec<&'a str>,
    prefixes: Vec<&'a str>,
    suffixes: Vec<&'a str>,
    case_suffixes: Vec<&'a str>,
}

impl TestPathRules<'_> {
    fn matches(&self, path: &Path, stem: &str) -> Option<bool> {
        if !stem.is_ascii() || !path.to_str()?.is_ascii() {
            return None;
        }
        let lower_stem = stem.to_ascii_lowercase();
        Some(
            path.components().any(|part| {
                part.as_os_str().to_str().is_some_and(|name| {
                    self.parts
                        .iter()
                        .any(|probe| name.eq_ignore_ascii_case(probe))
                })
            }) || self
                .prefixes
                .iter()
                .any(|prefix| lower_stem.starts_with(*prefix))
                || self
                    .suffixes
                    .iter()
                    .any(|suffix| lower_stem.ends_with(*suffix))
                || self
                    .case_suffixes
                    .iter()
                    .any(|suffix| stem.ends_with(*suffix)),
        )
    }
}

impl StructureSourceRead {
    pub(super) fn batch(payload: &Value) -> Option<Value> {
        let source = Path::new(payload.get("source")?.as_str()?);
        if !source.is_absolute() || source.canonicalize().ok()? != source || !source.is_dir() {
            return None;
        }
        let paths = payload.get("paths")?.as_array()?;
        if paths.len() > 256 {
            return None;
        }
        let policy = payload.get("test_policy")?;
        let read_rule = |key| -> Option<Vec<&str>> {
            policy
                .get(key)?
                .as_array()?
                .iter()
                .map(Value::as_str)
                .collect()
        };
        let test_rules = TestPathRules {
            parts: read_rule("parts")?,
            prefixes: read_rule("prefixes")?,
            suffixes: read_rule("suffixes")?,
            case_suffixes: read_rule("case_suffixes")?,
        };
        let mut rows = Vec::with_capacity(paths.len());
        let mut targets = Vec::with_capacity(paths.len());
        for (index, entry) in paths.iter().enumerate() {
            let name = entry.get(0)?.as_str()?;
            let stem = entry.get(1)?.as_str()?;
            let relative = Path::new(name);
            if name.is_empty()
                || name.contains('\0')
                || !relative
                    .components()
                    .all(|part| matches!(part, Component::Normal(_)))
            {
                rows.push(json!([null, null]));
                continue;
            }
            rows.push(json!([null, test_rules.matches(relative, stem)]));
            targets.push((index, relative));
        }
        let mut result = json!({});
        result["rows"] = Value::Array(rows);
        if let Some(patterns) = payload.get("creative_paths") {
            let names: Vec<_> = paths.iter().map(|entry| &entry[0]).collect();
            result["names"] = json!(names);
            if !patterns.as_array()?.is_empty() {
                let check = json!({"creative_paths": patterns, "creative_check_paths": names});
                if let Some(flags) = super::review_structure_path_policy::classify_paths(&check) {
                    result["creative"] = flags["creative"].clone();
                }
            }
        }
        // Reserve names, flags, null placeholders and the exact completion
        // envelope (including its trailing LF) before adding source text.
        let envelope = br#"{"schema_version":1,"result":}"#.len() + 1;
        let base = envelope + serde_json::to_vec(&result).ok()?.len();
        if base > REPLY_BYTES {
            return None;
        }
        let rows = result["rows"].as_array_mut()?;
        let mut remaining = BATCH_BYTES;
        for (index, relative) in targets {
            let limit = remaining.min(FILE_BYTES);
            let mut left = limit;
            let lines = Self::read(source, relative, &mut left);
            remaining -= limit - left;
            if let Some(lines) = lines {
                rows[index][0] = lines;
            }
        }
        // A raw byte adds at most six bytes beyond "null": JSON control
        // escapes cost six, and each split line separator adds at most three.
        // Only count individual encodings when the worst case could overflow.
        if base + 6 * (BATCH_BYTES - remaining) as usize > REPLY_BYTES {
            Self::fit_rows(rows, base)?;
        }
        Some(result)
    }

    fn fit_rows(rows: &mut [Value], mut used: usize) -> Option<()> {
        for row in rows {
            let lines = &mut row[0];
            if lines.is_null() {
                continue;
            }
            let size = serde_json::to_vec(&*lines).ok()?.len();
            let next = used - b"null".len() + size;
            if next > REPLY_BYTES {
                // Keep the independently checked path flags. Only this
                // source needs the Python reader, and later rows may fit.
                *lines = Value::Null;
            } else {
                used = next;
            }
        }
        Some(())
    }

    pub(super) fn read(source: &Path, relative: &Path, remaining: &mut u64) -> Option<Value> {
        let path = source.join(relative);
        let metadata = fs::metadata(&path).ok()?;
        if !metadata.is_file() || metadata.len() > *remaining {
            return None;
        }
        let mut bytes = Vec::new();
        let result = File::open(path)
            .ok()?
            .take(*remaining + 1)
            .read_to_end(&mut bytes);
        let size = bytes.len() as u64;
        let budget = *remaining;
        *remaining = remaining.saturating_sub(size);
        if result.is_err() || size > budget {
            return None;
        }
        Some(match std::str::from_utf8(&bytes) {
            Ok(text) => json!(PythonText::splitlines(text)),
            Err(_) => Value::Bool(false),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn escaped_rows_fit_exactly_or_defer_individually_with_flags_intact() {
        let lines = json!(["한😀", "\0\"\\\t", ""]);
        let delta = serde_json::to_vec(&lines).unwrap().len() - b"null".len();
        let mut rows = vec![json!([lines, true]), json!([false, null])];
        let expected = rows.clone();
        StructureSourceRead::fit_rows(&mut rows, REPLY_BYTES - delta - 1).unwrap();
        assert_eq!(rows, expected);
        StructureSourceRead::fit_rows(&mut rows, REPLY_BYTES - delta).unwrap();
        assert_eq!(rows, [json!([lines, true]), json!([null, null])]);
        let mut rows = expected;
        StructureSourceRead::fit_rows(&mut rows, REPLY_BYTES - delta + 1).unwrap();
        assert_eq!(rows, [json!([null, true]), json!([false, null])]);
    }
}
