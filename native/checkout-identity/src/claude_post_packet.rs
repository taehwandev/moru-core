//! owner: Claude checkpoint close; allowed imports: JSON, capsule binding, clock and hash;
//! forbidden imports: file writes and lifecycle transitions;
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
    pub(super) paths: Vec<String>,
    role: &'static str,
}

// Matching tool ids are per operation, not per path. Two calls may edit
// the same file and a final close still sees all original boundaries.
fn consume(pending: &mut Value, token: &str, relative: &str) -> Option<Vec<String>> {
    let names = pending["paths"].as_array()?;
    let ids = pending["tool_use_ids"].as_array()?;
    if names.len() > 64
        || ids.len() > 64
        || !names.iter().any(|n| n == relative)
        || !ids.iter().any(|id| id == token)
        || pending.as_object()?.len() != 6 + usize::from(ids.len() > 1)
        || (ids.len() > 1 && pending["outstanding"].as_u64()? != ids.len() as u64)
    {
        return None;
    }
    let mut paths = Vec::new();
    for n in names {
        let name = n.as_str()?;
        path(name)?;
        if paths.iter().any(|p| p == name) {
            return None;
        }
        paths.push(name.to_owned());
    }
    for (i, id) in ids.iter().enumerate() {
        if !hex(id.as_str()?, 64) || ids[..i].contains(id) {
            return None;
        }
    }
    match ids.len() {
        1 => *pending = Value::Null,
        count => {
            pending["tool_use_ids"]
                .as_array_mut()?
                .retain(|id| id != token);
            if count == 2 {
                pending.as_object_mut()?.remove("outstanding")?;
            } else {
                pending["outstanding"] = json!(count - 1);
            }
        }
    }
    Some(paths)
}

fn timestamp() -> Option<String> {
    let elapsed = SystemTime::now().duration_since(UNIX_EPOCH).ok()?;
    let mut stamp = OverheadClock::utc_seconds(elapsed.as_secs() as f64)?;
    if elapsed.subsec_micros() != 0 {
        stamp = format!(
            "{}.{:06}+00:00",
            stamp.strip_suffix("+00:00")?,
            elapsed.subsec_micros()
        );
    }
    Some(stamp)
}

impl Close {
    fn checked(raw: &str, pre: &str, id: &str, opening: bool) -> Option<Value> {
        let mut packet: Value = serde_json::from_str(raw).ok()?;
        packet.sort_all_objects();
        let preflight: Value = serde_json::from_str(pre).ok()?;
        let digest = CapsuleBinding::fingerprint(
            &json!({"kind":"preflight","record":preflight["execution_snapshot"]}),
        )?;
        let cp = &packet["checkpoint"];
        let pending = &cp["mutation_pending"];
        let drift = &packet["drift"];
        if packet.to_string() != raw
            || packet.as_object()?.len() != 10
            || packet["schema_version"] != 1
            || packet["run_id"] != id
            || packet["storage_class"] != "project_local_never_sync"
            || !(packet["phase"] == "acting"
                || opening && matches!(packet["phase"].as_str()?, "scoped" | "reviewing" | "done"))
            || cp.get("mutation_pending")?.is_null() != opening
            || packet["generation"].as_u64()? >= (1 << 53) - 1
            || packet["binding"]
                != json!({"kind":"preflight_snapshot","filename":"preflight.json","binding_sha256":digest["sha256"],"file_sha256":sha(pre)})
            || drift.as_object()?.len() != 3
            || !hex(drift["required_docs_sha256"].as_str()?, 64)
            || cp.as_object()?.len() != 5
            || cp["mutation_count"].as_u64()? >= (1 << 53)
            || !hex(cp["initial_head"].as_str()?, 40)
        {
            return None;
        }
        for key in ["first_unfinished", "last_completed"] {
            if !cp.get(key)?.is_null() {
                name(&cp[key])?;
            }
        }
        for key in ["project", "rules"] {
            if !opening && drift[key] != pending[key] && cp["mutation_count"].as_u64()? < 2 {
                return None;
            }
            for facts in [&drift[key], &pending[key]]
                .into_iter()
                .take(if opening { 1 } else { 2 })
            {
                if facts.as_object()?.len() != 3
                    || !hex(facts["head"].as_str()?, 40)
                    || !hex(facts["worktree_signature"].as_str()?, 64)
                    || !hex(facts["worktree_fingerprint"].as_str()?, 64)
                {
                    return None;
                }
            }
        }
        time(&packet["updated_at"])?;
        work(&packet["work"])?;
        Some(packet)
    }

    pub(super) fn parse(
        raw: &str,
        pre: &str,
        id: &str,
        event: &crate::python_json::Value,
        relative: &str,
    ) -> Option<Self> {
        path(relative)?;
        let mut packet = Self::checked(raw, pre, id, false)?;
        let pending = &packet["checkpoint"]["mutation_pending"];
        time(&pending["started_at"])?;
        let tool = event.get("tool_name")?.as_str()?;
        let operation = json!([event.get("tool_use_id")?.as_str()?, tool, relative]);
        let token = sha(&PythonJson::render(&operation.into(), false, true)?);
        let role = match pending["kind"].as_str()? {
            "create" if tool == "Write" => "created",
            "update" => "modified",
            _ => return None,
        };
        let paths = consume(
            &mut packet["checkpoint"]["mutation_pending"],
            &token,
            relative,
        )?;
        Some(Self {
            packet,
            paths,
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
    ) -> Option<(String, Option<String>)> {
        let mut before: Value = serde_json::from_str(baseline).ok()?;
        let old = before["states"].as_object()?;
        let now = snapshot.states.as_object()?;
        let keys: Vec<_> = self.paths.iter().map(|p| sha(p)).collect();
        let boundaries = before["path_boundaries"].as_object()?;
        if before.as_object()?.len() != 3
            || before["packet_generation"] != self.packet["generation"]
            || old.len() > 256
            || boundaries
                .iter()
                .any(|(k, v)| !keys.contains(k) || v != k || !old.contains_key(k))
            || old
                .iter()
                .any(|(k, v)| !hex(k, 64) || !v.as_str().is_some_and(|v| hex(v, 64)))
            || old
                .keys()
                .chain(now.keys())
                .any(|k| !keys.contains(k) && old.get(k) != now.get(k))
        {
            return None;
        }
        let scope = self.packet["work"]["changed_scope"].as_array_mut()?;
        for (target, key) in self.paths.iter().zip(&keys) {
            if old.get(key) != now.get(key) && !scope.iter().any(|r| r["path"] == *target) {
                if scope.len() == 64 {
                    return None;
                }
                scope.push(json!({"role":self.role,"path":target}));
            }
        }
        let preflight: Value = serde_json::from_str(pre).ok()?;
        self.packet["generation"] = json!(self.packet["generation"].as_u64()? + 1);
        self.packet["checkpoint"]["first_unfinished"] =
            next(&preflight, &serde_json::from_str(ledger).ok()?)?;
        let sidecar = if self.packet["checkpoint"]["mutation_pending"].is_null() {
            None
        } else {
            before["packet_generation"] = self.packet["generation"].clone();
            before.sort_all_objects();
            Some(format!("{}\n", serde_json::to_string_pretty(&before).ok()?))
        };
        self.packet["drift"]["project"] = snapshot.facts.clone();
        self.packet["drift"]["rules"] = rules;
        self.packet["updated_at"] = json!(timestamp()?);
        self.packet.sort_all_objects();
        let raw = self.packet.to_string();
        (raw.len() <= 24 * 1024).then_some((raw, sidecar))
    }

    pub(super) fn opening(
        raw: &str,
        pre: &str,
        id: &str,
        ledger: &str,
        operation: (&str, &str, &str),
        create: bool,
        snapshot: &super::git::Snapshot,
        rules: &Value,
    ) -> Option<(String, String)> {
        let mut packet = Self::checked(raw, pre, id, true)?;
        path(operation.2)?;
        let token = sha(&PythonJson::render(&json!(operation).into(), false, true)?);
        let count = packet["checkpoint"]["mutation_count"].as_u64()?;
        if count >= (1 << 53) - 1 {
            return None;
        }
        let generation = packet["generation"].as_u64()? + 1;
        packet["generation"] = json!(generation);
        packet["phase"] = json!("acting");
        packet["drift"]["project"] = snapshot.facts.clone();
        packet["drift"]["rules"] = rules.clone();
        let cp = &mut packet["checkpoint"];
        cp["mutation_count"] = json!(count + 1);
        cp["mutation_pending"] = json!({
            "kind":if create {"create"} else {"update"}, "paths":[operation.2],
            "tool_use_ids":[token], "project":snapshot.facts,"rules":rules,"started_at":timestamp()?
        });
        cp["first_unfinished"] = next(
            &serde_json::from_str(pre).ok()?,
            &serde_json::from_str(ledger).ok()?,
        )?;
        packet["updated_at"] = json!(timestamp()?);
        packet.sort_all_objects();
        let raw = packet.to_string();
        let key = sha(operation.2);
        let mut boundaries = json!({});
        if snapshot.states.get(&key).is_some() {
            boundaries[&key] = json!(key);
        }
        let mut before = json!({"packet_generation":generation,"path_boundaries":boundaries,"states":snapshot.states});
        before.sort_all_objects();
        let sidecar = format!("{}\n", serde_json::to_string_pretty(&before).ok()?);
        (raw.len() <= 24 * 1024).then_some((raw, sidecar))
    }
}
