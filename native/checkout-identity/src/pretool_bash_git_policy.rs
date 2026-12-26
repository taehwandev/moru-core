//! owner: Pure Git subcommand extraction and read-only/bootstrap/mutating command classification for PreToolUse.
//! allowed imports: serde_json and private pretool_bash_git_rules submodule.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, claude_bash_git, and PreToolUse Bash/Git parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "pretool_bash_git_rules.rs"]
mod pretool_bash_git_rules;

use pretool_bash_git_rules::{
    PretoolBashGitRules, GIT_EXTRA_FLAG_OPTIONS, GIT_INFO_OPTIONS, GIT_SAFE_FLAG_OPTIONS,
    GIT_SAFE_VALUE_OPTIONS, GIT_VALUE_OPTIONS,
};
use serde_json::{json, Map, Value};

const MAX_TOKENS: usize = 512;
const BRANCH_READ_ONLY_OPTIONS: &[&str] = &[
    "-a",
    "-r",
    "-v",
    "-vv",
    "--contains",
    "--list",
    "--merged",
    "--no-merged",
    "--show-current",
];

pub(super) struct PretoolBashGitPolicy;

impl PretoolBashGitPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "pretool-bash-git-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "git_subcommand" if obj.len() == 2 => Self::git_subcommand(obj),
            "git_command_kind" if obj.len() == 2 => Self::git_command_kind(obj),
            _ => None,
        }
    }

    fn git_subcommand(obj: &Map<String, Value>) -> Option<Value> {
        let tokens = Self::str_vec(obj.get("tokens")?)?;
        let rest = if tokens.is_empty() {
            &[][..]
        } else {
            &tokens[1..]
        };
        let mut index = 0;
        while index < rest.len() {
            let token = &rest[index];
            let name = token.split('=').next().unwrap_or(token.as_str());
            if GIT_VALUE_OPTIONS.contains(&name) {
                index += if token.contains('=') { 1 } else { 2 };
                continue;
            }
            if !token.starts_with('-') {
                return Some(json!({
                    "subcommand": token,
                    "arguments": &rest[index + 1..],
                }));
            }
            if GIT_SAFE_FLAG_OPTIONS.contains(&name) || GIT_EXTRA_FLAG_OPTIONS.contains(&name) {
                index += 1;
                continue;
            }
            return Some(json!({"subcommand": Value::Null, "arguments": []}));
        }
        Some(json!({"subcommand": "", "arguments": []}))
    }

    fn git_command_kind(obj: &Map<String, Value>) -> Option<Value> {
        let tokens = Self::str_vec(obj.get("tokens")?)?;
        let mut index = 1;
        while index < tokens.len() && tokens[index].starts_with('-') {
            let option = &tokens[index];
            if GIT_INFO_OPTIONS.contains(&option.as_str()) {
                return Some(json!({"kind": "read_only"}));
            }
            let name = option.split('=').next().unwrap_or(option.as_str());
            if GIT_SAFE_VALUE_OPTIONS.contains(&name) {
                index += if option.contains('=') { 1 } else { 2 };
                continue;
            }
            if GIT_SAFE_FLAG_OPTIONS.contains(&name) {
                index += 1;
                continue;
            }
            return Some(json!({"kind": "mutating"}));
        }
        if index >= tokens.len() {
            return Some(json!({"kind": "read_only"}));
        }
        let command = tokens[index].as_str();
        let args = &tokens[index + 1..];
        if args
            .iter()
            .any(|arg| PretoolBashGitRules::names_unsafe_git_option(arg) || arg.starts_with("-O"))
        {
            return Some(json!({"kind": "mutating"}));
        }
        let branch_ro = command == "branch" && Self::branch_args_read_only(args);
        let kind = PretoolBashGitRules::classify_subcommand(command, args, branch_ro);
        Some(json!({"kind": kind}))
    }

    fn branch_args_read_only(arguments: &[String]) -> bool {
        if arguments.is_empty() {
            return true;
        }
        let value_opts = ["--contains", "--merged", "--no-merged"];
        let display_opts = ["--sort", "--format", "--color", "--no-color", "--no-column"];
        let explicit_listing = arguments.iter().any(|word| {
            let name = word.split('=').next().unwrap_or(word.as_str());
            value_opts.contains(&name)
                || name == "--list"
                || (word.starts_with('-')
                    && word[1..].chars().all(|c| matches!(c, 'a' | 'r' | 'v'))
                    && word[1..].chars().any(|c| matches!(c, 'a' | 'r')))
        });
        let (mut listing_mode, mut displayed, mut index) = (false, false, 0);
        while index < arguments.len() {
            let arg = &arguments[index];
            let name = arg.split('=').next().unwrap_or(arg.as_str());
            if display_opts.contains(&name) {
                displayed = true;
                index += 1;
                if matches!(name, "--sort" | "--format") && !arg.contains('=') {
                    index += 1;
                }
            } else if name == "--list" {
                listing_mode = true;
                index += 1;
            } else if value_opts.contains(&name) {
                listing_mode = true;
                index += 1;
                if !arg.contains('=')
                    && index < arguments.len()
                    && !arguments[index].starts_with('-')
                {
                    index += 1;
                }
            } else if BRANCH_READ_ONLY_OPTIONS.contains(&arg.as_str())
                || (arg.len() > 1
                    && arg.starts_with('-')
                    && arg[1..].chars().all(|c| matches!(c, 'a' | 'r' | 'v')))
            {
                listing_mode = true;
                index += 1;
            } else if explicit_listing && !arg.starts_with('-') {
                index += 1;
            } else {
                return false;
            }
        }
        listing_mode || displayed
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
#[path = "pretool_bash_git_policy_tests.rs"]
mod tests;
