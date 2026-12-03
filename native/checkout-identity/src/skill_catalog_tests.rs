//! owner: unit tests for native canonical skill catalog and doc-path IDs.
//! allowed imports: parent SkillCatalog, std temp fs/symlinks, JSON.
//! forbidden imports: production state paths, network, subprocesses.
//! callers/tests: skill_catalog.rs cfg(test) module.
//! verification: rules/project roots, .moru/runs pruning, symlink escapes, doc paths.
use super::*;
use std::os::unix::fs::symlink;
use std::sync::atomic::{AtomicUsize, Ordering};

static COUNTER: AtomicUsize = AtomicUsize::new(0);

fn temp_workspace() -> (PathBuf, PathBuf, PathBuf) {
    let id = COUNTER.fetch_add(1, Ordering::Relaxed);
    let base = std::env::temp_dir().join(format!(
        "moru-skill-catalog-test-{}-{id}",
        std::process::id()
    ));
    let _ = fs::remove_dir_all(&base);
    let project = base.join("project");
    let rules = base.join("rules");
    fs::create_dir_all(&project).unwrap();
    fs::create_dir_all(&rules).unwrap();
    (base, project, rules)
}

fn write_skill(dir: &Path) {
    fs::create_dir_all(dir).unwrap();
    fs::write(dir.join("SKILL.md"), "# Skill\n").unwrap();
}

#[test]
fn canonical_discovers_rules_and_project_roots_and_prunes_run_state() {
    let (base, project, rules) = temp_workspace();
    write_skill(&rules.join("common/skills/refactoring"));
    write_skill(&rules.join(".moru/skills/tracked-skill"));
    write_skill(&rules.join(".moru/runs/r1/common/skills/run-copy"));
    write_skill(&project.join(".agent/skills/editor-qa"));
    write_skill(&project.join(".agents/shared/llm-skills/house-style"));
    write_skill(&project.join("docs/skills/arbitrary"));
    fs::create_dir_all(project.join(".agent/skills/not-a-document/SKILL.md")).unwrap();

    let result = SkillCatalog::canonical(&json!({
        "project": project.to_str().unwrap(),
        "rules": rules.to_str().unwrap(),
    }))
    .unwrap();
    assert_eq!(
        result["ids"],
        json!(["editor_qa", "house_style", "refactoring", "tracked_skill"])
    );
    let _ = fs::remove_dir_all(&base);
}

#[test]
fn symlink_escapes_are_rejected() {
    let (base, project, rules) = temp_workspace();
    write_skill(&rules.join("common/skills/refactoring"));
    let external = base.join("external");
    write_skill(&external.join("escaped-root"));
    fs::create_dir_all(project.join(".codex")).unwrap();
    symlink(&external, project.join(".codex/skills")).unwrap();
    let agent_skills = project.join(".agent/skills");
    fs::create_dir_all(&agent_skills).unwrap();
    symlink(
        external.join("escaped-root"),
        agent_skills.join("escaped-dir"),
    )
    .unwrap();
    fs::create_dir_all(agent_skills.join("escaped-file")).unwrap();
    symlink(
        external.join("escaped-root/SKILL.md"),
        agent_skills.join("escaped-file/SKILL.md"),
    )
    .unwrap();

    let result = SkillCatalog::canonical(&json!({
        "project": project.to_str().unwrap(),
        "rules": rules.to_str().unwrap(),
    }))
    .unwrap();
    assert_eq!(result["ids"], json!(["refactoring"]));
    let _ = fs::remove_dir_all(&base);
}

#[test]
fn doc_paths_normalize_containers_aliases_and_windows_separators() {
    let result = SkillCatalog::doc_paths(&json!({
        "paths": [
            "workflows/skills/agent-task-lifecycle/SKILL.md",
            "workflows/skills/agent-task-lifecycle/references/current-guidance.md",
            ".agents/shared/llm-skills/house-style/references/deep/note.md",
            "common/skills/outer/references/skills/inner.md",
            "workflows\\skills\\small-change\\SKILL.md",
            "AGENTS.md",
            "skills/SKILL.md"
        ]
    }))
    .unwrap();
    assert_eq!(
        result["ids"],
        json!([
            "agent_operating_skill",
            "agent_task_lifecycle",
            "house_style",
            "outer"
        ])
    );
}
