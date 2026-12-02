use serde_json::{json, Value};
use std::{fs, path::PathBuf, process::Command};

struct Scratch(PathBuf);

impl Scratch {
    fn new() -> Self {
        let template = std::env::temp_dir().join("moru-smoke-fixture-XXXXXX");
        let mut bytes = template.as_os_str().as_encoded_bytes().to_vec();
        bytes.push(0);
        assert!(!unsafe { libc::mkdtemp(bytes.as_mut_ptr().cast()) }.is_null());
        let path = std::str::from_utf8(&bytes[..bytes.len() - 1]).unwrap();
        Self(PathBuf::from(path).canonicalize().unwrap())
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

#[test]
fn existing_bundle_receipts_match_python_without_any_executables_on_path() {
    let scratch = Scratch::new();
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../..")
        .canonicalize()
        .unwrap();
    let home = scratch.0.join("home");
    let bin = home.join(".moru/bin");
    let bundle = scratch.0.join("fixture 한글");
    let no_executables = scratch.0.join("empty-path");
    for directory in [
        bin.clone(),
        bundle.join("summary"),
        bundle.join("frames"),
        no_executables.clone(),
    ] {
        fs::create_dir_all(directory).unwrap();
    }
    fs::write(
        home.join(".moru/moru-root"),
        root.as_os_str().as_encoded_bytes(),
    )
    .unwrap();
    let launcher = bin.join("moru-hook");
    fs::write(&launcher, b"").unwrap();

    let mut summary = json!({
        "meta": {"fileKey": "FILE", "startNodeId": "1:1", "generatedAt": "synthetic"},
        "screens": [{"id": "1:1", "name": "가", "type": "FRAME", "width": 1,
                     "height": 1, "imagePath": "frames/screen.png"}],
        "flowEdges": [], "flowInteractions": [], "components": [], "componentBlueprints": [],
        "designTokens": {"variables": {}}, "colors": [], "gradients": [], "textStyles": [],
        "textRuns": [], "effects": [], "layoutMetrics": {},
        "layoutNodes": [{"id": "1:1", "type": "FRAME"}],
        "assetCandidates": [], "assetInventory": [], "warnings": [],
    });
    let mut png = b"\x89PNG\r\n\x1a\n\0\0\0\0\0\0\0\0".to_vec();
    png.extend(2_u32.to_be_bytes());
    png.extend(2_u32.to_be_bytes());
    fs::write(bundle.join("frames/screen.png"), png).unwrap();
    let summary_path = bundle.join("summary/design-summary.json");
    let fixture_args = ["--moru-inspect-bundle", bundle.to_str().unwrap(), "1", "2"];
    let native = || {
        Command::new(env!("CARGO_BIN_EXE_moru-native-launcher"))
            .env_clear()
            .env("HOME", &home)
            .env("MORU_HOME", &root)
            .env("PATH", &no_executables)
            .env("PYTHONUTF8", "1")
            .arg(&launcher)
            .arg("figma-live-smoke")
            .args(fixture_args)
            .output()
            .unwrap()
    };

    for code in [0, 1] {
        let contents = summary.to_string();
        fs::write(&summary_path, &contents).unwrap();
        let expected = Command::new("python3")
            .arg("-B")
            .arg(root.join("scripts/figma-handoff/live_smoke.py"))
            .args(fixture_args)
            .output()
            .unwrap();
        assert!(expected.status.success(), "{expected:?}");
        let actual = native();
        assert!(actual.status.success(), "{actual:?}");
        assert!(actual.stderr.is_empty(), "{actual:?}");
        assert_eq!(actual.stdout, expected.stdout);
        let receipt: Value = serde_json::from_slice(&actual.stdout).unwrap();
        assert_eq!(receipt["code"], code);
        assert_eq!(fs::read_to_string(&summary_path).unwrap(), contents);
        summary["layoutNodes"] = json!([]);
    }

    fs::write(&summary_path, "[]").unwrap();
    let invalid = native();
    assert_eq!(invalid.status.code(), Some(1), "{invalid:?}");
    assert!(invalid.stdout.is_empty());
    assert_eq!(
        invalid.stderr,
        b"figma-live-smoke: cannot read summary: summary is not an object\n"
    );
}
