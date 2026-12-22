//! owner: MemoryAnalysis; allowed imports: serde_json, std, MemoryJson, MemoryRecall, MemoryTerms, PythonText;
//! forbidden imports: filesystem, processes, stores, writes, providers, clock, authority;
//! callers/tests: MemoryProcess analysis dispatch and memory_analysis_tests;
//! verification: Python _analysis_binding and _analysis_recall candidate parity.
use crate::{
    memory_json::MemoryJson, memory_recall::MemoryRecall, memory_terms::MemoryTerms,
    python_text::PythonText,
};
use serde_json::{json, Map, Value};
use std::collections::BTreeMap;

const MAX_ANALYSIS_CHARS: usize = 300;
const OUTPUT_FIELDS: [&str; 6] = ["id", "digest", "body", "source", "applies_when", "not_when"];

pub(crate) struct MemoryAnalysis;

#[derive(PartialEq)]
enum Projection {
    Text,
    RankedWidths,
    OutputColumns,
}

impl MemoryAnalysis {
    pub(crate) fn bound_projection(packet: &mut Value) -> Option<()> {
        if MemoryJson::projection_fits(packet) {
            return Some(());
        }
        // All three callers retain the selected records, either in the
        // reply or at the original input positions. Preserve field order
        // and character costs without returning their text a second time.
        if packet.get("plans").is_none() {
            let rows = packet.as_object_mut()?.remove("rows")?;
            let Some(plans) = Self::plans(&rows) else {
                return Some(());
            };
            packet["plans"] = plans;
            if MemoryJson::projection_fits(packet) {
                return Some(());
            }
        }
        let plans = packet.as_object_mut()?.remove("plans")?;
        let Some(shared) = Self::share_layouts(&plans) else {
            return Some(());
        };
        packet["plans"] = shared;
        if MemoryJson::projection_fits(packet) {
            return Some(());
        }
        let mut shared = packet.as_object_mut()?.remove("plans")?;
        if Self::share_costs(&mut shared, None).is_some() {
            packet["plans"] = shared;
            if !MemoryJson::projection_fits(packet) {
                packet.as_object_mut()?.remove("plans");
            }
        }
        Some(())
    }

    // Wide selections can leave too little space for one pair per index.
    // Intern the exact pair, never an identifier or a rounded cost.
    fn share_costs(plans: &mut Value, positions: Option<&[usize]>) -> Option<()> {
        let rows = plans.get_mut("rows")?.as_array_mut()?;
        let mut slots = BTreeMap::new();
        let mut unique = Vec::new();
        let mut order = Vec::with_capacity(rows.len());
        for row in rows.iter_mut() {
            let [cost, layout] = row.as_array()?.as_slice() else {
                return None;
            };
            let key = (cost.as_u64()?, layout.as_u64()?);
            let slot = *slots.entry(key).or_insert(unique.len());
            if slot == unique.len() {
                unique.push(row.take());
            }
            order.push(Value::from(slot));
        }
        if let Some(positions) = positions {
            // Different field widths can still produce the same total.
            order = positions
                .iter()
                .map(|&i| order.get(i).cloned())
                .collect::<Option<Vec<_>>>()?;
        } else if unique.len() == order.len() {
            return None;
        }
        *rows = unique;
        plans["order"] = Value::Array(order);
        Some(())
    }

    // Output keys are ordered subsets of OUTPUT_FIELDS. Reuse those layouts
    // while keeping exact costs positional, even for duplicate identifiers.
    fn share_layouts(plans: &Value) -> Option<Value> {
        let mut layouts = Vec::new();
        let mut rows = Vec::with_capacity(plans.as_array()?.len());
        for plan in plans.as_array()? {
            let [size, fields] = plan.as_array()?.as_slice() else {
                return None;
            };
            fields.as_array()?;
            let slot = layouts
                .iter()
                .position(|&keys| keys == fields)
                .unwrap_or_else(|| {
                    layouts.push(fields);
                    layouts.len() - 1
                });
            rows.push(json!([size.as_u64()?, slot]));
        }
        Some(json!({"layouts":layouts, "rows":rows}))
    }

    fn plans(rows: &Value) -> Option<Value> {
        let mut plans = Vec::new();
        for row in rows.as_array()? {
            let item = row.get("item")?.as_object()?;
            if item.get("analysis_status")?.as_str()? != "candidate_only" {
                return None;
            }
            let fields: Vec<_> = item
                .keys()
                .filter(|key| key.as_str() != "analysis_status")
                .collect();
            plans.push(json!([row.get("size")?.as_u64()?, fields]));
        }
        Some(Value::Array(plans))
    }

    pub(crate) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
        let expanded;
        let payload = if payload.get("packed").is_some() {
            expanded = Self::unpack(operation, payload)?;
            &expanded
        } else {
            payload
        };
        match operation {
            "analysis-binding" => Self::binding(payload),
            "analysis-candidates" => Self::candidates(payload),
            "analysis-recall" => Self::shortlist(payload),
            "analysis-output" => Self::output(payload),
            _ => None,
        }
    }

    // Restore only the bounded private columns. Keep the existing ranking,
    // binding and projection rules, including stable ties for duplicate ids.
    fn unpack(operation: &str, payload: &Value) -> Option<Value> {
        let listing = operation == "analysis-recall";
        let widths = payload.get("widths").is_some();
        if !payload.get("packed")?.as_bool()? || payload.get("columns").is_some() {
            return None;
        }
        if listing {
            if !payload.get("binding_codes")?.as_bool()?
                || widths != payload.get("output").is_some()
            {
                return None;
            }
        } else if operation != "analysis-output" || !widths {
            return None;
        }
        let profiles = match payload.get("profiles") {
            Some(value) if listing => Some(MemoryRecall::profiles(value)?),
            Some(_) => return None,
            None => None,
        };
        let mut result = Map::new();
        for (key, value) in payload.as_object()? {
            if !matches!(
                key.as_str(),
                "records" | "packed" | "profiles" | "id_bytes" | "id_chunks" | "details"
            ) {
                result.insert(key.clone(), value.clone());
            }
        }
        let records = Self::unpack_rows(payload, listing, widths, profiles.as_deref())?;
        result.insert("records".into(), Value::Array(records));
        Some(Value::Object(result))
    }

    fn unpack_rows(
        payload: &Value,
        listing: bool,
        widths: bool,
        profiles: Option<&[&[Value]]>,
    ) -> Option<Vec<Value>> {
        let source = payload.get("records")?.as_array()?;
        let mut restored;
        let ids = (payload.get("id_bytes"), payload.get("id_chunks"));
        let (rows, details) = match (ids, payload.get("details")) {
            ((None, None), None) => (source, None),
            (encoding, Some(table)) if profiles.is_some() => {
                restored = source.clone();
                match encoding {
                    (Some(bytes), None) => {
                        MemoryRecall::restore_ranked_identifiers(bytes, &mut restored, 2)?
                    }
                    (None, Some(parts)) => MemoryRecall::restore_chunks(parts, &mut restored)?,
                    _ => return None,
                }
                (&restored, Some(table.as_array()?))
            }
            _ => return None,
        };
        let mut used = vec![false; details.map_or(0, Vec::len)];
        let mut records = Vec::with_capacity(rows.len());
        let prefix = match (listing, profiles.is_some()) {
            (false, _) => 1,
            (true, false) => 5,
            (true, true) => 3,
        };
        for value in rows {
            let cells = value.as_array()?;
            let tail = cells.get(prefix..)?;
            // Borrow shared metadata. Validate every referenced value before
            // copying scalars, including those on unselected positions.
            let tail = if let Some(table) = details {
                let [slot] = tail else { return None };
                let slot = usize::try_from(slot.as_u64()?).ok()?;
                *used.get_mut(slot)? = true;
                table[slot].as_array()?.as_slice()
            } else {
                tail
            };
            if tail.len() != usize::from(listing) + OUTPUT_FIELDS.len() * usize::from(widths) {
                return None;
            }
            let mut row = if listing {
                let mut row = MemoryRecall::ranking_fields(&cells[..prefix], profiles)?;
                if !tail[0].is_null() {
                    let [question, context] = tail[0].as_array()?.as_slice() else {
                        return None;
                    };
                    if !Self::criterion(question, true) || !Self::criterion(context, true) {
                        return None;
                    }
                    row["analysis"] = json!({"question":question,"context":context});
                }
                row
            } else {
                json!({"id":cells[0].as_str()?})
            };
            if widths {
                let costs = &tail[usize::from(listing)..];
                if details.is_some() && !costs[0].is_null() {
                    return None;
                }
                for (key, cell) in OUTPUT_FIELDS.into_iter().zip(costs) {
                    // A profiled row can carry the original id. In that case
                    // projection computes its quoted width after selection.
                    if (key == "id" && profiles.is_none()) || !cell.is_null() {
                        let field = if key == "id" { "id_width" } else { key };
                        row[field] = Value::from(cell.as_u64().filter(|&n| n >= 2)?);
                    }
                }
            }
            records.push(row);
        }
        used.into_iter().all(|seen| seen).then_some(records)
    }

    fn decode_columns(widths: &Value, records: &Value) -> Option<Vec<Value>> {
        let mut sizes = [0usize; OUTPUT_FIELDS.len()];
        if widths.as_array()?.len() != sizes.len() {
            return None;
        }
        for (size, value) in sizes.iter_mut().zip(widths.as_array()?) {
            *size = usize::try_from(value.as_u64()?).ok()?;
            if !(1..=8).contains(size) {
                return None;
            }
        }
        let bytes = MemoryJson::base64_bytes(records.as_str()?)?;
        let stride = sizes.iter().sum::<usize>();
        if bytes.is_empty() || bytes.len() % stride != 0 {
            return None;
        }
        let mut rows = Vec::with_capacity(bytes.len() / stride);
        for mut row in bytes.chunks_exact(stride) {
            let mut cells = Vec::with_capacity(sizes.len());
            for size in sizes {
                let (field, rest) = row.split_at(size);
                row = rest;
                let mut buf = [0; 8];
                buf[8 - size..].copy_from_slice(field);
                cells.push(match u64::from_be_bytes(buf) {
                    0 => Value::Null,
                    width => Value::from(width),
                });
            }
            rows.push(Value::Array(cells));
        }
        Some(rows)
    }

    // No run counts or caller-provided expansion sizes. Each input slot
    // accounts for one position and references a row in first-use order.
    fn column_order(value: &Value, count: usize) -> Option<Vec<usize>> {
        let slots = value.as_array()?;
        if count == 0 || slots.len() <= count {
            return None;
        }
        let mut positions = Vec::with_capacity(slots.len());
        let mut used = 0;
        for value in slots {
            let slot = usize::try_from(value.as_u64()?).ok()?;
            if slot > used || slot >= count {
                return None;
            }
            used += usize::from(slot == used);
            positions.push(slot);
        }
        (used == count).then_some(positions)
    }

    fn output(payload: &Value) -> Option<Value> {
        let object = payload.as_object()?;
        let widths = object.contains_key("widths");
        let columns = object.contains_key("columns");
        let bytes = object.get("column_bytes");
        let order = object.get("column_order");
        if object.len()
            != 2 + usize::from(widths)
                + usize::from(columns)
                + usize::from(bytes.is_some())
                + usize::from(order.is_some())
            || (order.is_some() && (!columns || bytes.is_some()))
            || (columns && (!widths || !object.get("columns")?.as_bool()?))
            || (widths && !object.get("widths")?.as_bool()?)
            || object.get("unicode")?.as_str()? != MemoryTerms::version()
        {
            return None;
        }
        let format = if columns {
            Projection::OutputColumns
        } else if widths {
            Projection::RankedWidths
        } else {
            Projection::Text
        };
        let decoded;
        let records = object.get("records")?;
        let rows = match bytes {
            Some(sizes) if columns => {
                decoded = Self::decode_columns(sizes, records)?;
                &decoded
            }
            Some(_) => return None,
            None => records.as_array()?,
        };
        if let Some(order) = order {
            let positions = Self::column_order(order, rows.len())?;
            let mut plans = Self::share_layouts(&Self::projection(rows.iter(), format)?)?;
            Self::share_costs(&mut plans, Some(&positions))?;
            let packet = json!({"plans":plans});
            return MemoryJson::projection_fits(&packet).then_some(packet);
        }
        let mut packet = json!({});
        packet[if widths { "plans" } else { "rows" }] = Self::projection(rows.iter(), format)?;
        Self::bound_projection(&mut packet)?;
        (!packet.as_object()?.is_empty()).then_some(packet)
    }

    pub(crate) fn project_rows<'a>(records: impl Iterator<Item = &'a Value>) -> Option<Value> {
        Self::projection(records, Projection::Text)
    }

    fn quoted_width(value: &Value) -> Option<usize> {
        let mut size = 2;
        for c in value.as_str()?.chars() {
            size += match c {
                '"' | '\\' | '\u{08}' | '\t' | '\n' | '\u{0c}' | '\r' => 2,
                '\0'..='\u{1f}' => 6,
                _ => 1,
            };
        }
        Some(size)
    }

    fn projection<'a>(
        records: impl Iterator<Item = &'a Value>,
        format: Projection,
    ) -> Option<Value> {
        let mut projected = Vec::with_capacity(records.size_hint().0);
        for row in records {
            let id_width = if format == Projection::OutputColumns {
                if row.as_array()?.len() != OUTPUT_FIELDS.len() {
                    return None;
                }
                None
            } else {
                let named = row.as_object()?;
                if format == Projection::RankedWidths && named.contains_key("id_width") {
                    named.get("id")?.as_str()?;
                    named.get("id_width")
                } else {
                    None
                }
            };
            let mut item = Map::new();
            let mut keys = Vec::new();
            // Key quotes, colon-space and separator. Braces replace the final separator.
            let status = json!("candidate_only");
            let mut size = "analysis_status".len() + 6 + Self::quoted_width(&status)?;
            for (index, key) in OUTPUT_FIELDS.into_iter().enumerate() {
                let (value, quoted) = match format {
                    Projection::OutputColumns => (row.get(index).filter(|v| !v.is_null()), false),
                    Projection::RankedWidths if key == "id" => {
                        (id_width.or(row.get(key)), id_width.is_none())
                    }
                    Projection::RankedWidths => (row.get(key), false),
                    Projection::Text => (row.get(key), true),
                };
                if let Some(value) = value {
                    let width = if quoted {
                        Self::quoted_width(value)?
                    } else {
                        usize::try_from(value.as_u64()?).ok().filter(|&n| n >= 2)?
                    };
                    size = size.checked_add(key.len() + 6)?.checked_add(width)?;
                    if format == Projection::Text {
                        item.insert(key.to_owned(), value.clone());
                    } else {
                        keys.push(key);
                    }
                }
            }
            if format != Projection::Text {
                projected.push(json!([size, keys]));
            } else {
                item.insert("analysis_status".to_owned(), status);
                let mut entry = json!({"item":null,"size":size});
                entry["item"] = Value::Object(item);
                projected.push(entry);
            }
        }
        Some(Value::Array(projected))
    }

    pub(crate) fn selection(payload: &Value) -> Option<(Vec<usize>, bool)> {
        Self::select(payload, false)
    }

    fn select(payload: &Value, sparse: bool) -> Option<(Vec<usize>, bool)> {
        let object = payload.as_object()?;
        let output = match object.get("output") {
            None => false,
            Some(Value::Bool(true)) => true,
            _ => return None,
        };
        let widths = object.contains_key("widths");
        let coded = object.contains_key("binding_codes");
        if object.len()
            != 5 + usize::from(output)
                + usize::from(sparse)
                + usize::from(widths)
                + usize::from(coded)
            || (coded && (!sparse || !object.get("binding_codes")?.as_bool()?))
            || (widths && !(sparse && output && object.get("widths")?.as_bool()?))
            || (sparse && !object.get("sparse")?.as_bool()?)
        {
            return None;
        }
        if object.get("unicode")?.as_str()? != MemoryTerms::version() {
            return None;
        }
        let scope = object.get("scope")?.as_str()?;
        let records = object.get("records")?.as_array()?;
        let today = object.get("today")?.as_str()?;
        let indices = if sparse {
            MemoryRecall::sparse_listing(scope, today, records)?
        } else {
            MemoryRecall::rank(scope, today, "", records)?
        };
        let (question, context) = Self::target(object.get("binding")?, coded)?;
        let mut result = Vec::new();
        for index in indices {
            let record = records.get(index)?;
            let Some(analysis) = record.get("analysis") else {
                continue;
            };
            analysis.as_object()?;
            if Self::matches(analysis, question, context)? && record.get("scope")? == scope {
                result.push(index);
            }
        }
        Some((result, output))
    }

    fn shortlist(payload: &Value) -> Option<Value> {
        let (result, output) = Self::select(payload, payload.get("sparse").is_some())?;
        let records = payload.get("records")?.as_array()?;
        let mut packet = json!({"indices":result});
        if output && !result.is_empty() {
            let selected = result.iter().map(|&i| &records[i]);
            if payload.get("widths").is_some() {
                packet["plans"] = Self::projection(selected, Projection::RankedWidths)?;
                Self::bound_projection(&mut packet)?;
            } else if let Some(rows) = Self::project_rows(selected) {
                packet["rows"] = rows;
                Self::bound_projection(&mut packet)?;
            }
        }
        Some(packet)
    }

    fn binding(payload: &Value) -> Option<Value> {
        let object = payload.as_object()?;
        if object.len() != 3 || object.get("unicode")?.as_str()? != MemoryTerms::version() {
            return None;
        }
        let question = object.get("question")?.as_str()?;
        let context = object.get("context")?.as_str()?;
        if question.is_empty() && context.is_empty() {
            return Some(json!({ "binding": null }));
        }
        Some(match Self::query_identity(question, context) {
            Some(binding) => json!({"binding": binding}),
            None => json!({"invalid": true}),
        })
    }

    pub(crate) fn query_identity(question: &str, context: &str) -> Option<Value> {
        Some(json!({
            "question": Self::clean_line(question)?,
            "context": Self::clean_line(context)?,
        }))
    }

    // Only sparse candidate requests can replace scopes with equality codes.
    // Keep absent analysis distinct from an opaque value requiring fallback.
    fn candidate_row(item: &Value, presence: bool) -> Option<Value> {
        let [scope, fields @ ..] = item.as_array()?.as_slice() else {
            return None;
        };
        if !Self::criterion(scope, true) {
            return None;
        }
        let mut row = json!({"scope":scope});
        match fields {
            [] => {}
            [Value::Bool(true)] if presence => row["analysis"] = Value::Bool(true),
            [Value::Null] if !presence => row["analysis"] = Value::Null,
            [q, c] if !presence && Self::criterion(q, true) && Self::criterion(c, true) => {
                row["analysis"] = json!({"question":q,"context":c});
            }
            _ => return None,
        }
        Some(row)
    }

    fn candidates(payload: &Value) -> Option<Value> {
        let object = payload.as_object()?;
        let sparse = object.contains_key("sparse");
        let presence = object.contains_key("presence");
        let coded = object.contains_key("binding_codes");
        let columns = object.contains_key("candidate_columns");
        let order = object.get("column_order");
        if object.len()
            != 4 + usize::from(sparse)
                + usize::from(presence)
                + usize::from(coded)
                + usize::from(columns)
                + usize::from(order.is_some())
            || (order.is_some() && !columns)
            || (columns && (!(coded || presence) || !object.get("candidate_columns")?.as_bool()?))
            || (coded && (!sparse || presence || !object.get("binding_codes")?.as_bool()?))
            || (presence && (!sparse || !object.get("presence")?.as_bool()?))
            || (sparse && !object.get("sparse")?.as_bool()?)
            || object.get("unicode")?.as_str()? != MemoryTerms::version()
        {
            return None;
        }
        let scope = object.get("scope")?;
        if scope.is_null() || !Self::criterion(scope, columns) {
            return None;
        }
        let binding = object.get("binding")?;
        let criteria = binding.as_object()?;
        if sparse {
            if criteria.is_empty() != presence
                || criteria.iter().any(|(key, value)| {
                    !matches!(key.as_str(), "question" | "context")
                        || !Self::criterion(value, coded)
                })
            {
                return None;
            }
        } else {
            Self::target(binding, false)?;
        }
        let records = object.get("records")?.as_array()?;
        let mut indices = Vec::new();
        for (index, item) in records.iter().enumerate() {
            let expanded;
            let row = if columns {
                expanded = Self::candidate_row(item, presence)?;
                expanded.as_object()?
            } else {
                item.as_object()?
            };
            let row_scope = row.get("scope")?;
            if (!sparse && row_scope.is_null()) || !Self::criterion(row_scope, columns) {
                return None;
            }
            if sparse && row.len() == 1 {
                continue;
            }
            if row.len() != 2 {
                return None;
            }
            let analysis = row.get("analysis")?;
            if presence && analysis.as_bool() == Some(true) {
                if row_scope == scope {
                    indices.push(index);
                }
                continue;
            }
            // Opaque values are never transmitted. Only a matching scope
            // needs Python to evaluate their .get() semantics.
            if analysis.is_null() && (!sparse || (!presence && row_scope != scope)) {
                continue;
            }
            let fields = analysis.as_object()?;
            if (!sparse && fields.len() != 2)
                || fields.iter().any(|(key, value)| {
                    !matches!(key.as_str(), "question" | "context")
                        || !Self::criterion(value, coded)
                })
            {
                return None;
            }
            let matched = row_scope == scope
                && criteria.iter().all(|(key, value)| {
                    fields
                        .get(key)
                        .map_or(value.is_null(), |field| field == value)
                });
            if matched {
                indices.push(index);
            }
        }
        if let Some(order) = order {
            let positions = Self::column_order(order, records.len())?;
            let mut matched = vec![false; records.len()];
            for index in indices {
                matched[index] = true;
            }
            indices = positions
                .into_iter()
                .enumerate()
                .filter_map(|(i, slot)| matched[slot].then_some(i))
                .collect();
        }
        Some(json!({ "indices": indices }))
    }

    fn target(binding: &Value, coded: bool) -> Option<(&Value, &Value)> {
        if binding.as_object()?.len() != 2 {
            return None;
        }
        let q = binding.get("question")?;
        let c = binding.get("context")?;
        (!q.is_null() && !c.is_null() && Self::criterion(q, coded) && Self::criterion(c, coded))
            .then_some((q, c))
    }

    fn matches(analysis: &Value, question: &Value, context: &Value) -> Option<bool> {
        let q = &analysis["question"];
        let c = &analysis["context"];
        let coded = question.is_u64();
        (Self::criterion(q, coded) && Self::criterion(c, coded))
            .then_some(q == question && c == context)
    }

    fn clean_line(value: &str) -> Option<&str> {
        let mut count = 0;
        for character in value.chars() {
            count += 1;
            if count > MAX_ANALYSIS_CHARS || !PythonText::printable(character) {
                return None;
            }
        }
        let trimmed = value.trim_matches(PythonText::whitespace);
        (!trimmed.is_empty()).then_some(trimmed)
    }

    fn criterion(value: &Value, coded: bool) -> bool {
        value.is_null()
            || if coded {
                value.is_u64()
            } else {
                value.is_string()
            }
    }
}

#[cfg(test)]
#[path = "memory_analysis_tests.rs"]
mod tests;
