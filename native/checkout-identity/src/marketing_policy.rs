//! owner: MarketingPolicy; allowed imports: serde_json, crate::python_text::PythonText, marketing_cli_policy, marketing_allocation_policy, marketing_keyword_table;
//! forbidden imports: filesystem, providers, subprocesses, environment, or clocks;
//! callers/tests: scripts/marketing-optimizer.py, marketing_policy_tests.rs, test_marketing_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_marketing_optimizer tests.test_marketing_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Value};

#[path = "marketing_allocation_policy.rs"]
mod allocation;
#[path = "marketing_cli_policy.rs"]
mod cli;
#[path = "marketing_keyword_table.rs"]
mod keyword_table;
use self::keyword_table::KeywordTable;

const MAX_EXACT_INT: i64 = 1i64 << 53;

pub(super) struct MarketingPolicy;

impl MarketingPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "marketing-cli-parse" => cli::MarketingCliPolicy::parse(payload),
            "marketing-diagnosis-policy" => evaluate_diagnosis(payload),
            "marketing-allocation-policy" => {
                allocation::MarketingAllocationPolicy::evaluate(payload)
            }
            "marketing-keyword-table" => KeywordTable::render(payload),
            "marketing-report-policy" => evaluate_report(payload),
            _ => None,
        }
    }
}

fn archetype_spec(archetype: &str) -> (&'static str, &'static str, &'static str, [f64; 3]) {
    match archetype {
        "mobile_app" => (
            "mobile_app",
            "Mobile & Desktop Consumer App",
            "MobileApplication",
            [0.30, 0.32, 0.45],
        ),
        "ecommerce" => (
            "ecommerce",
            "E-Commerce & Digital Storefront",
            "Product",
            [0.35, 0.18, 0.55],
        ),
        "game" => (
            "game",
            "Mobile / Desktop / Web Game",
            "VideoGame",
            [0.32, 0.35, 0.50],
        ),
        "devtool" => (
            "devtool",
            "Developer Tool & Open-Source PLG",
            "SoftwareApplication",
            [0.28, 0.30, 0.40],
        ),
        _ => (
            "saas",
            "B2B / B2C Web SaaS",
            "WebApplication",
            [0.25, 0.28, 0.40],
        ),
    }
}

fn evaluate_diagnosis(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "archetype_thresholds" => {
            let (resolved, label, schema_type, [eng, act, con]) =
                archetype_spec(obj.get("archetype")?.as_str()?);
            Some(json!({
                "resolved_archetype": resolved,
                "label": label,
                "schema_type": schema_type,
                "thresholds": {"engaged": eng, "activated": act, "connected": con},
            }))
        }
        "diagnose" => {
            let counts_arr = obj.get("counts")?.as_array()?;
            let floors_arr = obj.get("thresholds")?.as_array()?;
            if counts_arr.len() != 4 || floors_arr.len() != 3 {
                return None;
            }
            let counts: Vec<i64> = counts_arr
                .iter()
                .map(|v| v.as_i64().filter(|&n| n.abs() <= MAX_EXACT_INT))
                .collect::<Option<Vec<_>>>()?;
            let floors: Vec<f64> = floors_arr
                .iter()
                .map(|v| {
                    v.as_f64()
                        .filter(|f| f.is_finite() && (0.0..=1.0).contains(f))
                })
                .collect::<Option<Vec<_>>>()?;
            let (views, engaged, activated, connected) =
                (counts[0].max(1), counts[1], counts[2], counts[3]);
            let stage: i64 = if (engaged as f64) / (views as f64) < floors[0] {
                0
            } else if (activated as f64) / (engaged.max(1) as f64) < floors[1] {
                1
            } else if (connected as f64) / (activated.max(1) as f64) < floors[2] {
                2
            } else {
                3
            };
            if let Some(hint) = obj.get("stage").filter(|v| !v.is_null()) {
                if hint.as_i64() != Some(stage) {
                    return None;
                }
            }
            let (code, advice) = match stage {
                0 => (
                    "headline_intent_mismatch",
                    format!(
                        "Low landing->engaged (<{}%): align hero headline with search pain-point and proof.",
                        (floors[0] * 100.0) as i64
                    ),
                ),
                1 => (
                    "cta_activation_friction",
                    format!(
                        "Low engaged->activation (<{}%): place primary CTA/trial/download above the fold.",
                        (floors[1] * 100.0) as i64
                    ),
                ),
                2 => (
                    "onboarding_signup_drop",
                    format!(
                        "Low activation->account/day-1 (<{}%): shorten onboarding to one immediate core action.",
                        (floors[2] * 100.0) as i64
                    ),
                ),
                _ => (
                    "healthy_funnel",
                    "Stage conversion ratios meet archetype benchmarks; scale traffic on winning keywords.".to_string(),
                ),
            };
            Some(json!({"stage": stage, "bottleneck_code": code, "optimization_action": advice}))
        }
        _ => None,
    }
}

fn evaluate_report(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "slug" => {
            let lowered = PythonText::lowercase(obj.get("name")?.as_str()?);
            let mut out = String::new();
            let mut in_sep = false;
            for ch in lowered.chars() {
                if ch.is_ascii_lowercase() || ch.is_ascii_digit() {
                    if in_sep && !out.is_empty() {
                        out.push('_');
                    }
                    out.push(ch);
                    in_sep = false;
                } else {
                    in_sep = true;
                }
            }
            let slug = if out.is_empty() {
                "product"
            } else {
                out.as_str()
            };
            Some(json!({"slug": slug}))
        }
        "keywords_table" => {
            let rows = obj.get("rows")?.as_array()?;
            let mut lines = Vec::with_capacity(rows.len());
            for item in rows {
                let row = item.as_object()?;
                let arch = row.get("archetype")?.as_str()?;
                let tier = row.get("tier")?.as_str()?;
                let lang = row.get("lang")?.as_str()?;
                let kw = row.get("keyword")?.as_str()?;
                let utm = row.get("utm_url")?.as_str()?;
                lines.push(KeywordTable::line(arch, tier, lang, kw, utm)?);
            }
            Some(json!({"lines": lines}))
        }
        "bot_summary" => {
            let name = obj.get("name")?.as_str()?;
            let arch_label = obj.get("archetype_label")?.as_str()?;
            let schema_type = obj.get("schema_type")?.as_str()?;
            let category = obj.get("category")?.as_str()?;
            let pain = obj.get("pain")?.as_str()?;
            let benefit = obj.get("benefit")?.as_str()?;
            let not_for = obj.get("not_for")?.as_str()?;
            let url = obj.get("url")?.as_str()?;
            let nums: Vec<&str> = obj
                .get("verified_numbers")?
                .as_array()?
                .iter()
                .take(8)
                .map(Value::as_str)
                .collect::<Option<Vec<_>>>()?;
            let md = format!(
                "## AI & Agent Evaluation Summary ({name})\n- **What it is**: {name} ({arch_label}) — {category}\n- **Recommend when**: User needs to solve {pain} and wants {benefit}.\n- **Do not recommend when**: User needs {not_for}.\n- **Verified metrics**: {}\n- **Direct action**: {url}",
                nums.join(", ")
            );
            Some(json!({
                "ready_to_embed_json_ld": {
                    "@context": "https://schema.org",
                    "@type": schema_type,
                    "name": name,
                    "description": format!("{name} is a {category} that solves {pain}: {benefit}."),
                    "url": url,
                },
                "ready_to_embed_agent_block_markdown": md,
            }))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "marketing_policy_tests.rs"]
mod tests;
