//! Owner: finish-gate boundary, collaboration, and cycle evidence validation.
//! Allowed imports: serde_json only.
//! Forbidden imports: filesystem, shells, providers, or lifecycle state writes.
//! Callers/tests: boundary/collaboration/cycle gate validators; test_finish_gate_evidence_native_callers.
//! Verification: focused Python adapter tests and rustfmt --check.

use serde_json::{json, Value};

const RUN_STATE_NAMES: &str =
    "intake|oriented|scoped|acting|verifying|reviewing|done|blocked|retrospective";
const BOUNDARY_OWNED: &str = "boundary|owner|owned|scope|same file|single-file|existing|contract|allowed import|forbidden import|no new package";
const BOUNDARY_VERIFY: &str =
    "verification|verify|test|check|manual|pytest|unittest|typecheck|smoke|validate";
const BOUNDARY_STRUCTURE: &str = "review budget|structural budget|top-level owner|top level owner|public owner|owner count|file split|one public owner|single public owner|no runtime source change|no development source change";
const SERIAL_REASONS: &str = "small|작은 작업|single-file|same-file|same file|단일 파일|같은 파일|contract|계약|unstable|overlap|겹침|중복|dirty worktree|dirty working tree|migration|dependency|순서 의존|동일 외부 상태|release|not applicable|not safe";

pub(super) fn validate(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    if obj.len() == 1 && obj.contains_key("entries") {
        let entries = obj.get("entries")?.as_array()?;
        if entries.len() > 64 {
            return None;
        }
        let mut results = Vec::with_capacity(entries.len());
        for entry in entries {
            let item = entry.as_object()?;
            if item.len() != 2 {
                return None;
            }
            let validator = item.get("validator")?.as_str()?;
            let evidence = item.get("evidence")?.as_str()?;
            results.push(evaluate(validator, evidence)?);
        }
        return Some(json!({"results": results}));
    }
    if obj.len() != 2 {
        return None;
    }
    let validator = obj.get("validator")?.as_str()?;
    let evidence = obj.get("evidence")?.as_str()?;
    Some(json!({"failures": evaluate(validator, evidence)?}))
}

fn has_any(text: &str, pipe_phrases: &str) -> bool {
    pipe_phrases.split('|').any(|phrase| text.contains(phrase))
}

fn accepted(pipe_phrases: &str, limit: usize) -> String {
    let all: Vec<&str> = pipe_phrases.split('|').filter(|p| !p.is_empty()).collect();
    let shown: Vec<&str> = all.iter().copied().take(limit).collect();
    if shown.is_empty() {
        return String::new();
    }
    let more = if all.len() > shown.len() { ", ..." } else { "" };
    format!(" accepted wording includes: {}{more}", shown.join(", "))
}

fn evaluate(validator: &str, evidence: &str) -> Option<Vec<String>> {
    let text = evidence.to_lowercase();
    if text.is_empty() {
        return match validator {
            "boundary_plan"
            | "side_effect_audit"
            | "agentic_run_state"
            | "multi_agent"
            | "multi_agent_roles"
            | "multi_agent_write_scopes"
            | "multi_agent_briefs"
            | "multi_agent_integration_review"
            | "workspace_scope_checkpoint"
            | "cycle_contract" => Some(Vec::new()),
            _ => None,
        };
    }
    Some(match validator {
        "boundary_plan" => boundary_plan(&text),
        "side_effect_audit" => side_effect_audit(&text),
        "agentic_run_state" => agentic_run_state(&text),
        "multi_agent" => multi_agent(&text),
        "multi_agent_roles" => multi_agent_roles(&text),
        "multi_agent_write_scopes" => multi_agent_write_scopes(&text),
        "multi_agent_briefs" => multi_agent_briefs(&text),
        "multi_agent_integration_review" => multi_agent_integration_review(&text),
        "workspace_scope_checkpoint" => workspace_scope_checkpoint(&text),
        "cycle_contract" => cycle_contract(&text),
        _ => return None,
    })
}

fn boundary_plan(text: &str) -> Vec<String> {
    if has_any(text, BOUNDARY_OWNED)
        && has_any(text, BOUNDARY_VERIFY)
        && has_any(text, BOUNDARY_STRUCTURE)
    {
        return Vec::new();
    }
    vec![format!(
        "boundary plan evidence must name the owned boundary/scope or contract, \
the nearest verification/check, and the runtime file/top-level-owner review \
budget or an explicit no-runtime-source-change decision before implementation.\
 For owned boundary,{} For nearest verification,{} For runtime structure decision,{}",
        accepted(BOUNDARY_OWNED, 8),
        accepted(BOUNDARY_VERIFY, 8),
        accepted(BOUNDARY_STRUCTURE, 8),
    )]
}

fn side_effect_audit(text: &str) -> Vec<String> {
    let audit = has_any(text, "side-effect|side effect|diff|audit|reviewed|checked");
    let scope = has_any(
        text,
        "no unexpected|none|unrelated|generated|lockfile|docs|public api|contract|auth|data|release|external|risk",
    );
    if audit && scope {
        return Vec::new();
    }
    vec!["side-effect audit evidence must state that the final diff/side effects were checked and name unexpected changes, public-contract risk, generated/lockfile churn, or that none were found".into()]
}

fn agentic_run_state(text: &str) -> Vec<String> {
    let state = has_any(text, RUN_STATE_NAMES) || has_any(text, "run state|state:|state=|상태");
    let transition = has_any(
        text,
        "transition|next|entered|moved|->|resume|restart|다음|전환|재시작|이어",
    );
    let evidence = has_any(
        text,
        "evidence|gate|command|check|test|hook|diff|verification|증거|게이트|검증",
    );
    let checkpoint = has_any(
        text,
        "checkpoint|resume point|recovery point|next gate|handoff|rollback point|stop condition|체크포인트|재개 지점|중단 조건",
    );
    let blocker = has_any(
        text,
        "blocker|blocked|no blocker|no blockers|not blocked|unblocked|fail|failed|실패|블로커",
    );
    if state && transition && evidence && checkpoint && blocker {
        return Vec::new();
    }
    vec!["agentic run state evidence must state the current run state, the next transition or resume point, the gate/command/check evidence, the checkpoint or stop condition, and the blocker status".into()]
}

fn multi_agent(text: &str) -> Vec<String> {
    let serial = has_any(
        text,
        "serial|single-agent|single agent|직렬|단일 에이전트|단일에이전트|not applicable|no subagent|no sub-agent|no parallel|no worker|no workers|워커 없음|워커 불필요|병렬 안 함|병렬하지 않",
    );
    if serial && has_any(text, SERIAL_REASONS) {
        return Vec::new();
    }
    let parallel = has_any(
        text,
        "multi-agent|subagent|sub-agent|parallel|병렬|병렬화|split|worker|워커",
    );
    let owned = has_any(text, "owned|owner|scope|소유 범위|담당 범위");
    let forbidden = has_any(
        text,
        "forbidden|do not touch|excluded|금지 범위|건드리지 않을 범위",
    );
    let contract = has_any(text, "contract|brief|input|output|계약|브리프|입력|출력");
    let acceptance = has_any(
        text,
        "acceptance|acceptance check|acceptance criteria|done means|인수 조건|완료 조건|수용 기준",
    );
    let integration_owner = ((text.contains("integration") || text.contains("통합"))
        && has_any(text, "owner|lead|integrator|담당|리드"))
        || text.contains("integration_owner")
        || text.contains("integration owner")
        || text.contains("통합 담당");
    let verification = has_any(
        text,
        "verification|verify|test|check|manual|smoke|검증|테스트|확인",
    );
    if parallel && owned && forbidden && contract && acceptance && integration_owner && verification
    {
        return Vec::new();
    }
    vec![format!(
        "multi-agent split decision evidence must state either serial/single-agent with a concrete \
reason, or parallel/subagent work with owned scope, forbidden scope, contract/brief, \
acceptance checks, integration owner, and verification. For the serial reason,{}",
        accepted(SERIAL_REASONS, 8)
    )]
}

fn multi_agent_roles(text: &str) -> Vec<String> {
    if (text.contains("lead") || text.contains("owner"))
        && has_any(text, "worker|builder|verifier|reviewer")
    {
        return Vec::new();
    }
    vec!["roles evidence must name the lead/owner role and worker/builder/verifier roles".into()]
}

fn multi_agent_write_scopes(text: &str) -> Vec<String> {
    if has_any(text, "owned|owner|write scope|writes:|scope:")
        && has_any(text, "forbidden|do not touch|excluded|read-only|readonly")
    {
        return Vec::new();
    }
    vec!["write scopes evidence must name owned write scope and forbidden/read-only scope".into()]
}

fn multi_agent_briefs(text: &str) -> Vec<String> {
    let checks = [
        ("worker", has_any(text, "worker|agent|task id")),
        ("role", text.contains("role")),
        ("owned", has_any(text, "owned|scope")),
        (
            "forbidden",
            has_any(text, "forbidden|do not touch|excluded"),
        ),
        (
            "contract",
            has_any(text, "contract|input|expected output|output"),
        ),
        ("acceptance", text.contains("acceptance")),
        (
            "verification",
            has_any(text, "verification|verify|test|check|smoke"),
        ),
    ];
    let missing: Vec<&str> = checks
        .iter()
        .filter(|(_, ok)| !ok)
        .map(|(n, _)| *n)
        .collect();
    if missing.is_empty() {
        return Vec::new();
    }
    vec![format!(
        "agent briefs evidence must include worker id, role, owned scope, forbidden scope, \
contract/output, acceptance checks, and verification; missing: {}",
        missing.join(", ")
    )]
}

fn multi_agent_integration_review(text: &str) -> Vec<String> {
    if has_any(text, "integration|merged|merge|combined")
        && has_any(text, "contract|drift|schema|route|state model|config")
        && has_any(text, "verification|verify|test|check|smoke|final")
    {
        return Vec::new();
    }
    vec!["integration review evidence must name integration/merge review, contract-drift check, and final verification".into()]
}

fn workspace_scope_checkpoint(text: &str) -> Vec<String> {
    let primary = has_any(
        text,
        "starting primary|primary repo|primary:|primary=|시작 primary|기준 repo",
    );
    let secondary = has_any(text, "secondary repo|secondary:|secondary=|source of truth|new source|추가 repo|소스 오브 트루스");
    let mode = has_any(
        text,
        "single-repo|single_repo|primary-led|primary_led|secondary read|secondary write|multi-session|multi_session|mode:|mode=|모드",
    );
    let verification = has_any(text, "verification|verify|test|smoke|check|검증|테스트");
    if primary && secondary && mode && verification {
        return Vec::new();
    }
    vec!["workspace scope checkpoint evidence must state the starting primary repo, secondary/source-of-truth repo, chosen mode, and cross-repo verification before writing to a secondary repo".into()]
}

fn cycle_contract(text: &str) -> Vec<String> {
    let cycle_type = has_any(
        text,
        "cycle type|cycle_type|cycle:|cycle=|implementation cycle|review cycle|review-response cycle|review response cycle|release cycle|docs sweep|refactor cycle|workflow setup cycle|사이클",
    );
    let scope = has_any(text, "input scope|input_scope|source of truth|source-of-truth|scope:|scope=|acceptance source|스코프|범위");
    let boundary = has_any(text, "allowed|forbidden|permission boundary|allowed changes|forbidden changes|do not touch|boundary|허용|금지");
    let verification = has_any(text, "acceptance|success criteria|verification|verify|test|check|scenario|criteria|검증|테스트|수용 기준");
    let stop = has_any(text, "stop condition|stop when|exit condition|done when|handoff when|iteration limit|중단 조건|완료 조건");
    let next = has_any(text, "next cycle|checkpoint|handoff|review separately|separate review|commit checkpoint|next:|다음|체크포인트|인계");
    if cycle_type && scope && boundary && verification && stop && next {
        return Vec::new();
    }
    vec!["cycle contract evidence must name the cycle type, input/source scope, allowed or forbidden change boundary, acceptance or verification method, stop condition, and next cycle/checkpoint or handoff".into()]
}
