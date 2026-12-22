//! owner: MemoryHistory; allowed imports: serde_json, std::collections, MemoryTerms, MemoryJson;
//! forbidden imports: filesystem, processes, stores, writes, providers, clock, authority;
//! callers/tests: MemoryProcess history dispatch and memory_history_tests;
//! verification: Python _history traversal, duplicate-order, cycle, cap, and schema parity.
use crate::memory_json::MemoryJson;
use crate::memory_terms::MemoryTerms;
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

const MAX_HISTORY_ITEMS: usize = 20;

struct Row<K> {
    index: usize,
    following: Option<usize>,
    visited: bool,
    replaces: K,
    replaced_by: K,
}

enum SchemaEncoding<'a> {
    Inline,
    Common(&'a Value),
    Ranges,
    Masks(&'a Value),
    Binary(&'a Value),
}

pub(crate) struct MemoryHistory;

impl MemoryHistory {
    pub(crate) fn evaluate(payload: &Value) -> Option<Value> {
        let object = payload.as_object()?;
        if object.contains_key("columns") {
            return Self::dense(payload);
        }
        let fields = object.get("fields");
        let coded = object.contains_key("key_codes");
        let sparse = object.contains_key("sparse");
        let shared = object.contains_key("key_refs");
        let packed = object.contains_key("packed");
        let deltas = object.contains_key("deltas");
        if object.len()
            != 3 + usize::from(fields.is_some())
                + usize::from(sparse)
                + usize::from(shared)
                + usize::from(packed)
                + usize::from(coded)
                + usize::from(deltas)
            || (deltas && (!packed || !object.get("deltas")?.as_bool()?))
            || (coded && (!packed || fields.is_none() || !object.get("key_codes")?.as_bool()?))
            || (packed && (!sparse || !object.get("packed")?.as_bool()?))
            || (shared && (!sparse || fields.is_none() || !object.get("key_refs")?.as_bool()?))
            || (sparse && !object.get("sparse")?.as_bool()?)
            || object.get("unicode")?.as_str()? != MemoryTerms::version()
        {
            return None;
        }
        let member = object.get("record_id")?;
        let records = object.get("records")?.as_array()?;
        let indices = if packed {
            // Only the three link columns allocate symbols before the query
            // and schema keys. Restore them while building the existing index.
            let maximum = u64::try_from(records.len()).ok()?.checked_mul(3)?;
            let mut previous = [0u64; 3];
            let links = records.iter().map(|value| {
                let row = value.as_array()?;
                if row.len() != 3 + usize::from(fields.is_some()) {
                    return None;
                }
                if !deltas {
                    return Some((row[0].as_u64()?, row[1].as_u64()?, row[2].as_u64()?));
                }
                for (symbol, delta) in previous.iter_mut().zip(row) {
                    *symbol = symbol.checked_add_signed(delta.as_i64()?)?;
                    if *symbol > maximum {
                        return None;
                    }
                }
                Some((previous[0], previous[1], previous[2]))
            });
            Self::walk(links, member.as_u64()?, false)?.0
        } else {
            Self::chain(records, member.as_str()?, sparse)?
        };
        if coded {
            Self::project(
                records,
                indices,
                fields,
                sparse,
                shared,
                packed,
                Value::as_u64,
            )
        } else {
            Self::project(
                records,
                indices,
                fields,
                sparse,
                shared,
                packed,
                Value::as_str,
            )
        }
    }

    fn project<'a, K: Eq + std::hash::Hash>(
        records: &'a [Value],
        indices: Vec<usize>,
        fields: Option<&'a Value>,
        sparse: bool,
        shared: bool,
        packed: bool,
        decode: fn(&'a Value) -> Option<K>,
    ) -> Option<Value> {
        if !packed {
            for item in records {
                let row = item.as_object()?;
                let links = usize::from(row.contains_key("replaces"))
                    + usize::from(row.contains_key("replaced_by"));
                if (!sparse && links != 2) || row.len() != 1 + links + usize::from(fields.is_some())
                {
                    return None;
                }
            }
        }
        let mut result = json!({"indices":indices});
        if let Some(fields) = fields {
            let keys_at = |index: usize| {
                let row = records.get(index)?;
                if packed {
                    row.get(3)
                } else {
                    row.get("keys")
                }
            };
            result["fields"] =
                Self::positions(records.len(), &indices, fields, shared, keys_at, decode)?;
        }
        Some(result)
    }

    fn positions<'a, K: Eq + std::hash::Hash>(
        count: usize,
        indices: &[usize],
        fields: &'a Value,
        shared: bool,
        keys_at: impl Fn(usize) -> Option<&'a Value>,
        decode: fn(&'a Value) -> Option<K>,
    ) -> Option<Value> {
        let fields = Self::field_names(fields, decode)?;
        let schema = |index: usize| {
            let names = keys_at(index)?;
            if names.is_array() {
                return Some(index);
            }
            let first = usize::try_from(names.as_u64()?).ok()?;
            (shared && first < index && keys_at(first)?.is_array()).then_some(first)
        };
        // A selected row can reference an unselected or superseded row.
        // Plan only the distinct schemas needed by the bounded chain.
        let mut projection = HashMap::new();
        for &index in indices {
            projection.entry(schema(index)?).or_insert_with(Vec::new);
        }
        let mut keys = HashSet::new();
        for index in 0..count {
            if schema(index)? != index {
                continue;
            }
            let names = keys_at(index)?.as_array()?;
            // Reuse the validation set without keeping an unusually wide
            // schema alive across many narrow rows.
            if keys.capacity() > names.len().saturating_mul(4) {
                keys = HashSet::with_capacity(names.len());
            } else {
                keys.clear();
            }
            for name in names {
                if !keys.insert(decode(name)?) {
                    return None;
                }
            }
            if let Some(positions) = projection.get_mut(&index) {
                for (position, key) in fields.iter().enumerate() {
                    if keys.contains(key) {
                        positions.push(position);
                    }
                }
            }
        }
        let mut rows = Vec::with_capacity(indices.len());
        for &index in indices {
            rows.push(json!(projection.get(&schema(index)?)?));
        }
        Some(Value::Array(rows))
    }

    fn dense_widths(
        value: &Value,
        schemas: Option<usize>,
        bits: bool,
        positional: bool,
    ) -> Option<[usize; 4]> {
        let count = 3 + usize::from(schemas.is_some());
        let mut widths = [0; 4];
        if let Some(cells) = value.as_array() {
            if cells.len() != count {
                return None;
            }
            for (width, cell) in widths.iter_mut().zip(cells) {
                *width = usize::try_from(cell.as_u64()?).ok()?;
            }
            if widths[3] == 0 && schemas.is_some_and(|n| n != 1) {
                return None;
            }
        } else {
            widths[..count].fill(usize::try_from(value.as_u64()?).ok()?);
        }
        let limit = if bits { 64 } else { 16 };
        let valid_id = if positional {
            widths[0] == 0 && (widths[1] > 0 || widths[2] > 0)
        } else {
            widths[0] > 0
        };
        (valid_id && widths.iter().all(|&n| n <= limit)).then_some(widths)
    }

    fn symbol(bytes: &[u8]) -> u64 {
        bytes.iter().fold(0u64, |n, &b| (n << 8) | u64::from(b))
    }

    fn dense_cells(row: &[u8], widths: &[usize; 4], binary: bool, bits: bool) -> Option<[u64; 4]> {
        let mut cells = [0; 4];
        if bits {
            // At most eight bytes per row. Leave room for a full-width mask
            // and reject nonzero padding above the first symbol.
            let mut value = u128::from(Self::symbol(row));
            for (cell, &width) in cells.iter_mut().zip(widths).rev() {
                *cell = (value & ((1u128 << width) - 1)) as u64;
                value >>= width;
            }
            return (value == 0).then_some(cells);
        }
        let mut offset = 0;
        for (cell, &width) in cells.iter_mut().zip(widths) {
            if width != 0 {
                let bytes = row.get(offset..offset + width)?;
                offset += width;
                *cell = if binary {
                    Self::symbol(bytes)
                } else {
                    u64::from_str_radix(std::str::from_utf8(bytes).ok()?, 16).ok()?
                };
            }
        }
        Some(cells)
    }

    // Validate every mask, then materialize keys only for the bounded walk.
    // The ordinary projection still determines field order and presence.
    fn selected_schemas(keys: &Value, masks: &[Value], selected: &[usize]) -> Option<Vec<Value>> {
        let names = Self::field_names(keys, Value::as_u64)?;
        if !(1..=64).contains(&names.len()) {
            return None;
        }
        let mut used = 0u64;
        for mask in masks {
            used |= mask.as_u64().filter(|&n| n != 0)?;
        }
        if used != u64::MAX >> (64 - names.len()) {
            return None;
        }
        selected
            .iter()
            .map(|&slot| {
                let mask = masks.get(slot)?.as_u64()?;
                let keys = names
                    .iter()
                    .enumerate()
                    .filter_map(|(bit, &key)| {
                        (mask & (1u64 << bit) != 0).then_some(Value::from(key))
                    })
                    .collect();
                Some(Value::Array(keys))
            })
            .collect()
    }

    // Preserve the full key space even when a mask would need more than
    // 64 bits. Validate hidden rows too, but expand each selected schema
    // only once, including when several chain members share a wide row.
    fn binary_schemas(width: &Value, rows: &[Value], selected: &mut [usize]) -> Option<Vec<Value>> {
        let width = usize::try_from(width.as_u64()?).ok()?;
        if !(1..=8).contains(&width) {
            return None;
        }
        let mut slots = HashMap::new();
        for index in selected {
            let next = slots.len();
            *index = *slots.entry(*index).or_insert(next);
        }
        let mut expanded = vec![Value::Null; slots.len()];
        for (slot, row) in rows.iter().enumerate() {
            let bytes = MemoryJson::base64_bytes(row.as_str()?)?;
            if bytes.is_empty() || bytes.len() % width != 0 {
                return None;
            }
            let mut keys = bytes.chunks_exact(width);
            if let Some(&index) = slots.get(&slot) {
                // positions validates uniqueness and applies caller field order.
                expanded[index] = Value::Array(keys.map(Self::symbol).map(Value::from).collect());
            } else {
                let mut seen = HashSet::with_capacity(keys.len());
                if !keys.all(|key| seen.insert(key)) {
                    return None;
                }
            }
        }
        Some(expanded)
    }

    // Validate every private field, including disconnected rows. Keep the
    // shared membership set once and project in caller order only after walking.
    fn common_positions(
        common: &Value,
        rows: &[Value],
        selected: &[usize],
        fields: &Value,
    ) -> Option<Value> {
        let common: HashSet<_> = Self::field_names(common, Value::as_u64)?
            .into_iter()
            .collect();
        if common.is_empty() || rows.len() < 2 {
            return None;
        }
        let fields = Self::field_names(fields, Value::as_u64)?;
        let mut projection = HashMap::new();
        for (index, row) in rows.iter().enumerate() {
            let row = row.as_array()?;
            let mut extra = HashSet::with_capacity(row.len());
            for name in row {
                let name = name.as_u64()?;
                if common.contains(&name) || !extra.insert(name) {
                    return None;
                }
            }
            if selected.contains(&index) {
                let positions = fields
                    .iter()
                    .enumerate()
                    .filter_map(|(i, key)| {
                        (common.contains(key) || extra.contains(key)).then_some(i)
                    })
                    .collect::<Vec<_>>();
                projection.insert(index, positions);
            }
        }
        let mut result = Vec::with_capacity(selected.len());
        for index in selected {
            result.push(json!(projection.get(index)?));
        }
        Some(Value::Array(result))
    }

    // Sorted half-open intervals encode exact membership. Even very large
    // gaps or runs never allocate storage proportional to the covered codes.
    fn range_positions(rows: &[Value], selected: &[usize], fields: &Value) -> Option<Value> {
        let fields = Self::field_names(fields, Value::as_u64)?;
        let mut projection = HashMap::new();
        for (index, row) in rows.iter().enumerate() {
            let ends = row
                .as_array()?
                .iter()
                .map(Value::as_u64)
                .collect::<Option<Vec<_>>>()?;
            if ends.is_empty() || ends.len() % 2 != 0 || ends.windows(2).any(|p| p[0] >= p[1]) {
                return None;
            }
            if selected.contains(&index) {
                let positions = fields
                    .iter()
                    .enumerate()
                    .filter_map(|(i, code)| {
                        (ends.partition_point(|end| end <= code) % 2 == 1).then_some(i)
                    })
                    .collect::<Vec<_>>();
                projection.insert(index, positions);
            }
        }
        let mut result = Vec::with_capacity(selected.len());
        for index in selected {
            result.push(json!(projection.get(index)?));
        }
        Some(Value::Array(result))
    }

    fn schema_table(payload: &Value) -> Option<(&[Value], SchemaEncoding<'_>)> {
        match (payload.get("fields"), payload.get("schemas")) {
            (Some(_), Some(Value::Object(table))) if table.len() == 2 => {
                if let Some(common) = table.get("common") {
                    Some((
                        table.get("rows")?.as_array()?,
                        SchemaEncoding::Common(common),
                    ))
                } else if table.get("ranges").and_then(Value::as_bool) == Some(true) {
                    Some((table.get("rows")?.as_array()?, SchemaEncoding::Ranges))
                } else if let Some(width) = table.get("width") {
                    Some((
                        table.get("rows")?.as_array()?,
                        SchemaEncoding::Binary(width),
                    ))
                } else {
                    Some((
                        table.get("masks")?.as_array()?,
                        SchemaEncoding::Masks(table.get("keys")?),
                    ))
                }
            }
            (Some(_), Some(table)) => Some((table.as_array()?, SchemaEncoding::Inline)),
            (None, None) => Some((&[], SchemaEncoding::Inline)),
            _ => None,
        }
    }

    fn forward_targets(
        payload: &Value,
        positional: bool,
        rows: std::slice::ChunksExact<'_, u8>,
        widths: &[usize; 4],
    ) -> Option<Vec<u64>> {
        let Some(explicit) = payload.get("forward") else {
            if positional
                && widths[1..3]
                    .iter()
                    .any(|&n| n > 0 && rows.len() as u128 >= 1u128 << n)
            {
                return None;
            }
            return Some(Vec::new());
        };
        // The third column is a flag on a backward edge. Set the inverse
        // target only for that exact edge, never for every claimant in a fork.
        if !positional
            || widths[1] == 0
            || widths[2] != 1
            || rows.len() as u128 >= 1u128 << widths[1]
        {
            return None;
        }
        let mut forward = vec![0; rows.len()];
        let mut previous = 0;
        for pair in explicit.as_array()? {
            let [slot, target] = pair.as_array()?.as_slice() else {
                return None;
            };
            let slot = usize::try_from(slot.as_u64()?).ok()?;
            let target = target.as_u64()?;
            if slot <= previous || target == 0 || target > 3 * rows.len() as u64 {
                return None;
            }
            *forward.get_mut(slot - 1)? = target;
            previous = slot;
        }
        for (index, row) in rows.enumerate() {
            let [_, prior, flag, _] = Self::dense_cells(row, widths, true, true)?;
            if flag == 1 {
                let slot = usize::try_from(prior).ok()?.checked_sub(1)?;
                let target = forward.get_mut(slot)?;
                if *target != 0 {
                    return None;
                }
                *target = index as u64 + 1;
            }
        }
        Some(forward)
    }

    fn dense(payload: &Value) -> Option<Value> {
        let fields = payload.get("fields");
        let text = payload.get("columns")?.as_str()?;
        let binary = match payload.get("binary") {
            Some(Value::Bool(true)) => true,
            None => false,
            _ => return None,
        };
        let bits = match payload.get("bits") {
            Some(Value::Bool(true)) if binary => true,
            None => false,
            _ => return None,
        };
        let positional = match payload.get("positional") {
            Some(Value::Bool(true)) if bits => true,
            None => false,
            _ => return None,
        };
        if payload.as_object()?.len()
            != 4 + usize::from(binary)
                + usize::from(bits)
                + usize::from(positional)
                + usize::from(payload.get("forward").is_some())
                + 2 * usize::from(fields.is_some())
            || payload.get("unicode")?.as_str()? != MemoryTerms::version()
        {
            return None;
        }
        let (schemas, encoding) = Self::schema_table(payload)?;
        let widths = Self::dense_widths(
            payload.get("width")?,
            fields.map(|_| schemas.len()),
            bits,
            positional,
        )?;
        let units: usize = widths.iter().sum();
        let stride = if bits { units.div_ceil(8) } else { units };
        let decoded;
        let bytes = if binary {
            if !payload.get("width")?.is_array()
                || (bits && stride > 8)
                || (!bits && widths.iter().any(|&n| n > 8))
            {
                return None;
            }
            decoded = MemoryJson::base64_bytes(text)?;
            decoded.as_slice()
        } else {
            if !text.bytes().all(|c| c.is_ascii_hexdigit()) {
                return None;
            }
            text.as_bytes()
        };
        let cells = |row: &[u8]| Self::dense_cells(row, &widths, binary, bits);
        let rows = bytes.chunks_exact(stride);
        if !rows.remainder().is_empty() {
            return None;
        }
        let forward = Self::forward_targets(payload, positional, rows.clone(), &widths)?;
        let maximum = u64::try_from(rows.len()).ok()?.checked_mul(3)?;
        // Check all schema references, but retain only the at most twenty
        // positions requested after traversal. Zero width implies slot zero.
        let schema_at = |index: u64| {
            let slot = usize::try_from(index).ok()?;
            schemas.get(slot).map(|_| slot)
        };
        let links = rows.enumerate().map(|(index, row)| {
            let [id, prior, next, schema] = cells(row)?;
            let next = forward.get(index).copied().unwrap_or(next);
            // Only the unique nonempty profile uses implicit identifiers.
            // Out-of-range link symbols remain distinct dangling targets.
            let id = if positional { index as u64 + 1 } else { id };
            if id.max(prior).max(next) > maximum {
                return None;
            }
            if fields.is_some() {
                schema_at(schema)?;
            }
            Some((id, prior, next))
        });
        let indices = Self::walk(links, payload.get("record_id")?.as_u64()?, false)?.0;
        let mut result = json!({"indices":indices});
        if let Some(fields) = fields {
            let mut selected = indices
                .iter()
                .map(|&i| schema_at(cells(bytes.get(i * stride..(i + 1) * stride)?)?[3]))
                .collect::<Option<Vec<_>>>()?;
            let expanded;
            let schemas = match encoding {
                SchemaEncoding::Ranges => {
                    result["fields"] = Self::range_positions(schemas, &selected, fields)?;
                    return Some(result);
                }
                SchemaEncoding::Common(common) => {
                    result["fields"] = Self::common_positions(common, schemas, &selected, fields)?;
                    return Some(result);
                }
                SchemaEncoding::Inline => schemas,
                SchemaEncoding::Binary(width) => {
                    expanded = Self::binary_schemas(width, schemas, &mut selected)?;
                    expanded.as_slice()
                }
                SchemaEncoding::Masks(names) => {
                    expanded = Self::selected_schemas(names, schemas, &selected)?;
                    selected = (0..expanded.len()).collect();
                    expanded.as_slice()
                }
            };
            result["fields"] = Self::positions(
                schemas.len(),
                &selected,
                fields,
                false,
                |i| schemas.get(i),
                Value::as_u64,
            )?;
        }
        Some(result)
    }

    pub(crate) fn store_items(mut payload: Value) -> Option<Value> {
        let checked = match payload.get("require_record") {
            Some(Value::Bool(true)) => true,
            None => false,
            _ => return None,
        };
        if payload.as_object()?.len() != 4 + usize::from(checked)
            || payload.get("unicode")?.as_str()? != MemoryTerms::version()
        {
            return None;
        }
        let mut source = payload.get_mut("records")?.take();
        let records = source.as_array_mut()?;
        let fields = Self::field_names(payload.get("fields")?, Value::as_str)?;
        let member = payload.get("record_id")?.as_str()?;
        let (indices, offset) = Self::trace(records, member, false, checked)?;
        // Resolve both directions before moving any links. Each position
        // occurs once even in a cycle, and field_names rejects repeated keys.
        let mut items = Vec::with_capacity(indices.len());
        for index in indices {
            let mut item = serde_json::Map::new();
            for key in &fields {
                if let Some(value) = records[index].get_mut(*key) {
                    item.insert((*key).to_owned(), value.take());
                }
            }
            items.push(Value::Object(item));
        }
        let mut packet = json!({});
        packet["items"] = Value::Array(items);
        // The named file was validated before the scan. Only attest an
        // omitted member if the reverse walk would reach it beyond the cap.
        if let Some(offset) = offset.filter(|&n| n >= MAX_HISTORY_ITEMS) {
            packet["member"] = json!({"id":member, "offset":offset});
        }
        Some(packet)
    }

    fn chain(records: &[Value], record_id: &str, sparse: bool) -> Option<Vec<usize>> {
        Self::trace(records, record_id, sparse, false).map(|(indices, _)| indices)
    }

    fn trace(
        records: &[Value],
        record_id: &str,
        sparse: bool,
        checked: bool,
    ) -> Option<(Vec<usize>, Option<usize>)> {
        let links = records.iter().map(|item| {
            let id = item.get("id")?.as_str()?;
            let next = match &item["replaced_by"] {
                Value::Bool(false) if sparse => "",
                value => Self::link(value)?,
            };
            Some((id, Self::link(&item["replaces"])?, next))
        });
        Self::walk(links, record_id, checked)
    }

    // Empty string and symbol zero both encode Python's false link.
    fn walk<K: Copy + Default + Eq + std::hash::Hash>(
        links: impl ExactSizeIterator<Item = Option<(K, K, K)>>,
        record_id: K,
        checked: bool,
    ) -> Option<(Vec<usize>, Option<usize>)> {
        let mut ordered: Vec<Row<K>> = Vec::with_capacity(links.len());
        let mut by_id: HashMap<K, usize> = HashMap::new();
        for (index, link) in links.enumerate() {
            let (id, replaces, replaced_by) = link?;
            let entry = Row {
                index,
                following: None,
                visited: false,
                replaces,
                replaced_by,
            };
            if let Some(&slot) = by_id.get(&id) {
                ordered[slot] = entry;
            } else {
                by_id.insert(id, ordered.len());
                ordered.push(entry);
            }
        }
        let mut newest = *by_id.get(&record_id)?;
        let mut offset = checked.then_some(0usize);
        // Preserve first insertion order with the last value for each id.
        // Later claimants win, and only existing targets can be visited.
        for slot in 0..ordered.len() {
            let target = ordered[slot].replaces;
            if target != K::default() {
                if let Some(&prior) = by_id.get(&target) {
                    ordered[prior].following = Some(slot);
                }
            }
        }
        loop {
            let row = &mut ordered[newest];
            row.visited = true;
            let later = if row.replaced_by == K::default() {
                row.following
            } else {
                by_id.get(&row.replaced_by).copied()
            };
            let Some(next) = later else {
                break;
            };
            if ordered[next].visited {
                offset = None;
                break;
            }
            // Explicit forward links can be disconnected. Count only
            // reciprocal edges, without walking or returning an unbounded tail.
            if let Some(distance) = offset {
                offset =
                    (by_id.get(&ordered[next].replaces) == Some(&newest)).then_some(distance + 1);
            }
            newest = next;
        }
        // The reverse pass has an independent, twenty-item cycle bound.
        let mut indices = Vec::with_capacity(MAX_HISTORY_ITEMS.min(ordered.len()));
        let mut current = Some(newest);
        while let Some(slot) = current {
            let row = &ordered[slot];
            if indices.len() >= MAX_HISTORY_ITEMS || indices.contains(&row.index) {
                break;
            }
            indices.push(row.index);
            current = by_id.get(&row.replaces).copied();
        }
        Some((indices, offset))
    }

    fn field_names<'a, K: Eq + std::hash::Hash>(
        value: &'a Value,
        decode: fn(&'a Value) -> Option<K>,
    ) -> Option<Vec<K>> {
        let fields = value
            .as_array()?
            .iter()
            .map(decode)
            .collect::<Option<Vec<_>>>()?;
        (fields.iter().collect::<HashSet<_>>().len() == fields.len()).then_some(fields)
    }

    fn link(value: &Value) -> Option<&str> {
        match value {
            Value::Null => Some(""),
            Value::String(text) => Some(text.as_str()),
            _ => None,
        }
    }
}

#[cfg(test)]
#[path = "memory_history_tests.rs"]
mod tests;
