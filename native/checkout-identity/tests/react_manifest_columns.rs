//! owner: React manifest terminal-width parity; allowed imports: std;
//! forbidden imports: installed runtimes and network clients;
//! callers/tests: Cargo integration runner; verification: Python CLI output.
use std::{fs, path::Path, process::Command, time::SystemTime};

#[test]
fn offline_columns_profiles_match_the_python_cli() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../..")
        .canonicalize()
        .unwrap();
    let unique = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let fixture = std::env::temp_dir().join(format!("moru-react-columns-{unique}"));
    let bin = fixture.join(".moru/bin");
    fs::create_dir_all(&bin).unwrap();
    let _cleanup = Cleanup(&fixture);
    fs::write(fixture.join(".moru/moru-root"), root.as_os_str().as_encoded_bytes()).unwrap();

    for columns in ["７２", "7_2", "8__0"] {
        for (args, code) in [(["--help"], 0), (["--manifest"], 2)] {
            let reference = Command::new("python3")
                .arg(root.join("scripts/check_react_rn_external_skill_manifest.py"))
                .args(args)
                .current_dir(&fixture)
                .env("COLUMNS", columns)
                .output()
                .unwrap();
            let native = Command::new(env!("CARGO_BIN_EXE_moru-native-launcher"))
                .arg(bin.join("missing-python-fallback"))
                .arg("check-react-rn-skill-manifest")
                .args(args)
                .current_dir(&fixture)
                .env_clear()
                .env("HOME", &fixture)
                .env("PATH", "")
                .env("COLUMNS", columns)
                .output()
                .unwrap();
            assert_eq!(reference.status.code(), Some(code), "{columns:?} {args:?}");
            assert_eq!(native.status.code(), Some(code), "{columns:?} {args:?}");
            assert_eq!(native.stdout, reference.stdout, "{columns:?} {args:?}");
            assert_eq!(native.stderr, reference.stderr, "{columns:?} {args:?}");
        }
    }
}

struct Cleanup<'a>(&'a Path);

impl Drop for Cleanup<'_> {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(self.0);
    }
}
