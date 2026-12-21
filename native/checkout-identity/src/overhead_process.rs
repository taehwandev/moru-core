//! owner: OverheadProcess; allowed imports: source guard, session tally, std/JSON;
//! forbidden imports: providers, transcript writes, mutable shared state;
//! callers/tests: NativeOverhead; verification: synthetic protocol and fallback parity.
use crate::{
    overhead_aggregate::OverheadAggregate, overhead_session::OverheadSession,
    overhead_timings::OverheadTimings, pretool_guard::CallbackGuard,
    python_input_file::PythonInputFile, python_json::PythonJson, text::Text,
};
use serde_json::{json, Value};
use std::{
    borrow::Cow,
    ffi::OsString,
    fs,
    io::{Read, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Component, Path, PathBuf},
};

#[path = "overhead_reply.rs"]
mod reply;
use reply::Reply;

pub(crate) struct OverheadProcess;
impl OverheadProcess {
    pub(crate) const BUFFER_LIMIT: usize = 64 * 1024 * 1024;

    pub(crate) fn decoded_text(bytes: &[u8]) -> Cow<'_, str> {
        let text = String::from_utf8_lossy(bytes);
        if text.contains('\r') {
            Cow::Owned(Text::universal_newlines(&text))
        } else {
            text
        }
    }

    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        if args.get(1).is_some_and(|operation| operation == "stdout") {
            return crate::overhead_command::OverheadCommand::stdout_probe(launcher, &args[2..]);
        }
        if args.len() != 2
            || !matches!(
                args[1].to_str(),
                Some("session" | "aggregate" | "analyze" | "timings" | "format" | "leaders")
            )
            || CallbackGuard::root(launcher, "overhead-probe").is_none()
        {
            return 125;
        }
        let mut bytes = Vec::new();
        if std::io::stdin()
            .take(1024 * 1024 + 1)
            .read_to_end(&mut bytes)
            .is_err()
            || bytes.len() > 1024 * 1024
        {
            return 125;
        }
        let output = if args[1] == "session" {
            serde_json::from_slice::<Value>(&bytes)
                .ok()
                .and_then(|v| Self::measure(&v))
        } else if args[1] == "aggregate" || args[1] == "analyze" || args[1] == "format" {
            // Parse numeric requests losslessly: serde's Value can turn a large
            // integer into a float before our supported-integer check sees it.
            std::str::from_utf8(&bytes)
                .ok()
                .and_then(PythonJson::parse)
                .and_then(|v| {
                    if args[1] == "aggregate" {
                        Self::strict(&OverheadAggregate::aggregate(v["sessions"].as_array()?)?)
                    } else if args[1] == "analyze" {
                        let mut result = Self::strict(&OverheadAggregate::analyze(&v)?)?;
                        if let Some(counters) = v.get("leaders") {
                            result["leaders"] = crate::overhead_report::OverheadReport::leaders(
                                &Self::strict(counters)?,
                            )?;
                        }
                        if let Some(request) = v.get("timings") {
                            if let Some(summary) =
                                Self::strict(request).and_then(|r| Self::timings(&r))
                            {
                                result["timings_jsonl"] = summary;
                            }
                        }
                        Some(result)
                    } else {
                        crate::overhead_format::OverheadFormat::format(&v)
                    }
                })
                .and_then(Reply::single)
        } else {
            serde_json::from_slice::<Value>(&bytes)
                .ok()
                .and_then(|v| {
                    if args[1] == "leaders" {
                        crate::overhead_report::OverheadReport::leaders(&v)
                    } else {
                        Self::timings(&v)
                    }
                })
                .and_then(Reply::single)
        };
        let Some(output) = output else {
            return 125;
        };
        if std::io::stdout().write_all(&output).is_ok() {
            0
        } else {
            1
        }
    }
    fn measure(payload: &Value) -> Option<Vec<u8>> {
        let roots = payload
            .get("roots")?
            .as_array()?
            .iter()
            .map(|v| v.as_str().map(str::to_owned))
            .collect::<Option<Vec<_>>>()?;
        let window = payload.get("window")?.as_array()?;
        if window.len() != 2 {
            return None;
        }
        if let Some(paths) = payload.get("paths") {
            let paths = paths.as_array()?;
            if payload.get("path").is_some() || !(2..=8).contains(&paths.len()) {
                return None;
            }
            return Reply::sessions(paths.iter().enumerate().map(|(index, path)| {
                Some(
                    Self::measure_file(path.as_str()?, &roots, window)
                        .unwrap_or_else(|| json!({"fallback": index})),
                )
            }));
        }
        Reply::single(Self::measure_file(
            payload.get("path")?.as_str()?,
            &roots,
            window,
        )?)
    }
    fn measure_file(path: &str, roots: &[String], window: &[Value]) -> Option<Value> {
        let bytes = Self::read(path)?;
        let text = Self::decoded_text(&bytes);
        let measured = OverheadSession::measure(path, &text, roots, window)?;
        // Keep the private adapter's strict numeric response contract. The
        // full report alone decodes the internal infinite-latency markers.
        let hooks = measured["shared"]["hook_latency"].as_object()?;
        if hooks.values().any(|values| {
            values
                .as_array()
                .is_some_and(|values| values.iter().any(Value::is_string))
        }) {
            return None;
        }
        Some(measured)
    }
    fn timings(payload: &Value) -> Option<Value> {
        let path = payload.get("path")?.as_str()?;
        if !Path::new(path).exists() {
            return Self::strict(&OverheadTimings::read("")?);
        }
        let bytes = Self::read(path)?;
        Self::strict(&OverheadTimings::read(&Self::decoded_text(&bytes))?)
    }
    fn strict(value: &crate::python_json::Value) -> Option<Value> {
        // The public report can render Python's nonfinite tokens. The private
        // protocol requires strict JSON, so decline before emitting an envelope.
        Self::strict_at(value, 0)
    }
    fn strict_at(value: &crate::python_json::Value, depth: usize) -> Option<Value> {
        use crate::python_json::{Number, Value as Source};
        // Keep serde_json's nesting limit while avoiding a text round trip.
        if depth >= 127 && matches!(value, Source::Array(_) | Source::Object(_)) {
            return None;
        }
        Some(match value {
            Source::Null => Value::Null,
            Source::Bool(flag) => Value::Bool(*flag),
            Source::String(text) => Value::String(text.clone()),
            Source::Number(Number::Float(n)) => Value::Number(serde_json::Number::from_f64(*n)?),
            Source::Number(Number::Integer(text)) => {
                // A wider integer must never silently become a float.
                if text.starts_with('-') {
                    Value::from(text.parse::<i64>().ok()?)
                } else {
                    Value::from(text.parse::<u64>().ok()?)
                }
            }
            Source::Array(values) => Value::Array(
                values
                    .iter()
                    .map(|item| Self::strict_at(item, depth + 1))
                    .collect::<Option<Vec<_>>>()?,
            ),
            Source::Object(fields) => {
                let mut map = serde_json::Map::with_capacity(fields.len());
                for (key, item) in fields.iter() {
                    map.insert(key.clone(), Self::strict_at(item, depth + 1)?);
                }
                Value::Object(map)
            }
        })
    }
    pub(crate) fn read(path: &str) -> Option<Vec<u8>> {
        if path.is_empty() || path.ends_with('/') {
            return None;
        }
        let original = Path::new(path);
        let absolute = if original.is_absolute() {
            original.to_owned()
        } else {
            std::env::current_dir().ok()?.join(original)
        };
        // Refuse every symlink and descriptor component before opening. A private
        // probe must never consume a stream and then ask Python to replay it.
        let mut prefix = PathBuf::new();
        for component in absolute.components() {
            if component == Component::ParentDir {
                return None;
            }
            prefix.push(component.as_os_str());
            if prefix == Path::new("/dev") || prefix == Path::new("/proc") {
                return None;
            }
            if fs::symlink_metadata(&prefix).ok()?.file_type().is_symlink() {
                return None;
            }
        }
        let before = fs::metadata(&absolute).ok()?;
        if before.len() > Self::BUFFER_LIMIT as u64 {
            return None;
        }
        Self::read_regular(&absolute, &before, Self::buffered)
    }
    fn buffered(input: &mut dyn Read) -> Option<Vec<u8>> {
        let mut bytes = Vec::new();
        input.read_to_end(&mut bytes).ok()?;
        Some(bytes)
    }
    pub(crate) fn read_explicit(path: &Path, before: &fs::Metadata) -> Option<Vec<u8>> {
        if before.len() > Self::BUFFER_LIMIT as u64 {
            return None;
        }
        Self::with_explicit(path, before, Self::buffered)
    }
    /// The public CLI follows regular file aliases like the reference glob and
    /// timing reader. Keep the probed input bound to the original path as well
    /// as to the descriptor, and never read a device or descriptor alias.
    pub(crate) fn with_explicit<T>(
        path: &Path,
        before: &fs::Metadata,
        consume: impl FnOnce(&mut dyn Read) -> Option<T>,
    ) -> Option<T> {
        let absolute = if path.is_absolute() {
            path.to_owned()
        } else {
            std::env::current_dir().ok()?.join(path)
        };
        if !before.is_file() || PythonInputFile::through_descriptor(&absolute) {
            return None;
        }
        let resolved = fs::canonicalize(path).ok()?;
        if resolved.starts_with("/dev") || resolved.starts_with("/proc") {
            return None;
        }
        let result = Self::read_regular(&resolved, before, consume)?;
        Self::same(before, &fs::metadata(path).ok()?).then_some(result)
    }
    fn read_regular<T>(
        path: &Path,
        before: &fs::Metadata,
        consume: impl FnOnce(&mut dyn Read) -> Option<T>,
    ) -> Option<T> {
        if !before.is_file() {
            return None;
        }
        let file = fs::OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_NOCTTY)
            .open(path)
            .ok()?;
        let opened = file.metadata().ok()?;
        if !opened.is_file() || !Self::same(before, &opened) {
            return None;
        }
        // A growing input must not turn a one-shot report into a tail reader.
        let mut input = (&file).take(opened.len().checked_add(1)?);
        let result = consume(&mut input)?;
        if input.limit() != 1
            || !Self::same(&opened, &file.metadata().ok()?)
            || !Self::same(&opened, &fs::metadata(path).ok()?)
        {
            return None;
        }
        Some(result)
    }
    fn same(a: &fs::Metadata, b: &fs::Metadata) -> bool {
        a.dev() == b.dev()
            && a.ino() == b.ino()
            && a.mode() == b.mode()
            && a.len() == b.len()
            && a.mtime() == b.mtime()
            && a.mtime_nsec() == b.mtime_nsec()
            && a.ctime() == b.ctime()
            && a.ctime_nsec() == b.ctime_nsec()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn borrows_lf_utf8_and_normalizes_mixed_or_invalid_inputs() {
        let plain = "첫 줄\n🙂\n";
        assert!(
            matches!(OverheadProcess::decoded_text(plain.as_bytes()), Cow::Borrowed(s) if s == plain)
        );
        for bytes in [b"a\r\nb\rc\n".as_slice(), b"\xff\n", b"\r\r\n\xf0\x9f"] {
            let expected = Text::universal_newlines(&String::from_utf8_lossy(bytes));
            assert_eq!(OverheadProcess::decoded_text(bytes), expected);
        }
    }

    #[test]
    fn strict_projection_keeps_types_order_and_rejects_lossy_values() {
        let input =
            r#"{"한":[null,true,-0.0,"x\n"],"a":[-9223372036854775808,18446744073709551615]}"#;
        let project = |text: &str| OverheadProcess::strict(&PythonJson::parse(text)?);
        assert_eq!(project(input).unwrap().to_string(), input);
        for bad in [
            "NaN",
            "Infinity",
            "-Infinity",
            "18446744073709551616",
            "-9223372036854775809",
        ] {
            assert!(project(&format!(r#"{{"x":[1,{bad}]}}"#)).is_none());
        }
    }
}
