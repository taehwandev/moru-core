//! owner: review reuse receipt, attestation and gate-ledger verification.
//! allowed imports: capsule worktree Git helper, scope/snapshot digest, route identity, std fs/path, sha2, JSON.
//! forbidden imports: filesystem writes, Git mutations, approval waivers and network.
//! callers/tests: agent_review_reuse and review reuse security fixtures.
//! verification: exact snapshot match, attestation_id, route_fingerprint, preflight sha256 and ledger binding.
use super::{
    capsule_worktree_signature::WorktreeSignature,
    review_reuse_snapshot::ReviewReuseSnapshot,
};
use crate::{python_json::PythonJson, route_identity::RouteIdentity};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::HashSet,
    fs,
    path::{Path, PathBuf},
};

const MAX_RECEIPT_BYTES: u64 = 4 * 1024 * 1024;
const GIT_BOUND: u64 = 8 * 1024 * 1024;

pub(super) struct ReviewReuseVerify;

impl ReviewReuseVerify {
    pub(super) fn verify(payload: &Value) -> Option<Value> {
        let project = Self::canonical_path(payload.get("project")?.as_str()?)?;
        let rules = Self::canonical_path(payload.get("rules")?.as_str()?)?;
        let state_dir = Self::canonical_path(payload.get("state_dir")?.as_str()?)?;
        let evidence = Path::new(payload.get("evidence")?.as_str()?);
        let cache_path = Path::new(payload.get("cache_path")?.as_str()?);
        if !evidence.is_absolute() || !cache_path.is_absolute() {
            return None;
        }
        let before = payload.get("before")?;
        if !before.is_object() {
            return None;
        }
        let paths: Vec<&str> = payload
            .get("paths")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;
        let require_fully_staged = payload.get("require_fully_staged")?.as_bool()?;
        let require_commit_route = payload.get("require_commit_route")?.as_bool()?;
        let result = Self::check(
            &project, &rules, &state_dir, evidence, cache_path,
            before, &paths, require_fully_staged, require_commit_route,
        );
        match result {
            Some((cached, attestation)) => Some(json!({"reused": cached, "attestation": attestation})),
            None => Some(json!({"reused": Value::Null, "attestation": Value::Null})),
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn check(
        project: &Path, rules: &Path, state_dir: &Path, evidence: &Path, cache_path: &Path,
        before: &Value, paths: &[&str], require_fully_staged: bool, require_commit_route: bool,
    ) -> Option<(Value, Value)> {
        let current = Self::read_json_object(evidence)?;
        let command = current.get("route").and_then(|r| r.get("command")).and_then(Value::as_str);
        let linked = current
            .get("work")
            .and_then(|w| w.get("previous_action"))
            .is_some_and(Self::truthy);
        let is_commit = matches!(command, Some("commit" | "git_commit"));
        if require_commit_route && !is_commit && !linked {
            return None;
        }
        let needs_staging = require_fully_staged && !(linked && require_commit_route && !is_commit);
        let selected: &[&str] = if before.get("scope").and_then(Value::as_str) == Some("pathspec") {
            paths
        } else {
            &[]
        };
        if needs_staging {
            let mut diff_args = vec!["diff", "--name-only", "-z", "--"];
            diff_args.extend_from_slice(selected);
            let (d_out, d_rc) = WorktreeSignature::git(project, &diff_args, GIT_BOUND)?;
            if d_rc != 0 || !d_out.is_empty() {
                return None;
            }
            let mut ls_args = vec!["ls-files", "--others", "--exclude-standard", "-z", "--"];
            ls_args.extend_from_slice(selected);
            let (l_out, l_rc) = WorktreeSignature::git(project, &ls_args, GIT_BOUND)?;
            if l_rc != 0 || !l_out.is_empty() {
                return None;
            }
        }
        let cached = Self::read_json_object(cache_path)?;
        let cached_obj = cached.as_object()?;
        if cached_obj.len() != 5
            || !["schema_version", "snapshot", "checks", "evidence", "attestation_id"]
                .iter()
                .all(|k| cached_obj.contains_key(*k))
        {
            return None;
        }
        let schema_version = cached_obj.get("schema_version")?.as_u64()?;
        if !matches!(schema_version, 1 | 2) || cached_obj.get("snapshot")? != before {
            return None;
        }
        let ev_rel = cached_obj.get("evidence")?.as_str()?;
        let source = state_dir.join(ev_rel).canonicalize().ok()?;
        if !source.starts_with(state_dir) {
            return None;
        }
        let att_path = Self::sibling_path(&source, "review-attestation.json")?;
        let attestation = Self::read_json_object(&att_path)?;
        let att_obj = attestation.as_object()?;
        let cached_att_id = cached_obj.get("attestation_id")?.as_str()?;
        if att_obj.get("attestation_id")?.as_str()? != cached_att_id {
            return None;
        }
        let mut without_id = att_obj.clone();
        without_id.remove("attestation_id");
        if ReviewReuseSnapshot::digest(&Value::Object(without_id)) != cached_att_id {
            return None;
        }
        let preflight = Self::read_json_object(&source)?;
        if linked {
            let cur_work_id = current.get("work").and_then(|w| w.get("id"));
            let pre_work_id = preflight
                .get("work")
                .and_then(|w| w.get("id"))
                .or_else(|| preflight.get("agent_run_id"));
            let session_id = current
                .get("runtime_session")
                .and_then(|s| s.get("session_id"))
                .is_some_and(Self::truthy);
            if cur_work_id != pre_work_id
                || !session_id
                || current.get("runtime_session") != preflight.get("runtime_session")
            {
                return None;
            }
        }
        if Self::canonical_path(preflight.get("project")?.as_str()?)? != project
            || Self::canonical_path(preflight.get("rules")?.as_str()?)? != rules
        {
            return None;
        }
        let source_sha = format!("{:x}", Sha256::digest(&fs::read(&source).ok()?));
        if att_obj.get("preflight_evidence")? != &json!({"path": ev_rel, "sha256": source_sha}) {
            return None;
        }
        let route_fp = Self::route_fingerprint(&source)?;
        if att_obj.get("route_fingerprint")?.as_str()? != route_fp
            || att_obj.get("agent_run_id") != preflight.get("agent_run_id")
        {
            return None;
        }
        let receipt = att_obj.get("review_checks")?.as_object()?;
        if receipt.get("snapshot_sha256")?.as_str()? != ReviewReuseSnapshot::digest(before)
            || receipt.get("results_sha256")?.as_str()?
                != ReviewReuseSnapshot::digest(cached_obj.get("checks")?)
        {
            return None;
        }
        let ledger_path = Self::sibling_path(&source, "gate-evidence.json")?;
        let ledger = Self::read_json_object(&ledger_path)?;
        if ledger.get("preflight_evidence_sha256")?.as_str()? != source_sha
            || ledger.get("route_fingerprint")?.as_str()? != route_fp
            || ledger.get("schema_version")?.as_u64()? != 1
            || Self::canonical_path(ledger.get("preflight_evidence")?.as_str()?)? != source
        {
            return None;
        }
        let entry = ledger
            .get("entries")?
            .as_array()?
            .iter()
            .rev()
            .find(|e| e.get("gate").and_then(Value::as_str) == Some("review hook"))?;
        if entry.get("status").and_then(Value::as_str) != Some("SUCCESS")
            || entry.get("source").and_then(Value::as_str) != Some("review")
        {
            return None;
        }
        let fields = entry.get("fields").and_then(Value::as_object)?;
        for (k, v) in Self::ledger_fields(att_obj)? {
            if fields.get(k).and_then(Value::as_str) != Some(v.as_str()) {
                return None;
            }
        }
        let checks = cached_obj.get("checks")?.as_object()?;
        let expected: HashSet<&str> = if schema_version == 2 {
            ["structure_review", "workflow_validate", "review_input"].into_iter().collect()
        } else {
            ["structure_review", "workflow_validate"].into_iter().collect()
        };
        if checks.len() != expected.len() || !expected.iter().all(|k| checks.contains_key(*k)) {
            return None;
        }
        if !checks.get("structure_review")?.get("failures")?.as_array()?.is_empty()
            || checks.get("workflow_validate")?.get("returncode")?.as_i64()? != 0
        {
            return None;
        }
        Some((cached, attestation))
    }

    fn ledger_fields(att: &Map<String, Value>) -> Option<Vec<(&'static str, String)>> {
        let count = att.get("changed_path_count")?.as_u64()?.to_string();
        let mut out = vec![
            ("review_attestation", att.get("attestation_id")?.as_str()?.to_owned()),
            ("review_scope", att.get("review_scope")?.as_str()?.to_owned()),
            ("review_paths_fingerprint", att.get("review_paths_fingerprint")?.as_str()?.to_owned()),
            ("changed_path_count", count),
        ];
        if let Some(sub) = att.get("review_subject_fingerprint").and_then(Value::as_str) {
            if !sub.is_empty() {
                out.push(("review_subject_fingerprint", sub.to_owned()));
            }
        }
        Some(out)
    }

    fn route_fingerprint(source: &Path) -> Option<String> {
        let text = fs::read_to_string(source).ok()?;
        let parsed = PythonJson::parse(&text)?;
        let route = parsed.get("route")?.as_object()?;
        RouteIdentity::route_hash(route)
    }

    fn sibling_path(evidence: &Path, default_name: &str) -> Option<PathBuf> {
        let name = evidence.file_name()?.to_str()?;
        if name == "preflight.json" {
            Some(evidence.with_file_name(default_name))
        } else {
            let stem = evidence.file_stem()?.to_str()?;
            Some(evidence.with_file_name(format!("{stem}-{default_name}")))
        }
    }

    fn read_json_object(path: &Path) -> Option<Value> {
        let meta = fs::metadata(path).ok()?;
        if meta.len() > MAX_RECEIPT_BYTES {
            return None;
        }
        let val: Value = serde_json::from_str(&fs::read_to_string(path).ok()?).ok()?;
        val.is_object().then_some(val)
    }

    fn canonical_path(raw: &str) -> Option<PathBuf> {
        Path::new(raw).canonicalize().ok()
    }

    fn truthy(v: &Value) -> bool {
        match v {
            Value::Null => false,
            Value::Bool(b) => *b,
            Value::Number(n) => n.as_f64().is_some_and(|x| x != 0.0),
            Value::String(s) => !s.is_empty(),
            Value::Array(a) => !a.is_empty(),
            Value::Object(o) => !o.is_empty(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resolves_preflight_and_custom_sibling_paths() {
        assert_eq!(
            ReviewReuseVerify::sibling_path(Path::new("/tmp/preflight.json"), "review-attestation.json"),
            Some(PathBuf::from("/tmp/review-attestation.json"))
        );
        assert_eq!(
            ReviewReuseVerify::sibling_path(Path::new("/tmp/custom.json"), "gate-evidence.json"),
            Some(PathBuf::from("/tmp/custom-gate-evidence.json"))
        );
    }
}
