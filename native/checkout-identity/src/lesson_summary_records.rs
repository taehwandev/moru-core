//! owner: read-only lesson summary records and skill count projection;
//! allowed imports: local state read guards, skill summary, filesystem metadata and JSON;
//! forbidden imports: lesson promotion, mutation and authority policy;
//! callers/tests: registry read probe, global lesson summary and recurrence fixtures;
//! verification: newest-filename limit and stable projection of display fields.

use crate::callback_state::LocalState;
use serde_json::{json, Map, Value};
use std::{fs, path::Path};

const FIELDS: [&str; 5] = [
    "lesson_id",
    "failure_type",
    "root_cause",
    "next_action",
    "promotion_status",
];
const MAX_ENTRIES: usize = 4096;
const MAX_RECORD_BYTES: u64 = 16 * 1024;

pub(super) fn snapshot(payload: &Value) -> Option<Value> {
    let root = Path::new(payload.get("root")?.as_str()?);
    let limit = usize::try_from(payload.get("limit")?.as_u64()?).ok()?;
    if !root.is_absolute() || limit > 256 || payload.as_object()?.len() != 2 {
        return None;
    }
    LocalState::safe_path(Path::new("/"), root)?;
    let lessons = root.join("lessons");
    LocalState::safe_path(root, &lessons)?;
    Some(json!({
        "accepted": records(&lessons.join("accepted"), limit)?,
        "promoted": records(&lessons.join("promoted"), limit)?,
        // A null decline keeps the admitted lessons; old replies omit this key.
        "skill_learning": super::skill_summary::read(&json!({"directory": root.join("skill-learning")})),
    }))
}

fn records(directory: &Path, limit: usize) -> Option<Vec<Value>> {
    if LocalState::absent_dir(directory)? || limit == 0 {
        return Some(Vec::new());
    }
    let mut names = Vec::new();
    for (index, entry) in fs::read_dir(directory).ok()?.enumerate() {
        if index == MAX_ENTRIES {
            return None;
        }
        let name = entry.ok()?.file_name().into_string().ok()?;
        if name.ends_with(".json") {
            names.push(name);
        }
    }
    names.sort_unstable_by(|a, b| b.cmp(a));
    names
        .into_iter()
        .take(limit)
        .map(|name| project(&directory.join(name)))
        .collect()
}

fn project(path: &Path) -> Option<Value> {
    let raw = LocalState::read(path, MAX_RECORD_BYTES)?;
    let value: Value = serde_json::from_str(&raw).ok()?;
    let object = value.as_object()?;
    let rows = FIELDS
        .into_iter()
        .map(|key| {
            let value = match object.get(key) {
                Some(value) => value.as_str()?,
                None => "",
            };
            Some((key.to_owned(), json!(value)))
        })
        .collect::<Option<Map<String, Value>>>()?;
    Some(Value::Object(rows))
}

#[cfg(test)]
mod tests {
    use super::super::RegistryRead;
    use super::*;
    use std::os::unix::fs::symlink;

    fn fixture(test: impl FnOnce(&Path)) {
        let root = std::env::temp_dir().canonicalize().unwrap().join(format!(
            "moru-lesson-skills-{}-{:?}",
            std::process::id(),
            std::thread::current().id()
        ));
        fs::create_dir(&root).unwrap();
        test(&root);
        fs::remove_dir_all(root).unwrap();
    }

    fn write(root: &Path, name: &str, contents: &str) {
        let path = root.join(name);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, contents).unwrap();
    }

    fn summary(root: &Path, limit: usize) -> Option<Value> {
        RegistryRead::inspect(
            "lesson-summary-records",
            &json!({"root": root, "limit": limit}),
        )
    }

    #[test]
    fn missing_folders_return_zero_without_creating_state() {
        fixture(|root| {
            assert_eq!(
                summary(root, 1).unwrap(),
                json!({
                    "accepted": [], "promoted": [], "skill_learning": {
                        "observations": 0, "review_ready": 0, "staged": 0, "completed": 0, "drafts": 0
                    }
                })
            );
            assert_eq!(fs::read_dir(root).unwrap().count(), 0);
        });
    }

    #[test]
    fn grouped_inbox_projects_counts_only_under_records() {
        fixture(|root| {
            write(root, "skill-learning/review-queue/a.json", "private");
            let input = json!({"records": {"root": root, "limit": 1},
                               "inbox": {"rows": [[0, false, 4]]}});
            let result = RegistryRead::inspect("lesson-summary-group", &input).unwrap();
            assert_eq!(result["inbox"], json!({"candidate_count":1,"top":0}));
            assert_eq!(result["records"]["skill_learning"]["review_ready"], 1);
            assert!(!result.to_string().contains("private"));
        });
    }

    #[test]
    fn lesson_limit_zero_still_counts_every_skill_folder() {
        fixture(|root| {
            write(root, "lessons/accepted/bad.json", "invalid");
            for folder in [
                "observations",
                "review-queue",
                "staged",
                "completed",
                "drafts",
            ] {
                write(root, &format!("skill-learning/{folder}/a.json"), "");
            }
            let result = summary(root, 0).unwrap();
            assert_eq!(result["accepted"], json!([]));
            assert_eq!(
                result["skill_learning"],
                json!({
                    "observations":1, "review_ready":1, "staged":1, "completed":1, "drafts":1
                })
            );
        });
    }

    #[test]
    fn counts_include_dotfiles_but_skip_case_variants_directories_and_nested_files() {
        fixture(|root| {
            for name in [".json", "ignore.JSON", "sub.json/a.json"] {
                write(root, &format!("skill-learning/observations/{name}"), "");
            }
            assert_eq!(
                summary(root, 1).unwrap()["skill_learning"]["observations"],
                1
            );
        });
    }

    #[test]
    fn skill_file_aliases_count_only_when_target_is_a_regular_file() {
        fixture(|root| {
            write(root, "skill-learning/staged/a.json", "");
            let staged = root.join("skill-learning/staged");
            symlink("a.json", staged.join("alias.json")).unwrap();
            symlink("missing", staged.join("dangling.json")).unwrap();
            assert_eq!(summary(root, 1).unwrap()["skill_learning"]["staged"], 2);
        });
    }

    #[test]
    fn skill_folder_alias_declines_only_counts_and_keeps_admitted_lessons() {
        fixture(|root| {
            write(root, "lessons/promoted/a.json", r#"{"lesson_id":"ok"}"#);
            write(root, "skill-learning/review-queue/a.json", "");
            symlink("review-queue", root.join("skill-learning/drafts")).unwrap();
            let result = summary(root, 1).unwrap();
            assert_eq!(result.get("skill_learning"), Some(&Value::Null));
            assert_eq!(result["promoted"][0]["lesson_id"], "ok");
        });
    }

    #[test]
    fn newest_lesson_limit_precedes_decode_and_preserves_only_display_fields() {
        fixture(|root| {
            write(root, "lessons/accepted/a.json", "invalid");
            write(
                root,
                "lessons/accepted/z.json",
                r#"{"lesson_id":"z","request":"private"}"#,
            );
            assert_eq!(
                summary(root, 1).unwrap()["accepted"],
                json!([{
                    "lesson_id":"z", "failure_type":"", "root_cause":"", "next_action":"", "promotion_status":""
                }])
            );
            assert!(summary(root, 2).is_none());
        });
    }

    #[test]
    fn invalid_newest_lesson_declines_without_backfilling_an_older_record() {
        fixture(|root| {
            write(root, "lessons/promoted/a.json", "{}");
            write(root, "lessons/promoted/z.json", r#"{"lesson_id":false}"#);
            assert!(summary(root, 1).is_none());
        });
    }

    #[test]
    fn lesson_symlink_declines_even_with_available_skill_counts() {
        fixture(|root| {
            write(root, "skill-learning/completed/a.json", "{}");
            fs::create_dir_all(root.join("lessons/accepted")).unwrap();
            symlink(
                "../../skill-learning/completed/a.json",
                root.join("lessons/accepted/a.json"),
            )
            .unwrap();
            assert!(summary(root, 1).is_none());
        });
    }

    #[test]
    fn record_requests_never_accept_an_independent_skill_directory() {
        fixture(|root| {
            assert!(snapshot(&json!({"root":root,"limit":1,"directory":root})).is_none());
            assert!(summary(root, 257).is_none());
            assert!(summary(Path::new("relative"), 1).is_none());
        });
    }
}
