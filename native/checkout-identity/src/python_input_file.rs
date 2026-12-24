//! owner: PythonInputFile; allowed imports: bounded regular-file IO, libc, PythonText;
//! forbidden imports: stream/device reads, writes, Python execution;
//! callers/tests: Figma and offline evaluator; verification: original-path errno and safe deferral.
use crate::python_text::PythonText;
#[path = "python_input_file_outcome.rs"]
mod outcome;
pub(crate) use outcome::FileRead;
use std::{
    collections::VecDeque,
    ffi::{CStr, OsStr},
    fs,
    io::Read,
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Component, Path, PathBuf},
};
pub(crate) struct PythonInputFile;
impl PythonInputFile {
    pub(crate) fn read(path: &OsStr, limit: u64, report_oversize: bool) -> Option<FileRead> {
        let file = match Self::open_regular(path, limit, report_oversize)? {
            Ok(file) => file,
            Err(outcome) => return Some(outcome),
        };
        let mut bytes = Vec::new();
        file.take(limit + 1).read_to_end(&mut bytes).ok()?;
        if bytes.len() as u64 > limit {
            return report_oversize.then_some(FileRead::TooLarge);
        }
        Some(FileRead::Bytes(bytes))
    }

    /// The extra byte lets the caller detect growth past the limit after opening.
    pub(crate) fn bounded_reader(path: &OsStr, limit: u64) -> Option<impl Read> {
        let file = Self::open_regular(path, limit, false)?.ok()?;
        Some(file.take(limit.checked_add(1)?))
    }

    fn open_regular(
        path: &OsStr,
        limit: u64,
        report_oversize: bool,
    ) -> Option<Result<fs::File, FileRead>> {
        let original = Path::new(path);
        let lexical = if original.is_absolute() {
            original.to_owned()
        } else {
            std::env::current_dir().ok()?.join(original)
        };
        if Self::through_descriptor(&lexical) {
            return None;
        }
        // Check the original spelling first: file/ must retain ENOTDIR, not resolve to file.
        let before = match fs::metadata(original) {
            Ok(meta) => meta,
            Err(error) => return Self::lookup_error(path, error).map(Err),
        };
        if (!before.is_file() && !before.is_dir()) || (!report_oversize && before.len() > limit) {
            return None;
        }
        let canonical = fs::canonicalize(original).ok()?;
        if Self::descriptor_path(&canonical) {
            return None;
        }
        let resolved = fs::metadata(&canonical).ok()?;
        if !Self::same(&before, &resolved) {
            return None;
        }
        let file = match fs::OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW)
            .open(&canonical)
        {
            Ok(file) => file,
            Err(error) => {
                // O_NOFOLLOW can manufacture ELOOP after a concurrent replacement.
                // Only stable access refusals are equivalent to opening the original name.
                if !matches!(error.raw_os_error(), Some(libc::EACCES | libc::EPERM)) {
                    return None;
                }
                if !Self::same(&before, &fs::metadata(original).ok()?)
                    || !Self::same(&before, &fs::symlink_metadata(&canonical).ok()?)
                {
                    return None;
                }
                return Self::error(path, error.raw_os_error()?).map(Err);
            }
        };
        let opened = file.metadata().ok()?;
        if !Self::same(&before, &opened) {
            return None;
        }
        if opened.is_dir() {
            return Self::error(path, libc::EISDIR).map(Err);
        }
        if !opened.is_file() {
            return None;
        }
        Some(Ok(file))
    }

    fn descriptor_path(path: &Path) -> bool {
        path.starts_with("/dev") || path.starts_with("/proc")
    }
    pub(crate) fn through_descriptor(path: &Path) -> bool {
        // Inspect link text before classifying lookup errors: a dangling alias
        // into /dev/fd must remain deferred even though canonicalize cannot see it.
        let mut pending: VecDeque<_> = path
            .components()
            .map(|c| c.as_os_str().to_owned())
            .collect();
        let mut current = PathBuf::new();
        let mut links = 0;
        while let Some(part) = pending.pop_front() {
            match Path::new(&part).components().next() {
                Some(Component::ParentDir) => {
                    current.pop();
                }
                Some(Component::CurDir) => {}
                _ => current.push(&part),
            }
            if Self::descriptor_path(&current) {
                return true;
            }
            if let Ok(target) = fs::read_link(&current) {
                links += 1;
                if links > 40 {
                    return false;
                } // Kernel lookup fails before consuming a stream.
                current.pop();
                let mut replacement: VecDeque<_> = target
                    .components()
                    .map(|c| c.as_os_str().to_owned())
                    .collect();
                replacement.append(&mut pending);
                pending = replacement;
            }
        }
        false
    }
    fn same(left: &fs::Metadata, right: &fs::Metadata) -> bool {
        left.dev() == right.dev() && left.ino() == right.ino() && left.mode() == right.mode()
    }
    fn lookup_error(path: &OsStr, error: std::io::Error) -> Option<FileRead> {
        let errno = error.raw_os_error()?;
        if fs::metadata(path).err()?.raw_os_error()? != errno {
            return None;
        }
        Self::error(path, errno)
    }
    fn error(path: &OsStr, errno: i32) -> Option<FileRead> {
        if !matches!(
            errno,
            libc::ENOENT
                | libc::ENOTDIR
                | libc::EISDIR
                | libc::EACCES
                | libc::EPERM
                | libc::ELOOP
                | libc::ENAMETOOLONG
        ) {
            return None;
        }
        let path = match path.to_str() {
            Some(path) => PythonText::repr(path),
            None if std::env::var_os("PYTHONUTF8").is_some_and(|mode| mode == "1") => {
                PythonText::repr_utf8_surrogateescape(path.as_encoded_bytes())
            }
            None => return None,
        };
        let pointer = unsafe { libc::strerror(errno) };
        if pointer.is_null() {
            return None;
        }
        let message = unsafe { CStr::from_ptr(pointer) }.to_str().ok()?;
        Some(FileRead::Error(format!(
            "[Errno {errno}] {message}: {path}"
        )))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bounded_reader_defers_while_buffered_reader_keeps_directory_error() {
        let directory = OsStr::new(".");
        assert!(PythonInputFile::bounded_reader(directory, 1024 * 1024).is_none());
        let Some(FileRead::Error(message)) = PythonInputFile::read(directory, 1024 * 1024, false)
        else {
            panic!("directory error must retain the original path");
        };
        assert!(message.ends_with(": '.'"));
    }

    #[test]
    fn opaque_missing_path_matches_python_repr() {
        use std::os::unix::ffi::OsStrExt;
        let path = OsStr::from_bytes(b"./missing-'quoted-\xff.json");
        let result = PythonInputFile::read(path, 1024, false);
        if std::env::var_os("PYTHONUTF8").is_some_and(|mode| mode == "1") {
            let Some(FileRead::Error(message)) = result else {
                panic!("missing native diagnostic");
            };
            assert!(message.starts_with("[Errno 2] "));
            assert!(message.ends_with(r#": "./missing-'quoted-\udcff.json""#));
        } else {
            assert!(result.is_none());
        }
    }
    #[test]
    fn errors_use_original_unicode_repr_and_decline_unmodeled_errno() {
        let path = OsStr::new("./missing '한글'.json");
        let Some(FileRead::Error(message)) = PythonInputFile::error(path, libc::ENOENT) else {
            panic!("missing error");
        };
        assert!(message.ends_with(": \"./missing '한글'.json\""));
        assert!(PythonInputFile::error(path, libc::EIO).is_none());
    }
}
