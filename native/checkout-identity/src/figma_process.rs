//! owner: offline Figma validation CLI ingress; allowed imports: source guard,
//! pure JSON/validation/report owners and std file I/O; forbidden: network,
//! token access, Figma extraction, writes to input; callers/tests: launcher_main,
//! test_native_figma_validate; verification: reference parity and no-Python tests.
use crate::{
    figma_coverage::FigmaCoverage,
    figma_validation::FigmaValidation,
    figma_validation_report::FigmaReport,
    pretool_guard::CallbackGuard,
    python_input_file::{FileRead, PythonInputFile},
    python_json::{Number, PythonJson, Value},
    python_text::PythonUtf8,
    text::Text,
};
use std::{
    ffi::OsString,
    io::{Read, Write},
    os::{fd::AsRawFd, unix::fs::MetadataExt},
    path::Path,
};

#[path = "figma_frames.rs"]
mod frames;
#[path = "figma_bundle_manifest.rs"]
mod bundle_manifest;
#[path = "figma_target.rs"]
mod target;
#[path = "figma_flow_tree.rs"]
mod flow_tree;
#[path = "figma_prototype_interactions.rs"]
mod prototype_interactions;
#[path = "figma_component_catalog.rs"]
mod component_catalog;
#[path = "figma_component_blueprints.rs"]
mod component_blueprints;
#[path = "figma_referenced_styles.rs"]
mod referenced_styles;
#[path = "figma_variables.rs"]
mod variables;
#[path = "figma_asset_candidates.rs"]
mod asset_candidates;
#[path = "figma_asset_inventory.rs"]
mod asset_inventory;
#[path = "figma_number.rs"]
mod number;
#[path = "figma_layout_metrics.rs"]
mod layout_metrics;
#[path = "figma_screen_dimensions.rs"]
mod screen_dimensions;
#[path = "figma_layout_nodes.rs"]
mod layout_nodes;
#[path = "figma_text_style.rs"]
mod text_style;
#[path = "figma_text_styles.rs"]
mod text_styles;
#[path = "figma_text_runs.rs"]
mod text_runs;
#[path = "figma_paint.rs"]
mod paint;
#[path = "figma_color_candidates.rs"]
mod color_candidates;
#[path = "figma_gradient_candidates.rs"]
mod gradient_candidates;
#[path = "figma_effect_candidates.rs"]
mod effect_candidates;
#[path = "figma_effect_projection.rs"]
mod effect_projection;
#[path = "figma_visibility_inventory.rs"]
mod visibility_inventory;
#[path = "figma_extraction_rows.rs"]
mod extraction_rows;
#[path = "figma_plan.rs"]
mod plan;
mod direct_profile {
    include!(concat!(env!("OUT_DIR"), "/figma_direct_profile.rs"));
}
#[path = "figma_validation_rows.rs"]
mod validation_rows;

struct Outcome {
    code: i32,
    stdout: String,
    stderr: String,
}

pub(crate) struct FigmaProcess;
impl FigmaProcess {
    pub(crate) fn extraction(
        operation: &str, request: &serde_json::Value, root: &Path,
    ) -> Option<serde_json::Value> {
        let text = Self::bound_input(request, root, "text")?;
        let result = extraction_rows::compute(text, operation)?;
        Self::receipt(serde_json::json!({"result_json": result}))
    }

    pub(crate) fn bundle_prepare(
        request: &serde_json::Value,
        root: &Path,
    ) -> Option<serde_json::Value> {
        let text = Self::bound_input(request, root, "text")?;
        Self::receipt(bundle_manifest::prepare(text, true)?)
    }

    pub(crate) fn bundle_manifest(request: &serde_json::Value, root: &Path) -> Option<serde_json::Value> {
        let text = Self::bound_input(request, root, "text")?;
        Self::receipt(bundle_manifest::prepare(text, false)?)
    }

    pub(crate) fn plan(request: &serde_json::Value, root: &Path) -> Option<serde_json::Value> {
        Self::extractor_plan(Self::bound_input(request, root, "text")?)
    }

    pub(crate) fn extractor_plan(text: &str) -> Option<serde_json::Value> {
        Self::receipt(plan::render(text)?)
    }

    pub(crate) fn target(request: &serde_json::Value, root: &Path) -> Option<serde_json::Value> {
        Self::receipt(target::Target::resolve(Self::bound_input(request, root, "text")?)?)
    }

    pub(crate) fn prototype_interactions(
        request: &serde_json::Value,
        root: &Path,
    ) -> Option<serde_json::Value> {
        Self::receipt(prototype_interactions::summarize(Self::bound_input(request, root, "text")?)?)
    }

    pub(crate) fn component_catalog(request: &serde_json::Value, root: &Path) -> Option<serde_json::Value> {
        Self::receipt(component_catalog::summarize(Self::bound_input(request, root, "text")?)?)
    }

    pub(crate) fn component_blueprints(
        request: &serde_json::Value,
        root: &Path,
    ) -> Option<serde_json::Value> {
        Self::receipt(component_blueprints::summarize(Self::bound_input(request, root, "text")?)?)
    }

    pub(crate) fn referenced_styles(
        request: &serde_json::Value,
        root: &Path,
    ) -> Option<serde_json::Value> {
        Self::receipt(referenced_styles::build(Self::bound_input(request, root, "text")?)?)
    }

    pub(crate) fn variables(request: &serde_json::Value, root: &Path) -> Option<serde_json::Value> {
        Self::receipt(variables::parse(Self::bound_input(request, root, "text")?)?)
    }

    pub(crate) fn asset_candidates(request: &serde_json::Value, root: &Path) -> Option<serde_json::Value> {
        Self::receipt(asset_candidates::summarize(Self::bound_input(request, root, "text")?)?)
    }

    pub(crate) fn asset_inventory(request: &serde_json::Value, root: &Path) -> Option<serde_json::Value> {
        Self::receipt(asset_inventory::build(Self::bound_input(request, root, "text")?)?)
    }

    pub(crate) fn layout_metrics(request: &serde_json::Value, root: &Path) -> Option<serde_json::Value> {
        Self::receipt(layout_metrics::summarize(Self::bound_input(request, root, "text")?)?)
    }

    pub(crate) fn screen_dimensions(request: &serde_json::Value, root: &Path) -> Option<serde_json::Value> {
        Self::receipt(screen_dimensions::calculate(Self::bound_input(request, root, "text")?)?)
    }

    pub(crate) fn layout_nodes(request: &serde_json::Value, root: &Path) -> Option<serde_json::Value> {
        Self::receipt(layout_nodes::summarize(Self::bound_input(request, root, "text")?)?)
    }

    pub(crate) fn text_styles(request: &serde_json::Value, root: &Path) -> Option<serde_json::Value> {
        Self::receipt(text_styles::summarize(Self::bound_input(request, root, "text")?)?)
    }

    pub(crate) fn text_runs(request: &serde_json::Value, root: &Path) -> Option<serde_json::Value> {
        Self::receipt(text_runs::summarize(Self::bound_input(request, root, "text")?)?)
    }

    pub(crate) fn paint_candidates(request: &serde_json::Value, root: &Path) -> Option<serde_json::Value> {
        let text = Self::bound_input(request, root, "text")?;
        let input = PythonJson::parse(text)?;
        let nodes = input.get("nodes")?.as_array()?;
        let colors = color_candidates::summarize(nodes, input.get("variables")?)?;
        let gradients = gradient_candidates::summarize(nodes)?;
        let effects = effect_candidates::summarize(nodes)
            .and_then(|rows| PythonJson::render(&Value::Array(rows), false, false));
        Self::paint_receipt(serde_json::json!({
            "colors_json": PythonJson::render(&Value::Array(colors), false, false)?,
            "gradients_json": PythonJson::render(&Value::Array(gradients), false, false)?,
            "effects_json": effects,
        }))
    }

    pub(crate) fn visibility_inventory(request: &serde_json::Value, root: &Path) -> Option<serde_json::Value> {
        Self::receipt(visibility_inventory::build(Self::bound_input(request, root, "text")?)?)
    }

    pub(crate) fn flow_tree(request: &serde_json::Value, root: &Path) -> Option<serde_json::Value> {
        Self::receipt(flow_tree::collect(Self::bound_input(request, root, "text")?)?)
    }

    pub(crate) fn prepared_input(
        operation: &str,
        request: &serde_json::Value,
        root: &Path,
    ) -> Option<serde_json::Value> {
        let text = Self::bound_input(request, root, "text")?;
        let input = serde_json::from_str(text).ok()?;
        let result = crate::figma_prepared_input::evaluate(operation, &input)?;
        Self::receipt(serde_json::json!({"result_json": serde_json::to_string(&result).ok()?}))
    }

    fn bound_input<'a>(
        request: &'a serde_json::Value,
        root: &std::path::Path,
        key: &str,
    ) -> Option<&'a str> {
        let fields = request.as_object()?;
        if fields.len() != 3
            || fields.get("python_profile")?.as_str()? != direct_profile::PYTHON_PROFILE
            || fields.get("source_root")?.as_str()? != root.to_str()?
            || !crate::python_encoding::PythonEncoding::utf8()
        {
            return None;
        }
        fields.get(key)?.as_str()
    }

    fn receipt(value: serde_json::Value) -> Option<serde_json::Value> {
        Self::receipt_fits(&value).then_some(value)
    }

    fn receipt_fits(value: &serde_json::Value) -> bool {
        serde_json::to_vec(value).is_ok_and(|bytes| bytes.len() <= 1024 * 1024 - 64)
    }

    fn paint_receipt(mut value: serde_json::Value) -> Option<serde_json::Value> {
        if Self::receipt_fits(&value) {
            return Some(value);
        }
        if value["effects_json"].is_null() {
            return None;
        }
        // A large effect section can defer without losing colors and gradients.
        value["effects_json"] = serde_json::Value::Null;
        Self::receipt(value)
    }

    fn validation_input(request: &serde_json::Value, root: &Path) -> Option<Value> {
        if request.get("layout_text").is_none() {
            return PythonJson::parse(Self::bound_input(request, root, "text")?);
        }
        let text = Self::bound_input(request, root, "layout_text")?;
        if text.len() > 1024 * 1024 {
            return None;
        }
        validation_rows::projected(&PythonJson::parse(text)?, 0)
    }

    pub(crate) fn schema(
        request: &serde_json::Value,
        root: &std::path::Path,
    ) -> Option<serde_json::Value> {
        let summary = Self::validation_input(request, root)?;
        Self::receipt(serde_json::json!({"problems": FigmaValidation::validate(&summary)?}))
    }

    pub(crate) fn frames(
        request: &serde_json::Value,
        root: &std::path::Path,
    ) -> Option<serde_json::Value> {
        let input = PythonJson::parse(Self::bound_input(request, root, "text")?)?;
        let data = PythonJson::into_wire(input)?;
        Self::receipt(frames::analyze(&data, false)?)
    }

    pub(crate) fn smoke_analysis(
        request: &serde_json::Value,
        root: &std::path::Path,
    ) -> Option<serde_json::Value> {
        let summary = PythonJson::parse(Self::bound_input(request, root, "text")?)?;
        Self::smoke(&summary, None)
    }

    pub(crate) fn smoke_verdict(
        request: &serde_json::Value,
        root: &std::path::Path,
    ) -> Option<serde_json::Value> {
        let input = PythonJson::parse(Self::bound_input(request, root, "text")?)?;
        let Value::Bool(quick) = input.get("quick")? else {
            return None;
        };
        Self::smoke(input.get("summary")?, Some(*quick))
    }

    pub(crate) fn smoke_result(
        request: &serde_json::Value,
        root: &std::path::Path,
    ) -> Option<serde_json::Value> {
        let input = PythonJson::parse(Self::bound_input(request, root, "text")?)?;
        Self::bundle_result(input, None)
    }

    pub(crate) fn smoke_file_result(
        request: &serde_json::Value,
        root: &Path,
    ) -> Option<serde_json::Value> {
        let input = PythonJson::parse(Self::bound_input(request, root, "text")?)?;
        Self::bundle_file_result(input)
    }

    pub(crate) fn inspect_smoke_bundle(
        path: &Path,
        quick: bool,
        scale: f64,
    ) -> Option<serde_json::Value> {
        let input = serde_json::json!({
            "bundle_root": path.to_str()?, "quick": quick, "scale": scale,
        });
        Self::bundle_file_result(PythonJson::parse(&input.to_string())?)
    }

    fn bundle_file_result(input: Value) -> Option<serde_json::Value> {
        let path = Path::new(input.get("bundle_root")?.as_str()?);
        if path.parent().is_none()
            || PythonInputFile::through_descriptor(path)
            || path.canonicalize().ok()?.as_os_str() != path.as_os_str()
        {
            return None;
        }
        let directory =
            crate::atomic_sibling::AtomicSibling::open_directory(&path.join("summary"))?;
        let bytes = Self::summary_bytes(&directory)?;
        let text = Text::universal_newlines(PythonUtf8::decode(&bytes).ok()?);
        Self::bundle_result(input, Some(PythonJson::parse(&text)?))
    }

    fn summary_bytes(directory: &std::fs::File) -> Option<Vec<u8>> {
        const LIMIT: u64 = 8 * 1024 * 1024;
        let name = c"design-summary.json";
        let mut stat = std::mem::MaybeUninit::<libc::stat>::uninit();
        if unsafe {
            libc::fstatat(
                directory.as_raw_fd(),
                name.as_ptr(),
                stat.as_mut_ptr(),
                libc::AT_SYMLINK_NOFOLLOW,
            )
        } != 0
        {
            return None;
        }
        let stat = unsafe { stat.assume_init() };
        if stat.st_mode & libc::S_IFMT != libc::S_IFREG || stat.st_nlink != 1 {
            return None;
        }
        let file = crate::atomic_sibling::AtomicSibling::open_relative(
            directory,
            name,
            libc::O_RDONLY | libc::O_NOCTTY | libc::O_NONBLOCK,
        )?;
        let meta = file.metadata().ok()?;
        if !meta.is_file()
            || meta.nlink() != 1
            || meta.ino() != stat.st_ino as u64
            || meta.dev() != stat.st_dev as u64
            || meta.len() > LIMIT
        {
            return None;
        }
        let mut bytes = Vec::new();
        file.take(LIMIT + 1).read_to_end(&mut bytes).ok()?;
        (bytes.len() as u64 == meta.len()).then_some(bytes)
    }

    fn bundle_result(input: Value, file_summary: Option<Value>) -> Option<serde_json::Value> {
        let Value::Object(fields) = input else {
            return None;
        };
        let &Value::Bool(quick) = fields.get("quick")? else {
            return None;
        };
        let Value::Number(scale) = fields.get("scale")? else {
            return None;
        };
        let mut frame_data = serde_json::json!({
            "discover": true, "bundle_root": fields.get("bundle_root")?.as_str()?,
            "scale": scale.as_float()?,
        });
        let take = |object: crate::python_json::Object, name: &str| {
            object
                .into_entries()
                .find_map(|(key, value)| (key == name).then_some(value))
        };
        let summary = file_summary.or_else(|| take(fields, "summary"))?;
        let verdict = Self::smoke(&summary, Some(quick))?;
        // Move the validated screens directly. Parsing rendered JSON can silently
        // round an integer outside the wire range to a floating-point number.
        let Value::Object(summary) = summary else {
            return None;
        };
        frame_data["screens"] = match take(summary, "screens") {
            Some(screens) => PythonJson::into_wire(screens)?,
            None => serde_json::json!([]),
        };
        let frames = frames::analyze(&frame_data, true)?;
        Self::result_output(&verdict, &frames, quick)
    }

    fn result_output(
        verdict: &serde_json::Value,
        frames: &serde_json::Value,
        quick: bool,
    ) -> Option<serde_json::Value> {
        let problems = verdict["problems"].as_array()?;
        let mut failures = Vec::new();
        if !problems.is_empty() {
            let messages = problems
                .iter()
                .map(|p| Some(Value::String(p.as_str()?.to_owned())))
                .collect::<Option<Vec<_>>>()?;
            failures.push(format!(
                "schema violations: {}",
                PythonJson::repr(&Value::Array(messages))
            ));
        }
        for failure in frames["failures"].as_array()? {
            failures.push(failure.as_str()?.to_owned());
        }
        let svg_count = frames["svg_count"].as_u64()?;
        if !quick && svg_count == 0 {
            failures.push("no vector SVG assets exported (asset split broken?)".into());
        }
        for failure in verdict["coverage_failures"].as_array()? {
            failures.push(failure.as_str()?.to_owned());
        }
        let stdout = format!(
            "{}\nframes={} (for example: {}) assets: svg={svg_count} png={}\n",
            verdict["report"].as_str()?,
            frames["frames"].as_array()?.len(),
            frames["sample"].as_str()?,
            frames["png_count"].as_u64()?
        );
        let mut after_cleanup = String::new();
        let code = if failures.is_empty() {
            after_cleanup.push_str("LIVE SMOKE PASS ✅\n");
            0
        } else {
            after_cleanup.push_str("LIVE SMOKE FAILURES:\n");
            for failure in failures {
                after_cleanup.push_str(&format!(" - {failure}\n"));
            }
            1
        };
        Self::receipt(
            serde_json::json!({"stdout":stdout,"code":code,"after_cleanup":after_cleanup}),
        )
    }

    fn smoke(summary: &Value, quick: Option<bool>) -> Option<serde_json::Value> {
        let problems = FigmaValidation::validate(summary)?;
        let coverage = FigmaCoverage::compute(summary)?;
        let report = FigmaReport::render(&coverage, &problems)?;
        let count = |value: &Value| match value {
            Value::Number(Number::Integer(digits)) => digits.parse::<u64>().ok(),
            _ => None,
        };
        let screens = count(&coverage["screens"])?;
        let layout = count(&coverage["layoutNodes"]["total"])?;
        let fills = count(&coverage["assets"]["imageFillTotal"])?;
        let recovered = count(&coverage["assets"]["imageFillWithPath"])?;
        if let Some(quick) = quick {
            let mut failures = Vec::new();
            if screens > 0 && layout == 0 {
                failures.push("layout coverage is empty for a non-empty handoff".to_owned());
            }
            if !quick && fills > 0 {
                let percent = u128::from(recovered) * 100 / u128::from(fills);
                if percent < 100 {
                    failures.push(format!(
                        "image-fill recovery {recovered}/{fills} ({percent}%) < 100%"
                    ));
                }
            }
            return Self::receipt(serde_json::json!({
                "problems": problems, "report": report, "coverage_failures": failures,
            }));
        }
        Self::receipt(serde_json::json!({
            "problems": problems,
            "report": report,
            "screens": screens,
            "layout_total": layout,
            "image_fill_total": fills,
            "image_fill_with_path": recovered,
        }))
    }

    pub(crate) fn probe(
        request: &serde_json::Value,
        root: &std::path::Path,
    ) -> Option<serde_json::Value> {
        if request.get("text").is_some() || request.get("layout_text").is_some() {
            let (report, code) = Self::validation_report(&Self::validation_input(request, root)?)?;
            return Self::receipt(serde_json::json!({"report": report, "code": code}));
        }
        let path = Self::bound_input(request, root, "path")?;
        if !std::path::Path::new(path).is_file() {
            return None;
        }
        // evaluate rechecks the opened inode and declines device/descriptor
        // aliases before reading. A declined probe must leave streams untouched.
        let result = Self::evaluate(&OsString::from(path))?;
        Self::receipt(serde_json::json!({
            "code": result.code, "stdout": result.stdout, "stderr": result.stderr,
        }))
    }

    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        let Some(_) = CallbackGuard::root(launcher, "git") else {
            crate::exec_python(launcher, args);
        };
        if args.len() != 2 {
            return if std::io::stderr()
                .write_all(b"usage: python3 figma_validate.py <design-summary.json>\n")
                .is_ok()
            {
                2
            } else {
                1
            };
        }
        if !crate::python_encoding::PythonEncoding::utf8() {
            crate::exec_python(launcher, args);
        }
        let Some(output) = Self::evaluate(&args[1]) else {
            crate::exec_python(launcher, args);
        };
        if std::io::stdout()
            .write_all(output.stdout.as_bytes())
            .is_err()
            || std::io::stderr()
                .write_all(output.stderr.as_bytes())
                .is_err()
        {
            1
        } else {
            output.code
        }
    }

    fn evaluate(path: &OsString) -> Option<Outcome> {
        let bytes = match PythonInputFile::read(path, 64 * 1024 * 1024, false)? {
            FileRead::Bytes(bytes) => bytes,
            FileRead::Error(error) => return Some(Self::read_error(error)),
            FileRead::TooLarge => return None,
        };
        let text = match PythonUtf8::decode(&bytes) {
            Ok(text) => Text::universal_newlines(text),
            Err(error) => return Some(Self::read_error(error)),
        };
        let summary = match PythonJson::parse(&text) {
            Some(summary) => summary,
            None => return Some(Self::read_error(PythonJson::error(&text)?)),
        };
        let (mut output, code) = Self::validation_report(&summary)?;
        // Python print(format_report(...)) adds a second final newline.
        output.push('\n');
        Some(Outcome {
            code,
            stdout: output,
            stderr: String::new(),
        })
    }

    fn validation_report(summary: &Value) -> Option<(String, i32)> {
        let problems = FigmaValidation::validate(summary)?;
        let coverage = FigmaCoverage::compute(summary)?;
        let report = FigmaReport::render(&coverage, &problems)?;
        Some((report, if problems.is_empty() { 0 } else { 1 }))
    }

    fn read_error(error: String) -> Outcome {
        Outcome {
            code: 2,
            stdout: String::new(),
            stderr: format!("ERROR: cannot read summary: {error}\n"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::FigmaProcess;
    use serde_json::{json, Value};

    #[test]
    fn oversized_effects_defer_without_losing_paint_results() {
        let ordinary = json!({
            "colors_json": "[{}]",
            "gradients_json": "[]",
            "effects_json": "[]"
        });
        assert_eq!(
            FigmaProcess::paint_receipt(ordinary.clone()),
            Some(ordinary.clone())
        );

        let mut oversized_effects = ordinary.clone();
        oversized_effects["effects_json"] = Value::String("x".repeat(1024 * 1024));
        let mut paints_only = ordinary;
        paints_only["effects_json"] = Value::Null;
        assert_eq!(
            FigmaProcess::paint_receipt(oversized_effects),
            Some(paints_only.clone())
        );

        paints_only["colors_json"] = Value::String("x".repeat(1024 * 1024));
        assert!(FigmaProcess::paint_receipt(paints_only).is_none());
    }
}
