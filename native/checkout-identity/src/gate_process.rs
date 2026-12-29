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
    entries: Vec<(String, String)>,
    fields: Value,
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
        let name = record["gate"].as_str()?;
        if name != "tests" {
            let mut entries = Vec::new();
            for item in std::iter::once(record).chain(items) {
                let name = item["gate"].as_str()?;
                let text = item["evidence"].as_str()?;
                if item
                    .as_object()?
                    .keys()
                    .any(|k| !matches!(k.as_str(), "gate" | "status" | "fields" | "evidence"))
                    || item.get("fields").is_some_and(|v| v != &json!({}))
                    || item.get("status").is_some_and(|v| v != "SUCCESS")
                    || !matches!(name, "baseline" | "measure")
                    || entries.iter().any(|(gate, _)| gate == name)
                    || text.trim() != text
                    || text.is_empty()
                    || text.len() > 512
                    || !text.is_ascii()
                    || text.contains(char::is_control)
                {
                    return None;
                }
                entries.push((name.to_owned(), text.to_owned()));
            }
            return Some(Self {
                batch,
                entries,
                fields: json!({}),
            });
        }
        if !items.is_empty() {
            return None;
        }
        if record
            .as_object()?
            .keys()
            .any(|k| !matches!(k.as_str(), "gate" | "status" | "fields" | "evidence"))
            || record["gate"] != "tests"
            || record.get("status").is_some_and(|s| s != "SUCCESS")
        {
            return None;
        }
        let evidence = record.get("evidence").map_or(Some(""), Value::as_str)?;
        let fields = &record["fields"];
        let check = fields["check"].as_str()?;
        let result = fields["result"].as_str()?;
        if fields.as_object()?.len() != 2
            || [check, result, evidence].iter().any(|s| {
                s.trim() != *s || !s.is_ascii() || s.len() > 512 || s.contains(char::is_control)
            })
            || ![
                "python3 -m unittest ",
                "cargo test ",
                "pytest ",
                "npm test ",
            ]
            .iter()
            .any(|prefix| check.starts_with(prefix))
            || !check
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b" -_./:".contains(&b))
            || !result
                .strip_suffix(" tests passed, exit 0")
                .or_else(|| result.strip_suffix(" tests passed"))?
                .parse::<u32>()
                .is_ok_and(|n| n > 0)
            || tests_gate::validate(
                &json!({"evidence":format!("test/check run: {check}; result: {result}"),"fields":fields}),
            )?["failures"]
                != json!([])
        {
            return None;
        }
        Some(Self {
            batch,
            entries: vec![("tests".into(), evidence.into())],
            fields: fields.clone(),
        })
    }
    fn output(&self, route: &Value, ledger: &Value) -> Option<(String, String)> {
        let first = &self.entries[0].0;
        let header = if self.batch {
            let mut h = format!(
                "gate-batch\n- {} gate evidence entries recorded",
                self.entries.len()
            );
            for (name, _) in &self.entries {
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
            .any(|(name, _)| !gates.iter().any(|g| g == name))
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
                && !self.entries.iter().any(|(n, _)| n == name)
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
                "source docs"=>"Required fields for source docs: required_docs, source, takeaway",
                "alignment brief"=>"Required fields for alignment brief: shared_understanding, possible_differences, assumptions, checkpoint (user_visible_before_edits)",
                "retrospective check"=>&format!("Required fields for retrospective check: skills_checked (loaded: {skills}), outcome (no_reusable_gap|no_skill_used|reusable_gap), observation (not_needed|recorded), alignment_evidence, causal_assessment, learning_decision, memory_decision (stored|not_needed), memory_reason"),
                "baseline"|"measure"|"risk review"|"recommendation"|"handoff"=>continue,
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
            ids.insert(id.to_ascii_lowercase().replace('-', "_"));
        }
    }
    (!ids.is_empty()).then(|| ids.into_iter().collect())
}
