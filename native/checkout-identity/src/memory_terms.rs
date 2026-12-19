//! owner: MemoryTerms; allowed imports: std/generated builder Unicode tables;
//! forbidden imports: filesystem, processes, stores, authority; callers/tests:
//! MemoryRecall, MemoryUpkeep and lexical parity probes; verification: Python oracles.
use std::collections::BTreeSet;
include!(concat!(env!("OUT_DIR"), "/memory_contract.rs"));
type Terms = (BTreeSet<String>, BTreeSet<String>, BTreeSet<String>);
pub(crate) struct MemoryTerms;
const STOP: &str = "a an and are be before for in is it of on or the to use with src tests scripts";
const PARTICLES: &[&str] = &[
    "에서는",
    "으로는",
    "에게서",
    "에서",
    "에게",
    "으로",
    "까지",
    "부터",
    "처럼",
    "보다",
    "이랑",
    "은",
    "는",
    "이",
    "가",
    "을",
    "를",
    "의",
    "에",
    "도",
    "로",
    "와",
    "과",
    "만",
    "랑",
];

impl MemoryTerms {
    pub(crate) fn version() -> &'static str {
        MEMORY_UNICODE
    }
    pub(crate) fn normalize(text: &str) -> String {
        let mut result = String::with_capacity(text.len());
        let mut space = false;
        let mut emit = |c: char| {
            if PYTHON_SPACE.binary_search(&(c as u32)).is_ok() {
                space = !result.is_empty();
            } else if Self::word(c) {
                if space {
                    result.push(' ');
                    space = false;
                }
                result.push(c);
            }
        };
        for (offset, c) in text.char_indices() {
            if c.is_ascii() {
                emit(c.to_ascii_lowercase());
            } else if c == 'Σ' && Self::final_sigma(&text[..offset], &text[offset + c.len_utf8()..])
            {
                emit('ς');
            } else if let Ok(slot) = LOWER_MAP.binary_search_by_key(&(c as u32), |(cp, _)| *cp) {
                for mapped in LOWER_MAP[slot].1.chars() {
                    emit(mapped);
                }
            } else {
                emit(c);
            }
        }
        result
    }

    fn final_sigma(before: &str, after: &str) -> bool {
        // Context is evaluated before punctuation or combining marks are removed.
        let visible = |c: &char| LOWER_IGNORED.binary_search(&(*c as u32)).is_err();
        let cased = |c: char| LOWER_CASED.binary_search(&(c as u32)).is_ok();
        before.chars().rev().find(visible).is_some_and(cased)
            && !after.chars().find(visible).is_some_and(cased)
    }
    pub(crate) fn terms(text: &str) -> Terms {
        let (paths, rest) = Self::extract_paths(text);
        let mut stems = BTreeSet::new();
        let mut near = BTreeSet::new();
        for path in &paths {
            let mut parts = path.rsplit('/').filter(|s| !s.is_empty() && *s != ".");
            let name = parts.next().unwrap_or("");
            let stem = match name.rfind('.') {
                Some(n)
                    if n > 0
                        && n < name.len() - 1
                        && (MEMORY_LEADING_DOT_SUFFIX || name[..n].chars().any(|c| c != '.')) =>
                {
                    &name[..n]
                }
                _ => name,
            };
            stems.insert(stem.to_owned());
            near.extend(parts.take(2));
            near.insert(stem);
        }
        // A component boundary separates words just like the old joining space.
        let mut words: BTreeSet<_> = std::iter::once(rest.as_str())
            .chain(near)
            .flat_map(|part| part.split(|c| !Self::word(c) || c == '_'))
            .filter(|word| word.chars().nth(1).is_some())
            .map(Self::fold)
            .collect();
        let mut variants = Vec::new();
        for word in &words {
            if word.chars().any(|c| ('가'..='힣').contains(&c)) {
                if let Some(particle) = PARTICLES
                    .iter()
                    .find(|p| word.ends_with(**p) && word.chars().count() >= p.chars().count() + 2)
                {
                    variants.push(word[..word.len() - particle.len()].to_owned());
                }
            }
        }
        words.extend(variants);
        let mut modules = stems;
        for token in rest.split(|c| !Self::word(c) && c != '-') {
            // Python's two \b anchors trim non-word hyphens at either edge.
            let token = token.trim_matches('-');
            if token.contains(['_', '-'])
                || token
                    .as_bytes()
                    .windows(2)
                    .any(|pair| pair[0].is_ascii_lowercase() && pair[1].is_ascii_uppercase())
            {
                modules.insert(Self::fold(token));
            }
        }
        words.retain(|s| !STOP.split(' ').any(|stop| stop == s));
        modules.retain(|s| !STOP.split(' ').any(|stop| stop == s));
        (words, paths, modules)
    }
    pub(crate) fn score(text: &str, query: &Terms) -> usize {
        Self::overlap(&Self::terms(text), query)
    }

    pub(crate) fn overlap((words, paths, modules): &Terms, query: &Terms) -> usize {
        let matches = paths
            .iter()
            .filter(|path| {
                query.1.iter().any(|other| {
                    other == *path
                        || other
                            .strip_suffix(path.as_str())
                            .is_some_and(|prefix| prefix.ends_with('/'))
                })
            })
            .count();
        let module_matches = modules
            .iter()
            .filter(|word| query.0.contains(*word) || query.2.contains(*word))
            .count();
        // A query module already counted above must not receive two bonuses.
        let word_only = query
            .2
            .intersection(words)
            .filter(|word| !modules.contains(*word))
            .count();
        words.intersection(&query.0).count() + 12 * matches + 8 * (module_matches + word_only)
    }
    fn word(c: char) -> bool {
        if c.is_ascii() {
            return c.is_ascii_alphanumeric() || c == '_';
        }
        let cp = c as u32;
        WORD_RANGES
            .get(WORD_RANGES.partition_point(|(_, end)| *end < cp))
            .is_some_and(|(start, _)| *start <= cp)
    }
    fn fold(text: &str) -> String {
        let mut output = String::with_capacity(text.len());
        for c in text.chars() {
            if c.is_ascii() {
                output.push(c.to_ascii_lowercase());
            } else if let Ok(i) = CASE_FOLDS.binary_search_by_key(&(c as u32), |(cp, _)| *cp) {
                output.push_str(CASE_FOLDS[i].1);
            } else {
                output.push(c);
            }
        }
        output
    }
    fn extract_paths(text: &str) -> (BTreeSet<String>, String) {
        let chars: Vec<_> = text.chars().collect();
        let mut paths = BTreeSet::new();
        let mut rest = String::with_capacity(text.len());
        let segment = |c| Self::word(c) || c == '.' || c == '-';
        let mut index = 0;
        while index < chars.len() {
            if !segment(chars[index]) {
                rest.push(chars[index]);
                index += 1;
                continue;
            }
            let start = index;
            while index < chars.len() && segment(chars[index]) {
                index += 1;
            }
            let first_end = index;
            while index + 1 < chars.len() && chars[index] == '/' && segment(chars[index + 1]) {
                index += 1;
                while index < chars.len() && segment(chars[index]) {
                    index += 1;
                }
            }
            // Slash paths take precedence over filenames in the first component.
            if index != first_end {
                Self::add_path(&chars[start..index], &mut paths, &mut rest);
                continue;
            }
            // No suffix of a failed filename prefix can match before the same dot.
            let mut cursor = start;
            while cursor < index {
                let base = cursor;
                while cursor < index && chars[cursor] != '.' {
                    cursor += 1;
                }
                if cursor == index
                    || cursor == base
                    || cursor + 1 == index
                    || !chars[cursor + 1].is_ascii_alphanumeric()
                {
                    cursor = (cursor + 1).min(index);
                    rest.extend(&chars[base..cursor]);
                    continue;
                }
                cursor += 1;
                while cursor < index && chars[cursor].is_ascii_alphanumeric() {
                    cursor += 1;
                }
                Self::add_path(&chars[base..cursor], &mut paths, &mut rest);
            }
        }
        (paths, rest)
    }

    fn add_path(chars: &[char], paths: &mut BTreeSet<String>, rest: &mut String) {
        let folded = Self::fold(&chars.iter().collect::<String>());
        paths.insert(
            folded
                .strip_prefix("./")
                .unwrap_or(&folded)
                .trim_end_matches('.')
                .to_owned(),
        );
        rest.push(' ');
    }
}

#[cfg(test)]
#[path = "memory_terms_tests.rs"]
mod tests;
