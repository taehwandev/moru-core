//! owner: release selection and guarded removal of released or expired claims.
//! allowed imports: descriptor-relative reads, removals and Python JSON parsing.
//! forbidden imports: claim acquisition, lifecycle policy and network.
//! callers/tests: path_claims.release and test_path_claims.
//! verification: holder recheck, missing entries and no replay after mutation.
use super::{path_claim_filename::PathClaimFilename, path_claim_scan::PathClaimScan};
use crate::{atomic_sibling::AtomicSibling, python_json::PythonJson};
use serde_json::{json, Value};
use std::{
    ffi::{CStr, CString},
    fs::{File, Metadata},
    io::{self, Read},
    os::{fd::AsRawFd, unix::fs::MetadataExt},
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

pub(crate) struct PathClaimRelease;

impl PathClaimRelease {
    pub(super) fn release_selected(input: &Value) -> Option<io::Result<Value>> {
        let result = PathClaimScan::probe(input)?;
        let plan = Self::fresh_plan(input, &result)?;
        let receipt = json!({"refused": plan.get("refused")?});
        Some(Self::apply_plan(input, plan)?.map(|()| receipt))
    }

    pub(crate) fn portable_release(input: &Value) -> Option<io::Result<Vec<String>>> {
        let result = PathClaimScan::portable_release(input)?;
        // An absent claims directory has no projection.
        if result.get("release").is_none() {
            return Some(Ok(Vec::new()));
        }
        let plan = Self::fresh_plan(input, &result)?;
        // Render before mutation so unsupported legacy display fields can use Python.
        let lines = plan
            .get("refused")?
            .as_array()?
            .iter()
            .map(|row| {
                let claim: Value = serde_json::from_str(row.as_str()?).ok()?;
                let field = |key| match claim.get(key) {
                    None | Some(Value::Null) => Some("None"),
                    Some(value) => value.as_str(),
                };
                Some(format!(
                    "held by {} since {}: {}",
                    field("holder")?,
                    field("since")?,
                    field("path")?,
                ))
            })
            .collect::<Option<Vec<_>>>()?;
        Some(Self::apply_plan(input, plan)?.map(|()| lines))
    }

    fn fresh_plan<'a>(input: &Value, result: &'a Value) -> Option<&'a Value> {
        let release = result.get("release")?;
        let wall_clock = SystemTime::now().duration_since(UNIX_EPOCH).ok()?;
        let now = wall_clock.as_secs_f64() + input.get("clock_offset")?.as_f64()?;
        let plan = release.get("plan")?;
        if release["earliest"]
            .as_f64()
            .is_some_and(|expiry| expiry <= now)
        {
            return None;
        }
        Some(plan)
    }

    fn apply_plan(input: &Value, plan: &Value) -> Option<io::Result<()>> {
        let owned = plan.get("owned")?.as_array()?;
        if owned.is_empty() {
            return Some(Ok(()));
        }
        let request = json!({
            "project": input.get("project")?,
            "holder": input.get("release")?.get("holder")?,
            "digit_limit": input.get("digit_limit")?,
            "paths": owned,
        });
        Self::release(&request)
    }

    pub(super) fn expire(input: &Value) -> Option<io::Result<Option<String>>> {
        let project = Path::new(input.get("project")?.as_str()?);
        let name = input.get("name")?.as_str()?;
        let name = Self::expiry_name(name)?;
        let limit = input.get("digit_limit")?.as_u64()?.try_into().ok()?;
        let now = input.get("now")?.as_f64()?;
        let directory = AtomicSibling::open_directory(&project.join(".moru/claims"))?;
        let modern_iso = input.get("modern_iso").and_then(Value::as_bool) == Some(true);
        Self::expire_entry(&directory, &name, limit, now, modern_iso)
    }

    pub(super) fn expire_batch(input: &Value) -> Option<io::Result<Value>> {
        let project = Path::new(input.get("project")?.as_str()?);
        let names = input.get("names")?.as_array()?;
        if !(2..=128).contains(&names.len()) {
            return None;
        }
        let names = names
            .iter()
            .map(|name| Self::expiry_name(name.as_str()?))
            .collect::<Option<Vec<_>>>()?;
        let limit = input.get("digit_limit")?.as_u64()?.try_into().ok()?;
        let offset = input.get("clock_offset")?.as_f64()?;
        let modern_iso = input.get("modern_iso").and_then(Value::as_bool) == Some(true);
        let directory = AtomicSibling::open_directory(&project.join(".moru/claims"))?;
        let mut lines = Vec::new();
        let mut bytes = 0;
        for name in names {
            let Some(now) = SystemTime::now().duration_since(UNIX_EPOCH).ok() else {
                break;
            };
            match Self::expire_entry(
                &directory,
                &name,
                limit,
                now.as_secs_f64() + offset,
                modern_iso,
            ) {
                Some(Ok(line)) => {
                    bytes += line.as_ref().map_or(0, String::len);
                    // The oversized item is active, so it was read but never mutated.
                    if bytes > 128 * 1024 {
                        break;
                    }
                    lines.push(line);
                }
                Some(Err(error)) => return Some(Err(error)),
                None => break,
            }
        }
        Some(Ok(json!({"lines": lines})))
    }

    fn expiry_name(name: &str) -> Option<CString> {
        if !name.ends_with(".json") || Path::new(name).file_name()?.to_str()? != name {
            return None;
        }
        CString::new(name).ok()
    }

    fn expire_entry(
        directory: &File,
        name: &CStr,
        limit: usize,
        now: f64,
        modern_iso: bool,
    ) -> Option<io::Result<Option<String>>> {
        let Some(file) = Self::open(directory, name).ok()? else {
            return Some(Ok(None));
        };
        let (before, raw) = Self::read(&file)?;
        if PathClaimScan::parse(&raw, limit, modern_iso)?.is_some_and(|(expiry, _)| expiry > now) {
            return Some(Ok(Some(raw)));
        }
        match Self::unlink(directory, name, &before) {
            Ok(true) => Some(Ok(None)),
            // Nothing was removed because the name now resolves to another file.
            Ok(false) => None,
            Err(error) => Some(Err(error)),
        }
    }

    pub(super) fn release(input: &Value) -> Option<io::Result<()>> {
        let project = Path::new(input.get("project")?.as_str()?);
        let holder = input.get("holder")?.as_str()?;
        let limit = input.get("digit_limit")?.as_u64()?.try_into().ok()?;
        let legacy = input.get("names");
        let values = legacy.or_else(|| input.get("paths"))?.as_array()?;
        if values.len() > 1024 {
            return None;
        }
        let names = values
            .iter()
            .map(|value| {
                let value = value.as_str()?;
                if legacy.is_some() {
                    PathClaimFilename::legacy(value)
                } else {
                    PathClaimFilename::derive(value)
                }
            })
            .collect::<Option<Vec<_>>>()?;
        let directory = AtomicSibling::open_directory(&project.join(".moru/claims"))?;
        let mut pending = Vec::new();
        for name in names {
            let Some(file) = Self::open(&directory, &name).ok()? else {
                continue;
            };
            let (before, raw) = Self::read(&file)?;
            let claim = PythonJson::parse_with_diagnostic(&raw, Some(limit), None).ok()??;
            if claim.get("holder").and_then(|value| value.as_str()) == Some(holder) {
                pending.push((name, before));
            }
        }
        // Never report a replayable decline after starting the removal pass.
        Some(
            pending
                .iter()
                .try_for_each(|(name, before)| Self::unlink(&directory, name, before).map(|_| ())),
        )
    }

    fn read(file: &File) -> Option<(Metadata, String)> {
        let before = file.metadata().ok()?;
        if !before.is_file() {
            return None;
        }
        let mut raw = String::new();
        file.take(64 * 1024 + 1).read_to_string(&mut raw).ok()?;
        (raw.len() <= 64 * 1024).then_some((before, raw))
    }

    fn open(directory: &File, name: &CStr) -> io::Result<Option<File>> {
        match AtomicSibling::open_relative_result(directory, name, libc::O_RDONLY) {
            Ok(file) => Ok(Some(file)),
            Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
            Err(error) => Err(error),
        }
    }

    fn unlink(directory: &File, name: &CStr, before: &Metadata) -> io::Result<bool> {
        let Some(file) = Self::open(directory, name)? else {
            return Ok(true);
        };
        let current = file.metadata()?;
        if before.dev() != current.dev()
            || before.ino() != current.ino()
            || before.len() != current.len()
            || before.mtime() != current.mtime()
            || before.mtime_nsec() != current.mtime_nsec()
        {
            return Ok(false);
        }
        if unsafe { libc::unlinkat(directory.as_raw_fd(), name.as_ptr(), 0) } == 0 {
            return Ok(true);
        }
        let error = io::Error::last_os_error();
        if error.kind() == io::ErrorKind::NotFound {
            return Ok(true);
        }
        Err(error)
    }
}
