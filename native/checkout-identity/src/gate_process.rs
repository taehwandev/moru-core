//! owner: gate lifecycle; allowed imports: source guard, session, local gate state and validators;
//! forbidden imports: providers or Python after admission; callers/tests: launcher, test_native_gate_lifecycle;
//! verification: isolated dual-run parity and rejection checks.
#[path = "gate_binding.rs"]
mod binding;
#[path = "gate_state.rs"]
mod state;
#[path = "finish_test_gate_validator.rs"]
mod tests_gate;
use crate::{
    next_process::session::NextSession, pretool_guard::CallbackGuard,
    runtime_identity::RuntimeIdentity,
};
use serde_json::{json, Value};
use std::{env, ffi::OsString, path::Path, time::Instant};

struct Request {
    batch: bool,
    entries: Vec<(String, String, Value, String)>,
}
impl Request {
    fn parse(args: &[OsString], project: &Path, rules: &Path, evidence: &Path) -> Option<Self> {
        let batch = args.first()? == "gate-batch";
        let mut record = json!({});
        let mut fields = json!({});
        let mut items = Vec::new();
        let mut seen = std::collections::HashSet::new();
        for pair in args[1..].chunks(2) {
            let key = pair.first()?.to_str()?;
            let value = pair.get(1)?.to_str()?;
            if value.starts_with('-')
                || (!matches!(key, "--field" | "--gate-record") && !seen.insert(key))
            {
                return None;
            }
            match key {
                "--project" if value == project.to_str()? => (),
                "--rules" if value == rules.to_str()? => (),
                "--evidence" if value == evidence.to_str()? => (),
                "--gate-record" if batch => items.push(serde_json::from_str::<Value>(value).ok()?),
                "--gate-name" if !batch => record["gate"] = json!(value),
                "--status" if !batch => record["status"] = json!(value),
                "--gate-evidence" if !batch => record["evidence"] = json!(value),
                "--field" if !batch => {
                    let (k, v) = value.split_once('=')?;
                    if fields.get(k).is_some() {
                        return None;
                    }
                    fields[k] = json!(v);
                }
                _ => return None,
            }
        }
        if !batch {
            record["fields"] = fields;
        }
        if batch {
            if items.is_empty() {
                return None;
            }
            record = items.remove(0);
        }
        let mut entries = Vec::new();
        for item in std::iter::once(record).chain(items) {
            let name = item["gate"].as_str()?;
            let text = item.get("evidence").map_or(Some(""), Value::as_str)?;
            let fields = item.get("fields").cloned().unwrap_or_else(|| json!({}));
            let source = item.get("source").map_or(Some("manual"), Value::as_str)?;
            if item.as_object()?.keys().any(|k| {
                !matches!(
                    k.as_str(),
                    "gate" | "status" | "fields" | "evidence" | "source"
                )
            }) || item.get("status").is_some_and(|v| v != "SUCCESS")
                || entries.iter().any(|(gate, _, _, _)| gate == name)
                || !matches!(source, "manual" | "agent" | "codex" | "worker")
                || !valid_text(text)
                || fields
                    .as_object()?
                    .values()
                    .any(|v| !v.as_str().is_some_and(|s| valid_text(s) && !s.is_empty()))
            {
                return None;
            }
            entries.push((name.to_owned(), text.to_owned(), fields, source.to_owned()));
        }
        Some(Self { batch, entries })
    }
    fn output(&self, route: &Value, ledger: &Value) -> Option<(String, String)> {
        let first = &self.entries[0].0;
        let header = if self.batch {
            let mut h = format!(
                "gate-batch\n- {} gate evidence entries recorded",
                self.entries.len()
            );
            for (name, ..) in &self.entries {
                h.push_str(&format!("\n- recorded gate: {name}"))
            }
            h
        } else {
            format!("gate\n- gate evidence recorded: {first}")
        };
        let gates = route["gates"].as_array()?;
        if self
            .entries
            .iter()
            .any(|(name, ..)| !gates.iter().any(|g| g == name))
        {
            return None;
        }
        let mut remaining = Vec::new();
        for g in gates {
            let name = g.as_str()?;
            if !ledger["entries"]
                .as_array()?
                .iter()
                .any(|e| e["gate"] == name)
                && !self.entries.iter().any(|(n, ..)| n == name)
            {
                remaining.push(name)
            }
        }
        let skills = skills(route)?.join(", ");
        let mut details = format!("{remaining:?}").replace('"', "'");
        for g in &remaining {
            let hint=match *g{
                "review hook"=>"review hook: the review hook records it; run review once after the gates before it",
                "commit readiness"=>"commit readiness: finish derives it from the current review while reviewed bytes are unchanged; record nothing",
                "tests"=>"Required fields for tests: check, result (or structured counts: executed, passed, failed, skipped, exit_code; passed>0, failed=0, exit_code=0 passes with some skipped)",
                "source docs"=>"Required fields for source docs: required_docs, source, takeaway",
                "alignment brief"=>"Required fields for alignment brief: shared_understanding, possible_differences, assumptions, checkpoint (user_visible_before_edits)",
                "retrospective check"=>&format!("Required fields for retrospective check: skills_checked (loaded: {skills}), outcome (no_reusable_gap|no_skill_used|reusable_gap), observation (not_needed|recorded), alignment_evidence, causal_assessment, learning_decision, memory_decision (stored|not_needed), memory_reason"),
                "recommendation"|"handoff"=>continue,
                g if plain(g)=>continue,
                _=>return None,
            };
            details.push_str(&format!("\n- {hint}"));
        }
        Some((format!("SUCCESS {header}\n- Remaining route gates: {details}\n- Snapshot; finish still validates evidence/freshness.\n"),remaining.first().copied().unwrap_or("finish").into()))
    }
}

pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> Option<i32> {
    let start = Instant::now();
    for (key, _) in env::vars_os() {
        let key = key.to_str()?;
        if key.starts_with("GIT_")
            || (key.starts_with("MORU_") && !matches!(key, "MORU_HOME" | "MORU_LAUNCHER_BACKEND"))
        {
            return None;
        }
    }
    let root = CallbackGuard::root(launcher, "git")?;
    let project = env::current_dir().ok()?;
    let (runtime, id) = RuntimeIdentity::current()??;
    if runtime != "codex" || id != env::var("CODEX_THREAD_ID").ok()? {
        return None;
    }
    let path = NextSession::discover_for(&project, runtime, &id)??;
    let request = Request::parse(args, &project, &root, &path)?;
    let prepared = state::Transaction::prepare(&project, &root, &path, &id, &request)?;
    Some(prepared.commit(request, start))
}

fn skills(route: &Value) -> Option<Vec<String>> {
    let mut ids = std::collections::BTreeSet::new();
    for path in route["required_docs"].as_array()? {
        let mut parts = path.as_str()?.split('/');
        if parts.any(|p| matches!(p, "skills" | "llm-skills")) {
            let id = parts.next()?;
            if !id
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"-_".contains(&b))
            {
                return None;
            }
            let id = id.to_ascii_lowercase().replace('-', "_");
            ids.insert(if id == "small_change" {
                "agent_operating_skill".into()
            } else {
                id
            });
        }
    }
    (!ids.is_empty()).then(|| ids.into_iter().collect())
}

fn valid_text(s: &str) -> bool {
    s.trim() == s && s.is_ascii() && s.len() <= 8192 && !s.contains(char::is_control)
}
fn plain(name: &str) -> bool {
    matches!(
        name,
        "baseline"
            | "measure"
            | "ownership"
            | "protected branches"
            | "merge judgment"
            | "worktree state"
            | "cleanup report"
            | "diff review"
            | "risk review"
            | "verification"
    )
}
impl Request {
    fn validated(&self, route: &Value, project: &Path, rules: &Path) -> Option<Vec<Value>> {
        let mut records = Vec::new();
        let mut evidence = json!({});
        let loaded = skills(route)?;
        for (gate, text, original, source) in &self.entries {
            let mut fields = original.clone();
            let rendered = match gate.as_str() {
                "tests" => render_tests(&fields)?,
                "retrospective check" => render_retro(&fields)?,
                "source docs" => {
                    if !fields
                        .as_object()?
                        .keys()
                        .all(|k| matches!(k.as_str(), "required_docs" | "source" | "takeaway"))
                    {
                        return None;
                    }
                    let docs = route["required_docs"]
                        .as_array()?
                        .iter()
                        .map(Value::as_str)
                        .collect::<Option<Vec<_>>>()?;
                    let manifest = format!("required_docs manifest: {}", docs.join(", "));
                    fields["required_docs"] = json!(manifest);
                    let source = fields["source"].as_str()?;
                    let takeaway = fields["takeaway"].as_str()?;
                    format!("read every route required_docs entry directly before implementation or edits; required-doc reading: {manifest}; searched and opened/read source-of-truth docs before implementation or edits; source: {source}; applied takeaway: {takeaway}; original evidence: {text}")
                }
                name if plain(name) && fields.as_object()?.keys().all(|k| k == "evidence") => {
                    if text.is_empty() {
                        format!("evidence={}", fields["evidence"].as_str()?)
                    } else {
                        text.clone()
                    }
                }
                _ => return None,
            };
            evidence[gate] = json!(rendered);
            records.push(json!({"gate":gate,"source":source,"fields":fields,"evidence":text,"status":"SUCCESS"}));
        }
        if evidence.get("tests").is_some()
            && crate::completion_quality::Quality::inspect(&json!({"records":records}))?["warnings"]
                != json!([])
        {
            return None;
        }
        crate::completion_process::CompletionProcess::gate_policy(&json!({
            "required_gates":evidence.as_object()?.keys().collect::<Vec<_>>(),
            "gate_evidence":evidence,
            "skip_allowed_gates":["tests"],"required_docs":route["required_docs"],
            "loaded_skill_ids":loaded,"project":project,"rules":rules,"has_project":true,
            "retrospective_contract":route["retrospective_contract"].as_str().unwrap_or("legacy"),
            "project_memory_contract":route["project_memory_contract"].as_str().unwrap_or("legacy")
        }))?;
        Some(records)
    }
}

fn render_tests(fields: &Value) -> Option<String> {
    let counts = ["executed", "passed", "failed", "skipped", "exit_code"];
    if fields
        .as_object()?
        .keys()
        .any(|k| !matches!(k.as_str(), "check" | "result") && !counts.contains(&k.as_str()))
    {
        return None;
    }
    let mut parts = vec![format!("test/check run: {}", fields["check"].as_str()?)];
    if counts.iter().any(|k| fields.get(k).is_some()) {
        for key in counts {
            parts.push(format!("{key}={}", fields[key].as_str()?));
        }
    } else if fields.get("result").is_none() {
        return None;
    }
    if let Some(result) = fields.get("result") {
        parts.push(format!("result: {}", result.as_str()?));
    }
    let rendered = parts.join("; ");
    for input in [fields, &Value::Null] {
        if tests_gate::validate(&json!({"evidence":rendered,"fields":input}))?["failures"]
            != json!([])
        {
            return None;
        }
    }
    Some(rendered)
}

// Stored memories and reusable gaps require Python's local follow-up transaction.
fn render_retro(fields: &Value) -> Option<String> {
    if fields["outcome"] != "no_reusable_gap"
        || fields["observation"] != "not_needed"
        || fields["memory_decision"] != "not_needed"
    {
        return None;
    }
    let keys = [
        "skills_checked",
        "outcome",
        "observation",
        "alignment_evidence",
        "causal_assessment",
        "learning_decision",
        "memory_decision",
        "memory_reason",
        "efficiency",
        "efficiency_evidence",
        "efficiency_cause",
        "efficiency_reduction",
        "efficiency_verification",
    ];
    if fields
        .as_object()?
        .keys()
        .any(|k| !keys.contains(&k.as_str()))
    {
        return None;
    }
    let mut rendered = String::from("retrospective check");
    for (i, key) in keys.iter().enumerate() {
        if i >= 8 && fields.get(key).is_none() {
            continue;
        }
        rendered.push_str(&format!(
            "; {}: {}",
            key.replace('_', " "),
            fields[key].as_str()?
        ));
    }
    Some(rendered)
}
