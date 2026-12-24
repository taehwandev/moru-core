//! owner: ManifestIo; allowed imports: std, sha2, PythonJson values, validation;
//! forbidden imports: Python/runtime launchers; callers/tests: ReactManifest; verification: fixture parity.
use super::validation::ManifestValidation as V;
use crate::python_json::Value;
use sha2::{Digest, Sha256};
use std::{collections::BTreeMap, fs, io::Read, path::Path};

const HASH_BUFFER_SIZE: usize = 64 * 1024;

pub struct ManifestIo;
impl ManifestIo {
    pub fn sources(root: &Path) -> Option<BTreeMap<String, String>> {
        let mut found = BTreeMap::new();
        if !root.is_dir() {
            return Some(found);
        }
        let mut buffer = vec![0; HASH_BUFFER_SIZE];
        Self::walk(root, root, &mut found, &mut buffer)?;
        Some(found)
    }
    fn walk(
        root: &Path,
        dir: &Path,
        found: &mut BTreeMap<String, String>,
        buffer: &mut [u8],
    ) -> Option<()> {
        let entries = match fs::read_dir(dir) {
            Ok(v) => v,
            Err(e)
                if matches!(
                    e.kind(),
                    std::io::ErrorKind::PermissionDenied | std::io::ErrorKind::NotFound
                ) =>
            {
                return Some(())
            }
            Err(_) => return None,
        };
        for item in entries {
            let item = item.ok()?;
            let path = item.path();
            let kind = item.file_type().ok()?;
            if item.file_name() == "SKILL.md" {
                let name = path
                    .strip_prefix(root)
                    .ok()?
                    .to_str()?
                    .replace(std::path::MAIN_SEPARATOR, "/");
                let source = fs::File::open(&path).ok()?;
                found.insert(name, Self::source_hash(source, buffer)?);
            }
            if kind.is_dir() {
                Self::walk(root, &path, found, buffer)?;
            }
        }
        Some(())
    }

    fn source_hash(mut source: impl Read, buffer: &mut [u8]) -> Option<String> {
        let mut hash = Sha256::new();
        loop {
            match source.read(buffer) {
                Ok(0) => return Some(format!("{:x}", hash.finalize())),
                Ok(size) => hash.update(&buffer[..size]),
                Err(error) if error.kind() == std::io::ErrorKind::Interrupted => continue,
                Err(_) => return None,
            }
        }
    }

    pub fn source_failures(payload: &Value, root: &Path) -> Option<Vec<String>> {
        let entries = match payload.get("skills")? {
            Value::Array(entries) => entries.as_slice(),
            // Python iterates string characters and object keys, neither of
            // which can satisfy the reference's dictionary-entry filter.
            Value::String(_) | Value::Object(_) => &[],
            _ => return None,
        };
        let mut expected = BTreeMap::new();
        for e in entries.iter().filter_map(Value::as_object) {
            expected.insert(V::string(e.get("path")?)?, V::string(e.get("sha256")?)?);
        }
        let actual = Self::sources(root)?;
        let mut failures = Vec::new();
        failures.extend(
            expected
                .keys()
                .filter(|k| !actual.contains_key(*k))
                .map(|k| format!("missing source skill: {k}")),
        );
        failures.extend(
            actual
                .keys()
                .filter(|k| !expected.contains_key(*k))
                .map(|k| format!("unexpected source skill: {k}")),
        );
        failures.extend(
            expected
                .iter()
                .filter(|(k, v)| actual.get(*k).is_some_and(|a| a != *v))
                .map(|(k, _)| format!("source skill hash changed: {k}")),
        );
        Some(failures)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    macro_rules! json { ($($t:tt)*) => { Value::from(serde_json::json!($($t)*)) }; }
    #[test]
    fn missing_root_has_no_sources() {
        assert!(
            ManifestIo::sources(Path::new("/moru-nonexistent-fixture-root-72"))
                .unwrap()
                .is_empty()
        );
    }
    #[test]
    fn invalid_iterable_skill_collections_have_no_expected_paths() {
        let root = Path::new("/moru-nonexistent-fixture-root-72");
        for skills in [
            serde_json::json!("invalid"),
            serde_json::json!({"ignored": {}}),
        ] {
            let payload = json!({"schema_version": 1, "skills": skills});
            assert_eq!(ManifestIo::source_failures(&payload, root), Some(vec![]));
        }
        assert_eq!(
            ManifestIo::source_failures(&json!({"skills": null}), root),
            None
        );
    }
    #[test]
    fn hashes_raw_bytes_across_buffer_boundaries_without_carrying_prior_data() {
        let mut buffer = vec![0; HASH_BUFFER_SIZE];
        let bytes: Vec<_> = (0..=255u8).cycle().take(HASH_BUFFER_SIZE * 2 + 1).collect();
        for size in [
            bytes.len(),
            HASH_BUFFER_SIZE - 1,
            HASH_BUFFER_SIZE,
            HASH_BUFFER_SIZE + 1,
            0,
        ] {
            let raw = &bytes[..size];
            assert_eq!(
                ManifestIo::source_hash(raw, &mut buffer),
                Some(format!("{:x}", Sha256::digest(raw)))
            );
        }
    }

    #[test]
    fn interrupted_and_short_reads_retry_but_errors_never_publish_partial_hashes() {
        use std::io::{ErrorKind, Result};
        struct Source(usize, bool);
        impl Read for Source {
            fn read(&mut self, buf: &mut [u8]) -> Result<usize> {
                self.0 += 1;
                match self.0 {
                    1 => Err(ErrorKind::Interrupted.into()),
                    2 => {
                        buf[..3].copy_from_slice(b"abc");
                        Ok(3)
                    }
                    3 if self.1 => Err(ErrorKind::PermissionDenied.into()),
                    _ => Ok(0),
                }
            }
        }
        let mut buffer = [0; 16];
        assert_eq!(
            ManifestIo::source_hash(Source(0, false), &mut buffer),
            Some(format!("{:x}", Sha256::digest(b"abc")))
        );
        assert!(ManifestIo::source_hash(Source(0, true), &mut buffer).is_none());
    }

    #[test]
    fn source_hashes_and_ordered_differences() {
        let root = std::env::temp_dir().join(format!(
            "moru-react-sources-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir_all(root.join("changed")).unwrap();
        fs::create_dir_all(root.join("extra")).unwrap();
        fs::write(root.join("changed/SKILL.md"), b"abc").unwrap();
        fs::write(root.join("extra/SKILL.md"), b"extra").unwrap();
        let actual = ManifestIo::sources(&root).unwrap();
        assert_eq!(
            actual["changed/SKILL.md"],
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        let payload = json!({"skills":[{"path":"missing/SKILL.md","sha256":"bad"},{"path":"changed/SKILL.md","sha256":"bad"}]});
        assert_eq!(
            ManifestIo::source_failures(&payload, &root).unwrap(),
            vec![
                "missing source skill: missing/SKILL.md",
                "unexpected source skill: extra/SKILL.md",
                "source skill hash changed: changed/SKILL.md"
            ]
        );
        #[cfg(unix)]
        {
            use std::os::unix::fs::symlink;
            fs::create_dir(root.join("nested")).unwrap();
            symlink("../changed/SKILL.md", root.join("nested/SKILL.md")).unwrap();
            symlink("changed", root.join("linked")).unwrap();
            let paths = ManifestIo::sources(&root).unwrap();
            assert_eq!(paths["nested/SKILL.md"], paths["changed/SKILL.md"]);
            assert!(!paths.contains_key("linked/SKILL.md"));
            fs::remove_file(root.join("changed/SKILL.md")).unwrap();
            assert!(ManifestIo::sources(&root).is_none());
        }
        fs::remove_dir_all(root).unwrap();
    }
}
