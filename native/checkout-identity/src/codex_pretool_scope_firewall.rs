//! owner: opt-in PreToolUse repo containment, secret .env blocking, and owned/forbidden write-scope firewall.
//! allowed imports: serde_json and crate::text::Text.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: codex_pretool_policy, claude_pretool_scope_firewall, and PreToolUse parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::text::Text;
use serde_json::{json, Value};

const MAX_LIST: usize = 256;
const SAFE_ENV_SUFFIXES: &[&str] = &[
    ".example",
    ".sample",
    ".template",
    ".dist",
    ".defaults",
    ".schema",
];

pub(super) struct CodexPretoolScopeFirewall;

impl CodexPretoolScopeFirewall {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 6 {
            return None;
        }
        let tool = obj.get("tool_name")?.as_str()?;
        let target = obj.get("target_path")?.as_str()?;
        let rel = Self::opt_str(obj.get("rel_posix")?)?;
        let rules_rel = Self::opt_str(obj.get("rules_rel_posix")?)?;
        let owned = Self::str_vec(obj.get("owned_scope")?)?;
        let forbidden = Self::str_vec(obj.get("forbidden_scope")?)?;
        if tool == "Bash" {
            return if Self::bash_mentions_secret_env(target) {
                Some(json!({
                    "allowed": false,
                    "code": "secret_env_blocked",
                    "reason": "Bash command references a secret .env file",
                }))
            } else {
                Some(json!({
                    "allowed": true,
                    "code": "ok",
                    "reason": "Bash command allowed",
                }))
            };
        }
        if target.is_empty() || target.contains('\0') {
            return Some(json!({
                "allowed": false,
                "code": "invalid_path",
                "reason": "Empty or invalid target path",
            }));
        }
        if matches!(tool, "Read" | "Grep" | "Glob") {
            if let Some(rr) = rules_rel {
                if !Self::is_secret_env(rr) {
                    return Some(json!({
                        "allowed": true,
                        "code": "ok_rules_read",
                        "reason": "Allowed Moru rules read",
                        "relative_path": rr,
                    }));
                }
            }
        }
        let Some(rel_posix) = rel else {
            return Some(json!({
                "allowed": false,
                "code": "outside_repo",
                "reason": format!("Path escapes bound project root: {target}"),
            }));
        };
        if Self::is_secret_env(rel_posix) {
            return Some(json!({
                "allowed": false,
                "code": "secret_env_blocked",
                "reason": format!("Access to secret env file is blocked by scope firewall: {rel_posix}"),
            }));
        }
        if matches!(tool, "Write" | "Edit" | "MultiEdit" | "NotebookEdit") {
            if Self::matches_any(rel_posix, &forbidden) {
                return Some(json!({
                    "allowed": false,
                    "code": "forbidden_scope",
                    "reason": format!("Write targets forbidden_scope: {rel_posix}"),
                }));
            }
            if !owned.is_empty() && !Self::matches_any(rel_posix, &owned) {
                return Some(json!({
                    "allowed": false,
                    "code": "outside_owned_scope",
                    "reason": format!("Write falls outside worker owned_scope: {rel_posix}"),
                }));
            }
        }
        Some(json!({
            "allowed": true,
            "code": "ok",
            "reason": "Allowed within bound scope",
            "relative_path": rel_posix,
        }))
    }

    fn is_secret_env(rel_posix: &str) -> bool {
        let name = rel_posix
            .rsplit('/')
            .next()
            .unwrap_or(rel_posix)
            .to_ascii_lowercase();
        if SAFE_ENV_SUFFIXES.iter().any(|s| name.ends_with(s)) {
            return false;
        }
        name == ".env" || name.starts_with(".env.")
    }

    fn bash_mentions_secret_env(cmd: &str) -> bool {
        let bytes = cmd.as_bytes();
        let is_delim = |b: u8| b.is_ascii_whitespace() || matches!(b, b'\'' | b'"');
        let mut i = 0;
        while i + 4 <= bytes.len() {
            if &bytes[i..i + 4] == b".env"
                && (i == 0 || is_delim(bytes[i - 1]) || bytes[i - 1] == b'/')
            {
                let mut end = i + 4;
                if end == bytes.len() || is_delim(bytes[end]) {
                    return true;
                }
                if bytes[end] == b'.' {
                    end += 1;
                    let suf_start = end;
                    while end < bytes.len()
                        && (bytes[end].is_ascii_alphanumeric()
                            || matches!(bytes[end], b'_' | b'.' | b'-'))
                    {
                        end += 1;
                    }
                    if end > suf_start && (end == bytes.len() || is_delim(bytes[end])) {
                        let suf = &cmd[suf_start..end];
                        let safe = [
                            "example", "sample", "template", "dist", "defaults", "schema",
                        ]
                        .iter()
                        .any(|t| {
                            suf.starts_with(t)
                                && suf
                                    .as_bytes()
                                    .get(t.len())
                                    .map_or(true, |&b| !(b.is_ascii_alphanumeric() || b == b'_'))
                        });
                        if !safe {
                            return true;
                        }
                    }
                }
            }
            i += 1;
        }
        false
    }

    fn matches_any(rel: &str, patterns: &[String]) -> bool {
        for raw in patterns {
            let mut pat = Text::py_strip(raw);
            while let Some(rest) = pat.strip_prefix("./") {
                pat = rest;
            }
            pat = pat.trim_start_matches('/');
            if pat.is_empty() {
                continue;
            }
            let dir = pat.trim_end_matches('/');
            if rel == pat || (!dir.is_empty() && rel.starts_with(&format!("{dir}/"))) {
                return true;
            }
            if Self::fnmatch(rel.as_bytes(), pat.as_bytes()) {
                return true;
            }
        }
        false
    }

    fn fnmatch(text: &[u8], pat: &[u8]) -> bool {
        let (mut ti, mut pi, mut star, mut match_ti) = (0, 0, None, 0);
        while ti < text.len() {
            if pi < pat.len() && (pat[pi] == b'?' || pat[pi] == text[ti]) {
                ti += 1;
                pi += 1;
            } else if pi < pat.len() && pat[pi] == b'*' {
                star = Some(pi);
                match_ti = ti;
                pi += 1;
            } else if let Some(sp) = star {
                pi = sp + 1;
                match_ti += 1;
                ti = match_ti;
            } else {
                return false;
            }
        }
        while pi < pat.len() && pat[pi] == b'*' {
            pi += 1;
        }
        pi == pat.len()
    }

    fn opt_str(v: &Value) -> Option<Option<&str>> {
        if v.is_null() {
            Some(None)
        } else {
            Some(Some(v.as_str()?))
        }
    }

    fn str_vec(v: &Value) -> Option<Vec<String>> {
        let arr = v.as_array()?;
        if arr.len() > MAX_LIST {
            return None;
        }
        arr.iter()
            .map(|item| item.as_str().map(str::to_owned))
            .collect()
    }
}
