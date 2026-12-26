//! owner: Pure cross-run transfer validation and aware RFC3339 timestamp validation for HookTransferCancelPolicy.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: hook_transfer_cancel_policy and hook lifecycle parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Map, Value};

pub(super) struct HookTransferValidatePolicy;

impl HookTransferValidatePolicy {
    pub(super) fn validate_transfer_checks(obj: &Map<String, Value>) -> Option<Value> {
        let p = obj.get("paths")?.as_object()?;
        let g = obj.get("git")?.as_object()?;
        let src = obj.get("source_run")?.as_object()?;
        let rep = obj.get("replacement_run")?.as_object()?;
        let sess = obj.get("session")?.as_object()?;
        let b = |m: &Map<String, Value>, k: &str| m.get(k)?.as_bool();
        let mut failures: Vec<&'static str> = Vec::new();
        if !b(p, "source_project_matches")? {
            failures.push("source evidence does not belong to --project");
        }
        if !b(p, "source_rules_matches")? {
            failures.push("source evidence does not use --rules");
        }
        if !b(p, "replacement_rules_matches")? {
            failures.push("replacement evidence does not use the same rules root");
        }
        if b(p, "same_evidence")? {
            failures.push("replacement evidence must name a different run");
        }
        if !b(g, "source_is_checkout")? {
            failures.push("source project must be a Git checkout");
        }
        if !b(g, "replacement_is_checkout")? {
            failures.push("replacement project must be a Git checkout");
        }
        if b(p, "same_project")? {
            failures.push("replacement must run in a different checkout of the same repository");
        }
        if !b(g, "same_common_dir")? {
            failures.push("source and replacement must share one Git common directory");
        }
        if !b(g, "git_status_ok")? {
            failures.push("source checkout Git status could not be verified");
        } else if b(g, "git_status_dirty")? {
            failures.push("source checkout has tracked or untracked changes");
        }
        let src_reg = b(src, "registered")?;
        if !src_reg {
            failures.push("source run is not registered for its evidence");
        } else if !b(src, "cancellable")? {
            failures.push("source run is already terminal or not cancellable");
        } else if !b(src, "owned")? {
            failures.push("source run is not owned by the current runtime session");
        }
        let rep_reg = b(rep, "registered")?;
        if !rep_reg {
            failures.push("replacement run is not registered for its evidence");
        } else if !b(rep, "completed")? {
            failures.push("replacement run has not completed successfully");
        }
        if src_reg && rep_reg {
            let src_fp = src.get("request_fingerprint")?.as_str()?;
            let rep_fp = rep.get("request_fingerprint")?.as_str()?;
            if src_fp.is_empty() {
                failures.push("source request fingerprint is missing");
            }
            if src_fp != rep_fp {
                failures.push("source and replacement requests do not match");
            }
            if src.get("command")?.as_str()? != rep.get("command")?.as_str()? {
                failures.push("source and replacement workflow routes do not match");
            }
        }
        if !b(sess, "source_present")? {
            failures.push("source runtime session is missing");
        } else if !b(sess, "same_session")? {
            failures.push("source and replacement runtime sessions do not match");
        }
        Some(json!({"failures": failures}))
    }

    pub(super) fn is_aware_iso_timestamp(s: &str) -> bool {
        let b = s.as_bytes();
        if b.len() < 20
            || b[4] != b'-'
            || b[7] != b'-'
            || !matches!(b[10], b'T' | b' ')
            || b[13] != b':'
            || b[16] != b':'
        {
            return false;
        }
        let digits_ok = [0, 1, 2, 3, 5, 6, 8, 9, 11, 12, 14, 15, 17, 18]
            .iter()
            .all(|&i| b[i].is_ascii_digit());
        if !digits_ok {
            return false;
        }
        let (Ok(mon), Ok(day), Ok(hr), Ok(min), Ok(sec)) = (
            s[5..7].parse::<u8>(),
            s[8..10].parse::<u8>(),
            s[11..13].parse::<u8>(),
            s[14..16].parse::<u8>(),
            s[17..19].parse::<u8>(),
        ) else {
            return false;
        };
        let max_day = match mon {
            1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
            4 | 6 | 9 | 11 => 30,
            2 => 28,
            _ => return false,
        };
        if !(1..=max_day).contains(&day) || hr > 23 || min > 59 || sec > 59 {
            return false;
        }
        let mut idx = 19;
        if idx < b.len() && b[idx] == b'.' {
            idx += 1;
            let start = idx;
            while idx < b.len() && b[idx].is_ascii_digit() {
                idx += 1;
            }
            if idx == start || idx - start > 6 {
                return false;
            }
        }
        let tz = &b[idx..];
        if tz == b"Z" {
            return true;
        }
        tz.len() == 6
            && matches!(tz[0], b'+' | b'-')
            && tz[3] == b':'
            && tz[1].is_ascii_digit()
            && tz[2].is_ascii_digit()
            && tz[4].is_ascii_digit()
            && tz[5].is_ascii_digit()
            && &s[idx + 1..idx + 3] <= "23"
            && &s[idx + 4..idx + 6] <= "59"
    }
}
