//! Owner: canonical destinations for flat guidance cards.
//! Allowed imports: std path types. Forbidden imports: filesystem operations.
//! Callers/tests: bundle rendering and link relocation; bundle_layout fixture.
use std::path::{Path, PathBuf};

pub(in crate::completion_process) fn bundle_paths(relative: &Path) -> Option<(PathBuf, PathBuf)> {
    let parts: Vec<_> = relative.iter().map(|p| p.to_str()).collect::<Option<_>>()?;
    let name = match parts.as_slice() {
        ["workflows", "README.md"] | [.., "SKILL.md"] => return None,
        ["common" | "workflows" | "product-patterns" | "docs", name] | ["platforms", _, name] => {
            *name
        }
        _ => return None,
    };
    let Some(stem) = name.strip_suffix(".md").filter(|stem| !stem.is_empty()) else {
        return None;
    };
    if matches!(stem, "." | "..") {
        return None;
    }
    let bundle = relative.parent()?.join("skills").join(stem);
    Some((
        bundle.join("SKILL.md"),
        bundle.join("references/current-guidance.md"),
    ))
}
