//! owner: frozen loop enrollment and rescan fixtures; allowed imports: inventory, JSON and temporary filesystem;
//! forbidden imports: unittest runners, lifecycle and real project state;
//! callers/tests: LoopCheck.validate and LoopCheck.run in test_agent_loop_check;
//! verification: paired counts, nonfrozen paths, link refusal and fresh scans.

use super::select;
use serde_json::{json, Value};
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};

struct Fixture {
    project: PathBuf,
    payload: Value,
}

impl Fixture {
    fn new() -> Self {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let project = std::env::temp_dir().canonicalize().unwrap().join(format!(
            "moru-frozen-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&project).unwrap();
        let payload = json!({
            "project":project, "directory":"tests",
            "regression_pattern":"test_regression.py", "goal_pattern":"test_goal.py",
            "verifiers":["tests/test_regression.py","tests/test_goal.py"]
        });
        let fixture = Self { project, payload };
        fs::create_dir(fixture.project.join("tests")).unwrap();
        for name in ["test_regression.py", "test_goal.py"] {
            fs::write(fixture.project.join("tests").join(name), "never execute").unwrap();
        }
        fixture
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.project).unwrap();
    }
}

#[test]
fn paired_globs_count_nested_frozen_files_and_ignore_other_names() {
    let mut f = Fixture::new();
    fs::create_dir(f.project.join("tests/pkg")).unwrap();
    fs::write(f.project.join("tests/pkg/test_goal.py"), "").unwrap();
    fs::write(f.project.join("tests/pkg/helper.py"), "").unwrap();
    f.payload["verifiers"]
        .as_array_mut()
        .unwrap()
        .push(json!("tests/pkg/test_goal.py"));
    f.payload["regression_pattern"] = json!("test_*.py");
    assert_eq!(select(&f.payload), Some(json!({"regression":3,"goal":2})));
}

#[test]
fn same_pattern_counts_each_file_for_both_roles() {
    let mut f = Fixture::new();
    f.payload["goal_pattern"] = json!("test_*.py");
    f.payload["regression_pattern"] = json!("test_*.py");
    assert_eq!(select(&f.payload), Some(json!({"regression":2,"goal":2})));
}

#[test]
fn no_goal_is_a_zero_count_for_the_enrollment_diagnostic() {
    let mut f = Fixture::new();
    f.payload["goal_pattern"] = json!("missing_*.py");
    assert_eq!(select(&f.payload), Some(json!({"regression":1,"goal":0})));
}

#[test]
fn nonfrozen_regression_refuses_the_whole_selection() {
    let mut f = Fixture::new();
    f.payload["verifiers"] = json!(["tests/test_goal.py"]);
    assert!(select(&f.payload).is_none());
}

#[test]
fn new_test_between_regression_and_goal_is_detected() {
    let mut f = Fixture::new();
    f.payload["goal_pattern"] = json!("test_goal*.py");
    assert_eq!(select(&f.payload), Some(json!({"regression":1,"goal":1})));
    fs::write(f.project.join("tests/test_goal_shadow.py"), "").unwrap();
    assert!(select(&f.payload).is_none());
}

#[cfg(unix)]
#[test]
fn package_link_declines_even_if_its_name_matches_neither_pattern() {
    let f = Fixture::new();
    std::os::unix::fs::symlink(".", f.project.join("tests/pkg")).unwrap();
    assert!(select(&f.payload).is_none());
}

#[cfg(unix)]
#[test]
fn directory_replaced_with_a_link_cannot_redirect_a_rescan() {
    let f = Fixture::new();
    assert!(select(&f.payload).is_some());
    let tests = f.project.join("tests");
    fs::rename(&tests, f.project.join("original")).unwrap();
    std::os::unix::fs::symlink("original", tests).unwrap();
    assert!(select(&f.payload).is_none());
}

#[test]
fn directory_must_stay_relative_and_present() {
    let mut f = Fixture::new();
    for name in ["", "missing", "tests/../tests", "/tests"] {
        f.payload["directory"] = json!(name);
        assert!(select(&f.payload).is_none());
    }
}

#[test]
fn paired_multi_star_patterns_rescan_for_new_matching_files() {
    let mut f = Fixture::new();
    f.payload["regression_pattern"] = json!("test_*e*s*.py");
    f.payload["goal_pattern"] = json!("t*_*al.py");
    assert_eq!(select(&f.payload), Some(json!({"regression":1,"goal":1})));
    fs::write(f.project.join("tests/test_extra_goal.py"), "").unwrap();
    assert!(select(&f.payload).is_none());
}

#[test]
fn repeated_literals_and_anchors_cannot_overlap() {
    for (pattern, name, expected) in [
        ("test**_a***b*.py", "test_ab.py", true),
        ("test_*a*b*.py", "test_한a글b.py", true),
        ("test_*a*b*.py", "test_ba.py", false),
        ("ab**bc.py", "abc.py", false),
        ("ab*bc*c.py", "abbc.py", false),
        ("*aa*aa*.py", "aaa.py", false),
        ("*aa*aa*.py", "aaaa.py", true),
        ("**.py", ".py", true),
    ] {
        assert_eq!(
            super::Pattern::new(pattern).unwrap().matches(name),
            expected,
            "{pattern}: {name}"
        );
    }
}

#[test]
fn complex_globs_stay_with_python_fnmatch() {
    let mut f = Fixture::new();
    for name in ["test_?oal.py", "test_[g]oal.py", "t*_[g]*al.py", "비행.py"] {
        f.payload["goal_pattern"] = json!(name);
        assert!(select(&f.payload).is_none());
    }
    f.payload["goal_pattern"] = json!(format!("{}.py", "*".repeat(238)));
    assert!(select(&f.payload).is_none());
}

#[test]
fn unknown_fields_and_unbounded_inventory_decline() {
    let mut f = Fixture::new();
    f.payload["extra"] = json!(true);
    assert!(select(&f.payload).is_none());
    f.payload.as_object_mut().unwrap().remove("extra");
    f.payload["verifiers"]
        .as_array_mut()
        .unwrap()
        .extend((0..63).map(|i| json!(format!("other/check_{i}.py"))));
    assert!(select(&f.payload).is_none());
}
