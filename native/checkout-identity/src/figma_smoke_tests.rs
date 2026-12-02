//! owner: offline smoke regression fixtures; allowed imports: smoke inspector,
//! disposable scratch files; forbidden imports: network, real Figma extraction;
//! callers/tests: native launcher test target; verification: receipts and errors.
use super::{inspect, Options, SmokeWorkspace};
use serde_json::{json, Value};
use std::{fs, path::Path};

const SUMMARY: &str = "summary/design-summary.json";

fn workspace() -> SmokeWorkspace {
    let workspace = SmokeWorkspace::figma(&std::env::temp_dir().canonicalize().unwrap()).unwrap();
    fs::create_dir(workspace.path().join("summary")).unwrap();
    fs::create_dir(workspace.path().join("frames")).unwrap();
    workspace
}

fn inspect_fixture(bundle: &Path) -> std::io::Result<Value> {
    // No compatibility script in this fixture. An accidental Python fallback
    // cannot produce the expected receipt or diagnostic.
    inspect(
        bundle,
        bundle,
        &Options {
            name: "FIGMA_TOKEN",
            url: None,
            quick: true,
            scale: 2.0,
        },
        "2.0",
    )
}

fn write_png(bundle: &Path, width: u32, height: u32) {
    let mut header = b"\x89PNG\r\n\x1a\n\0\0\0\0\0\0\0\0".to_vec();
    header.extend(width.to_be_bytes());
    header.extend(height.to_be_bytes());
    fs::write(bundle.join("frames/screen.png"), header).unwrap();
}

fn write_summary(bundle: &Path, layout: Value) {
    let summary = json!({
        "meta": {"fileKey": "FILE", "startNodeId": "1:1", "generatedAt": "2026-08-12T00:00:00Z"},
        "screens": [{"id": "1:1", "name": "Screen", "type": "FRAME", "width": 100,
                     "height": 200, "imagePath": "frames/screen.png"}],
        "flowEdges": [], "flowInteractions": [], "designTokens": {"variables": {}},
        "components": [], "componentBlueprints": [], "colors": [], "gradients": [],
        "textStyles": [], "textRuns": [], "effects": [], "layoutMetrics": {},
        "layoutNodes": layout, "assetCandidates": [], "assetInventory": [], "warnings": [],
    });
    fs::write(bundle.join(SUMMARY), summary.to_string()).unwrap();
}

#[test]
fn frame_scale_tolerates_one_pixel_and_reports_real_mismatch() {
    let workspace = workspace();
    let bundle = workspace.path();
    write_summary(bundle, json!([{"id": "1:1", "type": "FRAME"}]));
    write_png(bundle, 201, 399);
    assert_eq!(inspect_fixture(bundle).unwrap()["code"], 0);

    write_png(bundle, 150, 400);
    let receipt = inspect_fixture(bundle).unwrap();
    assert_eq!(receipt["code"], 1);
    assert_eq!(
        receipt["after_cleanup"],
        "LIVE SMOKE FAILURES:\n - frame scale mismatch for 1:1: actual=(150, 400) expected=(200, 400)\n"
    );
}

#[test]
fn nonempty_handoff_requires_layout_coverage() {
    let workspace = workspace();
    let bundle = workspace.path();
    write_png(bundle, 200, 400);
    write_summary(bundle, json!([]));
    let receipt = inspect_fixture(bundle).unwrap();
    assert_eq!(receipt["code"], 1);
    assert_eq!(
        receipt["after_cleanup"],
        "LIVE SMOKE FAILURES:\n - layout coverage is empty for a non-empty handoff\n"
    );

    write_summary(bundle, json!([{"id": "1:1", "type": "FRAME"}]));
    assert_eq!(inspect_fixture(bundle).unwrap()["code"], 0);
}

#[test]
fn summary_lookup_and_directory_errors_keep_path_and_errno() {
    let workspace = workspace();
    let bundle = workspace.path();
    let path = bundle.join(SUMMARY);
    for errno in [libc::ENOENT, libc::EISDIR] {
        let error = inspect_fixture(bundle).unwrap_err().to_string();
        assert!(
            error.starts_with(&format!("cannot read summary: [Errno {errno}] ")),
            "{error}"
        );
        assert!(
            error.ends_with(&format!(": '{}'", path.display())),
            "{error}"
        );
        if errno == libc::ENOENT {
            fs::create_dir(&path).unwrap();
        }
    }
}

#[test]
fn invalid_summary_utf8_reports_byte_offset() {
    let workspace = workspace();
    let bundle = workspace.path();
    fs::write(bundle.join(SUMMARY), b"{\r\n\xff}").unwrap();
    assert_eq!(
        inspect_fixture(bundle).unwrap_err().to_string(),
        "cannot read summary: 'utf-8' codec can't decode byte 0xff in position 3: invalid start byte"
    );
}

#[test]
fn invalid_summary_json_reports_normalized_line_and_character() {
    let workspace = workspace();
    let bundle = workspace.path();
    fs::write(bundle.join(SUMMARY), "{\r\n\"한글\": }").unwrap();
    assert_eq!(
        inspect_fixture(bundle).unwrap_err().to_string(),
        "cannot read summary: Expecting value: line 2 column 7 (char 8)"
    );
}

#[test]
fn nonobject_summary_reports_shape_without_python() {
    let workspace = workspace();
    let bundle = workspace.path();
    for value in ["null", "[]", "true", "42", "\"text\""] {
        fs::write(bundle.join(SUMMARY), value).unwrap();
        assert_eq!(
            inspect_fixture(bundle).unwrap_err().to_string(),
            "cannot read summary: summary is not an object",
        );
    }
}
