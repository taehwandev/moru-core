//! Owner: ordinary explicit request-path candidates, preserving Python grammar.
//! Allowed: std, Python character tables and existing filesystem/candidate readers.
//! Forbidden: shell execution, variable expansion, writes, scope or launch policy.
//! Callers/tests: discovery_search; native request-path tests and bundle smoke.
use crate::{
    discovery_candidates::Candidates, discovery_fs::DiscoveryFs as Fs, python_text::PythonText,
};
use std::{collections::BTreeSet, path::Path};

pub(crate) struct RequestPaths;

impl RequestPaths {
    pub(crate) fn add(request: &str, cwd: &Path, candidates: &mut Candidates) -> Option<()> {
        for token in Self::tokens(request)? {
            // Match the canonical strip set exactly, including leading dots.
            let cleaned = token.trim_matches(|c| "\"'`.,;:)]}<>".contains(c));
            if cleaned.is_empty() || !cleaned.starts_with(['/', '~', '.']) {
                continue;
            }
            // Request paths use expanduser, never expandvars.
            let path = if cleaned.starts_with('~') {
                Fs::expand(Path::new(cleaned))?
            } else {
                Path::new(cleaned).to_owned()
            };
            let path = if path.is_absolute() {
                path
            } else {
                cwd.join(path)
            };
            if !Fs::exists(&path)? {
                continue;
            }
            let Some(root) = Fs::root(&path)? else {
                continue;
            };
            let (files, markers) = Fs::facts(&root)?;
            candidates.add(
                root,
                files,
                markers,
                130,
                "explicit path in request",
                "request_path",
                &[],
            )?;
        }
        Some(())
    }

    fn tokens(request: &str) -> Option<BTreeSet<String>> {
        if request
            .chars()
            .any(|c| c.is_control() && !PythonText::whitespace(c))
        {
            return None;
        }
        // shlex splits on four ASCII characters. Python str.split() on malformed
        // quotes and the independent path regex both use Unicode whitespace.
        let mut tokens = Self::shell_words(request).unwrap_or_else(|| {
            request
                .split(PythonText::whitespace)
                .filter(|s| !s.is_empty())
                .map(str::to_owned)
                .collect()
        });
        // Include embedded paths as well as complete whitespace-delimited words.
        let mut tail = request;
        while let Some(start) = tail.find(['~', '/', '.']) {
            let value = &tail[start..];
            let end = value
                .char_indices()
                .skip(1)
                .find(|(_, c)| PythonText::whitespace(*c) || [',', ';', ':'].contains(c))
                .map_or(value.len(), |(index, _)| index);
            if end > 1 {
                tokens.insert(value[..end].to_owned());
                tail = &value[end..];
            } else {
                tail = &value[1..];
            }
        }
        Some(tokens)
    }

    fn shell_words(request: &str) -> Option<BTreeSet<String>> {
        let mut words = BTreeSet::new();
        let mut word = String::new();
        let mut quote = None;
        let mut chars = request.chars();
        while let Some(c) = chars.next() {
            match (quote, c) {
                (Some(delimiter), c) if delimiter == c => quote = None,
                (None, '\'' | '"') => quote = Some(c),
                (None | Some('"'), '\\') => {
                    let escaped = chars.next()?;
                    if quote.is_some() && !matches!(escaped, '"' | '\\') {
                        word.push('\\');
                    }
                    word.push(escaped);
                }
                (None, ' ' | '\t' | '\r' | '\n') => {
                    if !word.is_empty() {
                        words.insert(std::mem::take(&mut word));
                    }
                }
                _ => word.push(c),
            }
        }
        if quote.is_some() {
            return None;
        }
        if !word.is_empty() {
            words.insert(word);
        }
        Some(words)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ordinary_words_and_embedded_path_matches_share_a_set() {
        let tokens =
            RequestPaths::tokens("진행 /one,/two;prefix(/three):line\n~/four . /one").unwrap();
        for expected in [
            "/one,/two;prefix(/three):line",
            "/one",
            "/two",
            "/three)",
            "~/four",
            ".",
        ] {
            assert!(tokens.contains(expected), "{expected}");
        }
        assert!(!tokens.contains("/"));
        assert!(!tokens.contains(". /one"));
    }

    #[test]
    fn quoted_words_preserve_spaces() {
        let tokens = RequestPaths::tokens("\"/one two\" /three\\ four").unwrap();
        assert!(tokens.contains("/one two"));
        assert!(tokens.contains("/three four"));
    }

    #[test]
    fn python_whitespace_separates_paths_but_not_shell_words() {
        for space in ['\u{a0}', '\u{1c}', '\u{3000}'] {
            let request = format!("x{space}/one{space}tail");
            let tokens = RequestPaths::tokens(&request).unwrap();
            assert!(tokens.contains(&request));
            assert!(tokens.contains("/one"));
            let broken = RequestPaths::tokens(&format!("'{request}")).unwrap();
            assert_eq!(broken.len(), 3);
            assert!(broken.contains("'x") && broken.contains("/one") && broken.contains("tail"));
        }
        assert!(RequestPaths::tokens("x\u{7}/one").is_none());
    }
}
