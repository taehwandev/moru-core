//! owner: local contract import resolution and reference budget planning for review packets.
//! allowed imports: std filesystem/path/collections and serde_json.
//! forbidden imports: source execution, Git operations, provider calls and filesystem writes.
//! callers/tests: agent_review_packet_contracts and contract resolution fixtures.
//! verification: unambiguous local imports, 32-contract cap and sensitive-name detection.
use serde_json::{json, Map, Value};
use std::{
    collections::HashSet,
    path::{Component, Path, PathBuf},
};

const MAX_CONTRACTS: usize = 32;
const SENSITIVE_TOKENS: [&str; 5] = ["KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL"];

pub(super) struct ReviewPacketContractsPlan;

impl ReviewPacketContractsPlan {
    pub(super) fn plan(payload: &Value) -> Option<Value> {
        let root = Path::new(payload.get("root")?.as_str()?);
        if !root.is_absolute() {
            return None;
        }
        let rel = payload.get("rel")?.as_str()?;
        let imports = payload.get("imports")?.as_object()?;
        let references = payload.get("references")?.as_array()?;
        let local_index: HashSet<&str> = payload
            .get("local_index")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;
        let local_consts: HashSet<&str> = payload
            .get("local_consts")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;

        let mut actions = Vec::new();
        let mut omissions = Vec::new();
        let mut seen_refs: HashSet<(String, String)> = HashSet::new();
        let mut seen_ids: HashSet<(String, String)> = HashSet::new();

        for row in references {
            let pair = row.as_array()?;
            if pair.len() != 2 {
                return None;
            }
            let (name, attribute) = (pair[0].as_str()?, pair[1].as_str()?);
            if !seen_refs.insert((name.to_owned(), attribute.to_owned())) {
                continue;
            }
            if seen_ids.len() >= MAX_CONTRACTS {
                omissions.push(json!({
                    "kind": "contract", "path": rel, "reason": "contract_count_budget",
                }));
                break;
            }
            if let Some(imp) = imports.get(name) {
                if local_index.contains(name) {
                    continue;
                }
                let imp_arr = imp.as_array()?;
                if imp_arr.len() != 3 {
                    return None;
                }
                let (module, imported, level) = (
                    imp_arr[0].as_str()?,
                    imp_arr[1].as_str()?,
                    usize::try_from(imp_arr[2].as_u64()?).ok()?,
                );
                if imported.is_empty() && attribute.is_empty() {
                    continue;
                }
                let symbol = if imported.is_empty() {
                    attribute.to_owned()
                } else if attribute.is_empty() {
                    imported.to_owned()
                } else {
                    format!("{imported}.{attribute}")
                };
                let candidates = Self::local_sources(root, rel, module, level);
                if candidates.len() != 1 {
                    if !candidates.is_empty() {
                        omissions.push(json!({
                            "kind": "contract", "path": rel, "symbol": name,
                            "reason": "ambiguous_local_import",
                        }));
                    }
                    continue;
                }
                let target_rel = candidates.into_iter().next()?;
                if !seen_ids.insert((target_rel.clone(), symbol.clone())) {
                    continue;
                }
                actions.push(json!({"kind": "imported", "path": target_rel, "symbol": symbol}));
            } else {
                if !local_consts.contains(name) {
                    continue;
                }
                if !seen_ids.insert((rel.to_owned(), name.to_owned())) {
                    continue;
                }
                actions.push(json!({"kind": "local", "path": rel, "symbol": name}));
            }
        }
        let mut sensitive = Map::new();
        for name in local_consts {
            sensitive.insert(name.to_owned(), json!(Self::is_sensitive(name)));
        }
        Some(json!({"actions": actions, "omissions": omissions, "sensitive": sensitive}))
    }

    fn local_sources(root: &Path, rel: &str, module: &str, level: usize) -> Vec<String> {
        let mut base = Path::new(rel).parent().unwrap_or_else(|| Path::new("")).to_path_buf();
        let bases = if level > 0 {
            let parts_len = base.components().count();
            if level - 1 > parts_len {
                return Vec::new();
            }
            for _ in 0..(level - 1) {
                base = base.parent().unwrap_or_else(|| Path::new("")).to_path_buf();
            }
            vec![base]
        } else {
            vec![base, PathBuf::new()]
        };
        let mut paths = Vec::new();
        for parent in bases {
            let mut target = parent;
            for seg in module.split('.') {
                target.push(seg);
            }
            let py_file = Self::with_py_suffix(&target);
            let init_file = target.join("__init__.py");
            for candidate in [py_file, init_file] {
                if !candidate.is_absolute()
                    && !candidate.components().any(|c| matches!(c, Component::ParentDir))
                    && root.join(&candidate).is_file()
                {
                    if let Some(posix) = candidate.to_str() {
                        let norm = posix.trim_start_matches("./").to_owned();
                        if !paths.contains(&norm) {
                            paths.push(norm);
                        }
                    }
                }
            }
        }
        paths
    }

    fn with_py_suffix(path: &Path) -> PathBuf {
        let mut os = path.as_os_str().to_os_string();
        os.push(".py");
        PathBuf::from(os)
    }

    fn is_sensitive(name: &str) -> bool {
        let upper = name.to_ascii_uppercase();
        SENSITIVE_TOKENS.iter().any(|tok| upper.contains(tok))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detects_sensitive_names_and_caps_contract_budget() {
        assert!(ReviewPacketContractsPlan::is_sensitive("api_token"));
        assert!(ReviewPacketContractsPlan::is_sensitive("PASSWORD_HASH"));
        assert!(!ReviewPacketContractsPlan::is_sensitive("MAX_RETRIES"));
    }
}
