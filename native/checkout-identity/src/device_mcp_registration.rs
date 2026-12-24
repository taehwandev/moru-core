//! owner: Claude device MCP registration lookup for status only;
//! allowed imports: bounded local reads, std, serde and JSON;
//! forbidden imports: installation, writes, credentials, CLI or model execution;
//! callers/tests: device_mcp.py and test_device_mcp; verification: isolated status parity.
use crate::python_input_file::PythonInputFile;
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    fs,
    io::Read,
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::Path,
};

const LIMIT: u64 = 16 * 1024 * 1024;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Query<'a> {
    name: &'a str,
    command: &'a str,
    entrypoint: &'a str,
    stamp: Value,
}

// Skip history and other unrelated settings without materializing a JSON tree.
#[derive(Deserialize)]
struct Host {
    #[serde(default, rename = "mcpServers")]
    servers: BTreeMap<String, Value>,
}

// IgnoredAny consumes nested history iteratively. Python still applies its
// recursion and integer limits there. Leave syntax checks to serde_json.
fn bounded_settings(text: &str) -> Option<()> {
    let mut bytes = text.bytes();
    let mut quoted = false;
    let mut depth = 0usize;
    let mut digits = 0usize;
    while let Some(byte) = bytes.next() {
        if quoted {
            match byte {
                b'\\' => {
                    bytes.next()?;
                }
                b'"' => quoted = false,
                _ => {}
            }
            continue;
        }
        digits = if byte.is_ascii_digit() { digits + 1 } else { 0 };
        match byte {
            b'"' => quoted = true,
            b'[' | b'{' => depth += 1,
            b']' | b'}' => depth = depth.checked_sub(1)?,
            _ => {}
        }
        if depth >= 128 || digits > 640 {
            return None;
        }
    }
    Some(())
}

fn registration(text: &str, query: &Query<'_>) -> Option<&'static str> {
    if !text.trim_start().starts_with('{') {
        return None;
    }
    bounded_settings(text)?;
    let host: Host = serde_json::from_str(text).ok()?;
    let record = match host.servers.get(query.name) {
        None | Some(Value::Null) => return Some("missing_registration"),
        Some(record) => record.as_object()?,
    };
    let matches = record.get("type").is_none_or(|kind| kind == "stdio")
        && record.get("command").and_then(Value::as_str) == Some(query.command)
        && record.get("args") == Some(&json!(["-B", query.entrypoint]))
        && record.get("env").is_none_or(|env| env == &json!({}));
    Some(if matches {
        "registered"
    } else {
        "registration_conflict"
    })
}

fn identity(meta: &fs::Metadata) -> Option<Value> {
    if !meta.is_file() || !(256 * 1024..=LIMIT).contains(&meta.len()) {
        return None;
    }
    let ns = |s: i64, n: i64| s.checked_mul(1_000_000_000)?.checked_add(n);
    Some(json!([
        meta.dev(),
        meta.ino(),
        meta.len(),
        ns(meta.mtime(), meta.mtime_nsec())?,
        ns(meta.ctime(), meta.ctime_nsec())?
    ]))
}

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let query = Query::deserialize(payload).ok()?;
    let home = std::env::var_os("HOME")?;
    let home = Path::new(&home);
    if !home.is_absolute() || fs::canonicalize(home).ok()? != home {
        return None;
    }
    let path = home.join(".claude.json");
    if PythonInputFile::through_descriptor(&path)
        || identity(&fs::symlink_metadata(&path).ok()?)? != query.stamp
    {
        return None;
    }
    let file = fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .ok()?;
    let meta = file.metadata().ok()?;
    if identity(&meta)? != query.stamp {
        return None;
    }
    let mut text = String::with_capacity(meta.len() as usize);
    (&file)
        .take(meta.len() + 1)
        .read_to_string(&mut text)
        .ok()?;
    if text.len() as u64 != meta.len() || identity(&file.metadata().ok()?)? != query.stamp {
        return None;
    }
    Some(json!({"name":query.name,"registration":registration(&text, &query)?}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn skipped_history_respects_nesting_without_counting_quoted_content() {
        let query = Query {
            name: "device",
            command: "/a/python",
            entrypoint: "/b/host.py",
            stamp: Value::Null,
        };
        let mut host = json!({"mcpServers":{"device":{
            "command":query.command, "args":["-B",query.entrypoint]
        }}});
        host["history"] = json!(format!("\\\"{}{}\\", "[{".repeat(2000), "7".repeat(641)));
        assert_eq!(registration(&host.to_string(), &query), Some("registered"));
        let nested = |n| {
            let body = format!("{}0{}", "[".repeat(n), "]".repeat(n));
            let text = format!(
                r#"{{"history":{body},"mcpServers":{}}}"#,
                host["mcpServers"]
            );
            registration(&text, &query)
        };
        assert_eq!(nested(126), Some("registered"));
        assert_eq!(nested(127), None);
        assert_eq!(nested(2000), None);
    }

    #[test]
    fn stdio_matches_exact_command_arguments_and_empty_environment() {
        let query = Query {
            name: "device",
            command: "/a/python",
            entrypoint: "/b/host.py",
            stamp: Value::Null,
        };
        let base = json!({"command":query.command, "args":["-B",query.entrypoint]});
        let check = |record| {
            registration(
                &json!({
                    "history":[{"unrelated":true}],
                    "mcpServers":{"other":base, "device":record}
                })
                .to_string(),
                &query,
            )
        };
        assert_eq!(check(base.clone()), Some("registered"));
        let mut explicit = base.clone();
        explicit["env"] = json!({});
        explicit["type"] = json!("stdio");
        assert_eq!(check(explicit), Some("registered"));
        for (key, value) in [
            ("env", json!({"MODE":"test"})),
            ("env", Value::Null),
            ("command", json!("/other")),
            ("args", json!([query.entrypoint])),
            ("type", json!("http")),
        ] {
            let mut candidate = base.clone();
            candidate[key] = value;
            assert_eq!(check(candidate), Some("registration_conflict"));
        }
        assert_eq!(check(Value::Null), Some("missing_registration"));
        assert_eq!(registration("{}", &query), Some("missing_registration"));
        let oversized = format!(r#"{{"history":{}}}"#, "1".repeat(4301));
        assert!(registration(&oversized, &query).is_none());
        assert!(check(json!(false)).is_none());
        for text in ["[]", "{", r#"{"mcpServers":null}"#, r#"{"mcpServers":[]}"#] {
            assert!(registration(text, &query).is_none());
        }
    }
}
