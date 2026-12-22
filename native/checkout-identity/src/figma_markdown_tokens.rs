//! owner: Figma handoff named and referenced design-token Markdown sections;
//! allowed imports: Python JSON; forbidden imports: I/O and provider APIs;
//! callers/tests: bundle preparation and offline token rendering fixtures;
//! verification: ordered token rows and reference parity.
use crate::python_json::{Number, PythonJson, Value};

fn s(v: &Value) -> String {
    PythonJson::string(v)
}
fn field(v: &Value, k: &str) -> String {
    v.get(k).map(s).unwrap_or_default()
}
fn yes<'a>(v: &'a Value, k: &str) -> Option<&'a Value> {
    v.get(k).filter(|x| PythonJson::truthy(x))
}
fn arr<'a>(v: &'a Value, k: &str) -> Option<&'a [Value]> {
    match v.get(k) {
        None => Some(&[]),
        Some(x) => Some(x.as_array()?.as_slice()),
    }
}
fn obj<'a>(v: &'a Value, k: &str) -> Option<&'a Value> {
    let x = &v[k];
    (v.get(k).is_none() || x.is_object()).then_some(x)
}
fn section(lines: &mut Vec<String>, title: &str, rows: Vec<String>) {
    lines.extend([String::new(), format!("## {title}"), String::new()]);
    if rows.is_empty() {
        lines.push("- None".into())
    } else {
        lines.extend(rows)
    }
}
fn gradient(v: &Value) -> Option<String> {
    v.as_object()?;
    let stops = arr(v, "stops")?
        .iter()
        .map(|x| {
            x.as_object()?;
            Some(format!(
                "{}@{}",
                yes(x, "hex").map(s).unwrap_or_else(|| "?".into()),
                s(&x["position"])
            ))
        })
        .collect::<Option<Vec<_>>>()?
        .join(" -> ");
    let handles = arr(v, "handlePositions")?
        .iter()
        .map(|x| {
            x.as_object()?;
            Some(format!("{},{}", s(&x["x"]), s(&x["y"])))
        })
        .collect::<Option<Vec<_>>>()?
        .join(" -> ");
    let kind = field(v, "type");
    if stops.is_empty() {
        return Some(kind);
    }
    let mut details = String::new();
    if !matches!(&v["angleDegrees"], Value::Null) {
        details = format!(" angle={}deg", s(&v["angleDegrees"]))
    }
    if !handles.is_empty() {
        details.push_str(&format!(" handles={handles}"))
    }
    Some(format!("{kind}({stops}{details})"))
}
fn colors(v: &Value, remote: bool) -> Option<String> {
    let mut values: Vec<_> = arr(v, "hexValues")?
        .iter()
        .map(|x| format!("`{}`", s(x)))
        .collect();
    for g in arr(v, "gradientValues")? {
        values.push(gradient(g)?)
    }
    if remote && values.is_empty() {
        if let Some(x) = yes(v, "hex") {
            values.push(format!("`{}`", s(x)))
        }
    }
    if remote && values.is_empty() {
        if let Some(x) = yes(v, "gradient") {
            values.push(gradient(x)?)
        }
    }
    Some(if values.is_empty() {
        " (color details unavailable)".into()
    } else {
        format!(" {}", values.join(" "))
    })
}
fn text_style(v: &Value) -> Option<String> {
    v.as_object()?;
    let Some(family) = yes(v, "fontFamily").or_else(|| yes(v, "fontPostScriptName")) else {
        return Some(" (font information unavailable)".into());
    };
    let (height, unit) = if !matches!(&v["lineHeightPx"], Value::Null) {
        (&v["lineHeightPx"], field(v, "lineHeightUnit"))
    } else if !matches!(&v["lineHeightPercentFontSize"], Value::Null) {
        (&v["lineHeightPercentFontSize"], "FONT_SIZE_%".into())
    } else if !matches!(&v["lineHeightPercent"], Value::Null) {
        (&v["lineHeightPercent"], "PERCENT".into())
    } else {
        (&Value::Null, field(v, "lineHeightUnit"))
    };
    let spacing = if matches!(&v["letterSpacing"], Value::Null) {
        String::new()
    } else {
        format!(
            " ls={}({})",
            s(&v["letterSpacing"]),
            field(v, "letterSpacingUnit")
        )
    };
    Some(format!(
        " {} {} {}px lh={}({unit}){spacing}",
        s(family),
        s(&v["fontWeight"]),
        s(&v["fontSize"]),
        s(height)
    ))
}
fn effects(v: &Value) -> Option<String> {
    let mut values = Vec::new();
    for e in arr(v, "effects")? {
        e.as_object()?;
        let kind = field(e, "type");
        let radius = s(&e["radius"]);
        let details = if matches!(kind.as_str(), "DROP_SHADOW" | "INNER_SHADOW") {
            format!(
                "{} offset={},{} r={radius}",
                yes(e, "color").map(s).unwrap_or_else(|| "?".into()),
                s(&e["offsetX"]),
                s(&e["offsetY"])
            )
        } else {
            format!("r={radius}")
        };
        values.push(format!("{kind}({details})"));
    }
    Some(if values.is_empty() {
        " (no details)".into()
    } else {
        format!(" {}", values.join(" "))
    })
}
fn detail(style: &Value, key: &str, remote: bool) -> Option<String> {
    match key {
        "colorStyles" => colors(style, remote),
        "textStyles" => text_style(style),
        _ => effects(style),
    }
}

fn grouped(
    styles: &[Value],
    key: &str,
    remote: bool,
    packet: &Value,
    remaining: &mut usize,
) -> Option<Vec<String>> {
    let [order, names, suffixes] = packet.as_array()?.as_slice() else {
        return None;
    };
    let (order, names, suffixes) = (order.as_array()?, names.as_array()?, suffixes.as_array()?);
    if order.len() <= styles.len() || order.len() != names.len() || order.len() != suffixes.len() {
        return None;
    }
    let mut details = Vec::new();
    let mut result = Vec::with_capacity(order.len());
    for ((slot, name), suffix) in order.iter().zip(names).zip(suffixes) {
        let Value::Number(Number::Integer(slot)) = slot else {
            return None;
        };
        let i = slot.parse::<usize>().ok()?;
        if i == details.len() {
            let style = styles.get(i)?;
            if !style.is_object()
                || ["name", "remote", "description"]
                    .iter()
                    .any(|k| style.get(k).is_some())
            {
                return None;
            }
            details.push(detail(style, key, remote)?);
        }
        let tail = match (remote, suffix) {
            (true, Value::Bool(true)) => " [remote]".to_owned(),
            (true, Value::Bool(false)) => String::new(),
            (false, Value::String(text)) if text.is_empty() => String::new(),
            (false, Value::String(text)) => format!(" — {text}"),
            _ => return None,
        };
        let name = name.as_str()?;
        let value = details.get(i)?;
        *remaining = remaining.checked_sub(4 + name.len() + value.len() + tail.len())?;
        result.push(format!("- `{name}`{value}{tail}"));
    }
    (details.len() == styles.len()).then_some(result)
}

fn rows(
    data: &Value,
    key: &str,
    remote: bool,
    packet: Option<&Value>,
    remaining: &mut usize,
) -> Option<Vec<String>> {
    if let Some(spec) = packet.filter(|p| !matches!(p, Value::Null)) {
        return grouped(arr(data, key)?, key, remote, spec, remaining);
    }
    let mut rows = Vec::new();
    for style in arr(data, key)? {
        let details = detail(style, key, remote)?;
        let suffix = if remote {
            if yes(style, "remote").is_some() {
                " [remote]".into()
            } else {
                String::new()
            }
        } else if key != "colorStyles" {
            match yes(style, "description") {
                Some(x) => format!(" — {}", x.as_str()?),
                None => String::new(),
            }
        } else {
            yes(style, "description")
                .map(|x| format!(" — {}", s(x)))
                .unwrap_or_default()
        };
        rows.push(format!("- `{}`{details}{suffix}", s(style.get("name")?)));
    }
    Some(rows)
}
fn variable_value(v: &Value) -> String {
    if let Some(x) = yes(v, "hex") {
        return s(x);
    }
    if let Some(x) = yes(v, "alias") {
        let resolved = yes(v, "resolvedHex")
            .map(|x| format!(" = {}", s(x)))
            .unwrap_or_default();
        return format!("-> {}{resolved}", s(yes(v, "aliasName").unwrap_or(x)));
    }
    s(v)
}
fn variables(data: &Value, total: Option<usize>) -> Option<Vec<String>> {
    let mut collections = std::collections::HashMap::new();
    for c in arr(data, "collections")? {
        c.as_object()?;
        let id = match c.get("id") {
            None => "",
            Some(x) => x.as_str()?,
        };
        collections.insert(id, field(c, "name"));
    }
    let vars = arr(data, "variables")?;
    let mut rows = Vec::new();
    for v in vars.iter().take(60) {
        let id = match v.get("collectionId") {
            None => "",
            Some(x) => x.as_str()?,
        };
        let value = match yes(v, "valuesByMode") {
            None => String::new(),
            Some(x) => variable_value(x.as_object()?.iter().next()?.1),
        };
        rows.push(format!(
            "- `{}/{}` ({}) = {value}",
            collections.get(id).map(String::as_str).unwrap_or(""),
            s(v.get("name")?),
            field(v, "resolvedType")
        ));
    }
    let total = total.unwrap_or(vars.len());
    if total > 60 {
        rows.push(format!(
            "- ... and {} more (see raw/variables.json)",
            total - 60
        ))
    }
    Some(rows)
}
#[path = "figma_markdown_candidates.rs"]
mod candidates;
#[path = "figma_markdown_layout.rs"]
mod layout;

pub(super) fn render(
    summary: &Value,
    warnings: &[String],
    variable_total: Option<usize>,
    styles: Option<&Value>,
) -> [(&'static str, Option<Vec<String>>); 3] {
    [
        (
            "markdown_tokens",
            token_lines(summary, variable_total, styles),
        ),
        ("markdown_candidates", candidates::render(summary)),
        ("markdown_layout", layout::render(summary, warnings)),
    ]
}

fn token_lines(
    summary: &Value,
    variable_total: Option<usize>,
    styles: Option<&Value>,
) -> Option<Vec<String>> {
    let mut remaining = 1024usize * 1024;
    let mut groups = match styles {
        None => [].iter(),
        Some(value) => {
            let groups = value.as_array()?;
            if groups.len() != 6 || groups.iter().all(|g| matches!(g, Value::Null)) {
                return None;
            }
            let mut count = 32000usize;
            for group in groups.iter().filter(|g| !matches!(g, Value::Null)) {
                count = count.checked_sub(group.as_array()?.first()?.as_array()?.len())?;
            }
            groups.iter()
        }
    };
    let mut lines = Vec::new();
    let tokens = obj(summary, "designTokens")?;
    for (key, title) in [
        ("colorStyles", "Design Tokens — Color Styles"),
        ("textStyles", "Design Tokens — Text Styles"),
        ("effectStyles", "Design Tokens — Effect Styles"),
    ] {
        section(
            &mut lines,
            title,
            rows(tokens, key, false, groups.next(), &mut remaining)?,
        );
    }
    section(
        &mut lines,
        "Design Tokens — Variables",
        variables(obj(tokens, "variables")?, variable_total)?,
    );
    let refs = obj(summary, "referencedStyles")?;
    for (key, title) in [
        ("colorStyles", "Referenced Color Styles (from node payload)"),
        ("textStyles", "Referenced Text Styles (from node payload)"),
        (
            "effectStyles",
            "Referenced Effect Styles (from node payload)",
        ),
    ] {
        section(
            &mut lines,
            title,
            rows(refs, key, true, groups.next(), &mut remaining)?,
        );
    }
    Some(lines)
}
