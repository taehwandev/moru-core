//! owner: read-only long-run status table; allowed imports: local state reads,
//! checkout identity, Unicode and UTC helpers; forbidden imports: state writes and notifications;
//! callers/tests: status process and shell-run fixtures; verification: privacy, stale states and linked roots.

use crate::{
    callback_state::LocalState, overhead_clock::OverheadClock, overhead_stamp::OverheadStamp,
    python_text::PythonText, status_snapshot::StatusSnapshot,
};
use moru_checkout_identity::CheckoutIdentity;
use serde_json::Value;
use std::{
    fmt::Write,
    fs,
    path::{Path, PathBuf},
};

pub(crate) struct LongRunStatus;

impl LongRunStatus {
    pub(crate) fn render(project: &Path) -> Option<String> {
        let now = OverheadStamp::parse(&StatusSnapshot::capture_time()?)??.ticks();
        let mut roots = vec![
            (true, project.join(".moru/shell-runs")),
            (false, project.join(".moru/hq/runs")),
        ];
        if project.join(".git").is_file() {
            if let Some(common) = CheckoutIdentity::common_dir(project.to_str()?).ok()? {
                let common = Path::new(&common);
                if common.ends_with(".git") {
                    if let Some(parent) = common.parent().filter(|parent| *parent != project) {
                        roots.push((false, parent.join(".moru/hq/runs")));
                    }
                }
            }
        }
        let mut rows = Vec::new();
        for (shell, root) in roots {
            if !root.is_dir() || root.canonicalize().ok()? != root {
                continue;
            }
            for entry in fs::read_dir(root).ok()? {
                let entry = entry.ok()?;
                if !entry.file_type().ok()?.is_dir() {
                    continue;
                }
                let name = entry.file_name();
                let name = name.to_str()?;
                if !name.chars().all(PythonText::printable) {
                    continue;
                }
                let folder = entry.path();
                let document = LocalState::read(&folder.join("status.json"), 256 * 1024)
                    .and_then(|text| serde_json::from_str(&text).ok())
                    .unwrap_or(Value::Null);
                rows.push(row(project, &folder, name, shell, &document, now)?);
            }
        }
        if rows.is_empty() {
            return Some("기록된 긴 실행이 없습니다.\n".into());
        }
        rows.sort_unstable_by(|left, right| right.cmp(left));
        let mut text = String::from("종류\t상태\t실행 / 단계\t시작\t마지막 갱신\t로그\n");
        for (_, line) in rows {
            writeln!(text, "{line}").ok()?;
        }
        Some(text)
    }
}

fn row(
    project: &Path,
    folder: &Path,
    name: &str,
    shell: bool,
    doc: &Value,
    now: i64,
) -> Option<(String, String)> {
    if doc
        .get("updatedAt")
        .is_some_and(|value| !value.is_null() && !value.is_string())
    {
        return None;
    }
    let stamp = doc
        .get("updatedAt")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .or_else(|| doc.get("startedAt").and_then(Value::as_str));
    let updated = match stamp {
        Some(value) => OverheadStamp::parse(value)?.filter(OverheadStamp::aware),
        None => None,
    };
    let label = status(doc, updated.as_ref(), now, if shell { 45 } else { 300 });
    let when = match updated {
        Some(stamp) => {
            let seconds = stamp.ticks().div_euclid(1_000_000) - 719_163 * 86_400;
            OverheadClock::utc_seconds(seconds as f64)?
        }
        None => "—".into(),
    };
    let display = if shell {
        let fields: Vec<_> = ["name", "phase"]
            .into_iter()
            .filter_map(|key| printable(doc, key))
            .collect();
        let joined = fields.join(" · ");
        if joined.is_empty() {
            name.to_owned()
        } else {
            joined
        }
    } else {
        name.to_owned()
    };
    let start = printable(doc, "startedAt").unwrap_or("—");
    let (source, log) = if shell {
        ("셸", "output.log")
    } else {
        ("HQ", "events.ndjson")
    };
    let log = relative(project, &folder.join(log));
    let line = format!(
        "{source}\t{label}\t{display}\t{start}\t{when}\t{}",
        log.to_str()?
    );
    Some((when, line))
}

fn status(
    doc: &Value,
    stamp: Option<&OverheadStamp>,
    now: i64,
    stale_seconds: i64,
) -> &'static str {
    match doc.get("state").and_then(Value::as_str) {
        Some("starting" | "running")
            if stamp.is_none_or(|s| now - s.ticks() >= stale_seconds * 1_000_000) =>
        {
            "확인 필요"
        }
        Some("starting") => "시작 중",
        Some("running") => "실행 중",
        Some("done") => "완료",
        Some("failed") if doc.get("quotaLimited").and_then(Value::as_bool) == Some(true) => {
            "사용 한도 중단"
        }
        Some("failed") => "실패",
        Some("timed_out") => "시간 초과",
        Some("quota_limited") => "사용 한도 중단",
        Some("stopped") => "중단",
        Some("permission_needed") => "권한 필요",
        Some("decision_needed") => "결정 필요",
        _ => "확인 필요",
    }
}

fn printable<'a>(doc: &'a Value, key: &str) -> Option<&'a str> {
    doc.get(key)?
        .as_str()
        .filter(|text| text.chars().all(PythonText::printable))
}

fn relative(base: &Path, target: &Path) -> PathBuf {
    let common = base
        .components()
        .zip(target.components())
        .take_while(|(a, b)| a == b)
        .count();
    let mut path: PathBuf = base.components().skip(common).map(|_| "..").collect();
    path.extend(target.components().skip(common));
    path
}
