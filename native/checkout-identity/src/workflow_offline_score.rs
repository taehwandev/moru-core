//! owner: score prepared offline document search fields.
//! allowed imports: bounded JSON values and integer scoring.
//! forbidden imports: filesystem, retrieval, permission checks, vendor code.
//! callers/tests: WorkflowQueryProcess; test_workflow_query_text.
//! verification: weighted field presence, signed boosts and compatibility.
use serde_json::{json, Value};
use std::borrow::Cow;

#[path = "workflow_offline_scalars.rs"]
mod scalars;

const DESCRIPTION_POINTS: i64 = 4;

fn normalized(field: &Value, matching_unicode: bool) -> Option<Cow<'_, str>> {
    if let Some(text) = field.as_str() {
        return Some(Cow::Borrowed(text));
    }
    if let Some(raw) = field.get("raw") {
        let raw = raw.as_str()?;
        if field.as_object()?.len() != 1 {
            return None;
        }
        if raw.is_ascii() {
            return Some(Cow::Owned(raw.to_ascii_lowercase()));
        }
        // Whole-string casing preserves the context of Greek final sigma.
        // Keep the stable subset for older callers and different Unicode tables.
        if matching_unicode {
            return Some(Cow::Owned(raw.to_lowercase()));
        }
        return raw
            .chars()
            .all(|c| {
                matches!(c,
                    '\0'..='\u{024f}' | 'А'..='я' | 'Ё' | 'ё' | '가'..='힣' |
                    '\u{0300}'..='\u{036f}' | '\u{0590}'..='\u{06ff}' |
                    '\u{0900}'..='\u{097f}' | '\u{0e00}'..='\u{0e7f}' |
                    '\u{3400}'..='\u{4dbf}' | '\u{f900}'..='\u{faff}' |
                    '\u{1100}'..='\u{11ff}' | '\u{3130}'..='\u{318f}' |
                    '\u{a960}'..='\u{a97f}' | '\u{d7b0}'..='\u{d7ff}' |
                    '぀'..='ヿ' | '一'..='鿿' | '\u{2000}'..='\u{206f}' |
                    '\u{2190}'..='\u{23ff}' | '\u{2500}'..='\u{27bf}' |
                    '\u{fe00}'..='\u{fe0f}' | '\u{1f300}'..='\u{1faff}' |
                    '\u{3000}'..='\u{303f}' | '\u{ff01}'..='\u{ff5e}'
                )
            })
            .then(|| Cow::Owned(raw.to_lowercase()));
    }
    if let Some(raw) = field.get("latin1") {
        let raw = raw.as_str()?;
        return (field.as_object()?.len() == 1
            && raw
                .chars()
                .all(|c| matches!(c, '\0'..='ÿ' | '가'..='힣' | '぀'..='ヿ' | '一'..='鿿')))
        .then(|| Cow::Owned(raw.to_lowercase()));
    }
    if let Some(raw) = field.get("hangul").or_else(|| field.get("cjk")) {
        let raw = raw.as_str()?;
        // Hangul syllables, kana and unified ideographs are uncased, so only ASCII letters need folding.
        return (field.as_object()?.len() == 1
            && raw
                .chars()
                .all(|c| c.is_ascii() || matches!(c, '가'..='힣' | '぀'..='ヿ' | '一'..='鿿')))
        .then(|| Cow::Owned(raw.to_ascii_lowercase()));
    }
    let raw = field.get("ascii")?.as_str()?;
    (field.as_object()?.len() == 1 && raw.is_ascii()).then(|| Cow::Owned(raw.to_ascii_lowercase()))
}

pub(crate) struct OfflineScore<'a> {
    groups: [(Vec<&'a str>, i64); 2],
    matching_unicode: bool,
    pooled: Option<Vec<i64>>,
}

impl<'a> OfflineScore<'a> {
    pub(crate) fn prepare(payload: &'a Value) -> Option<Self> {
        let (major, minor, patch) = char::UNICODE_VERSION;
        let matching_unicode = payload
            .get("unicode_version")
            .and_then(Value::as_str)
            .is_some_and(|version| version == format!("{major}.{minor}.{patch}"));
        let mut scorer = Self {
            groups: [terms(payload, "raw")?, terms(payload, "expanded")?],
            matching_unicode,
            pooled: None,
        };
        if let Some(pool) = payload.get("field_pool") {
            // The caller lowercases each whole field before interning it.
            // Match terms once per distinct string, independent of its column.
            scorer.pooled = Some(scorer.pool_scores(pool.as_array()?, payload)?);
        } else if payload.get("field_words").is_some()
            || payload.get("field_chunks").is_some()
            || payload.get("field_alphabet").is_some()
        {
            return None;
        }
        Some(scorer)
    }

    fn pool_scores(&self, pool: &[Value], payload: &Value) -> Option<Vec<i64>> {
        if let Some(alphabet) = payload.get("field_alphabet") {
            if payload.get("field_words").is_some() || payload.get("field_chunks").is_some() {
                return None;
            }
            return scalars::scores(alphabet.as_str()?, pool, |text| {
                self.weighted(0, &[(text, 1)])
            });
        }
        let (table, separator) = match (payload.get("field_words"), payload.get("field_chunks")) {
            (Some(words), None) => (words, " "),
            (None, Some(chunks)) => (chunks, ""),
            (Some(_), Some(_)) => return None,
            (None, None) => {
                return pool
                    .iter()
                    .map(|field| self.weighted(0, &[(field.as_str()?, 1)]))
                    .collect();
            }
        };
        let pieces = table
            .as_array()?
            .iter()
            .map(|part| {
                part.as_str().filter(|s| {
                    if separator.is_empty() {
                        !s.is_empty()
                    } else {
                        !s.contains(' ')
                    }
                })
            })
            .collect::<Option<Vec<_>>>()?;
        if pieces.is_empty() || pool.is_empty() {
            return None;
        }
        // At most four UTF-8 bytes per scalar in the caller's 256 Ki character
        // batch. Charge repeated pieces and any implicit spaces before appending.
        let mut remaining: usize = 4 * 256 * 1024;
        let mut field = String::new();
        let mut scores = Vec::with_capacity(pool.len());
        for parts in pool {
            let parts = parts.as_array()?;
            if !separator.is_empty() {
                remaining = remaining.checked_sub(parts.len().checked_sub(1)?)?;
            }
            field.clear();
            for (i, slot) in parts.iter().enumerate() {
                let piece = pieces.get(usize::try_from(slot.as_u64()?).ok()?)?;
                remaining = remaining.checked_sub(piece.len())?;
                if i > 0 {
                    field.push_str(separator);
                }
                field.push_str(piece);
            }
            // Terms can straddle pieces and count only once per field.
            scores.push(self.weighted(0, &[(&field, 1)])?);
        }
        Some(scores)
    }

    pub(crate) fn batch(payload: &'a Value) -> Option<Value> {
        let scorer = Self::prepare(payload)?;
        let partial = match payload.get("allow_partial") {
            None => false,
            Some(flag) => flag.as_bool()?,
        };
        let columns = match payload.get("partial_fields") {
            None => false,
            Some(flag) => flag.as_bool()?,
        };
        payload
            .get("rows")?
            .as_array()?
            .iter()
            .map(|row| {
                let [boost, fields] = row.as_array()?.as_slice() else {
                    return None;
                };
                let fields: &[Value; 4] = fields.as_array()?.as_slice().try_into().ok()?;
                let boost = boost.as_i64()?;
                if let Some(score) = scorer.score(boost, fields) {
                    return Some(Value::from(score));
                }
                // Only well-formed raw fields may defer a single row for
                // unsupported casing or checked arithmetic.
                if scorer.pooled.is_some() {
                    return None;
                }
                for field in fields {
                    if field.as_object()?.len() != 1 || !field.get("raw")?.is_string() {
                        return None;
                    }
                }
                if columns {
                    if let Some((score, pending)) = scorer.partial_score(boost, fields) {
                        return Some(json!({"score":score, "pending":pending}));
                    }
                }
                partial.then_some(Value::Null)
            })
            .collect::<Option<Vec<_>>>()
            .map(Value::Array)
    }

    fn description_scores(&self, table: &Value) -> Option<Vec<Option<i64>>> {
        // Moving this contribution before the other columns preserves
        // checked sums only for nonnegative weights and nonempty terms.
        let alphabet = table.get("alphabet");
        if table.as_object()?.len() != 2 + usize::from(alphabet.is_some())
            || self.pooled.is_some()
            || self
                .groups
                .iter()
                .any(|(terms, weight)| *weight < 0 || terms.contains(&""))
        {
            return None;
        }
        let descriptions = table.get("descriptions")?.as_array()?;
        let points = |raw: &str| {
            let field = json!({"raw":raw});
            match normalized(&field, self.matching_unicode) {
                Some(text) => Some(Some(self.weighted(0, &[(&text, DESCRIPTION_POINTS)])?)),
                None => Some(None), // preserve Python whole-string casing for this column
            }
        };
        if let Some(alphabet) = alphabet {
            return scalars::scores(alphabet.as_str()?, descriptions, points);
        }
        descriptions.iter().map(|v| points(v.as_str()?)).collect()
    }

    pub(crate) fn score_rows(
        scoring: &'a Value,
        mut rows: Vec<Value>,
        requested: usize,
    ) -> Option<Value> {
        let scorer = Self::prepare(scoring)?;
        let partial = match scoring.get("partial_fields") {
            None => false,
            Some(value) => value.as_bool()?,
        };
        let table = scoring.get("metadata")?;
        let (metadata, descriptions) = if table.is_object() {
            (
                table.get("rows")?.as_array()?,
                Some(scorer.description_scores(table)?),
            )
        } else {
            (table.as_array()?, None)
        };
        if metadata.len() != requested || rows.is_empty() || rows.len() > requested {
            return None;
        }
        for (row, meta) in rows.iter_mut().zip(metadata) {
            let [description, boost] = meta.as_array()?.as_slice() else {
                return None;
            };
            let boost = boost.as_i64()?;
            let (description, boost, pending) = if let Some(scores) = &descriptions {
                let slot = usize::try_from(description.as_u64()?).ok()?;
                match scores.get(slot)? {
                    Some(points) => ("", boost.checked_add(*points)?, false),
                    None => ("", boost, true),
                }
            } else {
                (description.as_str()?, boost, false)
            };
            if row.is_null() {
                continue;
            }
            let [title, headings, body] = row.as_array()?.as_slice() else {
                return None;
            };
            // Retain the original fields for Python when Unicode or arithmetic declines.
            let fields = [
                json!({"raw": description}),
                json!({"raw": title}),
                json!({"raw": headings}),
                json!({"raw": body}),
            ];
            if pending && !partial {
                continue;
            }
            if let Some(score) = scorer.score(boost, &fields) {
                if pending {
                    *row = json!({"title":title,"score":score,"pending":[true,false,null,null]});
                    continue;
                }
                *row = json!([title, score]);
            } else if partial {
                if let Some(mut remainder) = scorer.partial_row(boost, &fields) {
                    if pending {
                        remainder["pending"][0] = Value::Bool(true);
                    }
                    *row = remainder;
                }
            }
        }
        if rows.len() < requested {
            return Some(json!({"scored": rows, "consumed": rows.len()}));
        }
        Some(json!({"scored": rows}))
    }

    fn partial_score(&self, boost: i64, fields: &[Value; 4]) -> Option<(i64, [bool; 4])> {
        // Masking resolved columns with "" on replay is exact only when
        // no term can match an empty string. Keep full rollback on overflow.
        if self.pooled.is_some() || self.groups.iter().any(|(terms, _)| terms.contains(&"")) {
            return None;
        }
        let mut pending = [false; 4];
        let mut resolved = Vec::with_capacity(4);
        for (i, field) in fields.iter().enumerate() {
            field.get("raw")?.as_str()?;
            match normalized(field, self.matching_unicode) {
                Some(text) => resolved.push(Value::String(text.into_owned())),
                None => {
                    pending[i] = true;
                    resolved.push(Value::String(String::new()));
                }
            }
        }
        if !pending.contains(&true) {
            return None;
        }
        Some((self.score(boost, &resolved)?, pending))
    }

    fn partial_row(&self, boost: i64, fields: &[Value; 4]) -> Option<Value> {
        let (score, pending) = self.partial_score(boost, fields)?;
        let remainder = |i: usize| pending[i].then(|| &fields[i]["raw"]);
        Some(json!({
            "title": fields[1]["raw"], "score": score,
            "pending": [pending[0], pending[1], remainder(2), remainder(3)]
        }))
    }

    pub(crate) fn pooled_description(&self, slot: &Value) -> Option<i64> {
        // The shared Markdown score already includes an empty description.
        if self.groups.iter().any(|(terms, _)| terms.contains(&"")) {
            return None;
        }
        let index = usize::try_from(slot.as_u64()?).ok()?;
        self.pooled
            .as_ref()?
            .get(index)?
            .checked_mul(DESCRIPTION_POINTS)
    }

    pub(crate) fn score(&self, score: i64, fields: &[Value]) -> Option<i64> {
        let [description, title, headings, body] = fields else {
            return None;
        };
        let points = [DESCRIPTION_POINTS, 3, 2, 1];
        if let Some(scores) = &self.pooled {
            return fields
                .iter()
                .zip(points)
                .try_fold(score, |sum, (field, weight)| {
                    let index = usize::try_from(field.as_u64()?).ok()?;
                    sum.checked_add(scores.get(index)?.checked_mul(weight)?)
                });
        }
        self.weighted(
            score,
            &[
                (&normalized(description, self.matching_unicode)?, points[0]),
                (&normalized(title, self.matching_unicode)?, points[1]),
                (&normalized(headings, self.matching_unicode)?, points[2]),
                (&normalized(body, self.matching_unicode)?, points[3]),
            ],
        )
    }

    fn weighted(&self, mut score: i64, fields: &[(&str, i64)]) -> Option<i64> {
        for (terms, weight) in &self.groups {
            for term in terms {
                for (field, points) in fields {
                    if field.contains(*term) {
                        score = score.checked_add(weight.checked_mul(*points)?)?;
                    }
                }
            }
        }
        Some(score)
    }
}

fn terms<'a>(payload: &'a Value, key: &str) -> Option<(Vec<&'a str>, i64)> {
    let [words, weight] = payload.get(key)?.as_array()?.as_slice() else {
        return None;
    };
    let words = words
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<_>>()?;
    Some((words, weight.as_i64()?))
}

#[test]
fn scalar_descriptions_share_prefix_scoring_and_legacy_casing_recovery() {
    let mut query = json!({"raw":[["x","ος"],2],"expanded":[["한😀"],1],"partial_fields":true,
        "unicode_version":"0.0.0","metadata":[["X한😀",-2],["ΟΣ",1],["X한😀",5]]});
    let rows = [
        json!(["A", "", ""]),
        json!(["X", "", ""]),
        json!(["Y", "", ""]),
    ];
    let score = |q: &Value, n: usize| OfflineScore::score_rows(q, rows[..n].to_vec(), 3);
    let mut compact = query.clone();
    compact["metadata"] = json!({"alphabet":"X한😀ΟΣ","rows":[[0,-2],[1,1],[0,5]],
        "descriptions":[{"order":"   ! \""},{"order":" # $"}]});
    for partial in [true, false] {
        compact["partial_fields"] = json!(partial);
        query["partial_fields"] = json!(partial);
        for n in 1..=3 {
            assert_eq!(score(&compact, n), Some(score(&query, n).unwrap()));
        }
    }
    for bad in [
        json!("ΟΣ"),
        json!({"order":" #"}),
        json!({"order":" $ #"}),
        json!({"order":" # $" ,"other":0}),
    ] {
        let mut invalid = compact.clone();
        invalid["metadata"]["descriptions"][1] = bad;
        assert!(score(&invalid, 1).is_none());
    }
}

#[test]
fn shared_descriptions_match_individual_rows_and_pending_columns() {
    let mut input = json!({
        "raw":[["x","ος"],2], "expanded":[["yes"],1], "partial_fields":true,
        "metadata":[["X yes",-2],["ΟΣ",1],["X yes",3],["ΟΣ",-1],["X yes",5]]
    });
    let rows = vec![
        json!(["X", "Y", "z"]),
        json!(["ΟΣ", "X", "yes"]),
        Value::Null,
        json!(["X", "", ""]),
        json!(["A", "X", ""]),
    ];
    let score =
        |query: &Value, count: usize| OfflineScore::score_rows(query, rows[..count].to_vec(), 5);
    let mut compact = input.clone();
    compact["metadata"] =
        json!({"descriptions":["X yes","ΟΣ"],"rows":[[0,-2],[1,1],[0,3],[1,-1],[0,5]]});
    for partial in [true, false] {
        compact["partial_fields"] = json!(partial);
        input["partial_fields"] = json!(partial);
        for count in 1..=5 {
            let expected = score(&input, count).unwrap();
            assert_eq!(score(&compact, count), Some(expected));
        }
    }
    for invalid in [
        json!([2, 0]),
        json!([false, 0]),
        json!([0, true]),
        json!([0, i64::MAX]),
    ] {
        let mut bad = compact.clone();
        bad["metadata"]["rows"][0] = invalid;
        assert!(score(&bad, 5).is_none());
    }
    compact["raw"][0][0] = json!("");
    assert!(score(&compact, 5).is_none());
    compact["raw"] = json!([["x"], -1]);
    assert!(score(&compact, 5).is_none());
}

#[test]
fn partial_rows_keep_supported_field_weights_and_decline_unsafe_masks() {
    let mut input = json!({
        "raw":[["x","ος"],2], "expanded":[["οσ"],1], "partial_fields":true,
        "metadata":[["X",-2],["ΟΣ",1]]
    });
    let rows = vec![json!(["ΟΣ", "X", "x"]), json!(["X", "ΟΣΑ", "ΟΣ"])];
    let score = |query: &Value| OfflineScore::score_rows(query, rows.clone(), 2);
    assert_eq!(
        score(&input),
        Some(json!({"scored":[
            {"title":"ΟΣ","score":12,"pending":[false,true,null,null]},
            {"title":"X","score":7,"pending":[true,false,"ΟΣΑ","ΟΣ"]}
        ]}))
    );
    input["partial_fields"] = json!(1);
    assert!(score(&input).is_none());
    input["partial_fields"] = json!(false);
    assert_eq!(score(&input), Some(json!({"scored":rows})));
    input["partial_fields"] = json!(true);
    input["raw"][0][0] = json!("");
    assert_eq!(score(&input), Some(json!({"scored":rows})));
    input["raw"][0][0] = json!("x");
    input["metadata"] = json!([["X", i64::MAX], ["ΟΣ", i64::MAX]]);
    assert_eq!(score(&input), Some(json!({"scored":rows})));
}

#[test]
fn chunked_fields_score_across_joins_once_and_bound_repeated_references() {
    let mut input = json!({
        "raw":[["ος","한😀한"],2], "expanded":[["😀i̇","a  b"],1],
        "field_chunks":["ο","ς","한","😀한","😀","i̇","a  ","b"],
        "field_pool":[[],[0,1],[6,7],[2,3,3,4,5]],
        "rows":[[-1,[0,1,2,3]]]
    });
    assert_eq!(OfflineScore::batch(&input), Some(json!([10])));
    let mut mixed = input.clone();
    mixed["field_words"] = json!(["x"]);
    assert!(OfflineScore::batch(&mixed).is_none());
    for invalid in [json!([true]), json!([-1]), json!([8]), json!("x")] {
        input["field_pool"][3] = invalid;
        assert!(OfflineScore::batch(&input).is_none());
    }
    input["field_chunks"] = json!(["😀".repeat(256)]);
    input["field_pool"] = json!([[], [], vec![0; 512], vec![0; 512]]);
    assert_eq!(OfflineScore::batch(&input), Some(json!([-1])));
    input["field_pool"][1] = json!([0]);
    assert!(OfflineScore::batch(&input).is_none());
    input.as_object_mut().unwrap().remove("field_pool");
    assert!(OfflineScore::batch(&input).is_none());
}

#[test]
fn word_pools_preserve_repeated_spaces_and_bound_expansion_across_fields() {
    let mut input = json!({
        "raw":[["ος","😀  한"],2],"expanded":[["😀   end "],1],
        "field_words":["","ος","한😀😀😀","end","1"],
        "field_pool":[[0],[1],[4,2,0,2,0,2,0,0,3,0]],
        "rows":[[-1,[0,1,0,2]],[0,[2,0,0,2]]]
    });
    assert_eq!(OfflineScore::batch(&input), Some(json!([8, 15])));
    for bad in [
        json!([]),
        json!([true]),
        json!([-1]),
        json!([5]),
        json!("text"),
    ] {
        input["field_pool"][2] = bad;
        assert!(OfflineScore::batch(&input).is_none());
    }
    input["field_words"] = json!(["x".repeat(1024)]);
    input["field_pool"] = json!([vec![0; 512], vec![0; 511], [0]]);
    assert!(OfflineScore::batch(&input).is_none());
    input["field_pool"] = json!([vec![0; 512], vec![0; 510], [0]]);
    assert!(OfflineScore::batch(&input).is_some());
}

#[test]
fn pooled_matches_reuse_fields_across_columns_and_validate_each_reference() {
    let mut input = json!({
        "raw": [["ος", "ος"], 2], "expanded": [["한"], 1], "allow_partial":true,
        "field_pool":["ος 한", "", "한"],
        "rows":[[-2,[0,1,2,0]], [1,[1,0,0,2]]]
    });
    let expected = Some(json!([25, 27]));
    assert_eq!(OfflineScore::batch(&input), expected);
    let mut direct = input.clone();
    direct.as_object_mut().unwrap().remove("field_pool");
    direct["rows"] = json!([
        [-2, ["ος 한", "", "한", "ος 한"]],
        [1, ["", "ος 한", "ος 한", "한"]]
    ]);
    assert_eq!(OfflineScore::batch(&direct), expected);
    for bad in [json!(-1), json!(3), json!(true), json!("0")] {
        input["rows"][1][1][2] = bad;
        assert!(OfflineScore::batch(&input).is_none());
    }
    input["rows"][1][1][2] = json!(0);
    input["rows"][1][0] = json!(i64::MAX);
    assert!(OfflineScore::batch(&input).is_none());
}

#[test]
fn partial_scores_isolate_casing_and_overflow_but_reject_bad_shapes() {
    let mut input = json!({
        "raw": [["x", "ος"], 2], "expanded": [[], 1],
        "rows": [
            [-1, [{"raw":"X"}, {"raw":""}, {"raw":""}, {"raw":""}]],
            [1, [{"raw":""}, {"raw":"ΟΣ"}, {"raw":""}, {"raw":""}]],
            [i64::MAX, [{"raw":""}, {"raw":""}, {"raw":"x"}, {"raw":""}]],
            [5, [{"raw":""}, {"raw":""}, {"raw":""}, {"raw":"X"}]]
        ]
    });
    assert!(OfflineScore::batch(&input).is_none());
    input["allow_partial"] = json!(1);
    assert!(OfflineScore::batch(&input).is_none());
    input["allow_partial"] = json!(true);
    assert_eq!(OfflineScore::batch(&input), Some(json!([7, null, null, 7])));
    let mut bad = input.clone();
    bad["rows"][1][1] = json!([]);
    assert!(OfflineScore::batch(&bad).is_none());
    input["rows"][1][1][1] = json!({"raw":"ΟΣ", "extra":1});
    assert!(OfflineScore::batch(&input).is_none());
}

#[test]
fn column_masks_keep_supported_scores_without_echoing_raw_text() {
    let mut input = json!({
        "raw":[["x","ος"],2], "expanded":[["οσ"],1], "partial_fields":true,
        "rows":[[-1,[{"raw":"X"},{"raw":"ΟΣ"},{"raw":"ΟΣΑ"},{"raw":"x"}]]]
    });
    let partial = json!({"score":9,"pending":[false,true,true,false]});
    assert_eq!(OfflineScore::batch(&input), Some(json!([partial])));
    input["allow_partial"] = json!(true);
    input["rows"].as_array_mut().unwrap().push(json!([i64::MAX,
        [{"raw":"X"},{"raw":"ΟΣ"},{"raw":""},{"raw":""}]]));
    assert_eq!(OfflineScore::batch(&input), Some(json!([partial, null])));
    input["expanded"][0] = json!([""]);
    assert_eq!(OfflineScore::batch(&input), Some(json!([null, null])));
    input["partial_fields"] = json!(1);
    assert!(OfflineScore::batch(&input).is_none());
}

#[test]
fn contextual_lowercase_requires_matching_unicode_data() {
    let (major, minor, patch) = char::UNICODE_VERSION;
    let mut input = json!({
        "raw": [["ος", "οσ"], 2], "expanded": [["ός́", "𐐨", "i̇"], 1],
        "rows": [[-3, [{"raw":"ΟΣ"}, {"raw":"ΟΣΑ"}, {"raw":"ΌΣ́"}, {"raw":"𐐀 İ"}]]],
        "metadata": [["ΟΣ", -3]]
    });
    let fields = vec![json!(["ΟΣΑ", "ΌΣ́", "𐐀 İ"])];
    for version in [json!("0.0.0"), json!(true), Value::Null] {
        input["unicode_version"] = version;
        assert!(OfflineScore::batch(&input).is_none());
        assert_eq!(
            OfflineScore::score_rows(&input, fields.clone(), 1),
            Some(json!({"scored": fields}))
        );
    }
    input["unicode_version"] = json!(format!("{major}.{minor}.{patch}"));
    assert_eq!(OfflineScore::batch(&input), Some(json!([15])));
    assert_eq!(
        OfflineScore::score_rows(&input, fields, 1),
        Some(json!({"scored": [["ΟΣΑ", 15]]}))
    );
    input["rows"][0][1][0] = json!({"raw":"ΟΣ", "ascii":"a"});
    assert!(OfflineScore::batch(&input).is_none());
}

#[test]
fn ascii_fields_and_prepared_unicode() {
    fn legacy(field: &Value) -> Option<Cow<'_, str>> {
        normalized(field, false)
    }
    let mut input = serde_json::json!({
        "rows": [[-1, [{"ascii":"ABC"}, "abc", "한", ""]]],
        "raw": [["abc"], 2], "expanded": [["한"], 1]
    });
    assert_eq!(OfflineScore::batch(&input), Some(json!([15])));
    input["rows"][0][1][0] = serde_json::json!({"hangul":"한ABC"});
    assert_eq!(legacy(&input["rows"][0][1][0]).as_deref(), Some("한abc"));
    assert_eq!(legacy(&serde_json::json!({"hangul":"한İ"})), None);
    assert_eq!(
        legacy(&serde_json::json!({"cjk":"漢あア한ABC"})).as_deref(),
        Some("漢あア한abc")
    );
    assert_eq!(
        legacy(&serde_json::json!({"latin1":"É한ß"})).as_deref(),
        Some("é한ß")
    );
    assert_eq!(
        legacy(&serde_json::json!({"raw":"İЁÉ한…Ａ→✅️🦀"})).as_deref(),
        Some("i\u{307}ёé한…ａ→✅️🦀")
    );
    input["rows"][0][1][0] = serde_json::json!({"raw":"한ㄱABCꥠퟰ"});
    assert_eq!(OfflineScore::batch(&input), Some(json!([15])));
    input["rows"][0][1][0] = serde_json::json!({"raw":"ABC Cafe\u{301} שלום عربي हिन्दी ไทย 㐀豈"});
    input["expanded"] = serde_json::json!([["cafe\u{301}", "café"], 1]);
    assert_eq!(OfflineScore::batch(&input), Some(json!([17])));
    input["rows"][0][1][0] = serde_json::json!({"raw":"ㄱΣ"});
    assert_eq!(OfflineScore::batch(&input), None);
    assert_eq!(legacy(&serde_json::json!({"raw":"ΟΣ"})), None);
    assert_eq!(legacy(&serde_json::json!({"raw":"x","ascii":"x"})), None);
    assert_eq!(legacy(&serde_json::json!({"latin1":"Σ"})), None);
    assert_eq!(legacy(&serde_json::json!({"cjk":"漢Σ"})), None);
    input["rows"][0][1][0] = serde_json::json!({"ascii":"İ"});
    assert_eq!(OfflineScore::batch(&input), None);
}
