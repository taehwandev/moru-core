//! owner: durable AGY callback input, governed tool translation and terminal advisory verdicts;
//! allowed imports: source guard, Python JSON semantics, serde_json, exact replay and std;
//! forbidden imports: tool execution, state writes, permission or workflow policy;
//! callers/tests: stable launcher agy-hook and generated callback conformance;
//! verification: bytes, no-Python read decisions and complete compatibility replay.
use crate::{
    agy_skill_read::AgySkillRead,
    callback_replay::CallbackReplay,
    pretool_guard::CallbackGuard,
    python_json::{Number, ParseOutcome, PythonJson, Value},
    python_text::PythonText,
};
use std::{
    ffi::OsString,
    io::{self, Read, Write},
    path::Path,
};

const MAX_INPUT: u64 = 128 * 1024;
const ALLOW: &[u8] = b"{\"decision\": \"allow\"}\n";
const EMPTY: &[u8] = b"{}\n";

pub(crate) struct AgyHookProcess;

impl AgyHookProcess {
    /// Only selectors cross the probe boundary. The adapter binds the original
    /// command or path and still runs every applicable worker and permission gate.
    pub(crate) fn pretool_plan(payload: &serde_json::Value) -> Option<serde_json::Value> {
        let fields = payload.as_object()?;
        if fields.len() != 3 {
            return None;
        }
        let tool = governed_tool(fields.get("name")?.as_str()?)?;
        let daemon = fields.get("daemon")?.as_bool()?;
        let has_path = fields.get("has_path")?.as_bool()?;
        let (source, field) = match tool {
            "Bash" => ("CommandLine", "command"),
            _ if has_path => ("Path", "file_path"),
            _ => ("TargetFile", "file_path"),
        };
        Some(serde_json::json!({
            "tool": tool, "source": source, "field": field,
            "background": tool == "Bash" && daemon
        }))
    }

    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        let [_, event] = args else {
            crate::exec_python(launcher, args)
        };
        let Some(event @ ("pre-tool" | "pre-invocation" | "stop")) = event.to_str() else {
            crate::exec_python(launcher, args)
        };
        if CallbackGuard::root(launcher, "agy-hook").is_none() {
            crate::exec_python(launcher, args)
        }
        let mut stdin = io::stdin().lock();
        let mut prefix = Vec::new();
        let failed = (&mut stdin)
            .take(MAX_INPUT + 1)
            .read_to_end(&mut prefix)
            .is_err();
        let output = if failed {
            Some(fail_open(event))
        } else if prefix.len() as u64 <= MAX_INPUT {
            verdict(event, &prefix)
        } else {
            None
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

fn fail_open(event: &str) -> &'static [u8] {
    if event == "pre-tool" {
        ALLOW
    } else {
        EMPTY
    }
}

fn verdict(event: &str, raw: &[u8]) -> Option<&'static [u8]> {
    let text = std::str::from_utf8(raw).ok()?;
    if text.trim_matches(PythonText::whitespace).is_empty() {
        return (event == "pre-tool").then_some(ALLOW);
    }
    match PythonJson::parse_outcome(text) {
        ParseOutcome::Invalid if !PythonJson::integer_conversion_failed(text) => {
            Some(fail_open(event))
        }
        ParseOutcome::Value(payload) if event == "pre-tool" && no_tool_policy(&payload)? => {
            Some(ALLOW)
        }
        _ => None,
    }
}

fn governed_tool(name: &str) -> Option<&'static str> {
    match name {
        "run_command" => Some("Bash"),
        "write_file" => Some("Write"),
        "edit_file" => Some("Edit"),
        _ => None,
    }
}

fn no_tool_policy(payload: &Value) -> Option<bool> {
    let Some(call) = payload.get("toolCall") else {
        return Some(true);
    };
    let name = match call.get("name") {
        Some(value) if PythonJson::truthy(value) => value.as_str()?,
        _ => "",
    };
    match name {
        // invoke_subagent/run_subagent: Python's hidden-worker rule (moru_visible_workers) decides.
        "invoke_subagent" | "run_subagent" => Some(false),
        name if governed_tool(name).is_some() => Some(false),
        "read_file" | "view_file" => {
            let args = call.get("args").unwrap_or(&Value::Null);
            let path = ["Path", "AbsolutePath"]
                .into_iter()
                .filter_map(|name| args.get(name))
                .find(|value| PythonJson::truthy(value));
            let path = match path {
                Some(value) => value.as_str()?,
                None => "",
            };
            if needs_asset_check(path) {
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
        _ => Some(true),
    }
}

fn needs_asset_check(raw: &str) -> bool {
    // Only the asset check strips whitespace. Keep the original path for skill notices.
    let path = Path::new(raw.trim_matches(PythonText::whitespace));
    if path == Path::new(".") {
        // Resolving "." against the workspace can change the suffix.
        return true;
    }
    // Replay candidates for agy_hook_adapter.binary_read_denial, including its header checks.
    const EXTENSIONS: &[&str] = &[
        "glb", "blend", "fbx", "usdz", "usd", "stl", "3ds", "pyc", "pyo", "so", "dylib", "dll",
        "exe", "o", "a", "wasm", "bin", "zip", "tar", "gz", "tgz", "bz2", "xz", "7z", "jar",
        "class", "ttf", "otf", "woff", "woff2", "sqlite", "sqlite3", "db", "icns", "ico", "png",
        "jpg", "jpeg", "gif", "webp", "pdf", "wav", "mp3", "mp4", "mov", "webm", "ogg", "flac",
        "m4a",
    ];
    path.extension()
        .and_then(|ext| ext.to_str())
        .is_some_and(|ext| EXTENSIONS.iter().any(|item| ext.eq_ignore_ascii_case(item)))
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

    #[test]
    fn governed_tools_replay_and_select_only_their_own_inputs() {
        use serde_json::json;
        for (name, path, tool, source, field) in [
            ("run_command", false, "Bash", "CommandLine", "command"),
            ("write_file", true, "Write", "Path", "file_path"),
            ("edit_file", false, "Edit", "TargetFile", "file_path"),
        ] {
            assert!(verdict("pre-tool", call(name).as_bytes()).is_none());
            let args = json!({"name":name,"daemon":true,"has_path":path});
            assert_eq!(
                super::AgyHookProcess::pretool_plan(&args),
                Some(
                    json!({"tool":tool,"source":source,"field":field,"background":tool == "Bash"})
                )
            );
        }
        for name in ["invoke_subagent", "read_file", "unknown"] {
            let args = json!({"name":name,"daemon":false,"has_path":false});
            assert!(super::AgyHookProcess::pretool_plan(&args).is_none());
        }
    }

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
                assert_eq!(verdict("pre-tool", raw.as_bytes()), expected, "{raw}");
            }
        }
    }

    #[test]
    fn native_subagents_reach_the_python_hidden_worker_rule() {
        for name in ["invoke_subagent", "run_subagent", "run_command"] {
            assert_eq!(verdict("pre-tool", call(name).as_bytes()), None, "{name}");
        }
        for name in ["browser_subagent", "list_dir"] {
            assert_eq!(
                verdict("pre-tool", call(name).as_bytes()),
                Some(ALLOW),
                "{name}"
            );
        }
    }
}
