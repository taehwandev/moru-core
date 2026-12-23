//! owner: VerificationSelectors; allowed imports: std metadata/path, PythonText;
//! forbidden imports: git, writes, subprocess; callers/tests: Verification, NextAdvice, NextProcess;
//! verification: directory-relative selector eligibility and POSIX quoting parity.
use crate::python_text::PythonText;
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

    // Python limits the dotted selector in characters. A legal name can
    // still be too wide for a module, package initializer or extension path.
    pub(crate) fn named_selector_shape(
        directory: &Path,
        name: &str,
        max_suffix: usize,
    ) -> Option<bool> {
        if name.chars().nth(MAX_SELECTOR_LENGTH).is_some() {
            return Some(false);
        }
        if directory.as_os_str().len() + 1 + name.len() + "/__init__".len() + max_suffix >= 1024 {
            return None;
        }
        for part in name.split('.') {
            if part.len() > 240 || part.len() + max_suffix > 255 {
                return None;
            }
            if !Self::supported_identifier(part)? {
                return Some(false);
            }
        }
        Some(true)
    }

    pub(crate) fn supported_identifier(part: &str) -> Option<bool> {
        if part.is_empty() {
            return Some(false);
        }
        let mut known = true;
        for (offset, ch) in part.char_indices() {
            match ch {
                'a'..='z' | 'A'..='Z' | '_' => {}
                '0'..='9' if offset != 0 => {}
                c if c.is_ascii() => return Some(false),
                c if PythonText::identifier_char(c, offset == 0) => {}
                // A different runtime Unicode version can know more characters.
                _ => known = false,
            }
        }
        known.then_some(true)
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
            match Self::supported_identifier(part) {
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

#[test]
fn supported_letters_do_not_admit_unknown_characters_or_ascii_punctuation() {
    let check = VerificationSelectors::supported_identifier;
    for name in [
        "검증",
        "한",
        "test_漢字",
        "かなカナ2",
        "é",
        "a\u{0301}",
        "س٢",
        "Δοκιμή",
    ] {
        assert_eq!(check(name), Some(true));
    }
    for name in ["", "0한글", "test_한글-bad", "é!"] {
        assert_eq!(check(name), Some(false));
    }
    for name in ["한🙂", "٢start", "\u{0301}a", "test_²"] {
        assert_eq!(check(name), None);
    }
}
