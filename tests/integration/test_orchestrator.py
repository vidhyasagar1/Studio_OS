import json
from datetime import date

import pytest

from studioos.core.config import Settings
from studioos.core.exceptions import PermissionDenied, ValidationFailed
from studioos.core.models import TaskPriority as P, TaskStatus as S
from studioos.studio.event_manager import EventManager
from studioos.studio.main import main
from studioos.studio.orchestrator import DEMO_PROJECT_NAME, StudioOrchestrator
from tests.conftest import AGENTS_DIR


def test_event_manager_isolates_failing_handlers():
    em, seen = EventManager(history=3), []
    em.subscribe("x", lambda e: 1 / 0)
    em.subscribe("x", lambda e: seen.append(e.payload["n"]))
    em.subscribe("*", lambda e: seen.append("any"))
    em.publish("x", {"n": 1})
    assert seen == [1, "any"]
    for i in range(5):
        em.publish("y", {"n": i})
    assert len(em.recent()) == 3 and em.recent(name="x") == []


def test_scheduler_orders_by_priority_then_due_date(orch):
    p = orch.tasks.create_project("S")
    mk = lambda title, prio, due=None: orch.tasks.create_task(
        p.id, title, priority=prio, due_date=due, acceptance_criteria=["c"], assignee_agent_id="qa_engineer")
    a = mk("low", P.LOW, "2000-01-01")
    b = mk("crit-late", P.CRITICAL, "2031-01-01")
    c = mk("crit-early", P.CRITICAL, "2030-01-01")
    d = mk("normal", P.NORMAL)
    for t in (a, b, c, d):
        orch.tasks.submit(t.id)
    orch.tasks.refresh(p.id)
    assert [t.title for t in orch.scheduler.next_actions(p.id)] == ["crit-early", "crit-late", "normal", "low"]
    assert [t.title for t in orch.scheduler.overdue(date(2024, 1, 1), p.id)] == ["low"]
    assert orch.scheduler.waiting_on_review(p.id) == []


def test_demo_seed_is_labelled_idempotent_and_human_only(orch):
    for bad in ("agent:ceo_studio_director", "Vidhya", orch.agent_principal("ceo_studio_director"),
                orch.people.viewer):
        with pytest.raises(PermissionDenied):
            orch.seed_demo(bad)
    p = orch.seed_demo(orch.people.owner)
    assert p.is_demo and p.name == DEMO_PROJECT_NAME and "not real production" in p.name
    assert orch.seed_demo(orch.people.operator).id == p.id
    assert p.id not in orch.insights.visible_project_ids(None)                    # members-only: not readable when signed out
    rep = orch.reports.project_report(p.id, principal=orch.people.owner)
    assert rep["tasks_by_status"]["completed"] == 0 and rep["executions"]["scheduled"] == 0
    assert rep["workflows"][0]["mode"] == "planning_only" and rep["workflows"][0]["percent"] == 0


def test_reports_reflect_only_real_state(orch, tmp_path):
    empty = orch.reports.studio_report()
    assert empty["projects"] == 0 and empty["pending_approvals"] == 0 and empty["executions"]["scheduled"] == 0
    assert empty["agents"] == {"registered": 14, "active": 14}
    p = orch.tasks.create_project("Q")
    t = orch.tasks.create_task(p.id, "Doc", acceptance_criteria=["c"], assignee_agent_id="game_designer")
    orch.tasks.submit(t.id)
    orch.tasks.refresh(p.id)
    orch.tasks.transition(t.id, S.IN_PROGRESS, "Vidhya")
    orch.tasks.transition(t.id, S.REVIEW, "Vidhya")
    orch.tasks.transition(t.id, S.COMPLETED, orch.people.owner)
    q = orch.reports.quality_report(p.id)
    assert q["completed_tasks"] == 1 and q["completed_with_verified_result"] == 0
    assert q["completed_without_verification"] == [t.id]
    rec = orch.executions.schedule  # completed tasks can no longer be scheduled
    with pytest.raises(ValidationFailed):
        rec(t.id, "deterministic", "Vidhya")
    md = orch.reports.to_markdown("Quality", q)
    assert md.startswith("# Quality") and "completed_tasks" in md
    path = orch.reports.save("quality-1", md, tmp_path / "r")
    assert path.read_text(encoding="utf-8") == md
    for bad in ("../x", "a b", ""):
        with pytest.raises(ValidationFailed):
            orch.reports.save(bad, md, tmp_path)


def test_set_log_level_is_audited(orch):
    owner = orch.people.owner
    assert orch.set_log_level("debug", owner) == "DEBUG"
    e = orch.audit.query(action_prefix="config.log_level")[0]
    assert e.actor == "Vidhya" and e.actor_verified
    with pytest.raises(ValidationFailed):
        orch.set_log_level("verbose", owner)
    for bad in ("Vidhya", "agent:ceo", orch.people.viewer):
        with pytest.raises(PermissionDenied):
            orch.set_log_level("error", bad)
    orch.set_log_level("info", owner)


def test_cli_end_to_end(tmp_path, monkeypatch, capsys):
    for k, v in {"STUDIOOS_DB_PATH": tmp_path / "cli.db", "STUDIOOS_LOG_DIR": tmp_path / "logs",
                 "STUDIOOS_BACKUP_DIR": tmp_path / "bk", "STUDIOOS_REPORTS_DIR": tmp_path / "rep"}.items():
        monkeypatch.setenv(k, str(v))
    for k in ("STUDIOOS_OPERATOR", "STUDIOOS_OPERATOR_PASSPHRASE", "STUDIOOS_NEW_OPERATOR_PASSPHRASE"):
        monkeypatch.delenv(k, raising=False)
    assert main(["init"]) == 0
    assert main(["health"]) == 0
    assert main(["agents"]) == 0 and "unity_programmer" in capsys.readouterr().out
    assert main(["workflows"]) == 0 and "RPG_GAME_PRODUCTION" in capsys.readouterr().out
    assert main(["operators"]) == 0 and "no operators" in capsys.readouterr().out
    assert main(["seed-demo"]) == 1                              # no credentials -> refused
    monkeypatch.setenv("STUDIOOS_NEW_OPERATOR_PASSPHRASE", "too short")
    assert main(["operator-add", "Vidhya"]) == 1                 # weak passphrase rejected
    monkeypatch.setenv("STUDIOOS_NEW_OPERATOR_PASSPHRASE", "correct horse battery staple")
    assert main(["operator-add"]) == 2                           # usage
    assert main(["operator-add", "Claude"]) == 1                 # reserved name
    assert main(["operator-add", "Vidhya"]) == 0                 # bootstrap owner
    monkeypatch.setenv("STUDIOOS_OPERATOR", "Vidhya")
    monkeypatch.setenv("STUDIOOS_OPERATOR_PASSPHRASE", "wrong passphrase here")
    assert main(["seed-demo"]) == 1                              # wrong passphrase
    monkeypatch.setenv("STUDIOOS_OPERATOR_PASSPHRASE", "correct horse battery staple")
    assert main(["seed-demo"]) == 0
    assert main(["backup"]) == 0 and list((tmp_path / "bk").glob("*.sobak"))
    capsys.readouterr()
    assert main(["status"]) == 0
    assert json.loads(capsys.readouterr().out)["projects"] == 1
    assert main(["report"]) == 0 and (tmp_path / "rep" / "studio_report.md").is_file()
    assert main(["unity-check"]) == 2
    assert main(["unity-check", str(tmp_path)]) == 1             # outside the allowed Unity roots
    assert main(["bogus"]) == 2


def test_from_settings_on_disk(tmp_path):
    s = Settings(db_path=tmp_path / "s.db", agents_dir=AGENTS_DIR)
    o = StudioOrchestrator.from_settings(s)
    assert len(o.agents.list()) == 14 and o.workflow_registry.get("RPG_GAME_PRODUCTION")
    o.close()
