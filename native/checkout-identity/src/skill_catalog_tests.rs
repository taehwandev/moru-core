//! owner: unit tests for native canonical skill catalog and doc-path IDs.
//! allowed imports: parent SkillCatalog, std temp fs/symlinks, JSON.
//! forbidden imports: production state paths, network, subprocesses.
//! callers/tests: skill_catalog.rs cfg(test) module.
//! verification: rules/project roots, PRUNED_RUN_STATE parity, symlink escapes, doc paths.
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

fn route_catalog(paths: Value) -> Option<Value> {
    let (base, project, rules) = temp_workspace();
    write_skill(&rules.join("common/skills/refactoring"));
    write_skill(&project.join(".agents/shared/llm-skills/house-style"));
    let result = SkillCatalog::canonical(&json!({
        "project": project, "rules": rules, "paths": paths,
    }));
    let _ = fs::remove_dir_all(&base);
    result
}

#[test]
fn loaded_reference_does_not_load_every_registered_skill() {
    let result = route_catalog(json!(["common/skills/refactoring/references/cleanup.md"])).unwrap();
    assert_eq!(result["ids"], json!(["house_style", "refactoring"]));
    assert_eq!(result["loaded"], json!(["refactoring"]));
}

#[test]
fn route_entry_cannot_register_an_arbitrary_project_skill() {
    let (base, project, rules) = temp_workspace();
    write_skill(&project.join("docs/skills/arbitrary"));
    let result = SkillCatalog::canonical(&json!({
        "project": project, "rules": rules, "paths": ["docs/skills/arbitrary/SKILL.md"]
    }));
    assert_eq!(result, Some(json!({"ids": [], "loaded": ["arbitrary"]})));
    let _ = fs::remove_dir_all(&base);
}

#[test]
fn nested_references_deduplicate_under_the_first_skill_container() {
    let result = route_catalog(json!([
        ".agents/shared/llm-skills/house-style/SKILL.md",
        ".agents/shared/llm-skills/house-style/references/skills/refactoring/note.md"
    ]))
    .unwrap();
    assert_eq!(result["loaded"], json!(["house_style"]));
}

#[test]
fn windows_manifest_matches_project_local_bundle() {
    let result = route_catalog(json!([r".agents\shared\llm-skills\house-style\SKILL.md"])).unwrap();
    assert_eq!(result["loaded"], json!(["house_style"]));
}

#[test]
fn legacy_route_alias_and_current_document_share_one_id() {
    let result = route_catalog(json!([
        "workflows/skills/small-change/SKILL.md",
        "common/skills/agent-operating-skill/references/small-change.md"
    ]))
    .unwrap();
    assert_eq!(result["loaded"], json!(["agent_operating_skill"]));
}

#[test]
fn ordinary_docs_and_bad_slugs_do_not_imply_loaded_skills() {
    let result =
        route_catalog(json!(["AGENTS.md", "skills/SKILL.md", "skills/../note.md"])).unwrap();
    assert_eq!(result["loaded"], json!([]));
}

#[test]
fn explicit_empty_manifest_still_returns_a_catalog() {
    let result = route_catalog(json!([])).unwrap();
    assert_eq!(
        result,
        json!({"ids": ["house_style", "refactoring"], "loaded": []})
    );
}

#[test]
fn omitted_manifest_keeps_the_original_envelope() {
    let (base, project, rules) = temp_workspace();
    let result = SkillCatalog::canonical(&json!({
        "project": project, "rules": rules, "loaded": ["forged"]
    }));
    assert_eq!(result, Some(json!({"ids": []})));
    let _ = fs::remove_dir_all(&base);
}

#[test]
fn malformed_manifest_declines_the_whole_request() {
    for paths in [
        json!(null),
        json!("docs"),
        json!(["skills/known/SKILL.md", 0]),
    ] {
        assert!(route_catalog(paths).is_none());
    }
}

#[test]
fn supplying_a_manifest_does_not_admit_relative_roots() {
    for (project, rules) in [("relative", "/rules"), ("/project", "relative")] {
        assert!(SkillCatalog::canonical(&json!({
            "project": project, "rules": rules, "paths": ["skills/known/SKILL.md"]
        }))
        .is_none());
    }
}

fn catalog_ids(prepare: impl FnOnce(&Path, &Path)) -> Value {
    let (base, project, rules) = temp_workspace();
    prepare(&project, &rules);
    let result = SkillCatalog::canonical(&json!({"project": project, "rules": rules})).unwrap();
    let _ = fs::remove_dir_all(&base);
    result["ids"].clone()
}

#[test]
fn generated_directories_and_git_are_skipped_at_every_depth() {
    let ids = catalog_ids(|_, rules| {
        for name in [
            ".git",
            ".build",
            ".next",
            ".venv",
            ".worktrees",
            "__pycache__",
            "node_modules",
            "target",
        ] {
            write_skill(&rules.join(name).join("skills/root-copy"));
            write_skill(&rules.join("nested").join(name).join("skills/nested-copy"));
        }
        write_skill(&rules.join("nested/build/skills/authored"));
    });
    assert_eq!(ids, json!(["authored"]));
}

#[test]
fn runtime_state_and_archives_cannot_register_copied_skills() {
    let ids = catalog_ids(|_, rules| {
        for name in [
            "cleanup-archives",
            "cleanup-backups",
            "claude-pretool-gate",
            "hq",
            "pycache",
            "runs",
            "workers",
            "worktrees",
        ] {
            write_skill(&rules.join(".moru").join(name).join("copy/skills/stale"));
        }
        write_skill(&rules.join(".moru/skills/tracked"));
    });
    assert_eq!(ids, json!(["tracked"]));
}

#[test]
fn root_relative_exclusions_do_not_hide_bare_names_or_nested_state() {
    let ids = catalog_ids(|_, rules| {
        write_skill(&rules.join("runs/skills/example"));
        write_skill(&rules.join("worktrees/skills/manual"));
        write_skill(&rules.join("example/.moru/worktrees/skills/guide"));
        write_skill(&rules.join(".moru/worktrees/skills/stale"));
    });
    assert_eq!(ids, json!(["example", "guide", "manual"]));
}

#[test]
fn similar_names_and_unlisted_moru_content_remain_discoverable() {
    let ids = catalog_ids(|_, rules| {
        write_skill(&rules.join(".moru/cleanup-archives-old/skills/archive-guide"));
        write_skill(&rules.join(".moru/custom/skills/custom"));
        write_skill(&rules.join("node_modules_docs/skills/package-help"));
        write_skill(&rules.join("Target/skills/case-sensitive"));
    });
    assert_eq!(
        ids,
        json!(["archive_guide", "case_sensitive", "custom", "package_help"])
    );
}

#[test]
fn project_skill_directories_are_independent_walk_roots() {
    let ids = catalog_ids(|project, _| {
        for root in PROJECT_SKILL_ROOTS {
            let local = project.join(root);
            write_skill(&local.join(".moru/cleanup-backups/stale"));
            write_skill(&local.join(".moru/skills/current"));
            write_skill(&local.join("team/.moru/cleanup-backups/retained"));
        }
    });
    assert_eq!(ids, json!(["current", "retained"]));
}

#[test]
fn exact_directory_exclusion_applies_even_at_the_bundle_level() {
    let ids = catalog_ids(|project, rules| {
        write_skill(&rules.join("common/skills/target"));
        write_skill(&project.join(".agent/skills/node_modules"));
        write_skill(&rules.join("common/skills/target-selection"));
    });
    assert_eq!(ids, json!(["target_selection"]));
}

#[test]
fn route_inventory_stays_independent_of_catalog_exclusions() {
    let (base, project, rules) = temp_workspace();
    let bundle = ".moru/worktrees/old/skills/retired";
    write_skill(&rules.join(bundle));
    let result = SkillCatalog::canonical(&json!({
        "project": project, "rules": rules, "paths": [format!("{bundle}/SKILL.md")]
    }));
    assert_eq!(result, Some(json!({"ids": [], "loaded": ["retired"]})));
    let _ = fs::remove_dir_all(&base);
}

#[test]
fn directory_links_do_not_reenter_skipped_subtrees() {
    let ids = catalog_ids(|_, rules| {
        let archived = rules.join(".moru/cleanup-archives/skills");
        write_skill(&archived.join("old"));
        write_skill(&rules.join("skills/current"));
        symlink(archived, rules.join("skills/linked-copy")).unwrap();
    });
    assert_eq!(ids, json!(["current"]));
}

#[test]
fn file_links_still_require_a_target_inside_the_catalog_root() {
    let ids = catalog_ids(|project, rules| {
        write_skill(&rules.join("templates"));
        write_skill(&project.join("external"));
        for (slug, source) in [
            ("local", rules.join("templates")),
            ("escape", project.join("external")),
        ] {
            let bundle = rules.join(".moru/skills").join(slug);
            fs::create_dir_all(&bundle).unwrap();
            symlink(source.join("SKILL.md"), bundle.join("SKILL.md")).unwrap();
        }
    });
    assert_eq!(ids, json!(["local"]));
}

#[test]
fn in_project_linked_registration_prunes_relative_to_the_registered_root() {
    let ids = catalog_ids(|project, _| {
        let bundles = project.join("stored-bundles");
        write_skill(&bundles.join("registered"));
        write_skill(&bundles.join(".moru/hq/old"));
        fs::create_dir_all(project.join(".codex")).unwrap();
        symlink(bundles, project.join(".codex/skills")).unwrap();
    });
    assert_eq!(ids, json!(["registered"]));
}
