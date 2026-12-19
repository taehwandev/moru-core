//! Owner: observe local PNG headers and check frame scale in smoke-report order.
//! Allowed imports: bounded JSON and descriptor-relative, read-only filesystem access.
//! Forbidden imports: writes, arbitrary absolute frame paths, providers and image decoders.
//! Callers/tests: Figma smoke frame probe and offline bundle fixtures.
use crate::{atomic_sibling::AtomicSibling, python_input_file::PythonInputFile};
use serde_json::{json, Value};
use std::{
    borrow::Cow,
    ffi::CString,
    fs::File,
    io::Read,
    mem::MaybeUninit,
    os::{fd::AsRawFd, unix::fs::MetadataExt},
    path::Path,
};

const EXACT_LIMIT: f64 = (1_u64 << 52) as f64;

#[path = "figma_frame_directory.rs"]
mod directory;

fn size(root: &File, raw: &str) -> Option<Option<(u32, u32)>> {
    if raw.starts_with('/') || !raw.ends_with(".png") {
        return None;
    }
    let parts: Vec<_> = raw
        .split('/')
        .filter(|part| !matches!(*part, "" | "."))
        .take(33)
        .collect();
    if parts.len() > 32 || parts.contains(&"..") {
        return None;
    }
    let (leaf, parents) = parts.split_last()?;
    let mut directory = root.try_clone().ok()?;
    for part in parents {
        let name = CString::new(*part).ok()?;
        directory =
            AtomicSibling::open_relative(&directory, &name, libc::O_RDONLY | libc::O_DIRECTORY)?;
    }
    let name = CString::new(*leaf).ok()?;
    let mut before = MaybeUninit::<libc::stat>::uninit();
    if unsafe {
        libc::fstatat(
            directory.as_raw_fd(),
            name.as_ptr(),
            before.as_mut_ptr(),
            libc::AT_SYMLINK_NOFOLLOW,
        )
    } != 0
    {
        return None;
    }
    let before = unsafe { before.assume_init() };
    if before.st_mode & libc::S_IFMT != libc::S_IFREG || before.st_nlink != 1 {
        return None;
    }
    let file = AtomicSibling::open_relative(&directory, &name, libc::O_RDONLY | libc::O_NOCTTY)?;
    let opened = file.metadata().ok()?;
    if !opened.is_file()
        || opened.nlink() != 1
        || opened.ino() != before.st_ino as u64
        || opened.dev() != before.st_dev as u64
    {
        return None;
    }
    let mut head = Vec::with_capacity(24);
    file.take(24).read_to_end(&mut head).ok()?;
    if head.len() < 24 || !head.starts_with(b"\x89PNG\r\n\x1a\n") {
        return Some(None);
    }
    Some(Some((
        u32::from_be_bytes(head[16..20].try_into().ok()?),
        u32::from_be_bytes(head[20..24].try_into().ok()?),
    )))
}

fn expected(value: &Value, scale: f64) -> Option<i64> {
    let n = match value {
        Value::Bool(value) => f64::from(u8::from(*value)),
        _ => value.as_f64()?,
    };
    let product = n * scale;
    (n.abs() <= EXACT_LIMIT && product.abs() <= EXACT_LIMIT)
        .then(|| product.round_ties_even() as i64)
}

fn check_scale(
    screen: &Value,
    bundle: &File,
    scale: f64,
    failures: &mut Vec<String>,
) -> Option<()> {
    let fields = screen.as_object()?;
    // Non-string JSON values never end with `.png` when formatted by Python.
    let Some(path) = fields.get("imagePath").and_then(Value::as_str) else {
        return Some(());
    };
    if !path.ends_with(".png") {
        return Some(());
    }
    let id = match fields.get("id") {
        None | Some(Value::Null) => Cow::Borrowed("None"),
        Some(Value::String(id)) => Cow::Borrowed(id.as_str()),
        Some(Value::Bool(true)) => Cow::Borrowed("True"),
        Some(Value::Bool(false)) => Cow::Borrowed("False"),
        Some(Value::Number(id)) if id.is_i64() || id.is_u64() => Cow::Owned(id.to_string()),
        _ => return None,
    };
    let w = &screen["width"];
    let h = &screen["height"];
    let numeric = |value: &Value| matches!(value, Value::Number(_) | Value::Bool(_));
    if !numeric(w) || !numeric(h) {
        failures.push(format!(
            "screen dimensions unavailable for scale check: {id}"
        ));
        return Some(());
    }
    let want = (expected(w, scale)?, expected(h, scale)?);
    let actual = size(bundle, path)?;
    if !actual.is_some_and(|(w, h)| {
        (i64::from(w) - want.0).abs() <= 1 && (i64::from(h) - want.1).abs() <= 1
    }) {
        let actual = actual.map_or_else(|| "None".into(), |(w, h)| format!("({w}, {h})"));
        failures.push(format!(
            "frame scale mismatch for {id}: actual={actual} expected=({}, {})",
            want.0, want.1
        ));
    }
    Some(())
}

pub(super) fn analyze(data: &Value, include_sample: bool) -> Option<Value> {
    let root = Path::new(data.get("bundle_root")?.as_str()?);
    if !root.is_absolute()
        || root.parent().is_none()
        || PythonInputFile::through_descriptor(root)
        || root.canonicalize().ok()?.as_os_str() != root.as_os_str()
    {
        return None;
    }
    let bundle = AtomicSibling::open_directory(root)?;
    let discover = match data.get("discover") {
        None => false,
        Some(Value::Bool(true)) if data.get("frames").is_none() => true,
        _ => return None,
    };
    let frames: Vec<String> = if discover {
        let mut paths: Vec<_> = directory::names(&bundle, c"frames")?
            .into_iter()
            .filter(|name| name.ends_with(".png"))
            .map(|name| format!("frames/{name}"))
            .collect();
        paths.sort_unstable();
        paths
    } else {
        data.get("frames")?
            .as_array()?
            .iter()
            .map(|v| v.as_str().map(str::to_owned))
            .collect::<Option<_>>()?
    };
    let screens = match data.get("screens")? {
        Value::Null | Value::Bool(false) => &[][..],
        Value::String(screens) if screens.is_empty() => &[],
        Value::Object(screens) if screens.is_empty() => &[],
        Value::Number(screens) if screens.as_f64() == Some(0.0) => &[],
        Value::Array(screens) => screens.as_slice(),
        _ => return None,
    };
    let scale = data.get("scale")?.as_f64()?;
    if frames.len() + screens.len() > 4096 || !scale.is_finite() || scale.abs() > EXACT_LIMIT {
        return None;
    }
    let mut failures = Vec::new();
    if frames.is_empty() {
        failures.push("no frame PNG downloaded".into());
    }
    for path in &frames {
        let name = path.strip_prefix("frames/")?.rsplit('/').next()?;
        match size(&bundle, path)? {
            None => failures.push(format!("invalid PNG: {name}")),
            Some((w, h)) if w == 0 || h == 0 => {
                failures.push(format!("empty PNG dimensions: {name} ({w}, {h})"))
            }
            _ => {}
        }
    }
    for screen in screens {
        check_scale(screen, &bundle, scale, &mut failures)?;
    }
    if discover {
        let assets = directory::names(&bundle, c"assets")?;
        // pathlib glob counts any matching immediate entry, including hidden
        // names and directories. Asset enumeration never opens the entries.
        let svg_count = assets.iter().filter(|name| name.ends_with(".svg")).count();
        let png_count = assets.iter().filter(|name| name.ends_with(".png")).count();
        let mut discovered =
            json!({"failures":failures,"svg_count":svg_count,"png_count":png_count});
        let partial = !include_sample && data.get("quick").is_some();
        if partial && !data["quick"].as_bool()? && svg_count == 0 {
            discovered["failures"]
                .as_array_mut()?
                .push(json!("no vector SVG assets exported (asset split broken?)"));
        }
        if include_sample || partial {
            let sample = match frames.first() {
                Some(first) => size(&bundle, first)?,
                None => None,
            };
            discovered["sample"] =
                json!(sample.map_or_else(|| "None".into(), |(w, h)| format!("({w}, {h})")));
        }
        discovered["frames"] = json!(frames);
        return Some(discovered);
    }
    Some(json!({"failures":failures}))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::smoke_workspace::SmokeWorkspace;

    #[test]
    fn figma_frames_checks_nested_and_normalized_relative_paths() {
        let scratch = SmokeWorkspace::figma(&std::env::temp_dir().canonicalize().unwrap()).unwrap();
        let root = scratch.path();
        let nested = root.join("frames/nested");
        std::fs::create_dir_all(&nested).unwrap();
        let mut png = b"\x89PNG\r\n\x1a\n\0\0\0\0\0\0\0\0".to_vec();
        png.extend(4_u32.to_be_bytes());
        png.extend(3_u32.to_be_bytes());
        std::fs::write(nested.join("screen.png"), png).unwrap();
        std::fs::write(nested.join("bad.png"), b"invalid").unwrap();
        let mut request = json!({
            "bundle_root": root,
            "frames": ["frames/nested/screen.png", "frames/nested/bad.png"],
            "screens": [{"id": "nested", "imagePath": "./frames//nested/./screen.png",
                         "width": 1, "height": 1}],
            "scale": 1.0,
        });
        let mismatch = "frame scale mismatch for nested: actual=(4, 3) expected=(1, 1)";
        assert_eq!(
            analyze(&request, false),
            Some(json!({"failures": ["invalid PNG: bad.png", mismatch]}))
        );

        std::os::unix::fs::symlink(&nested, root.join("frames/link")).unwrap();
        for bad in [
            "/frames/nested/screen.png",
            "frames/nested/../nested/screen.png",
            "frames/link/screen.png",
        ] {
            request["screens"][0]["imagePath"] = json!(bad);
            assert_eq!(analyze(&request, false), None, "{bad}");
        }
    }

    #[test]
    fn figma_frames_discovery_treats_regular_file_containers_as_empty() {
        let scratch = SmokeWorkspace::figma(&std::env::temp_dir().canonicalize().unwrap()).unwrap();
        let root = scratch.path();
        for name in ["frames", "assets"] {
            std::fs::write(root.join(name), b"not a directory").unwrap();
        }
        let request = json!({"bundle_root": root, "discover": true, "screens": [], "scale": 1.0});
        assert_eq!(
            analyze(&request, false),
            Some(
                json!({"frames": [], "failures": ["no frame PNG downloaded"],
                        "svg_count": 0, "png_count": 0})
            )
        );
    }

    #[test]
    fn figma_frames_preserves_legacy_json_validation() {
        let scratch = SmokeWorkspace::figma(&std::env::temp_dir().canonicalize().unwrap()).unwrap();
        let mut request = json!({"bundle_root": scratch.path(), "frames": [], "scale": 1.0});
        let no_frames = "no frame PNG downloaded";
        let expected = Some(json!({"failures": [no_frames]}));
        for screens in [json!(false), json!(""), json!({}), json!(-0.0)] {
            request["screens"] = screens;
            assert_eq!(analyze(&request, false), expected);
        }

        request["screens"] = json!([
            {"imagePath": 42}, {"imagePath": true}, {"imagePath": ["frame.png"]},
            {"imagePath": {"path": "frame.png"}}
        ]);
        assert_eq!(analyze(&request, false), expected);

        request["screens"] = json!([
            {"id": 42, "imagePath": "frames/number.png"},
            {"id": false, "imagePath": "frames/bool.png"}
        ]);
        let numeric_id = "screen dimensions unavailable for scale check: 42";
        let boolean_id = "screen dimensions unavailable for scale check: False";
        assert_eq!(
            analyze(&request, false),
            Some(json!({"failures": [no_frames, numeric_id, boolean_id]}))
        );

        request["screens"] = json!(true);
        assert_eq!(analyze(&request, false), None);
    }

    #[test]
    fn figma_frames_handles_null_screens_and_boolean_dimensions() {
        let scratch = SmokeWorkspace::figma(&std::env::temp_dir().canonicalize().unwrap()).unwrap();
        let root = scratch.path();
        std::fs::create_dir(root.join("frames")).unwrap();
        let mut png = b"\x89PNG\r\n\x1a\n\0\0\0\0\0\0\0\0".to_vec();
        png.extend(3_u32.to_be_bytes());
        png.extend(2_u32.to_be_bytes());
        std::fs::write(root.join("frames/screen.png"), png).unwrap();
        let mut request = json!({
            "bundle_root": root,
            "frames": ["frames/screen.png"],
            "screens": null,
            "scale": 2.0,
        });
        assert_eq!(analyze(&request, false), Some(json!({"failures": []})));

        request["screens"] = json!([
            {"id": "screen", "imagePath": "frames/screen.png", "width": true, "height": false}
        ]);
        let mismatch = "frame scale mismatch for screen: actual=(3, 2) expected=(2, 0)";
        assert_eq!(
            analyze(&request, false),
            Some(json!({"failures": [mismatch]}))
        );
    }
}
