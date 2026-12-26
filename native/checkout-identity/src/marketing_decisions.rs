//! owner: offline marketing decisions; allowed imports: PythonText, serde_json and standard collections;
//! forbidden imports: filesystem, providers, subprocesses, and campaign text;
//! callers/tests: completion probe and test_marketing_optimizer;
//! verification: bounded numeric and categorical DTOs, decision precedence, and Python fallback.

use crate::python_text::PythonText;
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashSet};

#[path = "marketing_dual_funnel.rs"]
mod dual_funnel;
#[path = "marketing_funnel_rates.rs"]
mod funnel_rates;
#[path = "marketing_numbers.rs"]
mod numbers;
#[path = "marketing_observations.rs"]
mod observations;
#[path = "marketing_cohorts.rs"]
mod traffic_cohorts;
use numbers::NumericRuns;

// Eight fields per extra row are charged against the numeric frame below.
const COPY_ROWS: usize = 512;

pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
    let expected_keys = match (operation, payload.get("version")) {
        ("marketing-bot-score", None) if payload.get("cohorts").is_some() => 3,
        ("marketing-funnel-stage", None) => {
            2 + usize::from(payload.get("allocation").is_some())
                + usize::from(payload.get("paid").is_some())
        }
        ("marketing-funnel-stage", Some(version)) if version == 4 => {
            3 + usize::from(payload.get("paid").is_some())
        }
        ("marketing-funnel-stage", Some(version)) if version == 5 => 5,
        ("marketing-funnel-stage", Some(version)) if version == 6 => 6,
        ("marketing-funnel-stage", Some(version)) if version == 7 => 7,
        // Admit the version and its exact envelope together. Dispatch below
        // only chooses the representation within this checked version set.
        ("marketing-copy-claims", Some(version)) => match version.as_u64()? {
            5..=9 => 4,
            _ => return None,
        },
        ("marketing-profile-ledger", Some(version)) if version == 4 => 3,
        ("marketing-profile-ledger", Some(version)) if version == 5 => 4,
        ("marketing-profile-ledger", Some(version)) if version == 6 || version == 7 => {
            5 + usize::from(payload.get("ledger").is_some())
                + usize::from(payload.get("archetypes").is_some())
        }
        _ => 2,
    };
    if payload.as_object()?.len() != expected_keys {
        return None;
    }
    match operation {
        "marketing-funnel-stage" => {
            let mut result = funnel_stage_projection(payload)?;
            if let Some(paid) = payload.get("paid") {
                result["rates"] = funnel_rates::project(payload.get("counts")?, paid)?;
            }
            Some(result)
        }
        "marketing-bot-score" if payload.get("traffic").is_some() => {
            let raw = payload.get("traffic")?.as_u64()?;
            let estimate = payload.get("share");
            let bots = if let Some(share) = estimate {
                payload.get("cohorts")?;
                // Decimal spelling avoids a second JSON float rounding.
                let value = share.as_str()?;
                if value.len() > 32 {
                    return None;
                }
                let fraction = value.parse::<f64>().ok()?;
                if !fraction.is_finite() {
                    return None;
                }
                (raw as f64 * fraction.clamp(0.0, 0.9999)).round_ties_even() as u64
            } else {
                payload.get("bots")?.as_u64()?
            };
            if raw > (1 << 53) || bots > raw {
                return None;
            }
            let stages =
                [0.68, 0.24, 0.012].map(|rate| (bots as f64 * rate).round_ties_even() as u64);
            let mut result = json!({"humans": (raw - bots).max(1), "stages": stages});
            if estimate.is_some() {
                result["bots"] = json!(bots);
            }
            if let Some(cohorts) = payload.get("cohorts") {
                result["apparent"] = traffic_cohorts::apparent(raw, cohorts)?;
            }
            Some(result)
        }
        "marketing-copy-claims" if payload.get("version").is_some() => {
            let version = payload.get("version")?.as_u64()?;
            let rows = payload.get("fields")?.as_array()?;
            if !(1..=COPY_ROWS).contains(&rows.len()) {
                return None;
            }
            let mut issues = Vec::with_capacity(rows.len());
            for row in rows {
                let values: [i32; 8] = serde_json::from_value(row.clone()).ok()?;
                // Headline and CTA may borrow unused subhead space, but
                // their trimmed lengths must fit one original three-field row.
                if values[0].checked_add(values[1])? > 3 * 4096 {
                    return None;
                }
                let mut mask = 0u8;
                for (index, value) in values.into_iter().enumerate() {
                    let flagged = match index {
                        0 | 1 if (0..=3 * 4096).contains(&value) => value == 0,
                        2.. if (-1..=36870).contains(&value) => value >= 0,
                        _ => return None,
                    };
                    if flagged {
                        mask |= 1 << index;
                    }
                }
                issues.push(mask);
            }
            if version == 5 && payload.get("claims")?.as_array()?.len() != rows.len() {
                return None;
            }
            let mut result = NumericRuns::check_copy(payload)?;
            result["issues"] = json!(issues);
            Some(result)
        }
        "marketing-profile-ledger" if matches!(payload["version"].as_u64(), Some(3..=7)) => {
            profile_layout(payload)
        }
        "marketing-profile-ledger" => profile_ledger(payload),
        _ => None,
    }
}

fn profile_kind(signals: &Value) -> Option<usize> {
    let [game, store, mobile, saas, dev, cli]: [bool; 6] =
        serde_json::from_value(signals.clone()).ok()?;
    if cli && !dev {
        return None;
    }
    Some(
        [game, store, mobile && !cli, saas, dev]
            .iter()
            .position(|hit| *hit)
            .unwrap_or(3),
    )
}

fn profile_layout(payload: &Value) -> Option<Value> {
    let dense = payload["version"] == 7;
    let minimum = match payload["version"].as_u64()? {
        6 | 7 => 0,
        5 => 1,
        _ => 2,
    };
    let (primary, count) = if dense {
        let packed = payload.get("url_masks")?.as_str()?;
        if packed.len() > 16_384 || !packed.bytes().all(|b| b.is_ascii_hexdigit()) {
            return None;
        }
        (packed.find('0').unwrap_or(packed.len()), packed.len())
    } else {
        let masks = payload.get("url_masks")?.as_array()?;
        if !(minimum..=512).contains(&masks.len()) {
            return None;
        }
        let mut first = masks.len();
        for (index, mask) in masks.iter().enumerate() {
            match mask.as_u64()? {
                0 => first = first.min(index),
                1..=15 => (),
                _ => return None,
            }
        }
        (first, masks.len())
    };
    if payload["version"] == 3 {
        return Some(json!({"primary": primary}));
    }
    let markers: [bool; 11] = serde_json::from_value(payload.get("markers")?.clone()).ok()?;
    let [pipe, rule, table, list, numeric, llms, schema, json_ld, fence, sitemap, github] = markers;
    let mut signals = [
        numeric && ((pipe && rule) || table || list),
        llms || schema || json_ld,
        fence || primary < count,
        sitemap || github,
    ];
    let mut result = json!({"primary": primary, "signals":signals});
    if payload["version"] == 6 || dense {
        let kind = if let Some(hits) = payload.get("archetypes") {
            let index = profile_kind(hits)?;
            result["kind"] = json!(index);
            Some(index)
        } else {
            None
        };
        if let Some(ledger) = payload.get("ledger") {
            let standalone = match ledger.get("standalone") {
                None => false,
                Some(Value::Bool(true))
                    if dense && count == 0 && ((pipe && rule) || table || list) =>
                {
                    true
                }
                _ => return None,
            };
            if ledger.as_object()?.len() != 2 + usize::from(standalone) || numeric {
                return None;
            }
            let mut ranked = rank_ledger(ledger, dense && !standalone, kind)?;
            let selected = ranked.get_mut("selected")?.take();
            signals[0] = selected.as_array()?.len() >= 3 && ((pipe && rule) || table || list);
            result["signals"] = json!(signals);
            result["selected"] = selected;
            if let Some(widths) = ranked.get_mut("widths") {
                result["widths"] = widths.take();
            }
        }
        let evidence: [bool; 12] = serde_json::from_value(payload.get("evidence")?.clone()).ok()?;
        let (boundaries, tests) = evidence.split_at(9);
        result["evidence"] = json!([boundaries.contains(&true), tests.contains(&true)]);
    }
    if minimum < 2 {
        let prefixes = payload.get("prefixes")?.as_str()?;
        let limit = if dense { 72_000 } else { 4096 };
        if !(1..=limit).contains(&prefixes.len())
            || !prefixes.bytes().all(|b| b"#-|`>[!.".contains(&b))
        {
            return None;
        }
        result["intro"] = json!(prefixes.find('.').unwrap_or(prefixes.len()));
    }
    Some(result)
}

fn funnel_stage_projection(payload: &Value) -> Option<Value> {
    if matches!(payload["version"].as_u64(), Some(2 | 3)) {
        let observations = payload.get("observations")?.as_array()?;
        if !(1..=512).contains(&observations.len()) {
            return None;
        }
        let mut beta = Vec::with_capacity(observations.len());
        let mut explore = false;
        for pair in observations {
            let [trials, hits]: [i64; 2] = serde_json::from_value(pair.clone()).ok()?;
            explore |= observations.len() > 1 && trials < 100;
            beta.push(posterior(trials, hits)?);
        }
        if payload["version"] == 3 {
            return Some(json!({"beta": beta, "explore": explore}));
        }
        return Some(json!({"beta": beta}));
    }
    let counts = payload.get("counts")?.as_array()?;
    let thresholds = payload.get("thresholds")?.as_array()?;
    if !counts.first()?.is_array() {
        return None;
    }
    if counts.len() > 512 || counts.len() != thresholds.len() {
        return None;
    }
    let stages = counts
        .iter()
        .zip(thresholds)
        .map(|(row, floors)| funnel_stage(row, floors))
        .collect::<Option<Vec<_>>>()?;
    if payload["version"] == 5 {
        payload.get("paid")?;
        return observations::project(payload.get("observations")?, stages);
    }
    if matches!(payload["version"].as_u64(), Some(6 | 7)) {
        return dual_funnel::project(payload, counts, stages);
    }
    if payload["version"] == 4 {
        let mut beta = Vec::with_capacity(counts.len());
        for row in counts {
            let views = row[0].as_i64()?;
            if views < 100 && counts.len() > 1 {
                return None;
            }
            beta.push(posterior(views, row[2].as_i64()?)?);
        }
        return Some(json!({"stages":stages,"beta":beta,"explore":false}));
    }
    if let Some(allocation) = payload.get("allocation") {
        let [wins, draws, minimum] = allocation.as_array()?.as_slice() else {
            return None;
        };
        let draws = draws.as_u64()?;
        let wins = wins.as_array()?;
        let minimum = minimum.as_str()?;
        if !(1..=1 << 53).contains(&draws)
            || wins.len() != stages.len()
            || wins.len() < 2
            || minimum.len() > 32
        {
            return None;
        }
        // Parse the caller's exact shortest representation, not a rounded percentage.
        let minimum: f64 = minimum.parse().ok()?;
        if !(0.0..=1.0).contains(&minimum) {
            return None;
        }
        let floor = minimum.min(1.0 / wins.len() as f64);
        let mut remaining = draws;
        let mut weights = Vec::with_capacity(wins.len());
        for win in wins {
            let count = win.as_u64()?;
            remaining = remaining.checked_sub(count)?;
            weights.push(floor.max(count as f64 / draws as f64));
        }
        if remaining != 0 {
            return None;
        }
        return Some(json!({"stages": stages, "weights":weights}));
    }
    Some(json!({"stages": stages}))
}

fn posterior(trials: i64, hits: i64) -> Option<[i64; 2]> {
    if trials.unsigned_abs().max(hits.unsigned_abs()) >= 1 << 53 {
        return None;
    }
    let trials = trials.max(1);
    let hits = hits.clamp(0, trials);
    Some([hits + 1, trials - hits + 1])
}

fn funnel_stage(counts: &Value, thresholds: &Value) -> Option<usize> {
    let counts: [i64; 4] = serde_json::from_value(counts.clone()).ok()?;
    let thresholds: [f64; 3] = serde_json::from_value(thresholds.clone()).ok()?;
    if counts[0] < 1
        || counts.iter().any(|count| count.unsigned_abs() > 1 << 53)
        || thresholds.iter().any(|rate| !(0.0..=1.0).contains(rate))
    {
        return None;
    }
    Some(
        counts
            .windows(2)
            .zip(thresholds)
            .position(|(pair, threshold)| (pair[1] as f64) / (pair[0].max(1) as f64) < threshold)
            .unwrap_or(3),
    )
}

fn number_token(value: &Value) -> Option<&str> {
    let token = value.as_str()?;
    (!token.is_empty()
        && token.chars().count() <= 32
        && token
            .chars()
            .all(|byte| PythonText::decimal(byte) || byte == '.'))
    .then_some(token)
}

fn profile_ledger(payload: &Value) -> Option<Value> {
    rank_ledger(payload, false, None)
}

fn rank_ledger(payload: &Value, dense: bool, kind: Option<usize>) -> Option<Value> {
    let defaults = payload.get("defaults")?.as_array()?;
    // Bind positions to the winning archetype before adding document numbers.
    let defaults = if let Some(index) = kind {
        if defaults.len() != 5 {
            return None;
        }
        defaults.get(index)?.as_array()?
    } else {
        defaults
    };
    let expanded;
    let (tokens, widths) = match (payload.get("runs"), payload.get("tokens")) {
        (None, Some(tokens)) => (tokens.as_array()?, None),
        (Some(runs), None) => {
            let mut batch = NumericRuns::new(if dense { 16_384 } else { 4096 });
            let (values, widths) = batch.expand(runs)?;
            expanded = values;
            (&expanded, Some(widths))
        }
        _ => return None,
    };
    let packed = dense && tokens.len() > 4096;
    let limit = if packed { 16_384 } else { 4096 };
    if !(1..=60).contains(&defaults.len()) || tokens.len() > limit {
        return None;
    }
    let mut ledger = BTreeMap::new();
    for (index, value) in defaults.iter().enumerate() {
        ledger
            .entry(number_token(value)?.to_owned())
            .or_insert(index);
    }
    // The first occurrence identifies each distinct spelling after grouping commas
    // are removed. Keep the lexicographically smallest 60 without parsing floats.
    // Larger layout inventories share the old total character allowance,
    // reserving four slots per token for framing and positional metadata.
    let mut spare = if packed {
        4096 * 32
    } else {
        4096 - tokens.len()
    };
    for (index, value) in tokens.iter().enumerate() {
        if packed {
            spare = spare.checked_sub(4 + value.as_str()?.chars().count())?;
        } else if value.as_str()?.chars().nth(32).is_some() {
            spare = spare.checked_sub(1)?;
        }
        ledger
            .entry(grouped_claim(value)?)
            .or_insert(defaults.len() + index);
        if ledger.len() > 60 {
            ledger.pop_last();
        }
    }
    let mut result = json!({"selected": ledger.into_values().collect::<Vec<_>>()});
    if let Some(widths) = widths {
        result["widths"] = json!(widths);
    }
    Some(result)
}

fn grouped_claim(value: &Value) -> Option<String> {
    let token = value.as_str()?;
    if token.chars().count() > 42 {
        return None;
    }
    let digits = |s: &str| !s.is_empty() && s.chars().all(PythonText::decimal);
    let integer = match token.split_once('.') {
        Some((whole, fraction)) if digits(fraction) => whole,
        Some(_) => return None,
        None => token,
    };
    let mut groups = integer.split(',');
    if !digits(groups.next()?) || !groups.all(|g| g.chars().count() == 3 && digits(g)) {
        return None;
    }
    let normalized = token.replace(',', "");
    (normalized.chars().count() <= 32).then_some(normalized)
}

fn claim_slots(rows: usize, ledger: usize) -> Option<usize> {
    if rows > COPY_ROWS || ledger > 4351 {
        return None;
    }
    let capacity = 4352usize - 8 * rows.saturating_sub(64);
    Some(4096.min(capacity.checked_sub(ledger)?))
}

fn check_claim_tokens(
    claims: &[Value],
    verified: &[Value],
    mut remaining: usize,
) -> Option<Value> {
    let verified = verified
        .iter()
        .filter(|value| !value.is_null())
        .map(number_token)
        .collect::<Option<HashSet<_>>>()?;
    let mut rejected = Vec::with_capacity(claims.len());
    for row in claims {
        let row = row.as_array()?;
        remaining = remaining.checked_sub(row.len())?;
        let mut indices = Vec::new();
        for (index, value) in row.iter().enumerate() {
            if value.as_str()?.chars().nth(32).is_some() {
                remaining = remaining.checked_sub(1)?;
            }
            if !verified.contains(grouped_claim(value)?.as_str()) {
                indices.push(index);
            }
        }
        rejected.push(indices);
    }
    Some(json!({"rejected": rejected}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exploration_caps_the_minimum_and_accounts_for_every_draw() {
        let mut payload = json!({"counts":[[1,0,0,0],[200,200,200,200]],
            "thresholds":[[0.2,0.3,0.5],[0.2,0.3,0.5]],"allocation":[[0,10],10,"0.9"]});
        assert_eq!(
            probe("marketing-funnel-stage", &payload),
            Some(json!({"stages":[0,3],"weights":[0.5,1.0]}))
        );
        for invalid in [
            json!([[1, 10], 10, "0.1"]),
            json!([[0, 9], 10, "0.1"]),
            json!([[10], 10, "0.1"]),
            json!([[0, 10], 10, "NaN"]),
        ] {
            payload["allocation"] = invalid;
            assert_eq!(probe("marketing-funnel-stage", &payload), None);
        }
    }

    #[test]
    fn exploration_requires_multiple_variants_and_an_under_sampled_row() {
        for (rows, expected) in [
            (json!([[0, 0]]), false),
            (json!([[100, 1], [101, 1]]), false),
            (json!([[100, 1], [99, 1]]), true),
        ] {
            let input = json!({"version":3,"observations":rows});
            let result = probe("marketing-funnel-stage", &input).unwrap();
            assert_eq!(result["explore"], json!(expected));
        }
    }

    #[test]
    fn posterior_clamps_hits_before_adding_priors() {
        let project = |rows: Value| {
            probe(
                "marketing-funnel-stage",
                &json!({"version":2,"observations":rows}),
            )
        };
        assert_eq!(
            project(json!([[0, -1], [4, 9], [5, 2]])),
            Some(json!({"beta":[[1,2],[5,1],[3,4]]}))
        );
        for invalid in [json!([]), json!([[1, true]]), json!([[1u64 << 53, 0]])] {
            assert!(project(invalid).is_none());
        }
    }

    #[test]
    fn share_estimates_clamp_then_round_ties_to_even() {
        let project = |raw: u64, share: &str| {
            probe(
                "marketing-bot-score",
                &json!({"traffic":raw,"share":share,"cohorts":[[0,0]]}),
            )
        };
        for (raw, share, expected) in [
            (5, "0.5", 2),
            (7, "0.5", 4),
            (10000, "1.5", 9999),
            (7, "-1", 0),
        ] {
            assert_eq!(project(raw, share).unwrap()["bots"], expected);
        }
        for bad in ["NaN", "inf", "not a number"] {
            assert!(project(1, bad).is_none());
        }
    }

    #[test]
    fn mature_funnel_shares_stage_counts_with_posterior() {
        let mut data = json!({"version":4,"counts":[[100,20,150,0],[120,0,-1,0]],
                              "thresholds":[[0.1,0.2,0.3],[0.1,0.2,0.3]]});
        assert_eq!(
            probe("marketing-funnel-stage", &data),
            Some(json!({"stages":[2,0],"beta":[[101,1],[1,121]],"explore":false}))
        );
        data["counts"][0][0] = json!(99);
        assert!(probe("marketing-funnel-stage", &data).is_none());
    }

    #[test]
    fn one_variant_does_not_need_exploration() {
        let mut data = json!({"version":4,"counts":[[20,5,1,1]],
                              "thresholds":[[0.25,0.28,0.4]],"paid":[0]});
        assert_eq!(
            probe("marketing-funnel-stage", &data),
            Some(json!({"stages":[1],"beta":[[2,20]],"explore":false,
                        "rates":[["0.2500","0.0500","0.0500","0.0000"]]}))
        );
        for views in [1, 99, 100] {
            data["counts"][0][0] = json!(views);
            let reply = probe("marketing-funnel-stage", &data).unwrap();
            assert_eq!(reply["beta"], json!([[2, views]]));
            assert_eq!(reply["explore"], false);
        }
        data["counts"][0][0] = json!(0);
        assert!(probe("marketing-funnel-stage", &data).is_none());
    }

    #[test]
    fn apparent_rate_includes_raw_visits_and_guards_empty_totals() {
        let project = |rows: Value| {
            probe(
                "marketing-bot-score",
                &json!({"traffic":10,"bots":9,"cohorts":rows}),
            )
        };
        assert_eq!(
            project(json!([[2, 1], [3, 2]])).unwrap()["apparent"],
            json!([3, 15])
        );
        assert_eq!(
            probe(
                "marketing-bot-score",
                &json!({"traffic":0,"bots":0,"cohorts":[[0,0]]})
            )
            .unwrap()["apparent"],
            json!([0, 1])
        );
        for bad in [
            json!([]),
            json!([[true, 1]]),
            json!([[-1, 1]]),
            json!([[u64::MAX, 0]]),
            json!([[1, 9007199254740993u64]]),
        ] {
            assert_eq!(project(bad), None);
        }
    }

    #[test]
    fn traffic_projection() {
        let project = |v: Value| probe("marketing-bot-score", &v);
        assert_eq!(
            project(json!({"traffic":375,"bots":375})),
            Some(json!({"humans":1,"stages":[255,90,4]}))
        );
        assert_eq!(
            project(json!({"traffic":130,"bots":125})),
            Some(json!({"humans":5,"stages":[85,30,2]}))
        );
        for bad in [
            json!({"traffic":2,"bots":3}),
            json!({"traffic":-1,"bots":0}),
            json!({"traffic":9007199254740993u64,"bots":0}),
        ] {
            assert_eq!(project(bad), None);
        }
    }

    #[test]
    fn plain_profiles_rank_after_cli_precedence_with_or_without_links() {
        let project = |data: &Value| probe("marketing-profile-ledger", data);
        let mut data = json!({"version":6,"prefixes":".|.","url_masks":[2,0],
            "archetypes":[false,false,true,false,true,true],
            "markers":[true,true,false,false,false,false,false,false,false,false,false],
            "evidence":vec![false;12],
            "ledger":{"defaults":[["1"],["2"],["9"],["3"],["8"]],
                      "tokens":vec!["7";4096]}});
        let reply = project(&data).unwrap();
        assert_eq!(reply["kind"], 4);
        assert_eq!(reply["selected"], json!([1, 0]));
        assert_eq!(reply["primary"], 1);
        assert_eq!(reply["intro"], 0);
        assert_eq!(reply["signals"], json!([false, false, true, false]));
        data["url_masks"] = json!([]);
        data["ledger"]["tokens"][1] = json!("4");
        let offline = project(&data).unwrap();
        assert_eq!(offline["selected"], json!([2, 1, 0]));
        assert_eq!(offline["signals"], json!([true, false, false, false]));
        data["ledger"]["tokens"]
            .as_array_mut()
            .unwrap()
            .push(json!("1"));
        assert!(project(&data).is_none());
        data["ledger"] = json!({"defaults":["8"], "tokens":["1","2"]});
        assert!(project(&data).is_none());
        data.as_object_mut().unwrap().remove("archetypes");
        assert_eq!(project(&data).unwrap()["selected"], json!([1, 2, 0]));
    }

    #[test]
    fn mixed_layout_uses_winning_catalog_before_ranking() {
        let project = |data: &Value| probe("marketing-profile-ledger", data);
        let mut data = json!({"version":6,"prefixes":"#.","url_masks":[2,0],
            "archetypes":[false,false,true,false,true,true],
            "markers":[true,true,false,false,false,false,false,false,false,false,false],
            "evidence":vec![false;12],"ledger":{"runs":["1,234","٣"],
                "defaults":[["1"],["2"],["9"],["3"],["1234","0"]]}});
        let result = project(&data).unwrap();
        assert_eq!(result["kind"], 4);
        assert_eq!(result["selected"], json!([1, 0, 3]));
        assert_eq!(result["widths"], json!([5, 1]));
        assert_eq!(result["signals"], json!([true, false, true, false]));
        data["version"] = json!(7);
        data["url_masks"] = json!("20");
        data["archetypes"][5] = json!(false);
        let result = project(&data).unwrap();
        assert_eq!(result["kind"], 2);
        assert_eq!(result["selected"], json!([1, 0, 2]));
        data["archetypes"][5] = json!(true);
        data["archetypes"][4] = json!(false);
        assert!(project(&data).is_none());
        data["archetypes"][4] = json!(true);
        data["ledger"]["defaults"] = json!(["1", "2", "3", "4", "5"]);
        assert!(project(&data).is_none());
    }

    #[test]
    fn funnel_stage_projection_preserves_order_and_per_row_thresholds() {
        let counts = json!([[200, 60, 25, 15], [200, 60, 25, 15], [100, 25, 7, 2]]);
        let floors = json!([[0.25, 0.28, 0.4], [0.35, 0.28, 0.4], [0.25, 0.28, 0.4]]);
        assert_eq!(
            funnel_stage_projection(&json!({"counts": counts, "thresholds": floors})),
            Some(json!({"stages": [3, 0, 2]})),
        );
        assert_eq!(
            funnel_stage_projection(&json!({"counts": [[100, 25, 7, 2]], "thresholds": []})),
            None,
        );
    }

    #[test]
    fn profile_markers_resolve_with_url_exclusions() {
        let mut input = json!({"version":4,"url_masks":[1,4],
            "markers":[true,false,false,false,true,false,true,false,false,false,true]});
        let project = |p: &Value| probe("marketing-profile-ledger", p);
        assert_eq!(
            project(&input).unwrap()["signals"],
            json!([false, true, false, true])
        );
        input["markers"][1] = json!(true);
        input["url_masks"][1] = json!(0);
        assert_eq!(
            project(&input).unwrap()["signals"],
            json!([true, true, true, true])
        );
        input["markers"][4] = json!(false);
        assert_eq!(project(&input).unwrap()["signals"][0], false);
        input["markers"][4] = json!(1);
        assert!(project(&input).is_none());
    }

    #[test]
    fn dense_layout_checks_the_tail_after_the_first_match() {
        let mut data = json!({"version":7,"url_masks":format!("{}0a", "f".repeat(512)),
            "markers":vec![false; 11], "evidence":vec![false; 12],
            "prefixes":format!("{}.", "#".repeat(4096))});
        let project = |p: &Value| probe("marketing-profile-ledger", p);
        let result = project(&data).unwrap();
        assert_eq!(result["intro"], 4096);
        assert_eq!(result["primary"], 512);
        assert_eq!(result["signals"], json!([false, false, true, false]));
        data["ledger"] = json!({"defaults":["9"],"tokens":vec!["7";4097]});
        let ranked = project(&data).unwrap();
        assert_eq!(ranked["selected"], json!([1, 0]));
        assert_eq!(ranked["intro"], 4096);
        let mut extra = data.clone();
        extra["unexpected"] = json!(true);
        assert!(project(&extra).is_none());
        let mut incomplete = data.clone();
        incomplete.as_object_mut().unwrap().remove("evidence");
        assert!(project(&incomplete).is_none());
        for invalid in ["0x".to_string(), "0".repeat(16385)] {
            data["url_masks"] = json!(invalid);
            assert!(project(&data).is_none());
        }
    }

    #[test]
    fn primary_url_checks_the_entire_mask_batch() {
        let choose = |rows: Value| {
            probe(
                "marketing-profile-ledger",
                &json!({"version":3,"url_masks":rows}),
            )
        };
        assert_eq!(
            choose(json!([1, 2, 4, 8, 0, 0])),
            Some(json!({"primary":4}))
        );
        assert_eq!(choose(json!([15, 1])), Some(json!({"primary":2})));
        for invalid in [json!([0, 16]), json!([0, false]), json!(vec![0; 513])] {
            assert!(choose(invalid).is_none());
        }
    }

    #[test]
    fn linkless_tables_choose_the_catalog_before_bounded_numeric_ranking() {
        let mut data = json!({"version":7,"url_masks":"","prefixes":"#".repeat(4096)+".|",
            "evidence":[false,false,false,false,false,false,false,false,false,false,false,false],
            "markers":[true,true,false,false,false,false,false,false,false,false,false],
            "archetypes":[false,false,false,false,false,false],
            "ledger":{"standalone":true,"defaults":[["0"],["1"],["2"],["8","9"],["4"]],
                      "tokens":vec!["3";4096]}});
        let op = "marketing-profile-ledger";
        assert_eq!(
            probe(op, &data),
            Some(json!({
                "primary":0,"signals":[true,false,false,false],"kind":3,"selected":[2,0,1],
                "intro":4096,"evidence":[false,false]
            }))
        );
        data["archetypes"][0] = json!(true);
        let chosen = probe(op, &data).unwrap();
        assert_eq!(chosen["kind"], 0);
        assert_eq!(chosen["signals"][0], false);
        data["ledger"]["tokens"] = json!(vec!["3"; 4097]);
        assert!(probe(op, &data).is_none());
        data["ledger"]["tokens"] = json!(["3"]);
        data["ledger"]["standalone"] = json!(1);
        assert!(probe(op, &data).is_none());
        data["ledger"]["standalone"] = json!(true);
        data["url_masks"] = json!("0");
        assert!(probe(op, &data).is_none());
    }

    #[test]
    fn profile_ledger_keeps_exact_decimal_spelling_first_indices_and_lexical_cap() {
        let input =
            json!({"defaults": ["5", "10"], "tokens": ["1,234.50", "1234.50", "5", "5.0", "007"]});
        assert_eq!(
            probe("marketing-profile-ledger", &input),
            Some(json!({"selected": [6, 1, 2, 0, 5]}))
        );
        let tokens: Vec<_> = (0..100).rev().map(|i| format!("{i:02}")).collect();
        let expected: Vec<_> = (41..=100).rev().collect();
        assert_eq!(
            profile_ledger(&json!({"defaults": ["999"], "tokens": tokens})),
            Some(json!({"selected": expected}))
        );
        for tokens in [json!(["²"]), json!(["text"]), json!(vec!["1"; 4097])] {
            assert_eq!(
                profile_ledger(&json!({"defaults": ["5"], "tokens": tokens})),
                None
            );
        }
    }

    #[test]
    fn dense_layout_orders_late_numbers_and_debits_duplicate_tokens() {
        let mut data = json!({"defaults":["9"], "tokens":vec!["7777"; 16384]});
        data["tokens"][16383] = json!("٠");
        assert_eq!(
            rank_ledger(&data, true, None).unwrap()["selected"],
            json!([1, 0, 16384])
        );
        data["tokens"][16383] = json!("1,234");
        assert!(rank_ledger(&data, true, None).is_none());
        assert!(rank_ledger(&data, false, None).is_none());
    }

    #[test]
    fn seo_ledger_reserves_space_for_wide_grouped_duplicates() {
        let wide = format!("١٢{}", ",٣٤٥".repeat(10));
        let mut data = json!({"defaults":["9"],"tokens":vec![wide;2048]});
        assert_eq!(profile_ledger(&data).unwrap()["selected"], json!([0, 1]));
        data["tokens"].as_array_mut().unwrap().push(json!("9"));
        assert!(profile_ledger(&data).is_none());
        data["tokens"] = json!(["1,23"]);
        assert!(profile_ledger(&data).is_none());
    }

    #[test]
    fn numeric_table_counts_distinct_verified_spellings_only() {
        let mut data = json!({"version":6,"url_masks":[0],"prefixes":"#.",
            "markers":[true,true,false,false,false,false,false,false,false,false,false],
            "evidence":vec![false;12],"ledger":{"defaults":["1"],"tokens":["1,234","1234"]}});
        let project = |input: &Value| probe("marketing-profile-ledger", input).unwrap();
        assert_eq!(project(&data)["signals"][0], false);
        data["ledger"]["tokens"][1] = json!("١٢٣٤");
        assert_eq!(project(&data)["selected"], json!([0, 1, 2]));
        assert_eq!(project(&data)["signals"][0], true);
        data["markers"][4] = json!(true);
        assert!(probe("marketing-profile-ledger", &data).is_none());
    }

    #[test]
    fn evidence_without_urls_keeps_boundary_and_test_positions_separate() {
        let mut data = json!({"version":6,"url_masks":[],"prefixes":"#.",
                              "markers":vec![false;11],"evidence":vec![false;12]});
        for i in 0..12usize {
            data["evidence"][i] = json!(true);
            assert_eq!(
                probe("marketing-profile-ledger", &data).unwrap(),
                json!({"primary":0,"signals":[false,false,false,false],"intro":1,"evidence":[i < 9,i >= 9]})
            );
            data["evidence"][i] = json!(false);
        }
        data["evidence"] = json!(vec![false; 11]);
        assert!(probe("marketing-profile-ledger", &data).is_none());
    }

    #[test]
    fn introduction_skips_markdown_and_declines_unmasked_text() {
        let mut data =
            json!({"version":5,"url_masks":[0],"markers":vec![false; 11],"prefixes":"#-|`>[!.."});
        for (prefix, expected) in [("#-|`>[!..", 7), ("!!!", 3), (".#", 0)] {
            data["prefixes"] = json!(prefix);
            assert_eq!(
                probe("marketing-profile-ledger", &data).unwrap()["intro"],
                expected
            );
        }
        data["prefixes"] = json!(".private");
        assert_eq!(probe("marketing-profile-ledger", &data), None);
    }
}
