//! owner: batch path exclusion, creative-path classification, and structure-review file thresholds.
//! allowed imports: serde_json and standard-library path helpers.
//! forbidden imports: git execution, filesystem reads, lifecycle state, and approval logic.
//! callers/tests: agent_review_structure, agent_review_structure_policy, test_agent_structure_limits_config.
//! verification: code extensions remain non-excludable, creative catch-alls are rejected, and review-file limits match.

use serde_json::{json, Map, Value};
use std::path::{Component, Path};

const REVIEW_ASSET_BINARY_EXTENSIONS: &[&str] = &[
    ".3ds", ".abc", ".avi", ".basis", ".bin", ".blend", ".blend1", ".bmp", ".class", ".dae", ".db",
    ".dds", ".dll", ".dylib", ".eot", ".exr", ".fbx", ".flac", ".gif", ".glb", ".gltf", ".gz",
    ".hdr", ".icns", ".ico", ".jar", ".jpeg", ".jpg", ".ktx", ".ktx2", ".m4a", ".mkv", ".mov",
    ".mp3", ".mp4", ".mtl", ".o", ".obj", ".ogg", ".otf", ".pdf", ".ply", ".png", ".pyc", ".pyo",
    ".so", ".sqlite", ".sqlite3", ".stl", ".svg", ".tar", ".tga", ".tif", ".tiff", ".ttf", ".usd",
    ".usda", ".usdc", ".usdz", ".wasm", ".wav", ".webm", ".webp", ".woff", ".woff2", ".xz", ".zip",
    ".7z",
];

const STRUCTURE_CODE_EXTENSIONS: &[&str] = &[
    ".c", ".cc", ".cpp", ".cs", ".css", ".cjs", ".dart", ".go", ".h", ".hpp", ".java", ".js",
    ".jsx", ".kt", ".kts", ".m", ".mjs", ".mm", ".php", ".py", ".rb", ".rs", ".sass", ".scss",
    ".svelte", ".swift", ".ts", ".tsx", ".vue",
];

const BROAD_CODE_ROOT_NAMES: &[&str] = &[
    "src", "lib", "app", "apps", "packages", "pkg", "scripts", "source", "sources",
];

pub(super) fn classify_paths(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let exclude_patterns = match obj.get("exclude_paths") {
        Some(value) => string_list(value)?,
        None => Vec::new(),
    };
    let creative_patterns = match obj.get("creative_paths") {
        Some(value) => string_list(value)?,
        None => Vec::new(),
    };
    let exclude_blender = obj
        .get("exclude_blender_scripts")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    if exclude_patterns.iter().any(|p| p.contains('['))
        || creative_patterns.iter().any(|p| p.contains('['))
    {
        return None;
    }
    let safe_creative: Vec<&str> = creative_patterns
        .iter()
        .map(String::as_str)
        .filter(|p| !is_forbidden_creative_pattern(p))
        .collect();
    let exclude_refs: Vec<&str> = exclude_patterns.iter().map(String::as_str).collect();
    let mut out = Map::new();
    if let Some(paths) = obj.get("exclude_check_paths") {
        let flags: Vec<bool> = string_list(paths)?
            .iter()
            .map(|p| is_excluded(p, &exclude_refs, exclude_blender))
            .collect();
        out.insert("excluded".into(), json!(flags));
    }
    if let Some(paths) = obj.get("creative_check_paths") {
        let flags: Vec<bool> = string_list(paths)?
            .iter()
            .map(|p| is_creative(p, &safe_creative))
            .collect();
        out.insert("creative".into(), json!(flags));
    }
    let review_files = match obj.get("include_review_files") {
        Some(Value::Bool(true)) => obj.get("files"),
        _ => obj.get("review_files"),
    };
    if let Some(files) = review_files {
        out.insert("structure_review_files".into(), review_files_batch(files)?);
    }
    if let Some(rule) = obj.get("import_rule") {
        out.insert("import_results".into(), import_results(rule)?);
    }
    if let Some(rules) = obj.get("import_rules") {
        let rules = rules.as_array()?;
        let rows = obj.get("import_rows")?.as_array()?;
        if rules.len() > 128 || rows.len().checked_mul(rules.len())? > 16384 {
            return None;
        }
        let groups: Vec<_> = rules
            .iter()
            .map(|rule| match_imports(rule, rows, true))
            .collect();
        out.insert("import_groups".into(), json!(groups));
    }
    Some(Value::Object(out))
}

fn import_results(rule: &Value) -> Option<Value> {
    match_imports(rule, rule.get("rows")?.as_array()?, false)
}

fn match_imports(rule: &Value, rows: &[Value], grouped: bool) -> Option<Value> {
    let patterns = if grouped {
        string_list(rule.get("paths")?)?
    } else {
        Vec::new()
    };
    let forbidden = string_list(rule.get("forbidden")?)?;
    let allowed = string_list(rule.get("allowed")?)?;
    let prefixes = string_list(rule.get("prefixes")?)?;
    let external = rule.get("external")?.as_bool()?;
    if forbidden
        .iter()
        .chain(&allowed)
        .chain(&prefixes)
        .chain(&patterns)
        .any(|p| p.contains('[') && (!grouped || !simple_classes(p)))
    {
        return None;
    }
    let mut results = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        if grouped {
            let path = row.get("path")?.as_str()?;
            if !patterns.iter().any(|p| matches_one(path, p)) {
                continue;
            }
        }
        let spec = row.get("spec")?.as_str()?;
        let candidates = string_list(row.get("candidates")?)?;
        let hits = |pattern: &String| candidates.iter().any(|c| matches_one(c, pattern));
        let blocked: Vec<usize> = forbidden
            .iter()
            .enumerate()
            .filter_map(|(i, p)| hits(p).then_some(i))
            .collect();
        let check = !external || spec.starts_with('.') || prefixes.iter().any(hits);
        let denied = !allowed.is_empty() && check && !allowed.iter().any(hits);
        results.push(if grouped {
            json!({"index":index, "blocked":blocked, "denied":denied})
        } else {
            json!({"spec": spec, "candidates": candidates, "blocked": blocked, "denied": denied})
        });
    }
    Some(Value::Array(results))
}

fn review_files_batch(value: &Value) -> Option<Value> {
    let mut entries = Vec::new();
    for row in value.as_array()? {
        let obj = row.as_object()?;
        let path = obj.get("path")?.as_str()?;
        let line_count = obj.get("line_count")?.as_i64()?;
        let max_lines = obj.get("max_file_lines")?.as_i64()?;
        let warn_lines = obj.get("review_warning_file_lines")?.as_i64()?;
        let metadata = obj.get("metadata").and_then(Value::as_object);
        let status = metadata
            .and_then(|m| m.get("status"))
            .and_then(Value::as_str)
            .unwrap_or("");
        let added_lines = match metadata.and_then(|m| m.get("additions")) {
            Some(Value::Number(n)) => n.as_i64()?,
            Some(Value::Null) | None => {
                if status == "A" {
                    line_count
                } else {
                    0
                }
            }
            _ => return None,
        };
        let threshold = if line_count > max_lines {
            max_lines
        } else if line_count > warn_lines {
            warn_lines
        } else {
            continue;
        };
        entries.push(json!({
            "path": path,
            "line_count": line_count,
            "limit": threshold,
            "added_lines": added_lines,
        }));
    }
    Some(Value::Array(entries))
}

fn is_excluded(path: &str, exclude_patterns: &[&str], exclude_blender_scripts: bool) -> bool {
    let suffix = py_suffix_lower(path);
    if REVIEW_ASSET_BINARY_EXTENSIONS.contains(&suffix.as_str()) {
        return true;
    }
    if exclude_blender_scripts {
        let parts: Vec<String> = Path::new(path)
            .components()
            .filter_map(|c| match c {
                Component::Normal(s) => Some(s.to_string_lossy().to_lowercase()),
                Component::RootDir => Some(String::from("/")),
                _ => None,
            })
            .collect();
        if matches!(
            (
                parts.first().map(String::as_str),
                parts.get(1).map(String::as_str)
            ),
            (Some("tools"), Some("blender"))
                | (Some("scripts"), Some("blender"))
                | (Some("blender"), _)
        ) {
            return true;
        }
    }
    if STRUCTURE_CODE_EXTENSIONS.contains(&suffix.as_str()) {
        return false;
    }
    !exclude_patterns.is_empty() && {
        let posix = py_posix(path);
        exclude_patterns.iter().any(|p| matches_one(&posix, p))
    }
}

fn is_creative(path: &str, safe_patterns: &[&str]) -> bool {
    if safe_patterns.is_empty() {
        return false;
    }
    let posix = py_posix(path);
    safe_patterns.iter().any(|p| matches_one(&posix, p))
}

fn is_forbidden_creative_pattern(pattern: &str) -> bool {
    let parts = normalized_glob_parts(pattern);
    if parts.is_empty() || parts.iter().all(|part| is_wildcard_segment(part)) {
        return true;
    }
    let last_lower = parts[parts.len() - 1].to_ascii_lowercase();
    if let Some(ext) = wildcard_ext(&last_lower) {
        if STRUCTURE_CODE_EXTENSIONS.contains(&ext) {
            let prefix = &parts[..parts.len() - 1];
            if prefix.iter().all(|p| is_wildcard_segment(p))
                || (!prefix.is_empty()
                    && BROAD_CODE_ROOT_NAMES.contains(&prefix[0].to_ascii_lowercase().as_str())
                    && prefix[1..].iter().all(|p| is_wildcard_segment(p)))
            {
                return true;
            }
        }
    }
    parts.len() >= 2
        && BROAD_CODE_ROOT_NAMES.contains(&parts[0].to_ascii_lowercase().as_str())
        && parts[1..].iter().all(|p| is_wildcard_segment(p))
}

fn normalized_glob_parts(pattern: &str) -> Vec<String> {
    let mut normalized = pattern.trim().replace('\\', "/");
    while let Some(rest) = normalized.strip_prefix("./") {
        normalized = rest.to_owned();
    }
    normalized
        .trim_start_matches('/')
        .split('/')
        .filter(|part| !part.is_empty() && *part != ".")
        .map(str::to_owned)
        .collect()
}

fn is_wildcard_segment(part: &str) -> bool {
    let valid_stars = |s: &str| !s.is_empty() && s.bytes().all(|b| b == b'*' || b == b'?');
    let mut chunks = part.split('.');
    let first = chunks.next().unwrap_or("");
    valid_stars(first)
        && match (chunks.next(), chunks.next()) {
            (None, None) => true,
            (Some(second), None) => valid_stars(second),
            _ => false,
        }
}

fn wildcard_ext(segment: &str) -> Option<&str> {
    let dot = segment.find('.')?;
    let (head, ext) = (&segment[..dot], &segment[dot..]);
    if head.is_empty() || !head.bytes().all(|b| b == b'*' || b == b'?') || ext.len() < 2 {
        return None;
    }
    ext[1..]
        .bytes()
        .all(|b| {
            b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'+' | b'.' | b'-')
        })
        .then_some(ext)
}

// Limit classes to short literal sets or one ascending range. Let Python handle
// ambiguous hyphens, escaped characters, nested brackets and malformed classes.
fn simple_classes(pattern: &str) -> bool {
    pattern.split('[').skip(1).all(|part| {
        let Some((class, _)) = part.split_once(']') else {
            return false;
        };
        let literal = |b: &u8| b.is_ascii_alphanumeric() || *b == b'_';
        match class.strip_prefix('!').unwrap_or(class).as_bytes() {
            [lo, b'-', hi] => literal(lo) && literal(hi) && lo <= hi,
            set => (1..=64).contains(&set.len()) && set.iter().all(literal),
        }
    })
}

fn matches_one(value: &str, pattern: &str) -> bool {
    let (value, pattern) = (value.trim_matches('/'), pattern.trim_matches('/'));
    if fnmatch(value, pattern) {
        return true;
    }
    !pattern.contains('*')
        && !pattern.contains('?')
        && !pattern.contains('[')
        && (value == pattern
            || value
                .strip_prefix(pattern)
                .is_some_and(|rest| rest.starts_with('/')))
}

fn fnmatch(text: &str, pattern: &str) -> bool {
    let (t, p): (Vec<char>, Vec<char>) = (text.chars().collect(), pattern.chars().collect());
    let (mut ti, mut pi, mut star_pi, mut star_ti) = (0usize, 0usize, None, 0usize);
    while ti < t.len() {
        let width = match p.get(pi).copied() {
            Some('[') => {
                let Some(end) = p[pi..].iter().position(|&c| c == ']') else {
                    return false;
                };
                let set = &p[pi + 1..pi + end];
                let members = set.strip_prefix(&['!']).unwrap_or(set);
                let hit = match members {
                    [lo, '-', hi] => *lo <= t[ti] && t[ti] <= *hi,
                    _ => members.contains(&t[ti]),
                };
                if hit != set.starts_with(&['!']) {
                    end + 1
                } else {
                    0
                }
            }
            Some('?') => 1,
            Some(ch) if ch != '*' && ch == t[ti] => 1,
            _ => 0,
        };
        if width > 0 {
            ti += 1;
            pi += width;
        } else if pi < p.len() && p[pi] == '*' {
            star_pi = Some(pi);
            star_ti = ti;
            pi += 1;
        } else if let Some(sp) = star_pi {
            pi = sp + 1;
            star_ti += 1;
            ti = star_ti;
        } else {
            return false;
        }
    }
    while pi < p.len() && p[pi] == '*' {
        pi += 1;
    }
    pi == p.len()
}

fn py_suffix_lower(path: &str) -> String {
    match Path::new(path).extension().and_then(|ext| ext.to_str()) {
        Some(ext) if !ext.is_empty() => format!(".{}", ext.to_ascii_lowercase()),
        _ => String::new(),
    }
}

fn py_posix(path: &str) -> String {
    let (mut parts, mut rooted) = (Vec::new(), false);
    for comp in Path::new(path).components() {
        match comp {
            Component::RootDir => rooted = true,
            Component::CurDir => {}
            Component::ParentDir => parts.push(".."),
            Component::Normal(s) => parts.push(s.to_str().unwrap_or("")),
            Component::Prefix(_) => {}
        }
    }
    if rooted {
        format!("/{}", parts.join("/"))
    } else if parts.is_empty() {
        String::from(".")
    } else {
        parts.join("/")
    }
}

fn string_list(value: &Value) -> Option<Vec<String>> {
    value
        .as_array()?
        .iter()
        .map(|item| item.as_str().map(str::to_owned))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn new_paths_check_every_allowlist_and_preserve_duplicate_bans() {
        let rule = json!({"forbidden":["bad","bad"], "allowed":["ok"], "prefixes":[],
            "external":false,"rows":[{"spec":"bad/a.py","candidates":["bad/a.py"]},
            {"spec":"ok/b.py","candidates":["ok/b.py"]}]});
        assert_eq!(
            import_results(&rule),
            Some(json!([
                {"spec":"bad/a.py","candidates":["bad/a.py"],"blocked":[0,1],"denied":true},
                {"spec":"ok/b.py","candidates":["ok/b.py"],"blocked":[],"denied":false}
            ]))
        );
    }

    #[test]
    fn import_prefixes_external_and_wildcard_specs() {
        let mut rule = json!({"forbidden":["lib/*","lib"], "allowed":["ok"], "prefixes":["lib"],
            "external":true,"rows":[{"spec":"lib.*","candidates":["lib/*"]},
            {"spec":"other","candidates":["other"]},{"spec":"../bad","candidates":["bad"]}]});
        assert_eq!(
            import_results(&rule),
            Some(json!([
                {"spec":"lib.*","candidates":["lib/*"],"blocked":[0,1],"denied":true},
                {"spec":"other","candidates":["other"],"blocked":[],"denied":false},
                {"spec":"../bad","candidates":["bad"],"blocked":[],"denied":true}
            ]))
        );
        rule["allowed"] = json!(["[ab]"]);
        assert_eq!(import_results(&rule), None);
        assert!(matches_one("a*b", "a*"));
    }

    #[test]
    fn grouped_classes_filter_paths_and_decline_only_unsupported_groups() {
        let rule = json!({"paths":["/src/[ab].ts/"], "prefixes":["p[kl]g/*"], "external":true,
            "forbidden":["pkg/[b][0-9]","pkg/[b][0-9]"], "allowed":["pkg/[!ab]?"]});
        let mut bad = rule.clone();
        bad["allowed"] = json!(["bad/[x"]);
        let payload = json!({"import_rules":[rule, bad], "import_rows":[
            {"path":"src/a.ts","spec":"pkg/b7","candidates":["pkg/b7"]},
            {"path":"src/b.ts","spec":"pkg/c8","candidates":["pkg/c8"]},
            {"path":"src/b.ts","spec":"other/d2","candidates":["other/d2"]},
            {"path":"src/c.ts","spec":"pkg/b7","candidates":["pkg/b7"]}
        ]});
        let expected = json!({"import_groups":[[
            {"index":0,"blocked":[0,1],"denied":true},
            {"index":1,"blocked":[],"denied":false},
            {"index":2,"blocked":[],"denied":false}
        ],null]});
        assert_eq!(classify_paths(&payload), Some(expected));
        for invalid in ["[", "[]", "[!]", "[a-]", "[[a]", "[z-a]", "[a-b-c]", "[^a]"] {
            assert!(!simple_classes(invalid));
        }
        assert!(matches_one("a7b8한", "*[0-9][!ab]"));
        assert!(!matches_one("src/a/x", "src/[ab]"));
    }

    #[test]
    fn optional_patterns_default_when_absent_and_reject_invalid_lists() {
        assert_eq!(classify_paths(&json!({})), Some(json!({})));
        assert_eq!(classify_paths(&json!({"exclude_paths": [1]})), None);
        assert_eq!(classify_paths(&json!({"creative_paths": null})), None);
    }

    #[test]
    fn exclusion_creative_and_review_files_match_policy() {
        assert!(!is_excluded("src/app.py", &["src/**"], false));
        assert!(is_excluded("assets/model.glb", &[], false));
        assert!(is_excluded("tools/blender/export.py", &[], true));
        assert!(!is_excluded("tools/blender/export.py", &[], false));
        assert!(is_excluded(
            "docs/data/fixture.json",
            &["docs/data/**"],
            false
        ));
        assert!(is_forbidden_creative_pattern("**/*.py"));
        assert!(is_forbidden_creative_pattern("src/**"));
        assert!(!is_forbidden_creative_pattern("assets/shaders/**"));
        assert!(is_creative(
            "assets/shaders/water.glsl",
            &["assets/shaders/**"]
        ));
        let out = classify_paths(&json!({
            "review_files": [
                {"path": "b.py", "line_count": 350, "max_file_lines": 500, "review_warning_file_lines": 300, "metadata": {"status": "M", "additions": 15}},
                {"path": "c.py", "line_count": 550, "max_file_lines": 500, "review_warning_file_lines": 300, "metadata": {"status": "A"}}
            ]
        }))
        .expect("classified");
        assert_eq!(out["structure_review_files"].as_array().unwrap().len(), 2);
    }
}
