//! Owner: falsifiable result and test-runner matchers for finish test-gate validation.
//! Allowed imports: super::negation::NegationMatcher only.
//! Forbidden imports: filesystem, shells, providers, or lifecycle state writes.
//! Callers/tests: finish_test_gate_validator; test_finish_test_gate_native_callers.
//! Verification: focused Python adapter tests and rustfmt --check.

use super::negation::NegationMatcher as M;

const KO_ZERO_ERR: &str = "오류|에러|실패|경고|결함|문제|위반|이슈|크래시";
const DIRECT_RUNNERS: &str = "gradlew|pytest|unittest|jest|vitest|mocha|rspec|phpunit|mvn|make|cargo|xcodebuild|detekt|ktlint|eslint|mypy|ruff|tsc";

pub(super) struct ResultMatcher;

impl ResultMatcher {
    pub(super) fn has_result(c: &[char]) -> bool {
        M::ratio_verdict(c).0
            || (0..c.len()).any(|i| {
                M::match_exit_val(c, i, true)
                    || Self::zero_error_at(c, i)
                    || Self::count_or_ok_at(c, i)
                    || Self::path_exec_pass_at(c, i)
            })
    }

    pub(super) fn has_runner(c: &[char]) -> bool {
        for i in 0..c.len() {
            if (i == 0 || !M::is_word(c[i - 1]))
                && M::match_any_pipe(c, i, DIRECT_RUNNERS, true).is_some()
            {
                return true;
            }
            for (a, b) in [
                ("swift", "test"),
                ("go", "test"),
                ("yarn", "test"),
                ("pnpm", "test"),
            ] {
                if let Some(e) = M::match_word(c, i, a) {
                    let n = M::skip_ws(c, e);
                    if n > e && M::match_word(c, n, b).is_some() {
                        return true;
                    }
                }
            }
            if let Some(e) = M::match_word(c, i, "npm") {
                let mut n = M::skip_ws(c, e);
                if n > e {
                    if let Some(re) = M::match_word(c, n, "run") {
                        n = M::skip_ws(c, re);
                    }
                    if M::match_word(c, n, "test").is_some() {
                        return true;
                    }
                }
            }
            if c[i] == '/' && i > 0 && c[i - 1] != '/' && M::is_path_ch(c[i - 1]) {
                let mut p = i + 1;
                while p < c.len() && M::is_path_ch(c[p]) {
                    if M::match_lit(c, p, "test").is_some() && !M::is_word(c[p - 1]) {
                        return true;
                    }
                    p += 1;
                }
            }
            if (i == 0 || !M::is_word(c[i - 1])) && M::match_lit(c, i, "test").is_some() {
                let mut p = i + 4;
                while p < c.len() && (M::is_word(c[p]) || matches!(c[p], '.' | '-')) {
                    if c[p] == '.'
                        && M::match_any_pipe(
                            c,
                            p + 1,
                            "py|kt|kts|swift|ts|tsx|js|jsx|rb|go|java|cs",
                            true,
                        )
                        .is_some()
                    {
                        return true;
                    }
                    p += 1;
                }
            }
            if let Some(e) = M::match_any_pipe(c, i, "tests|test|specs|spec", true) {
                // A bare test/spec is not a named selector. The prefix starts
                // at a word boundary and can include dots and hyphens.
                let named = c[..i]
                    .iter()
                    .rev()
                    .take_while(|&&ch| M::is_word(ch) || matches!(ch, '.' | '-'))
                    .any(|&ch| M::is_word(ch));
                if !named {
                    continue;
                }
                let p = M::skip_ws(c, e);
                let sep = M::match_lit(c, p, "::")
                    .or_else(|| M::match_lit(c, p, "#"))
                    .or_else(|| M::match_lit(c, p, "."));
                if sep.is_some_and(|after| {
                    c.get(M::skip_ws(c, after))
                        .is_some_and(|ch| M::is_word(*ch))
                }) {
                    return true;
                }
            }
        }
        false
    }

    fn zero_error_at(c: &[char], i: usize) -> bool {
        if (i == 0 || (!M::is_num_prev(c[i - 1]) && !M::is_word(c[i - 1])))
            && (c[i] == '0' || M::match_word(c, i, "zero").is_some())
        {
            let mut p = if c[i] == '0' { i + 1 } else { i + 4 };
            if c[i] == '0' {
                let mut k = M::skip_ws(c, p);
                if matches!(c.get(k), Some('건' | '개')) {
                    k = M::skip_ws(c, k + 1);
                }
                if c.get(k) == Some(&'의') {
                    k = M::skip_ws(c, k + 1);
                }
                if M::match_any_pipe(c, k, KO_ZERO_ERR, false).is_some() {
                    return true;
                }
            }
            for _ in 0..=4 {
                let ws = M::skip_ws(c, p);
                if ws == p {
                    break;
                }
                if M::match_any_pipe(c, ws, M::zero_err_phrases(), true).is_some() {
                    return true;
                }
                let mut t = ws;
                while t < c.len()
                    && (c[t].is_ascii_lowercase()
                        || c[t].is_ascii_digit()
                        || matches!(c[t], '_' | '/' | '-'))
                {
                    t += 1;
                }
                if t == ws {
                    break;
                }
                p = t;
            }
        }
        if let Some(e) = M::match_any_pipe(c, i, KO_ZERO_ERR, false) {
            let mut p = M::skip_ws(c, e);
            if matches!(c.get(p), Some(':' | '=')) {
                p = M::skip_ws(c, p + 1);
            }
            if c.get(p) == Some(&'0') && !c.get(p + 1).is_some_and(|ch| ch.is_ascii_digit()) {
                return true;
            }
        }
        if i == 0 || !M::is_word(c[i - 1]) {
            if let Some(e) = M::match_any_pipe(
                c,
                i,
                "failed|errors|error|failures|failure|findings|finding",
                true,
            ) {
                let mut p = M::skip_ws(c, e);
                let sep = matches!(c.get(p), Some(':' | '='));
                if sep {
                    p = M::skip_ws(c, p + 1);
                }
                if c.get(p) == Some(&'[') && c.get(M::skip_ws(c, p + 1)) == Some(&']') {
                    return true;
                }
                if sep
                    && M::match_word(c, p, "0").is_some()
                    && M::match_word(c, i, "failed").is_none()
                {
                    return true;
                }
            }
        }
        false
    }

    fn count_or_ok_at(c: &[char], i: usize) -> bool {
        if c[i].is_ascii_digit() && c[i] != '0' && (i == 0 || !M::is_path_ch(c[i - 1])) {
            if let Some((end, _)) = M::read_digits(c, i) {
                let ws = M::skip_ws(c, end);
                if matches!(c.get(ws), Some('개' | '건')) || (ws > end && M::match_adj_unit(c, ws))
                {
                    return true;
                }
            }
        }
        if i == 0 || !M::is_word(c[i - 1]) {
            if let Some(e) = M::match_any_pipe(
                c,
                i,
                "tests|test|cases|case|specs|spec|checks|check|assertions|assertion",
                true,
            ) {
                let p = M::skip_ws(c, e);
                if matches!(c.get(p), Some(':' | '=')) {
                    if let Some((de, d)) = M::read_digits(c, M::skip_ws(c, p + 1)) {
                        if !d.starts_with('0') && (de == c.len() || !M::is_word(c[de])) {
                            return true;
                        }
                    }
                }
            }
            if let Some(e) = M::match_lit(c, i, "ok") {
                let mut p = M::skip_ws(c, e);
                if c.get(p) == Some(&'(') {
                    p = M::skip_ws(c, p + 1);
                }
                if c.get(p).is_some_and(|ch| ch.is_ascii_digit() && *ch != '0') {
                    return true;
                }
            }
        }
        false
    }

    fn path_exec_pass_at(c: &[char], i: usize) -> bool {
        let exec = M::match_lit(c, i, "./").or_else(|| {
            M::match_any_pipe(
                c,
                i,
                "python3|python|node|deno|bun|bash|sh|zsh|ruby|perl|php|pwsh",
                true,
            )
            .filter(|&e| M::skip_ws(c, e) > e)
            .map(|e| M::skip_ws(c, e))
        });
        let Some(mut p) = exec else { return false };
        let mut filename = None;
        while p < c.len() && M::is_path_ch(c[p]) {
            if c[p] == '/' {
                filename = Some(p + 1);
            } else if c[p] == '.' && filename.is_some_and(|start| start < p) {
                if let Some(end) =
                    M::match_any_pipe(c, p + 1, "py|mjs|cjs|js|ts|sh|bash|zsh|rb|pl|php", false)
                {
                    if Self::pass_after_path(c, end) {
                        return true;
                    }
                }
            }
            p += 1;
        }
        false
    }

    fn pass_after_path(c: &[char], p: usize) -> bool {
        // Arguments require whitespace. An immediate colon or arrow may
        // introduce a verdict but not arbitrary text.
        let mut q = M::skip_ws(c, p);
        let accepts_args = q > p;
        while q < c.len() {
            let token = M::skip_ws(c, q);
            let mut r = token;
            if let Some(arrow) = M::match_lit(c, r, "->").or_else(|| M::match_lit(c, r, ":")) {
                r = M::skip_ws(c, arrow);
            }
            if M::match_pass_word(c, r) {
                return true;
            }
            // Whitespace may cross a line at either end of the argument list,
            // but an argument cannot continue on a new line.
            if !accepts_args
                || token == c.len()
                || c[q..token].contains(&'\n')
                || matches!(c[token], ';' | ',')
            {
                break;
            }
            q = token + 1;
        }
        false
    }
}

#[cfg(test)]
mod tests {
    use super::ResultMatcher as R;

    #[test]
    fn zero_counts_and_script_paths() {
        let result = |s: &str| R::has_result(&s.chars().collect::<Vec<_>>());
        for input in [
            "검증 0건 오류",
            "0개의오류",
            "0오류",
            "0 의실패",
            "zero console errors",
            "./tools/check.py passed",
            "node tools/check.js passed",
            "node tools/check.js->ok",
            "node tools/check.js\npassed",
            "node tools/check.js\n--flag passed",
            "node tools/check.js --flag\n-> ok",
            "ok1",
        ] {
            assert!(result(input), "{input}");
        }
        for input in [
            "v0건 오류",
            "-0건 오류",
            "0건 경치",
            "0errors",
            "0.0건 오류",
            "./check.py passed",
            "node tools/check.js! passed",
            "node tools/.js passed",
            "node tools/check.js --flag\nother passed",
            "node tools/check.js --flag; passed",
            "node tools/check.js --flag, passed",
            "book1",
            "ok0",
        ] {
            assert!(!result(input), "{input}");
        }
    }

    #[test]
    fn named_runner_boundaries() {
        let runner = |s: &str| R::has_runner(&s.chars().collect::<Vec<_>>());
        for input in [
            "featuretest::case",
            "widgetspec#name",
            "my_test.py",
            "test.py",
            "pkg/test_a",
            "./test_a",
            "test_unit.py.bak",
        ] {
            assert!(runner(input), "{input}");
        }
        for input in [
            "test::case",
            "spec#foo",
            "...test::case",
            "//test_a",
            "test.unknown",
            "spec.bar",
        ] {
            assert!(!runner(input), "{input}");
        }
    }
}
