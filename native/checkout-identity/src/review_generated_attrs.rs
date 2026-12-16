//! owner: .gitattributes linguist-generated rule parsing and fnmatchcase evaluation.
//! allowed imports: serde_json, std::fs, std::path::Path.
//! forbidden imports: subprocesses, writes, network, and policy mutation.
//! callers/tests: scripts/agent_review_generated_attrs.py and focused generated-attrs tests.
//! verification: later-line-wins precedence, slash-vs-basename matching, and fnmatchcase glob parity.

use serde_json::{json, Value};
use std::fs;
use std::path::Path;

const MAX_PATHS: usize = 512;
const MAX_ATTRS_BYTES: usize = 256 * 1024;

pub(super) fn evaluate(payload: &Value) -> Option<Value> {
    let map = payload.as_object()?;
    if map.len() != 2 {
        return None;
    }
    let project = map.get("project")?.as_str()?;
    let paths_val = map.get("paths")?.as_array()?;
    if project.is_empty() || project.contains('\0') || paths_val.len() > MAX_PATHS {
        return None;
    }
    let mut paths = Vec::with_capacity(paths_val.len());
    for item in paths_val {
        let p = item.as_str()?;
        if p.contains('\0') {
            return None;
        }
        paths.push(p);
    }

    let attrs_path = Path::new(project).join(".gitattributes");
    let raw = match fs::read(&attrs_path) {
        Ok(bytes) => bytes,
        Err(_) => {
            return Some(json!({
                "declares_generated": false,
                "matches": vec![false; paths.len()],
            }));
        }
    };
    if raw.len() > MAX_ATTRS_BYTES {
        return None;
    }
    let text = String::from_utf8_lossy(&raw);
    let declares_generated = text.contains("linguist-generated");
    if !declares_generated {
        return Some(json!({
            "declares_generated": false,
            "matches": vec![false; paths.len()],
        }));
    }

    let mut rules: Vec<(bool, &str, bool)> = Vec::new();
    for line in text.lines() {
        let mut fields = line.split_whitespace();
        let Some(pattern) = fields.next() else {
            continue;
        };
        if pattern.starts_with('#') {
            continue;
        }
        let attrs: Vec<&str> = fields.collect();
        let setting = if attrs.iter().any(|a| *a == "linguist-generated" || *a == "linguist-generated=true") {
            true
        } else if attrs.iter().any(|a| *a == "-linguist-generated" || *a == "linguist-generated=false") {
            false
        } else {
            continue;
        };
        let has_slash = pattern.trim_end_matches('/').contains('/');
        let trimmed = pattern.trim_start_matches('/');
        rules.push((has_slash, trimmed, setting));
    }

    let mut matches = Vec::with_capacity(paths.len());
    for target in paths {
        let name = target.rsplit('/').next().unwrap_or(target);
        let mut marked = false;
        for &(has_slash, pattern, setting) in &rules {
            let candidate = if has_slash { target } else { name };
            if fnmatchcase(candidate, pattern) {
                marked = setting;
            }
        }
        matches.push(marked);
    }
    Some(json!({
        "declares_generated": true,
        "matches": matches,
    }))
}

fn fnmatchcase(text: &str, pattern: &str) -> bool {
    let t: Vec<char> = text.chars().collect();
    let p: Vec<char> = pattern.chars().collect();
    fnmatch_slice(&t, &p)
}

fn fnmatch_slice(t: &[char], p: &[char]) -> bool {
    let mut ti = 0usize;
    let mut pi = 0usize;
    let mut star_pi: Option<usize> = None;
    let mut star_ti = 0usize;

    while ti < t.len() {
        if pi < p.len() && p[pi] == '*' {
            while pi < p.len() && p[pi] == '*' {
                pi += 1;
            }
            star_pi = Some(pi);
            star_ti = ti;
        } else if pi < p.len() && p[pi] == '?' {
            pi += 1;
            ti += 1;
        } else if pi < p.len() && p[pi] == '[' {
            if let Some((matched, next_pi)) = match_bracket(t[ti], p, pi) {
                if matched {
                    ti += 1;
                    pi = next_pi;
                    continue;
                }
            } else if t[ti] == '[' {
                ti += 1;
                pi += 1;
                continue;
            }
            if let Some(sp) = star_pi {
                star_ti += 1;
                ti = star_ti;
                pi = sp;
            } else {
                return false;
            }
        } else if pi < p.len() && p[pi] == t[ti] {
            pi += 1;
            ti += 1;
        } else if let Some(sp) = star_pi {
            star_ti += 1;
            ti = star_ti;
            pi = sp;
        } else {
            return false;
        }
    }
    while pi < p.len() && p[pi] == '*' {
        pi += 1;
    }
    pi == p.len()
}

fn match_bracket(ch: char, p: &[char], start: usize) -> Option<(bool, usize)> {
    let mut i = start + 1;
    if i >= p.len() {
        return None;
    }
    let negated = if p[i] == '!' {
        i += 1;
        true
    } else {
        false
    };
    let mut j = i;
    if j < p.len() && p[j] == ']' {
        j += 1;
    }
    while j < p.len() && p[j] != ']' {
        j += 1;
    }
    if j >= p.len() {
        return None;
    }
    let content = &p[i..j];
    let mut matched = false;
    let mut k = 0usize;
    while k < content.len() {
        if k + 2 < content.len() && content[k + 1] == '-' {
            if ch >= content[k] && ch <= content[k + 2] {
                matched = true;
            }
            k += 3;
        } else {
            if ch == content[k] {
                matched = true;
            }
            k += 1;
        }
    }
    Some((if negated { !matched } else { matched }, j + 1))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fnmatchcase_handles_wildcards_brackets_and_ranges() {
        assert!(fnmatchcase("builds/run1/main.js", "builds/**"));
        assert!(!fnmatchcase("src/main.js", "builds/**"));
        assert!(fnmatchcase("a1.gen.ts", "a[0-9].gen.*"));
        assert!(!fnmatchcase("ab.gen.ts", "a[0-9].gen.*"));
        assert!(fnmatchcase("ab.gen.ts", "a[!0-9].gen.*"));
        assert!(fnmatchcase("x[y", "x[y"));
    }
}
