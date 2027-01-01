//! Owner: declared current-failure verdicts in finish test-gate evidence.
//! Allowed imports: std, PythonText and the sibling negation matcher helpers.
//! Forbidden imports: filesystem, shells, providers, or lifecycle state writes.
//! Callers/tests: finish_test_gate_validator; tests below and test_finish_test_gate_fail_verdict.
//! Verification: cargo test declared_verdicts and focused Python adapter tests.
//!
//! Mirrors `failing_verdict_failures`: a verdict opens a clause, optionally behind
//! a check-name/version subject, and counts elsewhere cannot overturn it.

use super::negation::NegationMatcher as M;
use crate::python_text::PythonText;

const VERDICTS: &[&str] = &["failed", "fail", "실패"];
const SUBJECTS: &str = "pytest|unittest|jest|vitest|mocha|rspec|phpunit|cargo|gradlew|gradle|xcodebuild|swift|go|npm|yarn|pnpm|mvn|make|ruff|mypy|tsc|eslint|detekt|ktlint|vibeguard|python|rust|node|kotlin|native|ci|precheck|suites|suite|tests|test|checks|check|run|build|lint|smoke|unit|integration|regression|e2e|full|whole|entire|overall|final|current|results|result|status|verdict|outcome|테스트|검사|스위트|빌드|전체|최종|결과|판정";
const EXTENSIONS: &str = "py|rs|ts|tsx|js|mjs|kt|swift|sh";

pub(super) fn declares_failure(c: &[char]) -> bool {
    let spans = quoted_spans(c);
    let quoted = |i: usize| spans.iter().any(|&(s, e)| s < i && i < e);
    let declared = verdict_at(c, 0)
        || (0..c.len())
            .any(|i| !quoted(i) && boundary_end(c, i).is_some_and(|end| verdict_at(c, end)));
    declared || latest_inline_failure(c, &quoted)
}

fn quoted_spans(c: &[char]) -> Vec<(usize, usize)> {
    let ascii_word = |ch: &char| ch.is_ascii_alphanumeric() || *ch == '_';
    let mut spans = Vec::new();
    let mut i = 0;
    while i < c.len() {
        let close = match c[i] {
            '"' | '\'' | '`' if i == 0 || !ascii_word(&c[i - 1]) => c[i],
            '“' => '”',
            '‘' => '’',
            _ => {
                i += 1;
                continue;
            }
        };
        let end = (i + 1..c.len())
            .take_while(|&j| c[j] != '\n')
            .find(|&j| c[j] == close)
            .filter(|&j| matches!(close, '”' | '’') || !c.get(j + 1).is_some_and(ascii_word));
        match end {
            Some(j) => {
                spans.push((i, j + 1));
                i = j + 1;
            }
            None => i += 1,
        }
    }
    spans
}

/// Returns where the clause opened by a boundary at `i` starts.
fn boundary_end(c: &[char], i: usize) -> Option<usize> {
    let next_space = c.get(i + 1).is_some_and(|&ch| PythonText::whitespace(ch));
    match c[i] {
        ';' | ',' | '\n' | '(' | '!' | '?' | '|' | '—' | '–' | '→' => Some(i + 1),
        '.' if next_space => Some(i + 1),
        '-' if next_space && i > 0 && PythonText::whitespace(c[i - 1]) => Some(i + 1),
        '-' | '=' if c.get(i + 1) == Some(&'>') => Some(i + 2),
        _ => ["and", "but", "yet", "however"]
            .iter()
            .find_map(|word| M::match_word(c, i, word))
            .or_else(|| {
                let p = M::skip_ws(c, M::match_word(c, i, "result")?);
                matches!(c.get(p), Some(':' | '=')).then_some(p + 1)
            }),
    }
}

fn skip_decor(c: &[char], mut p: usize) -> usize {
    while c.get(p).is_some_and(|&ch| {
        PythonText::whitespace(ch)
            || matches!(ch, '*' | '_' | '`' | '\'' | '"' | '[' | ']' | '🐱' | '🔴')
    }) {
        p += 1;
    }
    p
}

fn verdict_at(c: &[char], start: usize) -> bool {
    let mut pending = vec![skip_decor(c, start)];
    while let Some(p) = pending.pop() {
        if verdict_word(c, p) {
            return true;
        }
        for end in subject_ends(c, p) {
            let mut next = skip_decor(c, end);
            if matches!(c.get(next), Some(':' | '=')) {
                next = skip_decor(c, next + 1);
            }
            pending.push(next);
        }
    }
    false
}

fn word_run(c: &[char], mut p: usize, extra: &[char]) -> usize {
    while c
        .get(p)
        .is_some_and(|&ch| M::is_word(ch) || extra.contains(&ch))
    {
        p += 1;
    }
    p
}

fn subject_ends(c: &[char], p: usize) -> Vec<usize> {
    let bounded = |e: usize| {
        !c.get(e)
            .is_some_and(|&ch| M::is_word(ch) || matches!(ch, '/' | '-'))
    };
    let mut ends: Vec<usize> = SUBJECTS
        .split('|')
        .filter_map(|word| M::match_lit(c, p, word))
        .collect();
    // "module" or "모듈", with an optional identifier.
    if let Some(e) = M::match_lit(c, p, "module").or_else(|| M::match_lit(c, p, "모듈")) {
        ends.push(e);
        let id = M::skip_ws(c, e);
        let reserved = ["failed", "fail", "실패", "suite", "module", "모듈"]
            .iter()
            .any(|w| {
                M::match_lit(c, id, w).is_some_and(|x| !c.get(x).is_some_and(|&ch| M::is_word(ch)))
            });
        let end = word_run(c, id, &['.', '-']);
        if id > e && end > id && !reserved {
            ends.push(end);
        }
    }
    // Versions: 3.9, py3.14.5, v1.2, python3.
    let prefix = ["python", "py", "v", ""].iter().find_map(|w| {
        M::match_lit(c, p, w).filter(|&e| c.get(e).is_some_and(char::is_ascii_digit))
    });
    if let Some((mut end, _)) = prefix.and_then(|e| M::read_digits(c, e)) {
        if M::match_lit(c, p, "py") == prefix {
            ends.push(end);
        }
        while c.get(end) == Some(&'.') {
            let Some((next, _)) = M::read_digits(c, end + 1) else {
                break;
            };
            end = next;
            ends.push(end);
        }
    }
    // Paths with optional `::` node ids, and source file names.
    let mut path = word_run(c, p, &['.', '-', '/']);
    if c[p.min(c.len())..path].contains(&'/') {
        while c.get(path) == Some(&':') && c.get(path + 1) == Some(&':') {
            path = word_run(c, path + 2, &['-']);
        }
        ends.push(path);
    }
    let stem = word_run(c, p, &['-']);
    if stem > p && c.get(stem) == Some(&'.') {
        ends.extend(
            EXTENSIONS
                .split('|')
                .filter_map(|ext| M::match_lit(c, stem + 1, ext)),
        );
    }
    ends.retain(|&e| bounded(e));
    ends.sort_unstable();
    ends.dedup();
    ends
}

fn verdict_word(c: &[char], p: usize) -> bool {
    VERDICTS.iter().any(|word| {
        let Some(mut q) = M::match_lit(c, p, word) else {
            return false;
        };
        while matches!(c.get(q), Some('*' | '`')) {
            q += 1;
        }
        let q = M::skip_ws(c, q);
        let separated = match c.get(q) {
            None => true,
            Some('-') => c.get(q + 1).is_some_and(|&ch| PythonText::whitespace(ch)),
            Some(&ch) => matches!(
                ch,
                ':' | '(' | '[' | ']' | ')' | '—' | '–' | '!' | ';' | ',' | '.' | '1'..='9'
            ),
        };
        separated && !reports_none(c, q)
    })
}

/// "failed: 0", "failed []", "failures: none" and "실패 없음" are counts.
fn reports_none(c: &[char], mut n: usize) -> bool {
    if matches!(c.get(n), Some(':' | '(')) {
        n = M::skip_ws(c, n + 1);
    }
    // A zero that opens "0 failed" belongs to that phrase, not to this label.
    let after = M::skip_ws(c, n + 1);
    let zero = c.get(n) == Some(&'0')
        && !c.get(n + 1).is_some_and(char::is_ascii_digit)
        && !(after > n + 1
            && M::match_any_pipe(c, after, "failed|failures|failure|errors|error", true).is_some());
    let empty = c.get(n) == Some(&'[') && c.get(M::skip_ws(c, n + 1)) == Some(&']');
    let none =
        M::match_lit(c, n, "none").is_some_and(|e| !c.get(e).is_some_and(|&ch| M::is_word(ch)));
    zero || empty || none || c.get(n) == Some(&'없')
}

/// The latest inline `failed=`/`exit_code=` value is the current one.
fn latest_inline_failure(c: &[char], quoted: &impl Fn(usize) -> bool) -> bool {
    ["failed", "exit_code"].iter().any(|name| {
        (0..c.len())
            .rev()
            .filter(|&i| !quoted(i))
            .find_map(|i| {
                let p = M::skip_ws(c, M::match_lit(c, i, name)?);
                let left = i == 0 || !M::is_word(c[i - 1]);
                if !left || c.get(p) != Some(&'=') {
                    return None;
                }
                let v = M::skip_ws(c, p + 1);
                c.get(v)
                    .is_some_and(|&ch| !PythonText::whitespace(ch) && !matches!(ch, ';' | ','))
                    .then_some(v)
            })
            .is_some_and(|mut v| {
                while c.get(v) == Some(&'0') {
                    v += 1;
                }
                matches!(c.get(v), Some('1'..='9'))
            })
    })
}

#[cfg(test)]
mod tests {
    use super::super::validate;
    use serde_json::json;

    #[test]
    fn declared_verdicts_outrank_zero_counts() {
        // Rows are shared with tests/test_finish_test_gate_fail_verdict.py.
        let rows: serde_json::Value = serde_json::from_str(include_str!(
            "../../../tests/fixtures/finish_test_gate_fail_verdict.json"
        ))
        .unwrap();
        for (key, expected) in [("failing", true), ("passing", false)] {
            for row in rows[key].as_array().unwrap() {
                let line = row.as_str().unwrap();
                let reply = validate(&json!({"evidence": line, "fields": null})).unwrap();
                let failed = !reply["failures"].as_array().unwrap().is_empty();
                assert_eq!(failed, expected, "{line}");
            }
        }
    }
}
