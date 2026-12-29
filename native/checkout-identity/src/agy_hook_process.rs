//! owner: durable AGY callback input and terminal advisory verdicts;
//! allowed imports: source guard, Python JSON semantics, AGY session, command and wait, exact replay and std;
//! forbidden imports: tool execution, guidance writes, permission or workflow policy;
//! callers/tests: stable launcher agy-hook and generated callback conformance;
//! verification: bytes, no-Python read decisions and complete compatibility replay.
use crate::{
    agy_skill_read::AgySkillRead,
    callback_replay::CallbackReplay,
    pretool_guard::CallbackGuard,
    python_json::{Number, PythonJson, Value},
    python_text::PythonText,
};

#[path = "agy_hook_command.rs"]
mod command;
#[path = "agy_hook_session.rs"]
mod session;
#[path = "agy_hook_wait.rs"]
mod wait;
use std::{
    ffi::OsString,
    fs,
    io::{self, Read, Write},
    os::unix::fs::OpenOptionsExt,
    path::Path,
};

const MAX_INPUT: u64 = 128 * 1024;
const ALLOW: &[u8] = b"{\"decision\": \"allow\"}\n";
const EMPTY: &[u8] = b"{}\n";

pub(crate) struct AgyHookProcess;

impl AgyHookProcess {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        let [_, event] = args else {
            crate::exec_python(launcher, args)
        };
        let Some(event @ ("pre-tool" | "pre-invocation" | "stop")) = event.to_str() else {
            crate::exec_python(launcher, args)
        };
        let mut stdin = io::stdin().lock();
        let mut prefix = Vec::new();
        let failed = (&mut stdin)
            .take(MAX_INPUT + 1)
            .read_to_end(&mut prefix)
            .is_err();
        if failed {
            return 1; // An incomplete request cannot be replayed or allowed.
        }
        let output = if prefix.len() as u64 > MAX_INPUT {
            None
        } else if event == "stop" {
            wait::quiet(launcher, &prefix).map(|_| EMPTY)
        } else {
            verdict(event, &prefix, || {
                CallbackGuard::root(launcher, "agy-hook").is_some()
            })
        };
        match output {
            Some(output) => {
                let mut stdout = io::stdout().lock();
                i32::from(
                    stdout
                        .write_all(output)
                        .and_then(|_| stdout.flush())
                        .is_err(),
                )
            }
            None => CallbackReplay::python_reader(launcher, args, prefix.as_slice().chain(stdin)),
        }
    }
}

fn verdict(
    event: &str,
    raw: &[u8],
    sources_current: impl FnOnce() -> bool,
) -> Option<&'static [u8]> {
    let text = std::str::from_utf8(raw).ok()?;
    let payload = PythonJson::parse_with_diagnostic(text, Some(640), None).ok()??;
    let (expected, output) = match event {
        "pre-tool" => ("PreToolUse", ALLOW),
        "pre-invocation" => ("PreInvocation", EMPTY),
        _ => return None,
    };
    for key in ["hookEventName", "hook_event_name"] {
        if payload
            .get(key)
            .is_some_and(|v| v.as_str() != Some(expected))
        {
            return None;
        }
    }
    if event == "pre-tool" {
        let name = payload.get("toolCall")?.get("name")?.as_str()?;
        if !matches!(name, "read_file" | "view_file") && !quiet_tool(&payload)? {
            return None;
        }
    }
    // Recheck command shadowing and leader state after hashing. Read media
    // and skill files only here, before session::complete can refresh a mark.
    session::complete(&payload, event == "pre-invocation", || {
        sources_current() && (event != "pre-tool" || quiet_tool(&payload) == Some(true))
    })?;
    Some(output)
}

fn quiet_tool(payload: &Value) -> Option<bool> {
    let call = payload.get("toolCall")?;
    match call.get("name")?.as_str()? {
        "run_command" => command::quiet(payload, call.get("args")?),
        "list_dir" | "grep_search" | "find_by_name" => Some(true),
        // Recorded tools that reach _tool_verdict's unconditional allow.
        // Keep this list closed: unknown names and subagent launches must
        // replay. The source guard binds both adapter and worker policy.
        "update_steps" | "send_message" | "generate_image" | "search_web" | "manage_task"
        | "schedule" | "manage_subagents" | "ask_question" => {
            payload.get("conversationId")?.as_str()?;
            matches!(call.get("args")?, Value::Object(_)).then_some(true)
        }
        name @ ("read_file" | "view_file") => {
            let args = call.get("args")?;
            let path = ["Path", "AbsolutePath"]
                .into_iter()
                .filter_map(|name| args.get(name))
                .find(|value| PythonJson::truthy(value));
            let path = path?.as_str()?;
            let asset = Path::new(path.trim_matches(PythonText::whitespace));
            if asset.as_os_str().is_empty() || needs_asset_check(asset, name) {
                return Some(false);
            }
            if Path::new(path)
                .file_name()
                .is_none_or(|name| name != "SKILL.md")
            {
                return Some(true);
            }
            Some(
                AgySkillRead::note(
                    path,
                    bound(args.get("StartLine"))?,
                    bound(args.get("EndLine"))?,
                )?
                .is_empty(),
            )
        }
        _ => None,
    }
}

fn needs_asset_check(path: &Path, tool: &str) -> bool {
    if path == Path::new(".") {
        // Resolving "." against the workspace can change the suffix.
        return true;
    }
    // Candidates for agy_hook_adapter.binary_read_denial, including its header checks.
    const BINARY: &[&str] = &[
        "glb", "blend", "fbx", "usdz", "usd", "stl", "3ds", "pyc", "pyo", "so", "dylib", "dll",
        "exe", "o", "a", "wasm", "bin", "zip", "tar", "gz", "tgz", "bz2", "xz", "7z", "jar",
        "class", "ttf", "otf", "woff", "woff2", "sqlite", "sqlite3", "db", "icns", "ico",
    ];
    const MEDIA: &[&str] = &[
        "png", "jpg", "jpeg", "gif", "webp", "pdf", "wav", "mp3", "mp4", "mov", "webm", "ogg",
        "flac", "m4a",
    ];
    let Some(ext) = path.extension().and_then(|s| s.to_str()) else {
        return false;
    };
    BINARY.iter().any(|item| ext.eq_ignore_ascii_case(item))
        || MEDIA.iter().any(|item| ext.eq_ignore_ascii_case(item))
            && (tool != "read_file"
                || !path.is_absolute()
                || !quiet_media(path, &ext.to_ascii_lowercase()))
}

// Only absolute paths are independent of workspace selection. Never read a
// blocked binary, a device or a pipe. Leave all denial text to the adapter.
fn quiet_media(path: &Path, ext: &str) -> bool {
    match fs::symlink_metadata(path) {
        // Python's is_file() returns false for absent media. Binary suffixes
        // are refused even on missing files, so check the media list first.
        Err(e) => return e.kind() == io::ErrorKind::NotFound,
        Ok(meta) if !meta.is_file() || meta.len() == 0 => return false,
        _ => {}
    }
    let Ok(file) = fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
    else {
        return false;
    };
    let mut head = Vec::new();
    if !file.metadata().is_ok_and(|m| m.is_file())
        || file.take(16).read_to_end(&mut head).is_err()
        || head.is_empty()
    {
        return false;
    }
    match ext {
        "png" => head.starts_with(b"\x89PNG\r\n\x1a\n"),
        "jpg" | "jpeg" => head.starts_with(b"\xff\xd8\xff"),
        "pdf" => head.starts_with(b"%PDF-"),
        "gif" => head.starts_with(b"GIF87a") || head.starts_with(b"GIF89a"),
        "webp" => head.starts_with(b"RIFF") && head.get(8..12) == Some(b"WEBP"),
        "wav" => head.starts_with(b"RIFF") && head.get(8..12) == Some(b"WAVE"),
        _ => true, // Python requires only non-empty media for the other suffixes.
    }
}

fn bound(value: Option<&Value>) -> Option<i64> {
    match value {
        None | Some(Value::Null) => Some(0),
        Some(Value::Number(Number::Integer(raw))) => raw.parse().ok(),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::{verdict, ALLOW};

    fn call(name: &str) -> String {
        format!(
            r#"{{"conversationId":"c1","toolCall":{{"name":"{name}","args":{{"Prompt":"x"}}}}}}"#
        )
    }

    #[test]
    fn reads_replay_assets_and_partial_skill_requests_only_when_needed() {
        for tool in ["read_file", "view_file"] {
            for (args, expected) in [
                (r#"{"Path":" model.GlB\u001c"}"#, None),
                (r#"{"Path":"","AbsolutePath":"지도.PNG/."}"#, None),
                (r#"{"Path":"./."}"#, None),
                (r#"{"Path":"SKILL.md","EndLine":"1"}"#, None),
                (r#"{"Path":"notes.txt","AbsolutePath":"x.db"}"#, Some(ALLOW)),
                (r#"{"Path":"image.png.md"}"#, Some(ALLOW)),
                (r#"{"Path":"dir.zip/.png"}"#, Some(ALLOW)),
            ] {
                let raw = format!(r#"{{"toolCall":{{"name":"{tool}","args":{args}}}}}"#);
                assert_eq!(
                    verdict("pre-tool", raw.as_bytes(), || true),
                    expected,
                    "{raw}"
                );
            }
        }
    }

    #[test]
    fn native_subagents_reach_the_python_hidden_worker_rule() {
        assert_eq!(
            verdict(
                "pre-invocation",
                br#"{"conversationId":"invalid/","lastUserInput":"one"}"#,
                || panic!("hashed sources")
            ),
            None
        );
        for name in [
            "invoke_subagent",
            "run_subagent",
            "run_command",
            "browser_subagent",
            "unknown",
        ] {
            assert_eq!(
                verdict("pre-tool", call(name).as_bytes(), || panic!(
                    "hashed sources"
                )),
                None,
                "{name}"
            );
        }
        for name in ["list_dir", "grep_search", "find_by_name"] {
            assert_eq!(
                verdict("pre-tool", call(name).as_bytes(), || true),
                Some(ALLOW),
                "{name}"
            );
            assert_eq!(verdict("pre-tool", call(name).as_bytes(), || false), None);
        }
    }
}
