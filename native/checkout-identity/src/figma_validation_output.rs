//! owner: Figma validation Markdown and exit status; allowed imports: std, serde_json;
//! forbidden imports: network, filesystem, subprocesses, environment;
//! callers/tests: completion_process, test_figma_validate_policy_native;
//! verification: rustfmt and offline report fixtures.

use serde_json::{json, Value};

pub(super) fn render(payload: &Value) -> Option<Value> {
    let problems = payload.get("problems")?.as_array()?;
    let coverage = payload.get("coverage_lines")?.as_array()?;
    if payload.as_object()?.len() != 2 || coverage.len() != 9 {
        return None;
    }
    let mut report = String::from("# Figma Handoff Validation Report\n\n");
    if problems.is_empty() {
        report.push_str("## ✅ No Schema Violations\n");
    } else {
        report.push_str(&format!("## ❌ Schema Violations ({})\n", problems.len()));
        for problem in problems {
            report.push_str("- ");
            report.push_str(problem.as_str()?);
            report.push('\n');
        }
    }
    report.push_str("\n## Fidelity Coverage\n");
    for line in coverage {
        report.push_str(line.as_str()?);
        report.push('\n');
    }
    Some(json!({"report": report, "exit_code": u8::from(!problems.is_empty())}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ordered_findings_and_invalid_rows() {
        let mut facts = json!({"problems": ["첫", "next"], "coverage_lines": vec!["- row"; 9]});
        let output = render(&facts).unwrap();
        assert_eq!(output["exit_code"], 1);
        assert!(output["report"]
            .as_str()
            .unwrap()
            .contains("(2)\n- 첫\n- next\n\n## Fidelity"));
        facts["problems"] = json!([]);
        assert_eq!(render(&facts).unwrap()["exit_code"], 0);
        facts["coverage_lines"][0] = json!(false);
        assert!(render(&facts).is_none());
    }
}
