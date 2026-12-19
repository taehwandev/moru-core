//! owner: AGY launcher regression tests; allowed imports: std and Cargo test binary;
//! forbidden imports: installed launchers and provider APIs; callers/tests:
//! agy-statusline CLI; verification: locked offline Cargo integration test.
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        static SERIAL: AtomicUsize = AtomicUsize::new(0);
        let home = std::env::temp_dir().join(format!(
            "moru-agy-statusline-{}-{}",
            std::process::id(),
            SERIAL.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&home).unwrap();
        Self(home)
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn render(args: &[&str], encoding: Option<&str>, expected: &str) {
    let fixture = Fixture::new();
    let home = &fixture.0;
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let launcher = home.join(".moru/bin/moru-hook");
    fs::create_dir_all(launcher.parent().unwrap()).unwrap();
    fs::write(home.join(".moru/moru-root"), root.to_str().unwrap()).unwrap();

    let mut command = Command::new(env!("CARGO_BIN_EXE_moru-native-launcher"));
    command
        .arg(launcher)
        .arg("agy-statusline")
        .args(args)
        .env_clear()
        .env("HOME", home)
        .env("MORU_HOME", root)
        .env("PATH", home)
        .env("NO_COLOR", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    if let Some(encoding) = encoding {
        command.env("PYTHONIOENCODING", encoding);
    }
    let mut child = command.spawn().unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(r#"{"model":"한글"}"#.as_bytes())
        .unwrap();
    let output = child.wait_with_output().unwrap();
    assert_eq!(output.status.code(), Some(0), "{output:?}");
    assert_eq!(output.stdout, expected.as_bytes());
    assert!(output.stderr.is_empty(), "{output:?}");
}

#[test]
fn unique_chain_option_prefix() {
    render(&["--c", "printf prefix"], None, "한글  prefix");
    render(&["--chai=printf prefix"], None, "한글  prefix");
}

#[test]
fn repeated_chain_uses_last_value() {
    render(
        &["--chain=printf first", "--chain", "printf last"],
        None,
        "한글  last",
    );
}

#[test]
fn negative_number_is_a_separate_chain_value() {
    for value in ["-1", "-.5", "-1.5"] {
        render(&["--chain", value], None, "한글");
    }
}

#[test]
fn single_dash_is_a_separate_chain_value() {
    render(&["--chain", "-"], None, "한글");
}

#[test]
fn explicit_utf8_stream_encoding_without_chain() {
    for encoding in ["utf-8", "utf-8:strict", "UTF8", "UTF_8:strict", "UTF-8"] {
        render(&[], Some(encoding), "한글");
    }
}
