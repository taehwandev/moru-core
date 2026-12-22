//! owner: standard UX coverage selection; allowed imports: typed JSON and PythonText;
//! forbidden imports: prompt generation, provider calls, filesystem and browser access;
//! callers/tests: derive_checklist through ensure_menu_items and offline caller fixtures;
//! verification: exact rule signatures, boundaries, optional character gaps and exclusions.

use super::Row;
use crate::python_text::PythonText;
use serde_json::{json, Value};

// Only these known Python rules are accepted by the literal matcher.
const LEVEL_RULE: [&str; 3] = [
    r"take.?off|landing|\bland\b|lift.?off|hover|ascen|descen|vtol|\bfl(?:y|ies|ight)\b|aircraft|spaceship|drone",
    "level|pitch|nose|attitude|tail",
    r"\brockets?\b|booster|launch vehicle|capsule|saturn|falcon|artemis|starship",
];
const POINTER_RULE: [&str; 3] = [
    r"orbit|zoom|\bdrag|rotate|\bpan\b|camera control|touch|swipe|mouse",
    "drag|wheel|pointer|swipe",
    "",
];

pub(super) fn flags(input: &Row) -> Option<Value> {
    if input.len() != 3 {
        return None;
    }
    let observed = input.get("observed")?.as_str()?;
    let rules = input.get("rules")?.as_array()?;
    if rules.len() != 2
        || !matches_rule(&rules[0], LEVEL_RULE)
        || !matches_rule(&rules[1], POINTER_RULE)
    {
        return None;
    }
    let [level, pointer] = if let Some(prior) = input.get("eligible") {
        let [level, pointer] = prior.as_array()?.as_slice() else {
            return None;
        };
        if observed.chars().take(8).count() < 8 || observed.chars().nth(65_536).is_some() {
            return None;
        }
        [level.as_bool()?, pointer.as_bool()?]
    } else {
        let request = input.get("request")?.as_str()?;
        if request.len() > 65_536 && request.chars().nth(65_536).is_some() {
            return None;
        }
        applicable(request)
    };
    // The caller lowercases the entire observed text once. These coverage
    // literals are case-sensitive, unlike the request's re.I predicates.
    let level = level && !contains_any(observed, &["level", "pitch", "nose", "attitude", "tail"]);
    let pointer = pointer && !contains_any(observed, &["drag", "wheel", "pointer", "swipe"]);
    Some(json!({"flags": [level, pointer]}))
}

fn applicable(request: &str) -> [bool; 2] {
    // Preserve one byte per Python character for .? and word boundaries.
    // Python re.I also matches these four non-ASCII forms of ASCII letters.
    let request: String = request
        .chars()
        .map(|ch| match ch {
            'İ' | 'ı' => 'i',
            'ſ' => 's',
            'K' => 'k',
            c if c.is_ascii() => c.to_ascii_lowercase(),
            c if PythonText::word(c) => '_',
            _ => '.',
        })
        .collect();
    let level_added = level_applies(&request)
        && !contains_any(
            &request,
            &[
                "booster",
                "launch vehicle",
                "capsule",
                "saturn",
                "falcon",
                "artemis",
                "starship",
            ],
        )
        && !words(&request, &["rocket", "rockets"]);
    let pointer_added = contains_any(
        &request,
        &[
            "orbit",
            "zoom",
            "rotate",
            "camera control",
            "touch",
            "swipe",
            "mouse",
        ],
    ) || words(&request, &["pan"])
        // Python's \bdrag also accepts "dragging", unlike its whole-word \bpan\b.
        || request.match_indices("drag").any(|(i, _)| {
            i == 0 || !word_byte(request.as_bytes()[i - 1])
        });
    [level_added, pointer_added]
}

fn matches_rule(value: &Value, expected: [&str; 3]) -> bool {
    value.as_array().is_some_and(|terms| {
        terms.len() == expected.len()
            && terms
                .iter()
                .zip(expected)
                .all(|(term, expected)| term.as_str() == Some(expected))
    })
}

fn level_applies(request: &str) -> bool {
    contains_any(
        request,
        &[
            "landing",
            "hover",
            "ascen",
            "descen",
            "vtol",
            "aircraft",
            "spaceship",
            "drone",
        ],
    ) || words(request, &["land", "fly", "flies", "flight"])
        || optional_gap(request, "take", "off")
        || optional_gap(request, "lift", "off")
}

fn contains_any(text: &str, terms: &[&str]) -> bool {
    terms.iter().any(|term| text.contains(*term))
}

fn words(text: &str, terms: &[&str]) -> bool {
    let bytes = text.as_bytes();
    terms.iter().any(|term| {
        text.match_indices(*term).any(|(offset, matched)| {
            (offset == 0 || !word_byte(bytes[offset - 1]))
                && !bytes
                    .get(offset + matched.len())
                    .copied()
                    .is_some_and(word_byte)
        })
    })
}

fn word_byte(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || byte == b'_'
}

fn optional_gap(text: &str, prefix: &str, suffix: &str) -> bool {
    text.match_indices(prefix).any(|(offset, matched)| {
        let tail = &text[offset + matched.len()..];
        tail.starts_with(suffix)
            || (tail.as_bytes().first().is_some_and(|byte| *byte != b'\n')
                && tail.get(1..).is_some_and(|rest| rest.starts_with(suffix)))
    })
}

#[test]
fn continuations_only_remove_eligible_items_and_require_new_text() {
    let mut next = json!({"rules":[LEVEL_RULE,POINTER_RULE],"eligible":[false,true],
        "observed":"한pıtch ſwipe"});
    assert_eq!(
        flags(next.as_object().unwrap()),
        Some(json!({"flags":[false,true]}))
    );
    next["observed"] = json!("한pointer");
    assert_eq!(
        flags(next.as_object().unwrap()),
        Some(json!({"flags":[false,false]}))
    );
    for text in ["pointer".to_owned(), "한".repeat(65_537)] {
        next["observed"] = json!(text);
        assert!(flags(next.as_object().unwrap()).is_none());
    }
    next["observed"] = json!("attitude");
    for prior in [json!([true]), json!([1, true]), json!([false, false, true])] {
        next["eligible"] = prior;
        assert!(flags(next.as_object().unwrap()).is_none());
    }
}

#[test]
fn last_unicode_request_word_is_still_eligible() {
    let prefix = "한".repeat(65_532);
    let mut input = json!({"rules":[LEVEL_RULE,POINTER_RULE],"observed":"",
        "request":format!("{prefix} fly")});
    assert_eq!(
        flags(input.as_object().unwrap()),
        Some(json!({"flags":[true,false]}))
    );
    input["request"] = json!(format!("{prefix} fly!"));
    assert!(flags(input.as_object().unwrap()).is_none());
}
