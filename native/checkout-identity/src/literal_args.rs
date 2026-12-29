//! Owner: bounded literal argv recognition for native read-query ingress.
//! Allowed: std only. Forbidden: expansion, execution, shell evaluation, policy.
//! Callers/tests: FileQuery, pretool_query; native query callback tests.
//! Verification: quote/option boundaries, expansion and concatenation rejection.
pub(crate) struct LiteralArgs;

impl LiteralArgs {
    // The stage splitter and argv parser must agree on every quote boundary.
    // Reject backslash pairs so an even run cannot hide a closing quote.
    pub(crate) fn quote_end(text: &str, quote: char) -> Option<usize> {
        let mut chars = text.char_indices();
        while let Some((i, ch)) = chars.next() {
            if ch == quote {
                return Some(i);
            }
            if ch == '\\' && quote == '"' && chars.next()?.1 == '\\' {
                return None;
            }
        }
        None
    }

    pub(crate) fn parse(command: &str) -> Option<Vec<String>> {
        let (words, patterns) = Self::with_patterns(command)?;
        patterns.is_empty().then_some(words)
    }

    // Only file readers can prove that expansion at a particular argv index
    // still leaves read operands. Preserve quoted stars and tildes as data.
    pub(crate) fn with_patterns(command: &str) -> Option<(Vec<String>, Vec<usize>)> {
        if command.len() > 16 * 1024 || command.chars().any(|c| c.is_control() && c != '\t') {
            return None;
        }
        let mut rest = command.trim_matches([' ', '\t']);
        let mut words: Vec<String> = Vec::new();
        let mut patterns = Vec::new();
        while !rest.is_empty() {
            let prefix = ["--format=", "--pretty=", "--glob=", "--include="]
                .into_iter()
                .find(|prefix| {
                    rest.strip_prefix(*prefix)
                        .is_some_and(|v| v.starts_with(['\'', '"']))
                });
            let offset = prefix.map_or(0, str::len);
            let quoted = rest[offset..].starts_with(['\'', '"']);
            let (word, tail) = if quoted {
                if words.is_empty() {
                    return None;
                }
                let quote = rest.as_bytes()[offset];
                let end = offset + 1 + Self::quote_end(&rest[offset + 1..], quote as char)?;
                let value = &rest[offset + 1..end];
                // A search anchor is data only inside single quotes. Do not
                // extend this to shell variables or substitution syntax.
                let anchor = matches!(words[0].as_str(), "grep" | "rg")
                    && value
                        .split('$')
                        .skip(1)
                        .all(|s| s.is_empty() || s.starts_with(['|', ')']));
                if (prefix.is_none() && value.starts_with('-'))
                    || value.chars().any(char::is_control)
                    || value.contains('`')
                    || (value.contains('$') && !(quote == b'\'' && (words == ["awk"] || anchor)))
                    // Keep shell separators next to escaped quotes on replay.
                    || (quote == b'"' && value.contains('"')
                        && (!matches!(words[0].as_str(), "grep" | "rg")
                            || value.contains([';', '&'])
                            || value.contains("||")
                            || value.contains(" |")
                            || value.contains("| ")))
                    || (quote == b'"'
                        && value.contains('\\')
                        && (!matches!(words[0].as_str(), "grep" | "rg" | "printf" | "tr")
                            || value.ends_with('\\')
                            || value.contains("\\\\")))
                {
                    return None;
                }
                let mut word = format!("{}{value}", prefix.unwrap_or(""));
                if quote == b'"' && value.contains('"') {
                    word = word.replace("\\\"", "\"");
                }
                (word, &rest[end + 1..])
            } else {
                let end = rest.find([' ', '\t']).unwrap_or(rest.len());
                let value = &rest[..end];
                let home = value.starts_with("~/");
                let list = value.contains('{');
                if (value.starts_with('~') && !home)
                    || (home && list)
                    || !value.chars().all(|c| {
                        c.is_alphanumeric()
                            || "_./-:=%,+@~^*".contains(c)
                            || (list && matches!(c, '{' | '}'))
                    })
                {
                    return None;
                }
                if home || list || value.contains('*') {
                    patterns.push(words.len());
                }
                (value.to_owned(), &rest[end..])
            };
            if !tail.is_empty() && !tail.starts_with([' ', '\t']) {
                return None;
            }
            words.push(word);
            if words.len() > 20 {
                return None;
            }
            rest = tail.trim_start_matches([' ', '\t']);
        }
        Some((words, patterns))
    }
}
