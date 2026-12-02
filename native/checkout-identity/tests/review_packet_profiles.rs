//! Review packet computation profiles against the Python reference.

use std::{path::Path, process::Command};

#[test]
fn review_packet_profiles() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let result = Command::new("python3")
        .current_dir(root)
        .arg("-B")
        .arg("tests/review_packet_profiles.py")
        .arg(env!("CARGO_BIN_EXE_moru-native-launcher"))
        .output()
        .expect("run review packet profiles");
    assert!(
        result.status.success(),
        "{}\n{}",
        String::from_utf8_lossy(&result.stdout),
        String::from_utf8_lossy(&result.stderr)
    );
    eprint!("{}", String::from_utf8_lossy(&result.stderr));
}
