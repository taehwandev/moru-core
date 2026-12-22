//! owner: projection, pairing and selector coverage of admitted verification evidence.
//! allowed imports: JSON, SHA-256, standard collections, selector letters and active verification batch planning.
//! forbidden imports: filesystem, authority checks and process execution.
//! callers/tests: completion probe and verification receipt selection fixtures.
//! verification: ordered coverage, interrupted runs and later failure overlap.
use crate::next_verification::VerificationSelectors;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};

#[path = "verification_pass_sets.rs"]
mod pass_sets;
#[path = "verification_timeline.rs"]
mod timeline;

pub(super) struct VerificationCoverage;

impl VerificationCoverage {
    pub(super) fn project_fact(payload: &Value) -> Option<Value> {
        let fields = payload.as_object()?;
        let data = fields.get("data")?;
        let snapshot = fields.get("snapshot_json")?;
        let digest = Sha256::digest(snapshot.as_str()?.as_bytes());
        let mut fact = serde_json::Map::new();
        for (key, value) in fields {
            if !matches!(key.as_str(), "data" | "snapshot_json" | "required") {
                fact.insert(key.clone(), value.clone());
            }
        }
        fact.insert("id".into(), json!(data["id"].as_str()?));
        fact.insert("exit_code".into(), data["exit_code"].clone());
        fact.insert(
            "tests_run".into(),
            data.get("tests_run").cloned().unwrap_or_else(|| json!(0)),
        );
        fact.insert("inputs_sha256".into(), json!(format!("{digest:x}")));
        if let Some(required) = fields.get("required") {
            let (ids_key, labels_key) = if fact.get("successful")?.as_bool()? {
                ("passed_ids", "passed_selectors")
            } else {
                ("failed_ids", "failed_selectors")
            };
            let ids = fact.get(ids_key)?.as_array()?;
            let labels = fact.get(labels_key)?.as_array()?;
            let ids = ids
                .iter()
                .chain(labels)
                .map(Value::as_str)
                .collect::<Option<Vec<_>>>()?;
            let chosen: HashSet<_> = strings(fact.get("selectors")?)?.into_iter().collect();
            let required = strings(required)?;
            let indexed = (required.len() > 3)
                .then(|| first_positions(&required.iter().copied().collect(), ids.iter().copied()));
            let matches: Vec<_> = required
                .into_iter()
                .map(|selector| {
                    if !in_scope(selector, &chosen) {
                        return None;
                    }
                    match &indexed {
                        Some(hits) => hits.get(selector).copied(),
                        None => ids.iter().position(|item| covers(item, selector)),
                    }
                })
                .collect();
            fact.insert("matches".into(), json!(matches));
        }
        Some(Value::Object(fact))
    }

    pub(super) fn pair_timeline(payload: &Value) -> Option<Value> {
        let (facts, failures) = match (
            payload.get("facts"),
            payload.get("timeline"),
            payload.get("failure_sets"),
        ) {
            (Some(rows), None, None) => {
                let rows = rows.as_array()?;
                if rows.iter().any(|r| r.get("failure_set").is_some()) {
                    return None;
                }
                (rows.as_slice(), None)
            }
            (None, Some(rows), Some(sets)) if payload.get("target").is_some() => {
                let rows = rows.as_array()?;
                (
                    rows.as_slice(),
                    Some(timeline::validate(rows, sets, false)?),
                )
            }
            _ => return None,
        };
        let (positions, terminals) = Self::paired_positions(facts)?;
        if let Some(target) = payload.get("target") {
            let selectors = strings(&target["selectors"])?;
            let directory = target["test_directory"].as_str()?;
            let mut index = None;
            let mut checked = HashSet::new();
            for &pos in &positions {
                let fact = &facts[pos];
                if fact.is_null() {
                    return Some(json!({"invalidated_by": pos}));
                }
                if fact["successful"].as_bool()? || fact["test_directory"].as_str()? != directory {
                    continue;
                }
                let affected = if let Some(sets) = &failures {
                    let slot = usize::try_from(fact["failure_set"].as_u64()?).ok()?;
                    // Pair and filter by directory before sharing overlap work.
                    // An earlier match would already have returned its witness.
                    if !checked.insert(slot) {
                        continue;
                    }
                    let (failure, ids) = sets.get(slot)?;
                    resolved_selectors(failure, strings(&failure["selectors"])?, ids)?
                } else {
                    affected_selectors(fact, strings(&fact["selectors"])?)?
                };
                // Single tests and narrow batches only need one witness, not a set of hits.
                let overlaps = if selectors.len() <= 4 || affected.len() <= 4 {
                    direct_overlap(&selectors, &affected)
                } else {
                    let wanted = index.get_or_insert_with(|| selectors.iter().copied().collect());
                    indexed_overlap(wanted, &affected)
                };
                if overlaps {
                    return Some(json!({"invalidated_by": pos}));
                }
            }
        }
        let mut result = json!({"positions": positions});
        if payload["include_terminals"] == true {
            if let Some(indices) = terminals {
                result["terminals"] = json!(indices);
            }
        }
        Some(result)
    }

    fn paired_positions(facts: &[Value]) -> Option<(Vec<usize>, Option<Vec<usize>>)> {
        let mut completed = HashMap::new();
        let mut terminals = Some(Vec::new());
        let mut positions = Vec::new();
        let mut remaining = 8 * 1024 * 1024usize; // admitted ledger bytes
                                                  // Python admits rows in reverse ledger order. A null is an invalidation.
        for (position, fact) in facts.iter().enumerate() {
            if !fact.is_null() {
                let pattern = match (fact.get("pattern"), fact.get("pattern_from")) {
                    (Some(text), None) => text.as_str()?,
                    (None, Some(index)) => {
                        let prior = usize::try_from(index.as_u64()?).ok()?;
                        let literal = facts[..position].get(prior)?.get("pattern")?.as_str()?;
                        remaining = remaining.checked_sub(literal.len())?;
                        literal
                    }
                    _ => return None,
                };
                let key = (
                    fact["id"].as_str()?,
                    fact["inputs_sha256"].as_str()?,
                    fact["test_directory"].as_str()?,
                    pattern,
                );
                if !fact["pending"].as_bool()? {
                    completed.insert(key, position);
                } else if let Some(&terminal) = completed.get(&key) {
                    if let Some(indices) = &mut terminals {
                        indices.push(terminal);
                    }
                    continue;
                } else {
                    // An interrupted run needs the reference absence check.
                    terminals = None;
                }
            }
            positions.push(position);
        }
        positions.reverse();
        Some((positions, terminals))
    }

    fn history(payload: &Value) -> Option<&[Value]> {
        match (
            payload.get("facts"),
            payload.get("indexed_facts"),
            payload.get("pass_sets"),
        ) {
            (Some(rows), None, None) | (None, Some(rows), Some(_)) => Some(rows.as_array()?),
            _ => None,
        }
    }

    pub(super) fn selection(payload: &Value) -> Option<Value> {
        let facts = Self::history(payload)?;
        // Only coverage discards history at a reset. Keep full pairing for
        // timeline consumers that must explain earlier invalidations.
        let end = facts.iter().position(Value::is_null).unwrap_or(facts.len());
        let (positions, terminals) = Self::paired_positions(&facts[..end])?;
        let mut result = Self::coverage(payload, positions.into_iter().map(|pos| &facts[pos]))?;
        if payload["include_terminals"] == true {
            if let Some(indices) = terminals {
                result["terminals"] = json!(indices);
            }
        }
        Some(result)
    }

    pub(super) fn collect(payload: &Value) -> Option<Value> {
        let facts = Self::history(payload)?;
        let start = facts.iter().rposition(Value::is_null).map_or(0, |i| i + 1);
        Self::coverage(payload, facts[start..].iter())
    }

    fn pending_plan(
        payload: &Value,
        selectors: &[&str],
        positions: &HashMap<&str, usize>,
    ) -> Option<Value> {
        let batch = payload.get("batch")?;
        batch.get("commands")?;
        super::active_verify_batch::pending::plan(
            batch,
            selectors.iter().copied().map(Some),
            |label| positions.contains_key(label),
        )
    }

    // Build one membership index per distinct invocation scope. Scope and
    // observation slots are independent, including across directory changes.
    fn successful_scopes(payload: &Value) -> Option<Vec<HashSet<&str>>> {
        let Some(table) = payload.get("selector_sets") else {
            return Some(Vec::new());
        };
        let sets = table.as_array()?;
        let facts = payload.get("indexed_facts")?.as_array()?;
        let mut used = HashSet::new();
        for row in facts.iter().filter(|row| !row.is_null()) {
            let slot = row.get("selector_set");
            if row.get("successful")?.as_bool()? {
                let index = usize::try_from(slot?.as_u64()?).ok()?;
                if index >= sets.len() || row.get("selectors").is_some() {
                    return None;
                }
                used.insert(index);
            } else if slot.is_some() {
                return None;
            }
        }
        if used.is_empty() || used.len() != sets.len() {
            return None;
        }
        sets.iter()
            .map(|set| Some(strings(set)?.into_iter().collect()))
            .collect()
    }

    // Share only the immutable affected selectors. Each occurrence
    // must revoke the witnesses live at its own position.
    fn failed_scopes(payload: &Value) -> Option<Vec<Vec<&str>>> {
        let Some(sets) = payload.get("failure_sets") else {
            return Some(Vec::new());
        };
        timeline::validate(payload.get("indexed_facts")?.as_array()?, sets, true)?
            .into_iter()
            .map(|(row, ids)| resolved_selectors(row, strings(&row["selectors"])?, &ids))
            .collect()
    }

    fn coverage<'a>(payload: &'a Value, facts: impl Iterator<Item = &'a Value>) -> Option<Value> {
        let selectors = strings(&payload["selectors"])?;
        let directory = payload["test_directory"].as_str()?;
        let wanted: HashSet<_> = selectors.iter().copied().collect();
        let shared = pass_sets::hits(payload, &wanted)?;
        let scopes = Self::successful_scopes(payload)?;
        let failures = Self::failed_scopes(payload)?;
        let mut covered: Vec<(&str, &str)> = Vec::new();
        let mut positions: HashMap<&str, usize> = HashMap::new();
        for fact in facts {
            if fact.is_null() {
                covered.clear();
                positions.clear();
            } else if fact["test_directory"].as_str()? == directory {
                if fact["successful"].as_bool()? {
                    let id = fact["id"].as_str()?;
                    let local;
                    let hits = if let Some(slot) = fact.get("pass_set") {
                        shared.get(usize::try_from(slot.as_u64()?).ok()?)?
                    } else {
                        let passed = strings(&fact["passed_ids"])?;
                        let labels = strings(&fact["passed_selectors"])?;
                        local = successful_labels(&wanted, passed.into_iter().chain(labels));
                        &local
                    };
                    let chosen;
                    let requested = if let Some(slot) = fact.get("selector_set") {
                        scopes.get(usize::try_from(slot.as_u64()?).ok()?)?
                    } else {
                        let labels = strings(&fact["selectors"])?;
                        if hits.is_empty() {
                            continue;
                        }
                        chosen = labels.into_iter().collect();
                        &chosen
                    };
                    if hits.is_empty() {
                        continue;
                    }
                    // Only multiple distinct hits need selector order. Use the
                    // original selector slice for a singleton, even for loader IDs.
                    let candidates = if hits.len() == 1 {
                        std::slice::from_ref(wanted.get(*hits.iter().next()?)?)
                    } else {
                        selectors.as_slice()
                    };
                    for selector in candidates.iter().copied().filter(|selector| {
                        hits.contains(*selector) && in_scope(selector, requested)
                    }) {
                        if let Some(&index) = positions.get(selector) {
                            covered[index].1 = id;
                        } else {
                            positions.insert(selector, covered.len());
                            covered.push((selector, id));
                        }
                    }
                } else {
                    let local;
                    let affected = if let Some(slot) = fact.get("failure_set") {
                        failures.get(usize::try_from(slot.as_u64()?).ok()?)?
                    } else {
                        local = affected_selectors(fact, strings(&fact["selectors"])?)?;
                        &local
                    };
                    // Even with no live witness, malformed evidence must still decline above.
                    if covered.is_empty() {
                        continue;
                    }
                    if affected.is_empty() {
                        covered.clear();
                    } else if covered.len() <= 4 || affected.len() <= 4 {
                        covered.retain(|(selector, _)| !direct_overlap(&[*selector], affected));
                    } else {
                        let failed = failure_labels(&wanted, affected);
                        covered.retain(|(selector, _)| !failed.contains(*selector));
                    }
                    if covered.len() != positions.len() {
                        positions.clear();
                        positions.extend(
                            covered
                                .iter()
                                .enumerate()
                                .map(|(i, &(label, _))| (label, i)),
                        );
                    }
                }
            }
        }
        let mut result = json!({"coverage": covered});
        if let Some(plan) = Self::pending_plan(payload, &selectors, &positions) {
            result["batch"] = plan;
        }
        if payload.get("include_verdict") == Some(&Value::Bool(true)) {
            let missing: Vec<_> = selectors
                .into_iter()
                .filter(|label| !positions.contains_key(*label))
                .collect();
            result["verdict"] = if missing.is_empty() {
                let mut seen = HashSet::new();
                let ids: Vec<_> = covered
                    .into_iter()
                    .map(|(_, id)| id)
                    .filter(|id| seen.insert(*id))
                    .collect();
                json!({"ok":true,"reason":"observed_verification_verified","execution_ids":ids})
            } else {
                json!({"ok":false,"reason":"missing_required_selector","missing_selectors":missing})
            };
        }
        Some(result)
    }
}

fn in_scope(label: &str, chosen: &HashSet<&str>) -> bool {
    chosen.is_empty()
        || chosen.contains(label)
        || label
            .match_indices('.')
            .any(|(i, _)| chosen.contains(&label[..i]))
}

fn visit_matches<'a>(
    wanted: &HashSet<&str>,
    ids: impl Iterator<Item = &'a str>,
    mut record: impl FnMut(&'a str, usize) -> bool,
) -> bool {
    if wanted.is_empty() {
        return false;
    }
    for (position, id) in ids.enumerate() {
        let mut complete = |label: &'a str| wanted.contains(label) && record(label, position);
        if complete(id) {
            return true;
        }
        for (index, _) in id.match_indices('.') {
            if complete(&id[..index])
                || (id[..index].ends_with("_FailedTest") && complete(&id[index + 1..]))
            {
                return true;
            }
        }
    }
    false
}

fn first_positions<'a>(
    wanted: &HashSet<&str>,
    ids: impl Iterator<Item = &'a str>,
) -> HashMap<&'a str, usize> {
    let mut hits = HashMap::new();
    visit_matches(wanted, ids, |label, position| {
        hits.entry(label).or_insert(position);
        hits.len() == wanted.len()
    });
    hits
}

fn successful_labels<'a>(
    wanted: &HashSet<&str>,
    ids: impl Iterator<Item = &'a str>,
) -> HashSet<&'a str> {
    let mut hits = HashSet::new();
    visit_matches(wanted, ids, |label, _| {
        hits.insert(label);
        hits.len() == wanted.len()
    });
    hits
}

fn direct_overlap(selectors: &[&str], affected: &[&str]) -> bool {
    selectors.is_empty()
        || affected.is_empty()
        || selectors.iter().any(|selector| {
            affected
                .iter()
                .any(|item| covers(item, selector) || descendant(selector, item))
        })
}

fn indexed_overlap(wanted: &HashSet<&str>, affected: &[&str]) -> bool {
    if wanted.is_empty()
        || affected.is_empty()
        || visit_matches(wanted, affected.iter().copied(), |_, _| true)
    {
        return true;
    }
    // A failed parent also invalidates a narrower target. Loader suffixes
    // only apply in the forward direction handled above.
    let failed = affected.iter().copied().collect();
    wanted.iter().any(|label| in_scope(label, &failed))
}

fn failure_labels<'a>(wanted: &HashSet<&'a str>, affected: &[&'a str]) -> HashSet<&'a str> {
    if affected.is_empty() {
        return wanted.clone();
    }
    let mut hits = successful_labels(wanted, affected.iter().copied());
    if hits.len() == wanted.len() {
        return hits;
    }
    let failed: HashSet<_> = affected.iter().copied().collect();
    for &selector in wanted {
        if selector
            .match_indices('.')
            .any(|(i, _)| failed.contains(&selector[..i]))
        {
            hits.insert(selector);
        }
    }
    hits
}

fn affected_selectors<'a>(fact: &'a Value, requested: Vec<&'a str>) -> Option<Vec<&'a str>> {
    resolved_selectors(fact, requested, &strings(&fact["failed_ids"])?)
}

fn resolved_selectors<'a>(
    fact: &Value,
    requested: Vec<&'a str>,
    ids: &[&'a str],
) -> Option<Vec<&'a str>> {
    let failed: Vec<_> = ids
        .iter()
        .copied()
        .map(|item| {
            item.strip_prefix("unittest.loader._FailedTest.")
                .unwrap_or(item)
        })
        .collect();
    if fact["ids_complete"].as_bool()? && !failed.is_empty() {
        for part in failed.iter().flat_map(|item| item.split('.')) {
            // Uncertain letters need Python. A known invalid component
            // makes the entire list imprecise, as in the reference.
            if !VerificationSelectors::supported_identifier(part)? {
                return Some(requested);
            }
        }
        return Some(failed);
    }
    Some(requested)
}

fn strings(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn descendant(value: &str, prefix: &str) -> bool {
    value == prefix
        || value
            .strip_prefix(prefix)
            .is_some_and(|tail| tail.starts_with('.'))
}

fn covers(value: &str, selector: &str) -> bool {
    descendant(value, selector)
        || value
            .strip_suffix(selector)
            .is_some_and(|prefix| prefix.ends_with("_FailedTest."))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn projection_excludes_private_inputs_and_preserves_witness_positions() {
        let mut payload = json!({"snapshot_json":"private", "data":{"id":"id","exit_code":0},
            "selectors":[], "successful":true, "passed_ids":["a.case"], "passed_selectors":["b"],
            "required":["b","a","b","missing"]});
        let fact = VerificationCoverage::project_fact(&payload).unwrap();
        assert_eq!(fact["matches"], json!([1, 0, 1, null]));
        for key in ["data", "snapshot_json", "required"] {
            assert!(fact.get(key).is_none());
        }
        payload["passed_selectors"] = json!(["b", false]);
        assert!(VerificationCoverage::project_fact(&payload).is_none());
    }

    #[test]
    fn precise_unicode_failures_follow_loader_and_component_rules() {
        let mut fact = json!({"ids_complete":true,"failed_ids":["unittest.loader._FailedTest.한.글","test_かな.漢字"]});
        assert_eq!(
            affected_selectors(&fact, vec!["all"]).unwrap(),
            vec!["한.글", "test_かな.漢字"]
        );
        fact["failed_ids"][1] = json!("한.3글");
        assert_eq!(affected_selectors(&fact, vec!["all"]).unwrap(), vec!["all"]);
        fact["failed_ids"][1] = json!("한.é");
        assert!(affected_selectors(&fact, vec!["all"]).is_none());
        fact["ids_complete"] = json!(false);
        assert_eq!(affected_selectors(&fact, vec!["all"]).unwrap(), vec!["all"]);
    }

    #[test]
    fn broad_timeline_stops_at_first_witness_and_checks_reverse_scope() {
        let wanted = HashSet::from(["a.b", "x", "m.n", "z", "한.글"]);
        let ids = std::iter::once("a.b.case").chain(std::iter::from_fn(|| panic!("extra id")));
        assert!(visit_matches(&wanted, ids, |_, _| true));
        for last in [
            "a.bc",
            "a",
            "loader._FailedTest.m.n",
            "한",
            "x.y",
            "missing",
        ] {
            let affected = ["aa", "bb", "cc", "dd", last];
            assert_eq!(
                indexed_overlap(&wanted, &affected),
                !failure_labels(&wanted, &affected).is_empty()
            );
        }
    }

    #[test]
    fn timeline_overlap_matches_indexed_failures_in_both_directions() {
        let affected = ["a.b", "loader._FailedTest.c.d", "y", "한.글", "x"];
        for selector in ["a", "a.b.case", "a.bc", "c.d", "c", "한", "z"] {
            let wanted = HashSet::from([selector]);
            assert_eq!(
                direct_overlap(&[selector], &affected),
                !failure_labels(&wanted, &affected).is_empty()
            );
        }
        assert!(!direct_overlap(&["a.bc", "c.d.case"], &affected));
        assert!(direct_overlap(&[], &affected));
        assert!(direct_overlap(&["a"], &[]));
    }

    #[test]
    fn indexed_failures_match_direct_ancestor_and_loader_scope() {
        let affected = ["a.b", "loader._FailedTest.c.d", "y"];
        let wanted = HashSet::from(["a", "a.b", "a.b.case", "a.c", "c", "c.d", "c.d.case", "y.z"]);
        let hits = failure_labels(&wanted, &affected);
        assert_eq!(failure_labels(&wanted, &[]), wanted);
        for label in wanted {
            assert_eq!(
                hits.contains(label),
                affected
                    .iter()
                    .any(|item| covers(item, label) || descendant(label, item))
            );
        }
    }

    #[test]
    fn indexed_success_matches_literal_prefix_and_failed_loader_suffix() {
        let ids = ["한.글.case", "loader._FailedTest.a.b", "a.b", "한"];
        let wanted = HashSet::from(["한", "한.글", "글", "a", "a.b", "b", "loader"]);
        let hits = first_positions(&wanted, ids.into_iter());
        let labels = successful_labels(&wanted, ids.into_iter());
        assert_eq!(labels, hits.keys().copied().collect::<HashSet<_>>());
        for label in wanted {
            assert_eq!(
                hits.get(label).copied(),
                ids.iter().position(|id| covers(id, label))
            );
        }
    }

    #[test]
    fn both_indexes_stop_when_all_wanted_labels_are_bound() {
        let wanted = HashSet::from(["a", "a.b"]);
        let ids = || std::iter::once("a.b.case").chain(std::iter::from_fn(|| panic!("extra scan")));
        assert_eq!(successful_labels(&wanted, ids()), wanted);
        assert_eq!(
            first_positions(&wanted, ids()),
            HashMap::from([("a", 0), ("a.b", 0)])
        );
    }

    fn observation(id: &str, selector: &str, pending: bool) -> Value {
        json!({
            "id": id, "test_directory": "tests", "inputs_sha256": "snapshot",
            "pattern": selector, "selectors": [selector], "pending": pending,
            "successful": !pending, "passed_ids": [selector], "passed_selectors": [],
            "ids_complete": false, "failed_ids": [],
        })
    }

    #[test]
    fn repeated_commands_bind_each_start_to_its_own_terminal_even_on_failure() {
        let mut failure = observation("2", "a", false);
        failure["successful"] = json!(false);
        let mut payload = json!({"include_terminals":true,"selectors":["a","a"],
            "test_directory":"tests", "facts":[failure, observation("2","a",true),
                observation("1","a",false), observation("1","a",true)]});
        let result = VerificationCoverage::selection(&payload).unwrap();
        assert_eq!(result["terminals"], json!([0, 2]));
        let timeline = VerificationCoverage::pair_timeline(&payload).unwrap();
        assert_eq!(timeline, json!({"positions":[2,0],"terminals":[0,2]}));
        assert_eq!(result["coverage"], json!([]));
        payload["facts"][1]["pattern"] = json!("other");
        let interrupted = VerificationCoverage::selection(&payload).unwrap();
        assert!(interrupted.get("terminals").is_none());
    }

    #[test]
    fn sparse_hits_preserve_scope_order_duplicates_and_validation() {
        let mut masked = observation("masked", "other", false);
        masked["passed_ids"] = json!(["b.case"]);
        let mut loader = observation("loader", "a", false);
        loader["passed_ids"] = json!(["loader._FailedTest.a", "a.case"]);
        let mut payload = json!({"selectors":["b","a","a","missing","missing"],
            "test_directory":"tests", "include_verdict":true,
            "facts":[observation("unused","outside",false), masked, loader, observation("last","b",false)]});
        let result = VerificationCoverage::collect(&payload).unwrap();
        assert_eq!(result["coverage"], json!([["a", "loader"], ["b", "last"]]));
        assert_eq!(
            result["verdict"]["missing_selectors"],
            json!(["missing", "missing"])
        );
        payload["facts"][0]["id"] = Value::Null;
        assert!(VerificationCoverage::collect(&payload).is_none());
    }

    #[test]
    fn indexed_plan_matches_standalone_after_removal_and_duplicate_selection() {
        let mut payload = json!({"selectors":["a","b","a","c"], "test_directory":"tests",
            "facts":[observation("3","a",true),observation("2","b",false),observation("1","a",false)],
            "batch":{"commands":["keep"]}});
        let standalone = super::super::active_verify_batch::plan(&json!({
            "selectors":payload["selectors"], "covered":["b"], "commands":["keep"]}))
        .unwrap();
        let result = VerificationCoverage::selection(&payload).unwrap();
        assert_eq!(result["batch"], standalone);
        assert_eq!(result["batch"]["next"], json!(["a", "a", "c"]));
        payload["batch"]["commands"] = json!([false]);
        let declined = VerificationCoverage::selection(&payload).unwrap();
        assert!(declined.get("batch").is_none());
        assert_eq!(declined["coverage"], result["coverage"]);
    }

    #[test]
    fn later_failure_is_bound_to_selection_and_directory() {
        let mut input = json!({"facts": [observation("2", "a", true)],
            "target": {"selectors": ["a.case"], "test_directory": "tests"}});
        let check = |p: &Value| VerificationCoverage::pair_timeline(p).unwrap();
        assert_eq!(check(&input), json!({"invalidated_by": 0}));
        input["target"]["test_directory"] = json!("other");
        assert_eq!(check(&input), json!({"positions": [0]}));
        input["facts"][0] = Value::Null;
        assert_eq!(check(&input), json!({"invalidated_by": 0}));
    }

    #[test]
    fn empty_coverage_still_validates_failures_and_broad_failures_clear_positions() {
        let mut failure = observation("bad", "a", true);
        failure["selectors"] = json!([]);
        let mut payload = json!({"selectors":["a","b"], "test_directory":"tests",
            "facts":[failure, observation("1","a",false), failure, observation("2","b",false)]});
        assert_eq!(
            VerificationCoverage::collect(&payload).unwrap()["coverage"],
            json!([["b", "2"]])
        );
        payload["facts"][0]["failed_ids"] = json!([false]);
        assert!(VerificationCoverage::collect(&payload).is_none());
    }

    #[test]
    fn coverage_skips_unusable_rows_before_the_latest_reset_in_both_orders() {
        let mut payload = json!({
            "selectors":["b"], "test_directory":"tests",
            "facts":[observation("2", "b", false), null, {"malformed":true}],
        });
        let expected = json!({"coverage":[["b", "2"]]});
        assert_eq!(
            VerificationCoverage::selection(&payload),
            Some(expected.clone())
        );
        payload["facts"].as_array_mut().unwrap().reverse();
        assert_eq!(VerificationCoverage::collect(&payload), Some(expected));
    }

    #[test]
    fn shared_patterns_retain_each_execution_key_and_require_an_earlier_literal() {
        let done = observation("1", "a", false);
        let mut start = observation("1", "a", true);
        start.as_object_mut().unwrap().remove("pattern");
        start["pattern_from"] = json!(0);
        let pair = VerificationCoverage::paired_positions;
        assert_eq!(
            pair(&[done.clone(), start.clone()]),
            Some((vec![0], Some(vec![0])))
        );
        for field in ["id", "inputs_sha256", "test_directory"] {
            let mut other = start.clone();
            other[field] = json!("different");
            assert_eq!(pair(&[done.clone(), other]), Some((vec![1, 0], None)));
        }
        let mut invalid = start.clone();
        invalid["pattern"] = done["pattern"].clone();
        assert!(pair(&[done.clone(), invalid]).is_none());
        assert!(pair(&[Value::Null, start.clone()]).is_none());
        for index in [json!(1), json!(2), json!(false), json!(-1)] {
            let mut bad = start.clone();
            bad["pattern_from"] = index;
            assert!(pair(&[done.clone(), start.clone(), bad]).is_none());
        }
        let mut rows = vec![start; 66];
        rows[0] = done;
        rows[0]["pattern"] = json!("x".repeat(131072));
        assert!(pair(&rows).is_none());
    }

    #[test]
    fn selection_pairs_only_matching_starts_and_respects_invalidation_order() {
        let mut payload = json!({
            "selectors": ["b", "a"], "test_directory": "tests",
            "facts": [
                observation("2", "b", false), observation("2", "b", true),
                observation("1", "a", false), observation("1", "a", true),
            ],
        });
        let select = |p: &Value| VerificationCoverage::selection(p).unwrap()["coverage"].clone();
        assert_eq!(select(&payload), json!([["a", "1"], ["b", "2"]]));
        payload["include_verdict"] = json!(true);
        let verdict = |p: &Value| VerificationCoverage::selection(p).unwrap()["verdict"].clone();
        assert_eq!(verdict(&payload)["execution_ids"], json!(["1", "2"]));
        payload["selectors"] = json!(["c", "b", "a", "c"]);
        assert_eq!(verdict(&payload)["missing_selectors"], json!(["c", "c"]));
        payload["facts"][1] = observation("3", "a", true);
        assert_eq!(
            verdict(&payload)["missing_selectors"],
            json!(["c", "a", "c"])
        );
        assert_eq!(select(&payload), json!([["b", "2"]]));
        payload["facts"][1] = Value::Null;
        assert_eq!(select(&payload), json!([["b", "2"]]));
        payload["facts"][0] = observation("4", "b", true);
        assert_eq!(select(&payload), json!([]));
        payload["facts"][0]["pending"] = Value::Null;
        assert!(VerificationCoverage::selection(&payload).is_none());
    }
}
