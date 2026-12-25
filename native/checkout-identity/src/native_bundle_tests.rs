use super::*;

fn sample_sources() -> Value {
    json!({"native/checkout-identity/Cargo.toml": "a".repeat(64)})
}

fn sample_observed() -> Value {
    json!({
        "moru-checkout-identity": {"bytes": 22, "sha256": "1".repeat(64)},
        "moru-native-launcher": {"bytes": 20, "sha256": "2".repeat(64)},
    })
}

fn sample_manifest() -> Value {
    json!({
        "schema_version": 1,
        "platform": {"os": "macos", "arch": "arm64"},
        "rustc": "rustc 1.85.0",
        "source_sha256": sample_sources(),
        "artifacts": sample_observed(),
    })
}

#[test]
fn validate_manifest_enforces_schema_host_sources_and_artifact_digests() {
    let ok = NativeBundle::probe(
        "native-bundle-validate-manifest",
        &json!({
            "manifest": sample_manifest(),
            "host_system": "Darwin",
            "host_machine": "ARM64",
            "expected_sources": sample_sources(),
            "observed_artifacts": sample_observed(),
        }),
    )
    .unwrap();
    assert_eq!(
        ok,
        json!({"ok": true, "platform": {"os": "macos", "arch": "arm64"}})
    );

    let mut bool_schema = sample_manifest();
    bool_schema["schema_version"] = json!(true);
    let err = NativeBundle::probe(
        "native-bundle-validate-manifest",
        &json!({
            "manifest": bool_schema,
            "host_system": "Darwin",
            "host_machine": "arm64",
            "expected_sources": sample_sources(),
            "observed_artifacts": sample_observed(),
        }),
    )
    .unwrap();
    assert_eq!(
        err,
        json!({"ok": false, "error": "unsupported bundle schema"})
    );

    let mut bad_hash = sample_manifest();
    bad_hash["artifacts"]["moru-native-launcher"]["sha256"] = json!("3".repeat(64));
    let err = NativeBundle::probe(
        "native-bundle-validate-manifest",
        &json!({
            "manifest": bad_hash,
            "host_system": "Darwin",
            "host_machine": "arm64",
            "expected_sources": sample_sources(),
            "observed_artifacts": sample_observed(),
        }),
    )
    .unwrap();
    assert_eq!(
        err,
        json!({"ok": false, "error": "bundle artifact hash or size mismatch"})
    );

    let unsupported_host = NativeBundle::probe(
        "native-bundle-validate-manifest",
        &json!({
            "manifest": sample_manifest(),
            "host_system": "Windows",
            "host_machine": "x86_64",
            "expected_sources": sample_sources(),
            "observed_artifacts": sample_observed(),
        }),
    )
    .unwrap();
    assert_eq!(
        unsupported_host,
        json!({"ok": false, "error": "native bundles support macOS/Linux arm64 and x86_64 only"})
    );
}

#[test]
fn pack_plan_projects_manifest_renders_python_ascii_json_and_enforces_limits() {
    let receipt = json!({
        "binary": "/src/.moru/native/bin/moru-checkout-identity",
        "bytes": 22,
        "sha256": "1".repeat(64),
        "launcher": {
            "binary": "/src/.moru/native/bin/moru-native-launcher",
            "bytes": 20,
            "sha256": "2".repeat(64),
        },
        "rustc": "rustc 한글",
        "source_sha256": sample_sources(),
    });
    let plan = NativeBundle::probe(
        "native-bundle-pack-plan",
        &json!({
            "receipt": &receipt,
            "host_system": "Linux",
            "host_machine": "AMD64",
            "expected_sources": sample_sources(),
            "observed_artifacts": sample_observed(),
            "limits": {"max_manifest": 262144, "max_bytes": 33554432},
        }),
    )
    .unwrap();
    assert_eq!(plan["ok"], true);
    assert_eq!(
        plan["manifest"]["platform"],
        json!({"os": "linux", "arch": "x86_64"})
    );
    let rendered = plan["manifest_json"].as_str().unwrap();
    assert!(rendered.ends_with('\n'));
    assert!(rendered.contains("\\ud55c\\uae00"));

    let oversize = NativeBundle::probe(
        "native-bundle-pack-plan",
        &json!({
            "receipt": &receipt,
            "host_system": "Linux",
            "host_machine": "x86_64",
            "expected_sources": sample_sources(),
            "observed_artifacts": sample_observed(),
            "limits": {"max_manifest": rendered.len() - 1, "max_bytes": 33554432},
        }),
    )
    .unwrap();
    assert_eq!(
        oversize,
        json!({"ok": false, "error": "bundle manifest exceeds size limit"})
    );
}

#[test]
fn install_plan_projects_receipt_and_declines_malformed_probe_shape() {
    let plan = NativeBundle::probe(
        "native-bundle-install-plan",
        &json!({
            "manifest": sample_manifest(),
            "host_system": "Darwin",
            "host_machine": "aarch64",
            "expected_sources": sample_sources(),
            "observed_artifacts": sample_observed(),
            "binary_paths": {
                "moru-checkout-identity": "/dst/.moru/native/bin/moru-checkout-identity",
                "moru-native-launcher": "/dst/.moru/native/bin/moru-native-launcher",
            },
        }),
    )
    .unwrap();
    assert_eq!(plan["ok"], true);
    assert_eq!(
        plan["receipt"]["binary"],
        "/dst/.moru/native/bin/moru-checkout-identity"
    );
    assert_eq!(
        plan["receipt"]["launcher"]["binary"],
        "/dst/.moru/native/bin/moru-native-launcher"
    );
    assert!(NativeBundle::probe("native-bundle-install-plan", &json!({"extra": true})).is_none());
}
