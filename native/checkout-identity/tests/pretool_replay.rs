//! owner: pretool compatibility process checks
//! allowed imports: std, Cargo test binary
//! forbidden imports: user configuration, live sessions
//! callers/tests: cargo test --test pretool_replay
//! verification: Python receives untouched bytes and the original alias once
use std::{
    env, fs,
    io::Write,
    os::unix::fs::PermissionsExt,
    process::{Command, Stdio},
};

#[test]
fn pretool_replay_preserves_raw_input_and_status() {
    let dir = env::temp_dir().join(format!("pretool-replay-{}", std::process::id()));
    fs::create_dir(&dir).unwrap();
    let python = dir.join("python3");
    fs::write(
        &python,
        "#!/bin/sh\nprintf '%s\\n' \"$@\" >> calls\n/bin/cat\nexit 73\n",
    )
    .unwrap();
    fs::set_permissions(&python, fs::Permissions::from_mode(0o700)).unwrap();
    let calls = dir.join("calls");
    let mut expected = String::new();
    for alias in ["claude-pretool-gate", "codex-pretool-gate"] {
        for raw in [
            b" \t{\"tool_name\":\"Write\",\"tool_input\":null}\r\n".as_slice(),
            b" {\"tool_name\":\"Edit\",\"tool_input\":{\"file_path\":\".env\"}} ",
            b"{\"tool_name\":\"Task\"}\n",
            b"{\"tool_name\":\"Edit\",\xff",
        ] {
            let mut child = Command::new(env!("CARGO_BIN_EXE_moru-native-launcher"))
                .args(["synthetic-launcher", alias])
                .env_clear()
                .env("PATH", &dir)
                .env("HOME", &dir)
                .current_dir(&dir)
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .spawn()
                .unwrap();
            child.stdin.take().unwrap().write_all(raw).unwrap();
            let result = child.wait_with_output().unwrap();
            expected.push_str(&format!("synthetic-launcher\n{alias}\n"));
            assert_eq!(result.status.code(), Some(73));
            assert_eq!(result.stdout, raw);
            assert!(result.stderr.is_empty());
            assert_eq!(fs::read_to_string(&calls).unwrap(), expected);
        }
    }
    fs::remove_file(calls).unwrap();
    fs::remove_file(python).unwrap();
    fs::remove_dir(dir).unwrap();
}
