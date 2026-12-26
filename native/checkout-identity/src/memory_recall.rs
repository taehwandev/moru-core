//! owner: MemoryRecall; allowed imports: JSON/std/MemoryTerms/MemoryRecord/MemoryJson; forbidden imports:
//! filesystem, writes, provider and lifecycle authority; callers/tests: private
//! recall process; verification: source eligibility/rank/negative-input oracles.
use crate::{memory_json::MemoryJson, memory_record::MemoryRecord, memory_terms::MemoryTerms};
use serde_json::{json, Value};
use std::borrow::Cow;
use std::collections::{BTreeMap, BTreeSet};
pub(crate) struct MemoryRecall;

impl MemoryRecall {
    pub(crate) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
        if operation == "applicability-scores" {
            return Self::applicability_scores(payload);
        }
        if operation == "recall" {
            let ranking = Self::ranking_packet(payload)?;
            return Some(json!({"indices":Self::preloaded(&ranking)?}));
        }
        let object = payload.as_object()?;
        if object.get("unicode")?.as_str()? != MemoryTerms::version() {
            return None;
        }
        match operation {
            "terms" if object.len() == 2 => {
                let (words, paths, modules) = MemoryTerms::terms(object.get("text")?.as_str()?);
                Some(json!({"words":words,"paths":paths,"modules":modules}))
            }
            _ => None,
        }
    }

    // Python has already tokenized these fields, so no Unicode table match is needed.
    fn applicability_scores(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|obj| obj.len() == 2)?;
        let rows = obj.get("rows")?.as_array()?;
        if rows.is_empty() || rows.len() > 256 {
            return None;
        }
        let query = serde_json::from_value(obj.get("query")?.clone()).ok()?;
        let mut scores = Vec::with_capacity(rows.len());
        for row in rows {
            let terms = serde_json::from_value(row.clone()).ok()?;
            scores.push(MemoryTerms::overlap(&terms, &query));
        }
        Some(json!({"scores": scores}))
    }

    // Only the two preloaded paths accept positional metadata. Keep store
    // profiles separate and restore the same rows for predecessor lookup.
    pub(super) fn ranking_packet(payload: &Value) -> Option<Cow<'_, Value>> {
        let Some(packed) = payload.get("packed") else {
            return Some(Cow::Borrowed(payload));
        };
        let search = payload.get("lexical").is_some();
        if !packed.as_bool()? || search == payload.get("sparse").is_some() {
            return None;
        }
        let mut result = payload.clone();
        result.as_object_mut()?.remove("packed");
        let profiles = result.as_object_mut()?.remove("profiles");
        let profiles = match profiles.as_ref() {
            Some(value) => Some(Self::profiles(value)?),
            None => None,
        };
        let ids = result.as_object_mut()?.remove("id_bytes");
        let chunks = result.as_object_mut()?.remove("id_chunks");
        let records = result.get_mut("records")?.as_array_mut()?;
        if let Some(table) = chunks {
            if ids.is_some() || profiles.is_none() {
                return None;
            }
            Self::restore_chunks(&table, records.iter_mut())?;
        }
        if let Some(encoded) = ids {
            profiles.as_ref()?;
            Self::restore_ranked_identifiers(&encoded, records, 1 + usize::from(search))?;
        }
        for row in records {
            let cells = row.as_array()?;
            let link = if profiles.is_some() { 2 } else { 4 };
            if cells.len() != link + 1 + usize::from(search) {
                return None;
            }
            let mut fields = Self::ranking_fields(&cells[..=link], profiles.as_deref())?;
            if search {
                fields["slot"] = Value::from(cells[link + 1].as_u64()?);
            }
            *row = fields;
        }
        Some(Cow::Owned(result))
    }

    // Each explicit reference expands to at most four Unicode scalars.
    // Rebuild exact strings so empty ids, prefix comparisons and duplicate
    // scoring still use the ordinary ranking and predecessor rules.
    pub(super) fn restore_chunks<'a>(
        table: &Value,
        records: impl IntoIterator<Item = &'a mut Value>,
    ) -> Option<()> {
        Self::restore_chunk_columns(table, records, &[0, 2])
    }

    pub(super) fn restore_chunk_columns<'a>(
        table: &Value,
        records: impl IntoIterator<Item = &'a mut Value>,
        columns: &[usize],
    ) -> Option<()> {
        let binary = table.is_object();
        let table = if binary {
            if table.as_object()?.len() != 1 {
                return None;
            }
            table.get("binary")?
        } else {
            table
        };
        let decoded;
        let table = if let Some(encoded) = table.as_str() {
            decoded = Value::from(MemoryJson::utf8_texts(encoded, 4)?);
            &decoded
        } else {
            table
        };
        let parts = table
            .as_array()?
            .iter()
            .map(|value| {
                let text = value.as_str()?;
                let length = text.chars().count();
                (1..=4).contains(&length).then_some((text, length))
            })
            .collect::<Option<Vec<_>>>()?;
        let width = match parts.len() {
            0..=256 => 1,
            257..=65536 => 2,
            _ => 3,
        };
        // Retain the sender's minimum three ASCII bytes per reference
        // even when the binary indices occupy fewer bytes on the wire.
        let mut remaining: usize = 1024 * 1024 / 3;
        for row in records {
            let cells = row.as_array_mut()?;
            for &index in columns {
                let cell = cells.get_mut(index)?;
                if index == 2 && cell.is_null() {
                    continue;
                }
                let text = if binary {
                    let bytes = MemoryJson::base64_bytes(cell.as_str()?)?;
                    if bytes.len() % width != 0 {
                        return None;
                    }
                    remaining = remaining.checked_sub(bytes.len() / width)?;
                    let slots = bytes.chunks_exact(width).map(|chunk| {
                        Some(chunk.iter().fold(0usize, |n, &b| (n << 8) | usize::from(b)))
                    });
                    Self::chunk_text(&parts, slots)?
                } else {
                    let slots = cell
                        .as_array()?
                        .iter()
                        .map(|v| usize::try_from(v.as_u64()?).ok());
                    Self::chunk_text(&parts, slots)?
                };
                *cell = Value::String(text);
            }
        }
        Some(())
    }

    fn chunk_text(
        parts: &[(&str, usize)],
        mut slots: impl ExactSizeIterator<Item = Option<usize>>,
    ) -> Option<String> {
        let mut text = String::new();
        while let Some(slot) = slots.next() {
            let &(part, length) = parts.get(slot?)?;
            if length != 4 && slots.len() != 0 {
                return None;
            }
            text.push_str(part);
        }
        Some(text)
    }

    // Row positions refer only to the original eight-byte IDs. Repeated
    // IDs remain separate rows for ranking and last-parent lookup.
    fn row_identifiers(ids: &Value, targets: &Value) -> Option<Vec<u8>> {
        let ids = MemoryJson::base64_bytes(ids.as_str()?)?;
        let bytes = MemoryJson::base64_bytes(targets.as_str()?)?;
        if ids.is_empty() || ids.len() % 8 != 0 || bytes.len() < ids.len() / 8 * 3 {
            return None;
        }
        let mut targets = bytes.as_slice();
        let mut stream = Vec::with_capacity(ids.len() / 8 * 17);
        for id in ids.chunks_exact(8) {
            let &[a, b, c] = targets.get(..3)? else {
                return None;
            };
            targets = &targets[3..];
            let code = u32::from_be_bytes([0, a, b, c]);
            stream.push(u8::from(code != 0));
            stream.extend_from_slice(id);
            match code {
                0 => (),
                0xffffff => {
                    stream.extend_from_slice(targets.get(..8)?);
                    targets = &targets[8..];
                }
                index => {
                    let end = usize::try_from(index).ok()?.checked_mul(8)?;
                    stream.extend_from_slice(ids.get(end - 8..end)?);
                }
            }
        }
        targets.is_empty().then_some(stream)
    }

    // Sparse links bind one original position to a literal target ID.
    // Zero is a valid source position and a valid target, including forks.
    fn sparse_identifiers(ids: &Value, links: &Value) -> Option<Vec<u8>> {
        let ids = MemoryJson::base64_bytes(ids.as_str()?)?;
        let links = MemoryJson::base64_bytes(links.as_str()?)?;
        if ids.is_empty() || ids.len() % 8 != 0 || links.len() % 11 != 0 {
            return None;
        }
        let mut pending = links.chunks_exact(11).peekable();
        let mut stream = Vec::with_capacity(ids.len() / 8 * 9 + links.len() / 11 * 8);
        for (index, id) in ids.chunks_exact(8).enumerate() {
            let linked = if let Some(link) = pending.peek() {
                let position = u32::from_be_bytes([0, link[0], link[1], link[2]]) as usize;
                if position < index {
                    return None;
                }
                position == index
            } else {
                false
            };
            stream.push(u8::from(linked));
            stream.extend_from_slice(id);
            if linked {
                stream.extend_from_slice(&pending.next()?[3..]);
            }
        }
        pending.next().is_none().then_some(stream)
    }

    // Each pair uses one-based u16 slots in first-appearance order. Expand
    // to the existing byte stream so every caller keeps its row validation.
    fn identifier_stream(encoded: &Value) -> Option<Vec<u8>> {
        if let Some(text) = encoded.as_str() {
            return MemoryJson::base64_bytes(text);
        }
        if encoded.as_object()?.len() != 2 {
            return None;
        }
        if let Some(ids) = encoded.get("by_row") {
            if let Some(links) = encoded.get("sparse") {
                return Self::sparse_identifiers(ids, links);
            }
            return Self::row_identifiers(ids, encoded.get("targets")?);
        }
        let pool = MemoryJson::base64_bytes(encoded.get("pool")?.as_str()?)?;
        let refs = MemoryJson::base64_bytes(encoded.get("refs")?.as_str()?)?;
        if pool.is_empty() || pool.len() % 8 != 0 || refs.len() % 4 != 0 {
            return None;
        }
        let mut seen = 0;
        let mut stream = Vec::with_capacity(refs.len() / 4 * 9);
        for pair in refs.chunks_exact(4) {
            let id = u16::from_be_bytes([pair[0], pair[1]]);
            let link = u16::from_be_bytes([pair[2], pair[3]]);
            stream.push(u8::from(link != 0));
            for slot in [id, link].into_iter().take(1 + usize::from(link != 0)) {
                let slot = usize::from(slot);
                if slot == 0 || slot > seen + 1 {
                    return None;
                }
                seen = seen.max(slot);
                stream.extend_from_slice(pool.get((slot - 1) * 8..slot * 8)?);
            }
        }
        (seen * 8 == pool.len()).then_some(stream)
    }

    // Short dictionaries can use a fraction of a byte per position. Check
    // the count against the ID stream before expanding any references.
    fn ranked_slots(value: &Value, size: usize, limit: usize) -> Option<Vec<u8>> {
        if let Some(text) = value.as_str() {
            return MemoryJson::base64_bytes(text);
        }
        let bits: usize = match size {
            2 => 1,
            3..=4 => 2,
            5..=16 => 4,
            _ => return None,
        };
        let count = usize::try_from(value.get("count")?.as_u64()?).ok()?;
        if value.as_object()?.len() != 2 || count <= size || count > limit {
            return None;
        }
        let bytes = MemoryJson::base64_bytes(value.get("packed")?.as_str()?)?;
        let used = count.checked_mul(bits)?;
        let padding = (8 - used % 8) % 8;
        if bytes.len() != used.checked_add(padding)? / 8
            || *bytes.last()? & ((1u8 << padding) - 1) != 0
        {
            return None;
        }
        let mask = (1u8 << bits) - 1;
        Some(
            (0..count)
                .map(|i| {
                    let offset = i * bits;
                    (bytes[offset / 8] >> (8 - bits - offset % 8)) & mask
                })
                .collect(),
        )
    }

    // Each position names a tuple of non-id slots in first-appearance order.
    // Verify the dictionary and bound the expansion before cloning any row.
    fn restore_slot_rows(
        encoded: &Value,
        rows: &[Value],
        width: usize,
        limit: usize,
    ) -> Option<Vec<Value>> {
        if encoded.as_object()?.len() != 2 || rows.is_empty() || rows.len() > 256 {
            return None;
        }
        for (i, row) in rows.iter().enumerate() {
            let cells = row.as_array()?;
            if cells.len() != width || !cells.iter().all(Value::is_u64) || rows[..i].contains(row) {
                return None;
            }
        }
        let slots = Self::ranked_slots(encoded.get("slots")?, rows.len(), limit)?;
        if slots.len() <= rows.len() || slots.len() > limit {
            return None;
        }
        let mut seen = 0;
        let mut expanded = Vec::with_capacity(slots.len());
        for slot in slots {
            let index = usize::from(slot);
            if index > seen {
                return None;
            }
            seen = seen.max(index + 1);
            expanded.push(rows.get(index)?.clone());
        }
        if seen != rows.len() {
            return None;
        }
        Some(expanded)
    }

    // Runs cover profile and optional lexical/detail slots only. Every
    // expanded position must still consume one complete identifier and link.
    pub(super) fn restore_ranked_identifiers(
        encoded: &Value,
        rows: &mut Vec<Value>,
        width: usize,
    ) -> Option<()> {
        if encoded.get("slots").is_none() && encoded.get("runs").is_none() {
            return Self::restore_identifiers(encoded, rows);
        }
        let bytes = Self::identifier_stream(encoded.get("ids")?)?;
        // A linked ID always includes a presence byte, even without a target.
        let mut expanded = Self::repeated_rows(encoded, rows, width, bytes.len() / 9)?;
        Self::restore_stream(&bytes, &mut expanded)?;
        *rows = expanded;
        Some(())
    }

    // The caller derives the expansion bound from the actual ID stream
    // and checks exact consumption before accepting any expanded rows.
    pub(super) fn repeated_rows(
        encoded: &Value,
        rows: &[Value],
        width: usize,
        limit: usize,
    ) -> Option<Vec<Value>> {
        encoded.get("ids")?;
        if encoded.get("slots").is_some() {
            return Self::restore_slot_rows(encoded, rows, width, limit);
        }
        let runs = encoded.get("runs")?.as_array()?;
        if encoded.as_object()?.len() != 2 || runs.is_empty() || runs.len() != rows.len() {
            return None;
        }
        let mut expanded = Vec::new();
        for (row, count) in rows.iter().zip(runs) {
            let count = usize::try_from(count.as_u64()?).ok()?;
            let end = expanded.len().checked_add(count)?;
            let cells = row.as_array()?;
            if count == 0
                || end > limit
                || cells.len() != width
                || !cells.iter().all(Value::is_u64)
                || expanded.last() == Some(row)
            {
                return None;
            }
            expanded.resize(end, row.clone());
        }
        if expanded.len() == rows.len() {
            return None;
        }
        Some(expanded)
    }

    pub(super) fn restore_identifiers<'a>(
        encoded: &Value,
        records: impl IntoIterator<Item = &'a mut Value>,
    ) -> Option<()> {
        Self::restore_stream(&Self::identifier_stream(encoded)?, records)
    }

    fn next_identifiers(stream: &mut &[u8]) -> Option<(Value, Value)> {
        fn next_id(stream: &mut &[u8]) -> Option<Value> {
            let id = u64::from_be_bytes(stream.get(..8)?.try_into().ok()?);
            *stream = &stream[8..];
            Some(Value::String(format!("{id:016x}")))
        }
        let (&linked, rest) = stream.split_first()?;
        *stream = rest;
        let id = next_id(stream)?;
        let link = match linked {
            0 => Value::Null,
            1 => next_id(stream)?,
            _ => return None,
        };
        Some((id, link))
    }

    // Standalone replacement queries have no other columns. Only complete
    // identifier pairs in the validated stream can create an output row.
    pub(super) fn replacement_rows(encoded: &Value) -> Option<Vec<Value>> {
        let bytes = Self::identifier_stream(encoded)?;
        let mut stream = bytes.as_slice();
        let mut rows = Vec::new();
        while !stream.is_empty() {
            let (id, link) = Self::next_identifiers(&mut stream)?;
            rows.push(json!({"id":id,"replaces":link}));
        }
        (!rows.is_empty()).then_some(rows)
    }

    fn restore_stream<'a>(
        mut stream: &[u8],
        records: impl IntoIterator<Item = &'a mut Value>,
    ) -> Option<()> {
        for row in records {
            let cells = row.as_array_mut()?;
            if cells.is_empty() {
                return None;
            }
            let (id, link) = Self::next_identifiers(&mut stream)?;
            cells.insert(0, id);
            cells.insert(2, link);
        }
        stream.is_empty().then_some(())
    }

    pub(super) fn ranking_fields(cells: &[Value], profiles: Option<&[&[Value]]>) -> Option<Value> {
        let (id, tail) = cells.split_first()?;
        let (link, profile) = tail.split_last()?;
        let profile = match (profiles, profile) {
            (Some(table), [slot]) => *table.get(usize::try_from(slot.as_u64()?).ok()?)?,
            (None, [_, _, _]) => profile,
            _ => return None,
        };
        let mut row = json!({"id":id.as_str()?});
        for (key, value) in ["status", "scope", "review_on"].into_iter().zip(profile) {
            row[key] = Value::from(value.as_str()?);
        }
        if !link.is_null() {
            row["replaces"] = Value::from(link.as_str()?);
        }
        Some(row)
    }

    // Check even unused entries and bound expansion before copying a profile
    // to many positions. Eligibility still runs against the original rows.
    pub(super) fn profiles(value: &Value) -> Option<Vec<&[Value]>> {
        let mut profiles = Vec::new();
        for entry in value.as_array()? {
            let cells = entry.as_array()?.as_slice();
            let [status, scope, review] = cells else {
                return None;
            };
            if !matches!(
                status.as_str()?,
                "active" | "pending" | "approved" | "retired"
            ) || !MemoryRecord::scope(scope.as_str()?)
                || !MemoryRecord::date(review.as_str()?)
            {
                return None;
            }
            profiles.push(cells);
        }
        Some(profiles)
    }

    pub(super) fn preloaded(payload: &Value) -> Option<Vec<usize>> {
        if let Some(table) = payload.get("lexical") {
            return Self::shared_search(payload, table);
        }
        Self::rank_packet(payload, payload.get("sparse").is_some())
    }

    // Legacy callers provide one string. Keep empty parts and separators
    // exactly as Python's " ".join((request, summary, *paths)).
    pub(super) fn query_text(value: &Value, allow_parts: bool) -> Option<Cow<'_, str>> {
        match value {
            Value::String(text) => Some(Cow::Borrowed(text.as_str())),
            Value::Array(parts) if allow_parts && parts.len() >= 2 => {
                let mut text = parts[0].as_str()?.to_owned();
                for part in &parts[1..] {
                    text.push(' ');
                    text.push_str(part.as_str()?);
                }
                Some(Cow::Owned(text))
            }
            _ => None,
        }
    }

    pub(crate) fn rank_payload(payload: &Value) -> Option<Vec<usize>> {
        // Store profiles must never accept a caller-supplied sparse flag.
        Self::rank_packet(payload, false)
    }

    fn shared_search(payload: &Value, table: &Value) -> Option<Vec<usize>> {
        if payload.as_object()?.len() != 6
            || payload.get("unicode")?.as_str()? != MemoryTerms::version()
        {
            return None;
        }
        let context = Self::query_text(payload.get("context")?, true)?;
        if context
            .chars()
            .all(crate::python_text::PythonText::whitespace)
        {
            return None;
        }
        const LIMIT: usize = 500 + 200 + 160 + 4 * 300 + 6;
        let query = MemoryTerms::terms(&context);
        if let Some(encoded) = table.as_str() {
            // Distinct rows retain the exact body/source/applicability/path
            // separators. Score the joined text directly, once per live slot.
            let texts = MemoryJson::utf8_texts(encoded, LIMIT)?;
            if texts.iter().any(|s| s.match_indices(' ').nth(1).is_none()) {
                return None;
            }
            return Self::rank_slots(payload, texts.len(), |i| {
                MemoryTerms::score(&texts[i], &query)
            });
        }
        let fragmented = table.is_object();
        let entries = if fragmented {
            MemoryJson::text_fragments(table, LIMIT)?
        } else {
            table
                .as_array()?
                .iter()
                .map(|entry| {
                    entry
                        .as_array()?
                        .iter()
                        .map(Value::as_str)
                        .collect::<Option<Vec<_>>>()
                })
                .collect::<Option<Vec<_>>>()?
        };
        if entries.iter().any(|parts| parts.len() < 3) {
            return None;
        }
        let mut terms = BTreeMap::new();
        Self::rank_slots(payload, entries.len(), |slot| {
            if !fragmented {
                return MemoryTerms::score(&entries[slot].join(" "), &query);
            }
            // A path, module, word or Korean suffix cannot span a
            // space. Union before weighting to count each hit once.
            let mut row = (BTreeSet::new(), BTreeSet::new(), BTreeSet::new());
            for part in entries[slot].iter().copied().collect::<BTreeSet<_>>() {
                let cached = terms
                    .entry(part)
                    .or_insert_with(|| MemoryTerms::terms(part));
                row.0.extend(cached.0.iter().cloned());
                row.1.extend(cached.1.iter().cloned());
                row.2.extend(cached.2.iter().cloned());
            }
            MemoryTerms::overlap(&row, &query)
        })
    }

    fn rank_slots(
        payload: &Value,
        count: usize,
        mut score: impl FnMut(usize) -> usize,
    ) -> Option<Vec<usize>> {
        let records = payload.get("records")?.as_array()?;
        let mut slots = Vec::with_capacity(records.len());
        for record in records {
            let slot = usize::try_from(record.get("slot")?.as_u64()?).ok()?;
            if slot >= count
                || record.as_object()?.keys().any(|key| {
                    !matches!(
                        key.as_str(),
                        "id" | "status" | "scope" | "review_on" | "replaces" | "slot"
                    )
                })
            {
                return None;
            }
            slots.push(slot);
        }
        let mut scores = vec![None; count];
        Self::scored(
            payload.get("scope")?.as_str()?,
            payload.get("today")?.as_str()?,
            records,
            false,
            |index, cached| {
                if cached.is_some() {
                    return cached;
                }
                let slot = slots[index];
                Some(*scores[slot].get_or_insert_with(|| score(slot)))
            },
        )
    }

    fn rank_packet(payload: &Value, sparse: bool) -> Option<Vec<usize>> {
        let object = payload.as_object()?;
        if object.len() != 5 + usize::from(sparse)
            || object.get("unicode")?.as_str()? != MemoryTerms::version()
        {
            return None;
        }
        let scope = object.get("scope")?.as_str()?;
        let today = object.get("today")?.as_str()?;
        let context = Self::query_text(object.get("context")?, true)?;
        let records = object.get("records")?.as_array()?;
        if !sparse {
            return Self::rank(scope, today, &context, records);
        }
        if !object.get("sparse")?.as_bool()?
            || !context
                .chars()
                .all(crate::python_text::PythonText::whitespace)
        {
            return None;
        }
        for row in records {
            if row.as_object()?.keys().any(|key| {
                !matches!(
                    key.as_str(),
                    "id" | "status" | "scope" | "review_on" | "replaces"
                )
            }) {
                return None;
            }
        }
        Self::sparse_listing(scope, today, records)
    }

    pub(crate) fn rank(
        scope: &str,
        today: &str,
        context: &str,
        records: &[Value],
    ) -> Option<Vec<usize>> {
        Self::ranker(records, today, false)(scope, context)
    }

    pub(crate) fn ranker<'a>(
        records: &'a [Value],
        today: &'a str,
        reuse: bool,
    ) -> impl FnMut(&str, &str) -> Option<Vec<usize>> + 'a {
        // The closure binds row positions to one immutable fixture. Duplicate
        // ids can refer to different text and must never share terms.
        let mut cache = BTreeMap::new();
        move |scope, context| {
            let listing = context
                .chars()
                .all(crate::python_text::PythonText::whitespace);
            let query = (!listing).then(|| MemoryTerms::terms(context));
            Self::rank_rows(scope, today, records, listing, |index, parts| {
                let query = query.as_ref()?;
                Some(if reuse {
                    let terms = cache
                        .entry(index)
                        .or_insert_with(|| MemoryTerms::terms(&parts.join(" ")));
                    MemoryTerms::overlap(terms, query)
                } else {
                    MemoryTerms::score(&parts.join(" "), query)
                })
            })
        }
    }

    fn scored(
        scope: &str,
        today: &str,
        records: &[Value],
        listing: bool,
        mut score: impl FnMut(usize, Option<usize>) -> Option<usize>,
    ) -> Option<Vec<usize>> {
        let mut scores = BTreeMap::new();
        Self::ordered(scope, today, records, listing, |index, id| {
            let cached = if listing {
                Some(0)
            } else {
                scores.get(id).copied()
            };
            let value = score(index, cached)?;
            if cached.is_none() {
                scores.insert(id, value);
            }
            Some(value)
        })
    }

    fn rank_rows(
        scope: &str,
        today: &str,
        records: &[Value],
        listing: bool,
        mut score: impl FnMut(usize, &[&str]) -> Option<usize>,
    ) -> Option<Vec<usize>> {
        Self::scored(scope, today, records, listing, |index, cached| {
            let record = &records[index];
            let fields = [
                record.get("body")?.as_str()?,
                record.get("source")?.as_str()?,
                record.get("applies_when").map_or(Some(""), Value::as_str)?,
            ];
            let files = match record.get("source_files") {
                Some(value) => value.as_array()?.as_slice(),
                None => &[],
            };
            let mut paths = files.iter().map(|file| file.get("path")?.as_str());
            if let Some(value) = cached {
                // Earlier copies still have to pass the full input profile.
                paths.try_for_each(|path| path.map(|_| ()))?;
                return Some(value);
            }
            if files.is_empty() {
                score(index, &fields)
            } else {
                let mut parts = Vec::with_capacity(fields.len() + files.len());
                parts.extend(fields);
                for path in paths {
                    parts.push(path?);
                }
                score(index, &parts)
            }
        })
    }

    pub(super) fn sparse_listing(
        scope: &str,
        today: &str,
        records: &[Value],
    ) -> Option<Vec<usize>> {
        Self::ordered(scope, today, records, true, |_, _| Some(0))
    }

    fn ordered<'a>(
        scope: &str,
        today: &str,
        records: &'a [Value],
        listing: bool,
        mut score: impl FnMut(usize, &'a str) -> Option<usize>,
    ) -> Option<Vec<usize>> {
        if !MemoryRecord::scope(scope) || !MemoryRecord::date(today) {
            return None;
        }
        let mut replaced = BTreeSet::new();
        for record in records {
            record.as_object()?;
            match record.get("replaces") {
                Some(Value::String(value)) => {
                    replaced.insert(value.as_str());
                }
                None | Some(Value::Null) => {}
                _ => return None,
            }
        }
        let mut eligible = Vec::new();
        // Only the last eligible occurrence determines the score of an id.
        for (index, record) in records.iter().enumerate().rev() {
            let status = record.get("status")?.as_str()?;
            if !["active", "pending", "approved"].contains(&status) {
                continue;
            }
            let id = record.get("id")?.as_str()?;
            if replaced.contains(id) {
                continue;
            }
            let record_scope = record.get("scope")?.as_str()?;
            if record_scope != scope && record_scope != "all" {
                continue;
            }
            let review = record.get("review_on")?.as_str()?;
            if !MemoryRecord::date(review) {
                return None;
            }
            if review <= today {
                continue;
            }
            let value = score(index, id)?;
            if listing || value > 0 {
                eligible.push((index, id, record_scope != scope, review, value));
            }
        }
        // Restore the caller's tie order before the stable sort.
        eligible.reverse();
        eligible.sort_by_key(|(_, id, general, review, score)| {
            (std::cmp::Reverse(*score), *general, *review, *id)
        });
        Some(eligible.into_iter().map(|row| row.0).collect())
    }
}

#[cfg(test)]
#[path = "memory_tests.rs"]
mod tests;

#[test]
fn binary_chunk_slots_preserve_prefixes_empty_ids_and_durable_links() {
    let mut parts: Vec<String> = (0..256).map(|i| format!("{i:04x}")).collect();
    parts.push("한😀".into());
    let packet = json!({"scope":"task","today":"2026-12-22","unicode":MemoryTerms::version(),
        "profiles":[["active","task","2099-01-01"],["retired","task","2099-01-01"]],
        "packed":true,"sparse":true,"context":["",""],"id_chunks":{"binary":parts},
        "records":[["AAABAA",0,null],["AAA",0,null],["",0,null],["AQA",1,"AAA"],["",0,null]]});
    let run = |p: &Value| MemoryRecall::evaluate("recall", p);
    assert_eq!(run(&packet), Some(json!({"indices":[2,4,0]})));
    let restored = MemoryRecall::ranking_packet(&packet).unwrap();
    assert_eq!(restored["records"][0]["id"], "0000한😀");
    assert_eq!(restored["records"][3]["replaces"], "0000");
    for bad in [
        json!("AA"),     // truncated u16
        json!("AQE"),    // index 257
        json!("AQAAAA"), // short nonfinal piece
        json!("AAB"),    // noncanonical base64
        json!([0]),
        Value::Null,
    ] {
        let mut invalid = packet.clone();
        invalid["records"][3][0] = bad;
        assert!(run(&invalid).is_none());
    }
    let mut excessive = packet.clone();
    excessive["id_chunks"] = json!({"binary":["abcd"]});
    excessive["records"] = json!([["A".repeat(240000), 0, "A".repeat(240000)]]);
    assert!(run(&excessive).is_none());
}

#[test]
fn chunk_order_uses_unicode_text_and_preserves_duplicate_links() {
    let mut query = json!({"scope":"task","today":"2026-12-22","unicode":MemoryTerms::version(),
        "profiles":[["active","task","2099-01-01"],["retired","task","2099-01-01"]],
        "packed":true,"sparse":true,"context":["",""],"id_chunks":["한😀한😀","z","A","a"],
        "records":[[[0,1],0,[2]],[[0],0,null],[[2],0,null],[[3],0,null],
                   [[0],0,null],[[2],1,null]]});
    let run = |p: &Value| MemoryRecall::evaluate("recall", p);
    assert_eq!(run(&query), Some(json!({"indices":[3,1,4,0]})));
    let mut encoded = query.clone();
    encoded["id_chunks"] = json!("WyLtlZzwn5iA7ZWc8J+YgCIsInoiLCJBIiwiYSJd");
    assert_eq!(run(&encoded), run(&query));
    for invalid in [
        "WyJhYmNkZSIsInoiLCJBIiwiYSJd",            // oversized piece
        "WyLtlZzwn5iA7ZWc8J+YgCIsInoiLCJBIiwiIl0", // empty piece
        "W1tdXQ",                                  // nested array
        "//8",                                     // invalid UTF-8
        "!",
    ] {
        encoded["id_chunks"] = json!(invalid);
        assert!(run(&encoded).is_none());
    }
    let width = json!({"fields":{"id":7,"body":3,"source":3,"review_on":12},"sourced":false});
    let packet = json!({"ranking":query, "widths":{"entries":[width],"slots":[0,0,0,0,0,0]},
        "limits":{"items":4,"chars":900,"previous":4}});
    assert_eq!(
        crate::memory_context::MemoryContext::evaluate(&packet),
        Some(json!({"candidates":[3,1,4,0],"parent_indices":[5]}))
    );
    for (path, bad) in [
        ("/records/0/0", json!([1, 0])),
        ("/records/0/2", json!([true])),
        ("/records/5/0", json!([4])),
        ("/id_chunks/0", json!("abcde")),
        ("/id_chunks/3", json!("")),
    ] {
        let mut invalid = query.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
    query["records"][3][0] = json!([]);
    assert_eq!(run(&query), Some(json!({"indices":[3,1,4,0]})));
    query["records"][0][2] = json!([]);
    assert_eq!(run(&query), Some(json!({"indices":[2,1,4,0]})));
    query["id_bytes"] = json!("");
    assert!(run(&query).is_none());
}

#[test]
fn row_positions_keep_missing_dangling_and_zero_links_distinct() {
    let mut query = json!({"scope":"task","today":"2026-12-22","unicode":MemoryTerms::version(),
        "profiles":[["active","task","2099-01-01"],["retired","task","2099-01-01"]],
        "packed":true,"sparse":true,"context":["",""],
        "id_bytes":{"by_row":"AAAAAAAAAAAAAAAAAAAADwAAAAAAAAAPAAAAAAAAAAAAAAAAAAAABwAAAAAAAAAK",
        "targets":"AAAAAAABAAAAAAAAAAAAAAAF"}, "records":[[0],[0],[0],[1],[0],[1]]});
    let run = |p: &Value| MemoryRecall::evaluate("recall", p);
    assert_eq!(run(&query), Some(json!({"indices":[1,2]})));
    for (key, value) in [
        ("targets", json!("AAAAAAABAAAAAAAAAAAAAAAH")),
        ("targets", json!("AAAAAAABAAAAAAAAAAAA////")),
        ("targets", json!("AAAAAAABAAAAAAAAAAAAAAAFeA")),
        ("targets", json!("AAAA")),
        ("targets", json!(true)),
        ("by_row", json!("AA")),
        ("by_row", json!("")),
        ("refs", json!("")),
    ] {
        let mut bad = query.clone();
        bad["id_bytes"][key] = value;
        assert!(run(&bad).is_none());
    }
    query["id_bytes"]["targets"] = json!("AAAAAAABAAAAAAAAAAAA//////////////8");
    let ranking = MemoryRecall::ranking_packet(&query).unwrap();
    assert_eq!(ranking["records"][5]["replaces"], "ffffffffffffffff");
    assert_eq!(ranking["records"][1]["replaces"], "0000000000000000");
    assert_eq!(run(&query), Some(json!({"indices":[4,1,2]})));
}

#[test]
fn sparse_targets_preserve_duplicate_ids_zero_and_dangling_references() {
    let ids = "AAAAAAAAAAAAAAAAAAAADwAAAAAAAAAPAAAAAAAAAAAAAAAAAAAABwAAAAAAAAAK";
    let decode =
        |links: Value| MemoryRecall::replacement_rows(&json!({"by_row":ids,"sparse":links}));
    let rows = decode(json!("AAABAAAAAAAAAAAAAAX//////////w")).unwrap();
    assert_eq!(rows[1]["id"], rows[2]["id"]);
    assert_eq!(rows[1]["replaces"], "0000000000000000");
    assert!(rows[2]["replaces"].is_null());
    assert_eq!(rows[5]["replaces"], "ffffffffffffffff");
    let first = decode(json!("AAAAAAAAAAAAAAAAAAEAAAAAAAAADw")).unwrap();
    assert_eq!(first[0]["replaces"], "0000000000000000");
    assert!(decode(json!(""))
        .unwrap()
        .iter()
        .all(|row| row["replaces"].is_null()));
    for bad in [
        json!("AAAGAAAAAAAAAAE"),
        json!("AAAAAAAAAAAAAAEAAAAAAAAAAAAAAQ"),
        json!("AAACAAAAAAAAAAEAAAEAAAAAAAAAAQ"),
        json!("AA"),
        json!(null),
    ] {
        assert!(decode(bad).is_none());
    }
}

#[test]
fn interleaved_slots_keep_distinct_links_and_reject_partial_dictionaries() {
    // Original statuses: active, active, active, retired, active, retired.
    let ids = json!({"pool":"AAAAAAAAAAAAAAAAAAAADwAAAAAAAAAHAAAAAAAAAAo",
                     "refs":"AAEAAAACAAEAAgAAAAEAAAADAAAABAAD"});
    let query = json!({"scope":"task","today":"2026-12-22","unicode":MemoryTerms::version(),
        "profiles":[["active","task","2099-01-01"],["retired","task","2099-01-01"]],
        "packed":true,"sparse":true,"context":["",""],"id_bytes":{"ids":ids,"slots":"AAAAAQAB"},
        "records":[[0],[1]]});
    let run = |p: &Value| MemoryRecall::evaluate("recall", p);
    assert_eq!(run(&query), Some(json!({"indices":[1,2]})));
    let mut compact = query.clone();
    compact["id_bytes"]["slots"] = json!({"count":6,"packed":"FA"});
    assert_eq!(run(&compact), run(&query));
    for bad in [
        json!({"count":6,"packed":"FQ"}),
        json!({"count":6,"packed":"FA","extra":1}),
        json!({"count":6,"packed":"FAA"}),
        json!({"count":7,"packed":"FA"}),
        json!({"count":6,"packed":"AA"}),
        json!({"count":6,"packed":"gA"}),
        json!({"count":true,"packed":"FA"}),
        json!({"count":u64::MAX,"packed":"FA"}),
    ] {
        compact["id_bytes"]["slots"] = bad;
        assert!(run(&compact).is_none());
    }
    assert_eq!(
        MemoryRecall::ranked_slots(&json!({"count":5,"packed":"G0A"}), 4, 5),
        Some(vec![0, 1, 2, 3, 1])
    );
    assert_eq!(
        MemoryRecall::ranked_slots(&json!({"count":6,"packed":"ASNE"}), 5, 6),
        Some(vec![0, 1, 2, 3, 4, 4])
    );
    for (path, bad) in [
        ("/id_bytes/slots", json!("AAAAAAAA")),
        ("/id_bytes/slots", json!("AQAAAAAB")),
        ("/id_bytes/slots", json!("AAAAAgAB")),
        ("/id_bytes/slots", json!("AAAAAQA")),
        ("/id_bytes/slots", json!("AAAAAQABAA")),
        ("/id_bytes/slots", json!(false)),
        ("/records/1", json!([0])),
        ("/records/1", json!([true])),
        ("/records/0", json!([0, 1])),
    ] {
        let mut bad_query = query.clone();
        *bad_query.pointer_mut(path).unwrap() = bad;
        assert!(run(&bad_query).is_none(), "{path}");
    }
    let mut crossed = query;
    crossed["id_bytes"]["runs"] = json!([3, 3]);
    assert!(run(&crossed).is_none());
}

#[test]
fn ranked_runs_bind_each_position_to_its_own_identifier_and_last_parent() {
    let ids = json!({"pool":"AAAAAAAAAAAAAAAAAAAADwAAAAAAAAAHAAAAAAAAAAo",
                     "refs":"AAEAAAACAAEAAgAAAAEAAAADAAAABAAD"});
    let mut query = json!({"scope":"task","today":"2026-12-22","unicode":MemoryTerms::version(),
        "profiles":[["active","task","2099-01-01"],["retired","task","2099-01-01"]],
        "packed":true,"sparse":true,"context":["",""],"id_bytes":{"ids":ids,"runs":[3,1,1,1]},
        "records":[[0],[1],[0],[1]]});
    let run = |p: &Value| MemoryRecall::evaluate("recall", p);
    assert_eq!(run(&query), Some(json!({"indices":[1,2]})));
    for (pointer, bad) in [
        ("/id_bytes/runs", json!([1, 1, 1, 1])),
        ("/id_bytes/runs", json!([2, 1, 1, 1])),
        ("/id_bytes/runs", json!([4, 1, 1, 1])),
        ("/id_bytes/runs", json!([3, 1, 2])),
        ("/id_bytes/runs/0", json!(u64::MAX)),
        ("/id_bytes/runs/1", json!(0)),
        ("/id_bytes/runs/1", json!(true)),
        ("/records/1", json!([0])),
        ("/records/2", json!([0, 0])),
        ("/records/3", json!([false])),
    ] {
        let mut invalid = query.clone();
        *invalid.pointer_mut(pointer).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{pointer}");
    }
    query.as_object_mut().unwrap().remove("sparse");
    query["context"] = json!(["retry", ""]);
    query["lexical"] = json!([["retry", "", ""], ["other", "", ""]]);
    query["records"] = json!([[0, 1], [0, 0], [1, 1], [0, 0], [1, 0]]);
    query["id_bytes"]["runs"] = json!([2, 1, 1, 1, 1]);
    assert_eq!(run(&query), Some(json!({"indices":[1,2]})));
    let width = json!({"fields":{"id":18,"body":3,"source":3,"review_on":12},"sourced":false});
    let packet = json!({"ranking":query, "widths":{"entries":[width],"slots":[0,0,0,0,0,0]},
        "limits":{"items":2,"chars":900,"previous":4}});
    assert_eq!(
        crate::memory_context::MemoryContext::evaluate(&packet),
        Some(json!({"candidates":[1,2],"parent_indices":[3]}))
    );
}

#[test]
fn binary_ids_keep_zero_links_and_last_parent_without_truncation() {
    // (0, -), (15, 0), (15, -), (0, -), (7, -), (10, 7)
    let encoded = "AAAAAAAAAAAAAQAAAAAAAAAPAAAAAAAAAAAAAAAAAAAAAA8AAAAAAAAAAAAAAAAAAAAAAAcBAAAAAAAAAAoAAAAAAAAABw";
    let mut query = json!({"scope":"task","today":"2026-12-22","unicode":MemoryTerms::version(),
        "profiles":[["active","task","2099-01-01"],["retired","task","2099-01-01"]],
        "packed":true,"sparse":true,"context":["",""],"id_bytes":encoded,
        "records":[[0],[0],[0],[1],[0],[1]]});
    let run = |p: &Value| MemoryRecall::evaluate("recall", p);
    assert_eq!(run(&query), Some(json!({"indices":[1,2]})));
    assert!(MemoryRecall::rank_payload(&query).is_none());
    let pooled = json!({"pool":"AAAAAAAAAAAAAAAAAAAADwAAAAAAAAAHAAAAAAAAAAo",
                       "refs":"AAEAAAACAAEAAgAAAAEAAAADAAAABAAD"});
    let mut indexed = query.clone();
    indexed["id_bytes"] = pooled.clone();
    assert_eq!(run(&indexed), run(&query));
    for (key, bad) in [
        ("pool", json!("AAAAAAAAAAA")),
        ("pool", json!("AA")),
        ("refs", json!("AAE")),
        ("refs", json!("AAAAAA")),
        ("refs", json!("AAIAAA")),
        ("refs", json!(true)),
        ("extra", json!(null)),
    ] {
        let mut invalid = indexed.clone();
        invalid["id_bytes"][key] = bad;
        assert!(run(&invalid).is_none(), "{key}");
    }
    query.as_object_mut().unwrap().remove("sparse");
    query["context"] = json!(["retry", ""]);
    query["lexical"] = json!([["retry", "", ""], ["other", "", ""]]);
    query["records"] = json!([[0, 0], [0, 1], [0, 0], [1, 1], [0, 0], [1, 0]]);
    assert_eq!(run(&query), Some(json!({"indices":[1,2]})));
    let width = json!({"fields":{"id":18,"body":3,"source":3,"review_on":12},"sourced":false});
    let packet = json!({"ranking":query, "widths":{"entries":[width],"slots":[0,0,0,0,0,0]},
        "limits":{"items":2,"chars":900,"previous":4}});
    let mut indexed_context = packet.clone();
    indexed_context["ranking"]["id_bytes"] = pooled;
    assert_eq!(
        crate::memory_context::MemoryContext::evaluate(&indexed_context),
        crate::memory_context::MemoryContext::evaluate(&packet)
    );
    assert_eq!(
        crate::memory_context::MemoryContext::evaluate(&packet),
        Some(json!({"candidates":[1,2],"parent_indices":[3]}))
    );
    for bad in [
        json!(false),
        json!(&encoded[..encoded.len() - 2]),
        json!(format!("{encoded}AA")),
        json!(format!("C{}", &encoded[1..])),
        json!(format!("{encoded}=")),
    ] {
        let mut invalid = query.clone();
        invalid["id_bytes"] = bad;
        assert!(run(&invalid).is_none());
    }
    query["records"][0] = json!([]);
    assert!(run(&query).is_none());
}

#[test]
fn repeated_profiles_preserve_search_listing_and_last_parent_indices() {
    let mut query = json!({"scope":"task","today":"2026-12-22","unicode":MemoryTerms::version(),
        "profiles":[["active","task","2099-01-01"],["retired","task","2099-01-01"]],
        "packed":true,"sparse":true,"context":["",""],"records":[
            ["old",0,null], ["a",0,"old"], ["a",0,null], ["old",1,null],
            ["hidden",0,null], ["z",1,"hidden"]]});
    let recall = |p: &Value| MemoryRecall::evaluate("recall", p);
    assert_eq!(recall(&query), Some(json!({"indices":[1,2]})));
    assert!(MemoryRecall::rank_payload(&query).is_none());
    query.as_object_mut().unwrap().remove("sparse");
    query["context"] = json!(["retry", ""]);
    query["lexical"] = json!([["retry", "", ""], ["other", "", ""]]);
    for (row, slot) in query["records"]
        .as_array_mut()
        .unwrap()
        .iter_mut()
        .zip([0, 1, 0, 1, 0, 0])
    {
        row.as_array_mut().unwrap().push(json!(slot));
    }
    assert_eq!(recall(&query), Some(json!({"indices":[1,2]})));
    let width = json!({"fields":{"id":3,"body":3,"source":3,"review_on":12},"sourced":false});
    let packet = json!({"ranking":query, "widths":{"entries":[width],"slots":[0,0,0,0,0,0]},
        "limits":{"items":2,"chars":900,"previous":4}});
    assert_eq!(
        crate::memory_context::MemoryContext::evaluate(&packet),
        Some(json!({"candidates":[1,2],"parent_indices":[3]}))
    );
    for (pointer, bad) in [
        ("/records/0/1", json!(true)),
        ("/records/5/1", json!(2)),
        ("/records/5/2", json!(false)),
        ("/records/4/3", json!(9)),
        ("/profiles/1", json!(["active", "task"])),
        ("/profiles/0/1", json!("a".repeat(500))),
        ("/profiles/0/2", json!("2026-13-01")),
        ("/packed", json!(false)),
    ] {
        let mut invalid = query.clone();
        *invalid.pointer_mut(pointer).unwrap() = bad;
        assert!(recall(&invalid).is_none(), "{pointer}");
    }
}

#[test]
fn positional_ranking_keeps_duplicates_replacements_and_context_parent_positions() {
    let mut listing = json!({"scope":"task","today":"2026-12-22","unicode":MemoryTerms::version(),
        "packed":true,"sparse":true,"context":["",""],"records":[
            ["old","active","task","2099-01-01",null],
            ["b","active","task","2099-01-01",null],
            ["a","approved","task","2099-01-01","old"],
            ["a","active","task","2099-01-01",null],
            ["old","retired","task","2099-01-01",null]]});
    let recall = |p: &Value| MemoryRecall::evaluate("recall", p);
    assert_eq!(recall(&listing), Some(json!({"indices":[2,3,1]})));
    assert!(MemoryRecall::rank_payload(&listing).is_none());
    listing.as_object_mut().unwrap().remove("sparse");
    listing["lexical"] = json!([["retry", "", ""], ["none", "", ""]]);
    listing["context"] = json!(["retry", ""]);
    assert!(recall(&listing).is_none());
    for (row, slot) in listing["records"]
        .as_array_mut()
        .unwrap()
        .iter_mut()
        .zip([0, 1, 1, 0, 0])
    {
        row.as_array_mut().unwrap().push(json!(slot));
    }
    assert_eq!(recall(&listing), Some(json!({"indices":[2,3]})));
    let width = json!({"fields":{"id":3,"body":3,"source":3,"review_on":12},"sourced":false});
    let packet = json!({"ranking":listing, "widths":{"entries":[width],"slots":[0,0,0,0,0]},
        "limits":{"items":2,"chars":900,"previous":4}});
    assert_eq!(
        crate::memory_context::MemoryContext::evaluate(&packet),
        Some(json!({"candidates":[2,3],"parent_indices":[4]}))
    );
    for (pointer, bad) in [
        ("/records/0/0", json!(0)),
        ("/records/4/4", json!(false)),
        ("/records/4/5", json!(2)),
        ("/packed", json!(false)),
        ("/records/3", json!({})),
    ] {
        let mut invalid = listing.clone();
        *invalid.pointer_mut(pointer).unwrap() = bad;
        assert!(recall(&invalid).is_none(), "{pointer}");
    }
}

#[test]
fn shared_search_keeps_last_eligible_score_and_checks_every_slot() {
    let row = json!({"id":"z","scope":"task","review_on":"2099-01-01","status":"active","slot":0});
    let mut packet = json!({"scope":"task", "today":"2026-12-22", "unicode":MemoryTerms::version(),
        "records":[row,row,row,row,row,row], "context":["", "", "/tmp/docs/retry.md"],
        "lexical":[["other","guide",""], ["target","guide","", "docs/retry.md"]]});
    let records = &mut packet["records"];
    records[1]["slot"] = json!(1);
    records[2]["id"] = json!("a");
    records[2]["slot"] = json!(1);
    records[3]["id"] = json!("old");
    records[3]["slot"] = json!(1);
    records[4]["status"] = json!("retired");
    records[4]["replaces"] = json!("old");
    records[5]["review_on"] = json!("2026-12-22");
    let evaluate = |p: &Value| MemoryRecall::evaluate("recall", p);
    assert_eq!(evaluate(&packet), Some(json!({"indices":[2,0,1]})));
    assert!(MemoryRecall::rank_payload(&packet).is_none());
    for bad in [json!(-1), json!(false), json!(2), json!("0")] {
        let mut invalid = packet.clone();
        invalid["records"][4]["slot"] = bad;
        assert!(evaluate(&invalid).is_none());
    }
    for bad in [json!(["a", "b"]), json!(["a", "b", null]), json!(false)] {
        let mut invalid = packet.clone();
        invalid["lexical"][0] = bad;
        assert!(evaluate(&invalid).is_none());
    }
    for (key, bad) in [
        ("sparse", json!(true)),
        ("context", json!(" ")),
        ("unicode", json!("other")),
    ] {
        let mut invalid = packet.clone();
        invalid[key] = bad;
        assert!(evaluate(&invalid).is_none());
    }
    packet["records"][0]["body"] = json!("mixed");
    assert!(evaluate(&packet).is_none());
}

#[test]
fn distinct_utf8_slots_preserve_scores_and_refuse_invalid_tables() {
    let row = json!({"id":"a","scope":"task","review_on":"2099-01-01","status":"active","slot":0});
    let mut packet = json!({"scope":"task","today":"2026-12-22","unicode":MemoryTerms::version(),
        "records":[row,row], "context":"한글", "lexical":[["한글에서는","","a/x.rs"], ["other","",""]]});
    packet["records"][1]["id"] = json!("b");
    packet["records"][1]["slot"] = json!(1);
    for query in ["한글", "a/x.rs", "other", "nothing"] {
        packet["context"] = json!(query);
        let mut compact = packet.clone();
        compact["lexical"] = json!("WyLtlZzquIDsl5DshJzripQgIGEveC5ycyIsIm90aGVyICAiXQ");
        let expected = MemoryRecall::preloaded(&packet).unwrap();
        assert_eq!(MemoryRecall::preloaded(&compact), Some(expected));
    }
    for invalid in [
        "WyJvbmx5Il0",
        "WzFd",
        "W1sieCJdXQ",
        "eyJhIjoxfQ",
        "WyJhICAiXR",
        "WyJhICAiXQ=",
        "/w",
        "A",
    ] {
        assert!(MemoryJson::utf8_texts(invalid, 3).is_none());
    }
    assert_eq!(
        MemoryJson::utf8_texts("WyJhICAiXQ", 3).unwrap(),
        vec!["a  "]
    );
    packet["lexical"] = json!("WyJvbmx5Il0");
    assert!(MemoryRecall::preloaded(&packet).is_none());
}

#[test]
fn fragment_union_preserves_path_module_particle_and_duplicate_scores() {
    let row = json!({"id":"c","scope":"task","review_on":"2099-01-01","status":"active","slot":0});
    let mut packet = json!({"scope":"task", "today":"2026-12-22", "unicode":MemoryTerms::version(),
        "records":[row,row,row,row], "context":"",
        "lexical":[["other","",""],["프로필에서는  fooBar","a/x.rs","fooBar","a/x.rs"],
                   ["프로필","fooBar","a/x.rs"],["a/x.rs","",""]]});
    for i in 1..=3 {
        packet["records"][i]["slot"] = json!(i);
    }
    packet["records"][2]["id"] = json!("b");
    packet["records"][3]["id"] = json!("a");
    let table = json!({"parts":["","other","프로필에서는","fooBar","a/x.rs","프로필"],
                       "entries":[[1,0,0],[2,0,3,4,3,4],[5,3,4],[4,0,0]]});
    for query in [
        "프로필",
        "fooBar",
        "/root/a/x.rs",
        "프로필 fooBar /root/a/x.rs",
        "other",
    ] {
        packet["context"] = json!(query);
        let mut compact = packet.clone();
        compact["lexical"] = table.clone();
        let expected = MemoryRecall::preloaded(&packet).unwrap();
        assert_eq!(MemoryRecall::preloaded(&compact), Some(expected), "{query}");
    }
    packet["lexical"] = table;
    for (pointer, bad) in [
        ("/lexical/entries/0/0", json!(true)),
        ("/lexical/entries/0/0", json!(6)),
        ("/lexical/entries/0", json!([])),
        ("/lexical/parts/0", json!("a b")),
        ("/lexical/parts/3", json!("x".repeat(1100))),
        ("/lexical/parts/4", json!(null)),
    ] {
        let mut invalid = packet.clone();
        *invalid.pointer_mut(pointer).unwrap() = bad;
        assert!(MemoryRecall::preloaded(&invalid).is_none(), "{pointer}");
    }
}

#[test]
fn only_last_eligible_duplicate_is_scored_but_all_paths_are_checked() {
    let row = json!({"id":"a","body":"same","source":"checked","status":"active",
        "scope":"task","review_on":"2099-01-01"});
    let mut records = vec![row; 3];
    records[2]["status"] = json!("retired");
    records[1]["source_files"] = json!([{"path":"docs/retry.md"}]);
    let mut calls = Vec::new();
    let ranked = MemoryRecall::rank_rows("task", "2026-01-01", &records, false, |i, parts| {
        calls.push(i);
        assert_eq!(parts.last(), Some(&"docs/retry.md"));
        Some(1)
    });
    assert_eq!(calls, vec![1]);
    assert_eq!(ranked, Some(vec![0, 1]));
    records[0]["source_files"] = json!([{"path":false}]);
    for context in ["", "retry"] {
        assert!(MemoryRecall::rank("task", "2026-01-01", context, &records).is_none());
    }
}

#[test]
fn query_parts_keep_empty_segments_and_decline_malformed_input() {
    let parts = json!(["", "요약 ", "a b", ""]);
    assert_eq!(
        MemoryRecall::query_text(&parts, true).unwrap(),
        " 요약  a b "
    );
    assert!(MemoryRecall::query_text(&parts, false).is_none());
    assert!(MemoryRecall::query_text(&json!(["", "", false]), true).is_none());
    assert!(MemoryRecall::query_text(&json!(["only"]), true).is_none());
    assert_eq!(
        MemoryRecall::query_text(&json!("legacy"), false).unwrap(),
        "legacy"
    );
}

#[test]
fn sparse_listing_requires_blank_context_and_preserves_live_order() {
    let row = json!({"id":"a","status":"active","scope":"task","review_on":"2099-01-01"});
    let mut packet = json!({"unicode":MemoryTerms::version(),"scope":"task","today":"2026-12-22",
        "sparse":true, "context":["\u{1c}", "\u{3000}"],
        "records":[row.clone(),row.clone(),row.clone(),row.clone(),row.clone(),row]});
    packet["records"][0]["scope"] = json!("all");
    packet["records"][1]["status"] = json!("approved");
    packet["records"][2]["id"] = json!("old");
    packet["records"][3] = json!({"status":"retired","replaces":"old"});
    packet["records"][4]["review_on"] = json!("2026-12-22");
    let evaluate = |p: &Value| MemoryRecall::evaluate("recall", p);
    assert_eq!(evaluate(&packet), Some(json!({"indices":[1,5,0]})));
    assert!(MemoryRecall::rank_payload(&packet).is_none());
    for (field, bad) in [
        ("context", json!(["", "", "target"])),
        ("context", json!(["-", ""])),
        ("sparse", json!(false)),
        ("extra", json!(true)),
    ] {
        let mut invalid = packet.clone();
        invalid[field] = bad;
        assert!(evaluate(&invalid).is_none());
    }
    packet["records"][0]["body"] = json!("not a listing field");
    assert!(evaluate(&packet).is_none());
}

#[test]
fn stored_recall_accepts_ordered_parts_after_store_read() {
    let mut packet = json!({"unicode":MemoryTerms::version(), "scope":"task",
        "today":"2026-01-01", "records":[], "context":["", "한 글", "x y", ""]});
    assert_eq!(MemoryRecall::rank_payload(&packet), Some(vec![]));
    packet["context"] = json!(["", "한 글", null]);
    assert!(MemoryRecall::rank_payload(&packet).is_none());
}

#[test]
fn applicability_scores_use_exact_path_suffix_and_single_module_bonus() {
    let query = json!([["retry"], ["/repo/lib/file.py"], ["retry"]]);
    let mut packet = json!({"query": query, "rows": [
        [["retry"], ["lib/file.py"], ["retry"]],
        [[], ["ib/file.py"], []],
        [["retry"], [], []]
    ]});
    assert_eq!(
        MemoryRecall::evaluate("applicability-scores", &packet),
        Some(json!({"scores": [21, 0, 9]}))
    );
    packet["rows"][1] = json!([[], [false], []]);
    assert!(MemoryRecall::evaluate("applicability-scores", &packet).is_none());
}
