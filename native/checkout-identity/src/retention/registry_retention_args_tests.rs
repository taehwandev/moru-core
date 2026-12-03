use super::*;

fn args(values: &[&str]) -> Vec<OsString> {
    values.iter().map(OsString::from).collect()
}

#[test]
fn canonical_generated_defaults_and_state_dependencies_are_complete() {
    let policy = RegistryRead::retention_policy().unwrap();
    assert_eq!(policy["keep"], json!(10));
    assert_eq!(policy["abandoned_after_seconds"], json!(30 * 24 * 60 * 60));
    assert_eq!(policy["orphan_after_seconds"], json!(14 * 24 * 60 * 60));
    for state in [
        "running",
        "claiming",
        "completed",
        "cancelled",
        "reconcile_required",
    ] {
        assert!(policy["run_states"]
            .as_array()
            .unwrap()
            .contains(&json!(state)));
    }
    let options = RegistryRead::retention_report_args(&[], &policy).unwrap();
    assert_eq!(options["keep"], policy["keep"]);
    assert_eq!(options["project"], json!(std::env::current_dir().unwrap()));
}

#[test]
fn ordinary_split_equal_repeated_signed_options_match_argparse() {
    let policy = RegistryRead::retention_policy().unwrap();
    let options = RegistryRead::retention_report_args(
        &args(&[
            "--keep",
            "8",
            "--keep=+2",
            "--project=/ordinary/project",
            "--abandoned-after-seconds",
            "-1",
            "--orphan-after-seconds=60",
        ]),
        &policy,
    )
    .unwrap();
    assert_eq!(
        options,
        json!({"project":"/ordinary/project", "keep":2,
        "abandoned_after_seconds":0, "orphan_after_seconds":60})
    );
}

#[test]
fn relative_target_keeps_its_display_path_and_absolute_override_clears_it() {
    let policy = RegistryRead::retention_policy().unwrap();
    let cwd = std::env::current_dir().unwrap();
    let relative = args(&["--project", "./child//."]);
    let options = RegistryRead::retention_report_args(&relative, &policy).unwrap();
    assert_eq!(options["project"], json!(cwd.join("child")));
    assert_eq!(options["display_project"], json!("child"));

    let absolute = args(&["--project=child", "--project=/ordinary/project"]);
    let options = RegistryRead::retention_report_args(&absolute, &policy).unwrap();
    assert_eq!(options["project"], json!("/ordinary/project"));
    assert!(options.get("display_project").is_none());
}

#[test]
fn report_abbreviations_and_python_integer_spellings_stay_native() {
    let policy = RegistryRead::retention_policy().unwrap();
    let options =
        RegistryRead::retention_report_args(&args(&["--kee= ＋1", "--or", " ١_٢ "]), &policy);
    assert!(
        options.is_none(),
        "a fullwidth sign is not a Python integer"
    );
    let options = RegistryRead::retention_report_args(
        &args(&["--kee= １_２ ", "--or", " ١_٢ ", "--ab=-1_0"]),
        &policy,
    )
    .unwrap();
    assert_eq!(options["keep"], 12);
    assert_eq!(options["orphan_after_seconds"], 12);
    assert_eq!(options["abandoned_after_seconds"], 0);
    for (argument, expected) in [
        ("--keep=9223372036854775808", i64::MAX),
        ("--keep=-9223372036854775809", 0),
    ] {
        let options = RegistryRead::retention_report_args(&args(&[argument]), &policy).unwrap();
        assert_eq!(options["keep"], json!(expected));
    }
}

#[test]
fn unsupported_profiles_decline_including_every_apply_form() {
    let policy = RegistryRead::retention_policy().unwrap();
    for values in [
        vec!["--apply"],
        vec!["--apply=true"],
        vec!["--app"],
        vec!["--a", "1"],
        vec!["--keep", "-1_0"],
        vec!["--keep=1__0"],
        vec!["--keep=١ ٢"],
        vec!["--help"],
        vec!["--keep"],
        vec!["--orphan-after-seconds=9223372036854775808"],
        vec!["--keep=1", "extra"],
        vec!["--unknown=value"],
        vec!["--"],
    ] {
        assert!(
            RegistryRead::retention_report_args(&args(&values), &policy).is_none(),
            "{values:?}"
        );
    }
}

#[test]
fn unsupported_metadata_never_admits_a_report() {
    let policy = RegistryRead::retention_policy().unwrap();
    for (name, value) in [
        ("schema_version", json!(2)),
        ("run_id_length", json!(16)),
        ("registry_schema_version", json!(2)),
        ("runs_dir", json!(null)),
        ("state_dir", json!("../outside")),
        ("keep", json!(true)),
        ("run_states", json!([null])),
        ("finished_phases", json!({})),
    ] {
        let mut changed = policy.clone();
        changed[name] = value;
        assert!(
            !RegistryRead::retention_policy_supported(&changed),
            "{name}"
        );
    }
}

#[test]
fn raw_non_utf8_arguments_decline() {
    use std::os::unix::ffi::OsStringExt;
    let policy = RegistryRead::retention_policy().unwrap();
    assert!(RegistryRead::retention_report_args(
        &[
            OsString::from("--project"),
            OsString::from_vec(vec![b'/', 0xff]),
        ],
        &policy
    )
    .is_none());
}
