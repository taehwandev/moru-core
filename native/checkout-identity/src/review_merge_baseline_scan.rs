//! owner: read-only Git merge baseline scan for structural review.
//! allowed imports: capsule worktree Git helper, merge baseline classifier, std path and JSON.
//! forbidden imports: Git mutations, lifecycle writes, policy overrides and arbitrary commands.
//! callers/tests: agent_review_merge_baseline and real merge structure fixtures.
//! verification: MERGE_HEAD check, clean worktree/index requirement and parent equivalence.
use super::{
    capsule_worktree_signature::WorktreeSignature, structure_merge_baseline::StructureMergeBaseline,
};
use serde_json::{json, Value};
use std::path::Path;

const GIT_BOUND: u64 = 4 * 1024 * 1024;

pub(super) struct ReviewMergeBaselineScan;

impl ReviewMergeBaselineScan {
    pub(super) fn scan(payload: &Value) -> Option<Value> {
        let project = payload.get("project")?.as_str()?;
        let root = Path::new(project);
        if !root.is_absolute() || root.canonicalize().ok().as_deref() != Some(root) {
            return None;
        }
        let selected: Vec<&str> = payload
            .get("selected")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        if selected.is_empty() || selected.len() > 4_096 {
            return Some(json!({"inherited": {}}));
        }
        let (merge_out, merge_rc) = WorktreeSignature::git(
            root,
            &["rev-parse", "--verify", "--quiet", "MERGE_HEAD"],
            1024,
        )?;
        let parent = String::from_utf8(merge_out).ok()?;
        let parent = parent.trim();
        if merge_rc != 0
            || !matches!(parent.len(), 40 | 64)
            || !parent
                .bytes()
                .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
        {
            return Some(json!({"inherited": {}}));
        }
        let (_, quiet_rc) = WorktreeSignature::git(root, &["diff", "--quiet"], 64 * 1024)?;
        let (unres_out, unres_rc) =
            WorktreeSignature::git(root, &["ls-files", "-u", "-z"], GIT_BOUND)?;
        if quiet_rc != 0 || unres_rc != 0 || !unres_out.is_empty() {
            return Some(json!({"inherited": {}}));
        }
        let mut refs = Vec::with_capacity(2);
        for refname in ["HEAD", parent] {
            let (changed_out, changed_rc) = WorktreeSignature::git(
                root,
                &[
                    "diff",
                    "--cached",
                    "--relative",
                    "--name-only",
                    "--no-renames",
                    "-z",
                    refname,
                    "--",
                ],
                GIT_BOUND,
            )?;
            let mut ls_args = Vec::with_capacity(6 + selected.len());
            ls_args.extend(["ls-tree", "-r", "--name-only", "-z", refname, "--"]);
            ls_args.extend(selected.iter().copied());
            let (existing_out, existing_rc) = WorktreeSignature::git(root, &ls_args, GIT_BOUND)?;
            if changed_rc != 0 || existing_rc != 0 {
                return Some(json!({"inherited": {}}));
            }
            refs.push(json!([
                String::from_utf8(changed_out).ok()?,
                String::from_utf8(existing_out).ok()?,
            ]));
        }
        let mut result = StructureMergeBaseline::classify(&json!({
            "parent": parent,
            "selected": selected,
            "refs": refs,
        }))?;
        result["path_basis"] = json!("project-relative-v1");
        Some(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn declines_relative_project_path() {
        assert!(ReviewMergeBaselineScan::scan(&json!({
            "project": "relative/path",
            "selected": ["src/a.py"],
        }))
        .is_none());
    }
}
