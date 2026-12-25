use super::BuildRuntimePolicy;
use serde_json::json;

#[test]
fn preflight_plan_guards_posix_toolchain_and_builds_offline_locked_commands() {
    let non_posix = BuildRuntimePolicy::probe(
        "build-runtime-preflight-plan",
        &json!({
            "os_name": "nt", "has_cargo": true, "has_rustc": true,
            "project_root": "/repo", "package_dir": "/repo/native/checkout-identity",
            "state_dir": "/repo/.moru/native", "name": "moru-checkout-identity",
            "launcher_name": "moru-native-launcher",
        }),
    )
    .expect("non posix");
    assert_eq!(non_posix["admitted"], false);
    assert_eq!(
        non_posix["error"],
        "this migration stage supports POSIX hosts only"
    );

    let no_tools = BuildRuntimePolicy::probe(
        "build-runtime-preflight-plan",
        &json!({
            "os_name": "posix", "has_cargo": false, "has_rustc": true,
            "project_root": "/repo", "package_dir": "/repo/native/checkout-identity",
            "state_dir": "/repo/.moru/native", "name": "moru-checkout-identity",
            "launcher_name": "moru-native-launcher",
        }),
    )
    .expect("no tools");
    assert_eq!(no_tools["admitted"], false);
    assert!(no_tools["error"]
        .as_str()
        .unwrap()
        .contains("no tools are installed automatically"));

    let ok = BuildRuntimePolicy::probe(
        "build-runtime-preflight-plan",
        &json!({
            "os_name": "posix", "has_cargo": true, "has_rustc": true,
            "project_root": "/repo", "package_dir": "/repo/native/checkout-identity",
            "state_dir": "/repo/.moru/native", "name": "moru-checkout-identity",
            "launcher_name": "moru-native-launcher",
        }),
    )
    .expect("ok");
    assert_eq!(ok["admitted"], true);
    assert_eq!(
        ok["plan"]["cargo_argv"],
        json!([
            "cargo",
            "build",
            "--release",
            "--locked",
            "--offline",
            "--manifest-path",
            "/repo/native/checkout-identity/Cargo.toml"
        ])
    );
    assert_eq!(
        ok["plan"]["launcher_probe_argv"],
        json!([
            "/repo/.moru/native/cargo-target/release/moru-native-launcher",
            "/repo/scripts/checkout_identity.py",
            "checkout-identity"
        ])
    );
    assert_eq!(
        ok["plan"]["probe_env_overrides"]["MORU_CHECKOUT_IDENTITY_BACKEND"],
        "rust"
    );
}

#[test]
fn source_inputs_policy_filters_caches_and_orders_legacy_vs_full_schemas() {
    let filtered = BuildRuntimePolicy::probe(
        "build-runtime-source-inputs",
        &json!({
            "mode": "filter_scripts",
            "entries": [
                {"relative": "scripts/support", "is_dir": true},
                {"relative": "scripts/support/__pycache__", "is_dir": true},
                {"relative": "scripts/support/__pycache__/x.py", "is_dir": false},
                {"relative": "scripts/support/.pytest_cache/y.py", "is_dir": false},
                {"relative": "scripts/support/a.py", "is_dir": false},
                {"relative": "scripts/support/notes.txt", "is_dir": false},
                {"relative": "scripts/research-triage/decision_contract.json", "is_dir": false},
            ]
        }),
    )
    .expect("filtered");
    assert_eq!(
        filtered["source_files"],
        json!([
            "scripts/research-triage/decision_contract.json",
            "scripts/support/a.py"
        ])
    );
    assert_eq!(
        filtered["directories"],
        json!(["scripts", "scripts/support"])
    );

    let legacy = BuildRuntimePolicy::probe(
        "build-runtime-source-inputs",
        &json!({
            "mode": "order_inputs",
            "has_generator": false,
            "rust_files": ["native/checkout-identity/src/z.rs", "native/checkout-identity/src/a.rs"],
            "extra_package_files": [],
            "script_sources": [],
        }),
    )
    .expect("legacy");
    assert_eq!(legacy["schema"], "legacy");
    assert_eq!(
        legacy["inputs"],
        json!([
            "native/checkout-identity/Cargo.toml",
            "native/checkout-identity/Cargo.lock",
            "native/checkout-identity/src/a.rs",
            "native/checkout-identity/src/z.rs",
        ])
    );

    let full = BuildRuntimePolicy::probe(
        "build-runtime-source-inputs",
        &json!({
            "mode": "order_inputs",
            "has_generator": true,
            "rust_files": ["native/checkout-identity/src/main.rs"],
            "extra_package_files": ["native/checkout-identity/pretool_contract.py"],
            "script_sources": ["scripts/a.py"],
        }),
    )
    .expect("full");
    assert_eq!(full["schema"], "full");
    assert!(full["inputs"]
        .as_array()
        .unwrap()
        .contains(&json!("scripts/support/native_source_inputs.py")));
}

#[test]
fn receipt_project_validates_artifacts_sources_and_assembles_build_json() {
    let sha_a = "a".repeat(64);
    let sha_b = "b".repeat(64);
    let sha_c = "c".repeat(64);
    let ok = BuildRuntimePolicy::probe(
        "build-runtime-receipt-project",
        &json!({
            "checkout_artifact": {"binary": "/repo/.moru/native/bin/moru-checkout-identity", "bytes": 14, "sha256": sha_a},
            "launcher_artifact": {"binary": "/repo/.moru/native/bin/moru-native-launcher", "bytes": 26, "sha256": sha_b},
            "rustc": "  rustc 1.85.0 \n",
            "source_sha256": {"native/checkout-identity/Cargo.toml": sha_c},
        }),
    )
    .expect("ok");
    assert_eq!(ok["valid"], true);
    assert_eq!(ok["receipt"]["rustc"], "rustc 1.85.0");
    assert_eq!(ok["receipt"]["bytes"], 14);
    assert_eq!(ok["receipt"]["launcher"]["bytes"], 26);

    let bad_sha = BuildRuntimePolicy::probe(
        "build-runtime-receipt-project",
        &json!({
            "checkout_artifact": {"binary": "/bin/a", "bytes": 1, "sha256": "BAD"},
            "launcher_artifact": {"binary": "/bin/b", "bytes": 1, "sha256": sha_b},
            "rustc": "rustc 1.85.0",
            "source_sha256": {},
        }),
    )
    .expect("bad sha");
    assert_eq!(bad_sha["valid"], false);

    let bad_path = BuildRuntimePolicy::probe(
        "build-runtime-receipt-project",
        &json!({
            "checkout_artifact": {"binary": "/bin/a", "bytes": 1, "sha256": sha_a},
            "launcher_artifact": {"binary": "/bin/b", "bytes": 1, "sha256": sha_b},
            "rustc": "rustc 1.85.0",
            "source_sha256": {"../escape.rs": sha_c},
        }),
    )
    .expect("bad path");
    assert_eq!(bad_path["valid"], false);
}
