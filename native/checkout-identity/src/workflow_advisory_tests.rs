//! owner: workflow advisory argument and rule admission tests;
//! allowed imports: parent admission functions, serde_json and std;
//! forbidden imports: subprocesses, workflow writers and live state;
//! callers/tests: workflow_advisory_tests;
//! verification: focused launcher binary unit tests.

use super::*;

#[test]
fn only_stateless_markdown() {
    for (tail, allowed) in [
        ("triage --advisory", true),
        ("analysis --advisory --format markdown", true),
        ("triage --advisory --hook-stdin", false),
        ("auto --advisory", false),
        ("build --request update", false),
    ] {
        let mut args = vec![OsString::from("workflow"), OsString::from("route")];
        args.extend(tail.split_whitespace().map(OsString::from));
        assert_eq!(advisory_command(&args).is_some(), allowed, "{tail}");
    }
}

#[test]
fn an_unconditional_surface_requires_full_resolution() {
    let rules = json!({"schema_version":1,"project_signals":[], "request_intents":[{"commands":["analysis"]}]});
    assert!(plain_surfaces(&rules, "triage"));
    assert!(!plain_surfaces(&rules, "analysis"));
}
