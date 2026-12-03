//! owner: scoped review binding hashing.
//! allowed imports: JSON and SHA-256.
//! forbidden imports: Git, filesystem, subprocesses, admission and attestation.
//! callers/tests: agent_review_scope_inputs.py via the review-packet probe.
//! verification: canonical byte hashing and unsupported payload fixtures.

use serde_json::{json, Value};
use sha2::{Digest, Sha256};

pub(crate) fn project(input: Value) -> Option<Value> {
    let canonical = input.get("canonical")?.as_str()?;
    if canonical.is_empty() || canonical.len() > 128 * 1024 || !canonical.is_ascii() {
        return None;
    }
    Some(json!({"sha256": format!("{:x}", Sha256::digest(canonical.as_bytes()))}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hashes_verbatim_ascii() {
        assert_eq!(
            project(json!({"canonical": "{}"})),
            Some(
                json!({"sha256": "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a"})
            )
        );
        assert_eq!(project(json!({"canonical": "é"})), None);
        assert_eq!(
            project(json!({"canonical": "a".repeat(128 * 1024 + 1)})),
            None
        );
    }
}
