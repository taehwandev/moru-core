//! owner: deterministic review-packet section budgeting and digest.
//! allowed imports: source-bound transport, ordered JSON, SHA-256 and admitted snapshot/output dispatch.
//! forbidden imports: pathname reads, Git, provider calls and review verdicts.
//! callers/tests: ReviewAssembly and native packet parity fixtures.
//! verification: exact bytes, whole sections and omissions in priority order.
use crate::{
    doc_reference_summary, pretool_guard::CallbackGuard, review_commit_range_paths,
    review_finding_context, review_packet_diff, review_packet_output::ReviewPacketOutput,
    review_packet_snapshot::ReviewPacketSnapshot, route_advisory_markdown, scoped_review_digest,
};
use serde::Serialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    ffi::OsString,
    io::{self, Read, Write},
};

#[path = "review_added_excerpt.rs"]
mod review_added_excerpt;
#[path = "review_contract_groups.rs"]
mod review_contract_groups;
#[path = "review_nested_excerpt.rs"]
mod review_nested_excerpt;
#[path = "review_shared_diff_lines.rs"]
mod shared_diff_lines;
use review_contract_groups::ContractGroups;

const MAX_MESSAGE: usize = 1024 * 1024;
const MAX_SECTIONS: usize = 128;
const BUCKETS: [&str; 5] = ["diffs", "definitions", "contexts", "contracts", "findings"];

struct Section<'a> {
    bucket: &'a str,
    path: &'a str,
    body: &'a Value,
    omission: &'a Value,
}

pub(crate) struct ReviewPacketAssembly;

impl ReviewPacketAssembly {
    // Both review consumers validate the row schema after the same
    // bounded, canonical UTF-8 transport step.
    pub(crate) fn decode_rows(encoded: &Value) -> Option<Vec<Value>> {
        let raw = decode_review_text(encoded.as_str()?, MAX_MESSAGE)?;
        serde_json::from_str(&raw).ok()
    }

    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        if args.len() != 2
            || !matches!(
                args[1].to_str(),
                Some(
                    "assemble"
                        | "snapshot"
                        | "snapshot-blob"
                        | "output-support"
                        | "write-output"
                        | "normalize-lines"
                        | "parse-metadata"
                        | "render-packet"
                        | "render-packet-utf8"
                        | "doc-reference-read"
                        | "doc-reference-read-batch"
                        | "route-advisory-markdown"
                        | "scoped-input-digest"
                        | "commit-range-paths"
                        | "unified-diff"
                        | "finding-context"
                        | "contract-groups"
                )
            )
            || CallbackGuard::root(launcher, "review-packet").is_none()
        {
            return 125;
        }
        let result = match args[1].to_str() {
            Some("snapshot") => ReviewPacketSnapshot::read_stdin(),
            Some("snapshot-blob") => ReviewPacketSnapshot::read_blob(),
            Some("output-support") => Some(json!({"supported": true})),
            Some("write-output") => Self::read_json()
                .as_ref()
                .and_then(ReviewPacketOutput::create),
            Some("normalize-lines") => Self::read_json().and_then(normalize_lines),
            Some("parse-metadata") => Self::read_json().and_then(parse_metadata),
            Some("doc-reference-read") => {
                Self::read_json().and_then(|input| doc_reference_summary::project(input, false))
            }
            Some("doc-reference-read-batch") => {
                Self::read_json().and_then(|input| doc_reference_summary::project(input, true))
            }
            Some("route-advisory-markdown") => {
                Self::read_json().and_then(route_advisory_markdown::project)
            }
            Some("scoped-input-digest") => {
                Self::read_json().and_then(scoped_review_digest::project)
            }
            Some("commit-range-paths") => {
                Self::read_json().and_then(review_commit_range_paths::project)
            }
            Some("unified-diff") => Self::read_json()
                .as_ref()
                .and_then(review_packet_diff::render),
            Some("contract-groups") => Self::read_json().as_ref().and_then(ContractGroups::project),
            Some("finding-context") => Self::read_json()
                .as_ref()
                .and_then(review_finding_context::project),
            Some("render-packet") => Self::read_json()
                .filter(integral_json)
                .and_then(render)
                .map(|text| json!({"text": text})),
            Some("render-packet-utf8") => Self::read_json().and_then(render_utf8),
            _ => Self::read_json()
                .filter(integral_json)
                .and_then(Self::build),
        };
        let Some(result) = result else {
            return 125;
        };
        let failure = if args[1] == "write-output" { 1 } else { 125 };
        let mut envelope = json!({"schema_version": 1});
        envelope["result"] = result;
        let Ok(mut reply) = serde_json::to_vec(&envelope) else {
            return failure;
        };
        if reply.len() > MAX_MESSAGE && args[1] == "normalize-lines" {
            let Some(compact) = compact_normalized_rows(envelope) else {
                return failure;
            };
            reply = compact;
        }
        if reply.len() > MAX_MESSAGE {
            return failure;
        }
        i32::from(io::stdout().write_all(&reply).is_err())
    }

    fn read_json() -> Option<Value> {
        let mut raw = Vec::new();
        io::stdin()
            .take((MAX_MESSAGE + 1) as u64)
            .read_to_end(&mut raw)
            .ok()?;
        if raw.len() > MAX_MESSAGE {
            return None;
        }
        serde_json::from_slice::<Value>(&raw).ok()
    }

    fn build(mut input: Value) -> Option<Value> {
        let render_output = match input.get("render_output") {
            Some(value) => value.as_bool()?,
            None => false,
        };
        let mut packet = input.get_mut("packet")?.take();
        if packet["kind"] != "review_packet"
            || packet["schema_version"] != 1
            || packet["context_only"] != true
            || packet["no_execution"] != true
            || packet["packet_sha256"].as_str()? != "0".repeat(64)
            || BUCKETS.iter().any(|bucket| {
                packet[*bucket]
                    .as_array()
                    .is_none_or(|rows| !rows.is_empty())
            })
        {
            return None;
        }
        let max_bytes = usize::try_from(packet["max_bytes"].as_u64()?).ok()?;
        if !(2048..=MAX_MESSAGE).contains(&max_bytes) {
            return None;
        }
        let mut fixed = input.get("fixed")?.as_array()?.clone();
        let spans = prepare_groups(&mut input, max_bytes)?;
        let pool = input
            .get("line_pool")
            .and_then(Value::as_array)
            .map(Vec::as_slice);
        let pending = prioritize(&input, &mut fixed)?;
        let added = added_paths(&packet)?;
        let mut kept = vec![false; pending.len()];
        let mut remaining = fixed.len() + pending.len();
        let (mut bytes, costs) = initial_size(&mut packet, &pending, &fixed)?;
        if bytes > max_bytes {
            return Some(
                json!({"error": "max_bytes is too small for the packet metadata and omissions"}),
            );
        }
        let mut kept_diffs = HashSet::new();
        for (index, section) in pending.iter().enumerate() {
            if matches!(section.bucket, "definitions" | "contracts")
                && added.contains(section.path)
                && kept_diffs.contains(section.path)
            {
                let mut omission = section.omission.clone();
                omission["reason"] = json!("covered_by_diff");
                bytes = bytes.checked_sub(costs[index])? + row_cost(&omission)?;
                kept[index] = true;
                fixed.push(omission);
                continue;
            }
            // The body could not fit even in an empty packet. Keep its original
            // omission in priority order unless coverage above replaced it.
            if pool.is_some() && section.bucket != "findings" && section.body["lines"].is_object() {
                continue;
            }
            let mut body = section.body.clone();
            if section.bucket == "contexts"
                && body.get("context_owner").is_some()
                && (!spans || body.get("lines").is_some())
            {
                return None;
            }
            let lines = if spans
                && matches!(section.bucket, "definitions" | "contexts")
                && body.get("lines").is_none()
            {
                let excerpt = source_span(
                    &input["groups"],
                    &packet["files"],
                    section,
                    added.contains(section.path),
                    pool,
                )?;
                body.as_object_mut()?.remove("context_owner");
                Some(excerpt)
            } else if pool.is_some() && section.bucket != "findings" && body.get("lines").is_some()
            {
                Some(pooled_lines(section.body.get("lines")?.as_array()?, pool?)?)
            } else {
                None
            };
            if let Some(lines) = lines {
                // Borrow repeated lines until their UTF-8 contents alone fit.
                // The ordinary rendered-size check still decides actual admission.
                if lines
                    .iter()
                    .try_fold(max_bytes, |left, s| left.checked_sub(s.len()))
                    .is_none()
                {
                    continue;
                }
                body["lines"] = json!(lines);
            }
            let bucket = packet[section.bucket].as_array_mut()?;
            let trial = bytes.checked_sub(costs[index] + usize::from(remaining == 1))?
                + row_cost(&body)?
                + usize::from(bucket.is_empty());
            if trial > max_bytes {
                continue;
            }
            bytes = trial;
            remaining -= 1;
            kept[index] = true;
            bucket.push(body);
            if section.bucket == "diffs" {
                kept_diffs.insert(section.path);
            }
        }
        for (row, kept) in pending.iter().zip(kept) {
            if !kept {
                fixed.push(row.omission.clone());
            }
        }
        packet["omissions"] = Value::Array(fixed);
        finish_packet(packet, bytes, max_bytes, render_output)
    }
}

fn source_span<'a>(
    groups: &'a Value,
    files: &Value,
    section: &Section<'_>,
    added: bool,
    pool: Option<&'a [Value]>,
) -> Option<Vec<&'a str>> {
    if !added {
        return review_nested_excerpt::from_owner(groups, files, section.body, pool);
    }
    if section.body.get("context_owner").is_some() {
        return None;
    }
    let diffs = groups["diffs"].as_array()?;
    let diff = diffs.iter().find(|row| row[1]["path"] == section.path)?;
    review_added_excerpt::added_excerpt(&diff[1], section.body, pool)
}

fn source_literal<'a>(entry: &Value, pool: &'a [Value]) -> Option<&'a str> {
    let text = pool.get(usize::try_from(entry.as_u64()?).ok()?)?.as_str()?;
    text.strip_prefix('+').or_else(|| text.strip_prefix(' '))
}

fn line_text<'a>(line: &'a Value, pool: Option<&'a [Value]>) -> Option<&'a str> {
    match pool {
        Some(lines) => {
            let entry = lines.get(usize::try_from(line.as_u64()?).ok()?)?;
            entry.as_str().or_else(|| source_literal(entry, lines))
        }
        None => line.as_str(),
    }
}

fn pooled_entry<'a>(entry: &'a Value, pool: &'a [Value]) -> Option<(&'a str, usize)> {
    let Some(run) = entry.as_array() else {
        return Some((line_text(entry, Some(pool))?, 1));
    };
    let [slot, count] = run.as_slice() else {
        return None;
    };
    let count = usize::try_from(count.as_u64()?).ok()?;
    // Even empty rows require quotes and a separator in the output packet.
    if !(3..=MAX_MESSAGE / 3).contains(&count) {
        return None;
    }
    Some((line_text(slot, Some(pool))?, count))
}

// Visit a segment without allocating one JSON value per row. Each local
// slot must be used in first-occurrence order and name a distinct pool row.
fn visit_pooled<'a>(
    entry: &'a Value,
    pool: &'a [Value],
    mut visit: impl FnMut(&'a str, usize) -> Option<()>,
) -> Option<()> {
    let Some(table) = entry.as_object() else {
        let (text, count) = pooled_entry(entry, pool)?;
        return visit(text, count);
    };
    let slots = table.get("slots")?.as_array()?;
    let radix = usize::from(b'~' - b' ' + 1);
    let (order, width) = match (table.get("order"), table.get("pairs")) {
        (Some(value), None) if slots.len() <= radix => (value.as_str()?, 1),
        (None, Some(value)) if slots.len() > radix && slots.len() <= radix * radix => {
            (value.as_str()?, 2)
        }
        _ => return None,
    };
    if table.len() != 2
        || slots.is_empty()
        || order.is_empty()
        || order.len() % width != 0
        || order.len() / width > MAX_MESSAGE / 3
    {
        return None;
    }
    let mut seen = HashSet::new();
    let mut texts = Vec::with_capacity(slots.len());
    for slot in slots {
        if !seen.insert(slot.as_u64()?) {
            return None;
        }
        texts.push(line_text(slot, Some(pool))?);
    }
    let mut used = 0;
    for code in order.as_bytes().chunks_exact(width) {
        let mut index = 0;
        for &digit in code {
            if !(b' '..=b'~').contains(&digit) {
                return None;
            }
            index = index * radix + usize::from(digit - b' ');
        }
        if index > used {
            return None;
        }
        used += usize::from(index == used);
        visit(*texts.get(index)?, 1)?;
    }
    (used == slots.len()).then_some(())
}

// Expand only sections considered for inclusion. Every run has already
// consumed the shared expansion budget during reference validation.
fn pooled_lines<'a>(entries: &'a [Value], pool: &'a [Value]) -> Option<Vec<&'a str>> {
    let mut rows = Vec::with_capacity(entries.len());
    for entry in entries {
        visit_pooled(entry, pool, |line, count| {
            if count == 1 {
                rows.push(line);
            } else {
                rows.resize(rows.len().checked_add(count)?, line);
            }
            Some(())
        })?;
    }
    Some(rows)
}

fn too_wide(lines: &Value, limit: usize) -> Option<bool> {
    let count = usize::try_from(lines.get("count")?.as_u64()?).ok()?;
    let bytes = usize::try_from(lines.get("utf8")?.as_u64()?).ok()?;
    // Even without escaping or indentation each quoted item costs two
    // delimiters and either a comma or the closing bracket.
    Some(
        lines.as_object()?.len() == 2
            && count != 0
            && bytes.checked_add(count.checked_mul(3)?)? > limit,
    )
}

fn prepare_groups(input: &mut Value, max_bytes: usize) -> Option<bool> {
    let bounded = input.get("bounded_groups").is_some();
    let encoded_shared = input.get("shared_line_pool_b64");
    let shared = encoded_shared.is_some() || input.get("shared_line_pool").is_some();
    if shared {
        if !bounded || input.get("line_pool").is_some() || input.get("line_pool_b64").is_some() {
            return None;
        }
        let pool = if let Some(encoded) = encoded_shared {
            if input.get("shared_line_pool").is_some() {
                return None;
            }
            // The same one-hop validation below runs before grouping and
            // omission, including every numeric source reference.
            Value::Array(ReviewPacketAssembly::decode_rows(encoded)?)
        } else {
            input.get_mut("shared_line_pool")?.take()
        };
        input["line_pool"] = pool;
    }
    if let Some(encoded) = input.get("line_pool_b64") {
        if !bounded || input.get("line_pool").is_some() {
            return None;
        }
        // Restore strings only. The usual bounds, reference checks and
        // omission proofs below still run before any section is selected.
        let raw = decode_review_text(encoded.as_str()?, MAX_MESSAGE)?;
        let pool: Vec<String> = serde_json::from_str(&raw).ok()?;
        input["line_pool"] = Value::Array(pool.into_iter().map(Value::String).collect());
    }
    if bounded || input.get("packed_groups").is_some() || input.get("line_pool").is_some() {
        if input.get("groups").is_some() || input.get("pending").is_some() {
            return None;
        }
        let packed = if bounded {
            if input.get("packed_groups").is_some() {
                return None;
            }
            let groups = input.get_mut("bounded_groups")?.take();
            groups.get("source_excerpts")?;
            groups
        } else {
            input.get_mut("packed_groups")?.take()
        };
        let pool = input.get("line_pool")?.as_array()?;
        if shared {
            shared_diff_lines::validate(&packed, pool)?;
        } else if !pool.iter().all(Value::is_string) {
            return None;
        }
        if packed.get("contract_excerpts").is_none()
            || (packed.get("source_spans").is_some() == packed.get("source_excerpts").is_some())
        {
            return None;
        }
        // Check references before grouping or count-based omissions can hide
        // a malformed excerpt. Call signatures have no source line array.
        let mut remaining = MAX_MESSAGE;
        for (key, sections) in packed.as_object()? {
            if key == "findings" {
                continue;
            }
            for section in sections.as_array()? {
                if let Some(lines) = section.get("lines") {
                    if bounded && lines.is_object() && too_wide(lines, max_bytes)? {
                        continue;
                    }
                    for line in lines.as_array()? {
                        visit_pooled(line, pool, |text, count| {
                            if count > 1 || line.is_object() {
                                if !bounded || key != "diffs" {
                                    return None;
                                }
                                // Charge every encoded occurrence before section omissions.
                                remaining = remaining
                                    .checked_sub(text.len().checked_add(1)?.checked_mul(count)?)?;
                            }
                            Some(())
                        })?;
                    }
                } else if key != "source_spans"
                    && !(key == "contract_excerpts" && section["role"] == "call_contract")
                {
                    return None;
                }
            }
        }
        input["groups"] = packed;
    }
    let Some(groups) = input.get_mut("groups") else {
        return Some(false);
    };
    let spans = groups.get("source_spans").is_some();
    if let Some(rows) = groups.as_object_mut()?.remove("source_spans") {
        if groups.get("source_excerpts").is_some() {
            return None;
        }
        groups["source_excerpts"] = rows;
    }
    prepare_evidence(groups)?;
    let fields = groups.as_object_mut()?;
    if let Some(rows) = fields.remove("contract_excerpts") {
        if fields.contains_key("contracts") {
            return None;
        }
        let contracts = ContractGroups::assemble(rows.as_array()?)?;
        fields.insert("contracts".into(), Value::Array(contracts));
    }
    Some(spans)
}

// A legacy caller supplies six groups of prepared triples. New callers send
// admitted bodies in source order, with explicit contexts after definitions.
fn prepare_evidence(groups: &mut Value) -> Option<()> {
    if groups.get("source_excerpts").is_none() {
        return Some(());
    }
    if groups.as_object()?.len() != 4 || groups.get("contract_excerpts").is_none() {
        return None;
    }
    for (bucket, kind, file) in [("diffs", "diff", "path"), ("findings", "finding", "file")] {
        for row in groups.get_mut(bucket)?.as_array_mut()? {
            let mut omission = json!({"kind":kind, "path":row.get(file)?.as_str()?,
                "reason":"exceeds_max_bytes"});
            if bucket == "findings" {
                omission["symbol"] = json!(row.get("id")?.as_str()?);
            }
            *row = Value::Array(vec![json!(bucket), row.take(), omission]);
        }
    }
    let mut excerpts = groups.as_object_mut()?.remove("source_excerpts")?;
    let (mut changed, mut helpers, mut contexts) = (Vec::new(), Vec::new(), Vec::new());
    let mut seen = HashSet::new();
    for row in excerpts.as_array_mut()? {
        let path = row.get("path")?.as_str()?;
        let symbol = row.get("symbol")?.as_str()?;
        if row.get("context_owner").is_some()
            && (row["role"] != "context" || row.get("lines").is_some())
        {
            return None;
        }
        let first = seen.insert((path.to_owned(), symbol.to_owned()));
        let (target, kind, bucket) = match row.get("role")?.as_str()? {
            "changed" => (&mut changed, "definition", "definitions"),
            "helper" => (&mut helpers, "definition", "definitions"),
            "context" if !first => continue,
            "context" => (&mut contexts, "context", "contexts"),
            _ => return None,
        };
        let omission =
            json!({"kind":kind, "path":path, "symbol":symbol, "reason":"exceeds_max_bytes"});
        target.push(Value::Array(vec![json!(bucket), row.take(), omission]));
    }
    groups["changed"] = Value::Array(changed);
    groups["helpers"] = Value::Array(helpers);
    groups["contexts"] = Value::Array(contexts);
    Some(())
}

fn prioritize<'a>(input: &'a Value, fixed: &mut Vec<Value>) -> Option<Vec<Section<'a>>> {
    // Previously the Python caller supplied an already ordered, bounded list.
    let Some(groups) = input.get("groups") else {
        let rows = input.get("pending")?.as_array()?;
        if rows.len() > MAX_SECTIONS {
            return None;
        }
        return rows.iter().map(section).collect();
    };
    if input.get("pending").is_some() || groups.as_object()?.len() != 6 {
        return None;
    }
    let mut pending = Vec::new();
    let mut resolved = Vec::new();
    for key in [
        "diffs",
        "findings",
        "contexts",
        "contracts",
        "changed",
        "helpers",
    ] {
        let bucket = match key {
            "changed" | "helpers" => "definitions",
            other => other,
        };
        for row in groups.get(key)?.as_array()? {
            let item = section(row)?;
            if item.bucket != bucket {
                return None;
            }
            if bucket == "findings" && item.body.get("state")?.as_str()? == "resolved" {
                resolved.push(item);
            } else {
                pending.push(item);
            }
        }
    }
    pending.extend(resolved);
    if pending.len() > MAX_SECTIONS {
        for item in pending.drain(MAX_SECTIONS..) {
            let mut omission = item.omission.clone();
            omission["reason"] = json!("section_count_budget");
            fixed.push(omission);
        }
    }
    Some(pending)
}

fn section(row: &Value) -> Option<Section<'_>> {
    let [bucket, body, omission] = row.as_array()?.as_slice() else {
        return None;
    };
    let bucket = bucket.as_str()?;
    (BUCKETS.contains(&bucket) && omission.is_object()).then_some(Section {
        bucket,
        path: body
            .get(if bucket == "findings" { "file" } else { "path" })?
            .as_str()?,
        body,
        omission,
    })
}

fn added_paths(packet: &Value) -> Option<HashSet<String>> {
    packet["files"]
        .as_array()?
        .iter()
        .filter(|file| file["status"] == "added")
        .map(|file| file["path"].as_str().map(str::to_owned))
        .collect()
}

// A top-level array row is indented two more spaces on every physical line.
// Charge comma + LF per row, plus one byte per nonempty array for its opening
// LF and indented closing bracket in place of the last comma.
fn row_cost(value: &Value) -> Option<usize> {
    let text = pretty_bytes(value)?;
    let lines = 1 + text.iter().filter(|&&b| b == b'\n').count();
    Some(text.len() + 2 * lines + 2)
}

fn initial_size(
    packet: &mut Value,
    pending: &[Section<'_>],
    fixed: &[Value],
) -> Option<(usize, Vec<usize>)> {
    packet["omissions"] = json!([]);
    let mut bytes = pretty_bytes(packet)?.len() + 1; // final LF
    bytes += usize::from(!fixed.is_empty() || !pending.is_empty());
    for row in fixed {
        bytes += row_cost(row)?;
    }
    let costs = pending
        .iter()
        .map(|row| row_cost(row.omission))
        .collect::<Option<Vec<_>>>()?;
    Some((bytes + costs.iter().sum::<usize>(), costs))
}

fn finish_packet(
    mut packet: Value,
    bytes: usize,
    max_bytes: usize,
    render_output: bool,
) -> Option<Value> {
    if render_output {
        // The CLI owns this value. Sort the hash input once, then only the
        // root changes when we restore the fixed-width digest field.
        packet.as_object_mut()?.remove("packet_sha256")?;
        packet.sort_all_objects();
        let mut body = pretty_bytes(&packet)?;
        body.push(b'\n');
        packet["packet_sha256"] = json!(format!("{:x}", Sha256::digest(body)));
        packet.as_object_mut()?.sort_keys();
    }
    // Check the exact CLI bytes, or the same-width placeholder for library
    // callers. Accounting drift must decline before a budget error.
    let mut rendered = pretty_bytes(&packet)?;
    if rendered.len() + 1 != bytes {
        return None;
    }
    if bytes > max_bytes {
        return Some(json!({"error": "review packet metadata exceeds its output budget"}));
    }
    if render_output {
        rendered.push(b'\n');
        let mut reply = json!({});
        reply["text"] = Value::String(String::from_utf8(rendered).ok()?);
        return Some(reply);
    }
    // The library returns a packet in its original insertion order.
    drop(rendered);
    let mut body = packet.clone();
    body.as_object_mut()?.remove("packet_sha256");
    packet["packet_sha256"] = json!(format!("{:x}", Sha256::digest(render(body)?)));
    Some(json!({"packet": packet}))
}

fn render_utf8(input: Value) -> Option<Value> {
    // A separate operation prevents older renderers from pretty-printing
    // the transport envelope as if it were an ordinary packet.
    if input.as_object()?.len() != 1 {
        return None;
    }
    let raw = decode_review_text(input.get("packet_b64")?.as_str()?, MAX_MESSAGE)?;
    let packet: Value = serde_json::from_str(&raw).ok()?;
    if packet.get("schema_version")?.as_u64()? != 1 || !integral_json(&packet) {
        return None;
    }
    Some(json!({"text": render(packet)?}))
}

fn pretty_bytes(value: &Value) -> Option<Vec<u8>> {
    // Key order changes canonical output but never its byte count.
    let mut bytes = Vec::new();
    let formatter = serde_json::ser::PrettyFormatter::with_indent(b" ");
    let mut serializer = serde_json::Serializer::with_formatter(&mut bytes, formatter);
    value.serialize(&mut serializer).ok()?;
    Some(bytes)
}

fn render(mut value: Value) -> Option<String> {
    value.sort_all_objects();
    let mut bytes = pretty_bytes(&value)?;
    bytes.push(b'\n');
    String::from_utf8(bytes).ok()
}

fn integral_json(value: &Value) -> bool {
    match value {
        Value::Number(number) => !number.is_f64(),
        Value::Array(rows) => rows.iter().all(integral_json),
        Value::Object(fields) => fields.values().all(integral_json),
        _ => true,
    }
}

// Compact review inputs carry UTF-8 under the caller's byte budget. Reject
// padding, noncanonical trailing bits and invalid bytes before using the text.
fn decode_review_text(encoded: &str, limit: usize) -> Option<String> {
    if encoded.len() > (limit * 8 + 5) / 6 {
        return None;
    }
    let mut bytes = Vec::with_capacity(encoded.len() * 3 / 4);
    let (mut bits, mut count) = (0u16, 0u32);
    for byte in encoded.bytes() {
        let digit = match byte {
            b'A'..=b'Z' => byte - b'A',
            b'a'..=b'z' => byte - b'a' + 26,
            b'0'..=b'9' => byte - b'0' + 52,
            b'+' => 62,
            b'/' => 63,
            _ => return None,
        };
        bits = (bits << 6) | u16::from(digit);
        count += 6;
        if count >= 8 {
            count -= 8;
            bytes.push((bits >> count) as u8);
        }
    }
    if count == 6 || bits & ((1 << count) - 1) != 0 || bytes.contains(&0) {
        return None;
    }
    String::from_utf8(bytes).ok()
}

// A pair of CR-delimited snapshots can fit on input while the JSON quotes
// and separators of the normalized rows alone exceed the response limit.
// Retry serialization only, preserving the already matched change.
fn compact_normalized_rows(mut envelope: Value) -> Option<Vec<u8>> {
    let result = envelope.get_mut("result")?.as_object_mut()?;
    let mut groups = result.remove("lines")?;
    for group in groups.as_array_mut()? {
        let mut rows = std::mem::take(group.as_array_mut()?).into_iter().peekable();
        let mut runs = Vec::new();
        while let Some(row) = rows.next() {
            let mut count = 1usize;
            while rows.peek() == Some(&row) {
                rows.next();
                count += 1;
            }
            if count == 1 {
                runs.push(row);
            } else {
                runs.push(Value::Array(vec![row, json!(count)]));
            }
        }
        *group = Value::Array(runs);
    }
    result.insert("line_runs".into(), groups);
    let encoded = serde_json::to_vec(&envelope).ok()?;
    if encoded.len() <= MAX_MESSAGE {
        return Some(encoded);
    }
    drop(encoded);
    // Alternating short lines defeat adjacent compression. Refer back to
    // the first literal run, retaining the paired diff without re-matching.
    for group in envelope["result"]["line_runs"].as_array_mut()? {
        let runs = group.as_array_mut()?;
        let mut first = HashMap::new();
        let mut references = Vec::new();
        for (i, run) in runs.iter().enumerate() {
            let (text, count) = match run.as_str() {
                Some(text) => (text, 1),
                None => (run.get(0)?.as_str()?, run.get(1)?.as_u64()?),
            };
            let slot = *first.entry((text, count)).or_insert(i);
            // Even without JSON escaping the literal needs two quotes
            // plus brackets, a comma and the count for a repeated run.
            let minimum = text.len() + 2 + if count == 1 { 0 } else { 4 };
            let digits = slot.checked_ilog10().unwrap_or(0) as usize + 1;
            if slot != i && digits < minimum {
                references.push((i, slot));
            }
        }
        drop(first);
        for (i, slot) in references {
            runs[i] = json!(slot);
        }
    }
    serde_json::to_vec(&envelope).ok()
}

fn normalize_lines(input: Value) -> Option<Value> {
    let (texts, compact) = match (input.get("texts"), input.get("texts_b64")) {
        (Some(rows), None) => (rows.as_array()?, false),
        (None, Some(rows)) => (rows.as_array()?, true),
        _ => return None,
    };
    // Only explicit context files can share a larger request. A diff
    // always refers to one old/new pair, never to a batch of contexts.
    if !(1..=25).contains(&texts.len()) || (texts.len() > 2 && input.get("change").is_some()) {
        return None;
    }
    let mut lines = Vec::with_capacity(texts.len());
    for text in texts {
        let decoded;
        let raw = if compact {
            decoded = decode_review_text(text.as_str()?, 256 * 1024)?;
            decoded.as_str()
        } else {
            text.as_str()?
        };
        if texts.len() > 2 && (raw.is_empty() || raw.len() > 256 * 1024) {
            return None;
        }
        let normalized = raw.replace("\r\n", "\n").replace('\r', "\n");
        lines.push(
            normalized
                .split_terminator('\n')
                .map(str::to_owned)
                .collect::<Vec<_>>(),
        );
    }
    let mut rows = json!(lines);
    let mut reply = json!({});
    if let Some(change) = input
        .get("change")
        .and_then(|request| normalized_change(&mut rows, request))
    {
        reply["change"] = change;
    }
    reply["lines"] = rows;
    Some(reply)
}

fn normalized_change(lines: &mut Value, request: &Value) -> Option<Value> {
    let [old, new] = lines.as_array()?.as_slice() else {
        return None;
    };
    let (old, new) = (old.as_array()?, new.as_array()?);
    let spans = request.get("definition_spans");
    if old == new || request.as_object()?.len() != 2 + usize::from(spans.is_some()) {
        return None;
    }
    let mut diff = json!({
        "before": request.get("before")?.as_str()?,
        "after": request.get("after")?.as_str()?,
    });
    if let Some(spans) = spans {
        diff["definition_spans"] = Value::Array(spans.as_array()?.clone());
    }
    if spans.is_none() || old.len().max(new.len()) > 4096 {
        if !old.is_empty() && !new.is_empty() {
            // Lend the normalized rows to the bounded matcher. Always return
            // them to Python, including when alignment cannot be proved.
            diff["aligned_lines"] = lines.take();
            let result = review_packet_diff::render(&diff);
            *lines = diff["aligned_lines"].take();
            return result;
        }
        diff["whole_file"] = json!([old.len(), new.len()]);
    } else {
        // Send only edit operations back alongside the already normalized
        // snapshots. The diff engine shares equality classes across both sides.
        let mut ids = HashMap::new();
        let mut sides = Vec::new();
        for side in [old, new] {
            let mut keys = Vec::with_capacity(side.len());
            for line in side {
                let next = ids.len();
                keys.push(ids.entry(line.as_str()?).or_insert(next).to_string());
            }
            sides.push(keys);
        }
        diff["line_ids"] = json!(sides);
        diff["allow_definition_overlap"] = json!(true);
    }
    review_packet_diff::render(&diff)
}

fn parse_metadata(input: Value) -> Option<Value> {
    let text = input.get("text")?.as_str()?;
    if text.len() > 65536 {
        return None;
    }
    let value = serde_json::from_str(text).ok()?;
    integral_json(&value).then(|| json!({"value": value}))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn budget_input() -> Value {
        json!({
            "packet":{"kind":"review_packet","schema_version":1,"context_only":true,
                      "no_execution":true,"packet_sha256":"0".repeat(64),"max_bytes":2048,
                      "files":[{"status":"added","path":"a"},{"status":"added","path":"b"}],
                      "diffs":[],"definitions":[],"contexts":[],"contracts":[],"findings":[]},
            "fixed":[], "pending":[]
        })
    }

    #[test]
    fn cli_digest_keeps_nested_names_and_checks_exact_bytes_before_overflow() {
        let mut packet = budget_input()["packet"].clone();
        packet["checks"] = json!([{
            "z": [{"packet_sha256": "kept", "a": "한😀\n\""}],
            "a": [null, false, {"y": 42, "b": "\\t"}]
        }]);
        let mut expected = packet.clone();
        let mut body = packet.clone();
        body.as_object_mut().unwrap().remove("packet_sha256");
        let digest = Sha256::digest(render(body).unwrap());
        expected["packet_sha256"] = json!(format!("{digest:x}"));
        let text = render(expected.clone()).unwrap();
        let size = text.len();
        let cli = finish_packet(packet.clone(), size, size, true).unwrap();
        assert_eq!(cli["text"], text);
        let library = finish_packet(packet.clone(), size, size, false).unwrap();
        assert_eq!(
            serde_json::to_vec(&library["packet"]).unwrap(),
            serde_json::to_vec(&expected).unwrap()
        );
        for output in [true, false] {
            assert!(finish_packet(packet.clone(), size + 1, size, output).is_none());
            assert!(finish_packet(packet.clone(), size - 1, size, output).is_none());
            assert_eq!(
                finish_packet(packet.clone(), size, size - 1, output),
                Some(json!({"error": "review packet metadata exceeds its output budget"}))
            );
        }
    }

    #[test]
    fn incremental_budget_matches_exact_utf8_boundary_and_rejects_accounting_drift() {
        let mut input = budget_input();
        let empty = ReviewPacketAssembly::build(input.clone()).unwrap();
        assert_eq!(empty["packet"]["omissions"], json!([]));
        let row = json!({"path":"p","lines":["한😀\n\t\"\\", "", "x".repeat(2000)],
                         "nested":{"z":[],"a":[true, null, {}]}});
        let mut expected = input["packet"].clone();
        expected["omissions"] = json!([]);
        expected["contexts"] = json!([row]);
        let size = render(expected.clone()).unwrap().len();
        assert!((2049..9999).contains(&size));
        assert!(finish_packet(expected.clone(), size + 1, 9999, false).is_none());
        let omission = json!({"reason":"exceeds_max_bytes","path":"p"});
        input["pending"] = json!([["contexts", row, omission]]);
        for limit in [size - 1, size, size + 1] {
            input["packet"]["max_bytes"] = json!(limit);
            expected["max_bytes"] = json!(limit);
            let mut target = expected.clone();
            if limit < size {
                target["contexts"] = json!([]);
                target["omissions"] = json!([omission]);
            }
            target.as_object_mut().unwrap().remove("packet_sha256");
            let hash = Sha256::digest(render(target.clone()).unwrap());
            target["packet_sha256"] = json!(format!("{hash:x}"));
            let text = render(target.clone()).unwrap();
            assert!(text.len() <= limit);
            for output in [false, true] {
                input["render_output"] = json!(output);
                let result = ReviewPacketAssembly::build(input.clone()).unwrap();
                if output {
                    assert_eq!(result, json!({"text":text}));
                } else {
                    assert_eq!(result, json!({"packet":target}));
                }
            }
        }
    }

    #[test]
    fn rejected_middle_row_keeps_budget_and_only_kept_diffs_cover_added_files() {
        let mut input = budget_input();
        let large = "한".repeat(900);
        input["fixed"] = json!([{"reason":"prior","details":[1, false]}]);
        input["pending"] = json!([
            ["diffs",{"path":"a","lines":["x"]},{"path":"a"}],
            ["diffs",{"path":"b","lines":[large]},{"path":"b"}],
            ["diffs",{"path":"c","lines":["y"]},{"path":"c"}],
            ["definitions",{"path":"a"},{"path":"a","reason":"exceeds_max_bytes"}],
            ["contracts",{"path":"a"},{"path":"a","reason":"exceeds_max_bytes"}],
            ["definitions",{"path":"b","lines":["z"]},{"path":"b","symbol":"small"}],
            ["definitions",{"path":"b","lines":[large]},{"path":"b","symbol":"huge"}]
        ]);
        let result = ReviewPacketAssembly::build(input).unwrap();
        let packet = &result["packet"];
        assert_eq!(
            packet["diffs"],
            json!([{"path":"a","lines":["x"]},{"path":"c","lines":["y"]}])
        );
        assert_eq!(packet["definitions"], json!([{"path":"b","lines":["z"]}]));
        assert_eq!(packet["contracts"], json!([]));
        assert_eq!(
            packet["omissions"],
            json!([
                {"reason":"prior","details":[1,false]},
                {"path":"a","reason":"covered_by_diff"},
                {"path":"a","reason":"covered_by_diff"},
                {"path":"b"},{"path":"b","symbol":"huge"}
            ])
        );
    }

    #[test]
    fn encoded_shared_rows_require_one_valid_diff_parent_and_one_pool() {
        let mut input = json!({
            "bounded_groups":{"diffs":[{"path":"p","lines":[0]}],"contract_excerpts":[],
                "source_excerpts":[{"path":"p","role":"changed","symbol":"f","lines":[1]}],
                "findings":[]},
            "shared_line_pool_b64":"WyIr7ZWc8J+YgCIsMF0"
        });
        let mut restored = input.clone();
        assert!(prepare_groups(&mut restored, 2048).is_some());
        assert_eq!(restored["line_pool"], json!(["+한😀", 0]));
        for key in ["line_pool", "shared_line_pool", "line_pool_b64", "groups"] {
            let mut mixed = input.clone();
            mixed[key] = json!([]);
            assert!(prepare_groups(&mut mixed, 2048).is_none());
        }
        // Padding, self-reference, deletion, boolean and nested arrays.
        for bad in [
            "WyIr7ZWc8J+YgCIsMF0=",
            "WyIr7ZWc8J+YgCIsMV0",
            "WyIt7ZWc8J+YgCIsMF0",
            "WyIr7ZWc8J+YgCIsZmFsc2Vd",
            "W1siKyJdLDBd",
        ] {
            input["shared_line_pool_b64"] = json!(bad);
            assert!(prepare_groups(&mut input.clone(), 2048).is_none());
        }
    }

    #[test]
    fn compact_render_uses_canonical_order_and_rejects_invalid_packets() {
        let raw = "eyJ6Ijoi7ZWc8J+YgCIsInNjaGVtYV92ZXJzaW9uIjoxLCJhIjpbdHJ1ZSwyXX0";
        let expected = render(json!({"z":"한😀","schema_version":1,"a":[true,2]})).unwrap();
        assert_eq!(
            render_utf8(json!({"packet_b64":raw})),
            Some(json!({"text":expected}))
        );
        for invalid in [
            "eyJzY2hlbWFfdmVyc2lvbiI6Mn0",
            "eyJzY2hlbWFfdmVyc2lvbiI6MSwiYSI6MS4yNX0",
            "W10",
            "not/base64!",
            "YQ",
            "/w",
        ] {
            assert!(render_utf8(json!({"packet_b64":invalid})).is_none());
        }
        assert!(render_utf8(json!({"packet_b64":raw,"packet":{}})).is_none());
    }

    #[test]
    fn compact_rows_keep_the_change_and_do_not_cross_snapshot_boundaries() {
        let rows = json!({"schema_version":1,"result":{
            "lines":[["a","","","한","한"],["한","b","",""],[]],
            "change":{"line_ops":["--- a","+++ b"]}
        }});
        let bytes = compact_normalized_rows(rows.clone()).unwrap();
        let compact: Value = serde_json::from_slice(&bytes).unwrap();
        assert_eq!(compact["result"]["change"], rows["result"]["change"]);
        assert!(compact["result"].get("lines").is_none());
        assert_eq!(
            compact["result"]["line_runs"],
            json!([["a", ["", 2], ["한", 2]], ["한", "b", ["", 2]], []])
        );
    }

    #[test]
    fn alternating_rows_use_only_prior_literal_runs_of_the_same_snapshot() {
        let mut left = ["", "x"].repeat(85_000);
        left.extend(["x", "", "x", "x", ""]);
        let right = ["x", ""].repeat(85_000);
        let rows = json!({"schema_version":1, "result":{"lines":[left,right],
            "change":{"line_ops":["--- a","+++ b"]}}});
        assert!(serde_json::to_vec(&rows).unwrap().len() > MAX_MESSAGE);
        let bytes = compact_normalized_rows(rows.clone()).unwrap();
        assert!(bytes.len() < MAX_MESSAGE);
        let reply: Value = serde_json::from_slice(&bytes).unwrap();
        let runs = &reply["result"]["line_runs"];
        assert_eq!(reply["result"]["change"], rows["result"]["change"]);
        assert_eq!(
            &runs[0].as_array().unwrap()[..4],
            &[json!(""), json!("x"), json!(0), json!(1)]
        );
        assert_eq!(
            &runs[1].as_array().unwrap()[..4],
            &[json!("x"), json!(""), json!(0), json!(1)]
        );
        assert_eq!(runs[0][169_999], json!(["x", 2]));
        assert_eq!(runs[0][170_001], json!(169_999));
    }

    #[test]
    fn context_batches_preserve_order_and_decline_diff_or_oversize_inputs() {
        let encoded = json!(["7ZWc6riADQrwn5iADQ", "YWJj", "7ZWc6riACmFiYwo"]);
        assert_eq!(
            normalize_lines(json!({"texts_b64":encoded})),
            Some(json!({"lines":[["한글","😀"],["abc"],["한글","abc"]]}))
        );
        let full = vec!["YQ"; 25];
        assert_eq!(
            normalize_lines(json!({"texts_b64":full})),
            Some(json!({"lines":vec![vec!["a"];25]}))
        );
        for bad in [
            json!({"texts_b64":encoded, "change":{}}),
            json!({"texts_b64":vec!["YQ";26]}),
            json!({"texts":["a","b","c"],"change":{}}),
            json!({"texts":["a","b","c".repeat(256 * 1024 + 1)]}),
            json!({"texts_b64":["YQ","YQ","YWJj".repeat(87382)]}),
        ] {
            assert!(normalize_lines(bad).is_none());
        }
    }

    #[test]
    fn compact_snapshots_match_plain_rows_and_change_selection() {
        let change = json!({"before":"a/p","after":"b/p","definition_spans":[[2,2]]});
        let plain = json!({"texts":["한글\r\n😀\r","한글\nabc\n"],"change":change});
        let packed = json!({"texts_b64":["7ZWc6riADQrwn5iADQ","7ZWc6riACmFiYwo"],"change":change});
        let result = normalize_lines(packed).unwrap();
        assert_eq!(result, normalize_lines(plain).unwrap());
        assert_eq!(result["change"]["definitions"], json!([0]));
        assert_eq!(decode_review_text("YWJj", 3).as_deref(), Some("abc"));
        assert!(decode_review_text("YWJj", 2).is_none());
        assert_eq!(decode_review_text("", 0).as_deref(), Some(""));
        for invalid in [
            json!({"texts_b64":["YQ"],"texts":["a"]}),
            json!({"texts_b64":["","",""]}),
            json!({"texts_b64":["YQ",false]}),
            json!({"texts_b64":["YQ","YR"]}),
            json!({"texts_b64":["YQ=="]}),
            json!({"texts_b64":["Y"]}),
            json!({"texts_b64":["AA"]}),
            json!({"texts_b64":["/w"]}),
            json!({"texts_b64":["YWJj".repeat(87382)]}),
        ] {
            assert!(normalize_lines(invalid).is_none());
        }
    }

    #[test]
    fn display_only_changes_keep_autojunk_and_do_not_invent_definitions() {
        let repeated = "same\r".repeat(4100);
        let mut input = json!({
            "texts":[format!("old\r{repeated}"), format!("new\r{repeated}")],
            "change":{"before":"a/n","after":"b/n"}
        });
        let value = normalize_lines(input.clone()).unwrap();
        assert_eq!(
            value["change"],
            json!({
                "line_ops":["--- a/n","+++ b/n","@@ -1,4101 +1,4101 @@",["-",4101],["+",4101]]
            })
        );
        assert_eq!(value["lines"][1][4100], "same");
        input["texts"] = json!(["", "한글\r\n😀"]);
        assert_eq!(
            normalize_lines(input.clone()).unwrap()["change"],
            json!({
                "line_ops":["--- a/n","+++ b/n","@@ -0,0 +1,2 @@",["+",2]]
            })
        );
        input["change"]["other"] = json!(false);
        assert_eq!(
            normalize_lines(input),
            Some(json!({"lines":[[],["한글","😀"]]}))
        );
    }

    #[test]
    fn normalized_snapshots_share_line_ids_and_definition_changes() {
        let mut input = json!({"texts":["def f():\r\n    pass\r","def f():\r    return 1\n"],
            "change":{"before":"a/a.py","after":"b/a.py","definition_spans":[[1,2]]}});
        let value = normalize_lines(input.clone()).unwrap();
        assert_eq!(
            value["lines"],
            json!([["def f():", "    pass"], ["def f():", "    return 1"]])
        );
        assert_eq!(
            value["change"],
            json!({
                "line_ops":["--- a/a.py","+++ b/a.py","@@ -1,2 +1,2 @@",[" ",1],["-",1],["+",1]],
                "definitions":[0],"unindexed":false
            })
        );
        input["change"]["definition_spans"] = json!(false);
        assert_eq!(
            normalize_lines(input.clone()),
            Some(json!({"lines":value["lines"]}))
        );
        input["texts"] = json!(["a", false]);
        assert!(normalize_lines(input).is_none());
    }

    #[test]
    fn large_popular_runs_distinguish_display_anchors_and_keep_rows_on_decline() {
        let repeated = "    # same\n".repeat(4096);
        let review = |left: &str, right: &str| {
            let input = json!({"texts":[
                format!("def run():\r\n    return 0\n{repeated}{left}"),
                format!("def run():\n    return 1\n{repeated}{right}")],
                "change":{"before":"a/p","after":"b/p","definition_spans":[[1,2]]}});
            normalize_lines(input).unwrap()
        };
        let accepted = review("# anchor", "# anchor");
        assert_eq!(
            accepted["change"],
            json!({
                "line_ops":["--- a/p","+++ b/p","@@ -1,5 +1,5 @@",[" ",1],["-",1],["+",1],[" ",3]],
                "definitions":[0],"unindexed":false
            })
        );
        assert_eq!(accepted["lines"][0][4098], "# anchor");
        let unseeded = review("", "");
        assert_eq!(
            unseeded["change"],
            json!({
                "line_ops":["--- a/p","+++ b/p","@@ -1,4098 +1,4098 @@",[" ",1],["-",4097],["+",4097]],
                "definitions":[0],"unindexed":false
            })
        );
        assert_eq!(unseeded["lines"][1][4097], "    # same");
        let seeds = "# a\n# a\n# b";
        assert_eq!(review(seeds, seeds)["change"], accepted["change"]);
        // Reordered anchors compete with the long body in the exact sweep.
        for (a, b) in [("# a\n# b", "# b\n# a"), (seeds, "# b\n# a\n# a")] {
            let result = review(a, b);
            assert_eq!(result["change"]["definitions"], json!([0]));
            assert_eq!(result["change"]["unindexed"], true);
            assert_eq!(result["lines"][1][1], "    return 1");
            assert_eq!(result["lines"][0][4097], "    # same");
        }
        let mixed = "# a\n# b\n".repeat(1100);
        let shifted = "# b\n# a\n".repeat(1100);
        let shifted_result = review(&mixed, &shifted);
        assert_eq!(shifted_result["change"]["definitions"], json!([0]));
        assert_eq!(shifted_result["change"]["unindexed"], true);
        // Invalid spans must preserve normalized rows even for a large diff.
        let declined = normalize_lines(json!({
            "texts":[format!("def run():\n    return 0\n{repeated}{mixed}"),
                     format!("def run():\n    return 1\n{repeated}{shifted}")],
            "change":{"before":"a/p","after":"b/p","definition_spans":false}
        })).unwrap();
        assert!(declined.get("change").is_none());
        assert_eq!(declined["lines"][1][1], "    return 1");
        assert_eq!(declined["lines"][0][4097], "    # same");
    }

    #[test]
    fn reordered_sparse_definitions_use_exact_gaps_and_display_hunks() {
        let prefix = (0..4100)
            .map(|i| format!("# {i}\r"))
            .collect::<Vec<_>>()
            .concat();
        let input = json!({"texts":[
            format!("{prefix}def a(): pass\rdef b(): pass\rdef c(): pass"),
            format!("{prefix}def b(): pass\rdef a(): pass\rdef c(): pass")],
            "change":{"before":"a/p.py","after":"b/p.py",
                      "definition_spans":[[4102,4102],[4101,4101],[4103,4103]]}});
        assert_eq!(
            normalize_lines(input).unwrap()["change"],
            json!({
                "line_ops":["--- a/p.py","+++ b/p.py","@@ -4098,6 +4098,6 @@",
                            [" ",3],["+",1],[" ",1],["-",1],[" ",1]],
                "definitions":[1,0,2],"unindexed":false
            })
        );
    }

    #[test]
    fn wide_segments_preserve_first_use_and_charge_every_occurrence_before_omission() {
        let pool: Vec<_> = (0..96).map(|i| json!(format!("+{i}"))).collect();
        let slots: Vec<_> = (0..96).collect();
        let order: String = (b' '..=b'~').flat_map(|b| [' ', char::from(b)]).collect();
        let valid = format!("{order}!   ! ");
        let mut entry = json!({"slots": slots, "pairs": valid});
        let lines = pooled_lines(std::slice::from_ref(&entry), &pool).unwrap();
        assert_eq!(&lines[94..], &["+94", "+95", "+0", "+95"]);
        let mut input = json!({
            "line_pool":pool, "bounded_groups":{"source_excerpts":[],"contract_excerpts":[],
            "findings":[],"diffs":[{"path":"p","lines":[[0,MAX_MESSAGE / 3],entry]}]}
        });
        assert!(prepare_groups(&mut input, 2048).is_none());
        for invalid in [
            format!("{order}!"),
            format!("{order}  "),
            format!("{order}!!"),
            format!("{order} \u{7f}"),
            format!("{order}\n "),
            "  ".repeat(MAX_MESSAGE / 3 + 1),
        ] {
            entry["pairs"] = json!(invalid);
            assert!(pooled_lines(std::slice::from_ref(&entry), &pool).is_none());
        }
        entry["pairs"] = json!(valid);
        entry["order"] = json!(" ");
        assert!(pooled_lines(&[entry], &pool).is_none());
    }

    #[test]
    fn interleaved_diff_segments_restore_lines_and_share_the_run_budget() {
        let mut input = json!({
            "packet":{"kind":"review_packet","schema_version":1,"context_only":true,"no_execution":true,
                      "packet_sha256":"0".repeat(64),"max_bytes":2048,"files":[],
                      "diffs":[],"definitions":[],"contexts":[],"contracts":[],"findings":[]},
            "fixed":[], "line_pool":["head","+","한"],
            "bounded_groups":{"diffs":[{"path":"p","lines":[0,{"slots":[2,1],"order":" ! !"},[1,3]]}],
                              "source_excerpts":[],"findings":[],"contract_excerpts":[]}
        });
        let mut flat = input.clone();
        flat["bounded_groups"]["diffs"][0]["lines"] = json!([0, 2, 1, 2, 1, 1, 1, 1]);
        let expected = ReviewPacketAssembly::build(flat).unwrap();
        assert_eq!(ReviewPacketAssembly::build(input.clone()), Some(expected));
        for entry in [
            json!({"slots":[0],"order":""}),
            json!({"slots":[1],"order":"\n"}),
            json!({"slots":[0,2],"order":"! "}),
            json!({"slots":[1,2],"order":" "}),
            json!({"slots":[0,0],"order":" !"}),
            json!({"slots":[true],"order":" "}),
            json!({"slots":[3],"order":" "}),
            json!({"slots":[0],"order":" !"}),
            json!({"slots":[1],"order":" ","count":1}),
        ] {
            let mut bad = input.clone();
            bad["bounded_groups"]["diffs"][0]["lines"][1] = entry;
            assert!(ReviewPacketAssembly::build(bad).is_none());
        }
        // The first section already exceeds the output budget. A second
        // interleaved section must still fit the aggregate expansion budget.
        input["bounded_groups"]["diffs"] = json!([
            {"path":"p","lines":[[2,262141]]},
            {"path":"q","lines":[{"slots":[2,1],"order":" ! !"}]}
        ]);
        assert!(prepare_groups(&mut input.clone(), 2048).is_some());
        input["bounded_groups"]["diffs"][1]["lines"][0]["order"] = json!(" ! ! ");
        assert!(prepare_groups(&mut input, 2048).is_none());
    }

    #[test]
    fn dense_diff_runs_restore_identical_packet_and_validate_all_references() {
        let mut input = json!({
            "packet":{"kind":"review_packet","schema_version":1,"context_only":true,"no_execution":true,
                      "packet_sha256":"0".repeat(64),"max_bytes":2048,"files":[],
                      "diffs":[],"definitions":[],"contexts":[],"contracts":[],"findings":[]},
            "fixed":[], "line_pool":["head","+","한"],
            "bounded_groups":{"diffs":[{"path":"p","lines":[0,[1,3],2,2]}],
                              "source_excerpts":[],"findings":[],"contract_excerpts":[]}
        });
        let mut flat = input.clone();
        flat["bounded_groups"]["diffs"][0]["lines"] = json!([0, 1, 1, 1, 2, 2]);
        let expected = ReviewPacketAssembly::build(flat).unwrap();
        assert_eq!(
            expected["packet"]["diffs"][0]["lines"],
            json!(["head", "+", "+", "+", "한", "한"])
        );
        assert_eq!(ReviewPacketAssembly::build(input.clone()), Some(expected));
        for bad in [
            json!([1, 0]),
            json!([1, 2]),
            json!([1, true]),
            json!([1, 3, 4]),
            json!([3, 3]),
            json!([[1], 3]),
            json!([1, u64::MAX]),
        ] {
            input["bounded_groups"]["diffs"][0]["lines"][1] = bad;
            assert!(ReviewPacketAssembly::build(input.clone()).is_none());
        }
        // Four bytes including the separator for each Hangul row. References
        // beyond the first oversized body must still consume the shared budget.
        input["bounded_groups"]["diffs"] = json!([
            {"path":"p","lines":[[2,131072]]}, {"path":"q","lines":[[2,131072]]}
        ]);
        assert!(prepare_groups(&mut input.clone(), 2048).is_some());
        input["bounded_groups"]["diffs"][1]["lines"] = json!([[2, 131073]]);
        assert!(prepare_groups(&mut input.clone(), 2048).is_none());
        input["bounded_groups"]["diffs"] = json!([]);
        input["bounded_groups"]["source_excerpts"] = json!([
            {"path":"p","role":"changed","symbol":"name","lines":[[1,3]]}
        ]);
        assert!(prepare_groups(&mut input, 2048).is_none());
    }

    #[test]
    fn bounded_sections_preserve_priority_and_reject_unproven_omissions() {
        let mut input = json!({
            "packet":{"kind":"review_packet","schema_version":1,"context_only":true,"no_execution":true,
                      "packet_sha256":"0".repeat(64),"max_bytes":2048,
                      "files":[{"status":"added","path":"p"}],
                      "diffs":[],"definitions":[],"contexts":[],"contracts":[],"findings":[]},
            "fixed":[], "line_pool":["def tiny(): pass"],
            "bounded_groups":{"diffs":[{"path":"p","lines":{"count":1,"utf8":2046}}],
                "source_excerpts":[{"path":"p","role":"changed","symbol":"tiny","lines":[0]},
                                   {"path":"p","role":"changed","symbol":"large",
                                    "lines":{"count":700,"utf8":0}}],
                "findings":[], "contract_excerpts":[]}
        });
        let mut plain = input.clone();
        let mut groups = plain
            .as_object_mut()
            .unwrap()
            .remove("bounded_groups")
            .unwrap();
        plain.as_object_mut().unwrap().remove("line_pool");
        groups["diffs"][0]["lines"] = json!(["가".repeat(682)]);
        groups["source_excerpts"][0]["lines"] = input["line_pool"].clone();
        groups["source_excerpts"][1]["lines"] = json!(vec![""; 700]);
        plain["groups"] = groups;
        let expected = ReviewPacketAssembly::build(plain).unwrap();
        assert_eq!(expected["packet"]["definitions"][0]["symbol"], "tiny");
        assert_eq!(expected["packet"]["omissions"][1]["symbol"], "large");
        let mut compact = input.clone();
        compact["line_pool_b64"] = json!("WyJkZWYgdGlueSgpOiBwYXNzIiwi7ZWc8J+YgCJd");
        assert!(ReviewPacketAssembly::build(compact.clone()).is_none());
        compact.as_object_mut().unwrap().remove("line_pool");
        assert_eq!(
            ReviewPacketAssembly::build(compact.clone()),
            Some(expected.clone())
        );
        compact["bounded_groups"]["source_excerpts"][0]["lines"] = json!([1]);
        let decoded = ReviewPacketAssembly::build(compact.clone()).unwrap();
        assert_eq!(
            decoded["packet"]["definitions"][0]["lines"],
            json!(["한😀"])
        );
        for invalid in [
            "W10",
            "W2ZhbHNlXQ",
            "eyJpIjowfQ",
            "YWJj",
            "AA",
            "/w",
            "bad=",
        ] {
            compact["line_pool_b64"] = json!(invalid);
            assert!(ReviewPacketAssembly::build(compact.clone()).is_none());
        }
        assert_eq!(ReviewPacketAssembly::build(input.clone()), Some(expected));
        for invalid in [
            json!({"count":1,"utf8":2045}),
            json!({"count":0,"utf8":9999}),
            json!({"count":false,"utf8":9999}),
            json!({"count":u64::MAX,"utf8":1}),
            json!({"count":1,"utf8":9999,"extra":0}),
        ] {
            input["bounded_groups"]["diffs"][0]["lines"] = invalid;
            assert!(ReviewPacketAssembly::build(input.clone()).is_none());
        }
    }

    #[test]
    fn packed_lines_keep_added_excerpts_when_the_whole_diff_does_not_fit() {
        let mut input = json!({
            "packet":{"kind":"review_packet","schema_version":1,"context_only":true,"no_execution":true,
                      "packet_sha256":"0".repeat(64),"max_bytes":2048,
                      "files":[{"status":"added","path":"p"}],
                      "diffs":[],"definitions":[],"contexts":[],"contracts":[],"findings":[]},
            "fixed":[], "line_pool":["--- a/p","+++ b/p","@@ -0,0 +1,3 @@",
                                      format!("+{}", "가".repeat(400)), "++한"],
            "packed_groups":{"diffs":[{"path":"p","lines":[0,1,2,3,3,4]}],
                             "source_spans":[{"path":"p","role":"changed","symbol":"x",
                                              "start_line":3,"end_line":3}],
                             "findings":[], "contract_excerpts":[
                                {"path":"lib","role":"call_contract","symbol":"api","start_line":1,
                                 "end_line":1,"signature":"def api():"}]}
        });
        let mut plain = input.clone();
        let mut groups = plain
            .as_object_mut()
            .unwrap()
            .remove("packed_groups")
            .unwrap();
        let pool = plain.as_object_mut().unwrap().remove("line_pool").unwrap();
        groups["diffs"][0]["lines"] = json!([pool[0], pool[1], pool[2], pool[3], pool[3], pool[4]]);
        plain["groups"] = groups;
        let expected = ReviewPacketAssembly::build(plain).unwrap();
        assert_eq!(
            expected["packet"]["contracts"][0]["signature"],
            "def api():"
        );
        assert_eq!(
            expected["packet"]["definitions"][0]["lines"],
            json!(["+한"])
        );
        assert_eq!(
            expected["packet"]["omissions"][0]["reason"],
            "exceeds_max_bytes"
        );
        assert_eq!(ReviewPacketAssembly::build(input.clone()), Some(expected));
        for bad in [json!(false), json!(5), json!(-1), json!("4")] {
            input["packed_groups"]["diffs"][0]["lines"][5] = bad;
            assert!(ReviewPacketAssembly::build(input.clone()).is_none());
        }
        input["packed_groups"]["diffs"][0]["lines"][5] = json!(4);
        input["groups"] = json!({});
        assert!(ReviewPacketAssembly::build(input).is_none());
    }

    #[test]
    fn evidence_drops_only_covered_contexts_and_builds_omissions_before_priority() {
        let mut groups = json!({
            "contract_excerpts": [],
            "diffs": [{"path":"app"}],
            "findings": [{"file":"review", "id":"f1", "state":"open"}],
            "source_excerpts": [
                {"path":"app", "symbol":"a", "role":"changed"},
                {"path":"app", "symbol":"b", "role":"helper"},
                {"path":"app", "symbol":"b", "role":"context"},
                {"path":"other", "symbol":"b", "role":"context"}
            ]
        });
        let mut invalid = groups.clone();
        invalid["source_excerpts"][0]["role"] = json!("unknown");
        assert!(prepare_evidence(&mut invalid).is_none());
        prepare_evidence(&mut groups).unwrap();
        assert_eq!(groups["contexts"].as_array().unwrap().len(), 1);
        assert_eq!(
            groups["contexts"][0][2],
            json!({"kind":"context", "symbol":"b",
            "path":"other","reason":"exceeds_max_bytes"})
        );
        assert_eq!(groups["changed"][0][0], "definitions");
        assert_eq!(groups["helpers"][0][2]["kind"], "definition");
        assert_eq!(groups["findings"][0][2]["symbol"], "f1");
        assert!(groups["diffs"][0][2].get("symbol").is_none());
    }

    #[test]
    fn prioritize_before_counting_and_keep_stable_omissions() {
        let mut input = json!({"groups": {
            "diffs": [["diffs", {"path":"diff"}, {}]],
            "findings": [
                ["findings", {"file":"a", "state":"resolved"}, {"symbol":"a"}],
                ["findings", {"file":"b", "state":"stale"}, {}],
                ["findings", {"file":"c", "state":"open"}, {}],
                ["findings", {"file":"d", "state":"resolved"}, {"symbol":"d"}]
            ],
            "contexts": [["contexts", {"path":"extra"}, {}]],
            "contracts": [["contracts", {"path":"api"}, {}]],
            "changed": vec![json!(["definitions", {"path":"new"}, {}]); 123],
            "helpers": [["definitions", {"path":"helper"}, {"symbol":"helper"}]]
        }});
        let mut fixed = vec![json!({"reason":"earlier"})];
        let rows = prioritize(&input, &mut fixed).unwrap();
        assert_eq!(rows.len(), 128);
        let first: Vec<_> = rows.iter().take(6).map(|s| s.path).collect();
        assert_eq!(first, ["diff", "b", "c", "extra", "api", "new"]);
        assert_eq!(fixed[0]["reason"], "earlier");
        assert_eq!(
            fixed[1..],
            ["helper", "a", "d"]
                .map(|symbol| { json!({"symbol":symbol, "reason":"section_count_budget"}) })
        );
        input["groups"]["helpers"] = json!([["diffs", {"path":"invalid"}, {}]]);
        assert!(prioritize(&input, &mut vec![]).is_none());
    }

    #[test]
    fn legacy_pending_stays_bounded_and_cannot_override_groups() {
        let row = json!(["diffs", {"path":"source"}, {}]);
        let mut input = json!({"pending": vec![row.clone(); 128]});
        assert_eq!(prioritize(&input, &mut vec![]).unwrap().len(), 128);
        input["pending"].as_array_mut().unwrap().push(row);
        assert!(prioritize(&input, &mut vec![]).is_none());
        assert!(prioritize(&json!({"pending": [], "groups": {}}), &mut vec![]).is_none());
    }
}
