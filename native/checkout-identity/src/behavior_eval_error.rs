//! owner: BehaviorEvalError; allowed imports: PythonJson, PythonText and std; forbidden imports:
//! filesystem, process and provider access; callers/tests: offline grader schema
//! and CLI; verification: public diagnostic and Python fallback parity.

use crate::{
    python_json::{PythonJson, Value},
    python_text::PythonText,
};

pub(crate) enum BehaviorEvalError {
    Stable(String),
    Unicode(String),
    Reference(String),
}

impl BehaviorEvalError {
    pub(crate) fn text(prefix: &str, text: &str) -> Self {
        let detail = format!("{prefix}{}", PythonText::repr(text));
        if text.is_ascii() {
            Self::Stable(detail)
        } else {
            Self::Unicode(detail)
        }
    }

    pub(crate) fn value(prefix: &str, value: &Value) -> Self {
        let detail = format!("{prefix}{}", PythonJson::repr(value));
        if Self::requires_unicode(value) {
            Self::Unicode(detail)
        } else {
            Self::Stable(detail)
        }
    }

    // PythonJson already uses the shared Python decimal representation for
    // finite floats. Only Unicode printability still needs a caller profile.
    fn requires_unicode(value: &Value) -> bool {
        match value {
            Value::String(value) => !value.is_ascii(),
            Value::Array(values) => values.iter().any(Self::requires_unicode),
            Value::Object(values) => values
                .iter()
                .any(|(key, value)| !key.is_ascii() || Self::requires_unicode(value)),
            _ => false,
        }
    }
}

impl From<&'static str> for BehaviorEvalError {
    fn from(detail: &'static str) -> Self {
        Self::Stable(detail.to_owned())
    }
}

impl From<String> for BehaviorEvalError {
    fn from(detail: String) -> Self {
        Self::Reference(detail)
    }
}
