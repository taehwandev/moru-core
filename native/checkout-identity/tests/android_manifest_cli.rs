#![cfg(unix)]

// Owner: direct Android manifest CLI parity; allowed imports: std process only;
// forbidden imports: runtime installation and network; callers/tests: Android
// checker direct script; verification: cargo test --test android_manifest_cli.
use std::{path::Path, process::Command};

#[test]
fn direct_android_cli_uses_the_same_root_native_alias_or_local_fallback() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let test = r#"
import os
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(sys.argv[1]).resolve()
native = Path(sys.argv[2])
script = root / "scripts/check_android_external_skill_manifest.py"
launcher_source = runpy.run_path(str(root / "scripts/support/launcher_python.py"))
with tempfile.TemporaryDirectory(prefix="moru-android-cli-") as directory:
    home = Path(directory)
    bin_dir = home / ".moru/bin"
    bin_dir.mkdir(parents=True)
    pointer = bin_dir.parent / "moru-root"
    pointer.write_text(str(root))
    launcher = bin_dir / "moru-hook"
    launcher.write_text(launcher_source["LAUNCHER_SCRIPT"])
    launcher.chmod(0o755)
    status = home / "native-status"
    wrapper = bin_dir / "moru-hook-native"
    wrapper.write_text(
        '#!/bin/sh\n' + shlex.quote(str(native)) + ' "$@"\n'
        'status=$?\nprintf "%s" "$status" > ' + shlex.quote(str(status)) + '\nexit "$status"\n'
    )
    wrapper.chmod(0o755)
    env = {"HOME": str(home), "PATH": os.environ["PATH"], "PYTHONUTF8": "1",
           "MORU_HOME": str(home), "MORU_HOOK_SOFT_FAIL": "1"}
    assert shutil.which("git", path=env["PATH"])
    args = [sys.executable, "-B", str(script), "--ignored-by-legacy-cli"]
    def run(**overrides):
        done = subprocess.run(args, cwd=root, env=env | overrides, capture_output=True, timeout=40)
        return done.returncode, done.stdout, done.stderr

    expected = run(MORU_LAUNCHER_BACKEND="python")
    assert expected[0] in (0, 1), expected
    assert not status.exists()
    assert run() == expected
    assert status.read_text() == str(expected[0])
    # A real native guard refusal enters the Python launcher and declines back
    # to the original invocation, even with soft-fail in the ambient environment.
    assert run(PYTHONPATH=str(home)) == expected
    assert status.read_text() == "125"
    status.unlink()
    pointer.write_text(str(home))
    assert run() == expected
    assert not status.exists()
"#;
    let output = Command::new("python3")
        .args(["-B", "-c", test])
        .arg(root)
        .arg(env!("CARGO_BIN_EXE_moru-native-launcher"))
        .output()
        .expect("run direct Android CLI parity fixture");
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
}
