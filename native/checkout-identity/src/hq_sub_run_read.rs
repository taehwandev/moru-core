//! owner: HQ status, inbox, handoff, and sub-run discovery reads; allowed imports: bounded file reader, Python text, JSON, std, libc flags;
//! forbidden imports: state writes, process control, network and authorization policy;
//! callers/tests: completion probe and agent_sub_run; verification: HQ CLI and Rust unit fixtures.
use crate::{
    callback_state::LocalState,
    python_input_file::{FileRead, PythonInputFile},
    python_text::PythonText,
};
use serde_json::{json, Map, Value};
use std::{collections::BTreeSet, fs, io::ErrorKind, os::unix::fs::MetadataExt, path::Path};

const MAX_BYTES: u64 = 256 * 1024;
const MAX_CHAIN: usize = 20;

// Outer None declines the operation. Inner None means Python sees no record.
fn record(path: &Path) -> Option<Option<Map<String, Value>>> {
    Some(stamped_record(path, false)?.map(|(row, _)| row))
}

fn stamped_record(
    path: &Path,
    snapshot: bool,
) -> Option<Option<(Map<String, Value>, fs::Metadata)>> {
    let meta = match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_file() && meta.len() <= MAX_BYTES => meta,
        Ok(_) if snapshot => return None,
        Ok(meta) if meta.is_symlink() || meta.is_dir() || meta.len() > MAX_BYTES => {
            return Some(None)
        }
        Err(error) if error.kind() == ErrorKind::NotFound => return Some(None),
        _ => return None,
    };
    let bytes = if snapshot {
        stamped_text(path, &meta)?.0.into_bytes()
    } else {
        let FileRead::Bytes(bytes) = PythonInputFile::read(path.as_os_str(), MAX_BYTES, false)?
        else {
            return None;
        };
        bytes
    };
    match serde_json::from_slice::<Value>(&bytes).ok()? {
        Value::Object(fields) if fields.values().all(lossless) => Some(Some((fields, meta))),
        Value::Object(_) => None,
        _ => Some(None),
    }
}

fn lossless(value: &Value) -> bool {
    match value {
        // Large Python integers can decode as floats in serde_json.
        Value::Number(number) => !number.is_f64(),
        Value::Array(items) => items.iter().all(lossless),
        Value::Object(fields) => fields.values().all(lossless),
        _ => true,
    }
}

fn id(text: &str) -> Option<&str> {
    let text = text.trim_matches(PythonText::whitespace);
    let initial = |byte: u8| byte.is_ascii_alphanumeric() || byte == b'_';
    let mut bytes = text.bytes();
    (text.len() <= 128
        && initial(bytes.next()?)
        && bytes.all(|byte| initial(byte) || b".:-".contains(&byte)))
    .then_some(text)
}

fn field_id(value: Option<&Value>) -> Option<Option<&str>> {
    match value {
        None | Some(Value::Null | Value::Bool(false)) => Some(None),
        Some(Value::String(text)) => Some(id(text)),
        _ => None,
    }
}

fn fields(record: &Map<String, Value>, keys: &[&str]) -> Map<String, Value> {
    keys.iter()
        .map(|&key| {
            (
                key.to_owned(),
                record.get(key).cloned().unwrap_or(Value::Null),
            )
        })
        .collect()
}

fn run_status(hq: &Path, first: &str, snapshot: bool) -> Option<Value> {
    id(first)?;
    let mut chain = vec![first.to_owned()];
    let mut observed = Vec::new();
    loop {
        let run = chain.last()?;
        let path = hq.join("runs").join(run).join("status.json");
        let status = if snapshot {
            strict_id(run)?;
            if PythonInputFile::through_descriptor(&path) {
                return None;
            }
            LocalState::safe_path(hq.parent()?.parent()?, &path)?;
            let meta = fs::symlink_metadata(&path).ok()?;
            let (text, stamp) = stamped_text(&path, &meta)?;
            let row: Map<String, Value> = serde_json::from_str(&text).ok()?;
            if row.get("runId")?.as_str()? != run.as_str() {
                return None;
            }
            observed.push(json!([run, stamp]));
            row
        } else {
            match record(&path)? {
                Some(status) => status,
                None if chain.len() > 1 => Map::new(),
                None => return None,
            }
        };
        let next = field_id(status.get("continuedBy"))?;
        if snapshot && next.is_some_and(|next| chain.iter().any(|seen| seen.as_str() == next)) {
            return None;
        }
        if let Some(next) = next.filter(|next| {
            chain.len() < MAX_CHAIN && !chain.iter().any(|seen| seen.as_str() == *next)
        }) {
            chain.push(next.to_owned());
            continue;
        }
        let mut output = fields(
            &status,
            &[
                "runId",
                "runtime",
                "state",
                "lastStep",
                "summary",
                "sessionId",
                "origin",
                "parentSessionId",
                "permissionBypass",
            ],
        );
        for key in [
            "usage",
            "usageSummary",
            "budget",
            "contextUsage",
            "usageBudget",
            "budgetState",
        ] {
            if let Some(value) = status.get(key) {
                output.insert(key.into(), value.clone());
            }
        }
        if chain.len() > 1 {
            output.insert("firstRunId".into(), json!(first));
        }
        let pause = status.get("usagePause");
        // Snapshot reads project only the last run. Fractional heartbeat
        // timestamps are common, but never appear in this projection. Keep
        // the exact-number requirement on everything returned or interpreted.
        if snapshot
            && (!output.values().all(lossless)
                || pause.is_some_and(|value| !lossless(value))
                || status
                    .get("checkoutRetirement")
                    .is_some_and(|value| !lossless(value)))
        {
            return None;
        }
        let waiting = match status.get("state").and_then(Value::as_str) {
            Some("permission_needed") => {
                Some("the CEO's answer in the CEO Room; the run goes on by itself once answered")
            }
            Some("paused") if !is_falsy(pause) => {
                Some("automatic continuation in the same session with a fresh usage budget")
            }
            _ if pause.and_then(Value::as_str) == Some("leader") => {
                Some("the leader to decide whether to continue this session")
            }
            _ => None,
        };
        if let Some(reason) = waiting {
            output.insert("waitingFor".into(), json!(reason));
        }
        if snapshot {
            if let Some(retirement @ Value::Object(_)) = status.get("checkoutRetirement") {
                output.insert("checkoutRetirement".into(), retirement.clone());
            }
            return Some(json!({
                "statusSchema":1, "project":hq.parent()?.parent()?.to_str()?,
                "observed":observed, "summary":output
            }));
        }
        return Some(Value::Object(output));
    }
}

// Only an explicit wait is independent of the dispatcher's heartbeat and the caller's clock.
fn explicit_wait(folder: &Path, key: &str) -> Option<Value> {
    strict_id(key)?;
    if folder.join(format!(".{key}.claim")).try_exists().ok()? {
        return None;
    }
    let request = record(&folder.join(format!("{key}.json")))??;
    let waiting = record(&folder.join(format!("{key}.waiting.json")))??;
    for item in [&request, &waiting] {
        if item.get("reqId")?.as_str()? != key
            || item.get("schema").is_some_and(|v| v.as_u64() != Some(1))
        {
            return None;
        }
    }
    let reason = waiting.get("reason")?.as_str().filter(|s| !s.is_empty())?;
    let state = match reason {
        "madang_pending" | "madang_receipt_write_failed" => "stalled",
        _ => "pending",
    };
    let mut row = json!({"reqId": key, "state": state});
    for field in ["contextUsage", "usageBudget"] {
        if let Some(value) = request.get(field) {
            row[field] = Value::Object(value.as_object()?.clone());
        }
    }
    row["reason"] = Value::String(reason.chars().take(120).collect());
    if let Some(detail) = waiting.get("detail").and_then(Value::as_str) {
        row["detail"] = Value::String(detail.chars().take(500).collect());
    }
    Some(row)
}

fn receipt_stamp(meta: &fs::Metadata) -> Option<Value> {
    let ns = |seconds: i64, nanos: i64| seconds.checked_mul(1_000_000_000)?.checked_add(nanos);
    Some(json!([
        meta.dev(),
        meta.ino(),
        meta.len(),
        ns(meta.mtime(), meta.mtime_nsec())?,
        ns(meta.ctime(), meta.ctime_nsec())?
    ]))
}

// A queued request carries no verdict. Python still owns the live dispatcher
// clock and rechecks this stamp and all higher-priority files before using it.
fn queued_request(hq: &Path, key: &str) -> Option<Value> {
    strict_id(key)?;
    let project = hq.parent()?.parent()?;
    let folder = hq.join("sub-requests");
    let path = folder.join(format!("{key}.json"));
    let archive = hq.join("archive");
    if PythonInputFile::through_descriptor(&path) {
        return None;
    }
    LocalState::safe_path(project, &path)?;
    LocalState::absent_dir(&archive)?;
    for marker in [
        archive.join("index.json"),
        folder.join(format!("{key}.processed.json")),
        folder.join(format!("{key}.failed.json")),
        folder.join(format!(".{key}.claim")),
    ] {
        if !matches!(fs::symlink_metadata(marker), Err(err) if err.kind() == ErrorKind::NotFound) {
            return None;
        }
    }
    let Some((request, meta)) = stamped_record(&path, true)? else {
        // An unknown ID keeps the original pending answer. The caller still
        // checks for a request or a claim that arrived during the probe.
        return Some(json!({"reqId":key, "state":"pending"}));
    };
    let requested = request.get("requestedAt")?.as_str()?;
    if request.get("schema")?.as_u64()? != 1
        || request.get("reqId")?.as_str()? != key
        || request.get("requestingProject")?.as_str()? != project.to_str()?
        || !(1..=64).contains(&requested.len())
    {
        return None;
    }
    for (field, keys, minimum) in [
        ("contextUsage", ["originalBytes", "injectedBytes"], 0),
        ("usageBudget", ["totalTokens", "modelCalls"], 1),
    ] {
        let counts = request.get(field)?.as_object()?;
        if counts.len() != keys.len() {
            return None;
        }
        for name in keys {
            if counts.get(name)?.as_u64()? < minimum {
                return None;
            }
        }
    }
    let stamp = receipt_stamp(&meta)?;
    if receipt_stamp(&fs::symlink_metadata(path).ok()?)? != stamp {
        return None;
    }
    let queue = fields(
        &request,
        &["reqId", "requestedAt", "contextUsage", "usageBudget"],
    );
    Some(json!({"queueSchema":1,"project":project,"stamp":stamp,"queue":queue}))
}

// Dispatch writes the processed receipt before the host publishes its first
// status. Only true absence admits this interval, never a declined status read.
fn accepted_request(
    hq: &Path,
    payload: &Value,
    done: &Map<String, Value>,
    before: &fs::Metadata,
) -> Option<Value> {
    let key = strict_id(payload.get("key")?.as_str()?)?;
    let run = strict_id(done.get("runId")?.as_str()?)?;
    if payload.get("acceptedSchema")?.as_u64()? != 1
        || done.get("reqId").is_some_and(|v| v.as_str() != Some(key))
        || done.get("schema").is_some_and(|v| v.as_u64() != Some(1))
    {
        return None;
    }
    let folder = hq.join("sub-requests");
    let runs = hq.join("runs");
    let directory = runs.join(run);
    let archive = hq.join("archive");
    for parent in [hq.parent()?, hq, &folder, &runs, &directory, &archive] {
        match fs::symlink_metadata(parent) {
            Ok(meta) if meta.is_dir() => {}
            Err(err) if err.kind() == ErrorKind::NotFound => {}
            _ => return None,
        }
    }
    for path in [
        archive.join("index.json"),
        folder.join(format!("{key}.failed.json")),
        directory.join("status.json"),
    ] {
        if !matches!(fs::symlink_metadata(path), Err(err) if err.kind() == ErrorKind::NotFound) {
            return None;
        }
    }
    let after = fs::symlink_metadata(folder.join(format!("{key}.processed.json"))).ok()?;
    let stamp = receipt_stamp(before)?;
    if !after.is_file() || receipt_stamp(&after)? != stamp {
        return None;
    }
    Some(json!({
        "acceptedSchema":1,"project":payload["project"],
        "receipt":{"runId":done["runId"],"stamp":stamp},
        "accepted":{"reqId":key,"runId":run,"state":"accepted"}
    }))
}

fn status(hq: &Path, payload: &Value) -> Option<Value> {
    let kind = payload.get("kind")?.as_str()?;
    let key = payload.get("key")?.as_str()?;
    if kind == "run" {
        return run_status(hq, key, payload.get("statusSchema") == Some(&json!(1)));
    }
    if kind != "request" {
        return None;
    }
    let snapshot = match payload.get("requestSchema") {
        None => false,
        Some(version) if version.as_u64() == Some(1) => true,
        _ => return None,
    };
    id(key)?;
    let folder = hq.join("sub-requests");
    let path = folder.join(format!("{key}.processed.json"));
    if snapshot {
        strict_id(key)?;
        if PythonInputFile::through_descriptor(&path) {
            return None;
        }
        LocalState::safe_path(hq.parent()?.parent()?, &path)?;
    }
    if let Some((done, meta)) =
        stamped_record(&path, snapshot)?.filter(|(item, _)| !item.is_empty())
    {
        let run = done.get("runId")?.as_str()?;
        if !snapshot {
            return run_status(hq, run, false)
                .or_else(|| accepted_request(hq, payload, &done, &meta));
        }
        strict_id(run)?;
        if done.get("reqId").is_some_and(|v| v.as_str() != Some(key))
            || done.get("schema").is_some_and(|v| v.as_u64() != Some(1))
        {
            return None;
        }
        let Some(observation) = run_status(hq, run, true) else {
            return accepted_request(hq, payload, &done, &meta);
        };
        let stamp = receipt_stamp(&meta)?;
        if receipt_stamp(&fs::symlink_metadata(&path).ok()?)? != stamp {
            return None;
        }
        let mut response = json!({
            "requestSchema":1, "receipt":{"reqId":key, "runId":run, "stamp":stamp}
        });
        response["snapshot"] = observation;
        return Some(response);
    }
    if let Some(failed) =
        record(&folder.join(format!("{key}.failed.json")))?.filter(|item| !item.is_empty())
    {
        let error = match failed.get("error") {
            None | Some(Value::Null | Value::Bool(false)) => "",
            Some(Value::String(text)) => text,
            _ => return None,
        };
        return Some(json!({"reqId": key, "state": "refused",
            "error": error.chars().take(300).collect::<String>()}));
    }
    if let Some(schema) = payload.get("queueSchema") {
        if schema.as_u64()? != 1 {
            return None;
        }
        match fs::symlink_metadata(folder.join(format!("{key}.waiting.json"))) {
            Err(err) if err.kind() == ErrorKind::NotFound => return queued_request(hq, key),
            Ok(meta) if meta.is_file() => {}
            _ => return None,
        }
    }
    if payload.get("waitSchema").and_then(Value::as_u64) == Some(1) {
        if let Some(wait) = explicit_wait(&folder, key) {
            return Some(json!({"waitSchema": 1, "project": payload["project"], "wait": wait}));
        }
    }
    Some(json!({"reqId": key, "state": "pending"}))
}

// Keep full requests out of the probe reply for the default leader list.
fn summary(item: &Map<String, Value>) -> Map<String, Value> {
    let text = item.get("request").and_then(Value::as_str).unwrap_or("");
    let started = text.starts_with("[티켓 서브런 시작됨]");
    let body = if started {
        text.split_once("\n\n").map_or("", |(_, body)| body)
    } else {
        text
    };
    let mut preview = String::new();
    let mut space = false;
    let mut width = 0;
    for ch in body.chars() {
        if PythonText::whitespace(ch) {
            space = width != 0;
            continue;
        }
        if width + usize::from(space) >= 160 {
            preview.push('…');
            break;
        }
        if space {
            preview.push(' ');
            width += 1;
            space = false;
        }
        preview.push(ch);
        width += 1;
    }
    let mut row = fields(item, &["id", "title", "createdAt"]);
    row.insert("preview".into(), Value::String(preview));
    row.insert("chars".into(), json!(body.chars().count()));
    if started {
        row.insert("ticketStarted".into(), Value::Bool(true));
    }
    row
}

fn inbox(hq: &Path, session: Option<&str>, compact: bool, target: Option<&str>) -> Option<Value> {
    let folder = hq.join("lead-inbox");
    match fs::symlink_metadata(&folder) {
        Ok(meta) if meta.is_dir() => {}
        _ if target.is_some() => return None,
        Ok(_) => return Some(json!([])),
        Err(error) if error.kind() == ErrorKind::NotFound => return Some(json!([])),
        Err(_) => return None,
    }
    let mut names = Vec::new();
    if let Some(key) = target {
        if strict_id(key)?.ends_with(".done") {
            return None;
        }
        names.push(format!("{key}.json"));
    } else {
        for entry in fs::read_dir(&folder).ok()? {
            let name = entry.ok()?.file_name();
            let name = name.to_str()?;
            if name.ends_with(".json") && !name.ends_with(".done.json") {
                names.push(name.to_owned());
            }
        }
        names.sort_unstable();
    }
    let mut items = Vec::new();
    for name in names {
        let stem = name.strip_suffix(".json")?;
        if folder.join(format!("{stem}.done.json")).try_exists().ok()? {
            continue;
        }
        let Some(item) = record(&folder.join(&name))? else {
            continue;
        };
        if field_id(item.get("id"))? != Some(stem) {
            continue;
        }
        if target.is_some() && item.get("id")?.as_str()? != stem {
            return None;
        }
        if let Some(session) = session {
            let assignment = record(&folder.join(format!(".{stem}.hq.json")))?;
            let assigned = field_id(assignment.as_ref().and_then(|meta| meta.get("sessionId")))?;
            if assigned.is_some_and(|assigned| assigned != session) {
                continue;
            }
        }
        items.push(Value::Object(if compact {
            summary(&item)
        } else {
            fields(&item, &["id", "title", "request", "createdAt"])
        }));
    }
    if target.is_some() {
        items.pop()
    } else {
        Some(Value::Array(items))
    }
}

fn strict_id(text: &str) -> Option<&str> {
    id(text).filter(|&clean| clean == text)
}

fn is_falsy(value: Option<&Value>) -> bool {
    match value {
        None | Some(Value::Null | Value::Bool(false)) => true,
        Some(Value::String(text)) => text.is_empty(),
        Some(Value::Array(items)) => items.is_empty(),
        Some(Value::Object(fields)) => fields.is_empty(),
        Some(Value::Number(number)) => number.as_i64() == Some(0) || number.as_u64() == Some(0),
        _ => false,
    }
}

fn string_or_empty(value: Option<&Value>) -> Option<&str> {
    match value {
        value if is_falsy(value) => Some(""),
        Some(Value::String(text)) => Some(text.as_str()),
        _ => None,
    }
}

fn handoffs(hq: &Path, item_id: &str, sessions: Option<&Value>) -> Option<Value> {
    let item_id = strict_id(item_id)?;
    let folder = hq.join("lead-inbox");
    match fs::symlink_metadata(&folder) {
        Ok(meta) if meta.is_dir() => {}
        Ok(_) => return Some(json!([])),
        Err(error) if error.kind() == ErrorKind::NotFound => return Some(json!([])),
        Err(_) => return None,
    }
    let prefix = format!(".{item_id}.hand-");
    let mut names = Vec::new();
    if let Some(requested) = sessions {
        // The caller already listed the inbox. Preserve filename ordering, including dotted IDs.
        for value in requested.as_array()? {
            let session = strict_id(value.as_str()?)?;
            let name = format!("{prefix}{session}.json");
            if names.last().is_some_and(|previous| previous >= &name) {
                return None;
            }
            names.push(name);
        }
    } else {
        for entry in fs::read_dir(&folder).ok()? {
            let name = entry.ok()?.file_name();
            let name = name.to_str()?;
            if name
                .strip_prefix(&prefix)
                .is_some_and(|rest| rest.ends_with(".json"))
            {
                names.push(name.to_owned());
            }
        }
        names.sort_unstable();
    }
    let mut found = Vec::new();
    for name in names {
        let Some(hand) = record(&folder.join(&name))? else {
            continue;
        };
        let Some(session) = field_id(hand.get("sessionId"))? else {
            continue;
        };
        if sessions.is_some() && name != format!("{prefix}{session}.json") {
            return None;
        }
        let mut entry = Map::new();
        entry.insert("sessionId".into(), json!(session));
        entry.insert(
            "handedAt".into(),
            hand.get("handedAt").cloned().unwrap_or(Value::Null),
        );
        if let Some(report) = record(&folder.join(format!(".{item_id}.report-{session}.json")))?
            .filter(|fields| !fields.is_empty())
        {
            let summary = string_or_empty(report.get("summary"))?;
            if sessions.is_some()
                && (summary.trim_matches(PythonText::whitespace).is_empty()
                    || report
                        .get("sessionId")
                        .is_some_and(|id| id.as_str() != Some(session)))
            {
                return None;
            }
            entry.insert("report".into(), json!(summary));
            entry.insert(
                "reportedAt".into(),
                report.get("reportedAt").cloned().unwrap_or(Value::Null),
            );
        }
        found.push(Value::Object(entry));
    }
    if let Some(requested) = sessions {
        return (found.len() == requested.as_array()?.len()).then(|| json!({"rows": found}));
    }
    Some(Value::Array(found))
}

fn lead_session(hq: &Path, inbox_dir: &Path, item_id: &str) -> Option<Option<String>> {
    let assigned = record(&inbox_dir.join(format!(".{item_id}.hq.json")))?;
    if let Some(session) = field_id(assigned.as_ref().and_then(|meta| meta.get("sessionId")))? {
        return Some(Some(session.to_owned()));
    }
    let lead = record(&hq.join("lead.json"))?;
    Some(field_id(lead.as_ref().and_then(|meta| meta.get("sessionId")))?.map(str::to_owned))
}

fn sub_request_stems(folder: &Path) -> Option<BTreeSet<String>> {
    let mut stems = BTreeSet::new();
    for entry in fs::read_dir(folder).ok()? {
        let name = entry.ok()?.file_name();
        let name = name.to_str()?;
        if name
            .strip_prefix("subreq-")
            .is_some_and(|rest| rest.ends_with(".json"))
        {
            stems.insert(name.split('.').next()?.to_owned());
        }
    }
    Some(stems)
}

fn sub_runs_for(hq: &Path, item_id: &str) -> Option<Value> {
    let item_id = strict_id(item_id)?;
    let folder = hq.join("sub-requests");
    match fs::symlink_metadata(&folder) {
        Ok(meta) if meta.is_dir() => {}
        Ok(_) => return Some(json!([])),
        Err(error) if error.kind() == ErrorKind::NotFound => return Some(json!([])),
        Err(_) => return None,
    }
    let inbox_dir = hq.join("lead-inbox");
    let item = record(&inbox_dir.join(format!("{item_id}.json")))?.unwrap_or_default();
    let session = lead_session(hq, &inbox_dir, item_id)?;
    let since: String = string_or_empty(item.get("createdAt"))?
        .chars()
        .take(19)
        .collect();
    let mut found = Vec::new();
    for stem in sub_request_stems(&folder)? {
        if folder
            .join(format!("{stem}.failed.json"))
            .try_exists()
            .ok()?
        {
            continue;
        }
        let accepted = record(&folder.join(format!("{stem}.processed.json")))?;
        let raw_request =
            record(&folder.join(format!("{stem}.json")))?.filter(|fields| !fields.is_empty());
        let request = raw_request.as_ref().or(accepted.as_ref());
        // An accepted follow-up goes on in its earlier run, which is listed already and reaches it as `continuedBy`.
        let accepted_run = field_id(accepted.as_ref().and_then(|fields| fields.get("runId")))?;
        if accepted_run.is_some()
            && !is_falsy(request.and_then(|fields| fields.get("previousRunId")))
        {
            continue;
        }
        let named = request
            .and_then(|fields| fields.get("inboxId"))
            .and_then(Value::as_str)
            == Some(item_id);
        let by_session = if named {
            false
        } else if let Some(session) = session.as_deref() {
            request
                .and_then(|fields| fields.get("parentSessionId"))
                .and_then(Value::as_str)
                == Some(session)
                && is_falsy(request.and_then(|fields| fields.get("inboxId")))
                && string_or_empty(request.and_then(|fields| fields.get("requestedAt")))?
                    .chars()
                    .take(19)
                    .collect::<String>()
                    >= since
        } else {
            false
        };
        if named || by_session {
            let run_id = field_id(accepted.as_ref().and_then(|fields| fields.get("runId")))?;
            found.push(Value::String(run_id.unwrap_or(stem.as_str()).to_owned()));
        }
    }
    Some(Value::Array(found))
}

fn stamped_text(path: &Path, before: &fs::Metadata) -> Option<(String, Value)> {
    use std::{io::Read, os::unix::fs::OpenOptionsExt};
    if !before.is_file() || before.len() > MAX_BYTES {
        return None;
    }
    let file = fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW)
        .open(path)
        .ok()?;
    let opened = file.metadata().ok()?;
    let stamp = receipt_stamp(&opened)?;
    if !opened.is_file() || stamp != receipt_stamp(before)? {
        return None;
    }
    let mut text = String::with_capacity(opened.len() as usize);
    (&file)
        .take(opened.len() + 1)
        .read_to_string(&mut text)
        .ok()?;
    if text.len() as u64 != opened.len() || receipt_stamp(&file.metadata().ok()?)? != stamp {
        return None;
    }
    Some((text, stamp))
}

// The caller still reads possible matches and follows run continuations. Only
// exclude a file when no literal or Unicode-escaped keepReason key can exist.
// Identity is checked by the caller after this observation, before it skips IO.
fn keep_exclusions(project: &Path, folder: &Path, payload: &Value) -> Option<Value> {
    let names = payload.get("names")?.as_array()?;
    if !(64..=2048).contains(&names.len()) || PythonInputFile::through_descriptor(folder) {
        return None;
    }
    LocalState::safe_path(project, folder)?;
    let mut remaining = 8 * 1024 * 1024_u64;
    let mut excluded = Map::new();
    for name in names {
        let name = name.as_str()?;
        strict_id(name.strip_suffix(".done.json")?)?;
        let path = folder.join(name);
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        if !meta.is_file() || meta.len() > MAX_BYTES {
            continue;
        }
        remaining = remaining.checked_sub(meta.len())?;
        if let Some((text, stamp)) = stamped_text(&path, &meta) {
            if !text.contains("\"keepReason\"") && !text.contains("\\u") {
                excluded.insert(name.to_owned(), stamp);
            }
        }
    }
    Some(json!({"project":project.to_str()?, "excluded":excluded}))
}

pub(super) fn read(operation: &str, payload: &Value) -> Option<Value> {
    let project = Path::new(payload.get("project")?.as_str()?);
    if !project.is_absolute() || !project.is_dir() {
        return None;
    }
    let hq = project.join(".moru/hq");
    let value = match operation {
        "hq-sub-run-status" => status(&hq, payload)?,
        "hq-sub-run-keep-exclusions" => keep_exclusions(project, &hq.join("lead-inbox"), payload)?,
        "hq-sub-run-inbox" => inbox(
            &hq,
            payload.get("session").and_then(Value::as_str),
            payload.get("compact") == Some(&Value::Bool(true)),
            None,
        )?,
        "hq-sub-run-inbox-show" => inbox(
            &hq,
            match payload.get("session") {
                None | Some(Value::Null) => None,
                Some(value) => Some(strict_id(value.as_str()?)?),
            },
            false,
            Some(payload.get("itemId")?.as_str()?),
        )?,
        "hq-sub-run-handoffs" => handoffs(
            &hq,
            payload.get("itemId")?.as_str()?,
            payload.get("sessions"),
        )?,
        "hq-sub-run-runs-for" => sub_runs_for(&hq, payload.get("itemId")?.as_str()?)?,
        _ => return None,
    };
    Some(json!({"value": value}))
}

#[cfg(test)]
#[path = "hq_sub_run_read_tests.rs"]
mod tests;
