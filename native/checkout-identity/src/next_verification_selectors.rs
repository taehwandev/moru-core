//! owner: VerificationSelectors; allowed imports: std metadata/path;
//! forbidden imports: git, writes, subprocess; callers/tests: Verification, NextAdvice, NextProcess;
//! verification: directory-relative selector eligibility and POSIX quoting parity.
use std::cell::OnceCell;
use std::path::{Path, PathBuf};

const MAX_SELECTOR_LENGTH: usize = 240;

pub(crate) struct VerificationSelectors;

impl VerificationSelectors {
    pub(crate) fn sh_quote(s: &str) -> String {
        if s.is_empty() {
            return "''".to_owned();
        }
        if s.bytes().all(|b| {
            b.is_ascii_alphanumeric()
                || matches!(
                    b,
                    b'_' | b'@' | b'%' | b'+' | b'=' | b':' | b',' | b'.' | b'/' | b'-'
                )
        }) {
            s.to_owned()
        } else {
            format!("'{}'", s.replace('\'', "'\"'\"'"))
        }
    }

    pub(crate) fn compile_arg_quote(rel_posix: &str) -> String {
        if rel_posix.starts_with('-') {
            Self::sh_quote(&format!("./{rel_posix}"))
        } else {
            Self::sh_quote(rel_posix)
        }
    }

    fn ascii_identifier(part: &str) -> Option<bool> {
        let mut chars = part.chars();
        let Some(first) = chars.next() else {
            return Some(false);
        };
        let invalid_start = first.is_ascii() && !(first.is_ascii_alphabetic() || first == '_');
        let invalid_tail = chars.any(|c| c.is_ascii() && !(c.is_ascii_alphanumeric() || c == '_'));
        if invalid_start || invalid_tail {
            return Some(false);
        }
        part.is_ascii().then_some(true)
    }

    pub(crate) fn path_exists_lstat(path: &Path) -> Option<bool> {
        if path.to_str()?.contains('\0') {
            return Some(false);
        }
        match std::fs::symlink_metadata(path) {
            Ok(_) => Some(true),
            Err(error)
                if matches!(
                    error.raw_os_error(),
                    Some(libc::ENOENT) | Some(libc::ENOTDIR) | Some(libc::EBADF)
                ) =>
            {
                Some(false)
            }
            Err(_) => None,
        }
    }

    pub(crate) fn selector_eligibility(
        tests_dir: &Path,
        rel_under_tests: &[&str],
        reference_is_file: fn(&Path) -> Option<bool>,
        root: &OnceCell<Option<PathBuf>>,
    ) -> Option<Result<String, &'static str>> {
        let last = rel_under_tests.last()?;
        let stem = last.strip_suffix(".py")?;
        let mut parts: Vec<&str> = rel_under_tests[..rel_under_tests.len() - 1].to_vec();
        parts.push(stem);
        let selector = parts.join(".");
        if selector.chars().count() > MAX_SELECTOR_LENGTH {
            return Some(Err("invalid_selector_identifier"));
        }
        let mut uncertain = false;
        for part in &parts {
            match Self::ascii_identifier(part) {
                Some(false) => return Some(Err("invalid_selector_identifier")),
                Some(true) => (),
                None => uncertain = true,
            }
        }
        if uncertain {
            return None;
        }
        let Some(resolved_tests) = root.get_or_init(|| {
            let path = std::fs::canonicalize(tests_dir).ok()?;
            path.is_dir().then_some(path)
        }) else {
            return Some(Err("missing_or_deleted"));
        };
        let mut candidate = tests_dir.to_path_buf();
        for part in rel_under_tests {
            candidate.push(part);
        }
        if !reference_is_file(&candidate)? {
            return Some(Err(if candidate.exists() {
                "escapes_test_directory"
            } else {
                "missing_or_deleted"
            }));
        }
        let Ok(resolved_cand) = std::fs::canonicalize(&candidate) else {
            return Some(Err("escapes_test_directory"));
        };
        if !resolved_cand.starts_with(resolved_tests) {
            return Some(Err("escapes_test_directory"));
        }
        for end in 1..parts.len() {
            let mut prefix = tests_dir.to_path_buf();
            for part in &parts[..end] {
                prefix.push(part);
            }
            if prefix.exists() {
                let Ok(resolved_prefix) = std::fs::canonicalize(&prefix) else {
                    return Some(Err("escapes_test_directory"));
                };
                if !resolved_prefix.starts_with(resolved_tests) {
                    return Some(Err("escapes_test_directory"));
                }
            }
            let mut mod_py = prefix;
            mod_py.set_extension("py");
            if mod_py.try_exists().ok()? {
                return Some(Err("ambiguous_module_package"));
            }
        }
        Some(Ok(selector))
    }
}
