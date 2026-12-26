//! owner: offline bundle member admission; allowed imports: native_bundle, serde_json;
//! forbidden imports: filesystem, environment, processes, tar and gzip I/O;
//! callers/tests: support/native_bundle.py, test_native_runtime_bundle_policy.py;
//! verification: rustfmt and mocked bundle policy tests.
use super::native_bundle::BINARIES;
use serde_json::{json, Value};

const LIMIT: i64 = 32 * 1024 * 1024;
const MANIFEST: &str = "manifest.json";

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 5 {
        return None;
    }
    let name = fields.get("name")?.as_str()?;
    let duplicate = fields.get("duplicate")?.as_bool()?;
    let kind = fields.get("type")?.as_str()?;
    let size = fields.get("size")?.as_i64()?;
    let total = fields.get("total")?.as_i64()?;
    if !(0..LIMIT).contains(&total) {
        return None;
    }
    let error = if (name != MANIFEST && !BINARIES.contains(&name))
        || duplicate
        || !matches!(kind, "30" | "00")
        || !(0..LIMIT).contains(&size)
    {
        Some("unexpected or unsafe bundle member")
    } else if name == MANIFEST && size > 256 * 1024 {
        Some("bundle manifest exceeds size limit")
    } else if total + size >= LIMIT {
        Some("bundle exceeds expanded size limit")
    } else {
        None
    };
    Some(json!({"error": error, "total": error.is_none().then(|| total + size)}))
}
