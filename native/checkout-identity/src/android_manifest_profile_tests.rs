// Owner: Android offline evaluator parity; allowed imports: parent test fixture and std;
// forbidden imports: launcher writes and network; callers/tests: AndroidManifest;
// verification: cargo test android_manifest.
use super::*;
use std::os::unix::fs::symlink;

#[test]
fn local_profiles_match_the_python_reference() {
    let script = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../scripts/check_android_external_skill_manifest.py");
    let reference = r#"
import runpy
import sys
from pathlib import Path

script, manifest, snapshot = map(Path, sys.argv[1:])
sys.path.insert(0, str(script.parent))
main = runpy.run_path(str(script))["main"]
main.__globals__.update(MANIFEST=manifest, SOURCES={"local": snapshot})
raise SystemExit(main())
"#;
    for (name, manifest, snapshot, linked, expected) in [
        ("missing_manifest", None, false, false, 1),
        ("missing_snapshot", Some(""), false, false, 1),
        ("covered", Some("`README.md`"), true, false, 0),
        ("unlisted", Some(""), true, false, 1),
        ("stale", Some("`README.md` `notes.md`"), true, false, 1),
        ("linked_file", Some("`README.md` `SKILL.md`"), true, true, 0),
    ] {
        let fixture = Fixture::new();
        if let Some(text) = manifest {
            fixture.write(MANIFEST, text);
        }
        let source = fixture.0.join("snapshot");
        if snapshot {
            fixture.write("snapshot/README.md", "");
            fixture.write("snapshot/notes.md", "");
        }
        if linked {
            fixture.write("outside/SKILL.md", "");
            fixture.write("outside/INDEX.md", "");
            symlink("../outside/SKILL.md", source.join("SKILL.md")).unwrap();
            symlink("../outside", source.join("docs")).unwrap();
        }
        let old = Command::new("python3")
            .args(["-B", "-c", reference])
            .arg(&script)
            .arg(fixture.0.join(MANIFEST))
            .arg(&source)
            .env_remove("GIT_DIR")
            .output()
            .unwrap();
        let (code, out, err) =
            AndroidManifest::evaluate_with_sources(&fixture.0, &[("local", &source)]).unwrap();
        assert_eq!(old.status.code(), Some(expected), "{name}: {:?}", old.stderr);
        assert_eq!(code, expected, "{name}");
        assert_eq!(out.as_bytes(), old.stdout, "{name}");
        assert_eq!(err.as_bytes(), old.stderr, "{name}");
    }
}
