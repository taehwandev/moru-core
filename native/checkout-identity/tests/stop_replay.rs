//! owner: Stop ingress replay contract; allowed imports: std and the Cargo test binary;
//! forbidden imports: live sessions, installers and providers; callers/tests: cargo test --test stop_replay;
//! verification: exact bytes, arguments, invocation count and child exit.
use std::fs;
use std::io::Write;
use std::os::unix::fs::PermissionsExt;
use std::process::{Command, Stdio};

#[test]
fn stop_replays_untouched_input_once() {
    let home = std::env::temp_dir().join(format!("moru-stop-replay-{}", std::process::id()));
    fs::create_dir(&home).unwrap();
    let shim = home.join("python3");
    fs::write(
        &shim,
        "#!/bin/sh\nprintf '%s %s\\n' \"$1\" \"$2\" >&2\n/bin/cat\nexit 71\n",
    )
    .unwrap();
    fs::set_permissions(&shim, fs::Permissions::from_mode(0o700)).unwrap();
    for alias in ["codex-stop-gate", "claude-stop-gate"] {
        for raw in [
            b" \n{bad\0json\xff\n".as_slice(),
            br#" {"approval_pending":true} "#,
        ] {
            let mut child = Command::new(env!("CARGO_BIN_EXE_moru-native-launcher"))
                .env_clear()
                .env("HOME", &home)
                .env("PATH", &home)
                .args(["synthetic", alias])
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .spawn()
                .unwrap();
            child.stdin.take().unwrap().write_all(raw).unwrap();
            let result = child.wait_with_output().unwrap();
            assert_eq!(result.status.code(), Some(71));
            assert_eq!(result.stderr, format!("synthetic {alias}\n").as_bytes());
            assert_eq!(result.stdout, raw);
        }
    }
    fs::remove_file(shim).unwrap();
    fs::remove_dir(home).unwrap();
}
