//! owner: OverheadReportPolicy; allowed imports: serde_json, std::collections, std::path;
//! forbidden imports: filesystem reads/writes, subprocesses, environment, or clocks;
//! callers/tests: scripts/moru_overhead_report.py, overhead_report_policy_tests.rs, test_moru_overhead_report_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_moru_overhead_report tests.test_moru_overhead_report_policy_native.

use serde_json::{json, Map, Value};
use std::collections::BTreeMap;
use std::path::Path;

const COMPARE_SHARE_KEYS: &[&str] = &[
    "lifecycle_share_of_tool_calls_pct",
    "guidance_read_share_of_reads_pct",
    "injected_tokens_vs_new_input_pct",
];
const COMPARE_MEDIAN_KEYS: &[&str] = &["lifecycle_total", "moru_injected_tokens_est"];

pub(super) struct OverheadReportPolicy;

impl OverheadReportPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "overhead-report-cli-plan" => plan_cli(payload),
            "overhead-report-filter-candidates" => filter_candidates(payload),
            "overhead-report-budget-classify" => classify_budget(payload),
            "overhead-report-project-summary" => project_summary(payload),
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

fn opt_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => Some(Some(s.as_str())),
        _ => None,
    }
}

fn finite_f64(value: &Value) -> Option<f64> {
    value.as_f64().filter(|v| v.is_finite())
}

fn round2(value: f64) -> Option<f64> {
    if !value.is_finite() {
        return None;
    }
    let rounded: f64 = format!("{value:.2}").parse().ok()?;
    rounded
        .is_finite()
        .then_some(if rounded == 0.0 { 0.0 } else { rounded })
}

fn resolve_default_root(checkout: &str) -> String {
    let path = Path::new(checkout);
    if let Some(container) = path.parent() {
        if let Some(name) = container.file_name().and_then(|s| s.to_str()) {
            if let Some(stem) = name.strip_suffix("-worktrees").filter(|s| !s.is_empty()) {
                return container
                    .with_file_name(stem)
                    .to_string_lossy()
                    .into_owned();
            }
        }
    }
    checkout.to_string()
}

fn plan_cli(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let checkout = obj.get("checkout_path")?.as_str()?;
    let moru_root = opt_str(obj, "moru_root")?;
    let aliases = str_list(obj, "alias_roots")?;
    let isolated = obj.get("isolated")?.as_bool()?;
    let encoding = opt_str(obj, "stdout_encoding")?;
    let backend = obj.get("launcher_backend")?.as_str()?;
    let has_loader = obj.get("has_loader")?.as_bool()?;
    let out = opt_str(obj, "out")?.filter(|s| !s.is_empty());
    let md = opt_str(obj, "md")?.filter(|s| !s.is_empty());

    let default_root = resolve_default_root(checkout);
    let effective = moru_root.unwrap_or(&default_root);
    let mut normalized = Vec::new();
    for root in std::iter::once(effective).chain(aliases) {
        if !root.is_empty() {
            normalized.push(root.trim_end_matches('/'));
        }
    }
    let eligible = has_loader
        && isolated
        && encoding == Some("utf-8")
        && matches!(backend, "auto" | "rust")
        && out.is_none()
        && md.is_none();
    let output_mode = match (out.is_some(), md.is_some()) {
        (true, true) => "both",
        (true, false) => "json_file",
        (false, true) => "stdout_and_md",
        (false, false) => "stdout_only",
    };
    Some(json!({
        "default_moru_root": &default_root,
        "effective_moru_root": effective,
        "normalized_roots": normalized,
        "native_stdout_eligible": eligible,
        "output_mode": output_mode,
    }))
}

fn filter_candidates(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let since = finite_f64(obj.get("since_epoch")?)?;
    let excludes = str_list(obj, "exclude_sessions")?;
    let batch_size = usize::try_from(obj.get("batch_size")?.as_u64()?)
        .ok()
        .filter(|&n| n >= 1)?;
    let candidates = obj.get("candidates")?.as_array()?;
    let mut eligible = Vec::new();
    let mut skipped = BTreeMap::<&str, usize>::new();
    for item in candidates {
        let row = item.as_object()?;
        let path = row.get("path")?.as_str()?;
        let basename = row.get("basename")?.as_str()?;
        let readable = row.get("readable")?.as_bool()?;
        if !readable {
            *skipped.entry("unreadable").or_default() += 1;
            continue;
        }
        let mtime = finite_f64(row.get("mtime_epoch")?)?;
        if mtime < since {
            *skipped.entry("before_window").or_default() += 1;
        } else if excludes.iter().any(|skip| basename.contains(skip)) {
            *skipped.entry("excluded_session").or_default() += 1;
        } else {
            eligible.push(path);
        }
    }
    let batches: Vec<&[&str]> = eligible.chunks(batch_size).collect();
    Some(json!({
        "eligible_paths": &eligible,
        "batches": batches,
        "skipped_counts": skipped,
        "total_candidates": candidates.len(),
        "eligible_count": eligible.len(),
    }))
}

fn classify_budget(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let group = obj.get("group")?.as_object()?;
    let sessions = group.get("sessions")?.as_u64()?;
    let latency = obj.get("hook_latency_ms")?.as_object()?;
    let thresholds = obj.get("thresholds")?.as_object()?;
    let max_lifecycle = finite_f64(thresholds.get("max_lifecycle_share_pct")?)?;
    let max_injected = finite_f64(thresholds.get("max_injected_tokens_pct")?)?;
    let max_p90_limit = finite_f64(thresholds.get("max_hook_p90_ms")?)?;
    if max_lifecycle < 0.0 || max_injected < 0.0 || max_p90_limit < 0.0 {
        return None;
    }
    if sessions == 0 {
        return Some(json!({
            "status": "empty",
            "sessions": 0,
            "findings": [],
            "slow_hooks": [],
            "max_hook_p90_ms": Value::Null,
        }));
    }
    let lifecycle_share = finite_f64(group.get("lifecycle_share_of_tool_calls_pct")?)?;
    let injected_share = finite_f64(group.get("injected_tokens_vs_new_input_pct")?)?;
    let denials = group
        .get("moru_hook_denials")?
        .as_object()?
        .get("sum")
        .and_then(finite_f64)
        .unwrap_or(0.0);
    let blocks = group
        .get("stop_hook_blocks")?
        .as_object()?
        .get("sum")
        .and_then(finite_f64)
        .unwrap_or(0.0);

    let mut max_p90: Option<f64> = None;
    let mut slow_hooks = Vec::new();
    for (hook, stats) in latency {
        let map = stats.as_object()?;
        if map.get("n").and_then(Value::as_u64).unwrap_or(0) == 0 {
            continue;
        }
        if let Some(p90) = map.get("p90").and_then(finite_f64) {
            max_p90 = Some(max_p90.map_or(p90, |cur| cur.max(p90)));
            if p90 > max_p90_limit {
                slow_hooks.push(hook.as_str());
            }
        }
    }
    slow_hooks.sort_unstable();
    let mut findings = Vec::new();
    let mut over_budget = false;
    if lifecycle_share > max_lifecycle {
        findings.push("lifecycle_share_over_budget");
        over_budget = true;
    }
    if injected_share > max_injected {
        findings.push("injected_tokens_over_budget");
        over_budget = true;
    }
    if !slow_hooks.is_empty() {
        findings.push("hook_p90_latency_over_budget");
        over_budget = true;
    }
    if denials > 0.0 {
        findings.push("moru_hook_denials_present");
    }
    if blocks > 0.0 {
        findings.push("stop_hook_blocks_present");
    }
    let status = if over_budget {
        "over_budget"
    } else if !findings.is_empty() {
        "elevated"
    } else {
        "healthy"
    };
    Some(json!({
        "status": status,
        "sessions": sessions,
        "findings": findings,
        "slow_hooks": slow_hooks,
        "max_hook_p90_ms": max_p90,
    }))
}

fn delta_row(before: f64, after: f64) -> Option<Value> {
    let delta = round2(after - before)?;
    let direction = if delta < 0.0 {
        "improved"
    } else if delta > 0.0 {
        "regressed"
    } else {
        "unchanged"
    };
    Some(json!({"before": before, "after": after, "delta": delta, "direction": direction}))
}

fn project_summary(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "summary" => {
            let report = obj.get("report")?.as_object()?;
            let mut counts = BTreeMap::new();
            for group in ["all", "moru_core", "other_projects"] {
                let n = report.get(group)?.as_object()?.get("sessions")?.as_u64()?;
                counts.insert(group, n);
            }
            let timings = report
                .get("timings_jsonl")?
                .as_object()?
                .get("records")?
                .as_u64()?;
            let has_leaders = !report.get("top_policy_notes")?.as_array()?.is_empty()
                || !report.get("top_hook_denials")?.as_array()?.is_empty();
            Some(json!({
                "sessions_by_group": counts,
                "timings_records": timings,
                "has_timings": timings > 0,
                "has_leaders": has_leaders,
            }))
        }
        "compare" => {
            let before = obj.get("before")?.as_object()?;
            let after = obj.get("after")?.as_object()?;
            let mut deltas = Map::new();
            for &key in COMPARE_SHARE_KEYS {
                let row = delta_row(finite_f64(before.get(key)?)?, finite_f64(after.get(key)?)?)?;
                deltas.insert(key.into(), row);
            }
            for &key in COMPARE_MEDIAN_KEYS {
                let b = finite_f64(before.get(key)?.as_object()?.get("median")?)?;
                let a = finite_f64(after.get(key)?.as_object()?.get("median")?)?;
                deltas.insert(format!("{key}_median"), delta_row(b, a)?);
            }
            Some(json!({"deltas": Value::Object(deltas)}))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "overhead_report_policy_tests.rs"]
mod tests;
