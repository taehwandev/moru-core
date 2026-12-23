//! owner: ObservedTestPolicy; allowed imports: serde_json, Rust stdlib, PythonText and exit classification;
//! forbidden imports: subprocess execution, network, project source mutation;
//! callers/tests: agent_observed_tests (record_claude_post_tool, enforce_observed_test_execution), test_agent_observed_tests;
//! verification: full POSIX shell tokenization, runner classification, Claude exit-code extraction, and observed-tests enforcement.

#[path = "observed_test_exit.rs"]
mod exit;

use crate::python_text::PythonText;
use serde_json::{json, Value};
use std::{fs, path::Path};

const DIRECT_RUNNERS: &[&str] = &[
    "pytest", "py.test", "vitest", "jest", "mocha", "ava", "tap", "rspec",
    "phpunit", "xcodebuild", "mypy", "flake8", "eslint", "tsc", "detekt", "ktlint",
];
const WRAPPER_PREFIXES: &[&str] = &["env", "time", "command", "exec"];
const PYTHON_MODS: &[&str] = &["unittest", "pytest", "mypy", "flake8"];
const NON_EXEC_FLAGS: &[&str] = &["--version", "-V", "--help", "-h", "--collect-only", "--co", "--list-tests", "--dry-run"];
const PKG_MANAGERS: &[&str] = &["npm", "pnpm", "yarn", "bun"];
const SKIP_PHRASES: &[&str] = &["skipped", "not run", "unable", "cannot run"];
const EXPLAINED_SKIP: &[&str] = &[
    "because", "reason", "not applicable", "docs-only", "no useful test",
    "by design", "environment-gated", "environment gated", "intentional", "설계", "의도", "환경",
];

pub(super) struct ObservedTestPolicy;

impl ObservedTestPolicy {
    pub(super) fn claude_record(payload: &Value) -> Option<Value> {
        let root = payload.get("payload")?.as_object()?;
        if root.get("tool_name").and_then(Value::as_str) != Some("Bash") {
            return Some(json!({ "record": false }));
        }
        let cmd = root.get("tool_input").and_then(Value::as_object)
            .and_then(|ti| ti.get("command")).and_then(Value::as_str)?.trim();
        if cmd.is_empty() { return Some(json!({ "record": false })); }
        let exit_code = exit::claude_exit_code(root)?;
        let is_test = Self::is_test_command(cmd);
        let truncated: String = cmd.chars().take(500).collect();
        Some(json!({
            "record": true,
            "command": cmd,
            "command_truncated": truncated,
            "exit_code": exit_code,
            "is_test_command": is_test,
        }))
    }

    pub(super) fn enforce_plan(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if !obj.get("has_test_gate")?.as_bool()? { return Some(json!({ "action": "noop" })); }
        let has_ev = obj.get("has_gate_evidence")?.as_bool()?;
        let path = Path::new(obj.get("observed_path")?.as_str()?);
        let current_fp = obj.get("current_fp")?.as_str()?;
        if !has_ev {
            if obj.get("skip_promotion")?.as_bool()? || !path.is_file() { return Some(json!({ "action": "noop" })); }
            return Some(Self::plan_promotion(path, current_fp));
        }
        let source = obj.get("ledger_source")?.as_str()?;
        let test_ev = obj.get("test_evidence")?.as_str()?;
        let has_pass_signal = obj.get("has_falsifiable_or_passed")?.as_bool()?;
        if source == "execution" || Self::is_explained_skip(test_ev, has_pass_signal) || !path.is_file() {
            return Some(json!({ "action": "valid", "failures": [] }));
        }
        Some(Self::plan_validation(path, current_fp))
    }

    fn plan_promotion(path: &Path, current_fp: &str) -> Value {
        let Ok(raw) = fs::read_to_string(path) else {
            return json!({ "action": "reject", "promoted": false, "failures": ["tests gate observed-tests record is unreadable or malformed; rerun tests before finish"] });
        };
        let Ok(loaded) = serde_json::from_str::<Value>(&raw) else {
            return json!({ "action": "reject", "promoted": false, "failures": ["tests gate observed-tests record is unreadable or malformed; rerun tests before finish"] });
        };
        let Some(entries) = loaded.as_object().and_then(|o| o.get("entries")).and_then(Value::as_array) else {
            return json!({ "action": "reject", "promoted": false, "failures": ["tests gate observed-tests record is malformed; rerun tests before finish"] });
        };
        let tests: Vec<&serde_json::Map<String, Value>> = entries.iter().filter_map(Value::as_object)
            .filter(|e| e.get("is_test_command").and_then(Value::as_bool) == Some(true)).collect();
        if tests.is_empty() || current_fp.is_empty() { return json!({ "action": "noop" }); }
        let Some(latest) = tests.into_iter().rev().find(|e| e.get("worktree_fingerprint").and_then(Value::as_str) == Some(current_fp)) else {
            return json!({ "action": "noop" });
        };
        if latest.get("exit_code").and_then(Value::as_i64) != Some(0) { return json!({ "action": "noop" }); }
        let cmd = latest.get("command").and_then(Value::as_str).map(str::trim).filter(|s| !s.is_empty()).unwrap_or("observed test");
        json!({ "action": "promote", "promoted_text": format!("{cmd}: exit 0 (observed on current worktree)"), "failures": [] })
    }

    fn plan_validation(path: &Path, current_fp: &str) -> Value {
        let Ok(raw) = fs::read_to_string(path) else {
            return json!({ "action": "reject", "failures": ["tests gate observed-tests record is unreadable or malformed; rerun tests before finish"] });
        };
        let Ok(loaded) = serde_json::from_str::<Value>(&raw) else {
            return json!({ "action": "reject", "failures": ["tests gate observed-tests record is unreadable or malformed; rerun tests before finish"] });
        };
        let Some(obj) = loaded.as_object() else {
            return json!({ "action": "reject", "failures": ["tests gate observed-tests record is malformed; rerun tests before finish"] });
        };
        let Some(entries) = obj.get("entries").and_then(Value::as_array) else {
            return json!({ "action": "reject", "failures": ["tests gate observed-tests record is malformed; rerun tests before finish"] });
        };
        let active = obj.get("observer_active").and_then(Value::as_bool).unwrap_or(false);
        if !active && entries.is_empty() { return json!({ "action": "valid", "failures": [] }); }
        let tests: Vec<&serde_json::Map<String, Value>> = entries.iter().filter_map(Value::as_object)
            .filter(|e| e.get("is_test_command").and_then(Value::as_bool) == Some(true)).collect();
        if tests.is_empty() {
            return json!({ "action": "reject", "failures": ["tests gate claims passing tests, but no test or check command execution was observed in this run; run the verification command before finish"] });
        }
        if current_fp.is_empty() {
            return json!({ "action": "reject", "failures": ["tests gate could not compute a git worktree fingerprint; verify git status and rerun tests before finish"] });
        }
        let current: Vec<_> = tests.iter().copied().filter(|e| e.get("worktree_fingerprint").and_then(Value::as_str) == Some(current_fp)).collect();
        if current.is_empty() {
            let msg = if tests.iter().any(|e| e.get("exit_code").and_then(Value::as_i64) == Some(0)) {
                "tests gate is stale: project files changed after the last observed passing test run; rerun tests on the final worktree before finish"
            } else {
                "tests gate claims passing tests, but every observed test command failed (no exit code 0); fix and rerun tests before finish"
            };
            return json!({ "action": "reject", "failures": [msg] });
        }
        let latest = current[current.len() - 1];
        if latest.get("exit_code").and_then(Value::as_i64) == Some(0) {
            json!({ "action": "valid", "failures": [] })
        } else {
            let code = latest.get("exit_code").map(|v| match v { Value::Null => "None".into(), _ => v.to_string() }).unwrap_or_else(|| "None".into());
            json!({ "action": "reject", "failures": [format!("tests gate claims passing tests, but the latest observed test command failed (exit code {code}); fix and rerun tests before finish")] })
        }
    }

    fn is_explained_skip(evidence: &str, has_pass_signal: bool) -> bool {
        if has_pass_signal { return false; }
        let text = evidence.to_lowercase();
        if text.contains("not applicable") { return true; }
        SKIP_PHRASES.iter().any(|p| text.contains(p)) && EXPLAINED_SKIP.iter().any(|p| text.contains(p))
    }

    fn is_test_command(command: &str) -> bool {
        let Some(segs) = Self::split_segments(command) else { return false; };
        if segs.is_empty() || segs.iter().any(|(_, op)| op == "||") { return false; }
        let mut pipefail = false;
        let mut saw_test = false;
        for (idx, (toks, op)) in segs.iter().enumerate() {
            if toks.first().map(String::as_str) == Some("set")
                && toks.windows(2).any(|w| w[1] == "pipefail" && w[0].starts_with('-') && w[0].contains('o'))
            { pipefail = true; }
            if !Self::segment_is_test(toks) { continue; }
            let has_following = segs[idx + 1..].iter().any(|(t, _)| !t.is_empty());
            if matches!(op.as_str(), "||" | "&") || (op == ";" && has_following) || (op == "|" && !pipefail) {
                return false;
            }
            saw_test = true;
        }
        saw_test
    }

    fn split_segments(command: &str) -> Option<Vec<(Vec<String>, String)>> {
        let mut segs: Vec<(Vec<String>, String)> = Vec::new();
        let mut cur_seg: Vec<String> = Vec::new();
        let mut tok = String::new();
        let mut in_tok = false;
        let mut run_args = false;
        let mut quote: Option<char> = None;
        let chars: Vec<char> = command.chars().collect();
        let mut i = 0;
        while i < chars.len() {
            let ch = chars[i];
            if cur_seg.is_empty() {
                run_args = false;
            } else if !run_args
                && cur_seg
                    .last()
                    .is_some_and(|t| t.eq_ignore_ascii_case("run"))
            {
                run_args = true;
            }
            if let Some(q) = quote {
                if q == '\'' { if ch == '\'' { quote = None; } else { tok.push(ch); } }
                else if ch == '\\' && i + 1 < chars.len() { i += 1; tok.push(chars[i]); }
                else if ch == '"' { quote = None; } else { tok.push(ch); }
                i += 1;
                continue;
            }
            match ch {
                '\'' | '"' => { quote = Some(ch); in_tok = true; }
                '\\' if i + 1 < chars.len() => { i += 1; tok.push(chars[i]); in_tok = true; }
                '#' if !in_tok => { while i < chars.len() && chars[i] != '\n' { i += 1; } continue; }
                ' ' | '\t' | '\r' => { if in_tok { cur_seg.push(std::mem::take(&mut tok)); in_tok = false; } }
                ';' | '\n' => {
                    if in_tok { cur_seg.push(std::mem::take(&mut tok)); in_tok = false; }
                    segs.push((std::mem::take(&mut cur_seg), ";".into()));
                }
                '&' | '|' => {
                    if in_tok { cur_seg.push(std::mem::take(&mut tok)); in_tok = false; }
                    let op = if i + 1 < chars.len() && chars[i + 1] == ch { i += 1; format!("{ch}{ch}") } else { ch.to_string() };
                    if op == "&" && cur_seg.last().is_some_and(|t| t.ends_with('>')) { cur_seg.push(op); }
                    else { segs.push((std::mem::take(&mut cur_seg), op)); }
                }
                // shlex splits an unquoted script at ':' and outside its Latin-1
                // word set. Quoted names reach the Unicode regexp intact.
                ':' | '\u{80}'..='\u{10ffff}'
                    if run_args && !matches!(ch, 'À'..='Ö' | 'Ø'..='ö' | 'ø'..='ÿ') =>
                {
                    if in_tok {
                        cur_seg.push(std::mem::take(&mut tok));
                        in_tok = false;
                    }
                    cur_seg.push(ch.to_string());
                }
                _ => { tok.push(ch); in_tok = true; }
            }
            i += 1;
        }
        if quote.is_some() { return None; }
        if in_tok { cur_seg.push(tok); }
        if !cur_seg.is_empty() { segs.push((cur_seg, String::new())); }
        Some(segs)
    }

    fn npm_script(script: &str) -> bool {
        let script = script.strip_suffix('\n').unwrap_or(script);
        // Python re.IGNORECASE includes four non-ASCII variants for ASCII letters.
        let prefix: String = script
            .chars()
            .take(9)
            .map(|ch| match ch {
                'İ' | 'ı' => 'i',
                'ſ' => 's',
                'K' => 'k',
                _ => ch.to_ascii_lowercase(),
            })
            .collect();
        ["test", "lint", "build", "typecheck", "check"]
            .iter()
            .any(|p| prefix.starts_with(*p))
            && script
                .chars()
                .all(|c| PythonText::word(c) || matches!(c, ':' | '-'))
    }

    fn segment_is_test(tokens: &[String]) -> bool {
        if tokens.is_empty() || tokens[0] == "!" { return false; }
        let mut idx = 0;
        while idx < tokens.len() {
            let t = tokens[idx].as_str();
            let env_assign = t.split_once('=').is_some_and(|(k, _)| {
                let b = k.as_bytes();
                !b.is_empty() && (b[0].is_ascii_alphabetic() || b[0] == b'_') && b[1..].iter().all(|c| c.is_ascii_alphanumeric() || *c == b'_')
            });
            if env_assign || WRAPPER_PREFIXES.contains(&t) { idx += 1; }
            else if t == "timeout" && idx + 1 < tokens.len() { idx += 2; }
            else if matches!(t, "uv" | "poetry" | "pipenv") && tokens.get(idx + 1).map(String::as_str) == Some("run") { idx += 2; }
            else { break; }
        }
        let core = &tokens[idx..];
        let Some(first) = core.first() else { return false; };
        let exe = first.rsplit('/').next().unwrap_or(first).to_ascii_lowercase();
        let args = &core[1..];
        if args.iter().any(|a| NON_EXEC_FLAGS.contains(&a.as_str())) { return false; }
        if DIRECT_RUNNERS.contains(&exe.as_str()) { return true; }
        let sub_ok = match exe.as_str() {
            "moru-hook" => args.first().is_some_and(|a| a.eq_ignore_ascii_case("verify")),
            "ruff" => args.first().is_some_and(|a| a.eq_ignore_ascii_case("check")),
            "swift" => args.first().is_some_and(|a| matches!(a.to_ascii_lowercase().as_str(), "test" | "build")),
            "cargo" => args.first().is_some_and(|a| matches!(a.to_ascii_lowercase().as_str(), "test" | "check" | "clippy")),
            "go" => args.first().is_some_and(|a| matches!(a.to_ascii_lowercase().as_str(), "test" | "vet")),
            "npx" => args.first().is_some_and(|a| matches!(a.to_ascii_lowercase().as_str(), "vitest" | "jest" | "tsc" | "eslint" | "playwright")),
            "make" => args.first().is_some_and(|a| matches!(a.to_ascii_lowercase().as_str(), "test" | "check" | "lint")),
            _ => false,
        };
        if sub_ok { return true; }
        if exe.starts_with("python") {
            for i in 0..args.len() {
                if args[i] == "-m" && i + 1 < args.len() {
                    let m = args[i + 1].to_ascii_lowercase();
                    if PYTHON_MODS.contains(&m.as_str()) || (m == "ruff" && args[i + 2..].iter().any(|a| a.eq_ignore_ascii_case("check"))) { return true; }
                }
            }
            return args.iter().any(|a| a.rsplit('/').next() == Some("workflow.py")) && args.iter().any(|a| a == "validate");
        }
        if PKG_MANAGERS.contains(&exe.as_str()) {
            return args.first().is_some_and(|a| {
                a.eq_ignore_ascii_case("test")
                    || (a.eq_ignore_ascii_case("run")
                        && args.get(1).is_some_and(|s| Self::npm_script(s)))
            });
        }
        if exe == "gradlew" {
            return args.iter().any(|a| { let al = a.to_ascii_lowercase(); ["test", "check", "compile", "assemble", "lint"].iter().any(|k| al.contains(k)) });
        }
        if exe == "node" { return args.iter().any(|a| a == "--test"); }
        if exe == "git" { return args.len() >= 2 && args[0] == "diff" && args[1..].iter().any(|a| a == "--check"); }
        false
    }
}

#[cfg(test)]
mod tests {
    use super::ObservedTestPolicy as Policy;

    #[test]
    fn npm_scripts_match_python_words_and_keep_exit_guards() {
        for command in [
            "npm run test:한글",
            "npm run 'test:한글'",
            "npm run 'test:한글:--help'",
            "pnpm run 'LİNT:漢字'",
            "bun run 'buıld:٣'",
            "yarn run 'teſt-²'",
            "npm run 'typechecK:한국'",
            "npm run 'test:한글\n'",
        ] {
            assert!(Policy::is_test_command(command), "{command}");
        }
        for command in [
            "npm run 'test:🍎'",
            "npm run 'test:a\u{301}'",
            "npm run teſt-²",
            "npm run test.bad",
            "npm run test:한글 --help",
            "npm run test:한글:--help",
            "npm run test:한글:--dry-run",
            "npm run test:한글 || true",
            "npm run test:한글 | cat",
            "npm run 'test:한글\n\n'",
        ] {
            assert!(!Policy::is_test_command(command), "{command}");
        }
    }
}
