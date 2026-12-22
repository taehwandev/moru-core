//! owner: MemoryContext; allowed imports: JSON, std, MemoryJson, MemoryRecall and Unicode profile;
//! forbidden imports: filesystem, processes, stores, writes, providers, authority;
//! callers/tests: live recall and offline evaluation; verification: Python output oracles.
use crate::{
    memory_json::{MemoryJson, PROJECTION_BYTES},
    memory_recall::MemoryRecall,
    memory_terms::MemoryTerms,
};
use serde_json::{json, Map, Value};
use std::collections::{HashMap, HashSet};

pub(crate) struct MemoryContext;
const REQUIRED: [&str; 4] = ["id", "body", "source", "review_on"];
const OPTIONAL: [&str; 2] = ["applies_when", "not_when"];

impl MemoryContext {
    pub(crate) fn evaluate(payload: &Value) -> Option<Value> {
        let object = payload.as_object()?;
        if let Some(ranking) = object.get("ranking") {
            if let Some(all) = object.get("all_matches") {
                let ends = object.get("body_ends");
                if object.len() != 2 + usize::from(ends.is_some()) || !all.as_bool()? {
                    return None;
                }
                // CLI recall has no display cutoff. Still use the exact
                // ranked positions, including last-wins retired predecessors.
                let ranking = MemoryRecall::ranking_packet(ranking)?;
                let records = ranking.get("records")?.as_array()?;
                if !records.iter().all(|row| {
                    row.get("id")
                        .and_then(Value::as_str)
                        .is_some_and(|s| !s.is_empty())
                }) {
                    return None;
                }
                let indices = MemoryRecall::preloaded(&ranking)?;
                let targets = Self::targets(records, &indices);
                let prior = Self::predecessor_map(records, targets, |i, _| i);
                let mut result = Self::candidate_packet(records, indices, &prior)?;
                if let Some(previous) = Self::cli_previous(&ranking, records, &result, ends) {
                    result["previous"] = previous;
                    if !MemoryJson::projection_fits(&result) {
                        result.as_object_mut()?.remove("previous");
                    }
                }
                return Some(result);
            }
            if object.len() != 3 {
                return None;
            }
            let ranking = MemoryRecall::ranking_packet(ranking)?;
            return Self::candidates(&ranking, object.get("widths")?, object.get("limits")?);
        }
        let render = object.contains_key("render");
        let evidence = object.contains_key("evidence");
        let indexed = object.contains_key("indexed");
        let parents = object.contains_key("parents");
        let prefix = object.contains_key("prefix");
        let prepared = object.contains_key("prepared");
        if object.len()
            != 6 + usize::from(render)
                + usize::from(evidence)
                + usize::from(indexed)
                + usize::from(parents)
                + usize::from(prefix)
                + usize::from(prepared)
            || (prepared
                && ((indexed && !parents) || !prefix || !object.get("prepared")?.as_bool()?))
            || (prefix && (!evidence || !object.get("prefix")?.as_bool()?))
            || (parents && (!indexed || !object.get("parents")?.as_bool()?))
            || (indexed && (!evidence || !object.get("indexed")?.as_bool()?))
            || (evidence && (!render || !object.get("evidence")?.as_bool()?))
            || (render && !object.get("render")?.as_bool()?)
            || object.get("unicode")?.as_str()? != MemoryTerms::version()
        {
            return None;
        }
        let records = object.get("records")?.as_array()?;
        let context = MemoryRecall::query_text(object.get("context")?, render)?;
        let mut indices = MemoryRecall::rank(
            object.get("scope")?.as_str()?,
            object.get("today")?.as_str()?,
            &context,
            records,
        )?;
        let limits = object.get("limits")?;
        let mut has_source = false;
        let mut rendered = None;
        let mut parent_indices = None;
        if evidence {
            let mut budget = Self::limit(limits.get("chars")?, 1_000_000)?;
            let items = Self::limit(limits.get("items")?, 256)?;
            let sourced = |index: usize| {
                records[index]
                    .get("source_files")
                    .and_then(Value::as_array)
                    .is_some_and(|files| !files.is_empty())
            };
            // The plain prefix is deterministic. Charge only emitted JSON,
            // excluding the "- " display marker and any oversized skips.
            let prefix_end = indices.iter().position(|&i| sourced(i));
            if let Some(end) = prefix_end.filter(|&end| end > 0 || items == 0) {
                if let Some(lines) = Self::project(records, &indices[..end], limits, true) {
                    if lines.len() == items {
                        return Some(Self::packet("lines", lines));
                    }
                    for line in &lines {
                        budget = budget
                            .checked_sub(line.as_str()?.strip_prefix("- ")?.chars().count())?;
                    }
                    if prefix && !lines.is_empty() {
                        rendered = Some((end, lines));
                    }
                }
            }
            // With an empty id even an absent link can add previous text.
            // Keep the legacy handoff unless plain rows have exact sizes.
            if prefix_end.is_some() {
                if parents
                    && records
                        .iter()
                        .all(|row| row["id"].as_str().is_some_and(|id| !id.is_empty()))
                {
                    let targets = Self::targets(records, &indices);
                    parent_indices =
                        Some(Self::predecessor_map(records, targets, |index, _| index));
                }
                let emitted = rendered.as_ref().map_or(0, |(_, lines)| lines.len());
                let previous = Self::limit(limits.get("previous")?, 1_000_000)?;
                let checked = parent_indices.as_ref().filter(|_| prepared);
                let mut fits = Self::candidate_filter(
                    records,
                    checked,
                    items.checked_sub(emitted)?,
                    budget,
                    previous,
                );
                indices.retain(|&index| {
                    let source = sourced(index);
                    if (source || has_source) && !fits(&records[index], source) {
                        return false;
                    }
                    has_source |= source;
                    true
                });
            }
        }
        if has_source {
            // The filter above never drops a row before the first source.
            // Drop the entire processed span, including oversized plain rows.
            return Self::handoff(payload, &indices, rendered, parent_indices);
        }
        let projected = Self::project(records, &indices, limits, render)?;
        Some(Self::packet(
            if render { "lines" } else { "items" },
            projected,
        ))
    }

    // The caller retains original fields. Quoted widths count Python JSON
    // scalars even when ranking uses short ids or shares lexical inputs.
    fn costs(entry: &Value, previous: usize) -> Option<(usize, usize, bool)> {
        let fields = entry.get("fields")?.as_object()?;
        let prefix = entry.get("prefix");
        if entry.as_object()?.len() != 2 + usize::from(prefix.is_some())
            || fields
                .keys()
                .any(|key| !REQUIRED.contains(&key.as_str()) && !OPTIONAL.contains(&key.as_str()))
        {
            return None;
        }
        Self::field_costs(
            |key| fields.get(key),
            prefix,
            entry.get("sourced")?.as_bool()?,
            previous,
        )
    }

    fn field_costs<'a>(
        field: impl Fn(&str) -> Option<&'a Value>,
        prefix: Option<&Value>,
        sourced: bool,
        previous: usize,
    ) -> Option<(usize, usize, bool)> {
        let width = |value: &Value| usize::try_from(value.as_u64()?).ok().filter(|&n| n >= 2);
        let mut size: usize = 0;
        for key in REQUIRED.into_iter().chain(OPTIONAL) {
            if let Some(value) = field(key) {
                size = size
                    .checked_add(key.len() + 6)?
                    .checked_add(width(value)?)?;
            } else if REQUIRED.contains(&key) {
                return None;
            }
        }
        let body = width(field("body")?)?;
        let prior = match prefix {
            Some(prefix) => {
                let clipped = width(prefix)?.checked_add(1)?; // final ellipsis
                if clipped >= body || clipped < previous + 2 || clipped > 6 * (previous - 1) + 3 {
                    return None;
                }
                clipped
            }
            None if body <= 6 * previous + 2 => body,
            None => return None,
        };
        Some((size, "previously".len() + 6 + prior, sourced))
    }

    // Borrow values instead of copying a repeated default. At least one row
    // must use it, so field_costs validates every supplied scalar.
    fn sparse_column(column: &Value, count: usize) -> Option<Vec<&Value>> {
        let default = column.get("default")?;
        let changes = column.get("changes")?.as_array()?;
        if column.as_object()?.len() != 2 || changes.is_empty() || changes.len() >= count {
            return None;
        }
        let mut values = vec![default; count];
        let mut first = 0;
        for change in changes {
            let [position, value] = change.as_array()?.as_slice() else {
                return None;
            };
            let index = usize::try_from(position.as_u64()?).ok()?;
            if index < first || value == default {
                return None;
            }
            *values.get_mut(index)? = value;
            first = index + 1;
        }
        Some(values)
    }

    // A byte identifies a width, not a record. Require first-use order and
    // complete coverage so field_costs checks every supplied value.
    fn indexed_column(column: &Value, count: usize) -> Option<Vec<&Value>> {
        let values = column.get("values")?.as_array()?;
        if column.as_object()?.len() != 2 || !(2..=256).contains(&values.len()) {
            return None;
        }
        let slots = MemoryJson::base64_bytes(column.get("slots")?.as_str()?)?;
        if slots.len() != count {
            return None;
        }
        let mut rows = Vec::with_capacity(count);
        let mut used = 0;
        for slot in slots {
            let index = usize::from(slot);
            if index > used {
                return None;
            }
            let value = values.get(index)?;
            if index == used {
                if values[..used].contains(value) {
                    return None;
                }
                used += 1;
            }
            rows.push(value);
        }
        (used == values.len()).then_some(rows)
    }

    fn column_costs(
        columns: &Value,
        count: usize,
        previous: usize,
    ) -> Option<Vec<(usize, usize, bool)>> {
        let fields = columns.as_object()?;
        if count == 0 || fields.len() != REQUIRED.len() + OPTIONAL.len() + 2 {
            return None;
        }
        let mut expanded = HashMap::new();
        for key in REQUIRED
            .into_iter()
            .chain(OPTIONAL)
            .chain(["prefix", "sourced"])
        {
            let column = fields.get(key)?;
            if column.get("slots").is_some() {
                expanded.insert(key, Self::indexed_column(column, count)?);
            } else if column.is_object() {
                expanded.insert(key, Self::sparse_column(column, count)?);
            } else if column.as_array().is_some_and(|v| v.len() != count) {
                return None;
            }
        }
        (0..count)
            .map(|index| {
                let cell = |key: &str| {
                    let value = fields.get(key)?;
                    let value = if let Some(values) = expanded.get(key) {
                        values[index]
                    } else if value.is_array() {
                        value.get(index)?
                    } else {
                        value
                    };
                    (!value.is_null()).then_some(value)
                };
                Self::field_costs(cell, cell("prefix"), cell("sourced")?.as_bool()?, previous)
            })
            .collect()
    }

    fn row_costs(
        widths: &Value,
        count: usize,
        previous: usize,
    ) -> Option<Vec<(usize, usize, bool)>> {
        let (entries, slots) = match widths {
            Value::Object(table) if table.len() == 1 => {
                return Self::column_costs(table.get("columns")?, count, previous);
            }
            Value::Array(rows) if rows.len() == count => (rows, None),
            Value::Object(table) if table.len() == 2 => {
                let entries = table.get("entries")?.as_array()?;
                let slots = table.get("slots")?.as_array()?;
                if slots.len() != count || entries.len() >= count {
                    return None;
                }
                (entries, Some(slots))
            }
            _ => return None,
        };
        let costs = entries
            .iter()
            .map(|entry| Self::costs(entry, previous))
            .collect::<Option<Vec<_>>>()?;
        match slots {
            None => Some(costs),
            Some(slots) => slots
                .iter()
                .map(|slot| costs.get(usize::try_from(slot.as_u64()?).ok()?).copied())
                .collect(),
        }
    }

    fn candidates(ranking: &Value, widths: &Value, limits: &Value) -> Option<Value> {
        let records = ranking.get("records")?.as_array()?;
        let mut slots = Self::limit(limits.get("items")?, 256)?;
        let mut budget = Self::limit(limits.get("chars")?, 1_000_000)?;
        let previous = Self::limit(limits.get("previous")?, 1_000_000)?;
        if limits.as_object()?.len() != 3 || previous == 0 {
            return None;
        }
        let costs = Self::row_costs(widths, records.len(), previous)?;
        let indices = MemoryRecall::preloaded(ranking)?;
        let link = |i: usize| {
            records[i]
                .get("replaces")
                .and_then(Value::as_str)
                .unwrap_or("")
        };
        let targets = indices.iter().copied().map(link).collect();
        let prior = Self::predecessor_map(records, targets, |i, _| i);
        let mut candidates = Vec::new();
        let mut bounds = Vec::new();
        let mut lengths = Vec::new();
        let mut window = 0;
        let mut sources = 0;
        for index in indices {
            if slots == 0 {
                break;
            }
            let (base, _, sourced) = costs[index];
            let size = base.checked_add(prior.get(link(index)).map_or(0, |&i| costs[i].1))?;
            if size > budget {
                continue;
            }
            // Charge a definite prefix exactly. Once a workspace suffix may
            // displace an item, keep every reachable shorter alternative.
            if bounds.is_empty() && !sourced {
                slots -= 1;
                budget -= size;
            } else {
                if bounds.is_empty() {
                    bounds.resize(slots, 0);
                    bounds[0] = budget;
                }
                if !Self::reachable(&mut bounds, size, sourced) {
                    continue;
                }
                window += 1;
                if window <= 4 && sourced {
                    sources += 1;
                }
            }
            // The compact ranking has no original strings. Return only the
            // definite prefix and first status window's exact character costs.
            if window <= 4 {
                lengths.push(size);
            }
            candidates.push(index);
        }
        let mut result = Self::candidate_packet(records, candidates, &prior)?;
        if sources >= 2 && result.get("parent_indices").is_some() && limits["items"].as_u64()? > 1 {
            result["window"] = json!(lengths);
            if !MemoryJson::projection_fits(&result) {
                result.as_object_mut()?.remove("window");
            }
        }
        Some(result)
    }

    fn candidate_packet(
        records: &[Value],
        candidates: Vec<usize>,
        prior: &HashMap<&str, usize>,
    ) -> Option<Value> {
        // Original identifiers may be much larger than their ranking codes.
        // Reuse the exact rows charged above, including retired duplicates.
        // Implicit empty-id parents still need the legacy map.
        let mut result = json!({"candidates": candidates});
        if !candidates.is_empty() && !prior.contains_key("") {
            let mut seen = HashSet::new();
            let mut positions = Vec::new();
            for index in candidates {
                let id = records[index]["replaces"].as_str().unwrap_or("");
                if !id.is_empty() && seen.insert(id) {
                    if let Some(&position) = prior.get(id) {
                        positions.push(position);
                    }
                }
            }
            result["parent_indices"] = json!(positions);
            if positions.len() < seen.len() {
                result["missing_parents"] = json!(true);
            }
            if !MemoryJson::projection_fits(&result) {
                result.as_object_mut()?.remove("parent_indices");
                result.as_object_mut()?.remove("missing_parents");
            }
        }
        Some(result)
    }

    // bounds[n] is an upper bound on characters left after n suffix rows.
    // A variable row might be skipped after status or predecessor expansion.
    // A fixed row can be skipped only with fewer than size characters left.
    fn reachable(bounds: &mut [usize], size: usize, variable: bool) -> bool {
        let mut reachable = false;
        // Descending updates prevent counting a single row more than once.
        for slot in (0..bounds.len()).rev() {
            let Some(after) = bounds[slot].checked_sub(size) else {
                continue;
            };
            reachable = true;
            if !variable {
                bounds[slot] = size.saturating_sub(1);
            }
            if let Some(next) = bounds.get_mut(slot + 1) {
                *next = (*next).max(after);
            }
        }
        reachable
    }

    // Keep the base projection independent of optional alternatives. The
    // source-status window can examine four rows without filling every slot.
    fn indexed_bases(
        packet: &Value,
        records: &[Value],
        limits: &Value,
    ) -> Option<(Value, Option<Value>)> {
        let parents = packet.get("parents")?.as_object()?;
        let count = packet
            .get("prefix")
            .and_then(Value::as_array)
            .map_or(0, Vec::len);
        let slots = Self::limit(&limits["items"], 256)?.checked_sub(count)?;
        let previous = Self::limit(&limits["previous"], 1_000_000)?;
        let mut remaining = PROJECTION_BYTES;
        let mut indices = packet.get("indices")?.as_array()?.iter();
        let mut prepare = |index: &Value| {
            let row = records.get(index.as_u64()? as usize)?;
            let prior = match row.get("replaces").and_then(Value::as_str) {
                Some(id) if parents.contains_key(id) => {
                    let old = records.get(parents.get(id)?.as_u64()? as usize)?;
                    Some(Self::previous_body(old, previous)?)
                }
                _ => None,
            };
            let text = Self::base(row, prior.as_ref())?;
            remaining = remaining.checked_sub(text.len())?;
            Some(Value::String(text))
        };
        let bases = indices
            .by_ref()
            .take(slots)
            .map(&mut prepare)
            .collect::<Option<Vec<_>>>()?;
        // A rendered prefix can leave just one slot in a multi-line request.
        // A warning may displace that candidate before the cutoff is reached.
        let alternatives = if (2..4).contains(&slots) || (slots == 1 && count > 0) {
            indices
                .take(4 - slots)
                .map(prepare)
                .collect::<Option<Vec<_>>>()
                .filter(|rows| !rows.is_empty())
                .map(Value::Array)
        } else {
            None
        };
        (!bases.is_empty()).then_some((Value::Array(bases), alternatives))
    }

    fn base(row: &Value, prior: Option<&Value>) -> Option<String> {
        Self::python_payload(Self::base_fields(row, prior))
    }

    fn base_fields<'a>(
        row: &'a Value,
        prior: Option<&'a Value>,
    ) -> impl Iterator<Item = (&'static str, &'a Value)> + Clone + 'a {
        REQUIRED
            .into_iter()
            .chain(OPTIONAL)
            .filter_map(move |key| row.get(key).map(|value| (key, value)))
            .chain(prior.map(|value| ("previously", value)))
    }

    // Only the workspace can supply status. Finalize field order, escaping and
    // clipped predecessor text here. Never send the base fields a second time.
    fn prepare_store(packet: &Value, limits: &Value) -> Option<Value> {
        Self::store_bases(packet, limits, false).or_else(|| Self::store_bases(packet, limits, true))
    }

    fn store_bases(packet: &Value, limits: &Value, share: bool) -> Option<Value> {
        let previous = packet.get("previous")?.as_object()?;
        let items = Self::limit(limits.get("items")?, 256)?;
        let mut budget = Self::limit(limits.get("chars")?, 1_000_000)?;
        let mut prefix = match packet.get("prefix") {
            Some(lines) => lines.as_array()?.clone(),
            None => Vec::new(),
        };
        for line in &prefix {
            budget = budget.checked_sub(line.as_str()?.strip_prefix("- ")?.chars().count())?;
        }
        let mut remaining = PROJECTION_BYTES;
        let mut bases = Vec::new();
        let mut tails = HashMap::new();
        let mut bounds = Vec::new();
        for row in packet.get("selected")?.as_array()? {
            if prefix.len() >= items {
                break;
            }
            let prior = row
                .get("replaces")
                .and_then(Value::as_str)
                .and_then(|key| previous.get(key));
            let fields = Self::base_fields(row, prior);
            let (_, size) = Self::measure(fields.clone())?;
            if size > budget {
                continue;
            }
            let files = match row.get("source_files") {
                Some(value) => value.as_array()?.as_slice(),
                None => &[],
            };
            // A clipped predecessor can displace the first sourced row.
            // Until a status check is reachable, ordinary lines are final.
            if bases.is_empty() && files.is_empty() {
                prefix.push(Value::String(format!(
                    "- {}",
                    Self::python_payload(fields)?
                )));
                budget -= size;
                continue;
            }
            if bounds.is_empty() {
                bounds.resize(items - prefix.len(), 0);
                bounds[0] = budget;
            }
            if !Self::reachable(&mut bounds, size, !files.is_empty()) {
                continue;
            }
            let base = if share {
                // The store binds every id to a unique filename. Intern the
                // remaining ordered fields, including any clipped predecessor.
                let id = row.get("id")?.as_str()?;
                if id.len() != 16
                    || !id
                        .bytes()
                        .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
                {
                    return None;
                }
                let tail = Self::python_payload(fields.skip(1))?;
                let size = tail.len();
                let next = tails.len();
                let slot = *tails.entry(tail).or_insert(next);
                remaining = remaining.checked_sub(id.len())?;
                if slot == next {
                    remaining = remaining.checked_sub(size)?;
                }
                json!([id, slot])
            } else {
                let text = Self::python_payload(fields)?;
                remaining = remaining.checked_sub(text.len())?;
                Value::String(text)
            };
            bases.push(Value::Array(vec![base, Value::Array(files.to_vec())]));
        }
        let result = if bases.is_empty() {
            Self::packet("lines", prefix)
        } else {
            if share && tails.len() == bases.len() {
                return None;
            }
            let mut packet = Self::packet("prepared", bases);
            if share {
                let mut values = vec![Value::Null; tails.len()];
                for (text, slot) in tails {
                    values[slot] = Value::String(text);
                }
                packet["tails"] = Value::Array(values);
            }
            if !prefix.is_empty() {
                packet["prefix"] = Value::Array(prefix);
            }
            packet
        };
        if MemoryJson::projection_fits(&result) {
            return Some(result);
        }
        Self::share_prepared_groups(result)
    }

    // The same ordered evidence can occur on every reachable alternative.
    // Keep each prepared string and its position, including unsourced rows.
    fn share_prepared_groups(mut packet: Value) -> Option<Value> {
        let mut rows = packet.get_mut("prepared")?.take();
        let mut groups = Vec::new();
        let mut slots = HashMap::new();
        let mut remaining = PROJECTION_BYTES;
        for pair in rows.as_array_mut()? {
            let files = pair.get_mut(1)?;
            let key = serde_json::to_string(files).ok()?;
            let size = key.len();
            let slot = *slots.entry(key).or_insert(groups.len());
            if slot == groups.len() {
                remaining = remaining.checked_sub(size)?;
                groups.push(files.take());
            }
            *files = json!(slot);
        }
        if groups.len() == rows.as_array()?.len() {
            return None;
        }
        packet["prepared"] = json!({});
        packet["prepared"]["rows"] = rows;
        packet["prepared"]["groups"] = Value::Array(groups);
        MemoryJson::projection_fits(&packet).then_some(packet)
    }

    fn targets<'a>(records: &'a [Value], indices: &[usize]) -> HashSet<&'a str> {
        indices
            .iter()
            .filter_map(|&i| records[i]["replaces"].as_str())
            .filter(|id| !id.is_empty())
            .collect()
    }

    fn candidate_filter<'a>(
        records: &'a [Value],
        parents: Option<&'a HashMap<&'a str, usize>>,
        slots: usize,
        budget: usize,
        previous: usize,
    ) -> impl FnMut(&Value, bool) -> bool + 'a {
        let mut bounds = vec![0; if parents.is_some() { slots } else { 0 }];
        if let Some(first) = bounds.first_mut() {
            *first = budget;
        }
        let mut charges = HashMap::new();
        move |row, sourced| {
            if REQUIRED.iter().any(|key| row.get(*key).is_none()) {
                return true;
            }
            let Some((_, size)) = Self::measure(Self::base_fields(row, None)) else {
                return true;
            };
            if size > budget {
                return false;
            }
            let Some(parents) = parents else {
                return true;
            };
            // Charge the last predecessor once across multiple successors.
            let target = row.get("replaces").and_then(Value::as_str).unwrap_or("");
            let cost = if let Some(&index) = parents.get(target) {
                *charges.entry(index).or_insert_with(|| {
                    let prior = Self::previous_body(records.get(index)?, previous)?;
                    Some(Self::measure([("previously", &prior)].into_iter())?.1)
                })
            } else {
                // The checked index covers every target. A dangling link
                // contributes no previous text, just like an absent link.
                Some(0)
            };
            Self::reachable(
                &mut bounds,
                size + cost.unwrap_or(0),
                sourced || cost.is_none(),
            )
        }
    }

    // Only the caller can check workspace state. Reuse this ranking and send
    // the predecessor bodies needed for the bounded renderer.
    fn handoff(
        payload: &Value,
        indices: &[usize],
        rendered: Option<(usize, Vec<Value>)>,
        parents: Option<HashMap<&str, usize>>,
    ) -> Option<Value> {
        let records = payload.get("records")?.as_array()?;
        let limits = payload.get("limits")?;
        let previous_limit = Self::limit(limits.get("previous")?, 1_000_000)?;
        if limits.as_object()?.len() != 3 || previous_limit == 0 {
            return None;
        }
        let start = rendered.as_ref().map_or(0, |(end, _)| *end);
        let indices = indices.get(start..)?;
        let indexed = payload.get("indexed").is_some();
        let prepared = payload.get("prepared").is_some();
        let mut packet = if indexed {
            Self::indexed_packet(records, indices, parents, prepared)
        } else {
            Self::store_packet(records, indices, previous_limit)?
        };
        if let Some((_, lines)) = rendered {
            packet["prefix"] = Value::Array(lines);
        }
        if prepared && indexed {
            if let Some((bases, alternatives)) = Self::indexed_bases(&packet, records, limits) {
                packet["bases"] = bases;
                if let Some(extra) = alternatives {
                    packet["alternatives"] = extra;
                    if MemoryJson::projection_fits(&packet) {
                        return Some(packet);
                    }
                    packet.as_object_mut()?.remove("alternatives");
                }
                if !MemoryJson::projection_fits(&packet) {
                    packet.as_object_mut()?.remove("bases");
                }
            }
        } else if prepared {
            if let Some(bases) = Self::prepare_store(&packet, limits) {
                return Some(bases);
            }
        }
        Some(packet)
    }

    fn indexed_packet(
        records: &[Value],
        indices: &[usize],
        parents: Option<HashMap<&str, usize>>,
        prepared: bool,
    ) -> Value {
        // Preloaded callers already own every row and predecessor.
        // Return positions so duplicate ids retain their original evidence.
        if let Some(mut prior) = parents {
            let targets = Self::targets(records, indices);
            prior.retain(|id, _| targets.contains(*id));
            if prior.len() == targets.len() {
                return json!({"indices":indices, "parents":prior});
            }
            if prepared {
                return json!({"indices":indices, "parents":prior, "missing_parents":true});
            }
        }
        json!({"indices": indices})
    }

    fn store_packet(records: &[Value], indices: &[usize], previous_limit: usize) -> Option<Value> {
        if records.iter().any(|row| !row["id"].is_string()) {
            return None;
        }
        let by_id = Self::predecessors(
            records,
            indices
                .iter()
                .filter_map(|&i| records[i].get("replaces")?.as_str())
                .collect(),
        );
        let mut previous = Map::new();
        let mut selected = Vec::with_capacity(indices.len());
        for &index in indices {
            let row = records.get(index)?;
            if let Some(id) = row.get("replaces").and_then(Value::as_str) {
                if let Some(old) = by_id.get(id) {
                    previous.insert(id.to_owned(), Self::previous_body(old, previous_limit)?);
                }
            }
            let mut fields = Map::new();
            for key in REQUIRED
                .into_iter()
                .chain(OPTIONAL)
                .chain(["replaces", "source_files"])
            {
                if let Some(value) = row.get(key) {
                    fields.insert(key.to_owned(), value.clone());
                }
            }
            selected.push(Value::Object(fields));
        }
        let mut packet = Self::packet("selected", selected);
        packet["previous"] = Value::Object(previous);
        Some(packet)
    }

    fn packet(key: &str, rows: Vec<Value>) -> Value {
        let mut packet = json!({});
        packet[key] = Value::Array(rows);
        packet
    }

    fn project(
        records: &[Value],
        indices: &[usize],
        limits: &Value,
        render: bool,
    ) -> Option<Vec<Value>> {
        Self::projector(records, limits, render, |row, prior, text, _, _| {
            if let Some(text) = text {
                return Value::String(format!("- {text}"));
            }
            let mut fields: Map<String, Value> = REQUIRED
                .into_iter()
                .chain(OPTIONAL)
                .filter_map(|key| row.get(key).map(|value| (key.to_owned(), value.clone())))
                .collect();
            if let Some(previous) = prior {
                fields.insert("previously".to_owned(), previous);
            }
            Value::Object(fields)
        })?(indices)
    }

    pub(crate) fn projector<'a, T: 'a>(
        records: &'a [Value],
        limits: &Value,
        render: bool,
        emit: impl Fn(&'a Value, Option<Value>, Option<String>, usize, usize) -> T + 'a,
    ) -> Option<impl Fn(&[usize]) -> Option<Vec<T>> + 'a> {
        let limits = limits.as_object()?;
        if limits.len() != 3 {
            return None;
        }
        let items = Self::limit(limits.get("items")?, 256)?;
        let budget = Self::limit(limits.get("chars")?, 1_000_000)?;
        let previous = Self::limit(limits.get("previous")?, 1_000_000)?;
        if previous == 0 {
            return None;
        }
        let mut targets = HashSet::new();
        for row in records {
            let fields = row.as_object()?;
            for key in REQUIRED.into_iter().chain(["status", "scope"]) {
                fields.get(key)?.as_str()?;
            }
            for key in OPTIONAL {
                if let Some(value) = fields.get(key) {
                    value.as_str()?;
                }
            }
            if let Some(files) = fields.get("source_files") {
                files.as_array()?;
            }
            if let Some(target) = fields.get("replaces").and_then(Value::as_str) {
                targets.insert(target);
            }
            // The reference lookup uses an empty id for absent links.
            if fields.get("id")?.as_str()?.is_empty() {
                targets.insert("");
            }
        }
        let by_id = Self::predecessors(records, targets);
        // The store and limits are shared. Each query has its own budget.
        Some(move |indices: &[usize]| {
            let mut result = Vec::new();
            let mut used = 0;
            for &index in indices {
                if result.len() >= items {
                    break;
                }
                let row = records.get(index)?;
                // Only emitted candidates require a workspace status check. A
                // predecessor contributes its body alone, even in a mixed store.
                if let Some(files) = row.get("source_files") {
                    if !files.as_array()?.is_empty() {
                        return None;
                    }
                }
                let fields = REQUIRED
                    .into_iter()
                    .chain(OPTIONAL)
                    .filter_map(|key| row.get(key).map(|value| (key, value)));
                // Each key adds six punctuation characters plus a separator
                // (the braces cover the first separator). JSON escaping can
                // only increase the scalar count. Validate sources first.
                let mut minimum = 0;
                for (key, value) in fields.clone() {
                    minimum += key.len() + 8 + value.as_str()?.len().div_ceil(4);
                }
                if minimum > budget - used {
                    continue;
                }
                let target = row.get("replaces").and_then(Value::as_str).unwrap_or("");
                let prior = match by_id.get(target) {
                    Some(old) => Some(Self::previous_body(old, previous)?),
                    None => None,
                };
                let fields = fields.chain(prior.as_ref().map(|value| ("previously", value)));
                let (payload, bytes, size) = if render {
                    let text = Self::python_payload(fields)?;
                    let size = text.chars().count();
                    let bytes = text.len();
                    (Some(text), bytes, size)
                } else {
                    let (bytes, size) = Self::measure(fields)?;
                    (None, bytes, size)
                };
                if used + size <= budget {
                    used += size;
                    result.push(emit(row, prior, payload, bytes, size));
                }
            }
            Some(result)
        })
    }

    pub(crate) fn predecessors<'a>(
        records: &'a [Value],
        targets: HashSet<&'a str>,
    ) -> HashMap<&'a str, &'a Value> {
        Self::predecessor_map(records, targets, |_, row| row)
    }

    fn predecessor_map<'a, T>(
        records: &'a [Value],
        mut targets: HashSet<&'a str>,
        project: impl Fn(usize, &'a Value) -> T,
    ) -> HashMap<&'a str, T> {
        let mut found = HashMap::with_capacity(targets.len());
        // A reverse scan makes the last duplicate authoritative. No links
        // means no index allocation and no record lookups.
        for (index, row) in records.iter().enumerate().rev() {
            if targets.is_empty() {
                break;
            }
            if let Some(id) = row.get("id").and_then(Value::as_str) {
                if targets.remove(id) {
                    found.insert(id, project(index, row));
                }
            }
        }
        found
    }

    // The lexical query already supplied body text. Clip once per unique
    // predecessor. Sparse listings and joined terms have no body boundary.
    // Preloaded ranking already validated the joined text and bounded every
    // fragment expansion. Resolve only slots used by selected predecessors.
    fn joined_body(
        table: &Value,
        decoded: Option<&[String]>,
        slot: usize,
        end: &Value,
    ) -> Option<String> {
        let joined;
        let text = if let Some(texts) = decoded {
            texts.get(slot)?.as_str()
        } else {
            let parts = table.get("parts")?.as_array()?;
            joined = table
                .get("entries")?
                .get(slot)?
                .as_array()?
                .iter()
                .map(|i| parts.get(usize::try_from(i.as_u64()?).ok()?)?.as_str())
                .collect::<Option<Vec<_>>>()?
                .join(" ");
            joined.as_str()
        };
        let mut chars = text.chars();
        let end = usize::try_from(end.as_u64()?).ok()?;
        let body = chars.by_ref().take(end).collect::<String>();
        (chars.next()? == ' ' && chars.any(|c| c == ' ')).then_some(body)
    }

    fn cli_previous(
        ranking: &Value,
        records: &[Value],
        result: &Value,
        ends: Option<&Value>,
    ) -> Option<Value> {
        let positions = result.get("parent_indices")?.as_array()?;
        if positions.is_empty() {
            return None;
        }
        let mut decoded = None;
        let joined = if let Some(ends) = ends {
            let ends = ends.as_array()?;
            let table = ranking.get("lexical")?;
            let count = if let Some(encoded) = table.as_str() {
                let texts: Vec<String> =
                    serde_json::from_slice(&MemoryJson::base64_bytes(encoded)?).ok()?;
                let count = texts.len();
                decoded = Some(texts);
                count
            } else {
                table.get("entries")?.as_array()?.len()
            };
            if ends.len() != count || !ends.iter().all(Value::is_u64) {
                return None;
            }
            Some((table, ends))
        } else {
            None
        };
        let mut previous = Vec::with_capacity(positions.len());
        let mut remaining = PROJECTION_BYTES;
        for position in positions {
            let row = records.get(usize::try_from(position.as_u64()?).ok()?)?;
            let body_text;
            let body = match (row.get("slot"), joined) {
                (Some(slot), Some((table, ends))) => {
                    let slot = usize::try_from(slot.as_u64()?).ok()?;
                    body_text =
                        Self::joined_body(table, decoded.as_deref(), slot, ends.get(slot)?)?;
                    body_text.as_str()
                }
                (Some(slot), None) => {
                    let slot = usize::try_from(slot.as_u64()?).ok()?;
                    ranking
                        .get("lexical")?
                        .as_array()?
                        .get(slot)?
                        .as_array()?
                        .first()?
                        .as_str()?
                }
                (None, None) => row.get("body")?.as_str()?,
                (None, Some(_)) => return None,
            };
            let clipped = Self::clip_body(body, 160)?;
            remaining = remaining.checked_sub(clipped.as_str()?.len() + 3)?;
            previous.push(clipped);
        }
        Some(Value::Array(previous))
    }

    pub(crate) fn previous_body(record: &Value, limit: usize) -> Option<Value> {
        Self::clip_body(record.get("body")?.as_str()?, limit)
    }

    fn clip_body(body: &str, limit: usize) -> Option<Value> {
        let mut chars = body.chars();
        let mut prefix: String = chars.by_ref().take(limit.checked_sub(1)?).collect();
        if let Some(last) = chars.next() {
            prefix.push(if chars.next().is_some() { '…' } else { last });
        }
        Some(Value::String(prefix))
    }

    fn limit(value: &Value, max: usize) -> Option<usize> {
        let n = usize::try_from(value.as_u64()?).ok()?;
        (n <= max).then_some(n)
    }

    fn measure<'a>(
        fields: impl Iterator<Item = (&'static str, &'a Value)>,
    ) -> Option<(usize, usize)> {
        let mut bytes = 0;
        let mut chars = 0;
        for (key, value) in fields {
            // Key, four quotes, colon-space and comma-space. The opening and
            // closing braces replace the final separator for nonempty rows.
            let text = value.as_str()?;
            bytes += key.len() + 8 + text.len();
            chars += key.len() + 8;
            for c in text.chars() {
                let extra = match c {
                    '"' | '\\' | '\u{08}' | '\t' | '\n' | '\u{0c}' | '\r' => 1,
                    '\0'..='\u{1f}' => 5,
                    _ => 0,
                };
                bytes += extra;
                chars += 1 + extra;
            }
        }
        Some((bytes, chars))
    }

    fn python_payload<'a>(
        fields: impl Iterator<Item = (&'static str, &'a Value)>,
    ) -> Option<String> {
        // Keys are fixed ASCII literals. Only string values enter this profile.
        let mut bytes = Vec::new();
        bytes.push(b'{');
        for (index, (key, value)) in fields.enumerate() {
            if index != 0 {
                bytes.extend_from_slice(b", ");
            }
            bytes.push(b'"');
            bytes.extend_from_slice(key.as_bytes());
            bytes.extend_from_slice(b"\": ");
            serde_json::to_writer(&mut bytes, value.as_str()?).ok()?;
        }
        bytes.push(b'}');
        String::from_utf8(bytes).ok()
    }
}

#[cfg(test)]
#[path = "memory_context_tests.rs"]
mod tests;

#[test]
fn all_matches_skip_display_limits_and_keep_last_and_dangling_targets() {
    let mut request = json!({"all_matches":true, "ranking":{
        "scope":"task", "today":"2026-12-22", "unicode":MemoryTerms::version(),
        "sparse":true, "packed":true, "context":["",""],
        "profiles":[["active","task","2099-01-01"],["retired","task","2099-01-01"]],
        "records":[["old",1,null], ["b",0,"absent"], ["c",0,"old"], ["d",0,null],
                   ["a",0,"old"], ["old",1,null]]
    }});
    assert_eq!(
        MemoryContext::evaluate(&request),
        Some(json!({
            "candidates":[4,1,2,3], "parent_indices":[5], "missing_parents":true
        }))
    );
    for bad in [json!(false), json!(1), Value::Null] {
        request["all_matches"] = bad;
        assert!(MemoryContext::evaluate(&request).is_none());
    }
    request["all_matches"] = json!(true);
    request["limits"] = json!({});
    assert!(MemoryContext::evaluate(&request).is_none());
    request.as_object_mut().unwrap().remove("limits");
    request["ranking"]["records"][0][0] = json!("");
    assert!(MemoryContext::evaluate(&request).is_none());
}

#[test]
fn cli_previous_preserves_last_duplicate_and_clips_exact_unicode_boundaries() {
    let long = "한😀".repeat(100);
    let mut request = json!({"all_matches":true,"ranking":{
        "scope":"task","today":"2026-12-22","unicode":MemoryTerms::version(),
        "context":["word",""], "lexical":[["word","s",""],[long,"s",""]],
        "records":[{"id":"old","status":"retired","scope":"task","review_on":"2099-01-01","slot":0},
                   {"id":"a","status":"active","scope":"task","review_on":"2099-01-01","slot":0,"replaces":"old"},
                   {"id":"b","status":"active","scope":"task","review_on":"2099-01-01","slot":0,"replaces":"old"},
                   {"id":"old","status":"retired","scope":"task","review_on":"2099-01-01","slot":1}]
    }});
    assert_eq!(
        MemoryContext::evaluate(&request),
        Some(json!({"candidates":[1,2],
        "parent_indices":[3], "previous":[format!("{}한…","한😀".repeat(79))]}))
    );
    let ranking = request["ranking"].as_object_mut().unwrap();
    ranking.remove("lexical");
    let rows = ranking.get_mut("records").unwrap().as_array_mut().unwrap();
    for row in rows.iter_mut() {
        row.as_object_mut().unwrap().remove("slot");
        row["body"] = json!("word");
        row["source"] = json!("s");
    }
    rows[3]["body"] = json!("한".repeat(160));
    let result = MemoryContext::evaluate(&request).unwrap();
    assert_eq!(result["previous"], json!(["한".repeat(160)]));
}

#[test]
fn oversized_prepared_evidence_keeps_all_reachable_rows_and_bounded_text() {
    let first = json!([{"path":"한".repeat(260),"blob":"a".repeat(40)}]);
    let other = json!([{"blob":"b".repeat(64),"path":"docs"}]);
    let mut selected = Vec::new();
    for i in 0..1500 {
        let mut row = json!({"id":format!("{i:016x}"),"body":"한","source":"s",
            "review_on":"2099-01-01","replaces":"old"});
        row["source_files"] = if i == 1 { other.clone() } else { first.clone() };
        selected.push(row);
    }
    let prefix =
        json!([r#"- {"id": "prefix", "body": "ok", "source": "s", "review_on": "2099-01-01"}"#]);
    let input = json!({"selected":selected,"previous":{"old":"한…"},"prefix":prefix});
    let limits = json!({"items":3,"chars":1200,"previous":2});
    let output = MemoryContext::prepare_store(&input, &limits).unwrap();
    assert!(MemoryJson::projection_fits(&output));
    assert_eq!(output["prefix"], prefix);
    assert_eq!(output["prepared"]["groups"], json!([first, other]));
    let rows = output["prepared"]["rows"].as_array().unwrap();
    assert_eq!(rows.len(), selected.len());
    for (i, pair) in rows.iter().enumerate() {
        let fields: Value = serde_json::from_str(pair[0].as_str().unwrap()).unwrap();
        assert_eq!(fields["id"], selected[i]["id"]);
        assert_eq!(fields["previously"], "한…");
        assert_eq!(pair[1], usize::from(i == 1));
    }
}

#[test]
fn prepared_store_keeps_source_metadata_out_of_json_and_bounds_previous_expansion() {
    let old = json!({"id":"z","body":"한😀old","source":"s","scope":"task","status":"active","review_on":"2099-01-01"});
    let mut row = old.clone();
    row["id"] = json!("a");
    row["body"] = json!("a\n\"b");
    row["replaces"] = json!("z");
    row["source_files"] = json!([{"path":"p","blob":"a".repeat(40)}]);
    let mut request = json!({"records":[old,row],"scope":"task","today":"2026-01-01","context":"",
        "unicode":MemoryTerms::version(),"limits":{"items":3,"chars":1200,"previous":3},
        "render":true,"evidence":true,"prefix":true,"prepared":true});
    let result = MemoryContext::evaluate(&request).unwrap();
    assert_eq!(
        result["prepared"][0][0],
        r#"{"id": "a", "body": "a\n\"b", "source": "s", "review_on": "2099-01-01", "previously": "한😀…"}"#
    );
    assert_eq!(
        result["prepared"][0][1],
        request["records"][1]["source_files"]
    );
    request["indexed"] = json!(true);
    assert!(MemoryContext::evaluate(&request).is_none());
    let oversized = json!({"previous":{"a":"\"".repeat(PROJECTION_BYTES/3)}, "selected":[{"replaces":"a","id":"b"}]});
    let limits = json!({"items":3,"chars":1_000_000,"previous":1_000_000});
    assert!(MemoryContext::prepare_store(&oversized, &limits).is_none());
}
