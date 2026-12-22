//! owner: joint traffic and experiment projections from the same counts;
//! allowed imports: serde_json and parent numeric decisions; forbidden imports: random sampling, I/O, providers and campaign copy;
//! callers/tests: marketing_decisions and test_marketing_optimizer;
//! verification: stage and posterior agreement, six-place ties and malformed lanes.
use serde_json::{json, Value};

// The stage reader already validated counts and thresholds. Use the same
// views and clicks for both the experiment and the unfiltered denominator.
pub(super) fn project(payload: &Value, counts: &[Value], stages: Vec<usize>) -> Option<Value> {
    payload.get("paid")?;
    let mut pairs = Vec::with_capacity(counts.len());
    let mut beta = Vec::with_capacity(counts.len());
    let mut explore = false;
    for row in counts {
        let views = row[0].as_i64()?;
        let clicks = row[2].as_i64()?;
        explore |= counts.len() > 1 && views < 100;
        beta.push(super::posterior(views, clicks)?);
        pairs.push([views, clicks]);
    }
    // The traffic-only operation accepts no funnel version or nested plan.
    let mut traffic = super::probe(
        "marketing-bot-score",
        &json!({
            "traffic": payload.get("traffic")?, "share": payload.get("share")?, "cohorts": pairs,
        }),
    )?;
    let totals = traffic.get_mut("apparent")?.take();
    let rate = totals[0].as_u64()? as f64 / totals[1].as_u64()? as f64;
    traffic["apparent"] =
        json!({"rows":counts.len(), "totals":totals, "rate":format!("{rate:.6}")});
    Some(json!({"traffic":traffic,"stages":stages,"beta":beta,"explore":explore}))
}

#[test]
fn traffic_and_experiment_share_one_validated_measurement() {
    let run = |data: &Value| super::probe("marketing-funnel-stage", data);
    let packet = json!({"version":6,"traffic":10,"share":"0.9",
        "counts":[[18,5,1,0],[100,2,2,0]],"paid":[-1,0],
        "thresholds":[[0.25,0.28,0.4],[0.25,0.28,0.4]]});
    assert_eq!(
        run(&packet).unwrap(),
        json!({
            "traffic":{"bots":9,"humans":1,"stages":[6,2,0],
                "apparent":{"rows":2,"totals":[3,128],"rate":"0.023438"}},
            "beta":[[2,18],[3,99]],"explore":true,"stages":[1,0],
            "rates":[["0.2778","0.0556","0.0000","-0.0556"],["0.0200","0.0200","0.0000","0.0000"]]
        })
    );
    for (key, value) in [
        ("counts", json!([[18, 5, -1, 0], [100, 2, 2, 0]])),
        ("counts", json!([[0, 5, 1, 0], [100, 2, 2, 0]])),
        ("paid", json!([0])),
        ("share", json!("NaN")),
        ("traffic", json!(1u64 << 53)),
        ("version", json!(7)),
        ("extra", json!(0)),
    ] {
        let mut invalid = packet.clone();
        invalid[key] = value;
        assert!(run(&invalid).is_none());
    }
}
