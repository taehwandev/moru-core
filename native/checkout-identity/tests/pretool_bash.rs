//! Owner: Bash pretool process contract. Allowed imports: std, serde_json.
//! Forbidden imports: gate internals, real HOME or session state.
//! Callers/tests: Cargo integration tests. Verification: pretool_bash.
use serde_json::json;
use std::io::Write;
use std::os::unix::fs::PermissionsExt;
use std::path::Path;
use std::process::{Command, Stdio};
use std::{env, fs};

#[test]
fn pretool_bash_completes_or_replays_original_bytes_once() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../..")
        .canonicalize()
        .unwrap();
    let home = env::temp_dir().join(format!("moru-bash-{}", std::process::id()));
    fs::create_dir(&home).unwrap();
    let home = home.canonicalize().unwrap();
    let bin = home.join(".moru/bin");
    fs::create_dir_all(&bin).unwrap();
    fs::write(
        home.join(".moru/moru-root"),
        root.as_os_str().as_encoded_bytes(),
    )
    .unwrap();
    // A replay must not select a backend for commands the callback starts.
    let spy = bin.join("python3");
    fs::write(
        &spy,
        "#!/bin/sh\nprintf '%s\\n' \"$2\" >> calls\ntest -z \"${MORU_LAUNCHER_BACKEND+set}\" || exit 74\n/bin/cat\nexit 73\n",
    )
    .unwrap();
    fs::set_permissions(&spy, fs::Permissions::from_mode(0o755)).unwrap();
    fs::write(home.join("notes"), "fixture").unwrap();
    let calls = home.join("calls");
    let mut expected = String::new();
    for alias in ["claude-pretool-gate", "codex-pretool-gate"] {
        for (command, native) in [
            (
                "ls; cat notes | grep -n fixture | head -n 2 && echo done\ngit status",
                true,
            ),
            ("ls; cat notes | grep fixture | unknown && echo done", false),
            ("cat orchard/fruit | head -2 || true", true),
            ("cat orchard/fruit || touch marker", false),
            ("cat orchard/fruit notes/child", false),
            ("cat orchard", true),
            ("cat orchard >written", false),
            ("git -C ../absent-orchard status -sb", true),
            ("git -C ../absent-orchard diff --output=written", false),
            ("python3 -m unittest suite", false),
            ("\tpwd;ls|wc", true),
            ("# note\nLC_ALL=C cat notes", true),
            ("ls&&pwd", true),
            ("grep -rn fixture . --include=*.txt | wc -l", true),
            ("rg -n fixture ./*.txt", true),
            ("rg -n fixture *.txt", false),
            ("cat ./*; echo worktree remove", false),
            ("uniq ./*.txt", false),
            ("ls; git diff --output=written | wc -l", false),
            ("ls; echo '|' touch written", false),
            ("git branch 2>/dev/null", false),
            ("uniq notes 2>/dev/null", false),
            ("cat notes | awk '{print $1}' 2>/dev/null", false),
            ("find . -name '*.rs' -execdir touch marker +", false),
            ("git -C . log -1 --output=out || true", false),
            ("ls || grep -E 'a|b' notes 2>&1 | sort -uo out", false),
            ("ls # check\ntouch marker", false),
            ("git -C . diff --stat HEAD 2>&1 | sort -u || true", true),
            ("find . -type f -name '*.rs' 2>/dev/null | wc -l", true),
            ("cat notes | awk '{print $1}' | uniq -c", true),
            ("LC_ALL=C grep -E 'a|b' notes >/dev/null || pwd", true),
        ] {
            let payload = json!({"cwd":home,"tool_name":"Bash","tool_input":{"command":command}});
            let raw = format!("  {payload} \n");
            let mut child = Command::new(env!("CARGO_BIN_EXE_moru-native-launcher"))
                .arg(bin.join("moru-hook"))
                .arg(alias)
                .current_dir(&home)
                .env_clear()
                .env("HOME", &home)
                .env("PATH", &bin)
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .spawn()
                .unwrap();
            child
                .stdin
                .take()
                .unwrap()
                .write_all(raw.as_bytes())
                .unwrap();
            let out = child.wait_with_output().unwrap();
            assert!(out.stderr.is_empty());
            if native {
                assert!(
                    out.status.success() && out.stdout.is_empty(),
                    "{alias}: {command}"
                );
            } else {
                expected.push_str(&format!("{alias}\n"));
                assert_eq!(out.status.code(), Some(73), "{command}");
                assert_eq!(out.stdout, raw.as_bytes());
            }
            assert_eq!(fs::read_to_string(&calls).unwrap_or_default(), expected);
        }
    }
    fs::remove_dir_all(home).unwrap();
}
