//! owner: Codex statusline discovery integration tests; allowed imports: std and
//! Cargo test binary; forbidden imports: installed launchers and providers;
//! callers/tests: Codex setup probe; verification: offline CLI status and config bytes.
use std::fs;
use std::io::Write;
use std::os::unix::fs::symlink;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};

struct Home(PathBuf);

impl Home {
    fn new() -> Self {
        static SERIAL: AtomicUsize = AtomicUsize::new(0);
        let home = std::env::temp_dir().join(format!(
            "moru-codex-discovery-{}-{}",
            std::process::id(),
            SERIAL.fetch_add(1, Ordering::Relaxed),
        ));
        fs::create_dir(&home).unwrap();
        fs::create_dir_all(home.join(".moru/bin")).unwrap();
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        fs::write(home.join(".moru/moru-root"), root.to_str().unwrap()).unwrap();
        Self(home)
    }

    fn probe(&self, operation: &str) -> Output {
        let mut child = Command::new(env!("CARGO_BIN_EXE_moru-native-launcher"))
            .arg(self.0.join(".moru/bin/moru-hook"))
            .args(["--setup-probe", operation])
            .env_clear()
            .env("HOME", &self.0)
            .env("PATH", &self.0)
            .env("PYTHONUTF8", "1")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        child.stdin.take().unwrap().write_all(b"{}").unwrap();
        child.wait_with_output().unwrap()
    }

    fn assert_read_only_plan(&self, real_config: &Path) {
        let original = b"[tui]\r\nstatus_line=[]\r\n";
        fs::write(real_config, original).unwrap();
        let planned = self.probe("codex-status-line-plan");
        assert_eq!(planned.status.code(), Some(0), "{planned:?}");
        assert!(planned.stderr.is_empty(), "{planned:?}");
        assert_eq!(
            serde_json::from_slice::<serde_json::Value>(&planned.stdout).unwrap(),
            serde_json::json!({"schema_version": 1, "result": {"status": "would_update"}}),
        );
        assert_eq!(fs::read(real_config).unwrap(), original);
        let apply = self.probe("codex-status-line-apply");
        assert_eq!(apply.status.code(), Some(125), "{apply:?}");
        assert_eq!(fs::read(real_config).unwrap(), original);
    }
}

impl Drop for Home {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn plans_config_in_symlinked_codex_directory() {
    let home = Home::new();
    let real_dir = home.0.join("settings");
    fs::create_dir(&real_dir).unwrap();
    symlink(&real_dir, home.0.join(".codex")).unwrap();
    home.assert_read_only_plan(&real_dir.join("config.toml"));
}

#[test]
fn plans_symlinked_config_file() {
    let home = Home::new();
    let real = home.0.join("settings.toml");
    fs::create_dir(home.0.join(".codex")).unwrap();
    symlink(&real, home.0.join(".codex/config.toml")).unwrap();
    home.assert_read_only_plan(&real);
}

#[test]
fn plans_hard_linked_config_file() {
    let home = Home::new();
    let real = home.0.join("settings.toml");
    fs::create_dir(home.0.join(".codex")).unwrap();
    fs::File::create(&real).unwrap();
    fs::hard_link(&real, home.0.join(".codex/config.toml")).unwrap();
    home.assert_read_only_plan(&real);
}
