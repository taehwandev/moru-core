//! owner: completion-probe adapters for project-discover registry normalization, name/path matching, candidate ranking, and output dispatch.
//! allowed imports: serde_json, std collections/path, private discovery_output_format submodule, and crate discovery_candidates/discovery_registry/python_text owners.
//! forbidden imports: filesystem writes, process execution, environment, and caches.
//! callers/tests: completion_process, project-discover, agent_project_discovery/search/types, and discovery parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "discovery_output_format.rs"]
mod output_format;

use crate::{
    discovery_candidates::Candidates, discovery_registry::Registry, python_text::PythonText,
};
use output_format::DiscoveryOutputFormat;
use serde_json::{json, Map, Value};
use std::{collections::BTreeSet, path::Path};

const MAX_CANDIDATES: usize = 512;
const MAX_REQUEST_LEN: usize = 16_384;

pub(super) struct DiscoveryPolicyProbe;

impl DiscoveryPolicyProbe {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "project-discover-normalize-registry" => Self::normalize_registry(payload),
            "project-discover-match-name" => Self::match_name(payload),
            "project-discover-rank-candidates" => Self::rank_candidates(payload),
            "project-discover-format-output" => DiscoveryOutputFormat::format(payload),
            _ => None,
        }
    }

    fn normalize_registry(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 1 {
            return None;
        }
        let arr = |m: &Map<String, Value>, k: &str| {
            m.get(k)
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default()
        };
        let (projects, search_roots, workspace_groups) = match obj.get("raw")? {
            Value::Array(items) => (items.clone(), Vec::new(), Vec::new()),
            Value::Object(map) => (
                arr(map, "projects"),
                arr(map, "search_roots"),
                arr(map, "workspace_groups"),
            ),
            _ => (Vec::new(), Vec::new(), Vec::new()),
        };
        let search_root_strings: Vec<&str> =
            search_roots.iter().filter_map(Value::as_str).collect();
        let project_roots: Vec<Option<&str>> = projects
            .iter()
            .map(|entry| {
                let map = entry.as_object()?;
                if map.get("disabled") == Some(&Value::Bool(true)) {
                    return None;
                }
                map.get("root")
                    .filter(|v| Registry::truthy(v))
                    .or_else(|| map.get("path"))
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
            })
            .collect();
        Some(
            json!({"registry": {"projects": projects, "search_roots": search_roots, "workspace_groups": workspace_groups}, "search_root_strings": search_root_strings, "project_roots": project_roots}),
        )
    }

    fn match_name(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "name_match" if obj.len() == 4 => {
                let (name, req) = (obj.get("name")?.as_str()?, obj.get("request_lc")?.as_str()?);
                let allow_generic = obj.get("allow_generic")?.as_bool()?;
                (req.len() <= MAX_REQUEST_LEN)
                    .then(|| Candidates::matches(name, req, allow_generic))
                    .flatten()
                    .map(|matched| json!({"matched": matched}))
            }
            "has_slug" if obj.len() == 2 => {
                let req = obj.get("request_lc")?.as_str()?;
                (req.len() <= MAX_REQUEST_LEN)
                    .then(|| json!({"has_slug": Candidates::has_slug(req)}))
            }
            "request_path_tokens" if obj.len() == 2 => {
                let req = obj.get("request")?.as_str()?;
                if req.len() > MAX_REQUEST_LEN {
                    return None;
                }
                let mut tokens: Vec<String> = Self::extract_tokens(req)?
                    .into_iter()
                    .map(|tok| tok.trim_matches(|c| "\"'`.,;:)]}<>".contains(c)).to_owned())
                    .filter(|s| {
                        !s.is_empty() && s != "." && s != ".." && s.starts_with(['/', '~', '.'])
                    })
                    .collect();
                tokens.sort();
                tokens.dedup();
                Some(json!({"tokens": tokens}))
            }
            _ => None,
        }
    }

    fn rank_candidates(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 2 {
            return None;
        }
        let raw_items = obj.get("candidates")?.as_array()?;
        let request_lc = obj.get("request_lc")?.as_str()?;
        if raw_items.len() > MAX_CANDIDATES || request_lc.len() > MAX_REQUEST_LEN {
            return None;
        }
        let mut ranked: Vec<Value> = Vec::with_capacity(raw_items.len());
        for item in raw_items {
            DiscoveryOutputFormat::validate_candidate(item)?;
            let mut candidate = item.clone();
            let base = Path::new(candidate["path"].as_str()?)
                .file_name()
                .and_then(|s| s.to_str())
                .unwrap_or("");
            let mut matched = Candidates::matches(base, request_lc, false)?;
            for alias in candidate["aliases"].as_array()? {
                if matched {
                    break;
                }
                matched = Candidates::matches(alias.as_str()?, request_lc, true)?;
            }
            if matched {
                candidate["confidence"] = json!(candidate["confidence"].as_i64()? + 12);
                let mut deduped: Vec<Value> = Vec::new();
                for reason in candidate["reasons"].as_array()? {
                    if !deduped.contains(reason) {
                        deduped.push(reason.clone());
                    }
                }
                let note = json!("candidate name appeared in request");
                if !deduped.contains(&note) {
                    deduped.push(note);
                }
                candidate["reasons"] = Value::Array(deduped);
            }
            ranked.push(candidate);
        }
        ranked.sort_by(|a, b| {
            b["confidence"]
                .as_i64()
                .cmp(&a["confidence"].as_i64())
                .then_with(|| a["path"].as_str().cmp(&b["path"].as_str()))
        });
        let status = if ranked.is_empty() {
            "not_found"
        } else if ranked.len() == 1
            || ranked[0]["confidence"].as_i64()? - ranked[1]["confidence"].as_i64()? >= 20
        {
            "selected"
        } else {
            "ambiguous"
        };
        let selected = (status == "selected")
            .then(|| ranked[0].clone())
            .unwrap_or(Value::Null);
        Some(json!({"status": status, "selected_project": selected, "candidates": ranked}))
    }

    fn extract_tokens(request: &str) -> Option<BTreeSet<String>> {
        if request
            .chars()
            .any(|c| c.is_control() && !PythonText::whitespace(c))
        {
            return None;
        }
        let mut tokens = Self::shell_words(request).unwrap_or_else(|| {
            request
                .split(PythonText::whitespace)
                .filter(|s| !s.is_empty())
                .map(str::to_owned)
                .collect()
        });
        let mut tail = request;
        while let Some(start) = tail.find(['~', '/', '.']) {
            let value = &tail[start..];
            let end = value
                .char_indices()
                .skip(1)
                .find(|(_, c)| PythonText::whitespace(*c) || [',', ';', ':'].contains(c))
                .map_or(value.len(), |(index, _)| index);
            if end > 1 {
                tokens.insert(value[..end].to_owned());
                tail = &value[end..];
            } else {
                tail = &value[1..];
            }
        }
        Some(tokens)
    }

    fn shell_words(request: &str) -> Option<BTreeSet<String>> {
        let mut words = BTreeSet::new();
        let mut word = String::new();
        let mut quote = None;
        let mut chars = request.chars();
        while let Some(c) = chars.next() {
            match (quote, c) {
                (Some(delimiter), c) if delimiter == c => quote = None,
                (None, '\'' | '"') => quote = Some(c),
                (None | Some('"'), '\\') => {
                    let escaped = chars.next()?;
                    if quote.is_some() && !matches!(escaped, '"' | '\\') {
                        word.push('\\');
                    }
                    word.push(escaped);
                }
                (None, ' ' | '\t' | '\r' | '\n') => {
                    if !word.is_empty() {
                        words.insert(std::mem::take(&mut word));
                    }
                }
                _ => word.push(c),
            }
        }
        if quote.is_some() {
            return None;
        }
        if !word.is_empty() {
            words.insert(word);
        }
        Some(words)
    }
}

#[cfg(test)]
#[path = "discovery_policy_probe_tests.rs"]
mod tests;
