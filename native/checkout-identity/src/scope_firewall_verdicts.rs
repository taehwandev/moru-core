//! owner: ScopeFirewall path resolution, containment and worker write-scope verdicts.
//! allowed imports: read-only DiscoveryFs resolution, Python text helpers, the bounded glob matcher and JSON.
//! forbidden imports: writes, subprocesses, network, environment, hook output and permission authority.
//! callers/tests: completion_process; claude_pretool_scope_firewall and its focused tests.
//! verification: module tests, Python reference parity, reply replay and fallback on decline.
use super::bounded_glob::BoundedGlob;
use crate::{discovery_fs::DiscoveryFs, python_text::PythonText, text::Text};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};

const WRITE_TOOLS: &[&str] = &["Write", "Edit", "MultiEdit", "NotebookEdit"];
const READ_TOOLS: &[&str] = &["Read", "Grep", "Glob"];
const TEMPLATE_SUFFIXES: &[&str] = &[
    ".example",
    ".sample",
    ".template",
    ".dist",
    ".defaults",
    ".schema",
];

type Verdict = (&'static str, Option<String>);

pub(super) struct ScopeFirewallVerdicts<'a> {
    root: PathBuf,
    rules: Option<PathBuf>,
    owned: Vec<&'a str>,
    forbidden: Vec<&'a str>,
}

impl<'a> ScopeFirewallVerdicts<'a> {
    /// Judge checks in order and stop after the first denial, as the hook does.
    pub(super) fn probe(payload: &'a Value) -> Option<Value> {
        let fields = payload.as_object()?;
        if fields.len() != 5 {
            return None;
        }
        let scope = Self {
            root: resolved_root(fields.get("root")?)?,
            rules: match fields.get("rules_root")? {
                Value::Null => None,
                rules => Some(resolved_root(rules)?),
            },
            owned: strings(fields.get("owned")?)?,
            forbidden: strings(fields.get("forbidden")?)?,
        };
        let mut rows = Vec::new();
        for check in fields.get("checks")?.as_array()? {
            let [tool, target] = check.as_array()?.as_slice() else {
                return None;
            };
            let (code, path) = scope.verdict(tool.as_str()?, target.as_str()?)?;
            rows.push(json!({"code": code, "path": path}));
            if !matches!(code, "ok" | "ok_rules_read") {
                break;
            }
        }
        Some(json!({"verdicts": rows}))
    }

    // None means the local Python rules must decide, never that a path is allowed.
    fn verdict(&self, tool: &str, target: &str) -> Option<Verdict> {
        let writes = WRITE_TOOLS.contains(&tool);
        if !writes && !READ_TOOLS.contains(&tool) {
            return None;
        }
        if target.is_empty() || target.contains('\0') {
            return Some(("invalid_path", None));
        }
        let resolved = DiscoveryFs::resolve_allow_missing(&self.root.join(target))?;
        if let (false, Some(rules)) = (writes, &self.rules) {
            if let Ok(path) = resolved.strip_prefix(rules) {
                let path = posix(path)?;
                if !secret_env(&path) {
                    return Some(("ok_rules_read", Some(path)));
                }
            }
        }
        let Ok(path) = resolved.strip_prefix(&self.root) else {
            return Some(("outside_repo", None));
        };
        let path = posix(path)?;
        let code = if secret_env(&path) {
            "secret_env_blocked"
        } else if !writes {
            "ok"
        } else if matches_any(&path, &self.forbidden)? {
            "forbidden_scope"
        } else if !self.owned.is_empty() && !matches_any(&path, &self.owned)? {
            "outside_owned_scope"
        } else {
            "ok"
        };
        Some((code, Some(path)))
    }
}

fn resolved_root(value: &Value) -> Option<PathBuf> {
    let root = Path::new(value.as_str()?);
    if !root.is_absolute() {
        return None;
    }
    DiscoveryFs::resolve_allow_missing(root)
}

fn strings(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn posix(relative: &Path) -> Option<String> {
    let text = relative.to_str()?;
    Some(if text.is_empty() { "." } else { text }.to_owned())
}

fn secret_env(path: &str) -> bool {
    let name = PythonText::lowercase(path.rsplit('/').next().unwrap_or(path));
    let template = TEMPLATE_SUFFIXES.iter().any(|end| name.ends_with(*end));
    !template && (name == ".env" || name.starts_with(".env."))
}

// Earlier matches win before a later unsupported class declines the request.
fn matches_any(path: &str, patterns: &[&str]) -> Option<bool> {
    for raw in patterns {
        let pattern = Text::py_strip(raw)
            .trim_start_matches("./")
            .trim_start_matches('/');
        if pattern.is_empty() {
            continue;
        }
        let nested = path
            .strip_prefix(pattern.trim_end_matches('/'))
            .is_some_and(|rest| rest.starts_with('/'));
        if path == pattern || nested {
            return Some(true);
        }
        if !BoundedGlob::supported(pattern) {
            return None;
        }
        if BoundedGlob::matches(path, pattern) {
            return Some(true);
        }
    }
    Some(false)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{env, fs, os::unix::fs::symlink};

    fn request(root: &Path, owned: Value, forbidden: Value, checks: Value) -> Value {
        json!({"root": root.to_str().unwrap(), "rules_root": null,
            "owned": owned, "forbidden": forbidden, "checks": checks})
    }

    fn codes(request: &Value) -> Vec<String> {
        let reply = ScopeFirewallVerdicts::probe(request).unwrap();
        let rows = reply["verdicts"].as_array().unwrap().iter();
        rows.map(|row| row["code"].as_str().unwrap().to_owned())
            .collect()
    }

    #[test]
    fn resolves_links_before_containment_and_reads_rules_without_secrets() {
        let base = env::temp_dir().join(format!("moru-scope-firewall-{}", std::process::id()));
        let (root, rules) = (base.join("repo"), base.join("rules"));
        fs::create_dir_all(&root).unwrap();
        fs::create_dir_all(&rules).unwrap();
        symlink(&rules, root.join("linked")).unwrap();
        symlink(".env", root.join("notes.txt")).unwrap();
        let mut input = request(&root, json!([]), json!([]), json!([]));
        for (tool, target, code) in [
            ("Write", "linked/a.md", "outside_repo"),
            ("Read", "../outside.txt", "outside_repo"),
            ("Read", "notes.txt", "secret_env_blocked"),
            ("Read", "missing/../src/a.py", "ok"),
            ("Glob", ".", "ok"),
            ("Edit", "", "invalid_path"),
            ("Edit", "a\0b", "invalid_path"),
        ] {
            input["checks"] = json!([[tool, target]]);
            assert_eq!(codes(&input), [code], "{tool} {target:?}");
        }
        input["rules_root"] = json!(rules.to_str().unwrap());
        for (tool, target, code) in [
            ("Read", "linked/a.md", "ok_rules_read"),
            ("Read", "linked/.env", "outside_repo"),
            ("Write", "linked/a.md", "outside_repo"),
        ] {
            input["checks"] = json!([[tool, target]]);
            assert_eq!(codes(&input), [code], "{tool} {target:?}");
        }
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn write_scope_orders_rules_and_stops_at_the_first_denial() {
        let root = Path::new("/moru-scope-firewall-missing");
        let checks = json!([
            ["Edit", "src/auth/a.py"],
            ["Edit", "src/auth/gen/b.py"],
            ["Edit", "other.py"]
        ]);
        let scoped = |owned, forbidden| codes(&request(root, owned, forbidden, checks.clone()));
        assert_eq!(scoped(json!([]), json!([])), ["ok", "ok", "ok"]);
        assert_eq!(
            scoped(json!([" ./src/auth/ "]), json!(["src/auth/gen"])),
            ["ok", "forbidden_scope"]
        );
        assert_eq!(
            scoped(json!(["src/[ab]*.py"]), json!([])),
            ["ok", "ok", "outside_owned_scope"]
        );
        assert_eq!(scoped(json!(["/"]), json!([])), ["outside_owned_scope"]);
    }

    #[test]
    fn declines_unsupported_requests_instead_of_allowing_them() {
        let root = Path::new("/moru-scope-firewall-missing");
        let base = request(root, json!([]), json!([]), json!([["Edit", "a.py"]]));
        assert!(ScopeFirewallVerdicts::probe(&base).is_some());
        for (field, value) in [
            ("root", json!("relative")),
            ("rules_root", json!("relative")),
            ("owned", json!([1])),
            ("owned", json!(["[!]"])),
            ("forbidden", json!(["src/[z-a].py"])),
            ("checks", json!([["Bash", "cat .env"]])),
            ("checks", json!([["Edit"]])),
            ("extra", json!(true)),
        ] {
            let mut input = base.clone();
            input[field] = value;
            assert!(ScopeFirewallVerdicts::probe(&input).is_none(), "{field}");
        }
    }

    #[test]
    fn secret_names_ignore_case_and_keep_templates_readable() {
        for path in [".env", "a/.ENV", ".env.local", ".env.example.local"] {
            assert!(secret_env(path), "{path}");
        }
        for path in [".env.example", "a/.Env.Prod.Sample", ".envrc", "env", "."] {
            assert!(!secret_env(path), "{path}");
        }
    }
}
