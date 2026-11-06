"""Unity compiler-log ingestion: result shape, classification, markers, limits."""
from studioos.integrations.unity import csharp

KEYS = {"errors", "warnings", "error_count", "warning_count", "by_category", "other_error_lines", "marker"}


def test_result_always_has_every_key():
    for log in ("", "nothing here", "A.cs(1,1): error CS0103: x\n"):
        r = csharp.ingest_compiler_log(log)
        assert set(r) == KEYS
        assert set(r["by_category"]) == {"errors", "warnings"}


def test_known_error_categories():
    log = ("A.cs(1,1): error CS1002: ; expected\nA.cs(2,1): error CS0103: no name\n"
           "A.cs(3,1): error CS0029: cannot convert\n")
    r = csharp.ingest_compiler_log(log)
    assert r["error_count"] == 3 and r["warning_count"] == 0
    assert r["by_category"]["errors"] == {"syntax": 1, "missing_reference": 1, "type_error": 1}
    assert [e["category"] for e in r["errors"]] == ["syntax", "missing_reference", "type_error"]


def test_unknown_error_code_is_other_not_dropped():
    r = csharp.ingest_compiler_log("A.cs(1,1): error CS9999: strange\n")
    assert r["error_count"] == 1 and r["errors"][0]["category"] == "other"
    assert r["by_category"]["errors"] == {"other": 1}
    assert csharp.classify_diagnostic("CS9999") == "other" and csharp.classify_diagnostic("") == "other"


def test_warnings_are_not_errors():
    r = csharp.ingest_compiler_log("A.cs(1,1): warning CS0618: obsolete\nA.cs(2,1): warning CS0168: unused\n")
    assert r["error_count"] == 0 and r["warning_count"] == 2 and r["errors"] == []
    assert r["by_category"]["warnings"] == {"obsolete": 1, "unused": 1} and r["by_category"]["errors"] == {}
    mixed = csharp.ingest_compiler_log("A.cs(1,1): warning CS0618: o\nA.cs(2,1): error CS0103: e\n")
    assert mixed["error_count"] == 1 and mixed["warning_count"] == 1


def test_failure_markers():
    for m in ("Build Finished, Result: Failure.", "Build failed", "Scripts have compiler errors",
              "Aborting batchmode due to failure"):
        assert csharp.ingest_compiler_log("x\n" + m + "\n")["marker"] == "failure"


def test_success_markers():
    for m in ("Build Finished, Result: Success.", "Build completed with a result of 'Succeeded'"):
        assert csharp.ingest_compiler_log(m)["marker"] == "success"


def test_failure_marker_beats_success_marker_in_either_order():
    a = "Build Finished, Result: Success.\nScripts have compiler errors\n"
    b = "Scripts have compiler errors\nBuild Finished, Result: Success.\n"
    assert csharp.ingest_compiler_log(a)["marker"] == "failure"
    assert csharp.ingest_compiler_log(b)["marker"] == "failure"


def test_no_recognizable_marker_is_unknown_not_success():
    r = csharp.ingest_compiler_log("Unity starting\nimporting\nbye\n")
    assert r["marker"] is None and r["error_count"] == 0     # clean log without marker is still not 'success'


def test_limit_truncates_lists_but_not_totals():
    log = "".join(f"A.cs({i},1): error CS0103: n{i}\n" for i in range(1, 8))
    log += "".join(f"B.cs({i},1): warning CS0168: u{i}\n" for i in range(1, 6))
    r = csharp.ingest_compiler_log(log, limit=3)
    assert len(r["errors"]) == 3 and len(r["warnings"]) == 3
    assert r["error_count"] == 7 and r["warning_count"] == 5
    assert r["by_category"]["errors"] == {"missing_reference": 7} and r["by_category"]["warnings"] == {"unused": 5}


def test_non_cs_error_lines_counted_separately():
    r = csharp.ingest_compiler_log("Shader error in 'X': bad\nUnhandled exception: boom\n")
    assert r["other_error_lines"] == 2 and r["error_count"] == 0
