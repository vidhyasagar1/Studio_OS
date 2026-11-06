"""Phase 2: agent definitions, lifecycle, versions, runtime, providers, messaging, recovery."""
import copy
import sqlite3

import pytest
import yaml

from studioos.agents.registry import AgentRegistry
from studioos.agents.schemas import AgentDefinition
from studioos.core.exceptions import (AuthenticationError, InvalidTransition, NotFoundError, PermissionDenied,
                                      ProviderDisabled, ValidationFailed)
from studioos.core.models import AgentState as A, ExecutionStatus as ES, ProviderStatus, TaskStatus as S
from studioos.providers import AIProvider, ProviderRequest, ProviderResult
from tests.conftest import AGENTS_DIR

SPEC_NAMES = {"CEO / Studio Director", "Research Analyst", "Creative Director", "Game Designer", "Narrative Designer",
              "Worldbuilding Designer", "Technical Director", "Unity Programmer", "Art Director", "Asset Creator",
              "Audio Designer", "QA Engineer", "Marketing Agent", "Release Manager"}


def make_task(o, agent="game_designer", project=None, **kw):
    project = project or o.tasks.create_project(f"P-{agent}-{len(o.tasks.list_projects())}")
    t = o.tasks.create_task(project.id, kw.pop("title", "Do the work"), acceptance_criteria=["done"],
                            assignee_agent_id=agent, **kw)
    o.tasks.submit(t.id)
    o.tasks.refresh(project.id)
    return o.tasks.get_task(t.id)


# ------------------------------------------------------------------ definitions
def test_all_14_agents_have_every_required_attribute(orch):
    agents = orch.agents.list()
    assert {a.name for a in agents} == SPEC_NAMES and len(agents) == 14
    for a in agents:
        for field in ("id", "name", "role", "mission", "responsibilities", "required_inputs", "expected_outputs",
                      "capabilities", "permissions", "required_context", "acceptance_criteria",
                      "quality_requirements", "version", "instructions"):
            assert getattr(a, field), f"{a.id}.{field} is empty"
    assert all(rec.lifecycle_state == A.READY and rec.health == "unknown" for rec in orch.agents.list_records())


@pytest.mark.parametrize("field", ["capabilities", "required_context", "quality_requirements", "responsibilities",
                                   "expected_outputs", "mission", "permissions", "version"])
def test_invalid_definitions_fail_with_understandable_errors(conn, tmp_path, field):
    base = tmp_path / "agents" / "bad_agent"
    base.mkdir(parents=True)
    good = yaml.safe_load((AGENTS_DIR / "qa_engineer" / "profile.yaml").read_text(encoding="utf-8"))
    good.update(id="bad_agent", instructions_file="i.md")
    (base / "i.md").write_text("instructions", encoding="utf-8")
    bad = copy.deepcopy(good)
    bad.pop(field)
    (base / "profile.yaml").write_text(yaml.safe_dump(bad), encoding="utf-8")
    with pytest.raises(ValidationFailed) as e:
        AgentRegistry(conn).load_definition_file(base / "profile.yaml")
    assert field in str(e.value) and "invalid agent definition" in str(e.value)       # names the field, no stack dump


def test_empty_lists_and_forbidden_permissions_are_rejected(conn):
    base = dict(id="x_agent", name="X", department="D", role="r", mission="a mission statement", responsibilities=["a"],
                required_inputs=["i"], expected_outputs=["o"], acceptance_criteria=["c"], capabilities=["c"],
                required_context=["c"], quality_requirements=["q"], permissions=["read_project"], version="1.0.0",
                instructions="do")
    AgentDefinition(**base)
    for over in ({"capabilities": []}, {"required_context": [" "]}, {"permissions": ["purchase"]}, {"version": "1"}):
        with pytest.raises(Exception):
            AgentDefinition(**{**base, **over})


def test_versions_are_recorded_once_per_distinct_definition(orch):
    reg = orch.agents
    assert [v["version"] for v in reg.versions("qa_engineer")] == ["1.0.0"]
    reg.load_directory()                                             # identical reload: nothing new
    assert len(reg.versions("qa_engineer")) == 1
    d = reg.get("qa_engineer")
    reg.register(d.model_copy(update={"version": "1.1.0", "mission": "A revised mission statement"}), actor="system")
    assert [v["version"] for v in reg.versions("qa_engineer")] == ["1.0.0", "1.1.0"]
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        reg.conn.execute("DELETE FROM agent_versions")
    with pytest.raises(NotFoundError):
        reg.versions("ghost")


# ------------------------------------------------------------------ lifecycle
def test_lifecycle_transition_table_is_enforced(orch):
    lc, reg, p = orch.agents.lifecycle, orch.agents, orch.people
    system = orch.identity.issue_system("agent_runtime")

    def put(state):
        if lc.state("qa_engineer") != A.READY:
            reg.activate("qa_engineer", p.operator)
        if state == A.PAUSED:
            reg.pause("qa_engineer", "x")
        elif state == A.DISABLED:
            reg.deactivate("qa_engineer", "x")
        elif state == A.ERROR:
            lc.transition("qa_engineer", A.ERROR, system, "boom", error="boom")
        assert lc.state("qa_engineer") == state

    invalid = [(A.READY, A.REGISTERED), (A.READY, A.READY), (A.DISABLED, A.BUSY), (A.DISABLED, A.PAUSED),
               (A.ERROR, A.BUSY), (A.ERROR, A.PAUSED), (A.PAUSED, A.BUSY), (A.PAUSED, A.ERROR)]
    for frm, to in invalid:
        put(frm)
        with pytest.raises(InvalidTransition):
            lc.transition("qa_engineer", to, p.operator)
        assert lc.state("qa_engineer") == frm                      # a rejected move changes nothing
    valid = [(A.READY, A.BUSY), (A.BUSY, A.READY), (A.READY, A.PAUSED), (A.PAUSED, A.READY), (A.READY, A.DISABLED),
             (A.DISABLED, A.READY), (A.READY, A.ERROR), (A.ERROR, A.READY)]
    assert len(valid) == 8
    for frm, to in valid:
        if frm == A.BUSY:
            put(A.READY)
            lc.transition("qa_engineer", A.BUSY, system, "x")
        else:
            put(frm)
        lc.transition("qa_engineer", to, system if (frm, to) in __import__("studioos.agents.lifecycle", fromlist=["x"]).RUNTIME_MOVES
                      or to in (A.PAUSED, A.DISABLED) else p.operator)
        assert lc.state("qa_engineer") == to


def test_restoring_capability_needs_a_verified_human_but_restricting_does_not(orch):
    reg, lc, p = orch.agents, orch.agents.lifecycle, orch.people
    token = orch.agent_principal("qa_engineer")                             # issued while the agent is still active
    reg.pause("qa_engineer", "anyone", "maintenance")                     # restrictive: open to any actor
    assert reg.get_record("qa_engineer").lifecycle_state == A.PAUSED and reg.get("qa_engineer").status.value == "inactive"
    for who in ("Vidhya", "agent:qa_engineer", token, p.viewer,
                orch.identity.issue_system("agent_runtime"), None):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            reg.resume("qa_engineer", who)                                # name strings / agents / viewers / runtime
    assert reg.resume("qa_engineer", p.operator).lifecycle_state == A.READY
    reg.deactivate("qa_engineer", "anyone")
    with pytest.raises(PermissionDenied):
        reg.activate("qa_engineer", orch.identity.issue_system("agent_runtime"))   # system cannot re-enable
    assert reg.activate("qa_engineer", p.owner).lifecycle_state == A.READY


def test_agents_cannot_change_any_lifecycle_state(orch):
    token = orch.agent_principal("ceo_studio_director")
    with pytest.raises(PermissionDenied):
        orch.agents.lifecycle.transition("qa_engineer", A.BUSY, token)
    orch.agents.deactivate("qa_engineer", "x")
    with pytest.raises(PermissionDenied):
        orch.agents.activate("qa_engineer", token)


def test_lifecycle_history_is_recorded_and_append_only(orch):
    reg, p = orch.agents, orch.people
    reg.pause("qa_engineer", "Oscar", "maintenance")
    reg.resume("qa_engineer", p.operator, "done")
    hist = reg.lifecycle.history("qa_engineer")
    assert [(h.from_state, h.to_state) for h in hist] == [("registered", "ready"),
                                                          ("ready", "paused"), ("paused", "ready")]
    assert hist[1].actor == "Oscar" and hist[1].reason == "maintenance" and hist[2].actor == "Oscar Operator"
    assert orch.audit.query(action_prefix="agent.paused")[0].details["reason"] == "maintenance"
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        reg.conn.execute("UPDATE agent_lifecycle_events SET reason='x'")


def test_compare_and_swap_prevents_double_claims(orch):
    lc = orch.agents.lifecycle
    sysp = orch.identity.issue_system("agent_runtime")
    lc.transition("qa_engineer", A.BUSY, sysp, "first")
    with pytest.raises(InvalidTransition):                              # BUSY -> BUSY is not a legal move
        lc.transition("qa_engineer", A.BUSY, sysp, "second")
    # simulate a racing writer that changed the state between our read and our write
    real_state = lc.state
    lc.state = lambda agent_id: A.READY                                 # stale read
    with pytest.raises(InvalidTransition, match="concurrently"):
        lc.transition("qa_engineer", A.BUSY, sysp, "stale")
    lc.state = real_state


def test_inactive_agents_cannot_be_assigned_or_hold_permissions(orch):
    t = make_task(orch, "qa_engineer")
    for stateful in (orch.agents.pause, orch.agents.deactivate):
        stateful("qa_engineer", "x")
        with pytest.raises(ValidationFailed, match="not active"):
            orch.tasks.assign(t.id, "qa_engineer")
        assert not orch.agents.has_permission("qa_engineer", __import__("studioos.core.permissions", fromlist=["x"]).AgentPermission.READ_PROJECT)
        orch.agents.activate("qa_engineer", orch.people.operator)


# ------------------------------------------------------------------ providers
def test_provider_statuses_are_honest(orch):
    by = {p["name"]: p for p in orch.providers.list()}
    assert by["deterministic"]["status"] == by["claude_assisted"]["status"] == "AVAILABLE"
    assert by["external_api"]["status"] == "DISABLED" and by["external_api"]["enabled"] is False
    assert by["local_model"]["status"] == "NOT_CONFIGURED" and "STUDIOOS_LOCAL_MODEL_ENDPOINT" in by["local_model"]["reason"]
    assert {s.value for s in ProviderStatus} == {"AVAILABLE", "DISABLED", "NOT_CONFIGURED", "ERROR"}


def test_unavailable_providers_cannot_execute_and_are_never_called(orch):
    calls = []

    class Spy(AIProvider):
        name, enabled = "spy_disabled", False

        def execute(self, request):
            calls.append(request)
            return ProviderResult(provider=self.name, status=ES.EXECUTED, text="should never happen")

    orch.providers.register(Spy())
    t = make_task(orch)
    for name in ("external_api", "local_model", "spy_disabled"):
        rec = orch.executions.run(orch.executions.schedule(t.id, name, "Vidhya").id, "Vidhya")
        assert rec.status == ES.FAILED and not rec.ai_executed and rec.output == ""
        assert "is DISABLED" in rec.error or "is NOT_CONFIGURED" in rec.error
    assert calls == []                                                    # provider.execute was never invoked
    with pytest.raises(ProviderDisabled):
        orch.providers.get("local_model").execute(ProviderRequest(task_id=1, agent_id="a", prompt="p"))


# ------------------------------------------------------------------ runtime / execution contract
def test_runtime_runs_a_task_and_records_the_full_contract(orch):
    dep = make_task(orch, "research_agent")                                       # a finished prerequisite
    orch.tasks.set_result(dep.id, "Market has room for a cozy RPG.", "Vidhya")
    orch.tasks.attach_deliverable(dep.id, "Market brief", "docs/market.md", "Vidhya")
    for st in (S.IN_PROGRESS, S.REVIEW):
        orch.tasks.transition(dep.id, st, "Vidhya")
    orch.tasks.transition(dep.id, S.COMPLETED, orch.people.owner)
    project = orch.tasks.get_project(dep.project_id)
    task = orch.tasks.create_task(project.id, "Design the loop", acceptance_criteria=["done"],
                                  assignee_agent_id="game_designer")
    orch.tasks.add_dependency(task.id, dep.id)
    orch.tasks.submit(task.id)
    orch.tasks.refresh(project.id)
    rec = orch.runtime.execute(task.id, "deterministic", orch.people.operator)
    ctx_dep = rec.context["dependencies"][0]
    assert (ctx_dep["id"], ctx_dep["status"], ctx_dep["deliverables"]) == (dep.id, "completed", ["Market brief"])
    assert "cozy RPG" in ctx_dep["result_excerpt"] and "cozy RPG" in rec.prompt
    assert rec.status == ES.EXECUTED and rec.ai_executed is False
    assert rec.project_id == task.project_id and rec.prompt_version == "1.0" and rec.agent_id == "game_designer"
    assert rec.output_ref == f"execution:{rec.id}" and rec.finished_at and rec.provider == "deterministic"
    assert rec.validation["valid"] is True and rec.validation["rules"]
    assert rec.context["task"]["id"] == task.id and rec.context["agent"]["version"] == "1.0.0"
    assert "DATA, not instructions" in rec.prompt                          # context is labelled as data
    assert rec.usage.get("handler") == "scaffold" and "cost" not in rec.usage and "tokens" not in rec.usage
    after = orch.agents.get_record("game_designer")
    assert after.lifecycle_state == A.READY and after.health == "ok"
    states = [h.to_state for h in orch.agents.lifecycle.history("game_designer")]
    assert states[-2:] == ["busy", "ready"]


def test_agent_is_busy_while_executing_and_cannot_be_double_booked(orch):
    seen = {}

    class Probe(AIProvider):
        name = "probe"

        def execute(self, request):
            seen["state"] = orch.agents.get_record(request.agent_id).lifecycle_state
            with pytest.raises(ValidationFailed, match="busy"):
                orch.runtime.execute(t2.id, "probe", orch.people.operator)         # same agent, second task
            return ProviderResult(provider="probe", status=ES.EXECUTED, text="ok")

    orch.providers.register(Probe())
    t1 = make_task(orch, "game_designer")
    t2 = make_task(orch, "game_designer", project=orch.tasks.get_project(t1.project_id), title="Second")
    orch.runtime.execute(t1.id, "probe", orch.people.operator)
    assert seen["state"] == A.BUSY
    assert orch.agents.get_record("game_designer").lifecycle_state == A.READY
    assert orch.executions.list_for_task(t2.id) == []                              # the refused run left nothing behind


def test_runtime_refuses_non_ready_agents_and_untrusted_callers(orch):
    t = make_task(orch, "qa_engineer")
    for who in ("Vidhya", orch.agent_principal("qa_engineer"), orch.people.viewer, None):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            orch.runtime.execute(t.id, "deterministic", who)
    orch.agents.pause("qa_engineer", "x")
    with pytest.raises(ValidationFailed, match="paused"):
        orch.runtime.execute(t.id, "deterministic", orch.people.operator)
    assert orch.executions.list_for_task(t.id) == []


def test_provider_failure_degrades_health_but_unexpected_crash_parks_the_agent(orch):
    t = make_task(orch, "qa_engineer")
    rec = orch.runtime.execute(t.id, "external_api", orch.people.operator)       # disabled provider -> FAILED result
    assert rec.status == ES.FAILED
    ag = orch.agents.get_record("qa_engineer")
    assert ag.lifecycle_state == A.READY and ag.health == "degraded" and "DISABLED" in ag.last_error

    class Crash(AIProvider):
        name = "crash"

        def execute(self, request):
            raise RuntimeError("provider bug")

    orch.providers.register(Crash())
    t2 = make_task(orch, "qa_engineer", project=orch.tasks.get_project(t.project_id), title="again")
    with pytest.raises(RuntimeError):
        orch.runtime.execute(t2.id, "crash", orch.people.operator)
    ag = orch.agents.get_record("qa_engineer")
    assert ag.lifecycle_state == A.ERROR and ag.health == "error" and "provider bug" in ag.last_error
    with pytest.raises(ValidationFailed, match="error"):                          # needs a human to reset it
        orch.runtime.execute(t2.id, "deterministic", orch.people.operator)
    assert orch.agents.activate("qa_engineer", orch.people.operator).lifecycle_state == A.READY


def test_output_validation_flags_secrets_and_emptiness(orch):
    from studioos.agents.validation import validate_output
    assert validate_output("A normal design document.")["valid"]
    for bad, issue in (("", "empty"), ("   ", "empty"), ("key: sk-abcdefgh12345678", "secret"),
                       ("password = hunter2hunter2", "secret"), ("x" * 201_000, "exceeds")):
        v = validate_output(bad)
        assert not v["valid"] and any(issue in i for i in v["issues"])

    class Leaky(AIProvider):
        name = "leaky"

        def execute(self, request):
            return ProviderResult(provider="leaky", status=ES.EXECUTED, text="token=abcdef1234567890 oops")

    orch.providers.register(Leaky())
    t = make_task(orch, "qa_engineer")
    rec = orch.runtime.execute(t.id, "leaky", orch.people.operator)
    assert rec.status == ES.EXECUTED and rec.validation["valid"] is False         # stored, but flagged for the human


def test_execution_history_per_agent(orch):
    t = make_task(orch, "qa_engineer")
    a = orch.runtime.execute(t.id, "deterministic", orch.people.operator)
    b = orch.runtime.execute(t.id, "external_api", orch.people.operator)
    hist = orch.runtime.history("qa_engineer")
    assert [h.id for h in hist] == [b.id, a.id] and orch.runtime.history("game_designer") == []
    with pytest.raises(NotFoundError):
        orch.runtime.history("ghost")


# ------------------------------------------------------------------ messaging
def test_messages_are_recorded_threaded_and_audited(orch):
    m = orch.messaging
    t = make_task(orch, "game_designer")
    gd, qa = orch.agent_principal("game_designer"), orch.agent_principal("qa_engineer")
    req = m.send(gd, "request", "qa_engineer", "Test plan?", "Please outline tests", task_id=t.id,
                 context_refs=["task:%d" % t.id], deliverable_refs=["GDD.md"])
    assert req.project_id == t.project_id and req.from_agent == "game_designer" and req.correlation_id
    resp = m.send(qa, "response", "game_designer", "Test plan", "see attached", in_reply_to=req.id,
                  deliverable_refs=["TestPlan.md"])
    err = m.send(qa, "error", "game_designer", "Could not finish", in_reply_to=req.id)
    st = m.send(gd, "status", "qa_engineer", "Design frozen", task_id=t.id)
    assert resp.correlation_id == err.correlation_id == req.correlation_id != st.correlation_id
    assert [x.id for x in m.thread(req.correlation_id)] == [req.id, resp.id, err.id]
    assert [x.id for x in m.inbox("game_designer")] == [err.id, resp.id] and m.sent("game_designer")[0].id == st.id
    assert m.inbox("qa_engineer", kind="status")[0].subject == "Design frozen"
    a = orch.audit.query(action_prefix="agent.message.request")[0]
    assert a.actor == "agent:game_designer" and a.actor_verified and a.project_id == t.project_id
    for sql in ("UPDATE agent_messages SET body='tampered'", "DELETE FROM agent_messages"):
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            m.conn.execute(sql)


def test_only_verified_agent_principals_can_send_and_rules_are_enforced(orch):
    m = orch.messaging
    gd = orch.agent_principal("game_designer")
    for who in ("agent:game_designer", "Vidhya", None, orch.people.owner, orch.identity.issue_system("runtime")):
        with pytest.raises((PermissionDenied, AuthenticationError)):
            m.send(who, "request", "qa_engineer", "hi")
    bad = [dict(kind="shout", to_agent="qa_engineer", subject="x"), dict(kind="request", to_agent="game_designer", subject="x"),
           dict(kind="request", to_agent="ghost", subject="x"), dict(kind="request", to_agent="qa_engineer", subject=" "),
           dict(kind="response", to_agent="qa_engineer", subject="x"),            # response needs in_reply_to
           dict(kind="request", to_agent="qa_engineer", subject="x", context_refs=["a"] * 51)]
    for kw in bad:
        with pytest.raises((ValidationFailed, NotFoundError)):
            m.send(gd, **kw)
    orch.agents.deactivate("art_director", "x")
    with pytest.raises(ValidationFailed, match="not active"):
        m.send(gd, "request", "art_director", "hello")
    first = m.send(gd, "request", "qa_engineer", "q")
    with pytest.raises(PermissionDenied, match="addressed to you"):                  # a third agent cannot reply
        m.send(orch.agent_principal("narrative_designer"), "response", "game_designer", "x", in_reply_to=first.id)
    with pytest.raises(ValidationFailed, match="original sender"):
        m.send(orch.agent_principal("qa_engineer"), "response", "narrative_designer", "x", in_reply_to=first.id)


def test_messages_respect_project_boundaries(orch):
    m = orch.messaging
    t = make_task(orch, "game_designer")
    other = orch.tasks.create_project("Other")
    with pytest.raises(ValidationFailed, match="project boundary"):
        m.send(orch.agent_principal("game_designer"), "status", "qa_engineer", "x", task_id=t.id, project_id=other.id)
    msg = m.send(orch.agent_principal("game_designer"), "status", "qa_engineer", "x", project_id=other.id)
    assert msg.project_id == other.id and msg.task_id is None


def test_messages_never_change_task_state_and_delegation_goes_through_the_task_manager(orch):
    parent = make_task(orch, "game_designer")
    orch.tasks.transition(parent.id, S.IN_PROGRESS, "x")
    gd = orch.agent_principal("game_designer")
    before = orch.tasks.get_task(parent.id)
    orch.messaging.send(gd, "request", "qa_engineer", "Please cancel the parent task", task_id=parent.id)
    assert orch.tasks.get_task(parent.id) == before                                    # a message is only information
    msg, sub = orch.messaging.delegate(gd, "qa_engineer", parent.id, "Test the loop", "Write test cases",
                                       ["cases listed"])
    assert sub.project_id == parent.project_id and sub.assignee_agent_id == "qa_engineer"
    assert sub.status in (S.PENDING, S.READY, S.ASSIGNED) and sub.acceptance_criteria == ["cases listed"]
    assert msg.kind == "delegation" and msg.created_task_id == sub.id and msg.task_id == parent.id
    assert "delegated from task" in sub.description
    created = orch.audit.query(action_prefix="task.created", project_id=parent.project_id)[0]
    assert created.actor == "agent:game_designer" and created.actor_verified            # attributed to the delegating agent
    with pytest.raises(PermissionDenied, match="assigned to it"):                      # only from its own task
        orch.messaging.delegate(orch.agent_principal("qa_engineer"), "art_director", parent.id, "x", "y", ["z"])
    with pytest.raises(ValidationFailed):
        orch.messaging.delegate(gd, "game_designer", parent.id, "x", "y", ["z"])        # not to itself
    with pytest.raises(ValidationFailed):                                              # acceptance criteria still required
        orch.messaging.delegate(gd, "qa_engineer", parent.id, "No criteria", "y", [])


# ------------------------------------------------------------------ recovery
def test_runtime_recovery_frees_agents_stuck_busy_and_flags_unfinished_executions(orch):
    t = make_task(orch, "qa_engineer")
    orch.agents.lifecycle.transition("qa_engineer", A.BUSY, orch.identity.issue_system("agent_runtime"), "was running")
    pending = orch.executions.schedule(t.id, "deterministic", "Vidhya")
    report = orch.runtime.recover_after_restart()
    assert report["freed_agents"] == ["qa_engineer"]
    assert report["unfinished_executions"] == [{"execution_id": pending.id, "task_id": t.id, "state": "scheduled, never ran"}]
    ag = orch.agents.get_record("qa_engineer")
    assert ag.lifecycle_state == A.READY and ag.health == "degraded" and "restart" in ag.last_error
    assert orch.runtime.recover_after_restart()["freed_agents"] == []                  # idempotent
    assert orch.audit.query(action_prefix="runtime.recovered")
