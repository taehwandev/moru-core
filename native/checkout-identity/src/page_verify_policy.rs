//! owner: PageVerifyPolicy; allowed imports: serde_json;
//! forbidden imports: filesystem reads/writes, network, subprocesses, environment, or clocks;
//! callers/tests: scripts/page_verify/verify.py, scripts/page_verify/verify_backend.py, page_verify_policy_tests.rs, test_page_verify_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_page_verify tests.test_page_verify_native_callers tests.test_page_verify_policy_native.

use serde_json::{json, Map, Value};

const LOOPBACK_HOSTS: &[&str] = &["127.0.0.1", "localhost", "::1", "host.docker.internal"];
const BACKENDS: &[&str] = &["none", "codex", "openrouter"];
const URL_ERROR: &str =
    "MORU_VERIFY_JUDGE_URL must be https, or http on a loopback or container-host name";

pub(super) struct PageVerifyPolicy;

impl PageVerifyPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "page-verify-cli-parse" => parse_cli(payload),
            "page-verify-remote-url-guard" => remote_url_guard(payload),
            "page-verify-backend-policy" => backend_policy(payload),
            "page-verify-effect-record" => effect_record(payload),
            _ => None,
        }
    }
}

fn str_list<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Vec<&'a str>> {
    obj.get(key)?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect()
}

fn cli_empty(status: &str, action: &str, error: Option<String>) -> Option<Value> {
    Some(json!({
        "status": status, "action": action, "url": Value::Null, "request": Value::Null,
        "out": Value::Null, "viewport": Value::Null, "seconds": Value::Null,
        "checklist": Value::Null, "error": error,
    }))
}

fn parse_cli(payload: &Value) -> Option<Value> {
    let argv = str_list(payload.as_object()?, "argv")?;
    let (mut url, mut request, mut out, mut checklist) = (None, None, None, None);
    let (mut viewport, mut seconds, mut idx) = ("desktop", 75i64, 0usize);
    while idx < argv.len() {
        let tok = argv[idx];
        if tok == "-h" || tok == "--help" {
            return cli_empty("help", "help", None);
        }
        let (flag, inline) = tok
            .split_once('=')
            .map_or((tok, None), |(f, v)| (f, Some(v)));
        if !matches!(
            flag,
            "--url" | "--request" | "--out" | "--viewport" | "--seconds" | "--checklist"
        ) {
            return cli_empty(
                "error",
                "unrecognized_option",
                Some(format!("unrecognized arguments: {}", argv[idx..].join(" "))),
            );
        }
        let val = match inline {
            Some(v) => {
                idx += 1;
                v
            }
            None => {
                let Some(&next) = argv.get(idx + 1) else {
                    return cli_empty(
                        "error",
                        "missing_value",
                        Some(format!("argument {flag}: expected one argument")),
                    );
                };
                idx += 2;
                next
            }
        };
        match flag {
            "--url" => url = Some(val),
            "--request" => request = Some(val),
            "--out" => out = Some(val),
            "--checklist" => checklist = Some(val),
            "--viewport" => {
                if !matches!(val, "desktop" | "mobile") {
                    return cli_empty("error", "invalid_viewport", Some(format!(
                        "argument --viewport: invalid choice: '{val}' (choose from 'desktop', 'mobile')"
                    )));
                }
                viewport = val;
            }
            "--seconds" => {
                let Ok(parsed) = val.trim().parse::<i64>() else {
                    return cli_empty(
                        "error",
                        "invalid_seconds",
                        Some(format!("argument --seconds: invalid int value: '{val}'")),
                    );
                };
                seconds = parsed;
            }
            _ => {}
        }
    }
    let missing: Vec<&str> = [("--url", url), ("--request", request), ("--out", out)]
        .into_iter()
        .filter_map(|(name, val)| val.is_none().then_some(name))
        .collect();
    if !missing.is_empty() {
        return cli_empty(
            "error",
            "missing_required",
            Some(format!(
                "the following arguments are required: {}",
                missing.join(", ")
            )),
        );
    }
    Some(json!({
        "status": "ok", "action": "run", "url": url, "request": request, "out": out,
        "viewport": viewport, "seconds": seconds, "checklist": checklist, "error": Value::Null,
    }))
}

fn extract_host(authority: &str) -> Option<String> {
    let hostport = authority.rsplit_once('@').map_or(authority, |(_, h)| h);
    if hostport.is_empty() {
        return None;
    }
    let host = if let Some(rest) = hostport.strip_prefix('[') {
        let (inside, after) = rest.split_once(']')?;
        if !after.is_empty() && !after.starts_with(':') {
            return None;
        }
        inside
    } else {
        hostport.split_once(':').map_or(hostport, |(h, _)| h)
    };
    (!host.is_empty()).then(|| host.to_ascii_lowercase())
}

fn url_deny(scheme: Option<&str>, hostname: Option<&str>) -> Option<Value> {
    Some(json!({
        "allowed": false, "endpoint": Value::Null, "scheme": scheme,
        "hostname": hostname, "error": URL_ERROR,
    }))
}

fn remote_url_guard(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let trimmed = obj.get("base_url")?.as_str()?.trim_end_matches('/');
    let path = obj.get("path")?.as_str()?;
    let bad = |s: &str| s.chars().any(|c| c.is_control() || c.is_whitespace());
    if trimmed.is_empty() || !path.starts_with('/') || bad(trimmed) || bad(path) {
        return url_deny(None, None);
    }
    let Some((scheme_raw, rest)) = trimmed.split_once("://") else {
        return url_deny(None, None);
    };
    let scheme = scheme_raw.to_ascii_lowercase();
    let host = extract_host(rest.split(['/', '?', '#']).next().unwrap_or(""));
    let allowed = host
        .as_deref()
        .is_some_and(|h| scheme == "https" || (scheme == "http" && LOOPBACK_HOSTS.contains(&h)));
    if !allowed {
        return url_deny(Some(&scheme), host.as_deref());
    }
    Some(json!({
        "allowed": true, "endpoint": format!("{trimmed}{path}"),
        "scheme": &scheme, "hostname": host, "error": Value::Null,
    }))
}

fn backend_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let pick = |env_k: &str, saved_k: &str, def: &'static str| -> Option<&str> {
        let env_v = obj.get(env_k)?.as_str()?.trim();
        if !env_v.is_empty() {
            return Some(env_v);
        }
        let saved_v = obj.get(saved_k)?.as_str()?;
        Some(if saved_v.is_empty() { def } else { saved_v })
    };
    let raw_backend = pick("env_backend", "saved_backend", "none")?;
    let backend = if BACKENDS.contains(&raw_backend) {
        raw_backend
    } else {
        "none"
    };
    let model = pick("env_model", "saved_model", "")?;
    let effort = pick("env_effort", "saved_effort", "medium")?;
    let judge_url = obj.get("judge_url")?.as_str()?;
    let allow_paid = obj.get("allow_paid")?.as_str()?.trim() == "1";
    let codex_avail = obj.get("codex_available")?.as_bool()?;
    let has_key = obj.get("has_api_key")?.as_bool()?;

    let configured = !judge_url.is_empty() || backend != "none";
    let can_judge = if !judge_url.is_empty() {
        true
    } else {
        match backend {
            "codex" => codex_avail,
            "openrouter" => allow_paid && has_key,
            _ => false,
        }
    };
    let require_error = match backend {
        "none" => Some("no judge is configured: set MORU_VERIFY_BACKEND or ~/.moru/verify.json"),
        "openrouter" if !allow_paid => Some(
            "paid model calls are off; set MORU_VERIFY_ALLOW_PAID=1 to allow them for this run",
        ),
        "openrouter" if !has_key => {
            Some("OPENROUTER_API_KEY is not set and ~/.moru/research.env has none")
        }
        "codex" if !codex_avail => Some("the local codex CLI is not installed or not on PATH"),
        _ => None,
    };
    Some(json!({
        "backend": backend,
        "model": model,
        "effort": effort,
        "paid_calls_allowed": allow_paid,
        "judge_configured": configured,
        "can_judge": can_judge,
        "require_error": require_error,
    }))
}

fn effect_record(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let at = obj.get("at")?.as_str()?;
    let judged = obj.get("judged")?.as_bool()?;
    let backend = obj.get("backend")?.as_str()?;
    let model = obj.get("model")?.as_str()?;
    let seconds = obj.get("seconds")?.as_i64()?;
    let has_observer = obj.get("has_observer_error")?.as_bool()?;
    let failing = str_list(obj, "failing")?;
    let counts = obj.get("counts")?.as_object()?;
    if counts.len() != 4 {
        return None;
    }
    let pass = counts.get("pass")?.as_u64()?;
    let contradicted = counts.get("contradicted")?.as_u64()?;
    let unverified = counts.get("unverified")?.as_u64()?;
    let unchecked = counts.get("unchecked")?.as_u64()?;
    if failing.len() as u64
        != contradicted
            .checked_add(unverified)?
            .checked_add(unchecked)?
    {
        return None;
    }
    let total = pass
        .checked_add(contradicted)?
        .checked_add(unverified)?
        .checked_add(unchecked)?;
    let all_unverified = total > 0 && unverified == total;
    let exit_status = i64::from(contradicted > 0 || has_observer || all_unverified);
    let stage = if contradicted > 0 {
        "blocked_contradicted"
    } else if has_observer {
        "observer_failed"
    } else if all_unverified {
        "all_unverified"
    } else if unverified > 0 {
        "unverified_only"
    } else if unchecked > 0 {
        "unchecked_only"
    } else {
        "clean_pass"
    };
    let effective_backend = if judged { backend } else { "none" };
    Some(json!({
        "entry": {
            "at": at,
            "judged": judged,
            "backend": effective_backend,
            "model": model,
            "seconds": seconds,
            "counts": {
                "pass": pass,
                "contradicted": contradicted,
                "unverified": unverified,
                "unchecked": unchecked,
            },
            "failing": failing,
        },
        "outcome_stage": stage,
        "exit_status": exit_status,
    }))
}

#[cfg(test)]
#[path = "page_verify_policy_tests.rs"]
mod tests;
