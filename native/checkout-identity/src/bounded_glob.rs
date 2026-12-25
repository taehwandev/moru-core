//! owner: the closed Python fnmatchcase subset shared by native path policies.
//! allowed imports: standard library only.
//! forbidden imports: filesystem, path normalization, policy decisions and approval logic.
//! callers/tests: review_structure_path_policy and scope_firewall_verdicts, with their module tests.
//! verification: supported classes match Python; callers must decline every unsupported pattern.

pub(super) struct BoundedGlob;

impl BoundedGlob {
    // Limit classes to short literal sets or one ascending range. Let Python handle
    // ambiguous hyphens, escaped characters, nested brackets and malformed classes.
    pub(super) fn supported(pattern: &str) -> bool {
        pattern.split('[').skip(1).all(|part| {
            let Some((class, _)) = part.split_once(']') else {
                return false;
            };
            let literal = |b: &u8| b.is_ascii_alphanumeric() || *b == b'_';
            match class.strip_prefix('!').unwrap_or(class).as_bytes() {
                [lo, b'-', hi] => literal(lo) && literal(hi) && lo <= hi,
                set => (1..=64).contains(&set.len()) && set.iter().all(literal),
            }
        })
    }

    /// Only meaningful for a supported pattern.
    pub(super) fn matches(text: &str, pattern: &str) -> bool {
        let (t, p): (Vec<char>, Vec<char>) = (text.chars().collect(), pattern.chars().collect());
        let (mut ti, mut pi, mut star_pi, mut star_ti) = (0usize, 0usize, None, 0usize);
        while ti < t.len() {
            let width = match p.get(pi).copied() {
                Some('[') => {
                    let Some(end) = p[pi..].iter().position(|&c| c == ']') else {
                        return false;
                    };
                    let set = &p[pi + 1..pi + end];
                    let members = set.strip_prefix(&['!']).unwrap_or(set);
                    let hit = match members {
                        [lo, '-', hi] => *lo <= t[ti] && t[ti] <= *hi,
                        _ => members.contains(&t[ti]),
                    };
                    if hit != set.starts_with(&['!']) {
                        end + 1
                    } else {
                        0
                    }
                }
                Some('?') => 1,
                Some(ch) if ch != '*' && ch == t[ti] => 1,
                _ => 0,
            };
            if width > 0 {
                ti += 1;
                pi += width;
            } else if pi < p.len() && p[pi] == '*' {
                star_pi = Some(pi);
                star_ti = ti;
                pi += 1;
            } else if let Some(sp) = star_pi {
                pi = sp + 1;
                star_ti += 1;
                ti = star_ti;
            } else {
                return false;
            }
        }
        while pi < p.len() && p[pi] == '*' {
            pi += 1;
        }
        pi == p.len()
    }
}
