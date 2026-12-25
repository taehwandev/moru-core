//! owner: PathClaimPolicy; allowed imports: serde_json, crate::python_text::PythonText, and child path_claim_cli_policy;
//! forbidden imports: filesystem, process, environment, clocks, shells or state writers;
//! callers/tests: scripts/path_claims.py, path_claim_policy_tests.rs, test_path_claims_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_path_claims tests.test_path_claims_policy_native.

use serde_json::{json, Map, Value};

#[path = "path_claim_cli_policy.rs"]
mod cli;

pub(super) struct PathClaimPolicy;

impl PathClaimPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "path-claim-cli-parse" => cli::PathClaimCliPolicy::parse(payload),
            "path-claim-overlap-classify" => classify_overlap(payload),
            "path-claim-lease-policy" => evaluate_lease(payload),
            "path-claim-report-format" => format_report(payload),
            _ => None,
        }
    }
}

fn opt_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => Some(Some(s.as_str())),
        _ => None,
    }
}

fn opt_f64(obj: &Map<String, Value>, key: &str) -> Option<Option<f64>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::Number(n)) => n.as_f64().filter(|v| v.is_finite()).map(Some),
        _ => None,
    }
}

fn str_vec(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn paths_overlap(first: &str, second: &str) -> bool {
    let sub = |p: &str, parent: &str| p.strip_prefix(parent).is_some_and(|t| t.starts_with('/'));
    first == "." || second == "." || first == second || sub(first, second) || sub(second, first)
}

fn classify_overlap(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "pair" => Some(json!({
            "overlaps": paths_overlap(obj.get("first")?.as_str()?, obj.get("second")?.as_str()?)
        })),
        "conflicts" => {
            let (claims, wanted) = (obj.get("claims")?.as_array()?, str_vec(obj.get("wanted")?)?);
            let (holder, now) = (obj.get("holder")?.as_str()?, opt_f64(obj, "now")?);
            let (mut active, mut expired, mut blocking) = (Vec::new(), Vec::new(), Vec::new());
            for (idx, item) in claims.iter().enumerate() {
                let claim = item.as_object()?;
                if let Some(now_ts) = now {
                    if !opt_f64(claim, "expires_epoch")?.is_some_and(|ts| ts > now_ts) {
                        expired.push(idx);
                        continue;
                    }
                }
                active.push(idx);
                if opt_str(claim, "holder")? != Some(holder) {
                    let path = claim.get("path")?.as_str()?;
                    if wanted.iter().any(|w| paths_overlap(path, w)) {
                        blocking.push(idx);
                    }
                }
            }
            Some(
                json!({"active_indices": active, "expired_indices": expired, "blocking_indices": blocking}),
            )
        }
        "arbitrate" => {
            let (claims, wanted) = (obj.get("claims")?.as_array()?, str_vec(obj.get("wanted")?)?);
            let (holder, started) = (obj.get("holder")?.as_str()?, obj.get("started")?.as_str()?);
            let (mut blocking, mut lost) = (Vec::new(), Vec::new());
            for (idx, item) in claims.iter().enumerate() {
                let claim = item.as_object()?;
                let claim_holder = opt_str(claim, "holder")?;
                if claim_holder == Some(holder) {
                    continue;
                }
                let path = claim.get("path")?.as_str()?;
                if !wanted.iter().any(|w| paths_overlap(path, w)) {
                    continue;
                }
                blocking.push(idx);
                if (
                    opt_str(claim, "since")?.unwrap_or(""),
                    claim_holder.unwrap_or(""),
                ) < (started, holder)
                {
                    lost.push(idx);
                }
            }
            Some(json!({"blocking_indices": blocking, "lost_indices": lost}))
        }
        "release_select" => {
            let (claims, holder) = (obj.get("claims")?.as_array()?, obj.get("holder")?.as_str()?);
            let targets = match obj.get("paths")? {
                Value::Null => None,
                value => Some(str_vec(value)?),
            };
            let (mut owned, mut refused) = (Vec::new(), Vec::new());
            for (idx, item) in claims.iter().enumerate() {
                let claim = item.as_object()?;
                let path = claim.get("path")?.as_str()?;
                if targets.as_ref().is_some_and(|list| !list.contains(&path)) {
                    continue;
                }
                if opt_str(claim, "holder")? == Some(holder) {
                    owned.push(idx);
                } else if targets.is_some() {
                    refused.push(idx);
                }
            }
            Some(json!({"owned_indices": owned, "refused_indices": refused}))
        }
        _ => None,
    }
}

fn valid_scan_row(row: &Value) -> bool {
    let Some([name, expiry, raw]) = row.as_array().map(Vec::as_slice) else {
        return false;
    };
    name.as_str()
        .is_some_and(|n| !n.contains('/') && n.ends_with(".json"))
        && ((expiry.is_null() && raw.is_null()) || (expiry.is_number() && raw.is_string()))
}

fn evaluate_lease(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "scan_row_valid" => Some(json!({"valid": valid_scan_row(obj.get("row")?)})),
        "renewal" => {
            let (existing_holder, existing_since) = (
                opt_str(obj, "existing_holder")?,
                opt_str(obj, "existing_since")?,
            );
            let (holder, now_iso, expires_iso) = (
                obj.get("holder")?.as_str()?,
                obj.get("now_iso")?.as_str()?,
                obj.get("expires_iso")?.as_str()?,
            );
            let (allowed, action, since, expires) = match existing_holder {
                None => (true, "create", Some(now_iso), Some(expires_iso)),
                Some(owner) if owner == holder => (
                    true,
                    "renew",
                    Some(existing_since.unwrap_or(now_iso)),
                    Some(expires_iso),
                ),
                Some(_) => (false, "conflict", None, None),
            };
            Some(json!({"allowed": allowed, "action": action, "since": since, "expires": expires}))
        }
        "wait_step" => {
            let finite = |k| obj.get(k)?.as_f64().filter(|v| v.is_finite());
            let (now, infinite) = (finite("now")?, obj.get("infinite_deadline")?.as_bool()?);
            let interval = finite("interval_seconds").filter(|v| *v > 0.0)?;
            let min_sleep = finite("min_sleep_seconds").filter(|v| *v > 0.0)?;
            let step = |timed_out, use_native_wait, sleep_seconds| {
                Some(
                    json!({"timed_out": timed_out, "use_native_wait": use_native_wait, "sleep_seconds": sleep_seconds}),
                )
            };
            if infinite {
                return step(false, false, interval);
            }
            let deadline = finite("deadline")?;
            if now >= deadline {
                return step(true, false, 0.0);
            }
            let rem = deadline - now;
            step(false, rem > 0.0, interval.min(rem.max(min_sleep)))
        }
        _ => None,
    }
}

fn claim_field_text(claim: &Map<String, Value>, key: &str) -> Option<String> {
    match claim.get(key) {
        None | Some(Value::Null) => Some("None".to_string()),
        Some(Value::String(s)) => Some(s.clone()),
        Some(Value::Bool(b)) => Some(if *b { "True" } else { "False" }.to_string()),
        Some(Value::Number(n)) if n.is_i64() || n.is_u64() => Some(n.to_string()),
        _ => None,
    }
}

fn describe_claim(value: &Value) -> Option<String> {
    let claim = value.as_object()?;
    Some(format!(
        "held by {} since {}: {}",
        claim_field_text(claim, "holder")?,
        claim_field_text(claim, "since")?,
        claim_field_text(claim, "path")?,
    ))
}

fn report_out(exit_code: i64, lines: Vec<String>, stderr: Option<&str>) -> Value {
    json!({"exit_code": exit_code, "lines": lines, "stderr": stderr})
}

fn format_report(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "describe" => Some(json!({"line": describe_claim(obj.get("claim")?)?})),
        "claim" => {
            let (holder, paths, blocking) = (
                obj.get("holder")?.as_str()?,
                str_vec(obj.get("paths")?)?,
                obj.get("blocking")?.as_array()?,
            );
            Some(if blocking.is_empty() {
                report_out(
                    0,
                    paths
                        .into_iter()
                        .map(|p| format!("claimed by {holder}: {p}"))
                        .collect(),
                    None,
                )
            } else {
                report_out(
                    3,
                    blocking
                        .iter()
                        .map(describe_claim)
                        .collect::<Option<Vec<_>>>()?,
                    None,
                )
            })
        }
        "release" => {
            if obj.get("paths_empty")?.as_bool()? {
                return Some(report_out(
                    2,
                    Vec::new(),
                    Some("release needs --path or --all"),
                ));
            }
            let refused = obj.get("refused")?.as_array()?;
            let lines = refused
                .iter()
                .map(describe_claim)
                .collect::<Option<Vec<_>>>()?;
            Some(report_out(
                if refused.is_empty() { 0 } else { 3 },
                lines,
                None,
            ))
        }
        "status" => {
            let (claims, as_json) = (
                obj.get("claims")?.as_array()?,
                obj.get("as_json")?.as_bool()?,
            );
            let mut indexed = claims
                .iter()
                .enumerate()
                .map(|(idx, item)| Some((item.as_object()?.get("path")?.as_str()?, idx, item)))
                .collect::<Option<Vec<_>>>()?;
            indexed.sort_by(|a, b| a.0.cmp(b.0));
            let sorted_indices: Vec<usize> = indexed.iter().map(|(_, idx, _)| *idx).collect();
            let lines = if as_json {
                Vec::new()
            } else if indexed.is_empty() {
                vec!["no active claims".to_string()]
            } else {
                indexed
                    .iter()
                    .map(|(_, _, item)| {
                        Some(format!(
                            "{} (expires {})",
                            describe_claim(item)?,
                            claim_field_text(item.as_object()?, "expires")?
                        ))
                    })
                    .collect::<Option<Vec<_>>>()?
            };
            Some(json!({"exit_code": 0, "sorted_indices": sorted_indices, "lines": lines}))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "path_claim_policy_tests.rs"]
mod tests;
