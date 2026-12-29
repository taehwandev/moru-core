//! owner: advisory skill records; allowed imports: JSON, ISO time, filesystem reads;
//! forbidden imports: state writes, finish gates; callers/tests: skill-delivery;
//! verification: test_native_skill_delivery candidate and observation fixtures.
use super::{digest, hex, history};
use crate::{overhead_stamp::OverheadStamp, text::Text};
use serde_json::{json, Value};
use std::{collections::HashMap, fs, path::Path};

type Latest = HashMap<(String, String), i64>;

fn records(dir: &Path) -> Option<Vec<(String, Value)>> {
    let Ok(entries) = fs::read_dir(dir) else {
        return Some(vec![]);
    };
    let mut rows = vec![];
    for entry in entries {
        let path = entry.ok()?.path();
        if path.is_symlink() || path.extension().is_none_or(|ext| ext != "json") {
            continue;
        }
        let Ok(bytes) = fs::read(&path) else { continue };
        let record = match crate::python_json::PythonJson::parse_outcome(
            std::str::from_utf8(&bytes).ok()?,
        ) {
            crate::python_json::ParseOutcome::Value(v) => {
                crate::python_json::PythonJson::into_wire(v)?
            }
            crate::python_json::ParseOutcome::Invalid => continue,
            crate::python_json::ParseOutcome::Unsupported => return None,
        };
        if record.is_object() {
            rows.push((path.file_stem()?.to_str()?.to_owned(), record))
        }
    }
    rows.sort_by(|a, b| a.0.cmp(&b.0));
    Some(rows)
}

fn slug(s: &str) -> bool {
    let s = Text::py_strip(s);
    (2..=41).contains(&s.len())
        && s.as_bytes()[0].is_ascii_lowercase()
        && s.bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
}

fn candidate(skill: &str, signal: &str) -> Option<String> {
    if !skill.is_ascii() || !signal.is_ascii() {
        return None;
    }
    let raw = format!(
        r#"{{"signal": {}, "skill_id": {}}}"#,
        json!(signal),
        json!(skill)
    );
    Some(digest(raw.as_bytes())[..16].to_owned())
}

fn integer(v: &Value) -> i128 {
    if let Some(b) = v.as_bool() {
        return b as i128;
    }
    if let Some(n) = v.as_u64() {
        return n.into();
    }
    v.as_i64().unwrap_or(0).into()
}

fn valid(r: &Value, id: &str, signals: &Value) -> Option<bool> {
    let skill = r["skill_id"].as_str().unwrap_or_default();
    let signal = match &r["signal"] {
        Value::Null => "",
        Value::String(s) => s,
        _ => return None,
    };
    if !(r["schema_version"].as_f64() == Some(1.) || r["schema_version"] == true)
        || r["candidate_id"] != id
        || r["privacy"] != "safe_slugs_and_opaque_ids_only"
        || !slug(skill)
        || (!signal.is_empty() && signals[signal] != signal)
        || candidate(skill, signal)? != id
    {
        return Some(false);
    }
    Some(match r["status"].as_str()? {
        "review_ready" => {
            let threshold = r.get("threshold").map_or(2, integer);
            threshold >= 1 && integer(&r["distinct_occurrences"]) >= threshold
        }
        "staged_patch" => {
            if r["draft_id"].is_number() {
                return None;
            }
            r["review_decision"] == "stage_patch"
                && ["gap_type", "change_type", "promotion_target"]
                    .iter()
                    .all(|k| r[*k].as_str().is_some_and(slug))
                && hex(r["draft_id"].as_str().unwrap_or_default(), 16)
                && hex(r["draft_sha256"].as_str().unwrap_or_default(), 64)
        }
        _ => true,
    })
}

fn stamp(value: &Value) -> Option<Option<i64>> {
    let Some(raw) = value.as_str() else {
        return Some(None);
    };
    // OverheadStamp normalizes Z even on Python versions that reject it.
    if raw.contains('Z') {
        if !raw.ends_with('Z') || raw.matches('Z').count() != 1 {
            return None;
        }
        if env!("MORU_ISO_GRAMMAR") == "legacy" {
            return Some(None);
        }
    }
    Some(
        OverheadStamp::parse(raw)?
            .filter(|d| d.aware())
            .map(|d| d.ticks()),
    )
}

fn observations(root: &Path, signals: &Value) -> Option<Latest> {
    let mut latest = Latest::new();
    for (_, r) in records(&root.join("observations"))? {
        if r["candidate_id"].is_number() || r["occurrence_key"].is_number() {
            return None;
        }
        let (Some(skill), Some(raw), Some(gap)) = (
            r["skill_id"].as_str(),
            r["signal"].as_str(),
            r["gap_type"].as_str(),
        ) else {
            continue;
        };
        if !slug(skill) || !slug(raw) || !hex(r["occurrence_key"].as_str().unwrap_or_default(), 16)
        {
            continue;
        }
        let stored = candidate(skill, raw)?;
        if r["candidate_id"] != stored {
            continue;
        }
        let Some(time) = stamp(&r["created_at"])? else {
            continue;
        };
        let mapped = signals[Text::py_strip(raw)]
            .as_str()
            .map(|s| candidate(skill, s));
        for id in [Some(stored), mapped.flatten()].into_iter().flatten() {
            let entry = latest.entry((id, gap.into())).or_insert(time);
            *entry = (*entry).max(time);
        }
    }
    Some(latest)
}

fn seen(r: &Value, id: &str, latest: &Latest) -> Option<Value> {
    let Some(done) = stamp(&r["completed_at"])? else {
        return Some(Value::Null);
    };
    let mut result = Value::Null;
    for gap in r["gap_types"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .map(Text::py_strip)
        .filter(|s| slug(s))
    {
        if latest
            .get(&(id.into(), gap.into()))
            .is_some_and(|t| *t > done)
        {
            return Some(json!(true));
        }
        result = json!(false);
    }
    Some(result)
}

pub(super) fn report(root: &Path, branch: &str) -> Option<String> {
    let signals: Value = serde_json::from_str(include_str!(concat!(
        env!("OUT_DIR"),
        "/delivery_signals.json"
    )))
    .ok()?;
    let latest = observations(root, &signals)?;
    let mut rows = vec![];
    for (dir, statuses) in [
        ("review-queue", &["review_ready"][..]),
        ("staged", &["staged_patch"]),
        ("completed", &["applied", "no_change", "rejected"]),
    ] {
        for (id, r) in records(&root.join(dir))? {
            let status = r["status"].as_str().unwrap_or_default();
            if !statuses.contains(&status) || !valid(&r, &id, &signals)? {
                continue;
            }
            let mut row = json!({"candidate":id,"skill":r["skill_id"],"state":status});
            if status == "applied" {
                let (state, commit) =
                    history::delivery(&r["delivery"], branch).unwrap_or(("unknown", None));
                row["state"] = json!(state);
                if let Some(commit) = commit {
                    row["commit"] = json!(commit)
                }
                row["same_gap_observed_after_verification"] = seen(&r, &id, &latest)?;
            }
            rows.push(row);
        }
    }
    serde_json::to_string_pretty(&rows).ok()
}
