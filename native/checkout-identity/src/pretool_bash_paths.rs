//! Owner: literal reader and sibling paths in pretool read operands and Git -C.
//! Allowed imports: std paths and FileQuery. Forbidden imports: shell, state, writes.
//! Callers/tests: pretool_files, pretool_query, test_native_pretool_bash.
//! Verification: both aliases, Python parity and one untouched replay on doubt.
use super::FileQuery;
use std::path::{Path, PathBuf};

pub(crate) struct SiblingPath<'a> {
    word: &'a str,
    depth: usize,
    tail: &'a str,
}

impl<'a> SiblingPath<'a> {
    // Only a leading run of parents followed by literal names. Keep the broader
    // path grammar unchanged for patterns, option values and Git pathspecs.
    pub(crate) fn parse(word: &'a str) -> Option<Self> {
        let tail = word.trim_start_matches("../");
        let depth = (word.len() - tail.len()) / 3;
        if !(1..=8).contains(&depth)
            || !FileQuery::literal_path(tail)
            || tail.split('/').any(|part| matches!(part, "" | "." | ".."))
        {
            return None;
        }
        Some(Self { word, depth, tail })
    }

    pub(super) fn input(&self, program: &str) -> bool {
        match program {
            "ls" => true,
            "rg" | "grep" | "cat" | "sed" | "nl" | "head" | "tail" | "wc" | "jq" => {
                self.tail.contains('/')
            }
            _ => false,
        }
    }

    pub(super) fn absent(&self, cwd: &Path) -> bool {
        if cwd.canonicalize().as_deref().ok() != Some(cwd) {
            return false;
        }
        let Some(mut target) = cwd.ancestors().nth(self.depth).map(Path::to_owned) else {
            return false;
        };
        for name in self.tail.split('/') {
            target.push(name);
            match target.symlink_metadata() {
                Ok(meta) if meta.is_dir() && !meta.is_symlink() => {}
                Err(e) => return e.kind() == std::io::ErrorKind::NotFound,
                _ => return false,
            }
        }
        false
    }

    pub(crate) fn existing(&self, cwd: &Path) -> Option<PathBuf> {
        // Shell logical and physical parents must agree. Require every component
        // to exist without following links. No missing-subtree or glob shortcut.
        if cwd.canonicalize().ok()? != cwd {
            return None;
        }
        let mut target = cwd.ancestors().nth(self.depth)?.to_path_buf();
        for name in self.tail.split('/') {
            target.push(name);
            if target.symlink_metadata().ok()?.is_symlink() {
                return None;
            }
        }
        (cwd.join(self.word).canonicalize().ok()? == target).then_some(target)
    }
}

impl FileQuery {
    // Python resolves a missing target to its nearest present ancestor.
    // Walk from a physical base, distinguishing ENOENT from indeterminate
    // metadata, and never open a device or follow a user-controlled link.
    pub(crate) fn input(cwd: &Path, word: &str, directory: bool) -> Option<()> {
        let mut base = cwd.to_owned();
        let mut tail = word;
        if word.starts_with("../") {
            SiblingPath::parse(word)?;
            if cwd.canonicalize().ok()? != cwd {
                return None;
            }
            while let Some(t) = tail.strip_prefix("../") {
                base = base.parent()?.to_owned();
                tail = t;
            }
        }
        if !(Self::literal_path(tail) || super::plus_path(tail))
            || base.join(tail).as_os_str().len() >= 1024
        {
            return None;
        }
        let path = base.join(tail);
        // Darwin exposes these system directories through fixed root links.
        #[cfg(target_os = "macos")]
        let path = if path.starts_with("/tmp") || path.starts_with("/var") {
            let alias = path
                .ancestors()
                .find(|p| *p == Path::new("/tmp") || *p == Path::new("/var"))?;
            let real = Path::new("/private").join(alias.file_name()?);
            if alias.canonicalize().ok()? != real {
                return None;
            }
            real.join(path.strip_prefix(alias).ok()?)
        } else {
            path
        };
        let mut prefix = PathBuf::new();
        let mut observed = Vec::new();
        let mut absent = false;
        for component in path.components() {
            prefix.push(component);
            let part = component.as_os_str().to_str()?;
            if part.len() > 255 {
                return None;
            }
            if prefix == path {
                let name = part.to_ascii_lowercase();
                // Registry reads do not enter Python's mutation policy.
                if (name.starts_with(".env") && name != ".env.example")
                    || matches!(
                        name.as_str(),
                        "state.json" | "credentials.json" | "id_rsa" | "id_ed25519"
                    )
                {
                    return None;
                }
            }
            if absent {
                continue;
            }
            match prefix.symlink_metadata() {
                Ok(meta) if meta.is_dir() => observed.push((prefix.clone(), meta)),
                Ok(meta)
                    if meta.is_file()
                        && prefix == path
                        && !directory
                        && !word.ends_with('/')
                        && !word.ends_with("/.") =>
                {
                    observed.push((prefix.clone(), meta))
                }
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => absent = true,
                _ => return None,
            }
        }
        if absent
            && (word.trim_end_matches('/').ends_with("/.")
                || (!word.is_ascii() && !word.contains('/')))
        {
            return None;
        }
        // A changed prefix invalidates the whole observation. No file contents
        // are opened, and no metadata is cached between callbacks.
        unchanged(&observed)?;
        if absent
            && !path
                .symlink_metadata()
                .is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound)
        {
            return None;
        }
        Some(())
    }
}

fn unchanged(observed: &[(PathBuf, std::fs::Metadata)]) -> Option<()> {
    use std::os::unix::fs::MetadataExt;
    for (path, before) in observed.iter().rev() {
        let after = path.symlink_metadata().ok()?;
        if before.dev() != after.dev() || before.ino() != after.ino() || after.is_symlink() {
            return None;
        }
    }
    Some(())
}

#[test]
fn replaced_input_invalidates_observation() {
    use std::{env, fs, os::unix::fs::symlink};
    let root = env::temp_dir().join(format!("pretool-swap-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let input = root.join("notes");
    fs::write(&input, "test").unwrap();
    let observed = [(input.clone(), input.symlink_metadata().unwrap())];
    assert!(unchanged(&observed).is_some());
    symlink(".env", root.join("replacement")).unwrap();
    fs::rename(root.join("replacement"), &input).unwrap();
    assert!(unchanged(&observed).is_none());
    fs::remove_file(input).unwrap();
    fs::remove_dir(root).unwrap();
}
