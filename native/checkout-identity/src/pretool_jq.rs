//! Owner: closed jq data projections in Bash reader arguments.
//! Allowed imports: std only. Forbidden imports: execution, file and module loaders.
//! Callers/tests: FileQuery, test_native_pretool_bash, test_native_pretool_queries.
//! Verification: pretool_bash byte replay and the synthetic Python differential.

// Python classifies jq as a reader. Restrict it further to a single filter
// argument with known data operations. FileQuery checks options and input paths.
pub(super) fn projection(filter: &str) -> bool {
    let mut cursor = Cursor(filter);
    if filter.starts_with('-') || !cursor.expression(0) {
        return false;
    }
    while cursor.take(",") {
        if !cursor.expression(0) {
            return false;
        }
    }
    cursor.0.is_empty()
}

struct Cursor<'a>(&'a str);

impl<'a> Cursor<'a> {
    fn take(&mut self, token: &str) -> bool {
        self.0 = self.0.trim_start_matches(' ');
        let Some(rest) = self.0.strip_prefix(token) else {
            return false;
        };
        self.0 = rest;
        true
    }

    fn name(&mut self) -> &'a str {
        let word = self.0.trim_start_matches(' ');
        if !word.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_') {
            return "";
        }
        self.0 = word.trim_start_matches(|c: char| c.is_ascii_alphanumeric() || c == '_');
        &word[..word.len() - self.0.len()]
    }

    fn expression(&mut self, depth: usize) -> bool {
        if depth > 12 {
            return false;
        }
        loop {
            if !self.atom(depth + 1) {
                return false;
            }
            if !(self.take("|") || self.take("//") || self.take("==") || self.take("!=")) {
                return true;
            }
        }
    }

    fn atom(&mut self, depth: usize) -> bool {
        if self.take("..") {
            // Recursive descent yields data, never an import or a filename.
            return true;
        } else if self.take(".") {
            self.name();
        } else if self.take("(") {
            if !self.expression(depth) || !self.take(")") {
                return false;
            }
        } else if self.take("[") {
            if !self.take("]") {
                while self.expression(depth) {
                    if self.take("]") {
                        return self.suffix();
                    }
                    if !self.take(",") {
                        return false;
                    }
                }
                return false;
            }
        } else if self.take("{") {
            loop {
                if self.name().is_empty() || (self.take(":") && !self.expression(depth)) {
                    return false;
                }
                if self.take("}") {
                    break;
                }
                if !self.take(",") {
                    return false;
                }
            }
        } else if self.take("\"") {
            let Some((text, rest)) = self.0.split_once('"') else {
                return false;
            };
            if text.contains('\\') {
                return false;
            }
            self.0 = rest;
        } else if self.take("@tsv") || self.take("@csv") {
            return true;
        } else if self.0.starts_with(|c: char| c.is_ascii_digit()) {
            self.0 = self.0.trim_start_matches(|c: char| c.is_ascii_digit());
        } else {
            match self.name() {
                "select" | "map" | "sort_by" | "group_by" | "test" | "contains" | "join"
                | "startswith" | "endswith" | "split" => {
                    if !self.take("(") || !self.expression(depth) || !self.take(")") {
                        return false;
                    }
                }
                "true" | "false" | "null" | "empty" | "keys" | "length" | "values" | "type"
                | "reverse" | "sort" | "unique" | "first" | "last" | "tostring" | "strings"
                | "objects" | "arrays" | "numbers" | "to_entries" => {}
                _ => return false,
            }
        }
        self.suffix()
    }

    fn suffix(&mut self) -> bool {
        loop {
            self.take("?");
            if self.take(".") {
                if self.name().is_empty() {
                    return false;
                }
            } else if self.take("[") {
                let Some((index, rest)) = self.0.split_once(']') else {
                    return false;
                };
                let integer = |s: &str| s.is_empty() || s.parse::<i32>().is_ok();
                if !index
                    .split_once(':')
                    .map_or_else(|| integer(index), |(from, to)| integer(from) && integer(to))
                {
                    return false;
                }
                self.0 = rest;
            } else {
                return true;
            }
        }
    }
}
