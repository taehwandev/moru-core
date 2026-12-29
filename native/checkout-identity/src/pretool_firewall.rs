//! owner: opt-in standalone scope firewall; allowed imports: local guards, std, serde_json;
//! forbidden imports: mutations, shell evaluation; callers/tests: launcher, pretool queries and edits;
//! verification: test_native_pretool_firewall and generated pretool parity.
use crate::{
    callback_replay::CallbackReplay, discovery_fs::DiscoveryFs, pretool_guard::CallbackGuard,
    python_text::PythonText, statusline::Renderer,
};
use serde_json::Value;
use std::{
    env,
    ffi::OsString,
    io::{self, Read},
    path::Path,
};

const SAFE: [&str; 6] = [
    "example", "sample", "template", "dist", "defaults", "schema",
];

pub(crate) struct Firewall;

impl Firewall {
    pub(crate) fn enabled() -> bool {
        env::var_os("MORU_SCOPE_FIREWALL").is_some_and(|v| v == "1")
    }

    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        if args.len() != 1
            || CallbackGuard::root(launcher, "claude-pretool-scope-firewall").is_none()
        {
            crate::exec_python(launcher, args);
        }
        if !Self::enabled() {
            return 0;
        }
        let mut raw = Vec::new();
        if io::stdin().read_to_end(&mut raw).is_err() {
            return CallbackReplay::python(launcher, args, &raw);
        }
        match decide(&raw) {
            None => return CallbackReplay::python(launcher, args, &raw),
            Some(Some(reason)) => println!(
                r#"{{"hookSpecificOutput": {{"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": {}}}}}"#,
                Value::String(reason)
            ),
            Some(None) => {}
        }
        0
    }

    pub(crate) fn file_denial(root: &Path, target: &str, write: bool) -> Option<Option<String>> {
        if target.contains('\0') {
            return Some(Some("Empty or invalid target path".into()));
        }
        let root = DiscoveryFs::resolve_allow_missing(root)?;
        let path = DiscoveryFs::resolve_allow_missing(&root.join(target))?;
        if !write {
            let rules = setting("MORU_RULES_ROOT")?;
            if !rules.is_empty()
                && path
                    .strip_prefix(DiscoveryFs::resolve_allow_missing(Path::new(&rules))?)
                    .is_ok_and(|p| !secret_file(p))
            {
                return Some(None);
            }
        }
        let Ok(relative) = path.strip_prefix(root) else {
            return Some(Some(format!("Path escapes bound project root: {target}")));
        };
        let rel = match relative.to_str()? {
            "" => ".",
            s => s,
        };
        let reason = if secret_file(relative) {
            "Access to secret env file is blocked by scope firewall"
        } else if write && scope("MORU_FORBIDDEN_SCOPE", rel, false)? {
            "Write targets forbidden_scope"
        } else if write && !scope("MORU_OWNED_SCOPE", rel, true)? {
            "Write falls outside worker owned_scope"
        } else {
            return Some(None);
        };
        Some(Some(format!("{reason}: {rel}")))
    }

    pub(crate) fn secret_command(command: &str) -> bool {
        let delimiter = |c| matches!(c, '\'' | '"') || PythonText::whitespace(c);
        command.match_indices(".env").any(|(i, _)| {
            if command[..i]
                .chars()
                .next_back()
                .is_some_and(|c| c != '/' && !delimiter(c))
            {
                return false;
            }
            let tail = &command[i + 4..];
            let Some(suffix) = tail.strip_prefix('.') else {
                return tail.chars().next().is_none_or(delimiter);
            };
            if SAFE.iter().any(|safe| {
                suffix
                    .strip_prefix(safe)
                    .is_some_and(|rest| !rest.chars().next().is_some_and(PythonText::word))
            }) {
                return false;
            }
            let rest = suffix.trim_start_matches(|c: char| {
                c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-')
            });
            rest.len() < suffix.len() && rest.chars().next().is_none_or(delimiter)
        })
    }
}

// Outer None means replay, inner None means a proven silent allow.
fn decide(raw: &[u8]) -> Option<Option<String>> {
    let text = std::str::from_utf8(raw).ok()?;
    let payload = match serde_json::from_str::<Value>(text) {
        Ok(Value::Object(obj)) => obj,
        Ok(_) => {
            return Some(Some(
                "Scope firewall fail-closed: non-object PreToolUse payload".into(),
            ))
        }
        // Python also accepts nonfinite numbers and unpaired escaped surrogates.
        Err(e)
            if ["NaN", "Infinity", "\\u"].iter().any(|s| text.contains(s))
                || e.to_string().starts_with("recursion limit")
                || e.to_string().starts_with("number out of range") =>
        {
            return None
        }
        Err(e) if e.is_eof() || e.is_syntax() => {
            return Some(Some(
                "Scope firewall fail-closed: malformed PreToolUse JSON payload".into(),
            ))
        }
        Err(_) => return None,
    };
    let Some(input) = payload.get("tool_input").and_then(Value::as_object) else {
        return Some(None);
    };
    let write = match payload.get("tool_name").and_then(Value::as_str) {
        Some("Bash") => {
            let cmd = match input.get("command") {
                None | Some(Value::Null) => return Some(None),
                Some(v) => v.as_str()?,
            };
            return Some(
                Firewall::secret_command(cmd)
                    .then(|| "Bash command references a secret .env file".into()),
            );
        }
        Some("Write" | "Edit" | "MultiEdit" | "NotebookEdit") => true,
        Some("Read" | "Grep" | "Glob") => false,
        _ => return Some(None),
    };
    for key in ["file_path", "path"] {
        if let Some(v) = input.get(key).filter(|v| !v.is_null()) {
            let target = v.as_str()?;
            if !target.is_empty() {
                return Firewall::file_denial(
                    Path::new(&setting("MORU_PROJECT_ROOT")?),
                    target,
                    write,
                );
            }
        }
    }
    Some(None)
}

fn setting(key: &str) -> Option<String> {
    env::var_os(key).unwrap_or_default().into_string().ok()
}

fn secret_file(path: &Path) -> bool {
    let name = PythonText::lowercase(path.file_name().and_then(|n| n.to_str()).unwrap_or(""));
    name == ".env"
        || (name.starts_with(".env.") && !SAFE.contains(&name.rsplit('.').next().unwrap()))
}

fn scope(key: &str, rel: &str, mut empty: bool) -> Option<bool> {
    for raw in setting(key)?
        .split(',')
        .map(Renderer::strip)
        .filter(|p| !p.is_empty())
    {
        empty = false;
        let pat = raw.trim_start_matches("./").trim_start_matches('/');
        if !pat.is_empty()
            && (rel == pat
                || rel
                    .strip_prefix(pat.trim_end_matches('/'))
                    .is_some_and(|s| s.starts_with('/'))
                || glob(rel, pat)?)
        {
            return Some(true);
        }
    }
    Some(empty)
}

// Python fnmatch is case sensitive on Unix. A star may consume separators.
// Backtrack only to the latest star and operate on scalar values, not bytes.
fn glob(rel: &str, pattern: &str) -> Option<bool> {
    let text: Vec<_> = rel.chars().collect();
    let pattern: Vec<_> = pattern.chars().collect();
    let (mut i, mut p) = (0, pattern.as_slice());
    let mut retry = None;
    while i < text.len() {
        match p {
            ['*', rest @ ..] => {
                retry = Some((i, rest));
                p = rest;
                continue;
            }
            ['[', rest @ ..] => {
                let (hit, tail) = class(text[i], rest)?;
                if hit {
                    i += 1;
                    p = tail;
                    continue;
                }
            }
            [c, rest @ ..] if *c == '?' || *c == text[i] => {
                i += 1;
                p = rest;
                continue;
            }
            _ => {}
        }
        let Some((start, rest)) = retry else {
            return Some(false);
        };
        i = start + 1;
        p = rest;
        retry = Some((i, rest));
    }
    Some(p.iter().all(|c| *c == '*'))
}

fn class(ch: char, raw: &[char]) -> Option<(bool, &[char])> {
    let negate = raw.starts_with(&['!']);
    let body = &raw[usize::from(negate)..];
    let skip = usize::from(body.starts_with(&[']']));
    let Some(end) = body[skip..].iter().position(|c| *c == ']') else {
        return Some((ch == '[', raw));
    };
    let (mut members, tail) = body.split_at(end + skip);
    let mut hit = false;
    while !members.is_empty() {
        if let [lo, '-', hi, rest @ ..] = members {
            if lo > hi {
                return None;
            }
            hit |= (*lo..=*hi).contains(&ch);
            members = rest;
        } else {
            hit |= members[0] == ch;
            members = &members[1..];
        }
    }
    Some((hit != negate, &tail[1..]))
}
