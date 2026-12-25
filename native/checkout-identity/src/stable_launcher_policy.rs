//! owner: StableLauncherPolicy; allowed imports: serde_json, crate::statusline::Renderer;
//! forbidden imports: filesystem reads/writes, network, subprocesses, environment, or clocks;
//! callers/tests: scripts/support/stable_launcher.py, stable_launcher_alias_policy.rs, stable_launcher_policy_tests.rs, test_stable_launcher_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_stable_launcher_policy_native tests.test_stable_launcher tests.test_stable_launcher_help.

use crate::statusline::Renderer;
use serde_json::{json, Map, Value};

const DIRECT_AUTO_NATIVE: &str =
    "checkout-identity claude-statusline agy-statusline grok-statusline next \
    agent-os-status agent-finish-status agent-hq-report project-discover work-cards agent-mailbox \
    check-android-skill-manifest check-react-rn-skill-manifest figma-validate figma-handoff \
    figma-live-smoke behavior-eval experience-eval overhead-report pending-publication runs-prune \
    mutation-check claude-pretool-gate codex-pretool-gate mailbox-hook claude-stop-gate \
    codex-stop-gate execution-capsule lessons-compact smoke-checks microsoft-decision \
    codex-statusline-setup context-budget context-bundle";

pub(super) struct StableLauncherPolicy;

impl StableLauncherPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "stable-launcher-root-guard" => root_guard(payload),
            "stable-launcher-install-plan" => install_plan(payload),
            _ => None,
        }
    }

    pub(super) fn backend_select(
        obj: &Map<String, Value>,
        valid_worker_id: fn(&str) -> bool,
    ) -> Option<Value> {
        let backend = obj.get("backend")?.as_str()?;
        let native_exec = obj.get("native_executable")?.as_bool()?;
        let argv = parse_parts(obj.get("argv")?)?;
        match backend {
            "" | "auto" => {
                let target = if auto_native_allowed(&argv, valid_worker_id) && native_exec {
                    "native"
                } else {
                    "python"
                };
                Some(json!({"target": target, "exit_code": 0, "error": Value::Null}))
            }
            "rust" => {
                if native_exec {
                    Some(json!({"target": "native", "exit_code": 0, "error": Value::Null}))
                } else {
                    Some(json!({
                        "target": "error",
                        "exit_code": 127,
                        "error": "native launcher missing; select python to roll back",
                    }))
                }
            }
            "python" => Some(json!({"target": "python", "exit_code": 0, "error": Value::Null})),
            _ => Some(json!({
                "target": "error",
                "exit_code": 2,
                "error": "invalid MORU_LAUNCHER_BACKEND",
            })),
        }
    }
}

fn parse_parts<'a>(raw: &'a Value) -> Option<Vec<&'a str>> {
    let arr = raw.as_array()?;
    let mut parts = Vec::with_capacity(arr.len());
    for item in arr {
        parts.push(item.as_str()?);
    }
    Some(parts)
}

fn valid_worker_timeout(raw: &str) -> bool {
    !raw.is_empty()
        && raw.len() <= 4
        && !raw.starts_with('0')
        && raw.bytes().all(|b| b.is_ascii_digit())
}

fn auto_native_worker(argv: &[&str], valid_worker_id: fn(&str) -> bool) -> bool {
    let Some(&sub) = argv.get(1) else {
        return false;
    };
    match sub {
        "status" | "open" => {
            let valid_arity = (argv.len() == 4 && argv.get(2) == Some(&"--run"))
                || (argv.len() == 3 && argv.get(2).map_or(false, |s| s.starts_with("--run=")));
            if !valid_arity {
                return false;
            }
        }
        "wait" => {}
        _ => return false,
    }
    let (run_id, rest) = match argv.get(2).copied() {
        Some("--run") => match argv.get(3) {
            Some(&id) => (id, &argv[4..]),
            None => return false,
        },
        Some(flag) => match flag.strip_prefix("--run=") {
            Some(id) => (id, &argv[3..]),
            None => return false,
        },
        None => return false,
    };
    if !valid_worker_id(run_id) {
        return false;
    }
    if rest.is_empty() {
        return true;
    }
    let timeout = match rest {
        ["--timeout", value] => *value,
        [flag] => match flag.strip_prefix("--timeout=") {
            Some(value) => value,
            None => return false,
        },
        _ => return false,
    };
    valid_worker_timeout(timeout)
}

fn auto_native_allowed(argv: &[&str], valid_worker_id: fn(&str) -> bool) -> bool {
    let Some(&alias) = argv.first() else {
        return false;
    };
    if DIRECT_AUTO_NATIVE
        .split_ascii_whitespace()
        .any(|name| name == alias)
    {
        return true;
    }
    match alias {
        "path-claims" => matches!(
            argv.get(1).copied(),
            Some("check" | "status" | "record" | "release")
        ),
        "worker" => auto_native_worker(argv, valid_worker_id),
        "loop" => argv.get(1) == Some(&"status"),
        "claude-continuation-hook" => argv.len() == 2 && argv[1] == "session-start",
        "grok-hook" => argv.len() == 2 && argv[1] == "stop",
        "agy-hook" | "muse-hook" => argv.len() == 2 && argv[1] == "pre-tool",
        _ => false,
    }
}

fn is_disposable(parts: &[&str]) -> bool {
    parts
        .windows(2)
        .any(|pair| pair[0] == ".moru" && pair[1] == "worktrees")
}

fn root_guard(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let target_parts = parse_parts(obj.get("target_root_parts")?)?;
    let target_root = obj.get("target_root")?.as_str()?;
    let current_pointer = Renderer::strip(obj.get("current_pointer")?.as_str()?);
    let current_norm = obj.get("current_norm")?.as_str()?;
    let current_parts = parse_parts(obj.get("current_pointer_parts")?)?;
    let current_exists_dir = obj.get("current_exists_dir")?.as_bool()?;

    let target_disposable = is_disposable(&target_parts);
    let current_disposable = !current_pointer.is_empty() && is_disposable(&current_parts);
    let downgrades = target_disposable
        && !current_pointer.is_empty()
        && current_norm != target_root
        && !current_disposable
        && current_exists_dir;
    let detail = if downgrades {
        Value::String(format!(
            "refusing to repoint the shared root from {current_pointer} to the task worktree {target_root}; run the installer from the main checkout"
        ))
    } else {
        Value::Null
    };
    Some(json!({
        "target_disposable": target_disposable,
        "current_disposable": current_disposable,
        "downgrades": downgrades,
        "detail": detail,
    }))
}

fn install_plan(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "install_plan" => {
            let downgrades = obj.get("downgrades")?.as_bool()?;
            let detail = match obj.get("detail")? {
                Value::Null => None,
                v => Some(v.as_str()?),
            };
            let dry_run = obj.get("dry_run")?.as_bool()?;
            let launcher_ok = obj.get("launcher_ok")?.as_bool()?;
            let pointer_ok = obj.get("pointer_ok")?.as_bool()?;
            let has_native = obj.get("has_native")?.as_bool()?;
            let native_ok = obj.get("native_ok")?.as_bool()?;
            let launcher_path = obj.get("launcher_path")?.as_str()?;
            let pointer_path = obj.get("pointer_path")?.as_str()?;

            if downgrades {
                let detail_text = detail?;
                return Some(json!({
                    "install_native": false,
                    "write_launcher": false,
                    "write_pointer": false,
                    "rows": [
                        {"tool": "moru", "hook": "stable_launcher", "path": launcher_path, "status": "blocked", "detail": detail_text},
                        {"tool": "moru", "hook": "root_pointer", "path": pointer_path, "status": "blocked", "detail": detail_text},
                    ],
                }));
            }
            if dry_run {
                return Some(json!({
                    "install_native": false,
                    "write_launcher": false,
                    "write_pointer": false,
                    "rows": [
                        {"tool": "moru", "hook": "stable_launcher", "status": if launcher_ok { "ok" } else { "missing" }, "path": launcher_path},
                        {"tool": "moru", "hook": "root_pointer", "status": if pointer_ok { "ok" } else { "missing" }, "path": pointer_path},
                    ],
                }));
            }
            Some(json!({
                "install_native": has_native && !native_ok,
                "write_launcher": !launcher_ok,
                "write_pointer": !pointer_ok,
                "rows": [
                    {"tool": "moru", "hook": "stable_launcher", "status": if launcher_ok { "ok" } else { "installed" }, "path": launcher_path},
                    {"tool": "moru", "hook": "root_pointer", "status": if pointer_ok { "ok" } else { "installed" }, "path": pointer_path},
                ],
            }))
        }
        "issue_classify" => {
            let launcher_ok = obj.get("launcher_ok")?.as_bool()?;
            let pointer_ok = obj.get("pointer_ok")?.as_bool()?;
            let setup_script = obj.get("setup_script_path")?.as_str()?;
            let issue = if !launcher_ok {
                "launcher"
            } else if !pointer_ok {
                "pointer"
            } else {
                ""
            };
            let message = match issue {
                "launcher" => format!(
                    "Moru Core stable launcher is missing or stale. Run: python3 {setup_script}"
                ),
                "pointer" => format!(
                    "Moru Core root pointer is missing or stale. Run: python3 {setup_script}"
                ),
                _ => String::new(),
            };
            Some(json!({"issue": issue, "message": message}))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "stable_launcher_policy_tests.rs"]
mod tests;
