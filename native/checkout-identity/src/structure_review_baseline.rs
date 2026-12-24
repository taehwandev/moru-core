//! owner: bounded Git blob reads for structural review baselines.
//! allowed imports: read-only process capture, Python text boundaries and JSON.
//! forbidden imports: worktree writes, arbitrary revision expressions and review decisions.
//! callers/tests: structural review and real Git baseline parity fixtures.
//! verification: framing, revision selection, rename paths and per-blob fallback.
use crate::{read_process::status::capture_status, text::Text};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    path::{Component, Path},
    process::Command,
    time::Duration,
};

pub(super) struct StructureReviewBaseline;

const FRAME_BYTES: usize = 128 * 1024;
const BATCH_BYTES: usize = 2 * FRAME_BYTES;

impl StructureReviewBaseline {
    pub(super) fn batch(payload: &Value) -> Option<Value> {
        let root = Path::new(payload.get("project")?.as_str()?);
        let revision = payload.get("revision")?.as_str()?;
        let paths = payload.get("paths")?.as_array()?;
        if !root.is_absolute()
            || root.canonicalize().ok()? != root
            || (revision != "HEAD" && !Self::object_id(revision))
            || paths.len() > 256
        {
            return None;
        }
        let queries = paths
            .iter()
            .map(|value| {
                let path = value.as_str()?;
                let relative = Path::new(path);
                (!path.is_empty()
                    && !path.starts_with("./")
                    && !path.contains(['\n', '\r', '\0'])
                    && relative
                        .components()
                        .all(|part| matches!(part, Component::Normal(_))))
                .then(|| format!("{revision}:{path}"))
            })
            .collect::<Vec<_>>();
        let mut input = Vec::new();
        let mut unique = Vec::new();
        let mut index = BTreeMap::new();
        let mut rows = Vec::with_capacity(queries.len());
        for query in &queries {
            let Some(query) = query else {
                rows.push(None);
                continue;
            };
            let position = index.entry(query.as_str()).or_insert_with(|| {
                input.extend_from_slice(query.as_bytes());
                input.push(b'\n');
                let position = unique.len();
                unique.push(query.as_str());
                position
            });
            rows.push(Some(*position));
        }
        if input.is_empty() {
            return Some(json!({"rows": vec![Value::Null; paths.len()]}));
        }
        let limit = if unique.len() > 1 {
            BATCH_BYTES
        } else {
            FRAME_BYTES
        };
        let (bytes, stderr, status) = capture_status(
            Command::new("git")
                .args(["cat-file", "--batch"])
                .current_dir(root)
                .env("GIT_OPTIONAL_LOCKS", "0")
                .env("GIT_TERMINAL_PROMPT", "0")
                .env("GIT_NO_LAZY_FETCH", "1")
                .env("GIT_ALLOW_PROTOCOL", ""),
            Duration::from_secs(2),
            Some(limit as u64),
            Some(input),
        )
        .ok()??;
        if !status.success() || !stderr.is_empty() {
            return None;
        }
        Self::decode(&unique, &bytes, rows)
    }

    fn object_id(text: &str) -> bool {
        matches!(text.len(), 40 | 64) && text.bytes().all(|byte| byte.is_ascii_hexdigit())
    }

    fn decode(queries: &[&str], mut bytes: &[u8], order: Vec<Option<usize>>) -> Option<Value> {
        let mut values = Vec::with_capacity(queries.len());
        for &query in queries {
            let start = bytes.len();
            let line_end = bytes.iter().position(|&byte| byte == b'\n')?;
            let header = std::str::from_utf8(&bytes[..line_end]).ok()?;
            bytes = &bytes[line_end + 1..];
            if header.strip_suffix(" missing") == Some(query) {
                values.push(if line_end < FRAME_BYTES {
                    Value::Bool(false)
                } else {
                    Value::Null
                });
                continue;
            }
            let (oid, info) = header.split_once(' ')?;
            let (kind, length) = info.split_once(' ')?;
            if !matches!(kind, "blob" | "tree" | "tag" | "commit")
                || !length.bytes().all(|b| b.is_ascii_digit())
            {
                return None;
            }
            let length: usize = length.parse().ok()?;
            if !Self::object_id(oid) || bytes.get(length) != Some(&b'\n') {
                return None;
            }
            let body = &bytes[..length];
            bytes = &bytes[length + 1..];
            // Count the header and final newline as in an individual capture.
            // A complete but unsupported frame does not invalidate its siblings.
            let value =
                if kind == "blob" && start - bytes.len() <= FRAME_BYTES && !body.contains(&0x1b) {
                    std::str::from_utf8(body)
                        .ok()
                        .map(|s| Value::String(Text::universal_newlines(s)))
                } else {
                    None
                };
            values.push(value.unwrap_or(Value::Null));
        }
        if !bytes.is_empty() {
            return None;
        }
        // Both escaping and repeated paths can expand the reply past 1 MiB.
        // Reserve separators, null placeholders and the protocol envelope.
        let mut remaining = 1024 * 1024 - 64 - order.len() * 5;
        let direct = order.iter().flatten().count() == queries.len();
        // Ordinary distinct batches fit even with six-byte control escapes.
        let mut sizes = values
            .iter()
            .map(|value| value.as_str().map_or(5, |s| s.len() * 6 + 2))
            .collect::<Vec<_>>();
        if !direct || sizes.iter().sum::<usize>() > remaining {
            for (size, value) in sizes.iter_mut().zip(&values) {
                *size = serde_json::to_vec(value).ok()?.len();
            }
        }
        let mut rows = Vec::with_capacity(order.len());
        for index in order {
            let Some(index) = index else {
                rows.push(Value::Null);
                continue;
            };
            if let Some(left) = remaining.checked_sub(*sizes.get(index)?) {
                remaining = left;
                rows.push(if direct {
                    values[index].take()
                } else {
                    values[index].clone()
                });
            } else {
                rows.push(Value::Null);
            }
        }
        let mut result = json!({});
        result["rows"] = Value::Array(rows);
        Some(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn blob(body: &[u8]) -> Vec<u8> {
        let mut bytes = format!("{} blob {}\n", "a".repeat(40), body.len()).into_bytes();
        bytes.extend_from_slice(body);
        bytes.push(b'\n');
        bytes
    }

    #[test]
    fn distinct_sources_share_the_capture_but_keep_individual_frame_limits() {
        let body = vec![b'x'; 48 * 1024];
        let bytes = blob(&body).repeat(3);
        assert!(bytes.len() > FRAME_BYTES && bytes.len() < BATCH_BYTES);
        let result = StructureReviewBaseline::decode(
            &["a", "b", "c"],
            &bytes,
            vec![Some(0), Some(1), Some(2)],
        )
        .unwrap();
        for row in result["rows"].as_array().unwrap() {
            assert_eq!(row.as_str().unwrap().as_bytes(), body.as_slice());
        }
        // 40 hex digits, " blob ", six digits, two newlines.
        let exact = blob(&vec![b'x'; FRAME_BYTES - 54]);
        assert_eq!(exact.len(), FRAME_BYTES);
        let extra = blob(&vec![b'x'; FRAME_BYTES - 53]);
        for (frame, supported) in [(exact, true), (extra, false)] {
            let raw = [
                frame,
                blob(b"\xff"),
                blob(b"\x1b"),
                blob(b"ok\r\n"),
                b"e missing\n".to_vec(),
            ]
            .concat();
            let result = StructureReviewBaseline::decode(
                &["a", "b", "c", "d", "e"],
                &raw,
                (0..5).map(Some).collect(),
            )
            .unwrap();
            let rows = result["rows"].as_array().unwrap();
            assert_eq!(rows[0].is_string(), supported);
            assert_eq!(
                &rows[1..],
                &[Value::Null, Value::Null, json!("ok\n"), json!(false)]
            );
            assert!(StructureReviewBaseline::decode(
                &["a", "b", "c", "d", "e"],
                &raw[..raw.len() - 1],
                vec![]
            )
            .is_none());
        }
    }

    #[test]
    fn escaped_reply_budget_preserves_small_later_rows_and_exact_framing() {
        let large = blob(&vec![0; 100_000]);
        let raw = [large.clone(), large, blob(b"end")].concat();
        for count in [3, 4] {
            let mut order = vec![Some(0), Some(1), Some(2)];
            if count == 4 {
                order.push(Some(0));
            }
            let result = StructureReviewBaseline::decode(&["a", "b", "c"], &raw, order).unwrap();
            assert!(result["rows"][0].is_string());
            assert!(result["rows"][1].is_null());
            assert_eq!(result["rows"][2], "end");
            if count == 4 {
                assert!(result["rows"][3].is_null());
            }
            assert!(serde_json::to_vec(&result).unwrap().len() < 1024 * 1024 - 64);
        }
        let valid = blob(b"ok");
        for bad in [&valid[..valid.len() - 1], &valid[..1], b"wrong missing\n"] {
            assert!(StructureReviewBaseline::decode(&["a"], bad, vec![Some(0)]).is_none());
        }
    }
}
