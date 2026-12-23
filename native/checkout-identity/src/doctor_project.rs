//! owner: read-only doctor inspection of project manifests and routing markers.
//! allowed imports: bounded local reads, JSON and standard-library paths.
//! forbidden imports: state mutation, launcher installation and permission grants.
//! callers/tests: completion probe, Python doctor report and native parity fixtures.
//! verification: stack order, glob semantics and managed instructions.
use super::doctor_node_manifests::DoctorNodeManifests;
use crate::atomic_sibling::AtomicSibling;
use serde_json::{json, Value};
use std::{
    ffi::CString,
    fs,
    io::{ErrorKind, Read},
    os::unix::{ffi::OsStrExt, fs::MetadataExt},
    path::Path,
};

pub(super) struct DoctorProject {
    pub(super) entries: Vec<fs::DirEntry>,
    pub(super) swift: bool,
    pub(super) gradle: bool,
    pub(super) rust: bool,
    pub(super) go: bool,
    pub(super) python_packaged: bool,
    pub(super) python_scripts: bool,
}

struct RootMarkers {
    entries: Vec<fs::DirEntry>,
    swift: bool,
    gradle: bool,
    rust: bool,
    go: bool,
    python_packaged: bool,
    python_source: bool,
}

const MAX_ENTRIES: usize = 8192;
const MAX_INSTRUCTIONS: u64 = 1024 * 1024;
const MANAGED_BEGIN: &str = "<!-- BEGIN MANAGED MORU CORE ROUTING -->";
const MANAGED_END: &str = "<!-- END MANAGED MORU CORE ROUTING -->";

impl DoctorProject {
    pub(super) fn inspect(payload: &Value) -> Option<Value> {
        Self::inspect_path(Self::project(payload)?)
    }

    pub(super) fn inspect_path(project: &Path) -> Option<Value> {
        Self::files(project, &Self::root_markers(project, false)?)
    }

    pub(super) fn observations(project: &Path) -> (Option<Value>, Option<Self>) {
        let Some(root) = Self::root_markers(project, true) else {
            return (None, None);
        };
        (
            Self::files(project, &root),
            Self::permissions(project, root),
        )
    }

    fn files(project: &Path, root: &RootMarkers) -> Option<Value> {
        let stacks = Self::stacks(project, root)?;
        let (agents, managed) = Self::instructions(project)?;
        Some(json!({
            "stacks": stacks,
            "instructions": {"agents_md_present": agents, "managed_routing_block": managed},
        }))
    }

    pub(super) fn permission_markers(payload: &Value) -> Option<Value> {
        let Some(projects) = payload.get("projects") else {
            return Some(Self::read_permission_markers(Self::project(payload)?)?.marker_row());
        };
        let projects = projects.as_array()?;
        let scripts = payload.get("node_scripts") == Some(&Value::Bool(true));
        if payload.as_object()?.len() != 1 + usize::from(scripts)
            || !(2..=32).contains(&projects.len())
        {
            return None;
        }
        let mut rows = Vec::with_capacity(projects.len());
        for path in projects {
            let request = json!({"project": path.as_str()?});
            let project = Self::project(&request)?;
            let markers = Self::read_permission_markers(project)?;
            let mut row = json!({"project": path, "markers": markers.marker_row()});
            if scripts {
                row["scripts"] = DoctorNodeManifests::preview_scripts(project, markers.entries)
                    .unwrap_or(Value::Null);
            }
            rows.push(row);
        }
        let mut reply = json!({});
        reply["rows"] = Value::Array(rows);
        Some(reply)
    }

    fn marker_row(&self) -> Value {
        json!({
            "swift": self.swift,
            "gradle": self.gradle,
            "rust": self.rust,
            "go": self.go,
            "python_packaged": self.python_packaged,
            "python_scripts": self.python_scripts,
        })
    }

    pub(super) fn read_permission_markers(project: &Path) -> Option<Self> {
        Self::permissions(project, Self::root_markers(project, true)?)
    }

    fn permissions(project: &Path, markers: RootMarkers) -> Option<Self> {
        let (gradle, python) = Self::nested_markers(project, &markers)?;
        Some(Self {
            entries: markers.entries,
            swift: markers.swift,
            gradle,
            rust: markers.rust,
            go: markers.go,
            python_packaged: markers.python_packaged,
            python_scripts: !markers.python_packaged && python,
        })
    }

    pub(super) fn project(payload: &Value) -> Option<&Path> {
        let project = Path::new(payload.get("project")?.as_str()?);
        (project.is_absolute() && project.canonicalize().ok()? == project).then_some(project)
    }

    fn stacks(project: &Path, markers: &RootMarkers) -> Option<Vec<&'static str>> {
        let scripts = match fs::metadata(project.join("scripts")) {
            Ok(metadata) => metadata.is_dir(),
            Err(error) if error.kind() == ErrorKind::NotFound => false,
            Err(_) => return None,
        };
        let candidates = [
            ("swift", markers.swift),
            ("node", project.join("package.json").try_exists().ok()?),
            ("gradle", markers.gradle),
            ("rust", markers.rust),
            ("go", markers.go),
            (
                "python",
                markers.python_packaged || markers.python_source || scripts,
            ),
        ];
        Some(
            candidates
                .into_iter()
                .filter_map(|(name, found)| found.then_some(name))
                .collect(),
        )
    }

    fn root_markers(project: &Path, for_permissions: bool) -> Option<RootMarkers> {
        let mut swift_name = false;
        let mut python_name = false;
        let exists = |name| project.join(name).try_exists().ok();
        let gradle = exists("build.gradle.kts")?
            || exists("build.gradle")?
            || exists("settings.gradle.kts")?;
        let python_packaged =
            exists("pyproject.toml")? || exists("setup.py")? || exists("requirements.txt")?;
        let mut entries = Vec::new();
        for (index, entry) in fs::read_dir(project).ok()?.enumerate() {
            if index == MAX_ENTRIES {
                return None;
            }
            let entry = entry.ok()?;
            let name = entry.file_name();
            let raw = name.as_bytes();
            swift_name |= raw.ends_with(b".xcodeproj") || raw.ends_with(b".xcworkspace");
            python_name |= raw.ends_with(b".py");
            // The Node count needs every immediate child, including those
            // visited after Python and Gradle markers are both known.
            if for_permissions {
                entries.push(entry);
            }
        }
        Some(RootMarkers {
            entries,
            swift: exists("Package.swift")? || swift_name,
            gradle,
            rust: exists("Cargo.toml")?,
            go: exists("go.mod")?,
            python_packaged,
            python_source: python_name,
        })
    }

    fn nested_markers(project: &Path, markers: &RootMarkers) -> Option<(bool, bool)> {
        let mut gradle = markers.gradle;
        let mut python = markers.python_packaged || markers.python_source;
        if gradle && python {
            return Some((true, true));
        }
        if !fs::symlink_metadata(project).ok()?.is_dir() {
            return None;
        }
        // Reuse the bounded listing. Resolve entry types here so unsupported
        // children can decline the permission count without losing stack facts.
        let mut pending = Vec::new();
        let mut seen = markers.entries.len();
        for entry in &markers.entries {
            let name = entry.file_name();
            gradle |= name == "build.gradle.kts";
            if gradle && python {
                return Some((true, true));
            }
            let check_python = !python && !name.as_bytes().starts_with(b".");
            if !gradle || check_python {
                let kind = entry.file_type().ok()?;
                if check_python && kind.is_symlink() && entry.path().is_dir() {
                    return None;
                }
                if kind.is_dir() {
                    pending.push((entry.path(), 1));
                }
            }
        }
        while let Some((directory, depth)) = pending.pop() {
            if gradle && python {
                break;
            }
            // Gradle is recursive. Python looks only one visible directory down.
            let check_python = depth == 1 && !directory.file_name()?.as_bytes().starts_with(b".");
            if gradle && !check_python {
                continue;
            }
            if depth > 64 || !fs::symlink_metadata(&directory).ok()?.is_dir() {
                return None;
            }
            for entry in fs::read_dir(directory).ok()? {
                seen += 1;
                if seen > MAX_ENTRIES {
                    return None;
                }
                let entry = entry.ok()?;
                let name = entry.file_name();
                gradle |= name == "build.gradle.kts";
                python |= check_python && name.as_bytes().ends_with(b".py");
                if gradle && python {
                    return Some((true, true));
                }
                if !gradle && entry.file_type().ok()?.is_dir() {
                    pending.push((entry.path(), depth + 1));
                }
            }
        }
        Some((gradle, python))
    }

    fn instructions(project: &Path) -> Option<(bool, bool)> {
        let source = project.join("AGENTS.md");
        let named = match fs::metadata(&source) {
            Ok(metadata) => metadata,
            Err(error) if error.kind() == ErrorKind::NotFound => return Some((false, false)),
            Err(_) => return None,
        };
        if !named.is_file() {
            return Some((false, false));
        }
        // Python follows linked instructions. Resolve the link before the
        // no-follow open and verify the descriptor against the observed target.
        let target = source.canonicalize().ok()?;
        let name = CString::new(target.file_name()?.as_bytes()).ok()?;
        let dir = AtomicSibling::open_directory(target.parent()?)?;
        let file = AtomicSibling::open_relative(&dir, &name, libc::O_RDONLY)?;
        let opened = file.metadata().ok()?;
        if (named.dev(), named.ino()) != (opened.dev(), opened.ino())
            || opened.len() > MAX_INSTRUCTIONS
        {
            return None;
        }
        let mut text = String::new();
        let size = file
            .take(MAX_INSTRUCTIONS + 1)
            .read_to_string(&mut text)
            .ok()?;
        if size as u64 > MAX_INSTRUCTIONS {
            return None;
        }
        Some((
            true,
            text.contains(MANAGED_BEGIN) && text.contains(MANAGED_END),
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preview_node_groups_preserve_order_and_decline_per_project() {
        let base = std::env::temp_dir().canonicalize().unwrap();
        let root = base.join(format!("moru-node-batch-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let first = root.join("one");
        let second = root.join("two");
        fs::create_dir_all(first.join("child")).unwrap();
        fs::create_dir(&second).unwrap();
        fs::write(
            first.join("package.json"),
            r#"{"scripts":{"lint":"private","test":""}}"#,
        )
        .unwrap();
        fs::write(
            first.join("child/package.json"),
            r#"{"scripts":{"lint":"","한글":""}}"#,
        )
        .unwrap();
        let request = json!({"projects":[first, second], "node_scripts":true});
        let reply = DoctorProject::permission_markers(&request).unwrap();
        let standalone = DoctorNodeManifests::inspect(&json!({"project":first})).unwrap();
        assert_eq!(reply["rows"][0]["scripts"], standalone["scripts"]);
        assert_eq!(
            reply["rows"][0]["scripts"],
            json!([["lint", "test"], ["lint", "한글"]])
        );
        assert_eq!(reply["rows"][1]["scripts"], json!([]));
        fs::write(second.join("package.json"), "{}").unwrap();
        fs::write(first.join("package.json"), r#"{"scripts":["legacy"]}"#).unwrap();
        let reply = DoctorProject::permission_markers(&request).unwrap();
        assert!(reply["rows"][0]["scripts"].is_null());
        assert_eq!(reply["rows"][1]["scripts"], json!([[]]));
        fs::write(first.join("package.json"), vec![b' '; 256 * 1024 + 1]).unwrap();
        let reply = DoctorProject::permission_markers(&request).unwrap();
        assert!(reply["rows"][0]["scripts"].is_null());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn preview_preserves_order_and_declines_unresolved_projects() {
        let base = std::env::temp_dir().canonicalize().unwrap();
        let root = base.join(format!("moru-doctor-batch-{}", std::process::id()));
        let child = root.join("child");
        fs::create_dir_all(child.join("src")).unwrap();
        fs::write(root.join("Cargo.toml"), "").unwrap();
        fs::write(child.join("src/build.gradle.kts"), "").unwrap();
        fs::write(child.join("src/main.py"), "").unwrap();
        let request = json!({"projects": [child, root]});
        let reply = DoctorProject::permission_markers(&request).unwrap();
        for index in 0..2 {
            let path = &request["projects"][index];
            let single = DoctorProject::permission_markers(&json!({"project": path})).unwrap();
            assert_eq!(reply["rows"][index]["project"], *path);
            assert_eq!(reply["rows"][index]["markers"], single);
        }
        assert_eq!(reply["rows"][0]["markers"]["python_scripts"], true);
        assert_eq!(reply["rows"][1]["markers"]["rust"], true);
        assert_eq!(reply["rows"][1]["markers"]["gradle"], true);
        let link = root.join("link");
        std::os::unix::fs::symlink(&child, &link).unwrap();
        assert!(DoctorProject::permission_markers(&json!({"projects": [child, link]})).is_none());
        assert!(DoctorProject::permission_markers(&json!({"projects": [child]})).is_none());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn linked_source_directory_declines_only_unresolved_permission_scans() {
        let root = std::env::temp_dir().join(format!("moru-doctor-links-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        fs::write(root.join("build.gradle"), "").unwrap();
        std::os::unix::fs::symlink(&root, root.join("link")).unwrap();
        let (files, permissions) = DoctorProject::observations(&root);
        assert_eq!(files.unwrap()["stacks"], json!(["gradle"]));
        assert!(permissions.is_none());
        fs::write(root.join("setup.py"), "").unwrap();
        let files_only = DoctorProject::root_markers(&root, false).unwrap();
        assert!(files_only.entries.is_empty());
        let markers = DoctorProject::root_markers(&root, true).unwrap();
        let permissions = DoctorProject::permissions(&root, markers).unwrap();
        assert!(permissions.python_packaged && !permissions.python_scripts);
        // Nested markers are settled, but Node still needs the complete root listing.
        let mut names: Vec<_> = permissions
            .entries
            .iter()
            .map(|entry| entry.file_name())
            .collect();
        names.sort();
        assert_eq!(
            names,
            ["build.gradle", "link", "setup.py"].map(std::ffi::OsString::from)
        );
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn shared_root_keeps_nested_permission_markers_out_of_root_stacks() {
        let root = std::env::temp_dir().join(format!("moru-doctor-root-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let child = root.join("child");
        fs::create_dir(&child).unwrap();
        fs::write(root.join("Cargo.toml"), "").unwrap();
        fs::write(child.join("build.gradle.kts"), "").unwrap();
        let (files, permissions) = DoctorProject::observations(&root);
        assert_eq!(files, DoctorProject::inspect_path(&root));
        assert_eq!(files.unwrap()["stacks"], json!(["rust"]));
        let markers = permissions.unwrap();
        assert!(markers
            .entries
            .iter()
            .any(|entry| entry.file_name() == "child"));
        assert!(markers.rust && markers.gradle);
        let hidden = root.join(".hidden");
        fs::create_dir(&hidden).unwrap();
        fs::write(hidden.join("ignored.py"), "").unwrap();
        fs::create_dir(child.join("deep")).unwrap();
        fs::write(child.join("deep/ignored.py"), "").unwrap();
        assert!(
            !DoctorProject::read_permission_markers(&root)
                .unwrap()
                .python_scripts
        );
        fs::write(child.join("visible.py"), "").unwrap();
        assert!(
            DoctorProject::read_permission_markers(&root)
                .unwrap()
                .python_scripts
        );
        fs::write(
            root.join("AGENTS.md"),
            vec![b'x'; MAX_INSTRUCTIONS as usize + 1],
        )
        .unwrap();
        let (files, permissions) = DoctorProject::observations(&root);
        assert!(files.is_none());
        assert!(permissions.unwrap().gradle);
        fs::remove_dir_all(root).unwrap();
    }
}
