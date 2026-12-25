//! owner: ExperienceEvalPolicy; allowed imports: serde_json, std::collections, crate::python_text, experience_eval_packet_policy;
//! forbidden imports: filesystem reads/writes, subprocesses, environment, or clocks;
//! callers/tests: scripts/agent_experience_eval.py, experience_eval_policy_tests.rs, test_agent_experience_eval_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_experience_eval tests.test_agent_experience_eval_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet};

#[path = "experience_eval_packet_policy.rs"]
mod packet;

pub(super) struct ExperienceEvalPolicy;

impl ExperienceEvalPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "experience-eval-cli-parse" => parse_cli(payload),
            "experience-eval-validate-observation" => validate_observation(payload),
            "experience-eval-validate-report-packet" => packet::validate_report_packet(payload),
            "experience-eval-classify-report" => classify_report(payload),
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

fn cli_reply(
    status: &str,
    action: &str,
    engine_root: Option<&str>,
    fixture: Option<&str>,
    use_default_engine: Option<bool>,
    error: Option<String>,
) -> Option<Value> {
    Some(json!({
        "status": status,
        "action": action,
        "engine_root": engine_root,
        "fixture": fixture,
        "use_default_engine": use_default_engine,
        "error": error,
    }))
}

fn cli_err(action: &str, error: String) -> Option<Value> {
    cli_reply("error", action, None, None, None, Some(error))
}

fn parse_cli(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let argv = str_list(obj, "argv")?;
    let default_engine = obj.get("default_engine_root")?.as_str()?;
    let default_fixture = obj.get("default_fixture")?.as_str()?;
    let prescan = obj.get("prescan_ambiguity")?.as_bool()?;
    let ambig =
        |tok: &str| format!("ambiguous option: {tok} could match --help, --engine-root, --fixture");
    if prescan {
        for tok in argv.iter().copied().take_while(|t| *t != "--") {
            if tok.starts_with("--=") {
                return cli_err("ambiguous_option", ambig(tok));
            }
        }
    }
    let (mut engine, mut fixture) = (default_engine, default_fixture);
    let (mut idx, mut after_sep) = (0usize, false);
    while idx < argv.len() {
        let tok = argv[idx];
        if after_sep {
            return cli_err(
                "unrecognized_option",
                format!("unrecognized arguments: {}", argv[idx..].join(" ")),
            );
        }
        if tok == "--" {
            after_sep = true;
            idx += 1;
            continue;
        }
        if tok.starts_with("--=") {
            return cli_err("ambiguous_option", ambig(tok));
        }
        if tok == "-h" || (tok.len() > 2 && "--help".starts_with(tok)) {
            return cli_reply("help", "help", None, None, None, None);
        }
        if !tok.starts_with("--") {
            return cli_err(
                "unrecognized_option",
                format!("unrecognized arguments: {}", argv[idx..].join(" ")),
            );
        }
        let (flag, inline) = tok
            .split_once('=')
            .map_or((tok, None), |(f, v)| (f, Some(v)));
        let target = if flag.len() > 2 && "--engine-root".starts_with(flag) {
            "--engine-root"
        } else if flag.len() > 2 && "--fixture".starts_with(flag) {
            "--fixture"
        } else {
            return cli_err(
                "unrecognized_option",
                format!("unrecognized arguments: {}", argv[idx..].join(" ")),
            );
        };
        let value = match inline {
            Some(v) => {
                idx += 1;
                v
            }
            None => {
                let Some(next) = argv
                    .get(idx + 1)
                    .copied()
                    .filter(|w| PythonText::ordinary_option_value(w))
                else {
                    return cli_err(
                        "missing_value",
                        format!("argument {target}: expected one argument"),
                    );
                };
                idx += 2;
                next
            }
        };
        if target == "--engine-root" {
            engine = value;
        } else {
            fixture = value;
        }
    }
    cli_reply(
        "ok",
        "run",
        Some(engine),
        Some(fixture),
        Some(engine == default_engine),
        None,
    )
}

fn validate_observation(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let record_ids: BTreeSet<&str> = str_list(obj, "record_ids")?.into_iter().collect();
    let rendered = str_list(obj, "rendered_ids")?;
    let (mut seen, mut dups) = (BTreeSet::new(), BTreeSet::new());
    for id in rendered {
        if !seen.insert(id) {
            dups.insert(id);
        }
    }
    if !dups.is_empty() {
        return Some(json!({
            "valid": false,
            "error": "engine rendered duplicate ids",
            "duplicate_ids": dups.into_iter().collect::<Vec<_>>(),
            "unknown_ids": [],
        }));
    }
    let unknown: Vec<&str> = seen
        .into_iter()
        .filter(|id| !record_ids.contains(id))
        .collect();
    if !unknown.is_empty() {
        return Some(json!({
            "valid": false,
            "error": "engine rendered an unknown fixture id",
            "duplicate_ids": [],
            "unknown_ids": unknown,
        }));
    }
    Some(json!({"valid": true, "error": Value::Null, "duplicate_ids": [], "unknown_ids": []}))
}

fn classify_report(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let case_count = usize::try_from(obj.get("case_count")?.as_u64()?).ok()?;
    let retrieval_count = usize::try_from(obj.get("retrieval_case_count")?.as_u64()?).ok()?;
    let metrics = obj.get("metrics")?.as_object()?;
    let irr_total = metrics.get("irrelevant_selections")?.as_u64()?;
    let miss_total = metrics.get("misses")?.as_u64()?;
    let (prec, rec) = (metrics.get("precision")?, metrics.get("recall")?);
    if !(prec.is_null() || prec.is_number()) || !(rec.is_null() || rec.is_number()) {
        return None;
    }
    let cases = obj.get("cases")?.as_array()?;
    if cases.len() != case_count {
        return None;
    }
    let (mut cat_counts, mut verdict_counts) = (
        BTreeMap::<&str, usize>::new(),
        BTreeMap::<&str, usize>::new(),
    );
    let (mut limits, mut verdicts, mut computed_retrieval) =
        (Vec::new(), Vec::with_capacity(case_count), 0usize);
    for item in cases {
        let row = item.as_object()?;
        let id = row.get("id")?.as_str()?;
        let cat = row.get("category")?.as_str()?;
        let irr = row.get("irrelevant_selections")?.as_u64()?;
        let miss = row.get("misses")?.as_u64()?;
        let has_app = row
            .get("applicability_expectation")
            .and_then(Value::as_str)
            .is_some_and(|s| !s.is_empty());
        *cat_counts.entry(cat).or_default() += 1;
        if cat != "listing" {
            computed_retrieval += 1;
        }
        if cat == "known_lexical_limit" {
            limits.push(id);
        }
        let verdict = match (cat, irr, miss) {
            ("listing", _, _) => "listing_excluded",
            ("known_lexical_limit", _, _) => "known_lexical_limit",
            (_, 0, 0) => "exact_match",
            (_, _, 0) => "false_inclusion_only",
            (_, 0, _) => "miss_only",
            _ => "mixed_error",
        };
        *verdict_counts.entry(verdict).or_default() += 1;
        verdicts.push(json!({
            "id": id,
            "category": cat,
            "verdict": verdict,
            "has_applicability_expectation": has_app,
        }));
    }
    if computed_retrieval != retrieval_count {
        return None;
    }
    let overall = if retrieval_count == 0 {
        "empty_retrieval"
    } else if prec.is_null() && rec.is_null() {
        "unknown_denominators"
    } else if irr_total == 0 && miss_total == 0 {
        "perfect"
    } else {
        "degraded"
    };
    Some(json!({
        "overall_status": overall,
        "case_count": case_count,
        "retrieval_case_count": retrieval_count,
        "category_counts": cat_counts,
        "verdict_counts": verdict_counts,
        "limitation_case_ids": limits,
        "case_verdicts": verdicts,
    }))
}

#[cfg(test)]
#[path = "experience_eval_policy_tests.rs"]
mod tests;
