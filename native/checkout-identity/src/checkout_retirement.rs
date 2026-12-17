//! owner: local checkout retirement readback; allowed imports: serde_json, std;
//! forbidden imports: Git writes, process control; callers/tests: completion probe, retirement tests;
//! verification: exact path, local ref and locked checkout fixtures.
use serde_json::{json, Value};

pub(super) fn inspect(input: &Value) -> Option<Value> {
    let path = input["path"].as_str()?;
    let branch = input["branch"].as_str()?;
    let listing = input["listing"].as_str()?;
    let refs = input["refs"].as_str()?;
    let exists = input["exists"].as_bool()?;
    if !path.starts_with('/')
        || branch.is_empty()
        || !listing.starts_with("worktree ")
        || !listing.ends_with("\0\0")
    {
        return None;
    }
    let name = format!("refs/heads/{branch}");
    let field = format!("branch {name}");
    let location = format!("worktree {path}");
    let mut state = if exists || refs.lines().any(|line| line == name) {
        "remaining"
    } else {
        "absent"
    };
    for block in listing.split_terminator("\0\0") {
        let mut fields = block.split('\0');
        let here = fields.next()? == location;
        let attached = fields.clone().any(|f| f == field);
        if here || attached {
            if !here
                || !attached
                || !exists
                || state == "attached"
                || fields.any(|f| f.starts_with("locked") || f.starts_with("prunable"))
            {
                return Some(json!({"value": "blocked"}));
            }
            state = "attached";
        }
    }
    Some(json!({"value": state}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn retirement_requires_both_absences() {
        let mut data = json!({"path": "/task", "branch": "topic", "exists": false,
            "listing": "worktree /main\0branch refs/heads/main\0\0", "refs": "refs/heads/topic-old\n"});
        assert_eq!(inspect(&data).unwrap()["value"], "absent");
        data["refs"] = json!("refs/heads/topic\n");
        assert_eq!(inspect(&data).unwrap()["value"], "remaining");
        data["exists"] = json!(true);
        data["listing"] = json!("worktree /task\0branch refs/heads/topic\0\0");
        assert_eq!(inspect(&data).unwrap()["value"], "attached");
        data["listing"] = json!("worktree /task\0branch refs/heads/topic\0locked\0\0");
        assert_eq!(inspect(&data).unwrap()["value"], "blocked");
    }
}
