//! owner: Pure Bash syntax scanning, operator validation, FD-duplication stripping, segment splitting, and wrapper dispatch for PreToolUse.
//! allowed imports: serde_json and private pretool_bash_wrapper_policy submodule.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, claude_bash_syntax, and PreToolUse Bash syntax parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "pretool_bash_wrapper_policy.rs"]
mod pretool_bash_wrapper_policy;

use pretool_bash_wrapper_policy::PretoolBashWrapperPolicy;
use serde_json::{json, Map, Value};

const MAX_TOKENS: usize = 512;
const SHELL_PUNCTUATION: &[&str] = &[";", "&", "&&", "|", "||", ">", ">>", "<", "<<"];
const BLOCK_OPENING_KEYWORDS: &[&str] = &[
    "!", "do", "elif", "else", "if", "then", "until", "while", "{",
];
const BLOCK_TERMINATORS: &[&str] = &["done", "esac", "fi", "}"];

pub(super) struct PretoolBashSyntaxPolicy;

impl PretoolBashSyntaxPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "pretool-bash-syntax-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "text_scan" if obj.len() == 2 => Self::text_scan(obj),
            "unmodelled_operator" if obj.len() == 2 => Self::unmodelled_operator(obj),
            "without_fd_duplications" if obj.len() == 2 => Self::without_fd_duplications(obj),
            "command_segments" if obj.len() == 2 => Self::command_segments(obj),
            "shell_keyword_command" if obj.len() == 2 => Self::shell_keyword_command(obj),
            "command_behind_wrappers" if obj.len() == 2 => {
                let tokens = Self::str_vec(obj.get("tokens")?)?;
                Some(PretoolBashWrapperPolicy::command_behind_wrappers(&tokens))
            }
            "shell_c_payload" if obj.len() == 3 => {
                let tokens = Self::str_vec(obj.get("tokens")?)?;
                let index = usize::try_from(obj.get("index")?.as_u64()?).ok()?;
                Some(PretoolBashWrapperPolicy::shell_c_payload(&tokens, index))
            }
            _ => None,
        }
    }

    fn text_scan(obj: &Map<String, Value>) -> Option<Value> {
        let command = obj.get("command")?.as_str()?;
        let masked = Self::single_quote_masked(command);
        let computes = masked.contains("$(")
            || masked.contains('`')
            || masked.contains("<(")
            || masked.contains(">(")
            || masked.contains("=(");
        let unresolvable =
            masked.contains("$(") || masked.contains('`') || Self::has_non_plain_brace(&masked);
        let comment = Self::starts_comment(command);
        Some(json!({
            "masked": masked,
            "computes_text": computes,
            "has_unresolvable_expansion": unresolvable,
            "starts_comment": comment,
        }))
    }

    fn single_quote_masked(command: &str) -> String {
        let chars: Vec<char> = command.chars().collect();
        let mut masked = chars.clone();
        let mut quote = '\0';
        let mut index = 0;
        while index < chars.len() {
            let ch = chars[index];
            if quote != '\'' && ch == '\\' && index + 1 < chars.len() {
                if chars[index + 1] != '\n' {
                    masked[index + 1] = 'x';
                }
                index += 2;
                continue;
            }
            if quote == '\'' {
                if ch == '\'' {
                    quote = '\0';
                } else {
                    masked[index] = 'x';
                }
            } else if quote == '"' {
                if ch == '"' {
                    quote = '\0';
                }
            } else if ch == '\'' || ch == '"' {
                quote = ch;
            }
            index += 1;
        }
        masked.into_iter().collect()
    }

    fn starts_comment(line: &str) -> bool {
        let chars: Vec<char> = line.chars().collect();
        let (mut quote, mut index, mut previous) = ('\0', 0, ' ');
        while index < chars.len() {
            let ch = chars[index];
            if quote != '\'' && ch == '\\' {
                index += 2;
                previous = 'x';
                continue;
            }
            if quote != '\0' {
                if ch == quote {
                    quote = '\0';
                }
            } else if ch == '\'' || ch == '"' {
                quote = ch;
            } else if ch == '#' && " \t\n;&|<>()".contains(previous) {
                return true;
            }
            previous = ch;
            index += 1;
        }
        false
    }

    fn has_non_plain_brace(masked: &str) -> bool {
        let mut rest = masked;
        while let Some(pos) = rest.find("${") {
            let after = &rest[pos + 2..];
            let Some(end) = after.find('}') else {
                break;
            };
            if !PretoolBashWrapperPolicy::valid_env_name(&after[..end]) {
                return true;
            }
            rest = &after[end + 1..];
        }
        false
    }

    fn unmodelled_operator(obj: &Map<String, Value>) -> Option<Value> {
        let tokens = Self::str_vec(obj.get("tokens")?)?;
        let mut index = 0;
        while index < tokens.len() {
            let token = &tokens[index];
            if matches!(token.as_str(), ">&" | "<&") {
                let Some(operand) = tokens.get(index + 1) else {
                    return Some(json!({"unmodelled": true}));
                };
                if !operand.is_ascii() {
                    return None;
                }
                if !Self::is_fd_operand(operand) {
                    return Some(json!({"unmodelled": true}));
                }
                index += 2;
                continue;
            }
            if !token.is_empty()
                && token.bytes().all(|b| b";&|<>".contains(&b))
                && !SHELL_PUNCTUATION.contains(&token.as_str())
            {
                return Some(json!({"unmodelled": true}));
            }
            index += 1;
        }
        Some(json!({"unmodelled": false}))
    }

    fn without_fd_duplications(obj: &Map<String, Value>) -> Option<Value> {
        let tokens = Self::str_vec(obj.get("tokens")?)?;
        let mut kept: Vec<String> = Vec::with_capacity(tokens.len());
        let mut index = 0;
        while index < tokens.len() {
            let tok = &tokens[index];
            if index + 2 < tokens.len() && matches!(tokens[index + 1].as_str(), ">&" | "<&") {
                let operand = &tokens[index + 2];
                if !tok.is_ascii() || !operand.is_ascii() {
                    return None;
                }
                if !tok.is_empty()
                    && tok.bytes().all(|b| b.is_ascii_digit())
                    && Self::is_fd_operand(operand)
                {
                    index += 3;
                    continue;
                }
            }
            kept.push(tok.clone());
            index += 1;
        }
        Some(json!({"tokens": kept}))
    }

    fn command_segments(obj: &Map<String, Value>) -> Option<Value> {
        let tokens = Self::str_vec(obj.get("tokens")?)?;
        let mut segments: Vec<Vec<String>> = Vec::new();
        let mut current: Vec<String> = Vec::new();
        let mut index = 0;
        while index < tokens.len() {
            let token = &tokens[index];
            if matches!(token.as_str(), ">" | ">>" | "<" | "<<") {
                let operand = tokens.get(index + 1).map(String::as_str);
                if !matches!(token.as_str(), "<" | "<<") && operand != Some("/dev/null") {
                    return Some(json!({"segments": Value::Null}));
                }
                index += 2;
                continue;
            }
            if SHELL_PUNCTUATION.contains(&token.as_str()) {
                segments.push(std::mem::take(&mut current));
                index += 1;
                continue;
            }
            current.push(token.clone());
            index += 1;
        }
        segments.push(current);
        if segments.iter().all(|s| !s.is_empty()) {
            Some(json!({"segments": segments}))
        } else {
            Some(json!({"segments": Value::Null}))
        }
    }

    fn shell_keyword_command(obj: &Map<String, Value>) -> Option<Value> {
        let tokens = Self::str_vec(obj.get("tokens")?)?;
        let mut keywords = 0;
        while keywords < tokens.len() && BLOCK_OPENING_KEYWORDS.contains(&tokens[keywords].as_str())
        {
            keywords += 1;
        }
        let cmd = &tokens[keywords..];
        if cmd.is_empty()
            || matches!(cmd[0].as_str(), "for" | "select")
            || (cmd.len() == 1 && BLOCK_TERMINATORS.contains(&cmd[0].as_str()))
        {
            Some(json!({"command": Value::Null}))
        } else {
            Some(json!({"command": cmd}))
        }
    }

    fn is_fd_operand(operand: &str) -> bool {
        operand == "-" || (!operand.is_empty() && operand.bytes().all(|b| b.is_ascii_digit()))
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
#[path = "pretool_bash_syntax_policy_tests.rs"]
mod tests;
