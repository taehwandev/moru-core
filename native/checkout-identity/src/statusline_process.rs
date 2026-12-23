//! One-shot statusline adapter. Owner: input/selection/output; no policy reads.
//! Imports: std, bounded local usage reader via AtomicSibling, OverheadClock, pure Renderer, Chain.
//! Callers/tests: launcher, native statusline.
use crate::atomic_sibling::AtomicSibling;
use crate::statusline::{GrokStatusline, Renderer};
use crate::statusline_chain::Chain;
use std::borrow::Cow;
use std::env;
use std::ffi::OsString;
use std::io::{self, Read, Write};
use std::path::Path;
use std::process::{Command, Stdio};
#[path = "statusline_cli.rs"]
mod cli;

pub(crate) struct StatuslineProcess;

impl StatuslineProcess {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        let agy = args[0] == "agy-statusline";
        let grok = args[0] == "grok-statusline";
        let chain = if grok {
            (args.len() == 1).then(String::new)
        } else if agy {
            Self::agy_chain(&args[1..])
        } else {
            Self::chain(&args[1..])
        };
        let Some(home) = Self::home() else {
            crate::exec_python(launcher, args)
        };
        // A different root can supply a different Python implementation.
        // Select compatibility before consuming stdin; never override it.
        let encoding = env::var_os("PYTHONIOENCODING");
        if !Self::same_root(launcher, &home)
            || !Self::encoding_supported(chain.as_deref().unwrap_or(""), encoding.as_deref())
            || env::var("PYTHONUTF8").is_ok_and(|s| s == "0")
        {
            crate::exec_python(launcher, args)
        }
        let Some(chain) = chain else {
            if !grok {
                if let Some(status) = cli::standalone(agy, &args[1..]) {
                    return status;
                }
            }
            crate::exec_python(launcher, args)
        };
        let color = match env::var("NO_COLOR") {
            Ok(value) => Renderer::strip(&value).is_empty(),
            Err(env::VarError::NotPresent) => true,
            Err(_) => crate::exec_python(launcher, args),
        };
        let mut raw = Vec::new();
        if io::stdin().read_to_end(&mut raw).is_err() {
            raw.clear(); // The Python reader treats read errors as empty input.
        }
        let Some(text) = Self::decode_input(&raw, encoding.as_deref()) else {
            return Self::python_input(launcher, args, &raw);
        };
        let text = if text.contains('\r') {
            Cow::Owned(Self::newlines(&text))
        } else {
            text
        };
        let mine = if grok {
            GrokStatusline::render(&text, &home, color, Self::grok_usage)
                .and_then(|line| Self::with_grok_overlays(line, &home, color))
        } else {
            Renderer::render(&text, &home, color)
        };
        let Some(mut line) = mine else {
            return Self::python_input(launcher, args, &raw);
        };
        if !Renderer::strip(&chain).is_empty() {
            let Ok(chained) = Chain::run(&chain, text.into_owned()) else {
                return 1; // Do not replay a chain after a decode failure.
            };
            let suffix = Renderer::strip(&chained);
            if !suffix.is_empty() {
                if !line.is_empty() {
                    line.push_str("  ");
                }
                line.push_str(suffix);
            }
        }
        if grok && !line.is_empty() {
            line.push('\n');
        }
        match io::stdout()
            .lock()
            .write_all(line.as_bytes())
            .and_then(|_| io::stdout().flush())
        {
            Ok(()) => 0,
            Err(_) => 1,
        }
    }

    fn grok_usage(transcript: &str) -> Option<String> {
        let parent = Path::new(transcript).parent()?;
        // pathlib resolves relative transcripts against the process cwd. Keep
        // the same no-follow directory walk, including its rejection of "..".
        if parent.is_absolute() {
            return Self::local_snapshot(parent, c"usage.json");
        }
        Self::local_snapshot(&env::current_dir().ok()?.join(parent), c"usage.json")
    }

    fn local_snapshot(parent: &Path, name: &std::ffi::CStr) -> Option<String> {
        const LIMIT: u64 = 128 * 1024;
        if !parent.is_absolute() || parent.starts_with("/dev") || parent.starts_with("/proc") {
            return None;
        }
        let session = if name == c"usage.json" {
            Some(AtomicSibling::open_directory(parent)?)
        } else {
            None
        };
        let named = match std::fs::symlink_metadata(parent.join(name.to_str().ok()?)) {
            Ok(metadata) => metadata,
            Err(error) if error.kind() == io::ErrorKind::NotFound => {
                return Some(if session.is_some() {
                    "{}".to_owned()
                } else {
                    String::new()
                });
            }
            Err(_) => return None,
        };
        if !named.is_file() || named.len() > LIMIT {
            return None;
        }
        let directory = session.or_else(|| AtomicSibling::open_directory(parent))?;
        let file = AtomicSibling::open_relative(&directory, name, libc::O_RDONLY)?;
        if !file.metadata().ok()?.is_file() {
            return None;
        }
        let mut bytes = Vec::new();
        file.take(LIMIT + 1).read_to_end(&mut bytes).ok()?;
        if bytes.len() as u64 > LIMIT {
            return None;
        }
        // Each Python snapshot reader treats UnicodeDecodeError as missing
        // data. Never render a valid prefix or lossy values from that file.
        Some(String::from_utf8(bytes).unwrap_or_default())
    }

    fn grok_limit(raw: &str, now: f64, color: bool) -> Option<String> {
        let marker = GrokStatusline::overlay(raw)?;
        let Some(at) = marker.get("at").and_then(serde_json::Value::as_f64) else {
            return Some(String::new());
        };
        if now - at > 86400.0 {
            return Some(String::new());
        }
        // Expiry uses the original instant. Display rounds before converting
        // to local time, so a carry can also cross a DST transition.
        let rounded = crate::overhead_clock::OverheadClock::rounded_seconds(at)?;
        if !(0..253402300800).contains(&rounded) {
            return None;
        }
        let seconds = libc::time_t::try_from(rounded).ok()?;
        let mut local = std::mem::MaybeUninit::<libc::tm>::uninit();
        // SAFETY: both pointers are valid for the call and a successful
        // localtime_r initializes the supplied tm, including local DST.
        let local = unsafe {
            if libc::localtime_r(&seconds, local.as_mut_ptr()).is_null() {
                return None;
            }
            local.assume_init()
        };
        if !(1..=9999).contains(&(local.tm_year + 1900)) {
            return None;
        }
        let text = format!("limit hit {:02}:{:02}", local.tm_hour, local.tm_min);
        Some(if color {
            format!("\x1b[33m{text}\x1b[0m")
        } else {
            text
        })
    }

    fn with_grok_overlays(line: String, home: &str, color: bool) -> Option<String> {
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .ok()?
            .as_secs_f64();
        let root = Path::new(home).join(".moru");
        let mut line = line;
        for (dir, name) in [
            ("grok-hook", c"rate-limit.json"),
            ("grok-statusline", c"plan-usage.json"),
        ] {
            let parent = root.join(dir);
            let raw = Self::local_snapshot(&parent, name)?;
            if raw.is_empty() {
                continue;
            }
            let segment = if dir == "grok-hook" {
                Self::grok_limit(&raw, now, color)?
            } else {
                GrokStatusline::plan(&raw, now, color)?
            };
            if !segment.is_empty() {
                if !line.is_empty() {
                    line.push_str(" · ");
                }
                line.push_str(&segment);
            }
        }
        Some(line)
    }

    fn chain(args: &[OsString]) -> Option<String> {
        let mut chain = "";
        let mut args = args.iter();
        while let Some(arg) = args.next() {
            let arg = arg.to_str()?;
            let (flag, inline) = arg
                .split_once('=')
                .map_or((arg, None), |(flag, value)| (flag, Some(value)));
            // Match argparse's unique long-option prefixes and last-value rule.
            if flag.len() <= 2 || !"--chain".starts_with(flag) {
                return None;
            }
            chain = match inline {
                Some(value) => value,
                None => {
                    let value = args.next()?.to_str()?;
                    if value.starts_with('-') && value != "-" {
                        return None;
                    }
                    value
                }
            };
        }
        Some(chain.to_owned())
    }

    fn home() -> Option<String> {
        Self::home_path(env::var("HOME").ok()?)
    }

    fn home_path(home: String) -> Option<String> {
        if !home.starts_with('/')
            || home.starts_with("//")
            || home.split('/').any(|part| part == "..")
        {
            return None;
        }
        // Match pathlib's lexical normalization without resolving symlinks.
        if home.len() > 1
            && (home.ends_with('/') || home.contains("//") || home.split('/').any(|p| p == "."))
        {
            let path: std::path::PathBuf = Path::new(&home).components().collect();
            return path.into_os_string().into_string().ok();
        }
        Some(home)
    }

    fn agy_chain(args: &[OsString]) -> Option<String> {
        let mut chain = "";
        let mut args = args.iter();
        while let Some(arg) = args.next() {
            let arg = arg.to_str()?;
            let (flag, inline) = arg
                .split_once('=')
                .map_or((arg, None), |(flag, value)| (flag, Some(value)));
            // AGY argparse accepts unique long-option prefixes.
            if flag.len() <= 2 || !"--chain".starts_with(flag) {
                return None;
            }
            chain = match inline {
                Some(value) => value,
                None => {
                    let value = args.next()?.to_str()?;
                    if !Self::agy_value(value) {
                        return None;
                    }
                    value
                }
            };
        }
        Some(chain.to_owned())
    }

    fn agy_value(value: &str) -> bool {
        let Some(number) = value.strip_prefix('-') else {
            return true;
        };
        let digits = |text: &str| text.bytes().all(|byte| byte.is_ascii_digit());
        match number.split_once('.') {
            Some((whole, fraction)) => digits(whole) && !fraction.is_empty() && digits(fraction),
            None => digits(number), // Includes the single dash.
        }
    }

    fn encoding_supported(chain: &str, encoding: Option<&std::ffi::OsStr>) -> bool {
        match encoding {
            None => true,
            // PYTHONIOENCODING controls parent streams, not subprocess encoding.
            Some(value) => {
                Renderer::strip(chain).is_empty()
                    && value.to_str().is_some_and(|value| {
                        // Invalid bytes are handled separately by decode_input.
                        let codec = match value.split_once(':') {
                            None => value,
                            Some((
                                name,
                                "strict" | "replace" | "ignore" | "surrogateescape"
                                | "backslashreplace",
                            )) => name,
                            _ => return false,
                        };
                        ["utf-8", "utf8", "utf_8"]
                            .iter()
                            .any(|name| codec.eq_ignore_ascii_case(name))
                    })
            }
        }
    }

    // Called after checking the codec and chain. Keep the original input
    // intact for Python if later rendering needs a compatibility fallback.
    fn decode_input<'a>(raw: &'a [u8], encoding: Option<&std::ffi::OsStr>) -> Option<Cow<'a, str>> {
        if let Ok(text) = std::str::from_utf8(raw) {
            return Some(Cow::Borrowed(text));
        }
        match encoding?.to_str()?.split_once(':')?.1 {
            // All three Python entry points catch UnicodeDecodeError as ValueError.
            "strict" => Some(Cow::Borrowed("")),
            "replace" => Some(String::from_utf8_lossy(raw)),
            "ignore" => Some(Cow::Owned(
                raw.utf8_chunks().map(|chunk| chunk.valid()).collect(),
            )),
            "backslashreplace" => {
                // Python emits one lowercase hex escape per invalid byte,
                // including all bytes in a truncated multibyte sequence.
                use std::fmt::Write as _;
                let mut text = String::with_capacity(raw.len());
                for chunk in raw.utf8_chunks() {
                    text.push_str(chunk.valid());
                    for byte in chunk.invalid() {
                        write!(text, "\\x{byte:02x}").ok()?;
                    }
                }
                Some(Cow::Owned(text))
            }
            _ => None,
        }
    }

    fn same_root(launcher: &OsString, home: &str) -> bool {
        let Some(base) = Path::new(launcher).parent().and_then(Path::parent) else {
            return false;
        };
        let Ok(pointer) = std::fs::read_to_string(base.join("moru-root")) else {
            return false;
        };
        let Ok(root) = Path::new(pointer.trim()).canonicalize() else {
            return false;
        };
        if !["AGENTS.md", "index.md", "scripts/workflow.py"]
            .iter()
            .all(|p| root.join(p).exists())
        {
            return false;
        }
        match env::var("MORU_HOME") {
            Ok(value) if !value.trim().is_empty() => Path::new(value.trim())
                .canonicalize()
                .is_ok_and(|p| p == root),
            Err(env::VarError::NotUnicode(_)) => false,
            _ => base.canonicalize().ok() == Path::new(home).join(".moru").canonicalize().ok(),
        }
    }

    fn python_input(launcher: &OsString, args: &[OsString], raw: &[u8]) -> i32 {
        let Ok(mut child) = Command::new("python3")
            .arg(launcher)
            .args(args)
            .stdin(Stdio::piped())
            .spawn()
        else {
            return 127;
        };
        // Reading the buffered input is safe: no chain or output ran yet.
        // Even if the Python parser exits early, reap it and retain its status.
        if let Some(mut pipe) = child.stdin.take() {
            let _ = pipe.write_all(raw);
        }
        match child.wait() {
            Ok(status) => status.code().unwrap_or(1),
            Err(_) => 1,
        }
    }

    pub(crate) fn newlines(text: &str) -> String {
        text.replace("\r\n", "\n").replace('\r', "\n")
    }
}

#[cfg(test)]
mod encoding_tests {
    use super::StatuslineProcess;
    use std::ffi::OsStr;

    #[test]
    fn explicit_decoding_keeps_valid_replacement_characters_and_defers_unknown_modes() {
        let raw = b"a\xef\xbf\xbd\xe2\x82b\xff";
        let decode = |mode: &str| StatuslineProcess::decode_input(raw, Some(OsStr::new(mode)));
        assert_eq!(decode("utf8:ignore").as_deref(), Some("a�b"));
        assert_eq!(decode("utf8:replace").as_deref(), Some("a��b�"));
        assert_eq!(decode("utf8:strict").as_deref(), Some(""));
        assert_eq!(
            decode("utf8:backslashreplace").as_deref(),
            Some(r"a�\xe2\x82b\xff")
        );
        assert!(decode("utf8:surrogateescape").is_none());
        assert!(StatuslineProcess::decode_input(raw, None).is_none());
    }

    #[test]
    fn normalizes_ordinary_home_aliases_only() {
        for home in ["/users/a/", "/users/./a", "/users//a/."] {
            assert_eq!(
                StatuslineProcess::home_path(home.into()).as_deref(),
                Some("/users/a")
            );
        }
        for home in ["relative", "//users/a", "/users/../a"] {
            assert!(StatuslineProcess::home_path(home.into()).is_none());
        }
    }

    #[test]
    fn explicit_encoding_keeps_unsupported_streams_on_python() {
        for encoding in ["ascii", "utf-8-sig", "utf8:custom", "utf-8:strict:strict"] {
            assert!(!StatuslineProcess::encoding_supported(
                "",
                Some(OsStr::new(encoding))
            ));
        }
        let utf8 = Some(OsStr::new("UTF8"));
        for policy in ["ignore", "replace", "surrogateescape", "backslashreplace"] {
            let value = format!("utf8:{policy}");
            let encoding = Some(OsStr::new(&value));
            assert!(StatuslineProcess::encoding_supported("", encoding));
            assert!(!StatuslineProcess::encoding_supported("printf x", encoding));
        }
        assert!(!StatuslineProcess::encoding_supported("printf x", utf8));
        assert!(StatuslineProcess::encoding_supported("", utf8));
    }

    #[test]
    fn local_marker_rounds_after_expiry_check() {
        let render = |raw| StatuslineProcess::grok_limit(raw, 61.0, false);
        assert_eq!(render(r#"{"at":59.9999998}"#), render(r#"{"at":60}"#));
        assert_eq!(render(r#"{"at":59.9999992}"#), render(r#"{"at":59}"#));
        assert_eq!(
            StatuslineProcess::grok_limit(r#"{"at":59.9999998}"#, 86460.0, false).as_deref(),
            Some("")
        );
        assert!(render(r#"{"at":253402300800}"#).is_none());
    }

    #[test]
    fn invalid_limit_markers_have_no_segment() {
        for raw in ["{", "null", "{}", r#"{"at":true}"#, r#"{"at":"100"}"#] {
            assert_eq!(
                StatuslineProcess::grok_limit(raw, 100.0, false).as_deref(),
                Some("")
            );
        }
    }

    #[test]
    fn absent_overlay_directory_is_optional_but_session_directory_is_required() {
        let root = std::env::temp_dir()
            .canonicalize()
            .unwrap()
            .join(format!("moru-grok-missing-{}", std::process::id()));
        assert_eq!(
            StatuslineProcess::with_grok_overlays("model".into(), root.to_str().unwrap(), false)
                .as_deref(),
            Some("model")
        );
        assert!(StatuslineProcess::local_snapshot(&root, c"usage.json").is_none());
        assert!(StatuslineProcess::local_snapshot(
            std::path::Path::new("/dev"),
            c"rate-limit.json"
        )
        .is_none());
    }

    #[test]
    fn absent_usage_file_preserves_payload_in_a_local_session() {
        let dir = std::env::temp_dir().join(format!("moru-grok-empty-{}", std::process::id()));
        std::fs::create_dir(&dir).unwrap();
        let path = dir.canonicalize().unwrap().join("events.jsonl");
        let snapshot = StatuslineProcess::grok_usage(path.to_str().unwrap());
        std::fs::remove_dir(dir).unwrap();
        assert_eq!(snapshot.as_deref(), Some("{}"));
    }

    #[test]
    fn invalid_utf8_skips_only_the_optional_snapshot() {
        let dir = std::env::temp_dir().join(format!("moru-grok-bytes-{}", std::process::id()));
        std::fs::create_dir(&dir).unwrap();
        let parent = dir.canonicalize().unwrap();
        let path = parent.join("usage.json");
        std::fs::write(&path, b"{}\xff").unwrap();
        assert_eq!(
            StatuslineProcess::local_snapshot(&parent, c"usage.json").as_deref(),
            Some("")
        );
        std::fs::write(&path, vec![0xff; 128 * 1024 + 1]).unwrap();
        assert!(StatuslineProcess::local_snapshot(&parent, c"usage.json").is_none());
        std::fs::remove_file(path).unwrap();
        std::fs::remove_dir(dir).unwrap();
    }

    #[test]
    fn grok_state_is_local_and_refresh_declines_before_usage_reads() {
        let render = |text: &str| {
            super::GrokStatusline::render(text, "/home/test", false, |_| {
                panic!("unexpected usage read")
            })
        };
        assert_eq!(
            render(r#"{"trigger":"state","model":{"display_name":"한글"}}"#).as_deref(),
            Some("한글")
        );
        assert!(render(r#"{"trigger":"refresh_interval","transcript_path":"/ignored"}"#).is_none());
    }
}
