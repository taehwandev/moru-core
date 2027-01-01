//! Owner: negation, failing/zero-run, and ratio matchers for finish test-gate validation.
//! Allowed imports: std and PythonText.
//! Forbidden imports: filesystem, shells, providers, or lifecycle state writes.
//! Callers/tests: finish_test_gate_validator and finish_test_gate_results; test_finish_test_gate_native_callers.
//! Verification: focused Python adapter tests and rustfmt --check.

use crate::python_text::PythonText;

const COUNT_ADJ: &str = "captured|sampled|exact|unit|integration|regression|smoke|e2e|visual|automated|manual|passing|passed|verified|total|changed|exported";
const COUNT_UNIT: &str = "tests|test|cases|case|specs|spec|scenarios|scenario|checks|check|assertions|assertion|suites|suite|examples|example|frames|frame|stills|still|screenshots|screenshot|shots|shot|captures|capture|renders|render|clips|clip|animations|animation|pages|page|screens|screen|routes|route|views|view|endpoints|endpoint|files|file|modules|module|targets|target|findings|finding(s)|finding";
const ZERO_ERR: &str = "errors|error|failures|failure|failed|findings|finding(s)|finding|violations|violation|regressions|regression|crashes|crash|exceptions|exception|warnings|warning";
const KO_FAIL: &str = "오류|에러|실패|결함|크래시";

pub(super) struct NegationMatcher;

impl NegationMatcher {
    pub(super) fn zero_err_phrases() -> &'static str {
        ZERO_ERR
    }
    pub(super) fn is_word(c: char) -> bool {
        PythonText::word(c)
    }
    pub(super) fn is_path_ch(c: char) -> bool {
        Self::is_word(c) || matches!(c, '.' | '/' | '-')
    }
    pub(super) fn is_num_prev(c: char) -> bool {
        c.is_ascii_digit() || matches!(c, '.' | '-')
    }
    pub(super) fn skip_ws(c: &[char], mut i: usize) -> usize {
        while i < c.len() && PythonText::whitespace(c[i]) {
            i += 1;
        }
        i
    }
    pub(super) fn match_lit(c: &[char], i: usize, s: &str) -> Option<usize> {
        let mut p = i;
        for ch in s.chars() {
            if c.get(p).copied() != Some(ch) {
                return None;
            }
            p += 1;
        }
        Some(p)
    }
    pub(super) fn match_word(c: &[char], i: usize, s: &str) -> Option<usize> {
        if i > 0 && Self::is_word(c[i - 1]) {
            return None;
        }
        let end = Self::match_lit(c, i, s)?;
        (end == c.len() || !Self::is_word(c[end])).then_some(end)
    }
    pub(super) fn match_any_pipe(
        c: &[char],
        i: usize,
        pipe: &str,
        word_end: bool,
    ) -> Option<usize> {
        pipe.split('|').find_map(|tok| {
            let end = Self::match_lit(c, i, tok)?;
            (!word_end || end == c.len() || !Self::is_word(c[end])).then_some(end)
        })
    }
    pub(super) fn read_digits(c: &[char], i: usize) -> Option<(usize, String)> {
        let mut p = i;
        while p < c.len() && c[p].is_ascii_digit() {
            p += 1;
        }
        (p > i).then(|| (p, c[i..p].iter().collect()))
    }
    pub(super) fn match_adj_unit(c: &[char], mut p: usize) -> bool {
        for _ in 0..2 {
            let ws = Self::skip_ws(c, p);
            if let Some(after) = Self::match_any_pipe(c, ws, COUNT_ADJ, true) {
                let after_ws = Self::skip_ws(c, after);
                if after_ws > after {
                    p = after_ws;
                    continue;
                }
            }
            break;
        }
        Self::match_any_pipe(c, p, COUNT_UNIT, true).is_some()
    }
    pub(super) fn match_pass_word(c: &[char], p: usize) -> bool {
        (p == 0 || !Self::is_word(c[p - 1]))
            && Self::match_any_pipe(c, p, "passed|pass|ok|succeeded", true).is_some()
            || Self::match_any_pipe(c, p, "통과|성공", false).is_some()
    }
    pub(super) fn match_exit_val(c: &[char], i: usize, want_zero: bool) -> bool {
        let prefixes = ["exit", "returncode", "return", "status", "rc"];
        let Some(mut p) = prefixes.iter().find_map(|w| Self::match_lit(c, i, w)) else {
            return false;
        };
        p = Self::skip_ws(c, p);
        if let Some(e) = Self::match_lit(c, p, "code").or_else(|| Self::match_lit(c, p, "status")) {
            p = Self::skip_ws(c, e);
        }
        if matches!(c.get(p), Some(':' | '=')) {
            p = Self::skip_ws(c, p + 1);
        }
        let Some((end, d)) = Self::read_digits(c, p) else {
            return false;
        };
        (end == c.len() || !Self::is_word(c[end]))
            && if want_zero {
                d == "0"
            } else {
                !d.starts_with('0')
            }
    }
    pub(super) fn ratio_verdict(c: &[char]) -> (bool, bool) {
        let (mut ok, mut fail, mut i) = (false, false, 0);
        while i < c.len() {
            let Some((ne, rn)) = (c[i].is_ascii_digit() && (i == 0 || !Self::is_path_ch(c[i - 1])))
                .then(|| Self::read_digits(c, i))
                .flatten()
            else {
                i += 1;
                continue;
            };
            let sl = Self::skip_ws(c, ne);
            let Some((de, rd)) = (c.get(sl) == Some(&'/'))
                .then(|| Self::read_digits(c, Self::skip_ws(c, sl + 1)))
                .flatten()
            else {
                i += 1;
                continue;
            };
            if de < c.len() && Self::is_path_ch(c[de]) {
                i += 1;
                continue;
            }
            // The denominator has no leading zero here when compared.
            // Compare decimal magnitudes without machine integer overflow.
            let num = rn.trim_start_matches('0');
            if num.is_empty() {
                fail = true;
            } else if !rd.starts_with('0') {
                let aws = Self::skip_ws(c, de);
                let unit_after = aws > de && Self::match_adj_unit(c, aws);
                let mut bs = i;
                while bs > 0 && PythonText::whitespace(c[bs - 1]) {
                    bs -= 1;
                }
                let unit_before = bs < i
                    && COUNT_UNIT.split('|').any(|u| {
                        let ul = u.chars().count();
                        // Only the left boundary is required before the ratio.
                        bs >= ul
                            && (bs == ul || !Self::is_word(c[bs - ul - 1]))
                            && Self::match_lit(c, bs - ul, u) == Some(bs)
                    });
                if unit_after || (unit_before && aws > de && Self::match_pass_word(c, aws)) {
                    if num == rd.as_str() {
                        ok = true;
                    } else if (num.len(), num) < (rd.len(), rd.as_str()) {
                        fail = true;
                    }
                }
            }
            i = de;
        }
        (ok, fail)
    }
    pub(super) fn has_hard_neg(c: &[char]) -> bool {
        let pairs = [("nothing", "ran"), ("not", "loaded"), ("didn't", "run")];
        (0..c.len()).any(|i| {
            Self::match_word(c, i, "never").is_some()
                || pairs.iter().any(|&(a, b)| {
                    Self::match_word(c, i, a).is_some_and(|e| {
                        let n = Self::skip_ws(c, e);
                        n > e && Self::match_word(c, n, b).is_some()
                    })
                })
                || Self::match_word(c, i, "did").is_some_and(|e1| {
                    let n1 = Self::skip_ws(c, e1);
                    n1 > e1
                        && Self::match_word(c, n1, "not").is_some_and(|e2| {
                            let n2 = Self::skip_ws(c, e2);
                            n2 > e2 && Self::match_word(c, n2, "run").is_some()
                        })
                })
        })
    }
    pub(super) fn has_negation(c: &[char]) -> bool {
        Self::has_hard_neg(c)
            || (0..c.len()).any(|i| {
                Self::match_word(c, i, "skipped").is_some()
                    && !(i >= 2
                        && PythonText::whitespace(c[i - 1])
                        && c[i - 2] == '0'
                        && (i == 2 || !Self::is_word(c[i - 3])))
            })
    }
    /// A verdict at the start, after a new clause, or after `result` decides the
    /// record. Mirrors `_TEST_FAIL_VERDICT_RE`.
    pub(super) fn has_fail_verdict(c: &[char]) -> bool {
        (0..c.len()).any(|i| {
            ((i == 0 || matches!(c[i - 1], ';' | '\n')) && Self::verdict_at(c, i))
                || Self::match_word(c, i, "result").is_some_and(|e| {
                    let p = Self::skip_ws(c, e);
                    matches!(c.get(p), Some(':' | '=')) && Self::verdict_at(c, p + 1)
                })
        })
    }
    fn verdict_at(c: &[char], mut p: usize) -> bool {
        while c.get(p).is_some_and(|&ch| {
            PythonText::whitespace(ch)
                || matches!(ch, '*' | '_' | '`' | '\'' | '"' | '[' | '🐱' | '🔴')
        }) {
            p += 1;
        }
        // Only a bare "suite" subject: free words would admit "previous suite FAIL".
        if let Some(e) = Self::match_lit(c, p, "suite") {
            if c.get(e).is_some_and(|&ch| PythonText::whitespace(ch)) {
                p = Self::skip_ws(c, e);
            }
        }
        let Some(end) = Self::match_any_pipe(c, p, "failed|fail|실패", false) else {
            return false;
        };
        let q = Self::skip_ws(c, end);
        let separated = match c.get(q) {
            None => true,
            Some('-') => c.get(q + 1).is_some_and(|&ch| PythonText::whitespace(ch)),
            Some(&ch) => matches!(
                ch,
                ':' | '(' | '[' | ']' | '—' | '–' | '!' | ';' | ',' | '.' | '1'..='9'
            ),
        };
        let mut n = q;
        if matches!(c.get(n), Some(':' | '(')) {
            n = Self::skip_ws(c, n + 1);
        }
        // A zero that opens "0 failed" belongs to that phrase, not to this label.
        let after = Self::skip_ws(c, n + 1);
        let zero = c.get(n) == Some(&'0')
            && !c.get(n + 1).is_some_and(char::is_ascii_digit)
            && !(after > n + 1
                && Self::match_any_pipe(c, after, "failed|failures|failure|errors|error", true)
                    .is_some());
        let empty = c.get(n) == Some(&'[') && c.get(Self::skip_ws(c, n + 1)) == Some(&']');
        let none = Self::match_lit(c, n, "none")
            .is_some_and(|e| !c.get(e).is_some_and(|&ch| Self::is_word(ch)));
        separated && !zero && !empty && !none && c.get(n) != Some(&'없')
    }
    pub(super) fn has_failing_or_zero(c: &[char]) -> bool {
        (0..c.len()).any(|i| {
            Self::match_exit_val(c, i, false)
                || Self::labeled_nonzero(c, i, "failures|failure|failed|errors|error")
                || Self::numeric_fail_or_zero(c, i)
                || Self::ko_fail_after(c, i)
                || Self::zero_run_or_labeled_zero(c, i)
        })
    }
    fn labeled_nonzero(c: &[char], i: usize, pipe: &str) -> bool {
        if i > 0 && Self::is_word(c[i - 1]) {
            return false;
        }
        let Some(e) = Self::match_any_pipe(c, i, pipe, true) else {
            return false;
        };
        let p = Self::skip_ws(c, e);
        if !matches!(c.get(p), Some(':' | '=')) {
            return false;
        }
        let Some((de, d)) = Self::read_digits(c, Self::skip_ws(c, p + 1)) else {
            return false;
        };
        !d.starts_with('0') && (de == c.len() || !Self::is_word(c[de]))
    }
    fn numeric_fail_or_zero(c: &[char], i: usize) -> bool {
        if !c[i].is_ascii_digit()
            || (i > 0 && (Self::is_num_prev(c[i - 1]) || Self::is_word(c[i - 1])))
        {
            return false;
        }
        let Some((end, d)) = Self::read_digits(c, i) else {
            return false;
        };
        let ws = Self::skip_ws(c, end);
        if !d.starts_with('0') {
            let en = ws > end
                && Self::match_any_pipe(c, ws, "failures|failure|failed|errors|error", true)
                    .is_some();
            let mut k = ws;
            if matches!(c.get(k), Some('건' | '개')) {
                k = Self::skip_ws(c, k + 1);
            }
            if c.get(k) == Some(&'의') {
                k = Self::skip_ws(c, k + 1);
            }
            return en || Self::match_any_pipe(c, k, KO_FAIL, false).is_some();
        }
        d == "0"
            && ws > end
            && Self::match_any_pipe(
                c,
                ws,
                "tests|test|cases|case|specs|spec|checks|check|assertions|assertion|scenarios|scenario|run|passed|executed",
                true,
            )
            .is_some()
    }
    fn ko_fail_after(c: &[char], i: usize) -> bool {
        let Some(e) = Self::match_any_pipe(c, i, KO_FAIL, false) else {
            return false;
        };
        let mut p = Self::skip_ws(c, e);
        if matches!(c.get(p), Some(':' | '=')) {
            p = Self::skip_ws(c, p + 1);
        }
        let Some((de, d)) = Self::read_digits(c, p) else {
            return false;
        };
        let k = Self::skip_ws(c, de);
        let after = if matches!(c.get(k), Some('건' | '개')) {
            k + 1
        } else {
            de
        };
        !d.starts_with('0') && !c.get(after).is_some_and(|ch| ch.is_ascii_digit())
    }
    fn zero_run_or_labeled_zero(c: &[char], i: usize) -> bool {
        if ["ran", "executed", "run"]
            .iter()
            .find_map(|w| Self::match_word(c, i, w))
            .is_some_and(|e| {
                let ws = Self::skip_ws(c, e);
                ws > e && Self::match_word(c, ws, "0").is_some()
            })
        {
            return true;
        }
        (i == 0 || !Self::is_word(c[i - 1]))
            && Self::match_any_pipe(
                c,
                i,
                "tests|test|cases|case|specs|spec|checks|check|passed",
                true,
            )
            .is_some_and(|e| {
                let p = Self::skip_ws(c, e);
                matches!(c.get(p), Some(':' | '='))
                    && Self::match_word(c, Self::skip_ws(c, p + 1), "0").is_some_and(|ze| {
                        let a = Self::skip_ws(c, ze);
                        !(a > ze && Self::match_any_pipe(c, a, ZERO_ERR, true).is_some())
                    })
            })
    }
}

#[cfg(test)]
mod tests {
    use super::NegationMatcher as M;

    #[test]
    fn declared_verdicts_outrank_zero_counts() {
        let verdict = |text: &str| M::has_fail_verdict(&text.chars().collect::<Vec<_>>());
        for line in [
            "fail: 10170 tests 0 failed",
            "check; result: fail: 0 failed elsewhere",
            "result=failed (see log), 0 errors",
            "12 tests; fail: module b",
            "3 tests\nfailed: module_a",
            "result: 🐱🔴 fail",
            "result: fail 3 suites",
            "result: 실패: 3.14",
            "result: suite fail: module b; 12 tests 0 failed",
            "12 tests 0 failed; suite failed (module b)",
        ] {
            assert!(verdict(line), "{line}");
        }
        for line in [
            "result: 12 tests passed",
            "12 tests; failed: 0",
            "12 tests; failed []",
            "result: failed=0",
            "result: 실패 0건",
            "12 tests; 실패: 0",
            "12 tests; failures: none",
            "result: fail-closed cases passed",
            "result: suite failed: 0",
            "result: suite fail-closed cases passed",
            "result: suite failures: none",
            "result: previous suite fail: module b; rerun 12 tests passed",
            "result: rejects 'suite fail: module b'; 12 tests passed",
            "test/check run: tests/test_suite_fail.py; result: 12 tests passed",
        ] {
            assert!(!verdict(line), "{line}");
        }
    }

    #[test]
    fn python_failure_boundaries() {
        let failing = |text: &str| M::has_failing_or_zero(&text.chars().collect::<Vec<_>>());
        for line in [
            "1건의실패",
            "2개의 오류",
            "1의결함",
            "1\u{1c}failed",
            "exit\u{1f}1",
        ] {
            assert!(failing(line), "{line}");
        }
        for line in ["0건의실패", "-1건의실패", "v1의오류", "exit 0"] {
            assert!(!failing(line), "{line}");
        }
    }

    #[test]
    fn ratio_comparison_keeps_decimal_magnitude() {
        let ratio = |text: &str| M::ratio_verdict(&text.chars().collect::<Vec<_>>());
        let big = "9".repeat(640);
        let smaller = format!("{}8", "9".repeat(639));
        assert_eq!(ratio(&format!("{big}/{big} tests")), (true, false));
        assert_eq!(ratio(&format!("{smaller}/{big} tests")), (false, true));
        assert_eq!(ratio(&format!("{big}/1 tests")), (false, false));
        assert_eq!(ratio(&format!("{big}/{big} seconds")), (false, false));
        assert_eq!(ratio("0002/2 tests"), (true, false));
        assert_eq!(ratio("2/02 tests"), (false, false));
        assert_eq!(ratio("000/00"), (false, true));
        assert_eq!(ratio("2/2 tests 1/3 tests"), (true, true));
    }

    #[test]
    fn ratio_unit_before_requires_only_a_left_word_boundary() {
        let ratio = |text: &str| M::ratio_verdict(&text.chars().collect::<Vec<_>>());
        assert_eq!(ratio("finding(s) 1/2 passed"), (false, true));
        assert_eq!(ratio("finding(s)\u{1c}2/2 passed"), (true, false));
        assert_eq!(ratio("xfinding(s) 1/2 passed"), (false, false));
        assert_eq!(ratio("finding(s) 1/2 seconds"), (false, false));
    }
}
