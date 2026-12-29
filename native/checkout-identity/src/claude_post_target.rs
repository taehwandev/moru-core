//! owner: direct Claude edit target; allowed imports: local root lookup, JSON and std;
//! forbidden imports: writes, claim selection and lifecycle;
//! callers/tests: active and idle post, test_native_claude_active, test_native_claude_post;
//! verification: lexical and resolved path, nested roots and link refusals.
use super::project_root;
use crate::python_json::Value;
use std::path::Path;

// The lexical and resolved target must both select the cwd checkout.
// Never infer ownership of a missing file, an alias or a nested checkout.
pub(super) fn direct_edit(payload: &Value, cwd: &Path, root: &Path) -> Option<()> {
    let input = payload.get("tool_input")?.as_object()?;
    let path = Path::new(input.get("file_path")?.as_str()?);
    if input.contains_key("notebook_path")
        || payload.get("tool_use_id")?.as_str()?.is_empty()
        || cwd.as_os_str() != root.as_os_str()
        || !path.is_absolute()
        || path
            .strip_prefix(root)
            .ok()?
            .iter()
            .any(|v| v == ".git" || v == ".moru")
        || !path.is_file()
        || path.canonicalize().ok()?.as_os_str() != path.as_os_str()
        || project_root(path.parent()?)? != root
    {
        return None;
    }
    Some(())
}
