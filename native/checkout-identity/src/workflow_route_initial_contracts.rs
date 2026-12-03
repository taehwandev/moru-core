//! owner: initial route gate order, hook contract and ledger checks.
//! allowed imports: bounded JSON and prepared route data.
//! forbidden imports: file access, Git, network and workflow mutations.
//! callers/tests: workflow_validate.py and test_workflow_validate.py.
//! verification: exact gate order, hook order and required flags, pristine ledger fields.
use serde::Deserialize;
use serde_json::{json, Value};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    routes: Vec<Route>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Route {
    gates: Vec<String>,
    expected_gates: Vec<String>,
    hooks: Vec<(String, Option<bool>)>,
    expected_hooks: Vec<String>,
    review_required: bool,
    ledger: Vec<(String, String, String, String)>,
}

pub(crate) fn validate(input: Value) -> Option<Value> {
    let request: Request = serde_json::from_value(input).ok()?;
    if request.routes.len() > 64 {
        return None;
    }
    let routes = request
        .routes
        .iter()
        .map(Route::check)
        .collect::<Option<Vec<_>>>()?;
    Some(json!({"routes": routes}))
}

impl Route {
    fn check(&self) -> Option<Value> {
        if [
            self.gates.len(),
            self.expected_gates.len(),
            self.hooks.len(),
            self.expected_hooks.len(),
            self.ledger.len(),
        ]
        .into_iter()
        .any(|len| len > 128)
        {
            return None;
        }
        let required = |name: &str| {
            self.hooks
                .iter()
                .rev()
                .find(|hook| hook.0 == name)
                .and_then(|hook| hook.1)
        };
        let hooks_match = self
            .hooks
            .iter()
            .map(|hook| &hook.0)
            .eq(self.expected_hooks.iter());
        let ledger: Vec<_> = self
            .gates
            .iter()
            .zip(&self.ledger)
            .map(|(gate, item)| {
                u8::from(gate != &item.0)
                    | (u8::from(item.1 != "not_started") << 1)
                    | (u8::from(!item.2.is_empty()) << 2)
                    | (u8::from(!item.3.is_empty()) << 3)
            })
            .collect();
        Some(json!({
            "gates_match": self.gates == self.expected_gates,
            "hooks": [hooks_match, required("start") == Some(true), required("finish") == Some(true),
                      required("review") == Some(self.review_required)],
            "ledger": ledger,
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reports_all_three_contract_decisions_and_rejects_bad_flags() {
        let mut input = json!({"routes": [{
            "gates": ["unexpected"], "expected_gates": ["expected"],
            "hooks": [["review", false], ["start", true], ["finish", false]],
            "expected_hooks": ["start", "review", "finish"], "review_required": false,
            "ledger": [["wrong", "done", "signal", "evidence"]]
        }]});
        assert_eq!(
            validate(input.clone()),
            Some(json!({
                "routes": [{"gates_match": false, "hooks": [false, true, false, true], "ledger": [15]}]
            }))
        );
        input["routes"][0]["hooks"][0][1] = json!(0);
        assert!(validate(input).is_none());
    }
}
