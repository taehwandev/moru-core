//! owner: MemoryAnalysis; allowed imports: serde_json, std, MemoryRecall, MemoryTerms, PythonText;
//! forbidden imports: filesystem, processes, stores, writes, providers, clock, authority;
//! callers/tests: MemoryProcess analysis dispatch and memory_analysis_tests;
//! verification: Python _analysis_binding and _analysis_recall candidate parity.
use crate::{memory_recall::MemoryRecall, memory_terms::MemoryTerms, python_text::PythonText};
use serde_json::{json, Map, Value};
use std::io::{self, Write};

const MAX_ANALYSIS_CHARS: usize = 300;

// Reserve the transport envelope and count compact UTF-8 without retaining
// a second copy of the selected records and their projected output.
const PROJECTION_BYTES: usize = 1024 * 1024 - 64;

struct ProjectionBudget(usize);

impl Write for ProjectionBudget {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        self.0 = self
            .0
            .checked_sub(bytes.len())
            .ok_or(io::ErrorKind::WriteZero)?;
        Ok(bytes.len())
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

pub(crate) struct MemoryAnalysis;

impl MemoryAnalysis {
    pub(crate) fn bound_projection(packet: &mut Value) -> Option<()> {
        if serde_json::to_writer(ProjectionBudget(PROJECTION_BYTES), &*packet).is_err() {
            packet.as_object_mut()?.remove("rows");
        }
        Some(())
    }

    pub(crate) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "analysis-binding" => Self::binding(payload),
            "analysis-candidates" => Self::candidates(payload),
            "analysis-recall" => Self::shortlist(payload),
            "analysis-output" => Self::output(payload),
            _ => None,
        }
    }

    fn output(payload: &Value) -> Option<Value> {
        let object = payload.as_object()?;
        if object.len() != 2 || object.get("unicode")?.as_str()? != MemoryTerms::version() {
            return None;
        }
        let mut packet = json!({});
        packet["rows"] = Self::project_rows(object.get("records")?.as_array()?.iter())?;
        Some(packet)
    }

    pub(crate) fn project_rows<'a>(records: impl Iterator<Item = &'a Value>) -> Option<Value> {
        let mut projected = Vec::with_capacity(records.size_hint().0);
        for row in records {
            let row = row.as_object()?;
            let mut item = Map::new();
            for key in ["id", "digest", "body", "source", "applies_when", "not_when"] {
                if let Some(value) = row.get(key) {
                    value.as_str()?;
                    item.insert(key.to_owned(), value.clone());
                }
            }
            item.insert("analysis_status".to_owned(), json!("candidate_only"));
            // All keys are ASCII literals. Per field count four quotes, ": "
            // and ", ". The braces replace the final separator.
            let mut size = 0usize;
            for (key, value) in &item {
                size += key.len() + 8;
                for c in value.as_str()?.chars() {
                    size += match c {
                        '"' | '\\' | '\u{08}' | '\t' | '\n' | '\u{0c}' | '\r' => 2,
                        '\0'..='\u{1f}' => 6,
                        _ => 1,
                    };
                }
            }
            let mut entry = json!({"item":null,"size":size});
            entry["item"] = Value::Object(item);
            projected.push(entry);
        }
        Some(Value::Array(projected))
    }

    pub(crate) fn selection(payload: &Value) -> Option<(Vec<usize>, bool)> {
        let object = payload.as_object()?;
        let output = match object.get("output") {
            None => false,
            Some(Value::Bool(true)) => true,
            _ => return None,
        };
        if object.len() != 5 + usize::from(output) {
            return None;
        }
        if object.get("unicode")?.as_str()? != MemoryTerms::version() {
            return None;
        }
        let scope = object.get("scope")?.as_str()?;
        let records = object.get("records")?.as_array()?;
        let indices = MemoryRecall::rank(scope, object.get("today")?.as_str()?, "", records)?;
        let (question, context) = Self::target(object.get("binding")?)?;
        let mut result = Vec::new();
        for index in indices {
            let record = records.get(index)?;
            let Some(analysis) = record.get("analysis") else {
                continue;
            };
            analysis.as_object()?;
            if Self::matches(analysis, question, context)? && record.get("scope")? == scope {
                result.push(index);
            }
        }
        Some((result, output))
    }

    fn shortlist(payload: &Value) -> Option<Value> {
        let (result, output) = Self::selection(payload)?;
        let records = payload.get("records")?.as_array()?;
        let mut packet = json!({"indices":result});
        if output && !result.is_empty() {
            if let Some(rows) = Self::project_rows(result.iter().map(|&i| &records[i])) {
                packet["rows"] = rows;
                Self::bound_projection(&mut packet)?;
            }
        }
        Some(packet)
    }

    fn binding(payload: &Value) -> Option<Value> {
        let object = payload.as_object()?;
        if object.len() != 3 || object.get("unicode")?.as_str()? != MemoryTerms::version() {
            return None;
        }
        let question = object.get("question")?.as_str()?;
        let context = object.get("context")?.as_str()?;
        if question.is_empty() && context.is_empty() {
            return Some(json!({ "binding": null }));
        }
        Some(match Self::query_identity(question, context) {
            Some(binding) => json!({"binding": binding}),
            None => json!({"invalid": true}),
        })
    }

    pub(crate) fn query_identity(question: &str, context: &str) -> Option<Value> {
        Some(json!({
            "question": Self::clean_line(question)?,
            "context": Self::clean_line(context)?,
        }))
    }

    fn candidates(payload: &Value) -> Option<Value> {
        let object = payload.as_object()?;
        let sparse = object.contains_key("sparse");
        let presence = object.contains_key("presence");
        if object.len() != 4 + usize::from(sparse) + usize::from(presence)
            || (presence && (!sparse || !object.get("presence")?.as_bool()?))
            || (sparse && !object.get("sparse")?.as_bool()?)
            || object.get("unicode")?.as_str()? != MemoryTerms::version()
        {
            return None;
        }
        let scope = object.get("scope")?.as_str()?;
        let binding = object.get("binding")?;
        let criteria = binding.as_object()?;
        if sparse {
            if criteria.is_empty() != presence
                || criteria.iter().any(|(key, value)| {
                    !matches!(key.as_str(), "question" | "context")
                        || !(value.is_string() || value.is_null())
                })
            {
                return None;
            }
        } else {
            Self::target(binding)?;
        }
        let records = object.get("records")?.as_array()?;
        let mut indices = Vec::new();
        for (index, item) in records.iter().enumerate() {
            let row = item.as_object()?;
            let raw_scope = row.get("scope")?;
            let row_scope = if sparse && raw_scope.is_null() {
                None
            } else {
                Some(raw_scope.as_str()?)
            };
            if sparse && row.len() == 1 {
                continue;
            }
            if row.len() != 2 {
                return None;
            }
            let analysis = row.get("analysis")?;
            if presence && analysis.as_bool() == Some(true) {
                if row_scope == Some(scope) {
                    indices.push(index);
                }
                continue;
            }
            // Opaque values are never transmitted. Only a matching scope
            // needs Python to evaluate their .get() semantics.
            if analysis.is_null() && (!sparse || (!presence && row_scope != Some(scope))) {
                continue;
            }
            let fields = analysis.as_object()?;
            if (!sparse && fields.len() != 2)
                || fields.iter().any(|(key, value)| {
                    !matches!(key.as_str(), "question" | "context")
                        || !(value.is_null() || value.is_string())
                })
            {
                return None;
            }
            let matched = row_scope == Some(scope)
                && criteria.iter().all(|(key, value)| {
                    fields
                        .get(key)
                        .map_or(value.is_null(), |field| field == value)
                });
            if matched {
                indices.push(index);
            }
        }
        Some(json!({ "indices": indices }))
    }

    fn target(binding: &Value) -> Option<(&str, &str)> {
        if binding.as_object()?.len() != 2 {
            return None;
        }
        Some((
            binding.get("question")?.as_str()?,
            binding.get("context")?.as_str()?,
        ))
    }

    fn matches(analysis: &Value, question: &str, context: &str) -> Option<bool> {
        let q = Self::nullable_str(&analysis["question"])?;
        let c = Self::nullable_str(&analysis["context"])?;
        Some(q == Some(question) && c == Some(context))
    }

    fn clean_line(value: &str) -> Option<&str> {
        let mut count = 0;
        for character in value.chars() {
            count += 1;
            if count > MAX_ANALYSIS_CHARS || !PythonText::printable(character) {
                return None;
            }
        }
        let trimmed = value.trim_matches(PythonText::whitespace);
        (!trimmed.is_empty()).then_some(trimmed)
    }

    fn nullable_str(value: &Value) -> Option<Option<&str>> {
        match value {
            Value::Null => Some(None),
            Value::String(text) => Some(Some(text.as_str())),
            _ => None,
        }
    }
}

#[cfg(test)]
#[path = "memory_analysis_tests.rs"]
mod tests;
