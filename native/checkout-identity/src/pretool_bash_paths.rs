//! Owner: existing sibling paths in pretool read operands and Git -C.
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
