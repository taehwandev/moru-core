//! Owner: render skill bundle entrypoints and optional compatibility stubs.
//! Allowed imports: Python text semantics, bounded file reads, discovery and bundle links.
//! Forbidden imports: writes and migration admission.
//! Callers/tests: completion probe and skill bundle migration fixtures.
use super::{skill_bundle_links, skill_bundle_sources, skill_bundle_target};
use crate::{discovery_fs::DiscoveryFs, python_text::PythonText};
use serde_json::{json, Value};
use std::{fs::OpenOptions, io::Read, os::unix::fs::OpenOptionsExt, path::Path};

const STUB_MARKER: &str = "moru_skill_bundle_stub: true";
const DRY_RUN_LIMIT: usize = 512 * 1024;

fn path(raw: &str) -> Option<Vec<&str>> {
    if raw.bytes().any(|b| b.is_ascii_control()) {
        return None;
    }
    let parts: Vec<_> = raw.split('/').collect();
    parts
        .iter()
        .all(|part| !matches!(*part, "" | "." | ".."))
        .then_some(parts)
}

fn relative(target: &[&str], base: &[&str]) -> String {
    let common = target.iter().zip(base).take_while(|(a, b)| a == b).count();
    let mut parts = vec![".."; base.len() - common];
    parts.extend_from_slice(&target[common..]);
    if parts.is_empty() {
        ".".into()
    } else {
        parts.join("/")
    }
}

fn key(raw: &str, suffix: &str) -> String {
    let parts: Vec<_> = raw
        .split(|c: char| !c.is_ascii_alphanumeric())
        .filter(|part| !part.is_empty())
        .collect();
    format!("sys_{}_{suffix}", parts.join("_").to_ascii_lowercase())
}

fn title(text: &str, source: &str) -> Option<String> {
    for line in PythonText::splitlines(text) {
        if let Some(title) = line.strip_prefix("# ") {
            return Some(title.trim_matches(PythonText::whitespace).to_owned());
        }
    }
    let stem = source.strip_suffix(".md")?;
    if !stem.is_ascii() || stem.chars().all(|ch| ch == '.') {
        return None;
    }
    let mut previous_cased = false;
    Some(
        stem.chars()
            .map(|ch| {
                let rendered = if ch == '-' {
                    ' '
                } else if previous_cased {
                    ch.to_ascii_lowercase()
                } else {
                    ch.to_ascii_uppercase()
                };
                previous_cased = ch.is_ascii_alphabetic();
                rendered
            })
            .collect(),
    )
}

pub(super) fn render(request: &Value) -> Option<Value> {
    match request.get("mode") {
        Some(mode) if mode == "layout" => return layout(request),
        Some(mode) if mode == "preview" => return preview(request),
        Some(mode) if mode == "dry-run" => return dry_run(request),
        Some(_) => return None,
        None => {}
    }
    let source = request.get("source")?.as_str()?;
    let skill = request.get("skill")?.as_str()?;
    let reference = request.get("reference")?.as_str()?;
    let source_parts = path(source)?;
    let skill_parts = path(skill)?;
    let ref_parts = path(reference)?;
    let title = title(request.get("text")?.as_str()?, source_parts.last()?)?;
    let skill_key = key(&DiscoveryFs::lower(skill)?, "skill");
    let rendered = format!("---\nkeyflow_id: {skill_key}\nstatus: review\ntype: ai-generated\n---\n\n# {title}\n\nUse when the active route selects this skill or its topic applies.\n\nRead `references/current-guidance.md` for applicable decision rules, stop\nconditions and verification before acting. Open related cards only for\nin-scope work, starting with their `SKILL.md`. Use this canonical bundle,\nnot legacy flat paths.\n\nWhen changing routing, confirm it selects this entrypoint. When changing\nguidance, validate the reference's links and frontmatter.\n");
    let stub = if request.get("keep_stub")?.as_bool()? {
        let base = &source_parts[..source_parts.len() - 1];
        let skill_link = relative(&skill_parts, base);
        let ref_link = relative(&ref_parts, base);
        let stub_key = key(&DiscoveryFs::lower(source)?, "compat");
        Some(format!("---\nkeyflow_id: {stub_key}\nstatus: review\ntype: compatibility-entrypoint\nmoru_skill_bundle_stub: true\n---\n\n# {title}\n\nThis compatibility path has moved to the Moru Core skill-bundle layout.\n\n## Read\n\n- `{skill_link}` for the canonical lightweight entrypoint.\n- `{ref_link}` for the full detailed guidance that previously lived here.\n\n## Verification\n\nRoutes should load `{skill}` instead of this compatibility stub.\n"))
    } else {
        None
    };
    Some(json!({"skill":rendered,"stub":stub}))
}

fn layout(request: &Value) -> Option<Value> {
    let source = request.get("source")?.as_str()?;
    path(source)?;
    let (skill, reference) = skill_bundle_target::layout::bundle_paths(Path::new(source))?;
    Some(json!({"skill": skill.to_str()?, "reference": reference.to_str()?}))
}

fn preview(request: &Value) -> Option<Value> {
    let root = Path::new(request.get("root")?.as_str()?);
    if !root.is_absolute() {
        return None;
    }
    let source = request.get("source")?.as_str()?;
    let keep_stub = request.get("keep_stub")?.as_bool()?;
    let paths = layout(request)?;
    let skill = paths["skill"].as_str()?;
    let reference = paths["reference"].as_str()?;
    let old_path = root.join(source);
    let new_path = root.join(reference);
    let current = request.get("text")?.as_str()?;
    let preserved = current
        .contains(STUB_MARKER)
        .then(|| request.get("preserved")?.as_str())
        .flatten();
    let original = preserved.unwrap_or(current);
    let reference_text = if preserved.is_some() {
        Value::Null
    } else {
        skill_bundle_links::payload(&json!({
            "root": root, "old_path": old_path, "new_path": new_path, "text": original,
        }))?
        .get("text")?
        .clone()
    };
    let rendered = render(&json!({
        "source": source, "skill": skill, "reference": reference,
        "text": original, "keep_stub": keep_stub,
    }))?;
    Some(json!({
        "source": source, "skill": skill, "reference": reference,
        "skill_text": rendered["skill"], "stub_text": rendered["stub"],
        "reference_text": reference_text,
    }))
}

fn dry_run(request: &Value) -> Option<Value> {
    let root = Path::new(request.get("root")?.as_str()?);
    let keep_stub = request.get("keep_stub")?.as_bool()?;
    let discovered = skill_bundle_sources::discover(request)?;
    let mut plans = Vec::new();
    let mut input_remaining = DRY_RUN_LIMIT;
    let mut output_remaining = DRY_RUN_LIMIT;
    for entry in discovered.get("sources")?.as_array()? {
        let source = entry.as_str()?;
        let paths = layout(&json!({"source": source}))?;
        let current = read_plan_text(&root.join(source), &mut input_remaining)?;
        let reference = root.join(paths.get("reference")?.as_str()?);
        let preserved = if current.contains(STUB_MARKER) && reference.try_exists().ok()? {
            Some(read_plan_text(&reference, &mut input_remaining)?)
        } else {
            None
        };
        let plan = preview(&json!({
            "root": root, "source": source, "text": current,
            "preserved": preserved, "keep_stub": keep_stub,
        }))?;
        output_remaining =
            output_remaining.checked_sub(serde_json::to_vec(&plan).ok()?.len() + 1)?;
        plans.push(plan);
    }
    Some(json!({"plans": plans}))
}

fn read_plan_text(path: &Path, remaining: &mut usize) -> Option<String> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NONBLOCK)
        .open(path)
        .ok()?;
    let metadata = file.metadata().ok()?;
    if !metadata.is_file() || metadata.len() > *remaining as u64 {
        return None;
    }
    let mut text = String::new();
    file.take(*remaining as u64 + 1)
        .read_to_string(&mut text)
        .ok()?;
    *remaining = remaining.checked_sub(text.len())?;
    // Python's Path.read_text uses universal newline translation.
    Some(text.replace("\r\n", "\n").replace('\r', "\n"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn bundle_layout() {
        let plan = render(&json!({"mode":"layout","source":"platforms/android/ui.md"})).unwrap();
        assert_eq!(plan["skill"], "platforms/android/skills/ui/SKILL.md");
        assert_eq!(
            plan["reference"],
            "platforms/android/skills/ui/references/current-guidance.md"
        );
        assert!(render(&json!({"mode":"layout","source":"workflows/README.md"})).is_none());
    }

    #[test]
    fn bundle_fresh_preview() {
        let root = std::env::temp_dir();
        let plan = render(&json!({
            "mode":"preview", "root":root, "source":"common/card.md",
            "text":"# Card\n[section](#heading)", "keep_stub":false,
        }))
        .unwrap();
        assert_eq!(plan["reference_text"], "# Card\n[section](#heading)");
        assert!(plan["skill_text"].as_str().unwrap().contains("# Card\n"));
        assert!(plan["stub_text"].is_null());
    }

    #[test]
    fn bundle_existing_stub_preview() {
        let root = std::env::temp_dir();
        let plan = render(&json!({
            "mode":"preview", "root":root, "source":"common/card.md",
            "text":"moru_skill_bundle_stub: true\n# Old stub",
            "preserved":"# Original heading\n", "keep_stub":true,
        }))
        .unwrap();
        assert!(plan["reference_text"].is_null());
        for field in ["skill_text", "stub_text"] {
            assert!(plan[field]
                .as_str()
                .unwrap()
                .contains("# Original heading\n"));
        }
    }

    #[test]
    fn bundle_unicode_heading_render() {
        let plan = render(&json!({
            "source":"common/한글.md", "skill":"common/skills/한글/SKILL.md",
            "reference":"common/skills/한글/references/current-guidance.md",
            "text":"# 한글 응답", "keep_stub":true,
        }))
        .unwrap();
        let stub = plan["stub"].as_str().unwrap();
        assert!(stub.contains("keyflow_id: sys_common_md_compat\n"));
        assert!(stub.contains("skills/한글/SKILL.md"));
        assert!(stub.contains("# 한글 응답\n"));
    }

    #[test]
    fn bundle_local_link_variants() {
        let path = std::env::temp_dir().join(format!("skill-bundle-link-{}", std::process::id()));
        fs::create_dir(&path).unwrap();
        let root = path.canonicalize().unwrap();
        fs::write(root.join("asset.txt"), "fixture").unwrap();
        for (destination, raw) in [
            (
                root.join("unused/../preview/guide.md"),
                "asset.txt".to_owned(),
            ),
            (
                root.join("preview/guide.md"),
                format!("/{}/asset.txt", root.display()),
            ),
        ] {
            let result = skill_bundle_links::payload(&json!({
                "root":root, "old_path":root.join("card.md"), "new_path":destination,
                "text":format!("[asset]({raw}#part)"),
            }))
            .unwrap();
            assert_eq!(result["text"], "[asset](../asset.txt#part)");
        }
        fs::remove_dir_all(path).unwrap();
    }
}
