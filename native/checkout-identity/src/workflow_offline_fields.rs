//! owner: extract Markdown fields for offline workflow query.
//! allowed imports: prepared JSON, string handling and the offline field scorer.
//! forbidden imports: filesystem, ranking, process and state writes.
//! callers/tests: WorkflowQueryProcess and test_workflow_query_text.
//! verification: frontmatter, headings and Unicode body cutoff.
use crate::workflow_offline_score::OfflineScore;
use serde_json::{json, Value};

pub(super) fn batch(payload: &Value) -> Option<Value> {
    let mut expanded = super::MAX_MESSAGE;
    let fields = payload
        .get("texts")?
        .as_array()?
        .iter()
        .map(|text| {
            let row = if let Some(source) = text.as_str() {
                extract([source])
            } else if let Some(rows) = text.get("prefix_lines") {
                if text.as_object()?.len() != 1 {
                    return None;
                }
                prefix_fields(rows.as_array()?, &mut expanded)?
            } else if let Some(blocks) = text.get("blocks") {
                if text.as_object()?.len() != 2 {
                    return None;
                }
                block_fields(blocks, text.get("sequence")?, &mut expanded)?
            } else if let Some(lines) = text.get("lines") {
                if text.as_object()?.len() != 2 {
                    return None;
                }
                let table = lines
                    .as_array()?
                    .iter()
                    .map(|line| line.as_str().filter(|s| !s.contains('\n')))
                    .collect::<Option<Vec<_>>>()?;
                if let Some(pairs) = text.get("pairs") {
                    let row = compact_fields(&table, pairs.as_str()?, 2, &mut expanded)?;
                    return Some(Value::Array(Vec::from(row.map(Value::String))));
                }
                let order = text.get("order")?;
                if let Some(codes) = order.as_str() {
                    let row = compact_fields(&table, codes, 1, &mut expanded)?;
                    return Some(Value::Array(Vec::from(row.map(Value::String))));
                }
                let order = order.as_array().filter(|entries| !entries.is_empty())?;
                // Charge every occurrence and separator across the batch.
                // Feed borrowed lines through the same Markdown state machine.
                let mut ordered = Vec::with_capacity(order.len());
                for entry in order {
                    let (index, count) = if let Some(run) = entry.as_array() {
                        let [index, repetitions] = run.as_slice() else {
                            return None;
                        };
                        let count = usize::try_from(repetitions.as_u64()?).ok()?;
                        if count < 2 {
                            return None;
                        }
                        (index, count)
                    } else {
                        (entry, 1)
                    };
                    let line = *table.get(usize::try_from(index.as_u64()?).ok()?)?;
                    let separators = count - usize::from(ordered.is_empty());
                    expanded = expanded
                        .checked_sub(separators)?
                        .checked_sub(line.len().checked_mul(count)?)?;
                    ordered.push((line, count));
                }
                extract(
                    ordered
                        .into_iter()
                        .flat_map(|(line, count)| std::iter::repeat(line).take(count)),
                )
            } else {
                let parts = text.get("segments")?.as_array()?;
                if text.as_object()?.len() != 1 || parts.is_empty() {
                    return None;
                }
                let segments = parts
                    .iter()
                    .map(Value::as_str)
                    .collect::<Option<Vec<_>>>()?;
                extract(segments)
            };
            Some(Value::Array(Vec::from(row.map(Value::String))))
        })
        .collect::<Option<Vec<_>>>()?;
    let count = fields.len();
    match payload.get("scoring") {
        Some(scoring) => OfflineScore::score_rows(scoring, fields, count),
        None => {
            let mut reply = json!({});
            reply["fields"] = Value::Array(fields);
            Some(reply)
        }
    }
}

fn prefix_fields(rows: &[Value], remaining: &mut usize) -> Option<[String; 3]> {
    // Charge the complete document, even if extraction will discard its
    // body. A prefix can only refer to the immediately preceding line.
    *remaining = remaining.checked_sub(rows.len().checked_sub(1)?)?;
    let mut line = String::new();
    let mut text = String::new();
    for (i, row) in rows.iter().enumerate() {
        let [width, suffix] = row.as_array()?.as_slice() else {
            return None;
        };
        let width = usize::try_from(width.as_u64()?).ok()?;
        let suffix = suffix.as_str().filter(|s| !s.contains('\n'))?;
        let bytes = if width == 0 {
            0
        } else {
            let (offset, ch) = line.char_indices().nth(width - 1)?;
            offset + ch.len_utf8()
        };
        *remaining = remaining.checked_sub(bytes)?.checked_sub(suffix.len())?;
        line.truncate(bytes);
        line.push_str(suffix);
        if i != 0 {
            text.push('\n');
        }
        text.push_str(&line);
    }
    Some(extract([text.as_str()]))
}

fn block_fields(blocks: &Value, sequence: &Value, remaining: &mut usize) -> Option<[String; 3]> {
    let table = blocks.as_array()?;
    let order = sequence.as_array()?;
    // Validate the entire borrowed sequence before extraction. Charge
    // internal line breaks as bytes and one separator between blocks.
    *remaining = remaining.checked_sub(order.len().checked_sub(1)?)?;
    let mut used = 0;
    let mut segments = Vec::with_capacity(order.len());
    for slot in order {
        let i = usize::try_from(slot.as_u64()?).ok()?;
        if i > used {
            return None;
        }
        let block = table.get(i)?.as_str()?;
        used += usize::from(i == used);
        *remaining = remaining.checked_sub(block.len())?;
        segments.push(block);
    }
    (used == table.len()).then(|| extract(segments))
}

fn compact_fields(
    table: &[&str],
    codes: &str,
    width: usize,
    remaining: &mut usize,
) -> Option<[String; 3]> {
    // Printable ASCII ordinals use the same byte budget as flat indices
    // and runs. Check every occurrence, including rows beyond the body cap.
    if !matches!(width, 1 | 2)
        || table.len() > 95usize.pow(width as u32)
        || codes.len() % width != 0
        || !codes.bytes().all(|b| (b' '..=b'~').contains(&b))
    {
        return None;
    }
    let slots = codes.as_bytes().chunks_exact(width).map(|digits| {
        digits
            .iter()
            .fold(0usize, |i, &byte| i * 95 + usize::from(byte - b' '))
    });
    *remaining = remaining.checked_sub(slots.len().checked_sub(1)?)?;
    let mut used = 0;
    for slot in slots.clone() {
        if width == 2 && slot > used {
            return None;
        }
        let line = table.get(slot)?;
        used += usize::from(slot == used);
        *remaining = remaining.checked_sub(line.len())?;
    }
    if width == 2 && used != table.len() {
        return None;
    }
    Some(extract(slots.map(|slot| table[slot])))
}

fn extract<'a>(segments: impl IntoIterator<Item = &'a str>) -> [String; 3] {
    let mut title = "";
    let mut headings = Vec::new();
    let mut body = String::new();
    let mut remaining = 2000;
    let mut first_body = true;
    let mut frontmatter = false;
    // A boundary resumes at the start of a line. Keep the same title,
    // frontmatter state and body budget throughout all retained spans.
    let lines = segments.into_iter().flat_map(|part| part.split('\n'));
    for (index, line) in lines.enumerate() {
        if index == 0 && strip(line) == "---" {
            frontmatter = true;
        } else if frontmatter {
            frontmatter = strip(line) != "---";
        } else if title.is_empty() && line.starts_with("# ") {
            title = strip(&line[2..]);
        } else if line.starts_with("## ") || line.starts_with("### ") {
            headings.push(strip(line.trim_start_matches('#')));
        } else if remaining > 0 {
            // Count separators for empty lines too. Later headings still
            // participate even after the body prefix has filled.
            if !first_body {
                body.push(' ');
                remaining -= 1;
            }
            first_body = false;
            for ch in line.chars().take(remaining) {
                body.push(ch);
                remaining -= 1;
            }
        }
    }
    [title.to_owned(), headings.join(" "), body]
}

fn strip(text: &str) -> &str {
    text.trim_matches(|c: char| c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}'))
}

#[cfg(test)]
mod tests {
    use super::extract;
    use serde_json::json;

    #[test]
    fn prefix_lines_count_scalars_preserve_blank_rows_and_charge_all_bytes() {
        let doc = json!({"prefix_lines":[[0,"---"],[0,"# hidden"],[0,"---"],[0,""],
            [0,"## 한😀1"],[5,"2"],[0,"# Last"],[6,""],[0,""]]});
        assert_eq!(
            super::batch(&json!({"texts":[doc]})),
            Some(json!({"fields":[["Last","한😀1 한😀2"," # Last "]]}))
        );
        for bad in [
            json!([]),
            json!([[1, "a"]]),
            json!([[false, "b"]]),
            json!([[0, "x\ny"]]),
            json!([[0, "한"], [2, ""]]),
            json!([[0, "x"], [-1, ""]]),
            json!([[0, "a", 1]]),
        ] {
            assert!(super::batch(&json!({"texts":[{"prefix_lines":bad}]})).is_none());
        }
        let half = json!({"prefix_lines":[[0,"한".repeat(87381)],[87381,"x"]]});
        let extra = json!({"prefix_lines":[[0,"a"]]});
        assert!(super::batch(&json!({"texts":[half,half]})).is_some());
        assert!(super::batch(&json!({"texts":[half,half,extra]})).is_none());
    }

    #[test]
    fn ordered_blocks_share_markdown_state_and_charge_each_occurrence() {
        let doc = json!({"blocks":["---\n# skip","---\n\n## A","### B\n## C","# X\n# X\n"],
                         "sequence":[0,1,2,2,3]});
        assert_eq!(
            super::batch(&json!({"texts":[doc]})),
            Some(json!({"fields":[["X","A B C B C"," # X "]]}))
        );
        for bad in [
            json!([]),
            json!([1, 0, 2, 3]),
            json!([0, 1, 2]),
            json!([0, 1, 2, true]),
            json!([0, 1, 2, 3, 4]),
            json!([0, 1, 2, -1]),
        ] {
            let mut broken = doc.clone();
            broken["sequence"] = bad;
            assert!(super::batch(&json!({"texts":[broken]})).is_none());
        }
        let mut mixed = doc;
        mixed["order"] = json!([0]);
        assert!(super::batch(&json!({"texts":[mixed]})).is_none());
        let half = json!({"blocks":["한".repeat(43690) + "x",""],"sequence":[0,0,0,0,1]});
        let lines = json!({"lines":["한",""],"order":[[0,131072],1]});
        assert!(super::batch(&json!({"texts":[half,lines]})).is_some());
        let extra = json!({"blocks":[""],"sequence":[0,0]});
        assert!(super::batch(&json!({"texts":[lines,half,extra]})).is_none());
    }

    #[test]
    fn paired_ordinals_validate_both_digits_and_charge_the_whole_batch() {
        let mut lines: Vec<_> = (0..96).map(|i| format!("## h{i}")).collect();
        lines.push("# Last".into());
        let headings = (0..96)
            .map(|i| format!("h{i}"))
            .collect::<Vec<_>>()
            .join(" ");
        let codes: String = (b' '..=b'~').flat_map(|c| [' ', char::from(c)]).collect();
        let mut doc = json!({"lines":lines, "pairs":format!("{codes}! !!")});
        assert_eq!(
            super::batch(&json!({"texts":[doc]})),
            Some(json!({"fields":[["Last",headings,""]]}))
        );
        for invalid in ["", " !", "  ", "   ! ", "\u{1f} ", " \u{7f}", "한 "] {
            doc["pairs"] = json!(invalid);
            assert!(super::batch(&json!({"texts":[doc]})).is_none());
        }
        let half = json!({"lines":["한",""],"pairs":format!("{} !","  ".repeat(131072))});
        let runs = json!({"lines":["한",""],"order":[[0,131072],1]});
        assert!(super::batch(&json!({"texts":[half,runs]})).is_some());
        let extra = json!({"lines":[""],"pairs":"    "});
        assert!(super::batch(&json!({"texts":[runs,half,extra]})).is_none());
    }

    #[test]
    fn compact_order_preserves_state_and_shares_the_expansion_budget_with_runs() {
        let mut doc = json!({
            "lines":["---","# hidden","## A","### B","# Last","body",""],
            "order":" ! \"#\"#$$%&"
        });
        assert_eq!(
            super::batch(&json!({"texts":[doc]})),
            Some(json!({"fields":[["Last","A B A B","# Last body "]]}))
        );
        for invalid in ["", "\u{1f}", "'", "한", "\u{7f}"] {
            doc["order"] = json!(invalid);
            assert!(super::batch(&json!({"texts":[doc]})).is_none());
        }
        let half = json!({"lines":["한",""], "order":format!("{}!", " ".repeat(131072))});
        let runs = json!({"lines":["한",""], "order":[[0,131072],1]});
        assert!(super::batch(&json!({"texts":[half,runs]})).is_some());
        let extra = json!({"lines":[""],"order":"  "});
        assert!(super::batch(&json!({"texts":[runs,half,extra]})).is_none());
    }

    #[test]
    fn runs_charge_separators_and_preserve_markdown_state_across_boundaries() {
        let mut doc = json!({
            "lines":["---","# hidden","## Alpha","# Last","body",""],
            "order":[0,[1,3],0,[2,3],[3,2],4,5]
        });
        assert_eq!(
            super::batch(&json!({"texts":[doc]})),
            Some(json!({"fields":[["Last","Alpha Alpha Alpha","# Last body "]]}))
        );
        for bad in [
            json!([]),
            json!([0]),
            json!([0, 2, 3]),
            json!([0, true]),
            json!([0, 1]),
            json!([0, 0]),
            json!([0, -1]),
            json!([6, 2]),
            json!([true, 2]),
            json!([2, u64::MAX]),
        ] {
            doc["order"] = json!([bad]);
            assert!(super::batch(&json!({"texts":[doc]})).is_none());
        }
        let half = json!({"lines":["한",""], "order":[[0,131072],1]});
        assert!(super::batch(&json!({"texts":[half,half]})).is_some());
        let extra = json!({"lines":[""],"order":[[0,2]]});
        assert!(super::batch(&json!({"texts":[half,half,extra]})).is_none());
    }

    #[test]
    fn indexed_lines_preserve_occurrences_and_share_an_expansion_limit() {
        let mut doc = json!({
            "lines":["---","# hidden","","## Alpha 한","### Beta","# Last","body"],
            "order":[0,1,0,2,3,4,3,4,5,5,6,2]
        });
        assert_eq!(
            super::batch(&json!({"texts":[doc]})),
            Some(json!({"fields":[["Last","Alpha 한 Beta Alpha 한 Beta"," # Last body "]]}))
        );
        for bad in [json!([]), json!([false]), json!([-1]), json!([7])] {
            doc["order"] = bad;
            assert!(super::batch(&json!({"texts":[doc]})).is_none());
        }
        let invalid = json!({"lines":["# One\n# Two"],"order":[0]});
        assert!(super::batch(&json!({"texts":[invalid]})).is_none());
        let large = json!({"lines":["한".repeat(1024)],"order":vec![0; 180]});
        assert!(super::batch(&json!({"texts":[large]})).is_some());
        assert!(super::batch(&json!({"texts":[large, large]})).is_none());
    }

    #[test]
    fn text_batch_scores_matching_metadata_and_keeps_unsupported_fields() {
        let mut input = json!({
            "texts": ["# One\nprivate", "# Σ\nprivate"],
            "scoring": {"raw": [["one"], 2], "expanded": [["private"], 1],
                        "metadata": [["One", -3], ["", 0]]}
        });
        assert_eq!(
            super::batch(&input),
            Some(json!({"scored": [["One", 12], ["Σ", "", "private"]]}))
        );
        for invalid in [json!([]), json!([["", 0], ["", true]]), json!([["", 0]])] {
            input["scoring"]["metadata"] = invalid;
            assert!(super::batch(&input).is_none());
        }
        input.as_object_mut().unwrap().remove("scoring");
        assert_eq!(
            super::batch(&input),
            Some(json!({"fields": [["One", "", "private"], ["Σ", "", "private"]]}))
        );
    }

    #[test]
    fn offline_fields_preserve_markdown_and_character_boundaries() {
        let text = format!(
            "\u{1c}---\u{1f}\n# metadata\n---\n# \u{2003}\n# Title\n## Heading\n# Body\n{}",
            "한".repeat(2000)
        );
        let [title, headings, body] = extract([text.as_str()]);
        assert_eq!(title, "Title");
        assert_eq!(headings, "Heading");
        assert_eq!(body, format!("# Body {}", "한".repeat(1993)));
        assert_eq!(extract(["---\n# hidden"]), ["", "", ""]);
        let late = format!("\n{}\n## late\n# Last", "한".repeat(2000));
        let [title, headings, body] = extract([late.as_str()]);
        assert_eq!((title.as_str(), headings.as_str()), ("Last", "late"));
        assert_eq!(body, format!(" {}", "한".repeat(1999)));
    }
}
