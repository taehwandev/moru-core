//! owner: single-operation Claude checkpoint close; allowed imports: JSON, capsule binding, clock and hash;
//! forbidden imports: file writes, lifecycle transitions, multi-operation closes;
//! callers/tests: active Claude observer, test_native_claude_active;
//! verification: Python packet byte comparison and closed-schema negative controls.
use super::{hex, sha};
use crate::{
    completion_process::capsule_binding::CapsuleBinding, overhead_clock::OverheadClock,
    overhead_stamp::OverheadStamp, python_json::PythonJson, route_identity::RouteIdentity,
};
use serde_json::{json, Value};
use std::time::{SystemTime, UNIX_EPOCH};

fn time(value: &Value) -> Option<()> {
    let text = value.as_str()?;
    (text.ends_with("+00:00") && OverheadStamp::parse(text)??.iso == text).then_some(())
}

fn name(value: &Value) -> Option<()> {
    let text = value.as_str()?;
    (text.len() <= 64
        && text.as_bytes().first()?.is_ascii_alphanumeric()
        && text
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b" _./-".contains(&c)))
    .then_some(())
}

fn path(text: &str) -> Option<()> {
    // Printable ASCII and precomposed Hangul are already NFC.
    (text.chars().count() <= 240
        && text
            .chars()
            .all(|c| matches!(c,' '..='~'|'가'..='힣') && !matches!(c, ':' | '\\'))
        && !text
            .split('/')
            .any(|s| matches!(s, "" | "." | ".." | ".git" | ".moru")))
    .then_some(())
}

fn work(w: &Value) -> Option<()> {
    let text = w["objective"].as_str()?;
    if text.is_empty()
        || text.chars().count() > 280
        || !text.chars().all(|c| matches!(c,' '..='~'|'가'..='힣'))
        || [
            "-----BEGIN",
            "AKIA",
            "ASIA",
            "ghp_",
            "gho_",
            "ghu_",
            "ghs_",
            "ghr_",
            "github_pat_",
            "sk-",
            "xox",
            "eyJ",
            "://",
        ]
        .iter()
        .any(|s| text.contains(s))
        || w.as_object()?.len() != 8
        || [
            "non_goals",
            "decisions",
            "inspected_scope",
            "verification",
            "remaining_work",
            "blockers",
        ]
        .iter()
        .any(|k| w[k] != json!([]))
    {
        return None;
    }
    let scope = w["changed_scope"].as_array()?;
    if scope.len() > 64 {
        return None;
    }
    for item in scope {
        if item.as_object()?.len() != 2
            || !matches!(
                item["role"].as_str()?,
                "created" | "modified" | "deleted" | "inspected"
            )
        {
            return None;
        }
        path(item["path"].as_str()?)?;
    }
    Some(())
}

fn next(preflight: &Value, ledger: &Value) -> Option<Value> {
    let parsed = PythonJson::parse(&preflight["route"].to_string())?;
    let fingerprint = RouteIdentity::route_hash(parsed.as_object()?)?;
    if ledger["schema_version"] != 1
        || ledger["route_fingerprint"] != fingerprint
        || preflight["execution_snapshot"]["route_fingerprint"] != fingerprint
    {
        return None;
    }
    let entries = ledger["entries"].as_array()?;
    for entry in entries {
        entry["gate"].as_str()?;
        entry["status"].as_str()?;
    }
    for gate in preflight["route"]["gates"].as_array()? {
        name(gate)?;
        if !entries
            .iter()
            .rev()
            .find(|e| e["gate"] == *gate)
            .is_some_and(|e| e["status"] == "SUCCESS")
        {
            return Some(gate.clone());
        }
    }
    Some(json!("finish"))
}

pub(super) struct Close {
    packet: Value,
    target: String,
    role: &'static str,
}

impl Close {
    pub(super) fn parse(
        raw: &str,
        pre: &str,
        id: &str,
        event: &crate::python_json::Value,
        relative: &str,
    ) -> Option<Self> {
        path(relative)?;
        let mut packet: Value = serde_json::from_str(raw).ok()?;
        packet.sort_all_objects();
        let preflight: Value = serde_json::from_str(pre).ok()?;
        let digest = CapsuleBinding::fingerprint(
            &json!({"kind":"preflight","record":preflight["execution_snapshot"]}),
        )?;
        let cp = &packet["checkpoint"];
        let pending = &cp["mutation_pending"];
        let drift = &packet["drift"];
        let tool = event.get("tool_name")?.as_str()?;
        let operation = json!([event.get("tool_use_id")?.as_str()?, tool, relative]);
        let token = sha(&PythonJson::render(&operation.into(), false, true)?);
        if packet.to_string() != raw
            || packet.as_object()?.len() != 10
            || packet["schema_version"] != 1
            || packet["run_id"] != id
            || packet["storage_class"] != "project_local_never_sync"
            || packet["phase"] != "acting"
            || packet["generation"].as_u64()? >= (1 << 53) - 1
            || packet["binding"]
                != json!({"kind":"preflight_snapshot","filename":"preflight.json","binding_sha256":digest["sha256"],"file_sha256":sha(pre)})
            || drift.as_object()?.len() != 3
            || !hex(drift["required_docs_sha256"].as_str()?, 64)
            || cp.as_object()?.len() != 5
            || cp["mutation_count"].as_u64()? >= (1 << 53)
            || !hex(cp["initial_head"].as_str()?, 40)
            || pending.as_object()?.len() != 6
            || pending["paths"] != json!([relative])
            || pending["tool_use_ids"] != json!([token])
        {
            return None;
        }
        for key in ["first_unfinished", "last_completed"] {
            if !cp.get(key)?.is_null() {
                name(&cp[key])?;
            }
        }
        for key in ["project", "rules"] {
            let facts = &drift[key];
            if facts != &pending[key]
                || facts.as_object()?.len() != 3
                || !hex(facts["head"].as_str()?, 40)
                || !hex(facts["worktree_signature"].as_str()?, 64)
                || !hex(facts["worktree_fingerprint"].as_str()?, 64)
            {
                return None;
            }
        }
        time(&packet["updated_at"])?;
        time(&pending["started_at"])?;
        work(&packet["work"])?;
        let role = match pending["kind"].as_str()? {
            "create" if tool == "Write" => "created",
            "update" => "modified",
            _ => return None,
        };
        Some(Self {
            packet,
            target: relative.into(),
            role,
        })
    }

    pub(super) fn finish(
        mut self,
        baseline: &str,
        snapshot: &super::git::Snapshot,
        rules: Value,
        pre: &str,
        ledger: &str,
    ) -> Option<String> {
        let before: Value = serde_json::from_str(baseline).ok()?;
        let old = before["states"].as_object()?;
        let now = snapshot.states.as_object()?;
        let key = sha(&self.target);
        let boundaries = before["path_boundaries"].as_object()?;
        if before.as_object()?.len() != 3
            || before["packet_generation"] != self.packet["generation"]
            || old.len() > 256
            || boundaries.len() > 1
            || boundaries
                .iter()
                .any(|(k, v)| *k != key || v != &key || !old.contains_key(k))
            || old
                .iter()
                .any(|(k, v)| !hex(k, 64) || !v.as_str().is_some_and(|v| hex(v, 64)))
            || old
                .keys()
                .chain(now.keys())
                .any(|k| *k != key && old.get(k) != now.get(k))
        {
            return None;
        }
        let scope = self.packet["work"]["changed_scope"].as_array_mut()?;
        if old.get(&key) != now.get(&key) && !scope.iter().any(|r| r["path"] == self.target) {
            if scope.len() == 64 {
                return None;
            }
            scope.push(json!({"role":self.role,"path":self.target}));
        }
        let preflight: Value = serde_json::from_str(pre).ok()?;
        self.packet["generation"] = json!(self.packet["generation"].as_u64()? + 1);
        self.packet["checkpoint"]["first_unfinished"] =
            next(&preflight, &serde_json::from_str(ledger).ok()?)?;
        self.packet["checkpoint"]["mutation_pending"] = Value::Null;
        self.packet["drift"]["project"] = snapshot.facts.clone();
        self.packet["drift"]["rules"] = rules;
        let elapsed = SystemTime::now().duration_since(UNIX_EPOCH).ok()?;
        let mut stamp = OverheadClock::utc_seconds(elapsed.as_secs() as f64)?;
        if elapsed.subsec_micros() != 0 {
            stamp = format!(
                "{}.{:06}+00:00",
                stamp.strip_suffix("+00:00")?,
                elapsed.subsec_micros()
            );
        }
        self.packet["updated_at"] = json!(stamp);
        self.packet.sort_all_objects();
        let raw = self.packet.to_string();
        (raw.len() <= 24 * 1024).then_some(raw)
    }
}
