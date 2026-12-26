//! owner: Pure Bash read-only env stripping, builtin command dispatch, pending-publication parsing, and Git message-index scanning for PreToolUse.
//! allowed imports: serde_json and private pretool_bash_builtins_policy submodule.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, claude_bash_readonly, and PreToolUse Bash read-only parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "pretool_bash_builtins_policy.rs"]
mod pretool_bash_builtins_policy;

use pretool_bash_builtins_policy::PretoolBashBuiltinsPolicy;
use serde_json::{json, Map, Value};

const MAX_TOKENS: usize = 512;

const INERT_ENV_ASSIGNMENTS: &[&str] = &[
    "CLICOLOR",
    "CLICOLOR_FORCE",
    "COLUMNS",
    "GREP_COLOR",
    "GREP_COLORS",
    "LANG",
    "LANGUAGE",
    "LINES",
    "NO_COLOR",
    "TERM",
    "TZ",
    "CLAUDE_CODE_SESSION_ID",
    "MORU_ALLOW_MAIN_CHECKOUT_EDIT",
    "MORU_CLAUDE_GATE",
    "MORU_CODEX_GATE",
    "MORU_HOOK_SOFT_FAIL",
];

pub(super) struct PretoolBashReadonlyPolicy;

impl PretoolBashReadonlyPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "pretool-bash-readonly-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "strip_env" if obj.len() == 3 => Self::strip_env(obj),
            "classify_builtin_command" if obj.len() == 3 => {
                let exe = obj.get("executable")?.as_str()?;
                let args = Self::str_vec(obj.get("args")?)?;
                let kind = PretoolBashBuiltinsPolicy::classify(exe, &args)?;
                Some(json!({"kind": kind}))
            }
            "pending_publication_kind" if obj.len() == 2 => {
                let args = Self::str_vec(obj.get("arguments")?)?;
                let out = PretoolBashBuiltinsPolicy::pending_publication_kind(&args);
                Some(json!({"kind": out}))
            }
            "message_value_indices" if obj.len() == 5 => Self::message_value_indices(obj),
            _ => None,
        }
    }

    fn strip_env(obj: &Map<String, Value>) -> Option<Value> {
        let mode = obj.get("mode")?.as_str()?;
        let tokens = Self::str_vec(obj.get("tokens")?)?;
        let out = match mode {
            "assignments" => Self::strip_assignments(&tokens).map(|s| s.to_vec()),
            "wrapper" => Self::strip_wrapper(&tokens),
            _ => return None,
        };
        Some(json!({"command": out}))
    }

    fn strip_assignments(tokens: &[String]) -> Option<&[String]> {
        let mut index = 0;
        while index < tokens.len() && Self::is_full_assignment(&tokens[index]) {
            let name = tokens[index].split('=').next().unwrap_or("");
            if !INERT_ENV_ASSIGNMENTS.contains(&name) && !name.starts_with("LC_") {
                return None;
            }
            index += 1;
        }
        Some(&tokens[index..])
    }

    fn strip_wrapper(tokens: &[String]) -> Option<Vec<String>> {
        let mut cmd: &[String] = tokens;
        for _ in 0..=tokens.len() {
            if cmd.is_empty() || Self::posix_basename(&cmd[0]) != "env" {
                return Some(cmd.to_vec());
            }
            let mut idx = 1;
            while idx < cmd.len() && cmd[idx].starts_with('-') {
                let tok = &cmd[idx];
                if tok == "--" {
                    idx += 1;
                    break;
                }
                let opt = tok.split('=').next().unwrap_or(tok.as_str());
                if matches!(opt, "-v" | "--debug") {
                    idx += 1;
                } else {
                    return None;
                }
            }
            cmd = Self::strip_assignments(&cmd[idx..])?;
        }
        None
    }

    fn message_value_indices(obj: &Map<String, Value>) -> Option<Value> {
        let tokens = Self::str_vec(obj.get("tokens")?)?;
        let offset = usize::try_from(obj.get("offset")?.as_u64()?).ok()?;
        let start = usize::try_from(obj.get("start")?.as_u64()?).ok()?;
        let sub = obj.get("subcommand")?.as_str()?;
        let (bundle_flags, short_vals, long_vals): (&str, &str, &[&str]) = match sub {
            "commit" => (
                "aqvsnepioz",
                "FCct",
                &[
                    "--file",
                    "--reuse-message",
                    "--reedit-message",
                    "--fixup",
                    "--squash",
                    "--author",
                    "--date",
                    "--template",
                    "--cleanup",
                    "--trailer",
                    "--pathspec-from-file",
                ],
            ),
            "commit-tree" => ("", "pF", &[]),
            "tag" => (
                "asfdvlei",
                "uF",
                &[
                    "--local-user",
                    "--file",
                    "--cleanup",
                    "--format",
                    "--sort",
                    "--contains",
                    "--no-contains",
                    "--merged",
                    "--no-merged",
                    "--points-at",
                    "--trailer",
                ],
            ),
            "merge" => (
                "",
                "sXF",
                &[
                    "--strategy",
                    "--strategy-option",
                    "--file",
                    "--into-name",
                    "--cleanup",
                ],
            ),
            "stash" => ("", "", &["--pathspec-from-file"]),
            "notes" => (
                "",
                "FCc",
                &["--ref", "--file", "--reuse-message", "--reedit-message"],
            ),
            _ => return None,
        };
        let mut found: Vec<usize> = Vec::new();
        let mut index = start;
        while index < tokens.len() {
            let tok = &tokens[index];
            if tok == "--" {
                break;
            }
            if matches!(tok.as_str(), "-m" | "--message") {
                if index + 1 < tokens.len() {
                    found.push(offset + index + 1);
                }
                index += 2;
                continue;
            }
            if tok.starts_with("--message=") {
                found.push(offset + index);
            } else if tok.starts_with("--") {
                if !tok.contains('=') && long_vals.iter().any(|o| o.starts_with(tok.as_str())) {
                    index += 2;
                    continue;
                }
            } else if tok.starts_with('-') {
                let step = Self::short_bundle_step(&tok[1..], bundle_flags, short_vals);
                if step == "message_here" {
                    found.push(offset + index);
                } else if step == "message_next" {
                    if index + 1 < tokens.len() {
                        found.push(offset + index + 1);
                    }
                    index += 2;
                    continue;
                } else if step == "value_next" {
                    index += 2;
                    continue;
                }
            }
            index += 1;
        }
        Some(json!({"indices": found}))
    }

    fn short_bundle_step(letters: &str, bundle_flags: &str, short_vals: &str) -> &'static str {
        let chars: Vec<char> = letters.chars().collect();
        for (pos, &ch) in chars.iter().enumerate() {
            let last = pos + 1 == chars.len();
            if ch == 'm' {
                return if last { "message_next" } else { "message_here" };
            }
            if short_vals.contains(ch) {
                return if last { "value_next" } else { "value_here" };
            }
            if !bundle_flags.contains(ch) {
                return "unknown";
            }
        }
        "flags"
    }

    fn is_full_assignment(token: &str) -> bool {
        if token.contains('\n') {
            return false;
        }
        token.split_once('=').map_or(false, |(name, _)| {
            let b = name.as_bytes();
            !b.is_empty()
                && (b[0].is_ascii_alphabetic() || b[0] == b'_')
                && b[1..]
                    .iter()
                    .all(|&c| c.is_ascii_alphanumeric() || c == b'_')
        })
    }

    fn posix_basename(path: &str) -> &str {
        let trimmed = path.trim_end_matches('/');
        if trimmed.is_empty() {
            ""
        } else {
            trimmed.rsplit('/').next().unwrap_or("")
        }
    }

    fn str_vec(v: &Value) -> Option<Vec<String>> {
        let arr = v.as_array()?;
        if arr.len() > MAX_TOKENS {
            return None;
        }
        arr.iter()
            .map(|item| item.as_str().map(str::to_owned))
            .collect()
    }
}

#[cfg(test)]
#[path = "pretool_bash_readonly_policy_tests.rs"]
mod tests;
