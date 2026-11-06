"""High priority: untrusted text must never reach the browser as HTML or active Markdown."""
import re
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from studioos.dashboard.components.ui import md_escape  # noqa: E402
from tests.integration.test_dashboard import SRC, make  # noqa: E402

PAYLOADS = [
    "<script>alert(1)</script>",
    '<img src=x onerror="alert(document.cookie)">',
    '<a href="javascript:alert(1)">click</a>',
    "<svg/onload=alert(1)>",
    '"><iframe src=//evil.test></iframe>',
    "<div<b>unclosed <b",
    "[click](javascript:alert(1))",
    "![track](http://evil.test/pixel.png)",
    "<style>body{display:none}</style>",
    "**bold** _it_ `code` ~~s~~ # H1 > quote | a | b |",
    "$$\\sqrt{x}$$ :smile: &amp; &lt;b&gt; ‮ rtl \x00 nul",
    "line1\nline2\n\n- list\n1. item",
]

# the same hostile text in every user-controlled field
SEED = '''
from studioos.core.models import ActionCategory, MemoryScope
P = {payloads!r}
for i, bad in enumerate(P):
    proj = o.tasks.create_project("proj-%d %s" % (i, bad), description=bad)
    t = o.tasks.create_task(proj.id, "task-%d %s" % (i, bad), description=bad, acceptance_criteria=[bad],
                            deliverables=[bad], assignee_agent_id="game_designer")
    o.approvals.request(ActionCategory.DESTRUCTIVE_OP, "subject-%d %s" % (i, bad), "agent:marketing_agent", details=bad)
    o.memory.create(MemoryScope.PROJECT, "quest", "key-%d" % i, bad, principal=o.agent_principal("narrative_designer"),
                    title="title-%d %s" % (i, bad), project_id=proj.id)
    o.memory.create(MemoryScope.PROJECT, "character", "k2-%d" % i, bad, principal=o.people.owner,
                    title=bad, project_id=proj.id)
'''.replace("{payloads!r}", repr(PAYLOADS))

UNESC_LT = re.compile(r"(?<!\\)<")
UNESC_LINK = re.compile(r"(?<!\\)\]\(")
UNESC_IMG = re.compile(r"(?<!\\)!\[")
MARKDOWNISH = ("markdown", "caption", "subheader", "header", "title", "warning", "error", "info", "success")


def interpreted_text_elements(at):
    for kind in MARKDOWNISH:
        for el in getattr(at, kind):
            yield kind, el


def assert_inert(at, page):
    assert not at.exception, f"{page}: {at.exception}"
    for kind, el in interpreted_text_elements(at):
        v = el.value
        if kind == "markdown":
            assert not getattr(el, "allow_html", False), f"{page}: markdown with allow_html: {v[:80]!r}"
        assert not UNESC_LT.search(v), f"{page} {kind}: unescaped '<' in {v[:120]!r}"
        assert not UNESC_LINK.search(v), f"{page} {kind}: live markdown link in {v[:120]!r}"
        assert not UNESC_IMG.search(v), f"{page} {kind}: live markdown image in {v[:120]!r}"
        assert "javascript:" not in v.replace("\\", "") or "\\:" in v, f"{page}: javascript: scheme left active"


@pytest.mark.parametrize("page", ["projects", "tasks", "approvals", "memory", "overview", "quality",
                                  "budget", "workflows"])
def test_hostile_text_is_inert_on_every_page(tmp_path, page):
    at = make(tmp_path, page, seed=SEED).run()
    assert_inert(at, page)


def test_hostile_text_is_inert_for_every_selectable_record(tmp_path):
    """The default selection is only the first record; also render the others."""
    for page, key in (("tasks", "tk_sel"), ("projects", "pj_sel"), ("memory", "mem_sel")):
        at = make(tmp_path, page, seed=SEED).run()
        if page == "memory":                                   # entries live under the project scope
            at.radio(key="mem_scope").set_value("project").run()
            for j in range(len(at.selectbox(key="mem_proj").options)):
                at.selectbox(key="mem_proj").select_index(j).run()
                assert_inert(at, f"memory/project[{j}]")
        widget = next((s for s in at.selectbox if s.key == key), None)
        assert widget is not None, f"{page}: no {key} selector"
        for i in range(len(widget.options)):
            widget.select_index(i).run()
            assert_inert(at, f"{page}[{i}]")


def test_agent_output_and_instructions_are_shown_as_plain_text(tmp_path):
    seed = SEED + '''
t = o.tasks.list_tasks()[0]
o.tasks.submit(t.id); o.tasks.refresh(t.project_id)
ex = o.executions.schedule(t.id, "claude_assisted", "x"); o.executions.run(ex.id, "x")
o.executions.attest_ai_result(ex.id, P[1] + P[6] + P[7], o.people.owner)
'''
    at = make(tmp_path, "tasks", seed=seed).run()
    assert_inert(at, "tasks")
    shown_as_text = [t.value for t in at.text]
    assert any("onerror" in s or "javascript:" in s or "pixel.png" in s for s in shown_as_text), \
        "AI output should be displayed verbatim as inert plain text"


def test_unsafe_html_is_limited_to_one_static_css_constant():
    hits = []
    for f in (SRC / "studioos").rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        for m in re.finditer(r"unsafe_allow_html\s*=\s*True", text):
            hits.append((f.relative_to(SRC).as_posix(), text[max(0, m.start() - 60):m.start()].strip()))
    assert len(hits) == 1 and hits[0][0] == "studioos/dashboard/components/ui.py" and "CSS" in hits[0][1], hits
    ui = (SRC / "studioos/dashboard/components/ui.py").read_text(encoding="utf-8")
    css = re.search(r'CSS = """(.*?)"""', ui, re.S).group(1)
    assert "{" in css and "$" not in css and "%s" not in css and "{{" not in css      # static: no interpolation
    for banned in ("st.html(", "components.html(", "components.v1"):
        assert not any(banned in f.read_text(encoding="utf-8") for f in (SRC / "studioos").rglob("*.py")), banned


@pytest.mark.parametrize("payload", PAYLOADS)
def test_md_escape_neutralizes_payloads(payload):
    out = md_escape(payload, limit=2000)
    assert "\n" not in out
    assert not UNESC_LT.search(out) and not UNESC_LINK.search(out) and not UNESC_IMG.search(out)
    for ch in "*_`#>|~$:[]()!":
        for m in re.finditer(re.escape(ch), out):
            assert m.start() > 0 and out[m.start() - 1] == "\\", f"unescaped {ch!r} in {out!r}"


def test_md_escape_limits_length_and_handles_non_strings():
    out = md_escape("a" * 1000, limit=50)
    assert out == "a" * 50 + "\\.\\.\\."                      # truncated; the dots are escaped as well
    assert md_escape(None) == "" and md_escape(12) == "12"
    assert md_escape(ValueError("a<b")) == "a\\<b"


@pytest.mark.parametrize("vulnerable_code", [
    'st.markdown(f"### {P} <b>x</b>", unsafe_allow_html=True)',          # the Phase 1 pattern
    'st.markdown("**" + P + "**")',                                      # unescaped, no html flag
    'st.caption("see " + P)',
    'st.subheader(P)',
])
def test_detector_catches_the_original_vulnerable_patterns(vulnerable_code):
    """Meta-test: the checker used above must FAIL on the old rendering style, or it proves nothing."""
    for payload in (PAYLOADS[1], PAYLOADS[6], PAYLOADS[7]):
        code = f"import streamlit as st\nP = {payload!r}\n{vulnerable_code}\n"
        at = AppTest.from_string(code).run()
        with pytest.raises(AssertionError):
            assert_inert(at, "synthetic")
