//! owner: the answer_first predicate used by the warm Claude advisory;
//! allowed imports: std and PythonText;
//! forbidden imports: authorization, workflow execution and state;
//! callers/tests: prompt_submit and test_native_prompt_questions;
//! verification: generated bilingual classify_request and callback differential.
use crate::python_text::PythonText;

// workflow_request._match_text inserts a space at a Latin-to-Hangul
// junction only. Apply .lower() afterwards and use the Python build's
// Unicode tables for both whitespace and regex word boundaries.
fn normalized(prompt: &str) -> String {
    let mut text = String::with_capacity(prompt.len());
    let mut latin = false;
    for c in prompt.chars() {
        if PythonText::whitespace(c) {
            if !text.ends_with(' ') {
                text.push(' ');
            }
            latin = false;
            continue;
        }
        if latin && matches!(c, '가'..='힣' | 'ㄱ'..='ㆎ') {
            text.push(' ');
        }
        text.push(if matches!(c, '’' | '‘') { '\'' } else { c });
        latin = c.is_ascii_alphanumeric();
    }
    PythonText::lowercase(&text)
}

fn phrase(text: &str, cue: &str) -> bool {
    text.match_indices(cue).any(|(i, _)| {
        !text[..i].ends_with(PythonText::word)
            && !text[i + cue.len()..].starts_with(PythonText::word)
    })
}

// Only the response_mode == "answer_first" bit is consumed by
// workflow._print_advisory_once. Other intake fields are never inferred here.
pub(super) fn answer_first(prompt: &str) -> Option<bool> {
    const KO: &str = "? 언제 무엇 뭐 어떻게 왜 어디 어느 누가 인가 맞아 거야 건가 나요 합니까 할까";
    let text = normalized(prompt);
    let korean_or_mark = KO.split_whitespace().any(|cue| text.contains(cue));
    let any = |words: &[&str]| words.iter().any(|w| phrase(&text, w));
    if !korean_or_mark
        && !any(&[
            "what", "when", "where", "why", "how", "which", "who", "should", "do i", "does", "is",
            "are", "can i",
        ])
    {
        return Some(false);
    }
    // Spaces are collapsed above, so each optional whitespace group in
    // QUESTION_ACTION_PATTERNS has exactly two possibilities.
    if any(&[
        "can you",
        "could you",
        "would you",
        "please",
        "go ahead and",
        "explain",
    ]) || [
        "설명",
        "해줘",
        "해주세요",
        "해줄래",
        "바꿔줘",
        "고쳐줘",
        "넣어줘",
        "담아줘",
        "작성하자",
        "정리하자",
        "적용",
        "만들어줘",
        "해보자",
        "파악좀",
        "작성다시하자",
        "작성 다시하자",
        "작성다시 하자",
        "작성 다시 하자",
        "다시쓰하자",
        "다시 쓰하자",
    ]
    .iter()
    .any(|cue| text.contains(cue))
    {
        return Some(false);
    }
    // Leave imperative corrections and word-sense exceptions to Python.
    // IGNORECASE also matches dotless i and long s.
    if text.contains(['ı', 'ſ']) || any(&["fix", "correct", "redo", "revise", "repair", "rework"])
    {
        return None;
    }
    Some(true)
}
