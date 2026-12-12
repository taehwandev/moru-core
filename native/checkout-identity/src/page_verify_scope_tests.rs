//! owner: page shell decision fixtures; allowed imports: scope probe and serde_json;
//! forbidden imports: Git, filesystem, sessions, browsers and providers;
//! callers/tests: verify_in_session, PageScopeTests and ActionRespondsScopeSkipTests;
//! verification: overrides, request-sensitive scripts and ordered outside indices.

use super::probe;
use serde_json::{json, Value};

fn input(changed: &[&str], owned: &[&str]) -> Value {
    json!({
        "summary":true, "changed":changed, "owned":owned,
        "shell":[".css",".html",".tsx"], "web":[".ts",".js"],
        "excluded":["tools","tests"], "entries":["main","index","app"]
    })
}

#[test]
fn outside_indices_preserve_original_order_duplicates_and_component_boundaries() {
    let changed = [
        "./src/scene/a.js",
        "src/scenery/a.js",
        "tools/main.js",
        "src/scenery/a.js",
        "index.html",
    ];
    assert_eq!(
        probe(&input(&changed, &["src/scene/*"])),
        Some(json!({"count":5,"action":"required","outside":[1,3,4]}))
    );
}

#[test]
fn owned_scene_script_alone_does_not_require_page_verification() {
    let data = input(&["src/scene/mesh.js"], &["src/scene/"]);
    assert_eq!(probe(&data).unwrap()["action"], "skip");
}

#[test]
fn app_entry_overrides_an_excluded_scene() {
    let data = input(&["src\\scene\\MAIN.JS"], &["src/scene/"]);
    assert_eq!(
        probe(&data),
        Some(json!({"count":1,"action":"required","outside":[]}))
    );
}

#[test]
fn ordinary_scripts_leave_request_exclusions_to_python() {
    for owned in [vec![], vec!["src/ui/"], vec!["src/ui/button.js"]] {
        let data = input(&["src/ui/button.js"], &owned);
        assert_eq!(
            probe(&data),
            Some(json!({"count":1,"action":"script","outside":[]}))
        );
    }
}

#[test]
fn excluded_roots_ignore_entry_scripts_but_keep_shell_extensions() {
    let data = input(
        &["tools/main.js", "tests/App.ts", "tools/ui.CSS"],
        &["src/"],
    );
    assert_eq!(
        probe(&data),
        Some(json!({"count":3,"action":"required","outside":[2]}))
    );
}

#[test]
fn early_entry_does_not_hide_later_unowned_paths() {
    let data = input(
        &["src/ui/main.js", "src/ui/other.ts", "app.tsx"],
        &["src/ui/*"],
    );
    assert_eq!(
        probe(&data),
        Some(json!({"count":3,"action":"required","outside":[2]}))
    );
}

#[test]
fn irrelevant_changes_skip_even_when_ui_is_owned() {
    let data = input(&["tools/main.js", "asset.glb", "notes.md"], &["ui/"]);
    assert_eq!(
        probe(&data),
        Some(json!({"count":3,"action":"skip","outside":[]}))
    );
}

#[test]
fn empty_and_unicode_paths_remain_python_decisions() {
    assert!(probe(&input(&[], &[])).is_none());
    assert!(probe(&input(&["src/화면.ts"], &[])).is_none());
    assert!(probe(&input(&["src/ui/main.ts"], &["화면/"])).is_none());
}

#[test]
fn invalid_mode_or_oversized_inputs_decline() {
    let mut data = input(&["index.html"], &[]);
    data["summary"] = json!(1);
    assert!(probe(&data).is_none());
    assert!(probe(&input(&vec!["x"; 4097], &[])).is_none());
    assert!(probe(&input(&["x"], &vec!["ui/"; 129])).is_none());
}

#[test]
fn previous_caller_keeps_the_role_list() {
    let mut data = input(&["main.ts", "src/ui/tab.js"], &["src/ui/"]);
    data.as_object_mut().unwrap().remove("summary");
    assert_eq!(
        probe(&data),
        Some(json!({"rows":["outside","script"],"owns_shell":true}))
    );
}
