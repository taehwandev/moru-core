//! owner: canonical, read-only skill history batches.
//! allowed imports: LocalState, std, serde, sha2 and curator ranking.
//! forbidden imports: writers, locks, providers, gate or review policy.
//! callers/tests: completion probe, agent_skill_history, skill_history_tests.
//! verification: stable ties, digest binding, malformed and legacy declines.
use super::skill_curator_latest_gaps;
use crate::callback_state::LocalState;
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    os::unix::fs::MetadataExt,
    path::{Component, Path, PathBuf},
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Batch {
    directory: PathBuf,
    ids: Vec<String>,
    signals: Vec<String>,
    query: Value,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Record {
    schema_version: u8,
    privacy: String,
    status: String,
    observation_id: String,
    candidate_id: String,
    skill_id: String,
    signal: String,
    occurrence_key: String,
    candidate_order: u64,
    created_at: String,
    #[serde(default)]
    gap_type: String,
}

fn opaque(value: &str) -> bool {
    value.len() == 16
        && value
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

fn slug(value: &str) -> bool {
    (2..=41).contains(&value.len())
        && value.as_bytes()[0].is_ascii_lowercase()
        && value
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
}

fn hashed(seed: &str, expected: &str) -> bool {
    opaque(expected) && format!("{:x}", Sha256::digest(seed.as_bytes())).starts_with(expected)
}

impl Record {
    // A single legacy alias, noncanonical identity or extended schema sends the
    // whole batch through the compatibility code before any caller acts on it.
    fn canonical(&self, id: &str, signals: &[String]) -> bool {
        self.schema_version == 1
            && self.privacy == "safe_slugs_and_opaque_ids_only"
            && self.status == "observed"
            && self.observation_id == id
            && self.candidate_order > 0
            && opaque(&self.occurrence_key)
            && slug(&self.skill_id)
            && signals.contains(&self.signal)
            && (self.gap_type.is_empty() || slug(&self.gap_type))
            && hashed(
                &format!(
                    r#"{{"signal": "{}", "skill_id": "{}"}}"#,
                    self.signal, self.skill_id
                ),
                &self.candidate_id,
            )
            && hashed(
                &format!("{}:{}", self.candidate_id, self.occurrence_key),
                id,
            )
    }
}

pub(super) fn read(operation: &str, payload: &Value) -> Option<Value> {
    let batch: Batch = serde_json::from_value(payload.clone()).ok()?;
    let directory = &batch.directory;
    if !directory.is_absolute()
        || directory
            .components()
            .any(|part| part == Component::ParentDir)
        || !directory.parent()?.ends_with("skill-learning")
        || batch.ids.is_empty()
        || batch.ids.len() > 1024
        || !batch.ids.iter().all(|id| opaque(id))
        || batch.ids.iter().collect::<BTreeSet<_>>().len() != batch.ids.len()
        || batch.signals.len() > 64
        || !batch.signals.iter().all(|signal| slug(signal))
    {
        return None;
    }
    LocalState::safe_path(Path::new("/"), directory)?;
    let value = if operation == "skill-history-newest" {
        if !batch.query.is_null()
            || !(directory.ends_with("completed") || directory.ends_with("observations"))
        {
            return None;
        }
        newest(directory, &batch.ids)?
    } else {
        if !directory.ends_with("observations") {
            return None;
        }
        let mut rows = Vec::with_capacity(batch.ids.len());
        let mut snapshot = (operation == "skill-history-current").then(Sha256::new);
        for id in &batch.ids {
            let path = directory.join(format!("{id}.json"));
            if let Some(digest) = snapshot.as_mut() {
                fingerprint(digest, id, &fs::symlink_metadata(&path).ok()?)?;
            }
            let text = LocalState::read(&path, 4096)?;
            let record: Record = serde_json::from_str(&text).ok()?;
            if !record.canonical(id, &batch.signals) {
                return None;
            }
            rows.push(record);
        }
        let selection = project(operation, &rows, &batch)?;
        match snapshot {
            Some(digest) if !selection.as_array()?.is_empty() => {
                let current = current_counts(&rows, selection.as_array()?)?;
                json!({"current": current, "snapshot": format!("{:x}", digest.finalize())})
            }
            _ => selection,
        }
    };
    Some(json!({"value": value}))
}

fn fingerprint(digest: &mut Sha256, id: &str, metadata: &fs::Metadata) -> Option<()> {
    if !metadata.is_file() {
        return None;
    }
    let modified = i128::from(metadata.mtime()) * 1_000_000_000 + i128::from(metadata.mtime_nsec());
    let changed = i128::from(metadata.ctime()) * 1_000_000_000 + i128::from(metadata.ctime_nsec());
    digest.update(format!(
        "{id}:{}:{}:{}:{modified}:{changed}\n",
        metadata.dev(),
        metadata.ino(),
        metadata.size()
    ));
    Some(())
}

// The same occurrence can have multiple legacy candidates. Keep source
// ordinals and count distinct occurrences for just those candidates.
fn current_counts(rows: &[Record], indices: &[Value]) -> Option<Vec<(usize, usize)>> {
    let mut occurrences = BTreeMap::new();
    let mut current = Vec::with_capacity(indices.len());
    for index in indices {
        let index = usize::try_from(index.as_u64()?).ok()?;
        let candidate = &rows.get(index)?.candidate_id;
        occurrences.entry(candidate).or_insert_with(BTreeSet::new);
        current.push((index, candidate));
    }
    for row in rows {
        if let Some(keys) = occurrences.get_mut(&row.candidate_id) {
            keys.insert(&row.occurrence_key);
        }
    }
    Some(
        current
            .into_iter()
            .map(|(i, key)| (i, occurrences[key].len()))
            .collect(),
    )
}

fn newest(directory: &Path, ids: &[String]) -> Option<Value> {
    let mut ordered = Vec::new();
    for (index, id) in ids.iter().enumerate() {
        let meta = fs::symlink_metadata(directory.join(format!("{id}.json"))).ok()?;
        if !meta.is_file() {
            return None;
        }
        ordered.push((meta.modified().ok()?, id, index));
    }
    ordered.sort_unstable_by(|a, b| b.cmp(a));
    Some(json!(ordered.iter().map(|item| item.2).collect::<Vec<_>>()))
}

fn project(operation: &str, rows: &[Record], batch: &Batch) -> Option<Value> {
    let query = &batch.query;
    let key = || query.as_str().filter(|s| opaque(s));
    match operation {
        "skill-history-first" | "skill-history-current" => {
            let occurrence = key()?;
            let limit = if operation == "skill-history-first" {
                1
            } else {
                rows.len()
            };
            let indices: Vec<_> = rows
                .iter()
                .enumerate()
                .filter(|(_, row)| row.occurrence_key == occurrence)
                .take(limit)
                .map(|(index, _)| index)
                .collect();
            Some(json!(indices))
        }
        "skill-history-order" => {
            let candidate = key()?;
            let last = rows
                .iter()
                .filter(|row| row.candidate_id == candidate)
                .map(|row| row.candidate_order)
                .max()
                .unwrap_or(0);
            Some(json!(last.checked_add(1)?))
        }
        "skill-history-count" => {
            let candidate = key()?;
            let count = rows
                .iter()
                .filter(|row| row.candidate_id == candidate)
                .map(|row| &row.occurrence_key)
                .collect::<BTreeSet<_>>()
                .len();
            Some(json!(count))
        }
        "skill-history-curate" => {
            let threshold = match query {
                Value::Null => None,
                _ => Some(
                    usize::try_from(query.as_u64()?)
                        .ok()
                        .filter(|n| (1..=1024).contains(n))?,
                ),
            };
            let (groups, below) = grouped(rows, threshold)?;
            let queued = queue_size(&batch.directory.parent()?.join("review-queue"))?;
            if threshold.is_none() {
                return Some(json!({"groups":groups,"queued":queued}));
            }
            Some(json!({"eligible":groups,"below":below,"queued":queued}))
        }
        "skill-history-expired" => {
            let keys: BTreeSet<String> = serde_json::from_value(query.clone()).ok()?;
            if keys.len() > 1024 || !keys.iter().all(|s| opaque(s)) {
                return None;
            }
            let indices: Vec<_> = rows
                .iter()
                .enumerate()
                .filter(|(_, row)| keys.contains(&row.candidate_id))
                .map(|(index, _)| index)
                .collect();
            Some(json!(indices))
        }
        "skill-history-retained" if query.is_null() => {
            let mut counts = BTreeMap::new();
            for row in rows {
                *counts.entry(&row.candidate_id).or_insert(0usize) += 1;
            }
            Some(json!(counts))
        }
        _ => None,
    }
}

fn queue_size(directory: &Path) -> Option<usize> {
    if LocalState::absent_dir(directory)? {
        return Some(0);
    }
    let mut total = 0;
    for (i, entry) in fs::read_dir(directory).ok()?.enumerate() {
        if i >= 1024 {
            return None;
        }
        let item = entry.ok()?;
        if item.file_name().to_str()?.ends_with(".json") {
            let kind = item.file_type().ok()?;
            if kind.is_symlink() {
                return None;
            }
            total += usize::from(kind.is_file());
        }
    }
    Some(total)
}

fn grouped(rows: &[Record], threshold: Option<usize>) -> Option<(Vec<Value>, Vec<usize>)> {
    let mut groups: BTreeMap<&str, Vec<(usize, &Record)>> = BTreeMap::new();
    for (i, row) in rows.iter().enumerate() {
        if !matches!(row.created_at.len(), 25 | 32)
            || !row.created_at.ends_with("+00:00")
            || !row
                .created_at
                .bytes()
                .all(|b| b.is_ascii_digit() || b"-T:.+".contains(&b))
        {
            return None;
        }
        groups.entry(&row.candidate_id).or_default().push((i, row));
    }
    let mut result = Vec::new();
    let mut below = Vec::new();
    for (candidate, items) in groups {
        // Canonical IDs bind candidate and occurrence, and duplicate file IDs
        // were rejected at admission. Only counts cross for ineligible groups.
        if threshold.is_some_and(|minimum| items.len() < minimum) {
            below.push(items.len());
            continue;
        }
        let (index, row) = items[0];
        let first = items.iter().map(|(_, r)| &r.created_at).min()?;
        let last = items.iter().map(|(_, r)| &r.created_at).max()?;
        let gaps: BTreeSet<_> = items
            .iter()
            .map(|(_, r)| r.gap_type.as_str())
            .filter(|s| !s.is_empty())
            .collect();
        let metadata: Vec<_> = items
            .iter()
            .map(|(_, r)| (Some(r.candidate_order), String::new(), r.gap_type.clone()))
            .collect();
        let latest = skill_curator_latest_gaps::latest_gaps(&metadata);
        // Keep the full tail for terminal checks, even when the queue only
        // carries a prefix. The split also identifies tied latest gaps.
        let (ordered, priority) = if threshold.is_some() {
            let ranked: Vec<_> = latest
                .iter()
                .chain(gaps.difference(&latest))
                .copied()
                .collect();
            (ranked, json!(latest.len()))
        } else {
            (gaps.into_iter().collect(), json!(latest))
        };
        let group = json!([
            candidate,
            row.skill_id,
            row.signal,
            items.len(),
            first,
            last,
            ordered,
            priority
        ]);
        result.push((last, index, group));
    }
    // Python's stable reverse sort keeps first encounter order when timestamps tie.
    result.sort_by(|a, b| b.0.cmp(a.0).then(a.1.cmp(&b.1)));
    Some((
        result.into_iter().map(|(_, _, group)| group).collect(),
        below,
    ))
}

#[cfg(test)]
#[path = "skill_history_tests.rs"]
mod tests;
