//! owner: Markdown link eligibility and fragment splitting;
//! allowed imports: PythonText, serde_json;
//! forbidden imports: filesystem, process;
//! callers/tests: migrate_skill_bundles, test_migrate_skill_bundles_policy_native;
//! verification: focused skill bundle tests and rustfmt.

use crate::python_text::PythonText;
use serde_json::{json, Value};

fn has_scheme(target: &str) -> bool {
    target.split_once(':').is_some_and(|(scheme, _)| {
        scheme.starts_with(|c: char| c.is_ascii_alphabetic())
            && scheme
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"+.-".contains(&c))
    })
}

pub(super) struct LinkCandidates;

impl LinkCandidates {
    pub(super) fn local(raw: &str) -> Option<(&str, &str)> {
        let link = raw.trim_matches(PythonText::whitespace);
        let (target, rest) = link.split_at(link.find('#').unwrap_or(link.len()));
        (!target.is_empty() && !has_scheme(target)).then_some((target, rest))
    }

    pub(super) fn plan(payload: &Value) -> Option<Value> {
        let links = payload.get("links")?.as_array()?;
        if payload.as_object()?.len() != 1 || links.len() > 4096 {
            return None;
        }
        let mut candidates = Vec::with_capacity(links.len());
        for raw in links {
            candidates.push(Self::local(raw.as_str()?));
        }
        Some(json!({"candidates": candidates}))
    }
}
