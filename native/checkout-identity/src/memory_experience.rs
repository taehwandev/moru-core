//! owner: offline memory evaluation report; allowed imports: std, JSON and
//! existing ranking and projection; forbidden imports: storage, providers or writes;
//! callers/tests: private memory probe and CLI/native Python report parity.
use crate::{
    memory_context::MemoryContext, memory_recall::MemoryRecall, memory_terms::MemoryTerms,
};
use serde_json::{json, Value};
use std::collections::BTreeSet;

const MAX_BATCH_RECORD_VISITS: usize = 32 * 1024;
const MAX_BATCH_OBSERVATION_BYTES: usize = 1024 * 1024;

#[derive(Default)]
struct Counts {
    relevant: usize,
    rendered: usize,
    expected: usize,
    characters: usize,
}

impl Counts {
    fn write_counts(&self, row: &mut Value) {
        row["relevant_rendered"] = self.relevant.into();
        row["rendered"] = self.rendered.into();
        row["expected"] = self.expected.into();
        row["irrelevant_selections"] = (self.rendered - self.relevant).into();
        row["misses"] = (self.expected - self.relevant).into();
        row["payload_characters"] = self.characters.into();
    }

    fn add(&mut self, other: &Self) {
        self.relevant += other.relevant;
        self.rendered += other.rendered;
        self.expected += other.expected;
        self.characters += other.characters;
    }
}

pub(super) struct ExperienceMetrics;

impl ExperienceMetrics {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let object = payload.as_object()?;
        if object.len() != 1 {
            return None;
        }
        let observations = object.get("observations")?.as_array()?;
        let mut report = RetrievalReport::default();
        for observation in observations {
            let [case, ranked, rendered, payloads] = observation.as_array()?.as_slice() else {
                return None;
            };
            let ids = strings(rendered)?;
            let raw = payloads.as_array()?;
            if ids.len() != raw.len() {
                return None;
            }
            let characters = raw.iter().try_fold(0usize, |sum, value| {
                sum.checked_add(value.as_str()?.chars().count())
            })?;
            report.add(case, &strings(ranked)?, &ids, characters)?;
        }
        Some(report.finish())
    }

    pub(super) fn recall(payload: &Value) -> Option<Value> {
        let fields = payload.as_object()?;
        if fields.len() != 5 || fields.get("unicode")?.as_str()? != MemoryTerms::version() {
            return None;
        }
        let today = fields.get("today")?.as_str()?;
        let limits = fields.get("limits")?;
        let records = fields.get("records")?.as_array()?;
        let cases = fields.get("cases")?.as_array()?;
        if cases.len().checked_mul(records.len().max(1))? > MAX_BATCH_RECORD_VISITS {
            return None;
        }
        let mut report = RetrievalReport::default();
        if cases.is_empty() {
            return Some(report.finish());
        }
        let project =
            MemoryContext::projector(records, limits, false, |row, _, _, bytes, characters| {
                (row["id"].as_str(), bytes, characters)
            })?;
        let mut rank = MemoryRecall::ranker(records, today, true);
        let mut observation_bytes = 0;
        for case in cases {
            let scope = string_or(case, "scope", "task")?;
            let mut context = vec![
                string_or(case, "request", "")?,
                string_or(case, "target_summary", "")?,
            ];
            if let Some(paths) = case.get("target_paths") {
                context.extend(strings(paths)?);
            }
            let indices = rank(scope, &context.join(" "))?;
            let ranked: Vec<_> = indices
                .iter()
                .map(|&index| records.get(index)?.get("id")?.as_str())
                .collect::<Option<_>>()?;
            let projected = project(&indices)?;
            let rendered: Vec<_> = projected
                .iter()
                .map(|(id, _, _)| *id)
                .collect::<Option<_>>()?;
            observation_bytes += ranked.iter().map(|id| id.len()).sum::<usize>()
                + projected.iter().map(|(_, bytes, _)| *bytes).sum::<usize>();
            if observation_bytes > MAX_BATCH_OBSERVATION_BYTES {
                return None;
            }
            let characters = projected.iter().map(|(_, _, count)| *count).sum();
            report.add(case, &ranked, &rendered, characters)?;
        }
        Some(report.finish())
    }
}

#[derive(Default)]
struct RetrievalReport {
    cases: Vec<Value>,
    totals: Counts,
    total_characters: usize,
    retrieval_cases: usize,
}

impl RetrievalReport {
    fn add(
        &mut self,
        case: &Value,
        ranked: &[&str],
        rendered_ids: &[&str],
        characters: usize,
    ) -> Option<()> {
        let category = case.get("category")?.as_str()?;
        let expected = case.get("expected_relevant")?;
        let expected_ids = strings(expected)?;
        let rendered_set: BTreeSet<_> = rendered_ids.iter().copied().collect();
        let expected_set: BTreeSet<_> = expected_ids.iter().copied().collect();
        if rendered_set.len() != rendered_ids.len() || expected_set.len() != expected_ids.len() {
            return None;
        }
        let counts = Counts {
            relevant: rendered_set.intersection(&expected_set).count(),
            rendered: rendered_set.len(),
            expected: expected_set.len(),
            characters,
        };
        self.total_characters += counts.characters;
        if category != "listing" {
            self.retrieval_cases += 1;
            self.totals.add(&counts);
        }
        let mut row = json!({
            "id": case.get("id")?.as_str()?,
            "category": category,
            "ranked_ids": ranked,
            "rendered_ids": rendered_ids,
            "expected_relevant": expected,
            "false_inclusions": rendered_set.difference(&expected_set).collect::<Vec<_>>(),
            "missed_ids": expected_set.difference(&rendered_set).collect::<Vec<_>>(),
        });
        counts.write_counts(&mut row);
        if let Some(expectation) = case.get("applicability_expectation") {
            row["applicability_expectation"] = Value::String(expectation.as_str()?.into());
        }
        self.cases.push(row);
        Some(())
    }

    fn finish(self) -> Value {
        let Self {
            cases,
            totals,
            total_characters,
            retrieval_cases,
        } = self;
        let mut metrics = json!({});
        totals.write_counts(&mut metrics);
        metrics["precision"] = json!(ratio(totals.relevant, totals.rendered));
        metrics["recall"] = json!(ratio(totals.relevant, totals.expected));
        let mut result = json!({
            "case_count": cases.len(), "retrieval_case_count": retrieval_cases,
            "total_payload_characters": total_characters,
        });
        result["metrics"] = metrics;
        result["cases"] = Value::Array(cases);
        result
    }
}

fn string_or<'a>(object: &'a Value, field: &str, default: &'a str) -> Option<&'a str> {
    object.get(field).map_or(Some(default), Value::as_str)
}

fn strings(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn ratio(numerator: usize, denominator: usize) -> Option<f64> {
    (denominator != 0).then(|| numerator as f64 / denominator as f64)
}
