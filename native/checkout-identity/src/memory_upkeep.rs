//! owner: MemoryUpkeep; allowed imports: std collections, serde_json, MemoryTerms, MemoryRecord, MemoryJson, MemoryRecall identifiers;
//! forbidden imports: IO, process, store, writes, providers, clock, authority;
//! callers/tests: MemoryProcess and memory_upkeep_tests; verification: source parity.
use crate::{
    memory_json::{MemoryJson, PROJECTION_BYTES},
    memory_recall::MemoryRecall,
    memory_record::MemoryRecord,
    memory_terms::MemoryTerms,
};
use serde_json::{json, Value};
use std::{
    borrow::Cow,
    collections::{HashMap, HashSet},
};

// Most normalized bodies occur once. Only distinct local scopes need a map.
enum BodyScopes<'a> {
    Single(&'a str, bool),
    Local(HashMap<&'a str, bool>),
    GlobalDuplicate,
}

impl<'a> BodyScopes<'a> {
    fn observe(&mut self, scope: &'a str) {
        match self {
            Self::GlobalDuplicate => {}
            Self::Single("all", _) => *self = Self::GlobalDuplicate,
            _ if scope == "all" => *self = Self::GlobalDuplicate,
            Self::Single(first, duplicate) if *first == scope => *duplicate = true,
            Self::Single(first, duplicate) => {
                *self = Self::Local(HashMap::from([(*first, *duplicate), (scope, false)]));
            }
            Self::Local(scopes) => {
                scopes
                    .entry(scope)
                    .and_modify(|seen| *seen = true)
                    .or_insert(false);
            }
        }
    }

    fn count(&self) -> usize {
        match self {
            Self::Single(_, duplicate) => usize::from(*duplicate),
            Self::Local(scopes) => scopes.values().filter(|&&duplicate| duplicate).count(),
            Self::GlobalDuplicate => 1,
        }
    }
}

pub(crate) struct MemoryUpkeep;
impl MemoryUpkeep {
    pub(crate) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
        let object = payload.as_object()?;
        if object.get("unicode")?.as_str()? != MemoryTerms::version() {
            return None;
        }
        let render = match object.get("render") {
            None => false,
            Some(Value::Bool(true)) => true,
            _ => return None,
        };
        let records = object.get("records")?;
        if operation == "upkeep-live" && object.len() == 3 && records.is_object() {
            return Self::live_columns(records, object.get("statuses")?);
        }
        if operation == "upkeep-replacements" && object.len() == 2 && records.is_object() {
            if records.as_object()?.len() != 1 {
                return None;
            }
            let rows = MemoryRecall::replacement_rows(records.get("id_bytes")?)?;
            let members = Self::link_results(rows.iter(), true)?;
            let count = members
                .as_array()?
                .iter()
                .filter(|v| v.as_array().is_some_and(|a| !a.is_empty()))
                .count();
            let mut result = json!({"count":count});
            result["members"] = members;
            return MemoryJson::projection_fits(&result).then_some(result);
        }
        let texts = object.get("texts");
        if texts.is_some()
            && (operation != "upkeep-startup-text" || !object.contains_key("statuses"))
        {
            return None;
        }
        match operation {
            "upkeep-live" if object.len() == 3 => {
                Self::live(records.as_array()?, object.get("statuses")?)
            }
            "upkeep-replacements" if object.len() == 2 => Self::replacements(records.as_array()?),
            "upkeep-startup-text"
                if object.len() == 4 + usize::from(render) + usize::from(texts.is_some()) =>
            {
                Self::startup(
                    records,
                    object.get("today")?,
                    true,
                    true,
                    Some(object.get("statuses")?),
                    render,
                    texts,
                )
            }
            "upkeep-startup" | "upkeep-startup-dates" | "upkeep-startup-text"
                if object.len() == 3 =>
            {
                Self::startup(
                    records,
                    object.get("today")?,
                    operation != "upkeep-startup",
                    operation == "upkeep-startup-text",
                    None,
                    false,
                    None,
                )
            }
            _ => None,
        }
    }

    fn live_columns(records: &Value, statuses: &Value) -> Option<Value> {
        let profiles = records.get("profiles")?.as_array()?;
        if records.as_object()?.len() != 3 || profiles.is_empty() || profiles.len() > 256 {
            return None;
        }
        let allowed = statuses
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<HashSet<_>>>()?;
        let mut seen = HashSet::new();
        let mut selected = Vec::with_capacity(profiles.len());
        for value in profiles {
            let status = value.as_str()?;
            if !seen.insert(status) {
                return None;
            }
            selected.push(allowed.contains(status));
        }
        let slots = MemoryJson::base64_bytes(records.get("slots")?.as_str()?)?;
        let ids = MemoryJson::base64_bytes(records.get("ids")?.as_str()?)?;
        if ids.len() % 8 != 0 {
            return None;
        }
        // Fixed-width lowercase hexadecimal IDs have the same lexical
        // order as their big-endian bytes. Original indices resolve ties.
        let mut ids = ids.chunks_exact(8);
        let mut live = Vec::with_capacity(ids.len());
        let mut used = 0;
        for (index, slot) in slots.into_iter().enumerate() {
            let slot = usize::from(slot);
            if slot > used {
                return None;
            }
            used = used.max(slot + 1);
            if *selected.get(slot)? {
                live.push((ids.next()?, index));
            }
        }
        if ids.next().is_some() || used != profiles.len() {
            return None;
        }
        live.sort_unstable();
        let indices = live.into_iter().map(|(_, index)| index).collect::<Vec<_>>();
        Some(json!({"indices":indices}))
    }

    fn live(records: &[Value], statuses: &Value) -> Option<Value> {
        if records
            .iter()
            .any(|row| !matches!(row.as_object().map(|m| m.len()), Some(1 | 2)))
        {
            return None;
        }
        let indices = Self::live_indices(records, statuses)?;
        Some(json!({"indices":indices}))
    }

    pub(crate) fn live_indices(records: &[Value], statuses: &Value) -> Option<Vec<usize>> {
        let allowed = statuses
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<HashSet<_>>>()?;
        let mut live = Vec::new();
        for (index, item) in records.iter().enumerate() {
            let row = item.as_object()?;
            let selected = allowed.contains(row.get("status")?.as_str()?);
            if !selected && row.len() == 1 {
                continue;
            }
            let id = row.get("id")?.as_str()?;
            if selected {
                live.push((id, index));
            }
        }
        // Original positions break ties without allocating a stable-sort buffer.
        live.sort_unstable();
        Some(live.into_iter().map(|(_, index)| index).collect())
    }

    fn replacements(records: &[Value]) -> Option<Value> {
        if records.iter().any(|row| {
            row.as_object().map(|obj| obj.len()) != Some(2) || row.get("replaces").is_none()
        }) {
            return None;
        }
        let mut output = json!({});
        output["findings"] = Self::linked_rows(records.iter())?;
        Some(output)
    }

    pub(crate) fn linked_rows<'a>(records: impl Iterator<Item = &'a Value>) -> Option<Value> {
        Self::link_results(records, false)
    }

    fn link_results<'a>(records: impl Iterator<Item = &'a Value>, column: bool) -> Option<Value> {
        let mut ids = Vec::with_capacity(records.size_hint().0);
        let mut links: HashMap<&str, Vec<usize>> = HashMap::new();
        for (index, row) in records.enumerate() {
            ids.push(row.get("id")?.as_str()?);
            if let Some(target) = Self::link(&row["replaces"])? {
                if !target.is_empty() {
                    links.entry(target).or_default().push(index);
                }
            }
        }
        if links.is_empty() && !column {
            return Some(Value::Array(Vec::new()));
        }
        // Consolidation passes live rows in id order, so each link list is
        // already stable. Direct callers can still supply unsorted rows.
        for members in links.values_mut() {
            if members.windows(2).any(|pair| ids[pair[0]] > ids[pair[1]]) {
                members.sort_unstable_by_key(|&member| (ids[member], member));
            }
        }
        let mut findings = Vec::new();
        // Duplicate targets repeat the same fork. Each member needs at
        // least one digit and a separator, even in the shortest projection.
        let mut remaining = PROJECTION_BYTES / 2;
        for (index, id) in ids.iter().enumerate() {
            if let Some(members) = links.get(*id) {
                remaining = remaining.checked_sub(members.len())?;
                findings.push(if column {
                    json!(members)
                } else {
                    json!({"index":index,"replacements":members})
                });
            } else if column {
                findings.push(Value::Array(Vec::new()));
            }
        }
        Some(Value::Array(findings))
    }

    fn startup_records<'a>(
        column: &'a Value,
        allowed: &HashSet<&str>,
    ) -> Option<(Vec<Value>, &'a [Value])> {
        let profiles = column.get("profiles")?.as_array()?;
        if column.as_object()?.len() != 3 || profiles.is_empty() {
            return None;
        }
        // Validate each shared profile once. Only ID, slot and link vary per row.
        for profile in profiles {
            let status = profile.get("status")?.as_str()?;
            if status.chars().count() > 41 {
                return None;
            }
            if allowed.contains(status) {
                if profile.as_object()?.len() != 5
                    || profile.get("scope")?.as_str()?.chars().count() > 41
                    || !MemoryRecord::date(profile.get("review")?.as_str()?)
                    || !profile.get("body")?.is_u64()
                    || !profile.get("source")?.is_u64()
                {
                    return None;
                }
            } else if profile.as_object()?.len() != 1 {
                return None;
            }
        }
        let mut rows = column.get("records")?.as_array()?.clone();
        MemoryRecall::restore_ranked_identifiers(column.get("id_bytes")?, &mut rows, 1)?;
        Some((rows, profiles))
    }

    fn startup(
        records: &Value,
        today: &Value,
        iso: bool,
        normalize: bool,
        statuses: Option<&Value>,
        render: bool,
        encoded: Option<&Value>,
    ) -> Option<Value> {
        let today = Self::date_key(today, iso)?;
        let statuses = match statuses {
            Some(value) => Some(
                value
                    .as_array()?
                    .iter()
                    .map(Value::as_str)
                    .collect::<Option<HashSet<_>>>()?,
            ),
            None => None,
        };
        let restored;
        let (records, profiles) = if encoded.is_some() && records.is_object() {
            let (rows, profiles) = Self::startup_records(records, statuses.as_ref()?)?;
            restored = rows;
            (restored.as_slice(), Some(profiles))
        } else {
            (records.as_array()?.as_slice(), None)
        };
        let table = match encoded {
            Some(value) => {
                let texts = MemoryJson::utf8_texts(value.as_str()?, 500)?;
                if texts.is_empty() || texts.iter().collect::<HashSet<_>>().len() != texts.len() {
                    return None;
                }
                Some(
                    texts
                        .into_iter()
                        .map(|s| MemoryTerms::normalize(&s))
                        .collect::<Vec<_>>(),
                )
            }
            None => None,
        };
        let mut used = 0;
        let mut bodies: HashMap<Cow<'_, str>, BodyScopes<'_>> = HashMap::new();
        let mut sources: HashMap<Cow<'_, str>, usize> = HashMap::new();
        let mut replaced = HashSet::new();
        let mut ids = Vec::with_capacity(records.len());
        let mut expired = 0;
        let mut used_profiles = 0;
        for item in records {
            let (row, id, link) = if let Some(profiles) = profiles {
                let [id, slot, link] = item.as_array()?.as_slice() else {
                    return None;
                };
                let slot = usize::try_from(slot.as_u64()?).ok()?;
                if slot > used_profiles {
                    return None;
                }
                used_profiles = used_profiles.max(slot + 1);
                let profile = profiles.get(slot)?;
                if profile.get("body").is_none() {
                    if id.as_str()? != "0000000000000000" || !link.is_null() {
                        return None;
                    }
                    continue;
                }
                (profile, id, link)
            } else {
                if !Self::startup_live(item, statuses.as_ref())? {
                    continue;
                }
                (item, item.get("id")?, item.get("replaces")?)
            };
            ids.push(id.as_str()?);
            let body = Self::text_key(row.get("body")?, normalize, table.as_deref(), &mut used)?;
            let scope = row.get("scope")?.as_str()?;
            if !body.is_empty() {
                bodies
                    .entry(body)
                    .and_modify(|entry| entry.observe(scope))
                    .or_insert(BodyScopes::Single(scope, false));
            }
            *sources
                .entry(Self::text_key(
                    row.get("source")?,
                    normalize,
                    table.as_deref(),
                    &mut used,
                )?)
                .or_default() += 1;
            if let Some(target) = Self::link(link)? {
                replaced.insert(target);
            }
            let review = Self::date_key(row.get("review")?, iso)?;
            expired += usize::from(review <= today);
        }
        if profiles.is_some_and(|p| used_profiles != p.len())
            || table.as_ref().is_some_and(|texts| used != texts.len())
        {
            return None;
        }
        let exact_duplicates: usize = bodies.values().map(BodyScopes::count).sum();
        let shared_source = sources.values().filter(|&&count| count > 1).count();
        let unfinished = ids.iter().filter(|id| replaced.contains(**id)).count();
        let mut result = json!({"counts": {
            "expired":expired, "exact_duplicates":exact_duplicates,
            "shared_source":shared_source, "unfinished":unfinished
        }});
        if render {
            result["text"] = Value::String(
                if (expired, exact_duplicates, shared_source, unfinished) == (0, 0, 0, 0) {
                    String::new()
                } else {
                    format!("Project memory upkeep: expired={expired} exact_duplicates={exact_duplicates} shared_source={shared_source} unfinished={unfinished}")
                },
            );
        }
        Some(result)
    }

    fn startup_live(item: &Value, statuses: Option<&HashSet<&str>>) -> Option<bool> {
        let row = item.as_object()?;
        let Some(statuses) = statuses else {
            return (row.len() == 6).then_some(true);
        };
        let live = statuses.contains(row.get("status")?.as_str()?);
        if !live && row.len() == 1 {
            return Some(false);
        }
        (row.len() == 7
            && ["id", "body", "scope", "source", "review", "replaces"]
                .iter()
                .all(|key| row.contains_key(*key)))
        .then_some(live)
    }

    fn text_key<'a>(
        value: &'a Value,
        normalize: bool,
        table: Option<&'a [String]>,
        used: &mut usize,
    ) -> Option<Cow<'a, str>> {
        if let Some(texts) = table {
            let slot = usize::try_from(value.as_u64()?).ok()?;
            if slot > *used {
                return None;
            }
            *used = (*used).max(slot + 1);
            return Some(Cow::Borrowed(texts.get(slot)?.as_str()));
        }
        let text = value.as_str()?;
        Some(if normalize {
            Cow::Owned(MemoryTerms::normalize(text))
        } else {
            Cow::Borrowed(text)
        })
    }

    fn date_key(value: &Value, iso: bool) -> Option<i64> {
        if iso {
            let text = value.as_str()?;
            return MemoryRecord::date(text).then(|| text.replace('-', "").parse().ok())?;
        }
        value.as_i64().filter(|day| (1..=3652059).contains(day))
    }

    fn link(value: &Value) -> Option<Option<&str>> {
        match value {
            Value::Null => Some(None),
            Value::String(text) => Some(Some(text)),
            _ => None,
        }
    }
}

#[cfg(test)]
#[path = "memory_upkeep_tests.rs"]
mod tests;
