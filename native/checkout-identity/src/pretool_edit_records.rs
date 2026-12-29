//! owner: edit activity, project index and new-file budget;
//! allowed imports: local state, atomic_sibling, PythonText, std, libc;
//! forbidden imports: checkpoint writers, processes; callers/tests: pretool_edit, test_native_pretool_edits;
//! verification: state byte parity, repeated writes, denial and redirect controls.
use super::{absent, Renderer, State};
use crate::{atomic_sibling::AtomicSibling as Fs, python_text::PythonText};
use std::{
    ffi::CString,
    fs::{self, File},
    io::Write,
    os::unix::fs::MetadataExt,
    path::Path,
};

// Anchor each write at an existing ancestor. Preparing a missing file or
// directory never creates it. Opening an existing marker does not truncate it.
pub(super) struct Record {
    anchor: File,
    missing: Vec<CString>,
    line: Option<String>,
}
impl Record {
    pub(super) fn activity(
        root: &Path,
        global: &Path,
        session: &str,
        target: &Path,
        count: bool,
    ) -> Option<Vec<Record>> {
        let mut writes = Vec::new();
        writes.extend(Self::budget(root, session, target, count)?);
        writes.push(Self::edited(root, session)?);
        writes.extend(Self::index(root, global, session)?);
        Some(writes)
    }

    pub(super) fn budget(
        root: &Path,
        session: &str,
        target: &Path,
        count: bool,
    ) -> Option<Option<Self>> {
        let dir = root.join(".moru/claude-pretool-gate");
        if count
            && !matches!(target.extension()?.to_str()?, "md" | "txt" | "shader")
            && !target.iter().any(|part| part == ".moru")
        {
            absent(&dir.join(format!("{session}.sprawl-ack")))?;
            let budget = dir.join(format!("{session}.newfiles"));
            let text = Self::existing(&budget)?;
            let lines = PythonText::splitlines(&text);
            let used = lines.iter().filter(|s| !Renderer::strip(s).is_empty());
            if used.count() >= 20 {
                return None;
            }
            if !lines.contains(&target.to_str()?) {
                return Some(Some(Record::prepare(&budget, Some(target.to_str()?))?));
            }
        }
        Some(None)
    }

    pub(super) fn edited(root: &Path, session: &str) -> Option<Self> {
        let edited = root
            .join(".moru/claude-pretool-gate")
            .join(format!("{session}.edited"));
        if !Self::existing(&edited)?.is_empty() {
            return None;
        }
        Record::prepare(&edited, None)
    }

    pub(super) fn index(root: &Path, global: &Path, session: &str) -> Option<Option<Self>> {
        let project = root.to_str()?;
        if PythonText::splitlines(project) != [project] {
            return None;
        }
        let index = global.join("claude-session-projects").join(session);
        if !PythonText::splitlines(&Self::existing(&index)?).contains(&project) {
            return Some(Some(Record::prepare(&index, Some(project))?));
        }
        Some(None)
    }

    pub(super) fn existing(path: &Path) -> Option<String> {
        State::safe_path(Path::new("/"), path)?;
        if absent(path).is_some() {
            return Some(String::new());
        }
        let meta = fs::symlink_metadata(path).ok()?;
        if !meta.is_file() || meta.nlink() != 1 || meta.permissions().readonly() {
            return None;
        }
        State::read(path, 1048576)
    }

    fn prepare(path: &Path, line: Option<&str>) -> Option<Self> {
        let mut missing = Vec::new();
        let mut parent = path;
        while absent(parent).is_some() {
            let name = CString::new(parent.file_name()?.to_str()?).ok()?;
            if name.as_bytes().len() > 255 {
                return None;
            }
            missing.push(name);
            parent = parent.parent()?;
        }
        let anchor = if missing.is_empty() {
            let dir = Fs::open_directory(path.parent()?)?;
            let name = CString::new(path.file_name()?.to_str()?).ok()?;
            let file = Fs::open_relative(&dir, &name, libc::O_WRONLY | libc::O_APPEND)?;
            let meta = file.metadata().ok()?;
            if !meta.is_file() || meta.nlink() != 1 {
                return None;
            }
            file
        } else {
            Self::writable_directory(parent)?
        };
        Some(Self {
            anchor,
            missing,
            line: line.map(|s| format!("{s}\n")),
        })
    }

    // Python uses append and write_text("") directly. It ignores OSError for
    // each of these records independently. Never re-enter the gate here.
    pub(super) fn apply(self) {
        let _ = self.try_apply();
    }

    pub(super) fn try_apply(mut self) -> Option<()> {
        if let Some((name, dirs)) = self.missing.split_first() {
            for dir in dirs.iter().rev() {
                self.anchor = Fs::ensure_directory(&self.anchor, dir)?;
            }
            let flags = libc::O_WRONLY | libc::O_APPEND | libc::O_CREAT | libc::O_EXCL;
            self.anchor = Fs::open_relative(&self.anchor, name, flags)?;
        }
        if let Some(line) = self.line {
            self.anchor.write_all(line.as_bytes()).ok()?;
        } else {
            self.anchor.set_len(0).ok()?;
        }
        Some(())
    }

    pub(super) fn writable_directory(path: &Path) -> Option<File> {
        use std::os::fd::AsRawFd;
        let dir = Fs::open_directory(path)?;
        let mode = libc::W_OK | libc::X_OK;
        (unsafe { libc::faccessat(dir.as_raw_fd(), c".".as_ptr(), mode, 0) } == 0).then_some(dir)
    }
}
