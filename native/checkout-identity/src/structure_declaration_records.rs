//! owner: final role, visibility and ownership rows from native declaration headers.
//! allowed imports: structural scanners, role rules, Python-compatible text and JSON.
//! forbidden imports: filesystem, Git execution and approval decisions.
//! callers/tests: structural review via the private completion probe and reference parity fixtures.
//! verification: language-specific owner filtering, modifier words and fallback.
use super::{
    structure_brace_declarations::StructureBraceDeclarations,
    structure_declaration_roles::StructureDeclarationRoles,
    structure_go_declarations::StructureGoDeclarations,
    structure_js_declarations::StructureJsDeclarations,
    structure_kotlin_declarations::StructureKotlinDeclarations,
    structure_python_blocks::StructurePythonBlocks,
    structure_rust_declarations::StructureRustDeclarations, structure_ts_text::StructureTsText,
};
use crate::{python_text::PythonText, text::Text};
use serde_json::{json, Value};

pub(super) struct StructureDeclarationRecords;

struct Header<'a> {
    index: usize,
    kind: &'a str,
    name: &'a str,
    modifiers: &'a str,
    receiver: &'a Value,
}

impl StructureDeclarationRecords {
    pub(super) fn batch(mut input: Value) -> Option<Value> {
        let Value::Array(files) = input.get_mut("files")?.take() else {
            return None;
        };
        // The source reader admits 256 paths, each with at most one baseline.
        if !(2..=512).contains(&files.len()) || input.get("mode")? != "declarations" {
            return None;
        }
        let compact = input.get("compact_typescript").and_then(Value::as_bool) == Some(true);
        let mut rows = Vec::with_capacity(files.len());
        for mut file in files {
            // Keep the common Unicode and role rules and move each source into
            // the same scanner used by the single-file operation.
            input["suffix"] = file.get_mut("suffix")?.take();
            input["lines"] = file.get_mut("lines")?.take();
            rows.push(Self::scan_row(&input, compact).unwrap_or(Value::Null));
        }
        let mut result = json!({});
        result["rows"] = Value::Array(rows);
        Some(result)
    }

    pub(super) fn scan(input: &Value) -> Option<Value> {
        Self::scan_row(input, false)
    }

    fn scan_row(input: &Value, compact: bool) -> Option<Value> {
        let suffix = input.get("suffix")?.as_str()?;
        let typescript = matches!(suffix, ".ts" | ".tsx");
        let kotlin = matches!(suffix, ".kt" | ".kts");
        let scan = match suffix {
            ".ts" | ".tsx" => StructureTsText::process(input),
            ".js" | ".jsx" | ".mjs" | ".cjs" => StructureJsDeclarations::request(input),
            ".kt" | ".kts" => StructureKotlinDeclarations::scan(input),
            ".rs" => StructureRustDeclarations::scan(input),
            ".swift" | ".dart" | ".java" | ".cs" => StructureBraceDeclarations::scan(input),
            ".py" => StructurePythonBlocks::top_level_classes(input),
            ".go" => StructureGoDeclarations::scan(input),
            _ => None,
        }?;
        let lines = if typescript {
            &scan["lines"]
        } else {
            input.get("lines")?
        }
        .as_array()?;
        let field = if suffix == ".py" {
            "classes"
        } else {
            "declarations"
        };
        let Some(declarations) = scan.get(field).and_then(Value::as_array) else {
            return typescript.then(|| json!({"lines": lines, "records": null}));
        };
        let headers = declarations
            .iter()
            .map(|row| {
                let (kind, name, modifiers) = match suffix {
                    ".py" => ("type", row.get(1)?.as_str()?, ""),
                    ".go" => (row.get(1)?.as_str()?, row.get(2)?.as_str()?, ""),
                    _ => (
                        row.get(1)?.as_str()?,
                        row.get(2)?.as_str()?,
                        row.get(3)?.as_str()?,
                    ),
                };
                Some(Header {
                    index: usize::try_from(row.get(0)?.as_u64()?).ok()?,
                    kind,
                    name,
                    modifiers,
                    receiver: if kotlin { row.get(4)? } else { &Value::Null },
                })
            })
            .collect::<Option<Vec<_>>>()?;
        let roles = StructureDeclarationRoles::classify_names(
            input,
            headers.iter().map(|header| (header.kind, header.name)),
        )?;
        let mut records = Vec::new();
        for (header, role) in headers.into_iter().zip(roles) {
            let source = lines.get(header.index)?.as_str()?;
            if let Some(row) = Self::record(header, role, source, suffix, kotlin) {
                records.push(row);
            }
        }
        let references = if typescript {
            Self::typescript_references(lines, &records)
        } else {
            None
        };
        // A complete batch row only needs the masked bounds. The scalar
        // caller still uses the text to rebuild missing headers or references.
        let mut result = if compact && references.is_some() {
            json!({"line_count": lines.len()})
        } else {
            json!({"lines": scan.get("lines")})
        };
        result["records"] = Value::Array(records);
        result["references"] = references.unwrap_or(Value::Null);
        Some(result)
    }

    fn typescript_references(lines: &[Value], records: &[Value]) -> Option<Value> {
        let owners = records
            .iter()
            .map(|record| {
                // Ownership can still change when Python resolves a Unicode role.
                if !record.get("owner")?.as_bool()? {
                    return None;
                }
                Some((
                    usize::try_from(record.get("line")?.as_u64()?).ok()?,
                    record.get("name")?.as_str()?,
                ))
            })
            .collect::<Option<Vec<_>>>()?;
        let text = lines
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        Some(json!(StructureTsText::reference_sets(&text, &owners)))
    }

    fn record(
        header: Header<'_>,
        role: Value,
        source: &str,
        suffix: &str,
        kotlin: bool,
    ) -> Option<Value> {
        let swift = suffix == ".swift";
        let mut explicit_private = false;
        let mut internal = false;
        let mut exported = false;
        for word in header.modifiers.split(|ch| !PythonText::word(ch)) {
            match word {
                "private" | "fileprivate" => explicit_private = true,
                "internal" => internal = true,
                "package" if swift => internal = true,
                "export" | "public" | "pub" | "open" => exported = true,
                _ => {}
            }
        }
        let type_owner = matches!(
            header.kind,
            "actor"
                | "class"
                | "enum"
                | "interface"
                | "object"
                | "protocol"
                | "record"
                | "struct"
                | "trait"
                | "type"
                | "typealias"
        );
        let named_owner = header
            .name
            .as_bytes()
            .first()
            .is_some_and(u8::is_ascii_uppercase)
            || header
                .name
                .strip_prefix("use")
                .and_then(|tail| tail.as_bytes().first())
                .is_some_and(u8::is_ascii_uppercase);
        let owner = (kotlin && !explicit_private)
            || type_owner
            || named_owner
            || exported
            || internal
            || role.is_string();
        // A false role marker defers Unicode name classification to Python.
        if !owner && role.is_null() {
            return None;
        }
        let private = if suffix == ".rs" {
            !exported
        } else {
            explicit_private || header.name.starts_with('_')
        };
        Some(json!({
            "kind": header.kind, "name": header.name, "line": header.index + 1,
            "receiver": header.receiver, "role": role, "private": private,
            "internal": internal, "exported": exported, "owner": owner, "source": Text::py_strip(source),
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_complete_opted_in_typescript_rows_omit_the_masked_text() {
        let mut input = json!({
            "mode": "declarations", "unicode": "ascii-only",
            "rules": [["state", ["store"]]], "function_excluded": [],
            "files": [
                {"suffix": ".tsx", "lines": ["export type Props = {};", "export class Panel {}", "// end"]},
                {"suffix": ".ts", "lines": ["// no owners"]},
                {"suffix": ".js", "lines": ["export class Button {}"]}
            ]
        });
        let legacy = StructureDeclarationRecords::batch(input.clone()).unwrap();
        input["compact_typescript"] = Value::Bool(true);
        let compact = StructureDeclarationRecords::batch(input.clone()).unwrap();
        let rows = &compact["rows"];
        for (i, count) in [2, 0].into_iter().enumerate() {
            assert_eq!(rows[i]["line_count"], count);
            assert!(rows[i].get("lines").is_none());
            for key in ["records", "references"] {
                assert_eq!(rows[i][key], legacy["rows"][i][key]);
            }
        }
        assert_eq!(rows[2], legacy["rows"][2]);
        input["suffix"] = json!(".tsx");
        input["lines"] = input["files"][0]["lines"].clone();
        let single = StructureDeclarationRecords::scan(&input).unwrap();
        assert_eq!(single, legacy["rows"][0]);
        assert_eq!(single["lines"].as_array().unwrap().len(), 2);
    }

    #[test]
    fn module_declarations_keep_raw_depth_and_decline_uncertain_sources_individually() {
        let batch = StructureDeclarationRecords::batch(json!({
            "mode": "declarations", "unicode": "ascii-only",
            "rules": [["state", ["store"]]], "function_excluded": [],
            "files": [
                {"suffix": ".mjs", "lines": [
                    "export const config = 42;", "export default class Cart {}",
                    "export const compute = x => x;", "export async function submit() {}"
                ]},
                {"suffix": ".cjs", "lines": [
                    "'use strict';", "module.exports = {", "  create() {",
                    "    class Nested {}", "  }", "};", "exports.setup = function () {",
                    "  function Hidden() {}", "};", "class CartStore {}", "exports.cart=CartStore;"
                ]},
                {"suffix": ".mjs", "lines": ["@decorator class Legacy {}"]},
                {"suffix": ".cjs", "lines": ["exports[key] = handler;"]},
                {"suffix": ".cjs", "lines": ["module.exports === value;"]},
                {"suffix": ".cjs", "lines": ["exports.foo => value"]},
                {"suffix": ".cjs", "lines": ["module.exports = {};", "function Factory() {}"]}
            ]
        }))
        .unwrap();
        let rows = batch["rows"].as_array().unwrap();
        let modules = rows[0]["records"].as_array().unwrap();
        assert_eq!(modules.len(), 3);
        assert_eq!(modules[0]["name"], "Cart");
        assert_eq!(modules[1]["kind"], "type");
        assert_eq!(modules[1]["name"], "compute");
        assert_eq!(modules[2]["name"], "submit");
        assert!(modules.iter().all(|row| row["exported"] == true));
        let common = rows[1]["records"].as_array().unwrap();
        assert_eq!(common.len(), 1);
        assert_eq!(common[0]["name"], "CartStore");
        assert_eq!(common[0]["line"], 10);
        assert_eq!(common[0]["role"], "state");
        assert_eq!(common[0]["exported"], false);
        assert!(rows[2..6].iter().all(Value::is_null));
        assert_eq!(rows[6]["records"][0]["name"], "Factory");
    }

    #[test]
    fn java_and_csharp_keep_raw_depth_visibility_and_row_fallback() {
        let batch = StructureDeclarationRecords::batch(json!({
            "mode": "declarations", "unicode": "ascii-only",
            "rules": [["state", ["controller", "store"]]], "function_excluded": [],
            "files": [
                {"suffix": ".java", "lines": [
                    "package shop.cart; // {", "public class Hidden {}", "// }",
                    "@Deprecated public final class CheckoutController {",
                    "    private class Nested {}", "}", "interface CheckoutApi {}"
                ]},
                {"suffix": ".cs", "lines": [
                    "namespace Shop.Cart;", "internal sealed class CartStore {}",
                    "public record Cart(int Count);"
                ]},
                {"suffix": ".java", "lines": ["package class Legacy {}"]},
                {"suffix": ".cs", "lines": ["export default class Legacy {}"]}
            ]
        }))
        .unwrap();
        let rows = &batch["rows"];
        let java = rows[0]["records"].as_array().unwrap();
        assert_eq!(java.len(), 2);
        assert_eq!(java[0]["name"], "CheckoutController");
        assert_eq!(java[0]["line"], 4);
        assert_eq!(java[0]["exported"], true);
        assert_eq!(java[0]["role"], "state");
        assert_eq!(java[1]["kind"], "interface");
        assert_eq!(java[1]["exported"], false);
        let cs = rows[1]["records"].as_array().unwrap();
        assert_eq!(cs.len(), 2);
        assert_eq!(cs[0]["internal"], true);
        assert_eq!(cs[0]["role"], "state");
        assert_eq!(cs[1]["kind"], "record");
        assert_eq!(cs[1]["name"], "Cart");
        assert_eq!(cs[1]["exported"], true);
        assert_eq!(rows[2]["records"][0]["name"], "Legacy");
        assert!(rows[3].is_null());
    }
}
