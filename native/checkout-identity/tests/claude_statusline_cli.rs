//! owner: Claude CLI parity tests; allowed imports: std, Cargo launcher and Python
//! reference; forbidden imports: installed launchers and provider APIs;
//! callers/tests: claude-statusline; verification: focused Cargo integration test.
use std::fs;
use std::io::Write;
use std::path::Path;
use std::process::{Command, Output, Stdio};

fn output(command: &mut Command, home: &Path, args: &[&str]) -> Output {
    if args.is_empty() {
        command.env("PYTHONIOENCODING", "UTF_8:strict");
    } else {
        command.env_remove("PYTHONIOENCODING");
    }
    let mut child = command
        .args(args)
        .env("HOME", home)
        .env("NO_COLOR", "1")
        .env("PYTHONUTF8", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(br#"{"model":"Claude"}"#)
        .unwrap();
    child.wait_with_output().unwrap()
}

#[test]
fn claude_cli_profiles_match_python_without_python_on_native_path() {
    let home = std::env::temp_dir().join(format!("moru-claude-cli-{}", std::process::id()));
    fs::create_dir(&home).unwrap();
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    fs::create_dir_all(home.join(".moru/bin")).unwrap();
    fs::write(home.join(".moru/moru-root"), root.to_str().unwrap()).unwrap();

    let profiles: &[(&[&str], &[u8])] = &[
        (&[], b"Claude"),
        (&["--ch", "printf prefix"], b"Claude  prefix"),
        (&["--chai=printf prefix"], b"Claude  prefix"),
        (
            &["--chain=printf first", "--chain", "printf last"],
            b"Claude  last",
        ),
        (&["--chain", "-"], b"Claude"),
    ];
    let results: Vec<_> = profiles
        .iter()
        .map(|(args, expected)| {
            let python = output(
                Command::new("python3").arg(root.join("scripts/claude_statusline.py")),
                &home,
                args,
            );
            let native = output(
                Command::new(env!("CARGO_BIN_EXE_moru-native-launcher"))
                    .arg(home.join(".moru/bin/moru-hook"))
                    .arg("claude-statusline")
                    .env("MORU_HOME", &root)
                    .env("PATH", &home),
                &home,
                args,
            );
            (args, expected, python, native)
        })
        .collect();
    fs::remove_dir_all(&home).unwrap();
    for (args, expected, python, native) in results {
        assert!(python.status.success(), "{args:?}: {python:?}");
        assert_eq!(&python.stdout, expected);
        assert_eq!(
            native.status.code(),
            python.status.code(),
            "{args:?}: {native:?}"
        );
        assert_eq!(native.stdout, python.stdout, "{args:?}");
        assert_eq!(native.stderr, python.stderr, "{args:?}");
    }
}
