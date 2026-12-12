//! owner: page verification path classification; allowed imports: serde, collections and lexical paths;
//! forbidden imports: Git, files, browser, request parsing and state I/O;
//! callers/tests: agy_hook_verify and test_page_verify_scope_batches;
//! verification: shell roots, entry points, ownership boundaries and ordered notices.

use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::HashSet;
use std::path::Path;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Scope {
    changed: Vec<String>,
    owned: Vec<String>,
    #[serde(default)]
    summary: bool,
    shell: HashSet<String>,
    web: HashSet<String>,
    excluded: HashSet<String>,
    entries: HashSet<String>,
}

fn normalize(raw: &str) -> String {
    raw.replace('\\', "/")
        .trim_start_matches(['.', '/'])
        .to_owned()
}

fn extension(path: &Path) -> String {
    path.extension()
        .and_then(|ext| ext.to_str())
        .map(|ext| format!(".{}", ext.to_ascii_lowercase()))
        .unwrap_or_default()
}

impl Scope {
    fn role(&self, normalized: &str) -> &'static str {
        let path = Path::new(normalized);
        let suffix = extension(path);
        if self.shell.contains(&suffix) {
            return "entry";
        }
        let root = normalized
            .split('/')
            .next()
            .unwrap_or_default()
            .to_ascii_lowercase();
        if self.excluded.contains(&root) || !self.web.contains(&suffix) {
            return "other";
        }
        let stem = path
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or_default();
        if self.entries.contains(&stem.to_ascii_lowercase()) {
            "entry"
        } else {
            "script"
        }
    }

    fn owns_shell(&self, token: &str) -> bool {
        let target = token.trim_end_matches(['/', '*']);
        let lower = token.to_ascii_lowercase();
        self.role(&normalize(target)) != "other"
            || self.shell.contains(&extension(Path::new(target)))
            || lower.contains("index.html")
            || lower.contains("/ui")
            || lower.starts_with("ui/")
    }
}

fn matches_scope(path: &str, token: &str) -> bool {
    let prefix = token.trim_end_matches('*');
    if prefix.is_empty() {
        return false;
    }
    path.strip_prefix(prefix)
        .is_some_and(|rest| prefix.ends_with('/') || rest.is_empty() || rest.starts_with('/'))
}

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let scope: Scope = serde_json::from_value(payload.clone()).ok()?;
    if scope.changed.is_empty()
        || scope.changed.len() > 4096
        || scope.owned.len() > 128
        || !scope
            .changed
            .iter()
            .chain(&scope.owned)
            .all(|s| s.is_ascii())
    {
        return None;
    }
    let owned: Vec<_> = scope.owned.iter().map(|raw| normalize(raw)).collect();
    let mut rows = Vec::new();
    let mut outside = Vec::new();
    let (mut entry, mut script) = (false, false);
    for (index, raw) in scope.changed.iter().enumerate() {
        let path = normalize(raw);
        let role = scope.role(&path);
        let unowned = role != "other"
            && !owned.is_empty()
            && !owned.iter().any(|token| matches_scope(&path, token));
        if !scope.summary {
            rows.push(if unowned { "outside" } else { role });
        } else if unowned {
            outside.push(index);
        } else {
            entry |= role == "entry";
            script |= role == "script";
        }
    }
    let owns_shell = scope.owned.iter().any(|token| scope.owns_shell(token));
    if !scope.summary {
        return Some(json!({"rows":rows, "owns_shell":owns_shell}));
    }
    // Python retains request parsing and can exclude ordinary scripts only.
    let action = if entry || !outside.is_empty() {
        "required"
    } else if script && (owned.is_empty() || owns_shell) {
        "script"
    } else {
        "skip"
    };
    Some(json!({"count":scope.changed.len(), "action":action, "outside":outside}))
}

#[cfg(test)]
#[path = "page_verify_scope_tests.rs"]
mod summary_tests;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn directory_matches_components_and_shell_files_beat_excluded_roots() {
        let mut input = json!({
            "changed":["./src/scene/a.TS","src\\scene\\main.JS","src/scenery/a.ts","tools/main.js","tools/ui.css"],
            "owned":["./src/scene/*"], "shell":[".css"], "web":[".ts",".js"],
            "excluded":["tools"], "entries":["main"]
        });
        assert_eq!(
            probe(&input),
            Some(json!({
                "rows":["script","entry","outside","other","outside"],"owns_shell":false
            }))
        );
        input["owned"] = json!(["src/ui/"]);
        assert_eq!(probe(&input).unwrap()["owns_shell"], true);
        input["changed"] = json!(["화면.ts"]);
        assert_eq!(probe(&input), None);
    }
}
