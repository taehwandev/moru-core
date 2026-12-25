//! owner: DocTranscriptProcess; allowed imports: source guard, file-scan owner,
//! std/JSON; forbidden imports: writes, providers, marker/evidence authority;
//! callers/tests: private native probe; actual file/source and transported tests.
use crate::{
    agy_skill_read::AgySkillRead, doc_transcript::DocTranscript, pretool_guard::CallbackGuard,
};
use serde_json::{json, Value};
use std::{
    ffi::OsString,
    io::{Read, Write},
    path::Path,
};

#[path = "agy_doc_redelivery.rs"]
mod agy_doc_redelivery;
#[path = "agy_doc_request.rs"]
pub(crate) mod agy_doc_request;
#[path = "agy_doc_response.rs"]
mod agy_doc_response;
#[path = "doc_delivery_marker.rs"]
mod delivery_marker;
#[path = "doc_delivery_text.rs"]
mod delivery_text;

pub(crate) struct DocTranscriptProcess;
impl DocTranscriptProcess {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        if args.len() != 2
            || !matches!(
                args[1].to_str(),
                Some(
                    "compacted"
                        | "aligned"
                        | "due"
                        | "agy-covered"
                        | "agy-compaction-count"
                        | "render"
                        | "read-docs"
                        | "hash-docs"
                        | "read-delivery-manifest"
                        | "reuse-credit"
                        | "reuse-current"
                        | "reuse-run-ids"
                        | "reuse-matches"
                        | "reuse-plan"
                        | "rank-reuse-roots"
                        | "discover-reuse-roots"
                        | "nearest-registry-project"
                        | "agy-delivery-request"
                        | "agy-delivery-stdout"
                        | "agy-skill-read-note"
                        | "agy-redelivery"
                        | "agy-prepared-delivery"
                        | "agy-delivery-preparation"
                        | "delivery-plan"
                        | "write-marker"
                )
            )
            || CallbackGuard::root(launcher, "doc-transcript-probe").is_none()
        {
            return 125;
        }
        let mut bytes = Vec::new();
        if std::io::stdin()
            .take(1024 * 1024 + 1)
            .read_to_end(&mut bytes)
            .is_err()
            || bytes.len() > 1024 * 1024
        {
            return 125;
        }
        let result = serde_json::from_slice::<Value>(&bytes)
            .ok()
            .and_then(|payload| {
                let object = payload.as_object()?;
                if args[1] == "reuse-run-ids" && object.len() == 3 {
                    return DocTranscript::reuse_run_ids(&payload);
                }
                if args[1] == "reuse-matches" && object.len() == 5 {
                    return DocTranscript::reuse_matches(&payload);
                }
                if args[1] == "reuse-plan" && object.len() == 9 {
                    return DocTranscript::reuse_plan(&payload);
                }
                if args[1] == "rank-reuse-roots" && object.len() == 3 {
                    return DocTranscript::rank_reuse_roots(&payload);
                }
                if args[1] == "discover-reuse-roots" && object.len() == 4 {
                    return DocTranscript::discover_reuse_roots(&payload);
                }
                if args[1] == "reuse-credit" && object.len() == 4 {
                    return DocTranscript::reuse_credit(&payload);
                }
                if args[1] == "reuse-current" && object.len() == 2 {
                    return DocTranscript::reuse_current(&payload);
                }
                if args[1] == "agy-delivery-request" {
                    return agy_doc_request::decode(object);
                }
                if args[1] == "agy-delivery-stdout" && object.len() == 1 {
                    return agy_doc_response::encode(object.get("text")?.as_str()?)
                        .map(Value::String);
                }
                if args[1] == "agy-skill-read-note" && object.len() == 3 {
                    return AgySkillRead::note(
                        object.get("path")?.as_str()?,
                        object.get("start")?.as_i64()?,
                        object.get("end")?.as_i64()?,
                    )
                    .map(Value::String);
                }
                if args[1] == "agy-redelivery" && object.len() == 6 {
                    return agy_doc_redelivery::AgyDocDelivery::redeliver(&payload);
                }
                if args[1] == "agy-delivery-preparation" && object.len() == 3 {
                    return agy_doc_redelivery::AgyDocDelivery::preparation(&payload);
                }
                if args[1] == "agy-prepared-delivery"
                    && (object.len() == 8 || (object.len() == 9 && object.contains_key("reused")))
                {
                    return agy_doc_redelivery::AgyDocDelivery::deliver_prepared(&payload);
                }
                if args[1] == "write-marker" && object.len() == 5 {
                    return delivery_marker::DocDeliveryMarker::write_payload(&payload);
                }
                if args[1] == "render" {
                    return delivery_text::DocDeliveryText::render(&payload)
                        .map(|value| json!(value));
                }
                if matches!(args[1].to_str()?, "read-docs" | "hash-docs") && object.len() == 2 {
                    let rules = Path::new(object.get("rules")?.as_str()?);
                    let docs = object
                        .get("docs")?
                        .as_array()?
                        .iter()
                        .map(Value::as_str)
                        .collect::<Option<Vec<_>>>()?;
                    return if args[1] == "hash-docs" {
                        DocTranscript::hash_documents(rules, &docs)
                    } else {
                        DocTranscript::read_documents(rules, &docs)
                    };
                }
                let path = Path::new(object.get("path")?.as_str()?);
                match args[1].to_str()? {
                    "nearest-registry-project" if object.len() == 1 => {
                        DocTranscript::nearest_registry_project(path)
                    }
                    "read-delivery-manifest" if object.len() == 1 => {
                        DocTranscript::read_delivery_manifest(path)
                    }
                    "delivery-plan" if object.len() == 3 => DocTranscript::delivery_plan(
                        Path::new(object.get("marker")?.as_str()?),
                        path,
                        object.get("limit")?.as_i64()?,
                    ),
                    "compacted" if object.len() == 1 => {
                        DocTranscript::compacted(path).map(|v| json!(v))
                    }
                    "agy-compaction-count" if object.len() == 2 => {
                        let limit = usize::try_from(object.get("digit_limit")?.as_u64()?).ok()?;
                        DocTranscript::agy_compaction_count(path, limit).map(|v| json!(v))
                    }
                    "aligned" if object.len() == 2 => {
                        DocTranscript::aligned(path, object.get("fallback")?.as_i64()?)
                            .map(|v| json!(v))
                    }
                    "due" if object.len() == 4 => DocTranscript::due(
                        path,
                        object.get("offset")?.as_i64()?,
                        object.get("redeliveries")?.as_i64()?,
                        object.get("limit")?.as_i64()?,
                    )
                    .map(|v| json!(v)),
                    "agy-covered" if object.len() == 3 => {
                        let rules = Path::new(object.get("rules")?.as_str()?);
                        let docs = object
                            .get("docs")?
                            .as_array()?
                            .iter()
                            .map(Value::as_str)
                            .collect::<Option<Vec<_>>>()?;
                        DocTranscript::agy_covered(path, rules, &docs).map(|v| json!(v))
                    }
                    _ => None,
                }
            });
        let Some(value) = result else {
            return 125;
        };
        let Ok(mut out) = serde_json::to_vec(&json!({"schema_version":1,"result":{"value":value}}))
        else {
            return match args[1].to_str() {
                Some("write-marker" | "agy-redelivery" | "agy-prepared-delivery") => 1,
                _ => 125,
            };
        };
        if matches!(args[1].to_str(), Some("read-docs" | "hash-docs")) && out.len() >= 1024 * 1024 {
            return 125;
        }
        out.push(b'\n');
        if std::io::stdout().write_all(&out).is_ok() {
            0
        } else {
            1
        }
    }
}
