import pytest
import yaml

from studioos.agents.base_agent import BaseAgent
from studioos.agents.registry import AgentRegistry
from studioos.agents.schemas import AgentDefinition
from studioos.core.exceptions import NotFoundError, PermissionDenied, ValidationFailed
from studioos.core.models import AgentStatus, Task
from studioos.core.permissions import AgentPermission
from tests.conftest import AGENTS_DIR

EXPECTED = {"ceo_studio_director", "research_agent", "creative_director", "game_designer",
            "narrative_designer", "worldbuilding_agent", "technical_director", "unity_programmer",
            "art_director", "asset_creator", "audio_designer", "qa_engineer", "marketing_agent",
            "release_manager"}


@pytest.fixture
def reg(conn):
    r = AgentRegistry(conn, AGENTS_DIR)
    r.load_directory()
    return r


def valid_def(**over):
    d = dict(id="test_agent", name="T", department="Test", role="r", mission="a mission statement here",
             responsibilities=["x"], required_inputs=["i"], expected_outputs=["o"],
             acceptance_criteria=["c"], capabilities=["cap"], required_context=["ctx"],
             quality_requirements=["q"], permissions=["read_project"], version="1.0.0",
             instructions="do things")
    d.update(over)
    return d


def test_all_14_agents_load_with_full_schema(reg):
    agents = reg.list()
    assert {a.id for a in agents} == EXPECTED
    for a in agents:
        assert a.department and a.mission and a.responsibilities and a.required_inputs
        assert a.expected_outputs and a.acceptance_criteria and a.permissions
        assert a.version == "1.0.0" and a.status == AgentStatus.ACTIVE
        assert a.instructions.strip(), a.id
        assert "\\n" not in a.instructions


def test_load_idempotent_and_filters(reg):
    reg.load_directory()
    assert len(reg.list()) == 14
    assert {a.id for a in reg.list(department="Design")} == {
        "game_designer", "narrative_designer", "worldbuilding_agent"}


def test_activation_persists_across_reload(reg):
    reg.deactivate("qa_engineer")
    assert reg.get("qa_engineer").status == AgentStatus.INACTIVE
    reg.load_directory()  # reload must not silently re-activate
    assert reg.get("qa_engineer").status == AgentStatus.INACTIVE
    assert len(reg.list(AgentStatus.ACTIVE)) == 13
    from tests.conftest import make_people
    from studioos.core.identity import IdentityService
    reg.identity = reg.lifecycle.identity = IdentityService(reg.conn)
    people = make_people(reg.identity)
    with pytest.raises(Exception):                       # a name string cannot re-enable an agent
        reg.activate("qa_engineer", "Vidhya")
    assert reg.get("qa_engineer").status == AgentStatus.INACTIVE
    reg.activate("qa_engineer", people.operator)
    assert reg.get("qa_engineer").status == AgentStatus.ACTIVE
    with pytest.raises(NotFoundError):
        reg.get("nope")


def test_permission_validation(reg):
    assert reg.has_permission("unity_programmer", AgentPermission.WRITE_CODE)
    assert not reg.has_permission("game_designer", AgentPermission.WRITE_CODE)
    reg.require_permission("unity_programmer", AgentPermission.RUN_TESTS)
    with pytest.raises(PermissionDenied):
        reg.require_permission("game_designer", AgentPermission.WRITE_CODE)
    reg.deactivate("unity_programmer")
    with pytest.raises(PermissionDenied):
        reg.require_permission("unity_programmer", AgentPermission.WRITE_CODE)


@pytest.mark.parametrize("bad", ["purchase", "external_publish", "production_release", "bogus"])
def test_agents_cannot_be_granted_forbidden_permissions(bad):
    with pytest.raises(Exception):
        AgentDefinition(**valid_def(permissions=[bad]))


@pytest.mark.parametrize("field,value", [
    ("id", "Bad Id"), ("version", "v1"), ("responsibilities", []), ("acceptance_criteria", [" "]),
    ("mission", "short"), ("instructions", ""),
])
def test_schema_rejects_invalid(field, value):
    with pytest.raises(Exception):
        AgentDefinition(**valid_def(**{field: value}))


def test_file_validation(tmp_path, conn):
    base = tmp_path / "agents"
    (base / "x_agent").mkdir(parents=True)
    r = AgentRegistry(conn)
    p = base / "x_agent" / "profile.yaml"
    p.write_text("- not a mapping", encoding="utf-8")
    with pytest.raises(ValidationFailed):
        r.load_definition_file(p)
    p.write_text(yaml.safe_dump(valid_def(id="other")), encoding="utf-8")  # id != folder
    with pytest.raises(ValidationFailed, match="folder name"):
        r.load_definition_file(p)
    p.write_text("a: [unclosed", encoding="utf-8")
    with pytest.raises(ValidationFailed, match="invalid YAML"):
        r.load_definition_file(p)
    (tmp_path / "secret.txt").write_text("top secret")
    d = valid_def(id="x_agent", instructions="")
    d["instructions_file"] = "../../secret.txt"          # path traversal attempt
    p.write_text(yaml.safe_dump(d), encoding="utf-8")
    with pytest.raises(ValidationFailed, match="escapes"):
        r.load_definition_file(p)
    d["instructions_file"] = "inst.md"
    (base / "x_agent" / "inst.md").write_text("hello", encoding="utf-8")
    p.write_text(yaml.safe_dump(d), encoding="utf-8")
    assert r.load_definition_file(p).instructions == "hello"
    with pytest.raises(ValidationFailed):
        r.load_directory(tmp_path / "missing")


def test_base_agent_prompt_is_honest_about_what_it_is(reg):
    agent = BaseAgent(reg.get("game_designer"))
    task = Task(id=7, project_id=1, title="Design loop", acceptance_criteria=["loop documented"])
    prompt = agent.build_prompt(task)
    assert "Design loop" in prompt and "loop documented" in prompt
    assert "report only what was actually done" in prompt
    assert agent.can(AgentPermission.WRITE_DOCS) and not agent.can(AgentPermission.WRITE_CODE)
