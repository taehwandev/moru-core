//! owner: advisory route Markdown projection.
//! allowed imports: stdlib and JSON. forbidden imports: filesystem, routing, gates, and loaders.
//! callers/tests: workflow_output.py; test_workflow_advisory_echo.py.
//! verification: preserve Unicode, section order, and the final newline.

use serde_json::{json, Value};

fn append(lines: &mut Vec<String>, items: &Value, quoted: bool) -> Option<()> {
    for value in items.as_array()? {
        let item = value.as_str()?;
        lines.push(if quoted {
            format!("- `{item}`")
        } else {
            format!("- {item}")
        });
    }
    Some(())
}

pub(crate) fn project(input: Value) -> Option<Value> {
    let mut lines = input["header"]
        .as_array()?
        .iter()
        .map(|line| line.as_str().map(str::to_owned))
        .collect::<Option<Vec<_>>>()?;
    lines.push("## Read First".into());
    append(&mut lines, &input["docs"], true)?;
    let count = input["reference_count"].as_u64()?;
    if count > 0 {
        let noun = if count == 1 { "doc is" } else { "docs are" };
        lines.push(String::new());
        lines.push(format!(
            "{count} more reference {noun} listed by `moru-hook start`; open them only on demand."
        ));
    }
    if !input["reading"].is_null() {
        let reading = input["reading"].as_array()?;
        let [mode, guidance] = reading.as_slice() else {
            return None;
        };
        lines.push(String::new());
        lines.push(format!("## Reading Scope: {}", mode.as_str()?));
        lines.push(guidance.as_str()?.into());
    }
    lines.push(String::new());
    lines.push("## Gates".into());
    append(&mut lines, &input["gates"], false)?;
    for (field, heading, quoted) in [
        ("notes", "Notes", false),
        ("missing", "Missing Documents", true),
        ("blocking", "Blocking Conditions", false),
    ] {
        if !input[field].is_null() && !input[field].as_array()?.is_empty() {
            lines.push(String::new());
            lines.push(format!("## {heading}"));
            append(&mut lines, &input[field], quoted)?;
        }
    }
    let command = input["command"].as_str()?;
    lines.push(String::new());
    lines.push(format!(
        "The full manifest (hooks, parallel plan, gate ledger) comes from `moru-hook start ... --command {command} --request \"<USER_REQUEST>\"`."
    ));
    lines.push(
        concat!(
            "This suggested command is not a reading queue: reuse unchanged guidance; ",
            "answer read-only lookups directly, and select the actual work route only ",
            "when the request needs it."
        )
        .into(),
    );
    lines.push(input["scope"].as_str()?.into());
    lines.push(String::new());
    Some(json!({"text": lines.join("\n")}))
}
