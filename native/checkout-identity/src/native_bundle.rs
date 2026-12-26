//! owner: offline native runtime bundle manifest validation, digest verification, and pack/install metadata plans.
//! allowed imports: crate::python_json, serde_json.
//! forbidden imports: filesystem, tar/gzip I/O, clocks, environment, shells, network, compilers.
//! callers/tests: completion_process (--completion-probe), scripts/support/native_bundle.py, native_bundle_tests.rs.
//! verification: rustfmt --check, native_bundle_tests.rs (build-deferred), and tests/test_native_bundle.py.

use crate::python_json::{Object as PyObject, PythonJson as Py, Value as PyValue};
use serde_json::{json, Map, Value};

pub(super) const BINARIES: [&str; 2] = ["moru-checkout-identity", "moru-native-launcher"];
const MANIFEST_FIELDS: [&str; 5] = [
    "schema_version",
    "platform",
    "rustc",
    "source_sha256",
    "artifacts",
];

pub(super) struct NativeBundle;

impl NativeBundle {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "native-bundle-validate-manifest" => validate_manifest_probe(payload),
            "native-bundle-pack-plan" => pack_plan(payload),
            "native-bundle-install-plan" => install_plan(payload),
            _ => None,
        }
    }
}

struct BundleContext<'a> {
    host_system: &'a str,
    host_machine: &'a str,
    expected_sources: &'a Map<String, Value>,
    observed: [(u64, &'a str); 2],
}

impl<'a> BundleContext<'a> {
    fn parse(obj: &'a Map<String, Value>) -> Option<Self> {
        Some(Self {
            host_system: obj.get("host_system")?.as_str()?,
            host_machine: obj.get("host_machine")?.as_str()?,
            expected_sources: validate_string_map(obj.get("expected_sources")?)?,
            observed: parse_observed(obj.get("observed_artifacts")?)?,
        })
    }
}

fn validate_manifest_probe(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    if obj.len() != 5 {
        return None;
    }
    let manifest = obj.get("manifest")?.as_object()?;
    let ctx = BundleContext::parse(obj)?;
    Some(match validate_manifest_core(manifest, &ctx) {
        Ok(platform) => json!({"ok": true, "platform": platform}),
        Err(error) => err(error),
    })
}

fn pack_plan(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    if obj.len() != 6 {
        return None;
    }
    let receipt = obj.get("receipt")?.as_object()?;
    let ctx = BundleContext::parse(obj)?;
    let limits = obj.get("limits")?.as_object()?;
    if limits.len() != 2 {
        return None;
    }
    let max_manifest = limits.get("max_manifest")?.as_u64()?;
    let max_bytes = limits.get("max_bytes")?.as_u64()?;
    let Some(launcher) = receipt.get("launcher").and_then(Value::as_object) else {
        return Some(err("invalid build artifact"));
    };
    let host = match normalize_host(ctx.host_system, ctx.host_machine) {
        Ok(host) => host,
        Err(error) => return Some(err(error)),
    };
    let mut artifacts = Map::new();
    for (name, entry) in [(BINARIES[0], receipt), (BINARIES[1], launcher)] {
        let item = json!({
            "bytes": entry.get("bytes").cloned().unwrap_or(Value::Null),
            "sha256": entry.get("sha256").cloned().unwrap_or(Value::Null),
        });
        artifacts.insert(name.to_owned(), item);
    }
    let mut manifest = Map::new();
    manifest.insert("schema_version".to_owned(), json!(1));
    manifest.insert("platform".to_owned(), host);
    manifest.insert(
        "rustc".to_owned(),
        receipt.get("rustc").cloned().unwrap_or(Value::Null),
    );
    manifest.insert(
        "source_sha256".to_owned(),
        receipt.get("source_sha256").cloned().unwrap_or(Value::Null),
    );
    manifest.insert("artifacts".to_owned(), Value::Object(artifacts));
    if let Err(error) = validate_manifest_core(&manifest, &ctx) {
        return Some(err(error));
    }
    let sorted = sort_py_value(&PyValue::from(Value::Object(manifest.clone())));
    let mut manifest_json = Py::render(&sorted, false, true)?;
    manifest_json.push('\n');
    let manifest_len = manifest_json.len() as u64;
    if manifest_len > max_manifest {
        return Some(err("bundle manifest exceeds size limit"));
    }
    let total = manifest_len
        .checked_add(ctx.observed[0].0)?
        .checked_add(ctx.observed[1].0)?;
    if total >= max_bytes {
        return Some(err("bundle exceeds expanded size limit"));
    }
    Some(json!({
        "ok": true,
        "manifest": Value::Object(manifest),
        "manifest_json": manifest_json,
    }))
}

fn install_plan(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    if obj.len() != 6 {
        return None;
    }
    let manifest = obj.get("manifest")?.as_object()?;
    let ctx = BundleContext::parse(obj)?;
    let binary_paths = obj.get("binary_paths")?.as_object()?;
    if binary_paths.len() != BINARIES.len() {
        return None;
    }
    let path0 = binary_paths.get(BINARIES[0])?.as_str()?;
    let path1 = binary_paths.get(BINARIES[1])?.as_str()?;
    if path0.is_empty() || path1.is_empty() {
        return None;
    }
    if let Err(error) = validate_manifest_core(manifest, &ctx) {
        return Some(err(error));
    }
    let artifacts = manifest.get("artifacts")?.as_object()?;
    let bin0 = artifacts.get(BINARIES[0])?.as_object()?;
    let bin1 = artifacts.get(BINARIES[1])?.as_object()?;
    let receipt = json!({
        "binary": path0,
        "bytes": bin0.get("bytes")?,
        "sha256": bin0.get("sha256")?,
        "launcher": {
            "binary": path1,
            "bytes": bin1.get("bytes")?,
            "sha256": bin1.get("sha256")?,
        },
        "rustc": manifest.get("rustc")?,
        "source_sha256": manifest.get("source_sha256")?,
    });
    Some(json!({"ok": true, "receipt": receipt}))
}

fn validate_manifest_core(
    manifest: &Map<String, Value>,
    ctx: &BundleContext<'_>,
) -> Result<Value, &'static str> {
    if manifest.len() != MANIFEST_FIELDS.len()
        || !MANIFEST_FIELDS.iter().all(|k| manifest.contains_key(*k))
    {
        return Err("invalid manifest fields");
    }
    if manifest.get("schema_version").and_then(Value::as_i64) != Some(1) {
        return Err("unsupported bundle schema");
    }
    let host = normalize_host(ctx.host_system, ctx.host_machine)?;
    let platform_ok = manifest
        .get("platform")
        .and_then(Value::as_object)
        .is_some_and(|p| {
            p.len() == 2 && p.get("os") == host.get("os") && p.get("arch") == host.get("arch")
        });
    if !platform_ok {
        return Err("bundle platform does not match this host");
    }
    let rustc_ok = manifest
        .get("rustc")
        .and_then(Value::as_str)
        .is_some_and(|s| matches!(s.chars().count(), 1..=512));
    if !rustc_ok {
        return Err("invalid compiler metadata");
    }
    let sources_ok = manifest
        .get("source_sha256")
        .and_then(Value::as_object)
        .is_some_and(|src| {
            src.len() == ctx.expected_sources.len()
                && ctx
                    .expected_sources
                    .iter()
                    .all(|(k, v)| src.get(k) == Some(v))
        });
    if !sources_ok {
        return Err("bundle sources do not match this checkout");
    }
    let Some(artifacts) = manifest.get("artifacts").and_then(Value::as_object) else {
        return Err("invalid bundle artifacts");
    };
    if artifacts.len() != BINARIES.len() || !BINARIES.iter().all(|k| artifacts.contains_key(*k)) {
        return Err("invalid bundle artifacts");
    }
    for (idx, name) in BINARIES.iter().enumerate() {
        let Some(entry) = artifacts.get(*name).and_then(Value::as_object) else {
            return Err("invalid artifact metadata");
        };
        if entry.len() != 2 || !entry.contains_key("bytes") || !entry.contains_key("sha256") {
            return Err("invalid artifact metadata");
        }
        let bytes_ok = entry
            .get("bytes")
            .and_then(Value::as_u64)
            .is_some_and(|b| b > 0 && b == ctx.observed[idx].0);
        let sha_ok = entry.get("sha256").and_then(Value::as_str) == Some(ctx.observed[idx].1);
        if !bytes_ok || !sha_ok {
            return Err("bundle artifact hash or size mismatch");
        }
    }
    Ok(host)
}

fn err(message: &str) -> Value {
    json!({"ok": false, "error": message})
}

fn normalize_host(system: &str, machine: &str) -> Result<Value, &'static str> {
    let os = match system {
        "Darwin" => "macos",
        "Linux" => "linux",
        _ => return Err("native bundles support macOS/Linux arm64 and x86_64 only"),
    };
    let arch = match machine.to_ascii_lowercase().as_str() {
        "arm64" | "aarch64" => "arm64",
        "x86_64" | "amd64" => "x86_64",
        _ => return Err("native bundles support macOS/Linux arm64 and x86_64 only"),
    };
    Ok(json!({"os": os, "arch": arch}))
}

fn validate_string_map(value: &Value) -> Option<&Map<String, Value>> {
    let map = value.as_object()?;
    map.values().all(Value::is_string).then_some(map)
}

fn parse_observed(value: &Value) -> Option<[(u64, &str); 2]> {
    let obj = value.as_object()?;
    if obj.len() != BINARIES.len() {
        return None;
    }
    let mut out = [(0u64, ""); 2];
    for (idx, name) in BINARIES.iter().enumerate() {
        let entry = obj.get(*name)?.as_object()?;
        if entry.len() != 2 {
            return None;
        }
        let bytes = entry.get("bytes")?.as_u64()?;
        let sha = entry.get("sha256")?.as_str()?;
        if sha.len() != 64 || !sha.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')) {
            return None;
        }
        out[idx] = (bytes, sha);
    }
    Some(out)
}

fn sort_py_value(value: &PyValue) -> PyValue {
    match value {
        PyValue::Array(items) => PyValue::Array(items.iter().map(sort_py_value).collect()),
        PyValue::Object(object) => {
            let mut entries: Vec<(&String, &PyValue)> = object.iter().collect();
            entries.sort_by(|a, b| a.0.cmp(b.0));
            let mut sorted = PyObject::new();
            for (key, item) in entries {
                sorted.insert(key.clone(), sort_py_value(item));
            }
            PyValue::Object(sorted)
        }
        other => other.clone(),
    }
}

#[cfg(test)]
#[path = "native_bundle_tests.rs"]
mod tests;
