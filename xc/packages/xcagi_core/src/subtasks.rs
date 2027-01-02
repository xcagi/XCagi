//! Codex wait_agent observes a wakeup. Only the frozen parent and original
//! SQL call can establish that the assigned employee performed this work.
use crate::context::{Meter, View};
use crate::cost::{remaining, Units};
use crate::outcomes::Receipt;
use crate::plan::{required, Record};

/// A failed read cannot authorize replay, but it need not serialize a different
/// employee's independent read. Unknown effects still fence the whole handoff.
pub fn independent_read<R: Record + Receipt>(
    old: &R,
    new: &R,
    readonly: impl FnOnce(&R, &R) -> Result<bool, R::Error>,
    settled: impl FnOnce(&R) -> Result<bool, R::Error>,
) -> Result<bool, R::Error> {
    let prior = required!(old, "metadata");
    let next = required!(new, "metadata");
    let contract = prior.field("subtask_contract")?;
    let incoming = next.field("subtask_contract")?;
    if !contract.field("relation")?.equals("handoff")?
        || !incoming.field("relation")?.equals("handoff")?
        || !matches!(
            required!(old, "status").string(),
            Some("failed" | "blocked")
        )
        || !prior.yes("non_retryable")?
        || required!(old, "llm_calls").truthy()?
    {
        return Ok(false);
    }
    let distinct = |a: R, b: R| -> Result<bool, R::Error> {
        Ok(a.is_string() && a.truthy()? && b.is_string() && b.truthy()? && !a.same(&b)?)
    };
    for key in ["employee_id", "run_id"] {
        if !distinct(contract.field(key)?, incoming.field(key)?)? {
            return Ok(false);
        }
    }
    let request = |meta: &R| {
        meta.field("plan")?
            .field("metadata")?
            .field("handoff_request")
    };
    if !distinct(request(&prior)?, request(&next)?)? {
        return Ok(false);
    }
    let only = |values: R| {
        values
            .list()
            .filter(|v| v.len() == 1)
            .and_then(|mut v| v.next())
    };
    let (Some(step), Some(call), Some(target)) = (
        only(required!(old, "steps")),
        only(required!(old, "tool_calls")),
        only(required!(new, "steps")),
    ) else {
        return Ok(false);
    };
    let output = required!(call, "output");
    Ok(
        required!(step, "step_id").same(&required!(call, "step_id"))?
            && required!(step, "status").equals("failed")?
            && required!(call, "status").equals("failed")?
            && output.no("success")?
            && required!(step, "output").same(&output)?
            && required!(call, "metadata")
                .field("verification_contract")?
                .yes("read_only")?
            && readonly(&required!(target, "tool_id"), &required!(target, "action"))?
            && settled(&step)?,
    )
}

pub fn call_matches<R: Record>(
    saved_step: &R,
    saved_call: &R,
    step: &R,
    call: &R,
    output: &R,
    digest: impl FnOnce(&R) -> Result<R, R::Error>,
) -> Result<bool, R::Error> {
    for key in ["step_id", "node_id", "tool_id", "action", "params"] {
        if required!(saved_step, key).different(&required!(step, key))?
            || required!(saved_call, key).different(&required!(call, key))?
        {
            return Ok(false);
        }
    }
    for key in ["call_id", "status", "output"] {
        if required!(saved_call, key).different(&required!(call, key))? {
            return Ok(false);
        }
    }
    let stored = required!(saved_call, "metadata");
    if !stored.dictionary()? {
        return Ok(false);
    }
    let live = required!(call, "metadata");
    let contract = stored.field("verification_contract")?;
    if !live.dictionary()?
        || !contract.truthy()?
        || contract.different(&live.field("verification_contract")?)?
        || required!(saved_step, "output").different(output)?
        || required!(saved_call, "output").different(output)?
    {
        return Ok(false);
    }
    let expected = digest(output)?;
    Ok(stored
        .field("verification_output_sha256")?
        .same(&expected)?
        && live.field("verification_output_sha256")?.same(&expected)?)
}

// Optional metadata has dict.get semantics; never coerce actor identities.
macro_rules! same {
    ($a:expr,$b:expr; $($key:ident)+) => {
        $($a.field(stringify!($key))?.same(&$b.field(stringify!($key))?)?)&&+
    };
}
/// Codex resume::load_suspended_child checks every stored parent edge.
/// A sibling shares its parent's goal; a revision shares the child's identity.
pub fn contract_link<R: Record + Meter>(
    prior: &R,
    next: &R,
    sibling: bool,
) -> Result<bool, R::Error> {
    use crate::plan::same_fields;
    if !same_fields(
        prior,
        next,
        &[
            "parent_task_id",
            "parent_run_id",
            "root_run_id",
            "owner_id",
            "tenant_id",
            "mod_id",
        ],
    )? {
        return Ok(false);
    }
    if sibling {
        return same_fields(prior, next, &["parent_goal_digest"]);
    }
    let Some(n) = required!(prior, "revision").count(1)? else {
        return Ok(false);
    };
    let Some(revision) = required!(next, "revision").count(1)? else {
        return Ok(false);
    };
    let Some(expected) = R::sum(&n, &prior.constant(1))? else {
        return Ok(false);
    };
    Ok(R::compare(&expected, &revision)?.is_eq()
        && required!(prior, "digest").same(&required!(next, "previous_digest"))?
        && same_fields(prior, next, &["task_id", "run_id", "relation"])?)
}

pub fn authority<R: View>(a: &R, b: &R, canonical: bool) -> Result<bool, R::Error> {
    Ok(a.is_object()
        && b.is_object()
        && same!(a,b; _actor_authorization _mod_authorization _credential_authorization)
        && (!canonical
            || same!(a,b; user_id tenant_id mod_id active_mod_id session_id conversation_id _conversation_revision)))
}

pub fn projection<R: Receipt>(data: &R, projected: &R, start: bool) -> Result<bool, R::Error> {
    Ok(data.is_object()
        && projected.is_object()
        && (data.same(projected)?
            || (start
                && data.field("execution_state")?.string() == Some("waiting_approval")
                && data.no("business_success")?
                && same!(data,projected; source employee_id task_id agent_run_id plan_id))))
}

type Match<R> = (Option<(R, R)>, &'static str);

/// Consume every repository read before authorizing a unique assignment.
pub fn child<R: Record>(
    children: impl IntoIterator<Item = Result<R, R::Error>>,
    parent: &R,
    step: &R,
    context: &R,
    employee: &R,
    validate: impl FnOnce(&R, &R) -> Result<R, R::Error>,
) -> Result<Match<R>, R::Error> {
    let changed = (None, "employee_native_scope_changed");
    let Some(step_id) = step.attribute("step_id")? else {
        return Ok(changed);
    };
    let Some(node_id) = step.attribute("node_id")? else {
        return Ok(changed);
    };
    let (mut matched, mut ambiguous) = (None, false);
    for item in children {
        let child = item?;
        if child.is_null() {
            continue;
        }
        let Some(meta) = child.attribute("metadata")? else {
            return Ok(changed);
        };
        if !meta.dictionary()? {
            return Ok(changed);
        }
        if !meta.field("runtime_type")?.equals("xiaox")? {
            continue;
        }
        let saved = meta.field("runtime_context")?;
        let present = saved.truthy()?;
        if present && !saved.dictionary()? {
            return Ok(changed);
        }
        if saved.field("step_id")?.same(&step_id)? && saved.field("node_id")?.same(&node_id)? {
            ambiguous |= matched.replace((child, saved)).is_some();
        }
    }
    if ambiguous {
        return Ok((None, "employee_native_child_ambiguous"));
    }
    let Some((child, saved)) = matched else {
        return Ok((None, ""));
    };
    let contract = validate(&child, parent)?;
    let Some(params) = step.attribute("params")? else {
        return Ok(changed);
    };
    if !params.dictionary()?
        || !within_scope(
            &contract, employee, &saved, parent, &child, &params, context,
        )?
    {
        return Ok(changed);
    }
    Ok((Some((child, contract)), ""))
}

fn within_scope<R: Record>(
    contract: &R,
    employee: &R,
    saved: &R,
    parent: &R,
    child: &R,
    params: &R,
    context: &R,
) -> Result<bool, R::Error> {
    Ok(!required!(contract, "employee_id").different(employee)?
        && !saved
            .field("run_id")?
            .different(&required!(parent, "run_id"))?
        && !required!(child, "message").different(&params.field("task")?)?
        && authority(saved, context, false)?)
}

/// Compare both the frozen graph and each actual step. Only missing fields
/// have defaults: an explicit null must not silently acquire a predecessor.
pub fn plan<R: Record>(
    raw: impl ExactSizeIterator<Item = R>,
    nodes: impl ExactSizeIterator<Item = R>,
    steps: impl ExactSizeIterator<Item = R>,
) -> Result<bool, R::Error> {
    if raw.len() == 0 || raw.len() != nodes.len() || steps.len() != nodes.len() {
        return Ok(false);
    }
    let mut parent = None;
    for (i, ((item, node), step)) in raw.zip(nodes).zip(steps).enumerate() {
        if !item.is_object() || !node.is_object() {
            return Ok(false);
        }
        let tool = item.field("tool_id")?;
        let action = item.field("action")?;
        let path = if tool.truthy()? {
            None
        } else {
            item.get("tool")?
        };
        let split = path
            .as_ref()
            .and_then(View::string)
            .and_then(|s| s.rsplit_once('.'));
        let id = item.get("step_id")?;
        let default_id = id.is_none().then(|| format!("s{}", i + 1));
        let params = item.get("params")?;
        let deps = item.get("depends_on")?;
        let mut next = None;
        for key in ["node_id", "tool_id", "action", "params", "depends_on"] {
            let value = required!(step, key);
            let matches = |v: &R| -> Result<bool, R::Error> {
                let expected = match key {
                    "node_id" => match &id {
                        Some(id) => id,
                        None => return v.matches_id(default_id.as_deref().unwrap()),
                    },
                    "tool_id" => match split {
                        Some((name, _)) => return v.matches_id(name),
                        None => &tool,
                    },
                    "action" => match split {
                        Some((_, op)) => return v.matches_id(op),
                        None => &action,
                    },
                    "params" => match &params {
                        Some(p) => p,
                        None => return Ok(v.is_object() && !v.truthy()?),
                    },
                    _ => match &deps {
                        Some(d) => d,
                        None => {
                            let mut ids = parent.iter();
                            return Ok(v.is_list()
                                && !v.any(|dep| match ids.next() {
                                    None => Ok(true),
                                    Some(id) => dep.different(id),
                                })?
                                && ids.next().is_none());
                        }
                    },
                };
                Ok(!v.different(expected)?)
            };
            if !matches(&value)? || !matches(&node.field(key)?)? {
                return Ok(false);
            }
            if key == "node_id" {
                next = Some(value)
            }
        }
        parent = next;
    }
    Ok(true)
}

/// A Codex wait notification only wakes the parent. Require the version,
/// action and original child binding before promoting or replacing a goal.
pub fn hierarchy_bound_receipt<R: Record + Receipt + Meter>(
    call: &R,
    capability: &R,
    version: R,
    repair: bool,
) -> Result<bool, R::Error> {
    use crate::runtime_receipts::{bound_ids, Binding};
    let (Some(revision), Some(current)) = (
        call.field("hierarchy_plan_version")?.count(1)?,
        version.count(1)?,
    ) else {
        return Ok(false);
    };
    let receipt = call.field("receipt")?;
    let expected = if repair { "failed" } else { "completed" };
    if R::compare(&revision, &current)?.is_gt()
        || !call.field("state")?.equals(expected)?
        || !receipt.field("status")?.equals(expected)?
        || !capability.field("tool_id")?.is_string()
        || !capability.field("action")?.is_string()
        || !same!(call, capability; tool_id action)
        || !call.field("child_task_id")?.is_string()
        || !call.field("child_run_id")?.is_string()
        || !bound_ids(call, &receipt, Binding::Complete)?
    {
        return Ok(false);
    }
    if repair {
        let fingerprint = call.field("fingerprint")?;
        // Nested execution envelopes must still prove absence of effects.
        Ok(fingerprint.is_string()
            && fingerprint.truthy()?
            && receipt.yes("definitive_failure")?
            && !receipt.marked("artifacts")?)
    } else {
        Ok(receipt.yes("success")? && receipt.yes("verified")?)
    }
}

pub fn child_settled<R: Record>(row: &R) -> Result<bool, R::Error> {
    if !row.field("state")?.equals("completed")? {
        return Ok(false);
    }
    let receipt = row.field("receipt")?;
    Ok(receipt.truthy()? && receipt.dictionary()? && receipt.field("success")?.is_true())
}

/// A posted child receipt releases its ceiling, not its actual spend.
/// Alias rows describe the same task: take the maximum of each ledger
/// column independently. Subtract successively to avoid overflowing a sum.
pub fn child_commitment<R, U: Units, I: Iterator<Item = R>>(
    spent: U,
    ceiling: Option<U>,
    aliases: impl Fn() -> I,
    settled: impl Fn(&R) -> Result<bool, U::Error>,
    terminal: impl FnOnce() -> Result<bool, U::Error>,
    bounded: impl FnOnce() -> Result<bool, U::Error>,
    posted: impl Fn(&R, &'static str) -> Result<U, U::Error>,
) -> Result<Option<U>, U::Error> {
    let mut obligation = spent;
    let mut released = false;
    for row in aliases() {
        if settled(&row)? {
            released = true;
            break;
        }
    }
    if !released && !terminal()? {
        match ceiling {
            Some(limit) if obligation.below(&limit)? => obligation = limit,
            None if bounded()? => return Ok(None),
            _ => (),
        }
    }
    for key in ["accounted_cost_units", "reservation_units"] {
        let mut peak = obligation.zero();
        for row in aliases() {
            let amount = posted(&row, key)?;
            if peak.below(&amount)? {
                peak = amount;
            }
        }
        obligation = remaining(&obligation, &peak)?;
    }
    Ok(Some(obligation))
}

#[cfg_attr(feature = "python", pyo3::pyfunction)]
pub fn subtask_stopped(status: &str, resuming: bool, state: Option<&str>) -> bool {
    matches!(status, "cancelled" | "rejected")
        || (status == "paused" && !resuming)
        || matches!(
            state,
            Some("cancelled" | "cancel_requested" | "paused" | "pause_requested")
        )
}

type Limits<U> = (Option<U>, Option<U>);
type Refusal = (&'static str, &'static str);
const INVALID: Refusal = (
    "subtask_binding_changed",
    "子任务合同的身份、执行者或父目标已改变",
);
const STOPPED: Refusal = ("subtask_parent_stopped", "原任务或父任务已停止或暂停");
const DENIED: Refusal = ("subtask_action_denied", "动作不在冻结子任务合同范围内");
const EXPIRED: Refusal = (
    "subtask_deadline_exceeded",
    "原任务截止时间已到，未开始新操作",
);
const EXPANDED: Refusal = ("subtask_budget_changed", "子任务预算不得在恢复时扩张");

fn permits<R: Record>(contract: &R, action: &str) -> Result<bool, R::Error> {
    let deny = required!(contract, "forbidden_actions");
    Ok(deny.is_list()
        && required!(contract, "allowed_actions").any(|a| a.matches_id(action))?
        && !deny.any(|a| a.matches_id(action))?)
}

/// Like Codex child_config, refresh runtime authority on resume. An action
/// belongs to the leaf; ceilings, deadlines and controls apply at each level.
/// Defer higher SQL reads until the current edge has passed every check.
pub fn execution<R: Record + Meter>(
    mut run: R,
    action: &str,
    admitting: bool,
    stopped: impl Fn(&R) -> Result<bool, R::Error>,
    binding: impl Fn(&R) -> Result<Option<(R, R)>, R::Error>,
    expired: impl Fn(&R) -> Result<bool, R::Error>,
    limits: impl Fn(&R, &R) -> Result<Limits<R::Count>, R::Error>,
) -> Result<Option<Refusal>, R::Error> {
    let mut visited = std::collections::HashSet::new();
    for depth in 0..64 {
        let (Some(id), Some(status), Some(meta)) = (
            run.attribute("run_id")?,
            run.attribute("status")?,
            run.attribute("metadata")?,
        ) else {
            return Ok(Some(INVALID));
        };
        let (Some(key), Some(status)) = (id.string(), status.string()) else {
            return Ok(Some(INVALID));
        };
        if !visited.insert(key.to_owned()) {
            return Ok(Some(("subtask_parent_cycle", "子任务祖先关系存在循环")));
        }
        let control = meta.field("control")?;
        let state = control.field("state")?;
        if !meta.is_object()
            || (control.truthy()? && !control.is_object())
            || (!state.is_null() && !state.is_string())
        {
            return Ok(Some(INVALID));
        }
        if stopped(&id)? || subtask_stopped(status, admitting && depth == 0, state.string()) {
            return Ok(Some(STOPPED));
        }
        let Some((parent, contract)) = binding(&run)? else {
            return Ok(None);
        };
        if depth == 0 && !action.is_empty() && !permits(&contract, action)? {
            return Ok(Some(DENIED));
        }
        if expired(&contract)? {
            return Ok(Some(EXPIRED));
        }
        match limits(&meta, &contract)? {
            (Some(cap), Some(now)) if !R::compare(&cap, &now)?.is_lt() => (),
            (Some(_), _) => return Ok(Some(EXPANDED)),
            (None, _) => (),
        }
        run = parent;
    }
    Ok(Some(("subtask_ancestry_limit", "子任务祖先深度超限")))
}

/// As in Codex child_config, start from current authority. Discovery and
/// delegated recovery reads are ceilings, never implicit task requirements.
#[cfg_attr(feature = "python", pyo3::pyfunction)]
pub fn subtask_actions(
    catalogue: Vec<String>,
    mut required: Vec<String>,
    recovery: Vec<String>,
    granted: Option<Vec<String>>,
) -> Option<(Vec<String>, Vec<String>, Vec<String>)> {
    use std::collections::BTreeSet;
    let catalogue: BTreeSet<_> = catalogue.into_iter().collect();
    if required.is_empty() {
        required = granted.clone().unwrap_or_default();
    }
    let mut allowed = granted.map_or_else(|| catalogue.clone(), |v| v.into_iter().collect());
    allowed.extend(recovery);
    if !required.iter().all(|a| allowed.contains(a)) {
        return None;
    }
    required.sort_unstable();
    required.dedup();
    let forbidden = catalogue.difference(&allowed).cloned().collect();
    Some((allowed.into_iter().collect(), required, forbidden))
}

/// Codex TurnState consumes one pending input. SQL replay must also preserve
/// its event prefix, owner, field scope and the adjacent observation identity.
pub fn answer_valid<R: crate::surface::Source + crate::dimensions::RunData>(
    run: &R,
    previous: &R,
    dump: impl Fn(&R) -> Result<R, R::Error>,
    exact_text: impl Fn(&R) -> bool,
) -> Result<bool, R::Error> {
    const ANSWER: &str = "step.clarification_answered";
    let status = run.attr("status")?;
    if !previous.attr("status")?.equals("waiting_user")?
        || !(status.equals("queued")? || status.equals("waiting_user")?)
    {
        return Ok(false);
    }
    let (events, prior) = (run.attr("events")?, previous.attr("events")?);
    let (Some(mut tail), Some(prefix)) = (events.list(), prior.list()) else {
        return Ok(false);
    };
    let offset = prefix.len();
    for old in prefix {
        let Some(new) = tail.next() else {
            return Ok(false);
        };
        if dump(&new)?.different(&dump(&old)?)? {
            return Ok(false);
        }
    }
    let (Some(event), Some(observation)) = (tail.next(), tail.next()) else {
        return Ok(false);
    };
    for (pos, row) in [(offset + 1, &event), (offset + 2, &observation)] {
        let seq = row.attr("sequence")?;
        if !seq.index(0)? && !seq.index(pos)? {
            return Ok(false);
        }
    }
    let observation_id = observation.attr("event_id")?;
    if !event.attr("event_type")?.equals(ANSWER)?
        || event.attr("event_id")?.same(&observation_id)?
        || event.attr("run_id")?.different(&previous.attr("run_id")?)?
    {
        return Ok(false);
    }
    if !observation
        .attr("event_type")?
        .equals("observation.recorded")?
    {
        return Ok(false);
    }
    for row in tail {
        if row.attr("event_id")?.same(&observation_id)? || row.attr("event_type")?.equals(ANSWER)? {
            return Ok(false);
        }
    }
    let data = event.attr("data")?;
    let answer = data.field("answer")?;
    if data
        .field("answered_by")?
        .different(&previous.attr("user_id")?)?
        || !answer.is_object()
        || answer.size()? != 3
        || !answer.field("parameters")?.is_object()
        || !(answer.yes("confirmed")? || answer.no("confirmed")?)
    {
        return Ok(false);
    }
    let Some(step) = crate::plan::clarification::question(previous, &data.field("step_id")?)?
    else {
        return Ok(false);
    };
    let allowed = answer.field("allowed_fields")?;
    let Some(mut names) = allowed.list() else {
        return Ok(false);
    };
    let mut declared = std::collections::HashSet::new();
    for row in step
        .attr("output")?
        .field("fields")?
        .list()
        .into_iter()
        .flatten()
    {
        if let Some(key) = row.field("key")?.string() {
            declared.insert(key.to_owned());
        }
    }
    Ok(names.all(|name| exact_text(&name) && name.string().is_some_and(|s| declared.contains(s))))
}

#[cfg(feature = "python")]
pub(crate) use python::register;
#[cfg(feature = "python")]
mod authority;
#[cfg(feature = "python")]
mod python {
    use crate::context::View;
    use crate::verification::Row;
    use pyo3::{
        prelude::*,
        types::{PyDict, PyList},
    };
    type Value<'py> = Bound<'py, PyAny>;

    type Changes<'p> = Option<Vec<(Row<'p>, Value<'p>)>>;

    // Codex resume validates the saved child before reactivation. Only host
    // policy annotations may drift here. Parameter changes need receipt readback.
    #[pyfunction]
    fn subtask_input_changes<'p>(current: &Row<'p>, frozen: &Value<'p>) -> PyResult<Changes<'p>> {
        let mut changes = Vec::new();
        if current.as_any().eq(frozen)? {
            return Ok(Some(changes));
        }
        let now = current.as_any().field("nodes")?;
        let prior = frozen.field("nodes")?;
        let (Some(nodes), Some(original)) = (now.list(), prior.list()) else {
            return Ok(None);
        };
        let envelope = current.copy()?;
        envelope.set_item("nodes", &prior)?;
        if nodes.len() != original.len() || envelope.as_any().ne(frozen)? {
            return Ok(None);
        }
        for (actual, expected) in nodes.zip(original) {
            if actual.eq(&expected)? {
                continue;
            }
            let (Ok(a), Ok(b)) = (actual.cast::<PyDict>(), expected.cast::<PyDict>()) else {
                return Ok(None);
            };
            let (left, right) = (a.copy()?, b.copy()?);
            for key in ["risk", "idempotent"] {
                left.set_item(key, actual.py().None())?;
                right.set_item(key, actual.py().None())?;
            }
            if let (Some(new), Some(old)) = (a.get_item("params")?, b.get_item("params")?) {
                if new.ne(&old)? {
                    left.set_item("params", old)?;
                    changes.push((b.clone(), new));
                }
            }
            if left.as_any().ne(&right)? {
                return Ok(None);
            }
        }
        Ok(Some(changes))
    }

    #[pyfunction]
    fn subtask_answer_valid<'p>(run: &Value<'p>, previous: &Value<'p>) -> PyResult<bool> {
        super::answer_valid(
            run,
            previous,
            |row| row.call_method0("to_dict"),
            |name| name.is_exact_instance_of::<pyo3::types::PyString>(),
        )
    }

    // SQL checks the live actor, parent approval, call and exact release graph.
    // A dependency contract cannot describe a second employee execution.
    fn architect_dependencies(contract: &Value<'_>) -> PyResult<bool> {
        let input = contract.getattr("input_data")?;
        let plan = input.field("plan_id")?;
        let nodes = input.field("nodes")?;
        let (Some(id), Some(nodes)) = (plan.string(), nodes.list()) else {
            return Ok(false);
        };
        if contract.getattr("employee_id")?.ne("top-architect")?
            || !id
                .strip_prefix("emp-collab-")
                .is_some_and(|s| s.len() == 32 && s.bytes().all(|b| b.is_ascii_hexdigit()))
            || contract.getattr("task_id")?.ne(format!("task_{id}"))?
            || input.field("assignments")?.is_truthy()?
            || nodes.len() == 0
        {
            return Ok(false);
        }
        for node in nodes {
            if node.field("tool_id")?.ne("employee")? || node.field("action")?.ne("context")? {
                return Ok(false);
            }
        }
        Ok(true)
    }

    // Check the child against its declared parent before linking revisions.
    // As in Codex agent/control/resume, identity validation grants no authority.
    #[pyfunction]
    fn coherent_subtask<'p>(contract: &Value<'p>) -> PyResult<()> {
        use pyo3::{exceptions::PyValueError, types::PySet};
        let invalid = |reason: &'static str| Err(PyValueError::new_err(reason));
        let task = contract.getattr("task_id")?;
        let relation = contract.getattr("relation")?;
        let same_task = task.eq(contract.getattr("parent_task_id")?)?;
        if contract
            .getattr("run_id")?
            .eq(contract.getattr("parent_run_id")?)?
            || (same_task && relation.eq("subtask")?)
            || (!same_task && relation.eq("continuation")?)
        {
            return invalid("child identity must differ from its parent");
        }
        let tenant = contract.getattr("tenant_id")?;
        let allowed = contract.getattr("allowed_actions")?;
        if tenant.ne(tenant.call_method0("strip")?)?
            || (!tenant.is_truthy()?
                && (relation.ne("subtask")?
                    || contract.getattr("mod_id")?.is_truthy()?
                    || allowed.len()? != 1
                    || match allowed.get_item(0)?.string() {
                        Some("super_employee.develop" | "employee.execute") => false,
                        Some("employee.context") => !architect_dependencies(contract)?,
                        _ => true,
                    }
                    || contract.getattr("required_capabilities")?.ne(&allowed)?))
        {
            return invalid(
                "tenantless scope requires a single reserved platform management action",
            );
        }
        if contract.getattr("revision")?.eq(1)? != contract.getattr("previous_digest")?.is_none() {
            return invalid("a revision must link its previous frozen digest");
        }
        let set = contract.py().get_type::<PySet>();
        let unique = |items: &Value<'p>| {
            let keys = set.call1((items,))?;
            if keys.len()? != items.len()? {
                return Err(PyValueError::new_err(
                    "contract identity lists must be unique",
                ));
            }
            Ok(keys)
        };
        let dependencies = unique(&contract.getattr("dependency_task_ids")?)?;
        let permitted = unique(&allowed)?;
        let forbidden = unique(&contract.getattr("forbidden_actions")?)?;
        if dependencies.contains(task)? {
            return invalid("a task cannot depend on itself");
        }
        if !permitted
            .call_method1("isdisjoint", (forbidden,))?
            .is_truthy()?
        {
            return invalid("an action cannot be both allowed and forbidden");
        }
        Ok(())
    }

    #[pyfunction]
    fn subtask_delivery_kind(run: &Value<'_>, schema: &Value<'_>) -> PyResult<&'static str> {
        if !schema.is_truthy()? {
            return Ok("envelope");
        }
        let kind = run.getattr("metadata")?.field("runtime_type")?;
        Ok(if kind.eq("xiaox")? {
            "json_text"
        } else {
            "node_outputs"
        })
    }

    #[pyfunction]
    fn subtask_next_attempt(
        task: &Value<'_>,
        prior: &Value<'_>,
        parent: &Value<'_>,
        current: bool,
    ) -> PyResult<bool> {
        let next = prior.get_item("attempt")?.add(1)?;
        if task.get_item("attempt")?.ne(next)? {
            return Ok(false);
        }
        if !current {
            return Ok(true);
        }
        let status = parent.getattr("status")?;
        Ok(matches!(
            status.string(),
            Some("completed" | "failed" | "blocked")
        ))
    }

    type Readers<'p> = (Value<'p>, Value<'p>, Value<'p>, Value<'p>);
    type Checks<'p> = (Value<'p>, Value<'p>, Value<'p>);

    // Codex resume::load_suspended_child rechecks stored parent edges. Validate the
    // frozen SQL assignment before any child can use the parent's authority.
    #[pyfunction]
    fn subtask_binding<'p>(
        run: &Value<'p>,
        parent: &Value<'p>,
        contract: &Value<'p>,
        current: bool,
        readers: Readers<'p>,
        checks: Checks<'p>,
    ) -> PyResult<Option<super::Refusal>> {
        use pyo3::{intern, types::PySet};
        let py = run.py();
        let (identity, scope, workspace, goal) = readers;
        let (inputs, assignment, validate) = checks;
        let fallback =
            |v: Value<'p>, default| -> PyResult<_> { Ok(if v.is_truthy()? { v } else { default }) };
        let empty = PyDict::new(py).into_any();
        let runtime = run.getattr("metadata")?.field("runtime_context")?;
        let context = fallback(runtime, empty.clone())?;
        let task = identity.call1((run,))?;
        let prior = identity.call1((parent,))?;
        let actor = scope.call1((run,))?;
        let parent_id = parent.getattr("run_id")?;
        let attr = |key: &str| contract.getattr(key);
        let get = |key| context.call_method1(intern!(py, "get"), (key,));
        let invalid = Some(super::INVALID);
        if attr("run_id")?.ne(run.getattr("run_id")?)?
            || attr("task_id")?.ne(task.get_item("task_id")?)?
            || attr("parent_run_id")?.ne(&parent_id)?
            || attr("parent_task_id")?.ne(prior.get_item("task_id")?)?
            || actor.ne((attr("owner_id")?, attr("tenant_id")?, attr("mod_id")?))?
            || actor.ne(scope.call1((parent,))?)?
            || attr("root_run_id")?.ne(fallback(prior.field("root_run_id")?, parent_id)?.str()?)?
        {
            return Ok(invalid);
        }
        for key in ["parent_run_id", "parent_task_id", "task_id", "root_run_id"] {
            if get(key)?.ne(attr(key)?)? {
                return Ok(invalid);
            }
        }
        let employee = fallback(get("employee_id")?, intern!(py, "").clone().into_any())?;
        if task.field("root_run_id")?.ne(attr("root_run_id")?)?
            || employee.str()?.as_any().ne(attr("employee_id")?)?
            || attr("workspace")?
                .call_method0("model_dump")?
                .ne(workspace.call1((run,))?)?
            || (current && attr("parent_goal_digest")?.ne(goal.call1((parent,))?)?)
        {
            return Ok(invalid);
        }
        let deny = |code, reason| Ok(Some((code, reason)));
        if !inputs.call1((run, contract))?.is_truthy()?
            || attr("objective")?.ne(run.getattr("message")?)?
        {
            return deny("subtask_input_changed", "子任务冻结目标或输入已改变");
        }
        if attr("relation")?.eq("continuation")?
            && !subtask_next_attempt(&task, &prior, parent, current)?
        {
            return deny(
                "subtask_continuation_invalid",
                "原任务续办身份或前次执行状态已变化",
            );
        }
        let row = assignment.call1((parent, context))?;
        let field = |key| row.call_method1(intern!(py, "get"), (key,));
        let schema = fallback(field("output_schema")?, empty)?;
        let kind = subtask_delivery_kind(run, &schema)?;
        if attr("delivery_schema")?.ne(schema)? || attr("delivery_kind")?.ne(kind)? {
            return deny("subtask_delivery_changed", "子任务交付协议与原父派工不一致");
        }
        let changed = || {
            deny(
                "subtask_assignment_changed",
                "子任务与原父派工的身份或依赖不一致",
            )
        };
        let required = field("required_capabilities")?;
        let deps = fallback(field("dependency_task_ids")?, PyList::empty(py).into_any())?;
        if attr("dependency_task_ids")?.ne(deps)? {
            return changed();
        }
        if row.is_truthy()? {
            for key in ["task_id", "employee_id", "objective"] {
                if field(key)?.ne(attr(key)?)? {
                    return changed();
                }
            }
            if required.is_truthy()? {
                let unique = py.get_type::<PySet>().call1((required,))?;
                let sorted = py.get_type::<PyList>().call1((unique,))?;
                sorted.call_method0("sort")?;
                if sorted.ne(attr("required_capabilities")?)? {
                    return changed();
                }
            }
        }
        validate.call1((contract,))?;
        if attr("cancel_policy")?.ne("propagate")? {
            return deny("subtask_detach_unsupported", "子任务必须服从原父任务控制");
        }
        Ok(None)
    }

    #[pyfunction]
    fn subtask_contract_link<'p>(
        prior: &Value<'p>,
        next: &Value<'p>,
        sibling: bool,
    ) -> PyResult<bool> {
        super::contract_link(prior, next, sibling)
    }

    #[pyfunction]
    fn subtask_context_matches<'p>(prior: &Row<'p>, next: &Row<'p>) -> PyResult<bool> {
        let (a, b) = (prior.as_any(), next.as_any());
        Ok(
            same!(a,b; task_id parent_task_id parent_run_id root_run_id employee_id
            workspace_root workspace_path workspace_id worktree_path cwd workspace_isolation workspace),
        )
    }

    #[pyfunction]
    fn independent_handoff_read<'p>(
        old: &Value<'p>,
        new: &Value<'p>,
        lookup: &Value<'p>,
        settled: &Value<'p>,
    ) -> PyResult<bool> {
        super::independent_read(
            old,
            new,
            |tool, action| {
                let spec = lookup.call1((tool, action))?;
                Ok(!spec.is_none() && spec.getattr("read_only")?.is_true())
            },
            |step| settled.call1((step,))?.extract(),
        )
    }

    #[pyfunction]
    fn subtask_execution<'py>(
        run: Value<'py>,
        action: &str,
        admitting: bool,
        stopped: &Value<'py>,
        binding: &Value<'py>,
        expired: &Value<'py>,
        budget: &Value<'py>,
    ) -> PyResult<Option<super::Refusal>> {
        super::execution(
            run,
            action,
            admitting,
            |id| stopped.call1((id,))?.is_truthy(),
            |r| binding.call1((r,))?.extract(),
            |c| expired.call1((c,))?.is_truthy(),
            |meta, c| {
                let cap = c.getattr("budget")?.getattr("cost_units")?;
                let now = budget.call1((meta, meta.field("runtime_context")?))?;
                Ok((cap.extract()?, now.extract()?))
            },
        )
    }

    #[pyfunction]
    fn hierarchy_bound_receipt<'py>(
        call: &Value<'py>,
        capability: &Value<'py>,
        version: Value<'py>,
        repair: bool,
    ) -> PyResult<bool> {
        super::hierarchy_bound_receipt(call, capability, version, repair)
    }

    #[pyfunction]
    fn subtask_limit<'py>(
        parent: Value<'py>,
        allocated: &Value<'py>,
        requested: Option<Value<'py>>,
    ) -> PyResult<Option<Value<'py>>> {
        let grant = requested.unwrap_or_else(|| parent.clone());
        if parent.lt(&grant)? {
            return Ok(None);
        }
        // Already reserved native claims need no second debit.
        let used = allocated.call0()?;
        if !used.is_none() {
            let left = super::remaining(&parent, &used)?;
            if left.lt(&grant)? {
                return Ok(Some(left));
            }
        }
        Ok(Some(grant))
    }

    #[pyfunction(signature=(child, spent, ceiling, aliases, reconcile, bounded, posted))]
    fn child_commitment<'py>(
        child: &Value<'py>,
        spent: Value<'py>,
        ceiling: Option<Value<'py>>,
        aliases: &Bound<'py, PyList>,
        reconcile: &Value<'py>,
        bounded: &Value<'py>,
        posted: &Value<'py>,
    ) -> PyResult<Option<Value<'py>>> {
        super::child_commitment(
            spent,
            ceiling,
            || aliases.iter(),
            super::child_settled,
            || {
                Ok(matches!(
                    child.getattr("status")?.string(),
                    Some("completed" | "cancelled" | "rejected" | "failed")
                ) && !reconcile.call1((child,))?.is_truthy()?)
            },
            || bounded.call0()?.is_truthy(),
            |row, key| posted.call1((row, key)),
        )
    }

    /// Codex control/budget accounts for a shared parent once. Index original
    /// aliases before SQL reads, then stop at the first unknown commitment.
    #[pyfunction]
    fn child_commitments<'p>(
        parent: &Value<'p>,
        calls: &Value<'p>,
        snapshot: &Value<'p>,
        reconcile: &Value<'p>,
        bounded: &Value<'p>,
        posted: &Value<'p>,
    ) -> PyResult<Option<Value<'p>>> {
        use pyo3::intern;
        let py = calls.py();
        let groups = PyDict::new(py);
        let key = intern!(py, "child_task_id");
        for row in calls.try_iter()? {
            let row = row?;
            let task = if let Ok(data) = row.cast_exact::<PyDict>() {
                let Some(id) = data.get_item(key)? else {
                    continue;
                };
                id
            } else {
                row.call_method1(intern!(py, "get"), (key,))?
            };
            if !task.is_string() {
                continue;
            }
            if let Some(rows) = groups.get_item(&task)? {
                rows.cast::<PyList>()?.append(row)?;
            } else {
                // Appending leaves room for aliases without immediately resizing.
                let rows = PyList::empty(py);
                rows.append(row)?;
                groups.set_item(task, rows)?;
            }
        }
        let mut total = 0i32.into_pyobject(py)?.into_any();
        let meta = parent.getattr(intern!(py, "metadata"))?;
        let children = if let Ok(data) = meta.cast_exact::<PyDict>() {
            dict_field!(data, "child_results")
        } else {
            meta.call_method1(intern!(py, "get"), (intern!(py, "child_results"),))?
        };
        if !children.is_truthy()? {
            return Ok(Some(total));
        }
        let empty = PyList::empty(py);
        for item in children.try_iter()? {
            let (child, spent, limit, task): (Value, Value, Option<Value>, Value) =
                snapshot.call1((item?,))?.extract()?;
            let group = groups.get_item(task)?;
            let aliases = group.as_ref().map_or(Ok(&empty), |v| v.cast::<PyList>())?;
            let Some(amount) =
                child_commitment(&child, spent, limit, aliases, reconcile, bounded, posted)?
            else {
                return Ok(None);
            };
            total = total.add(amount)?;
        }
        Ok(Some(total))
    }

    #[pyfunction]
    fn employee_runtime_events<'p>(run: &Value<'p>) -> PyResult<Bound<'p, PyList>> {
        let events = PyList::empty(run.py());
        for entry in run.getattr("events")?.try_iter()? {
            let event = entry?;
            let kind = event.getattr("event_type")?;
            if kind
                .call_method1("startswith", ("runtime.",))?
                .is_truthy()?
            {
                events.append(event.call_method0("to_dict")?)?;
            }
        }
        Ok(events)
    }

    /// A Codex wait wakeup is not completion. Only the original SQL proof
    /// can promote a retained admission to a verified employee delivery.
    #[pyfunction]
    fn native_employee_receipt<'p>(
        output: &Row<'p>,
        child: &Value<'p>,
        proof: &Row<'p>,
        steps: &Bound<'p, pyo3::types::PyType>,
        public: &Value<'p>,
    ) -> PyResult<(&'static str, Option<Row<'p>>)> {
        use crate::envelopes::python_rows;
        use crate::outcomes::{Outcome, Receipt};
        let changed = ("changed", None);
        let mut original = None;
        for item in python_rows(output, steps, false) {
            let row = item?;
            if row.field("runtime")?.eq("xiaox")?
                && row.field("handler")?.eq("agent")?
                && original.replace(row).is_some()
            {
                return Ok(changed);
            }
        }
        let Some(row) = original else {
            return Ok(changed);
        };
        let result = child.getattr("final_output")?.field("xiaox_result")?;
        if row.field("run_id")?.ne(child.getattr("run_id")?)? || !result.is_truthy()? {
            return Ok(changed);
        }
        let expected = public.call1((result,))?;
        if !expected.is_truthy()? {
            return Ok(changed);
        }
        let actual = row.cast::<PyDict>()?.copy()?;
        actual.call_method1("pop", ("deduplicated", output.py().None()))?;
        let events = row.field("run_events")?;
        let saved = expected.field("run_events")?;
        if events.ne(&saved)? {
            // Lease release may append events after the host's display snapshot.
            let Ok(prefix) = events.cast::<PyList>() else {
                return Ok(changed);
            };
            let projected = public.call1((employee_runtime_events(child)?,))?;
            if prefix.ne(projected.cast::<PyList>()?.get_slice(0, prefix.len()))? {
                return Ok(changed);
            }
            actual.set_item("run_events", saved)?;
        }
        let pending = |s: &str| {
            matches!(
                s,
                "queued" | "running" | "waiting_approval" | "waiting_input"
            )
        };
        let retained = if row.no("business_completed")? {
            let nested = python_rows(row.cast()?, steps, false);
            pending(Outcome::scan(nested, true, true)?.project().1)
        } else {
            false
        };
        if actual.as_any().ne(&expected)? && !retained {
            return Ok(changed);
        }
        let proof = proof.as_any();
        if proof.yes("success")? && child.getattr("status")?.eq("completed")? {
            Ok(("completed", Some(expected.cast_into::<PyDict>()?)))
        } else if proof.field("status")?.string().is_some_and(pending) {
            Ok(("pending", None))
        } else {
            Ok(("unverified", None))
        }
    }

    /// Like Codex list_agents, observe one snapshot by identity. A later attempt
    /// supersedes earlier evidence even when denied. Never reuse the index across reads.
    #[pyfunction]
    fn employee_step_evidence<'p>(
        child: &Value<'p>,
        planned: &Value<'p>,
        read: &Value<'p>,
        canonical: bool,
    ) -> PyResult<(&'static str, Bound<'p, PyList>)> {
        use crate::{reverify::by_step, runtime_receipts::attr, verification::business_completion};
        use pyo3::intern;
        let latest = by_step(&attr!(child, "tool_calls"))?;
        let checks = PyList::empty(child.py());
        let mut business = canonical;
        for item in planned.try_iter()? {
            let step = item?;
            let Some(call) = latest.get_item(attr!(step, "step_id"))? else {
                return Ok(("denied", PyList::empty(child.py())));
            };
            let report = read.call1((step, call))?;
            if report.is_none() {
                return Ok(("denied", PyList::empty(child.py())));
            }
            if !report.field("accepted")?.is_true() {
                return Ok(("unverified", PyList::empty(child.py())));
            }
            business = business && business_completion(&report)?;
            checks.call_method1("extend", (report.get_item("checks")?,))?;
        }
        let status = if !canonical {
            "accepted"
        } else if checks.is_empty() {
            "unverified"
        } else if business {
            "business"
        } else if checks.as_any().any(|check| {
            Ok(check.field("source")?.eq("super_employee_outbox")?
                || check
                    .field("evidence")?
                    .field("completion_scope")?
                    .eq("external_tool_receipt")?)
        })? {
            "external"
        } else {
            "incomplete"
        };
        Ok((status, checks))
    }

    #[pyfunction]
    fn employee_call_matches<'py>(
        saved_step: &Value<'py>,
        saved_call: &Value<'py>,
        step: &Value<'py>,
        call: &Value<'py>,
        output: &Value<'py>,
        digest: &Value<'py>,
    ) -> PyResult<bool> {
        super::call_matches(saved_step, saved_call, step, call, output, |value| {
            digest.call1((value,))
        })
    }
    #[pyfunction]
    fn employee_authority_matches<'py>(
        a: &Row<'py>,
        b: &Row<'py>,
        canonical: bool,
    ) -> PyResult<bool> {
        super::authority(a.as_any(), b.as_any(), canonical)
    }
    #[pyfunction]
    fn employee_projection_matches<'py>(
        data: &Row<'py>,
        projected: &Row<'py>,
        start: bool,
    ) -> PyResult<bool> {
        super::projection(data.as_any(), projected.as_any(), start)
    }
    #[pyfunction]
    fn native_employee_child<'py>(
        children: &Value<'py>,
        parent: &Value<'py>,
        step: &Value<'py>,
        context: &Row<'py>,
        employee: &Value<'py>,
        validate: &Value<'py>,
    ) -> PyResult<super::Match<Value<'py>>> {
        super::child(
            children.try_iter()?,
            parent,
            step,
            context.as_any(),
            employee,
            |c, p| validate.call1((c, p)),
        )
    }
    #[pyfunction]
    fn employee_plan_matches<'py>(
        raw: &Value<'py>,
        plan: &Value<'py>,
        steps: &Bound<'py, PyList>,
    ) -> PyResult<bool> {
        let (Ok(raw), Ok(nodes)) = (raw.cast::<PyList>(), plan.cast::<PyList>()) else {
            return Ok(false);
        };
        super::plan(raw.iter(), nodes.iter(), steps.iter())
    }

    native_functions!(pub(crate) register;
        super::authority::hierarchy_authority, subtask_input_changes, subtask_answer_valid,
        coherent_subtask, subtask_contract_link, subtask_context_matches, independent_handoff_read,
        hierarchy_bound_receipt, super::subtask_actions, subtask_limit, super::subtask_stopped,
        subtask_execution, child_commitment, native_employee_child, employee_call_matches, native_employee_receipt, employee_runtime_events,
        employee_authority_matches, employee_projection_matches, employee_plan_matches, employee_step_evidence, child_commitments,
        subtask_binding, subtask_delivery_kind, subtask_next_attempt,
    );
}
#[test]
fn alias_credits_do_not_overflow_or_release_unsettled_work() {
    use serde_json::json;
    let rows = [json!({"state":"completed","receipt":{"success":1}})];
    let project = |ceiling, credit| {
        child_commitment(
            30_u128,
            ceiling,
            || rows.iter(),
            |r| Ok(child_settled(r).unwrap()),
            || Ok(false),
            || Ok(true),
            |_, _| Ok(credit),
        )
    };
    assert_eq!(project(None, 0), Ok(None));
    assert_eq!(project(Some(80), 10), Ok(Some(60)));
    assert_eq!(project(Some(15), 0), Ok(Some(30)));
    assert_eq!(project(Some(u128::MAX), u128::MAX), Ok(Some(0)));
}

#[test]
fn two_matching_children_never_inherit_approval() {
    use serde_json::json;
    let step = &json!({"step_id":"s","node_id":"n"});
    let worker = &json!({"metadata":{"runtime_type":"xiaox","runtime_context":step}});
    let none = &serde_json::Value::Null;
    assert_eq!(
        child(
            [Ok(worker), Ok(worker)],
            &none,
            &step,
            &none,
            &none,
            |_, _| panic!()
        )
        .unwrap()
        .1,
        "employee_native_child_ambiguous"
    );
    let raw = [
        json!({"tool":"sales.item.read"}),
        json!({"tool_id":"next","action":"run"}),
    ];
    let nodes = [
        json!({"node_id":"s1","tool_id":"sales.item","action":"read","params":{},"depends_on":[]}),
        json!({"node_id":"s2","tool_id":"next","action":"run","params":{},"depends_on":["s1"]}),
    ];
    assert!(plan(raw.iter(), nodes.iter(), nodes.iter()).unwrap());
    assert!(!authority(&&json!({"tenant_id":1}), &&json!({"tenant_id":"1"}), true).unwrap());
}

#[test]
fn child_resume_is_local_but_grants_expire_across_the_chain() {
    use serde_json::json;
    let leaf = json!({"run_id":"a","status":"paused","metadata":{"now":1},
        "grant":{"allowed_actions":["x.y"],"forbidden_actions":[]}});
    let check = |status, expired, now: Option<u64>, id| {
        let parent =
            json!({"run_id":id,"status":status,"metadata":{"now":now},"grant":{"expired":expired}});

        execution(
            &leaf,
            "x.y",
            true,
            |_| Ok(false),
            |r| Ok(Some((&parent, &r["grant"]))),
            |c| Ok(c["expired"] == true),
            |m, _| Ok((Some(1), m["now"].as_u64())),
        )
        .unwrap()
        .unwrap()
        .0
    };
    assert_eq!(check("paused", true, None, "b"), STOPPED.0);
    assert_eq!(check("running", true, None, "b"), EXPIRED.0);
    assert_eq!(check("running", false, None, "b"), EXPANDED.0);
    assert_eq!(check("running", false, Some(2), "b"), EXPANDED.0);
    assert_eq!(
        check("running", false, Some(1), "a"),
        "subtask_parent_cycle"
    );
}

#[test]
fn failed_reads_never_release_writes_retries_or_unsettled_work() {
    use serde_json::json;
    let child = |id: &str| {
        json!({
            "status":"blocked", "metadata":{"non_retryable":true,
                "subtask_contract":{"relation":"handoff","employee_id":id,"run_id":id},
                "plan":{"metadata":{"handoff_request":id}}},
            "llm_calls":[], "steps":[{"step_id":"s","status":"failed","tool_id":"db",
                "action":"read","output":{"success":false}}],
            "tool_calls":[{"step_id":"s","status":"failed","output":{"success":false},
                "metadata":{"verification_contract":{"read_only":true}}}]
        })
    };
    let (a, b) = (child("a"), child("b"));
    let admit =
        |x, y, read, settled| independent_read(&x, &y, |_, _| Ok(read), |_| Ok(settled)).unwrap();
    assert!(admit(&a, &b, true, true));
    assert!(!admit(&a, &a, true, true));
    assert!(!admit(&a, &b, true, false));
    assert!(!admit(&a, &b, false, true));
    let mut changed = a.clone();
    changed["tool_calls"][0]["step_id"] = json!("other");
    assert!(!admit(&changed, &b, true, true));
    let mut write = a.clone();
    write["tool_calls"][0]["metadata"]["verification_contract"]["read_only"] = json!(false);
    assert!(!admit(&write, &b, true, true));
}
