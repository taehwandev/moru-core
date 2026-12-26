//! owner: isolated workflow launcher integration test;
//! allowed imports: std process and path, local Python unittest;
//! forbidden imports: runtime installers, live configuration and network;
//! callers/tests: cargo test --test workflow_advisory;
//! verification: test_workflow_native_entry with Cargo's exact executable.

use std::{path::Path, process::Command};

#[test]
fn workflow_advisory_entry() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let output = Command::new("python3")
        .args([
            "-B",
            "-m",
            "unittest",
            "test_workflow_native_entry.AdvisoryLauncherTests",
        ])
        .env("PYTHONPATH", "scripts:tests")
        .env(
            "MORU_WORKFLOW_TEST_BINARY",
            env!("CARGO_BIN_EXE_moru-native-launcher"),
        )
        .current_dir(root)
        .output()
        .expect("run isolated workflow launcher fixtures");
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(
        output.status.success() && !stderr.contains("skipped="),
        "{stderr}"
    );
}
