//! Public read-only retention reports against the forced Python reference.

use serde_json::{json, Value};
use std::{
    fs::{self, File, FileTimes},
    path::{Path, PathBuf},
    process::Command,
    time::UNIX_EPOCH,
};

const RUN: &str = "00000000000000000000000000000001";

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        let directory = std::env::temp_dir();
        for number in 0..1000 {
            let path = directory.join(format!(
                "moru-prune-profile-{}-{number}",
                std::process::id()
            ));
            match fs::create_dir(&path) {
                Ok(()) => return Self(path.canonicalize().unwrap()),
                Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => continue,
                Err(error) => panic!("create retention fixture: {error}"),
            }
        }
        panic!("no free retention fixture directory")
    }

    fn report(&self, registry: Value, phase: Option<&str>, old: bool) -> String {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let project = self.0.join("project");
        let run = project.join(".moru/runs").join(RUN);
        fs::create_dir_all(&run).unwrap();
        if let Some(phase) = phase {
            fs::write(
                run.join("continuation.json"),
                json!({"phase":phase}).to_string(),
            )
            .unwrap();
        }
        fs::write(run.join("evidence"), b"fixture").unwrap();
        if old {
            File::open(&run)
                .unwrap()
                .set_times(FileTimes::new().set_modified(UNIX_EPOCH))
                .unwrap();
        }
        fs::write(
            project.join(".moru/run-registry.json"),
            registry.to_string(),
        )
        .unwrap();

        let bin = self.0.join(".moru/bin");
        fs::create_dir_all(&bin).unwrap();
        fs::write(
            self.0.join(".moru/moru-root"),
            root.as_os_str().as_encoded_bytes(),
        )
        .unwrap();
        let command = |program: &Path| {
            let mut command = Command::new(program);
            command
                .env_clear()
                .env("HOME", &self.0)
                .env("PYTHONUTF8", "1")
                .current_dir(&project);
            command
        };
        let flags = [
            "--keep=0",
            "--abandoned-after-seconds=3600",
            "--orphan-after-seconds=3600",
        ];
        let before = snapshot(&project);
        let native = command(Path::new(env!("CARGO_BIN_EXE_moru-native-launcher")))
            .arg(bin.join("moru-hook"))
            .arg("runs-prune")
            .args(flags)
            .env("PATH", "")
            .output()
            .unwrap();
        assert_eq!(native.status.code(), Some(0), "{:?}", native);
        assert!(native.stderr.is_empty());
        assert_eq!(snapshot(&project), before);

        // An explicit interpreter also supports macOS runners where python3
        // on PATH is the Xcode shim and writes diagnostics under sandboxing.
        let python = std::env::var_os("MORU_TEST_PYTHON").unwrap_or_else(|| "python3".into());
        let reference = command(Path::new(&python))
            .env("PATH", std::env::var_os("PATH").unwrap())
            .env("TMPDIR", &self.0)
            .env("MORU_LAUNCHER_BACKEND", "python")
            .arg("-B")
            .arg(root.join("scripts/runs-prune.py"))
            .args(flags)
            .output()
            .unwrap();
        assert_eq!(native.status, reference.status);
        assert_eq!(native.stderr, reference.stderr);
        assert_eq!(native.stdout, reference.stdout);
        assert_eq!(snapshot(&project), before);
        String::from_utf8(native.stdout).unwrap()
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn snapshot(directory: &Path) -> Vec<(PathBuf, Option<Vec<u8>>)> {
    let mut rows = Vec::new();
    for entry in fs::read_dir(directory).unwrap() {
        let entry = entry.unwrap();
        let path = entry.path();
        let directory = entry.file_type().unwrap().is_dir();
        rows.push((path.clone(), (!directory).then(|| fs::read(&path).unwrap())));
        if directory {
            rows.extend(snapshot(&path));
        }
    }
    rows.sort();
    rows
}

fn registry(version: Value, state: &str) -> Value {
    json!({"schema_version": version, "runs": [{"run_id": RUN, "state": state}]})
}

#[test]
fn empty_registry_makes_old_done_run_removable_as_an_orphan() {
    let output = Fixture::new().report(json!({"schema_version":1,"runs":[]}), Some("done"), true);
    assert!(output.contains("finished: 0  unfinished: 0  abandoned: 0  orphaned: 1\n"));
    assert!(output.contains("removable: 1\n"));
}

#[test]
fn young_orphan_is_counted_but_preserved() {
    let output = Fixture::new().report(json!({"schema_version":1,"runs":[]}), Some("done"), false);
    assert!(output.contains("orphaned: 1\n"));
    assert!(output.ends_with("nothing to remove\n"));
}

#[test]
fn running_registry_entry_protects_old_done_run() {
    let output = Fixture::new().report(registry(json!(1), "running"), Some("done"), true);
    assert!(output.contains(&format!("{RUN}  phase=done\n")));
    assert!(output.ends_with("nothing to remove\n"));
}

#[test]
fn cancelled_registry_entry_is_finished_without_continuation() {
    let output = Fixture::new().report(registry(json!(1), "cancelled"), None, true);
    assert!(output.contains("finished: 1  unfinished: 0"));
    assert!(output.contains("bytes to free: 7\n"));
}

#[test]
fn failed_registry_entry_without_phase_is_preserved_even_when_old() {
    let output = Fixture::new().report(registry(json!(1), "failed"), None, true);
    assert!(output.contains(&format!("{RUN}  phase=unreadable\n")));
    assert!(output.ends_with("nothing to remove\n"));
}

#[test]
fn numeric_schema_equality_keeps_completed_registry_entry_usable() {
    let output = Fixture::new().report(registry(json!(1.0), "completed"), Some("reviewing"), true);
    assert!(output.contains("finished: 1  unfinished: 0  abandoned: 0  orphaned: 0\n"));
    assert!(output.contains("removable: 1\n"));
}
