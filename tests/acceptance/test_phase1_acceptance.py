"""Phase 1 acceptance: each test maps to a criterion in the final acceptance list."""
import re
import subprocess
from pathlib import Path

import pytest

from studioos.core.exceptions import ApprovalRequired, PermissionDenied, StudioOSError, ValidationFailed
from studioos.core.health import all_ok, run_health_checks
from studioos.core.models import ActionCategory as AC, BudgetCategory as BC, MemoryScope, TaskStatus as S
from tests.conftest import REPO

AGENT_IDS = {"ceo_studio_director", "research_agent", "creative_director", "game_designer",
             "narrative_designer", "worldbuilding_agent", "technical_director", "unity_programmer",
             "art_director", "asset_creator", "audio_designer", "qa_engineer", "marketing_agent",
             "release_manager"}
DOCS = ["README.md", "CLAUDE.md", "docs/ARCHITECTURE.md", "docs/PROJECT_STATUS.md", "docs/ROADMAP.md",
        "docs/DECISIONS.md", "docs/CHANGELOG.md", "docs/HANDOVER.md", "docs/SECURITY.md", "docs/USER_GUIDE.md"]
SCRIPTS = ["setup.bat", "health_check.bat", "run_dashboard.bat", "run_tests.bat"]
PAGE_TITLES = ["Studio Overview", "Projects", "AI Workforce", "Task Management", "Workflow Management",
               "Governance and Approvals", "Budget and Finance", "Studio Memory", "Production and Unity",
               "Reports and Settings", "Scheduler and Studio Director", "Governance Overview", "Security and Access",
               "System Health"]


def test_core_and_database_initialize_and_are_healthy(orch):
    checks = run_health_checks(orch.settings, orch.conn)
    assert all_ok(checks), [c for c in checks if not c.ok]


def test_all_14_agent_profiles_load_and_registry_works(orch):
    assert {a.id for a in orch.agents.list()} == AGENT_IDS
    orch.agents.deactivate("qa_engineer", "Vidhya")
    assert len(orch.agents.list()) == 14 and orch.agents.get("qa_engineer").status.value == "inactive"


def test_unity_integration_interfaces_exist():
    from studioos.integrations import steam
    from studioos.integrations.git import GitInspector
    from studioos.integrations.unity import (UnityRecords, asset_manifest, build_configuration,
                                             detect_unity_project, inspect_source_structure,
                                             parse_nunit_results, scene_manifest, validate_project)
    assert all(callable(f) for f in (detect_unity_project, validate_project, inspect_source_structure,
                                     scene_manifest, asset_manifest, build_configuration,
                                     parse_nunit_results, UnityRecords, GitInspector, steam.evaluate_checklist))


def test_founder_scenario_end_to_end_with_governance(orch, tmp_path):
    """Plan -> run stage with Claude-assisted brief -> attest -> verify -> complete; every gate holds."""
    owner, approver, operator = orch.people.owner, orch.people.approver, orch.people.operator
    p = orch.tasks.create_project("Relic Quest")
    run = orch.workflows.initialize("RPG_GAME_PRODUCTION", p.id, operator)
    orch.workflows.start(run.id, operator)
    tid = orch.workflows.task_for_stage(run.id, "research")

    with pytest.raises(StudioOSError):                                    # planning-only: cannot start
        orch.workflows.begin_stage(run.id, "research", operator)
    orch.workflows.switch_mode(run.id, "manual_execution", operator)
    orch.workflows.begin_stage(run.id, "research", operator)

    ex = orch.executions.schedule(tid, "claude_assisted", operator)
    assert orch.executions.run(ex.id, operator).ai_executed is False       # only a brief so far
    with pytest.raises(PermissionDenied):                                  # an agent cannot attest its own output
        orch.executions.attest_ai_result(ex.id, "fabricated", orch.agent_principal("research_agent"))
    orch.executions.attest_ai_result(ex.id, "Research brief...", operator)
    assert orch.executions.lifecycle(tid)["ai_execution_completed"]
    assert not orch.executions.lifecycle(tid)["result_verified"]
    orch.executions.verify(ex.id, operator, "reviewed sources")
    orch.tasks.transition(tid, S.REVIEW, orch.agent_principal("research_agent"))
    with pytest.raises(PermissionDenied):                                  # agent can't self-complete
        orch.tasks.transition(tid, S.COMPLETED, orch.agent_principal("research_agent"))
    orch.tasks.transition(tid, S.COMPLETED, operator)
    nxt = orch.tasks.get_task(orch.workflows.task_for_stage(run.id, "game_concept"))
    assert nxt.status == S.ASSIGNED                                        # dependency satisfied automatically
    assert orch.reports.quality_report(p.id)["completed_with_verified_result"] == 1

    # budget + approval + expenditure gates
    with pytest.raises(StudioOSError):
        orch.budget.add_actual(p.id, 25, "USD", BC.ASSET, "inv-1", None, approver)   # no budget, no approval
    with pytest.raises(PermissionDenied):
        orch.budget.set_approved_budget(p.id, 100, operator)               # operators cannot approve budgets
    orch.budget.set_approved_budget(p.id, 100, approver)
    with pytest.raises(ApprovalRequired):
        orch.budget.add_actual(p.id, 25, "USD", BC.ASSET, "inv-1", None, approver)
    ap = orch.approvals.request(AC.PURCHASE, "asset pack", "agent:asset_creator", project_id=p.id,
                                max_amount=25, currency="USD")
    with pytest.raises(PermissionDenied):
        orch.approvals.decide(ap.id, True, orch.agent_principal("asset_creator"))
    orch.approvals.decide(ap.id, True, approver)
    orch.budget.add_actual(p.id, 25, "USD", BC.ASSET, "inv-1", ap.id, approver, description="asset pack")
    assert orch.budget.summary(p.id).remaining == 75

    # protected git operations
    with pytest.raises(ApprovalRequired):
        orch.policy.check_git(["push", "origin", "main"], "develop")

    # memory: trust is derived from the verified principal
    note = orch.memory.create(MemoryScope.PROJECT, "game_design", "pillars", "Cozy but dangerous",
                              principal=operator, project_id=p.id)
    assert note.trust == "human" and orch.memory.search("dangerous", project_id=p.id)
    agent_note = orch.memory.create(MemoryScope.PROJECT, "quest", "q1", "idea", project_id=p.id,
                                    principal=orch.agent_principal("narrative_designer"))
    assert agent_note.trust == "ai_unverified"

    # audit captured everything; governed actions carry verified identities
    cats = {e.category for e in orch.audit.recent(800)}
    assert {"task", "workflow", "approval", "budget", "execution", "memory", "project", "security"} <= cats
    decided = orch.audit.query(action_prefix="approval.approved")[0]
    assert decided.actor == "Alice Approver" and decided.actor_verified


def test_external_api_cannot_run_and_no_background_automation(orch):
    assert orch.settings.external_api_enabled is False
    names = {p["name"]: p["enabled"] for p in orch.providers.list()}
    assert names["external_api"] is False
    src = (REPO / "src").rglob("*.py")
    for f in src:
        text = f.read_text(encoding="utf-8")
        assert "os.system(" not in text and "shell=True" not in text, f
        assert not re.search(r"^\s*(import|from)\s+(anthropic|openai)", text, re.M), f      # no vendor SDK is used
        # the two official hosts appear only in their own reviewed client modules (a key can only ever be sent there)
        for host, owner in (("api.anthropic.com", "anthropic_client.py"), ("api.openai.com", "openai_client.py")):
            assert host not in text or f.name == owner, (host, f)


def test_required_documents_and_scripts_exist():
    for d in DOCS:
        assert (REPO / d).is_file() and (REPO / d).stat().st_size > 200, d
    for s in SCRIPTS:
        assert (REPO / "scripts" / s).is_file(), s


def test_documentation_matches_actual_functionality(conn):
    arch = (REPO / "docs/ARCHITECTURE.md").read_text(encoding="utf-8")
    tables = [r[0] for r in conn.execute(           # FTS5 creates internal shadow tables (memory_fts_*): not documented
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'memory_fts_%'")]
    for t in tables:
        assert t in arch, f"table {t} undocumented"
    assert f"({len(tables)} tables)" in arch
    guide = (REPO / "docs/USER_GUIDE.md").read_text(encoding="utf-8")
    for title in PAGE_TITLES:
        assert title in guide, title
    from studioos.dashboard.views import (agents, approvals, budget, memory, overview, production, projects,
                                          quality, reports_settings, settings, tasks, workflows)
    assert all(hasattr(m, "render") for m in (agents, approvals, budget, memory, overview, production, projects,
                                              quality, reports_settings, settings, tasks, workflows))
    status = (REPO / "docs/PROJECT_STATUS.md").read_text(encoding="utf-8")
    assert "Known limitations" in status
    for aid in AGENT_IDS:
        assert (REPO / "agents" / aid / "profile.yaml").is_file()


SECRET_PATTERNS = [re.compile(r"sk-[A-Za-z0-9_\-]{20,}"), re.compile(r"AKIA[0-9A-Z]{16}"),
                   re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
                   re.compile(r"(?i)(password|secret|token)\s*=\s*['\"][^'\"]{8,}['\"]")]


def test_no_secrets_in_repository_files():
    skip = {".venv", ".git", "__pycache__", "data", "logs", ".pytest_cache"}
    hits = []
    for f in REPO.rglob("*"):
        if f.is_dir() or skip & set(f.relative_to(REPO).parts) or f.suffix in {".db", ".pyc", ".png"}:
            continue
        if f.name == ".env":
            hits.append(f"{f} exists")
            continue
        text = f.read_text(encoding="utf-8", errors="ignore")
        hits += [f"{f.relative_to(REPO)}: {p.pattern}" for p in SECRET_PATTERNS if p.search(text)]
    assert hits == []


def test_gitignore_protects_secrets_and_runtime_data():
    gi = (REPO / ".gitignore").read_text(encoding="utf-8")
    for needed in (".env", ".venv/", "*.db", "logs/*", "data/*"):
        assert needed in gi
    out = subprocess.run(["git", "check-ignore", ".env", "data/studioos.db", ".venv"], cwd=REPO,
                         capture_output=True, text=True)
    assert set(out.stdout.split()) == {".env", "data/studioos.db", ".venv"}


def test_every_supported_env_var_is_documented_in_env_example():
    """Phase 1.1: .env.example must list every STUDIOOS_* variable the code reads."""
    used = set()
    for f in (REPO / "src").rglob("*.py"):
        used |= set(re.findall(r"STUDIOOS_[A-Z_]+", f.read_text(encoding="utf-8")))
    documented = set(re.findall(r"STUDIOOS_[A-Z_]+", (REPO / ".env.example").read_text(encoding="utf-8")))
    assert used, "no STUDIOOS_ variables found?"
    assert used <= documented, f"undocumented: {sorted(used - documented)}"
    stale = documented - used
    assert not stale, f".env.example documents variables the code does not read: {sorted(stale)}"
    assert "STUDIOOS_OPERATOR_PASSPHRASE" in documented


def test_security_documentation_states_limits_and_real_controls():
    sec = (REPO / "docs/SECURITY.md").read_text(encoding="utf-8")
    for needed in ("Known limitations", "In-process trust boundary", "Principal", "approve_requests",
                   "change_governance", "ai_unverified", "may_still_be_running", "FileAccessPolicy",
                   "static CSS constant", "Planned (Phase 2, **not implemented**)"):
        assert needed in sec, needed
    # no overstated claims survive from Phase 1
    for overstated in ("can never be granted to an agent by name", "agent identities are refused", "denylist"):
        assert overstated not in sec.replace("denylist removed", "")
    guide = (REPO / "docs/USER_GUIDE.md").read_text(encoding="utf-8")
    assert "operator-add" in guide and "Recording spend" in guide
    claude = (REPO / "CLAUDE.md").read_text(encoding="utf-8")
    assert "verified `Principal`" in claude and "dashboard/views" in claude


def test_dashboard_package_is_not_named_pages():
    """Streamlit's legacy page discovery breaks the app if a `pages/` folder sits beside app.py."""
    assert not (REPO / "src/studioos/dashboard/pages" / "overview.py").exists()
    assert (REPO / "src/studioos/dashboard/views/overview.py").is_file()


def test_no_unverified_authority_parameters_remain_in_the_public_api():
    import inspect
    from studioos.governance.approval_manager import ApprovalManager
    from studioos.governance.budget_manager import BudgetManager
    from studioos.memory.memory_manager import MemoryManager
    from studioos.agents.execution_adapter import ExecutionAdapter
    forbidden = {"paid", "paid_service", "source_type", "trust", "author", "decided_by", "verified_by",
                 "attested_by", "approved_by"}
    for cls in (ApprovalManager, BudgetManager, MemoryManager, ExecutionAdapter):
        for name, fn in inspect.getmembers(cls, inspect.isfunction):
            if name.startswith("_"):
                continue
            assert not forbidden & set(inspect.signature(fn).parameters), f"{cls.__name__}.{name}"
