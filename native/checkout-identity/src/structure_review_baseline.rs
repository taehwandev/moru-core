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
                unique.push(Some(query.clone()));
                position
            });
            rows.push(Some(*position));
        }
        if input.is_empty() {
            return Some(json!({"rows": vec![Value::Null; paths.len()]}));
        }
        let (bytes, stderr, status) = capture_status(
            Command::new("git")
                .args(["cat-file", "--batch"])
                .current_dir(root)
                .env("GIT_OPTIONAL_LOCKS", "0")
                .env("GIT_TERMINAL_PROMPT", "0")
                .env("GIT_NO_LAZY_FETCH", "1")
                .env("GIT_ALLOW_PROTOCOL", ""),
            Duration::from_secs(2),
            Some(128 * 1024),
            Some(input),
        )
        .ok()??;
        if !status.success() || !stderr.is_empty() {
            return None;
        }
        if rows.iter().flatten().count() == unique.len() {
            return Self::decode(&queries, &bytes);
        }
        let decoded = Self::decode(&unique, &bytes)?;
        let values = decoded["rows"].as_array()?;
        let lengths = values
            .iter()
            .map(|value| serde_json::to_vec(value).ok().map(|encoded| encoded.len()))
            .collect::<Option<Vec<_>>>()?;
        // Deduplication can make the expanded reply larger than the Git read.
        // Reserve room for separators, null rows and the protocol envelope.
        let mut remaining = 1024 * 1024 - 64 - rows.len() * 5;
        let rows = rows
            .into_iter()
            .map(|index| {
                index
                    .and_then(|index| {
                        remaining = remaining.checked_sub(lengths[index])?;
                        Some(values[index].clone())
                    })
                    .unwrap_or(Value::Null)
            })
            .collect::<Vec<_>>();
        Some(json!({"rows": rows}))
    }

    fn object_id(text: &str) -> bool {
        matches!(text.len(), 40 | 64) && text.bytes().all(|byte| byte.is_ascii_hexdigit())
    }

    fn decode(queries: &[Option<String>], mut bytes: &[u8]) -> Option<Value> {
        let mut rows = Vec::with_capacity(queries.len());
        for query in queries {
            let Some(query) = query else {
                rows.push(Value::Null);
                continue;
            };
            let line_end = bytes.iter().position(|&byte| byte == b'\n')?;
            let header = std::str::from_utf8(&bytes[..line_end]).ok()?;
            bytes = &bytes[line_end + 1..];
            if header.strip_suffix(" missing") == Some(query.as_str()) {
                rows.push(Value::Bool(false));
                continue;
            }
            let (oid, info) = header.split_once(' ')?;
            let (kind, length) = info.split_once(' ')?;
            let length: usize = length.parse().ok()?;
            if !Self::object_id(oid) || bytes.get(length) != Some(&b'\n') {
                return None;
            }
            let body = &bytes[..length];
            bytes = &bytes[length + 1..];
            // The Python runner handles invalid UTF-8 and strips ANSI output.
            let text = if kind == "blob" && !body.contains(&0x1b) {
                std::str::from_utf8(body).ok().map(Text::universal_newlines)
            } else {
                None
            };
            rows.push(json!(text));
        }
        bytes.is_empty().then(|| json!({"rows": rows}))
    }
}
