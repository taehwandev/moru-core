//! Runs the source-bound launcher against local smoke and unittest fixtures.

use std::{path::Path, process::Command};

#[test]
fn smoke_and_unittest_execution_contract() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let output = Command::new("python3")
        .args(["-B", "-m", "unittest", "discover", "-s", "tests", "-p"])
        .arg("test_smoke_native_execution.py")
        .env(
            "MORU_SMOKE_TEST_BINARY",
            env!("CARGO_BIN_EXE_moru-native-launcher"),
        )
        .env("PYTHONPATH", root.join("scripts"))
        .current_dir(root)
        .output()
        .expect("run local fixture tests");
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(
        output.status.success() && stderr.contains("Ran 2 tests") && !stderr.contains("skipped="),
        "{stderr}"
    );
}
