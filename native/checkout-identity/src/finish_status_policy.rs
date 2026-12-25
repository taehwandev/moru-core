//! owner: FinishStatusPolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, clocks, lifecycle writers;
//! callers/tests: scripts/agent_finish_status.py, finish_status_policy_tests.rs, test_agent_finish_status_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_finish_status tests.test_agent_finish_status_policy_native.

use serde_json::{json, Map, Value};

pub(super) struct FinishStatusPolicy;

impl FinishStatusPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "finish-status-cli-parse" => parse_cli(payload),
            "finish-status-select-run" => select_run(payload),
            "finish-status-classify" => classify_evidence(payload),
            _ => None,
        }
    }
}

fn optional_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(text)) => Some(Some(text.as_str())),
        _ => None,
    }
}

fn is_negative_number(token: &str) -> bool {
    let Some(rest) = token.strip_prefix('-') else {
        return false;
    };
    if rest.is_empty() {
        return false;
    }
    match rest.split_once('.') {
        Some((whole, frac)) => {
            !frac.is_empty()
                && whole.bytes().all(|b| b.is_ascii_digit())
                && frac.bytes().all(|b| b.is_ascii_digit())
        }
        None => rest.bytes().all(|b| b.is_ascii_digit()),
    }
}

fn is_option_token(token: &str) -> bool {
    token.len() > 1 && token.starts_with('-') && !is_negative_number(token)
}

fn match_long_option(name: &str) -> Option<&'static str> {
    if name.len() < 3 || !name.starts_with("--") {
        return None;
    }
    ["--help", "--project", "--run-id"]
        .into_iter()
        .find(|candidate| candidate.starts_with(name))
}

fn cli_reply(
    status: &str,
    project: Option<&str>,
    run_id: Option<&str>,
    exit_code: i64,
    error_kind: Option<&str>,
    error_detail: Option<&str>,
) -> Value {
    json!({
        "status": status, "project": project, "run_id": run_id,
        "exit_code": exit_code, "error_kind": error_kind, "error_detail": error_detail,
    })
}

fn cli_err(kind: &str, detail: &str) -> Value {
    cli_reply("error", None, None, 2, Some(kind), Some(detail))
}

fn parse_cli(payload: &Value) -> Option<Value> {
    let raw_argv = payload.as_object()?.get("argv")?.as_array()?;
    let mut argv = Vec::with_capacity(raw_argv.len());
    for item in raw_argv {
        argv.push(item.as_str()?);
    }
    let (mut project, mut run_id, mut extras) = (None, None, Vec::new());
    let (mut after_dd, mut idx) = (false, 0usize);
    while idx < argv.len() {
        let token = argv[idx];
        idx += 1;
        if after_dd || token == "--" {
            after_dd = true;
            extras.push(token);
            continue;
        }
        if token == "-h" {
            return Some(cli_reply("help", None, None, 0, None, None));
        }
        if token.starts_with("-h") {
            return Some(cli_err("ignored_argument", "-h/--help"));
        }
        let (opt_name, inline) = token
            .split_once('=')
            .map_or((token, None), |(k, v)| (k, Some(v)));
        match match_long_option(opt_name) {
            Some("--help") => {
                return Some(if inline.is_some() {
                    cli_err("ignored_argument", "-h/--help")
                } else {
                    cli_reply("help", None, None, 0, None, None)
                });
            }
            Some(flag @ ("--project" | "--run-id")) => {
                let value = match inline {
                    Some(val) => val,
                    None if idx < argv.len() && !is_option_token(argv[idx]) => {
                        let val = argv[idx];
                        idx += 1;
                        val
                    }
                    None => return Some(cli_err("expected_argument", flag)),
                };
                if flag == "--project" {
                    project = Some(value);
                } else {
                    run_id = Some(value);
                }
            }
            _ => extras.push(token),
        }
    }
    let Some(project_val) = project else {
        return Some(cli_err("missing_required", "--project"));
    };
    if !extras.is_empty() {
        return Some(cli_err("unrecognized_arguments", &extras.join(" ")));
    }
    Some(cli_reply("ok", Some(project_val), run_id, 0, None, None))
}

fn valid_run_id_core(value: &str) -> bool {
    (8..=64).contains(&value.len())
        && value
            .bytes()
            .all(|byte| byte.is_ascii_hexdigit() || byte == b'-')
}

fn valid_run_id_match(value: &str) -> bool {
    valid_run_id_core(value.strip_suffix('\n').unwrap_or(value))
}

fn extract_preflight_run_id(preflight: Option<&str>) -> Option<String> {
    let normalized = preflight?.replace('\\', "/");
    let trimmed = normalized.strip_suffix('\n').unwrap_or(&normalized);
    let (parent, file) = trimmed.rsplit_once('/')?;
    if !file.eq_ignore_ascii_case("preflight.json") {
        return None;
    }
    let (prefix, run_id) = parent.rsplit_once('/')?;
    (prefix.to_ascii_lowercase().ends_with("/.moru/runs") && valid_run_id_core(run_id))
        .then(|| run_id.to_owned())
}

fn select_run(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let moru_dir_exists = obj.get("moru_dir_exists")?.as_bool()?;
    let requested_run_id = optional_str(obj, "requested_run_id")?;
    let preflight_evidence = optional_str(obj, "preflight_evidence")?;
    let finish_run_id = if moru_dir_exists {
        extract_preflight_run_id(preflight_evidence)
    } else {
        None
    };
    let (proceed, target_id, finish_matches, early_status) = if !moru_dir_exists {
        (false, requested_run_id, false, Some("unavailable"))
    } else {
        match requested_run_id
            .filter(|v| !v.is_empty())
            .or(finish_run_id.as_deref())
        {
            None => (false, None, false, Some("unverified")),
            Some(target) if !valid_run_id_match(target) => {
                (false, Some(target), false, Some("invalid_run_id"))
            }
            Some(target) => (
                true,
                Some(target),
                finish_run_id.as_deref() == Some(target),
                None,
            ),
        }
    };
    Some(json!({
        "proceed": proceed,
        "target_run_id": target_id,
        "finish_run_id": &finish_run_id,
        "finish_matches_target": finish_matches,
        "early_status": early_status,
    }))
}

fn classify_evidence(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let target_run_id = obj.get("target_run_id")?.as_str()?;
    if !valid_run_id_match(target_run_id) {
        return None;
    }
    let finish_present = obj.get("finish_present")?.as_bool()?;
    let finish_matches_target = obj.get("finish_matches_target")?.as_bool()?;
    let failure_count = obj.get("failure_count")?.as_u64()?;
    let raw_missed = obj.get("missed_gates")?.as_array()?;
    let mut missed_gates = Vec::with_capacity(raw_missed.len());
    for item in raw_missed {
        missed_gates.push(item.as_str()?.to_owned());
    }
    let vibeguard_overall = optional_str(obj, "vibeguard_overall")?.map(str::to_owned);
    let has_finish_timestamp = obj.get("has_finish_timestamp")?.as_bool()?;
    let finish_path = obj.get("finish_path")?.as_str()?;
    let registry_path = obj.get("registry_path")?.as_str()?;
    if finish_path.is_empty() || registry_path.is_empty() {
        return None;
    }
    let mut matched_index: Option<u64> = None;
    let mut matched_completed = false;
    let mut matched_display = "unverified".to_owned();
    for entry in obj.get("registry_runs")?.as_array()? {
        let entry_obj = entry.as_object()?;
        let index = entry_obj.get("index")?.as_u64()?;
        let run_id = optional_str(entry_obj, "run_id")?;
        let state_is_completed = entry_obj.get("state_is_completed")?.as_bool()?;
        let state_display = entry_obj.get("state_display")?.as_str()?;
        if state_display.is_empty() {
            return None;
        }
        if run_id == Some(target_run_id) {
            matched_index = Some(index);
            matched_completed = state_is_completed;
            matched_display = state_display.to_owned();
        }
    }
    let (verified, status, vg, gates, rec_source, evidence_path) =
        if finish_present && finish_matches_target {
            let ok = failure_count == 0
                && missed_gates.is_empty()
                && (matched_index.is_none() || matched_completed);
            let rec = if has_finish_timestamp {
                "finish"
            } else if matched_index.is_some() {
                "registry"
            } else {
                "none"
            };
            (
                ok,
                if ok { "completed" } else { "failed" }.to_owned(),
                vibeguard_overall,
                missed_gates,
                rec,
                finish_path,
            )
        } else if matched_index.is_some() {
            (
                false,
                matched_display,
                None,
                Vec::new(),
                "registry",
                registry_path,
            )
        } else {
            (
                false,
                "missing".to_owned(),
                None,
                Vec::new(),
                "none",
                finish_path,
            )
        };
    Some(json!({
        "matched_registry_index": matched_index,
        "finish_verified": verified,
        "finish_status": status,
        "vibeguard_overall": vg,
        "remaining_gates": gates,
        "recorded_at_source": rec_source,
        "evidence_path": evidence_path,
    }))
}

#[cfg(test)]
#[path = "finish_status_policy_tests.rs"]
mod tests;
