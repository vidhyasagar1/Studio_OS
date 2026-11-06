from pathlib import Path
from types import SimpleNamespace

import pytest

from studioos.core.database import init_db

REPO = Path(__file__).resolve().parents[1]
AGENTS_DIR = REPO / "agents"
PASSPHRASE = "correct horse battery staple"          # test-only credential for temporary databases


def make_people(identity):
    """Bootstrap an owner and one operator per role; return signed principals."""
    identity.create_operator("Vidhya", "owner", PASSPHRASE)
    owner = identity.authenticate("Vidhya", PASSPHRASE)
    for name, role in (("Alice Approver", "approver"), ("Oscar Operator", "operator"),
                       ("Vera Viewer", "viewer")):
        identity.create_operator(name, role, PASSPHRASE, owner)
    return SimpleNamespace(
        owner=owner,
        approver=identity.authenticate("Alice Approver", PASSPHRASE),
        operator=identity.authenticate("Oscar Operator", PASSPHRASE),
        viewer=identity.authenticate("Vera Viewer", PASSPHRASE))


@pytest.fixture
def conn():
    c = init_db(":memory:")
    yield c
    c.close()


@pytest.fixture
def sandbox(tmp_path):
    """Allowed folders for dashboard/CLI path inputs in tests."""
    s = SimpleNamespace(unity=tmp_path / "allowed_unity", imports=tmp_path / "allowed_imports",
                        evidence=tmp_path / "allowed_evidence", outside=tmp_path / "outside")
    for p in (s.unity, s.imports, s.evidence, s.outside):
        p.mkdir()
    return s


@pytest.fixture
def orch(conn, tmp_path, sandbox):
    """Fully wired orchestrator on an in-memory DB: 14 agents, workflows, four operator roles."""
    from studioos.core.config import Settings
    from studioos.studio.orchestrator import StudioOrchestrator
    settings = Settings(db_path=tmp_path / "unused.db", agents_dir=AGENTS_DIR,
                        reports_dir=tmp_path / "reports", backup_dir=tmp_path / "bk",
                        log_dir=tmp_path / "logs", unity_roots=[sandbox.unity],
                        import_roots=[sandbox.imports], evidence_roots=[sandbox.evidence])
    o = StudioOrchestrator(conn, settings)
    o.bootstrap()
    o.people = make_people(o.identity)
    return o
