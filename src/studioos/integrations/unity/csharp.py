"""Basic, regex-based C# inspection. **This is NOT semantic analysis**: it does not build a syntax tree, resolve
types, understand every language construct (preprocessor directives, raw string literals, attributes with arguments,
constructors, properties, nested-type structure, partial classes across files) or run the compiler. Output is advisory
inventory data and may miss or over-report items. File contents are treated as text only: nothing is compiled, loaded,
imported or executed, and nothing inside a script is followed as an instruction."""
from __future__ import annotations

import re
from pathlib import Path

from ...core.exceptions import ValidationFailed
from .project import _resolve_dir, _walk

MAX_FILE_BYTES = 1_000_000
MAX_FILES = 5000

# ONE left-to-right pass: whichever token starts first wins, so a comment marker inside a string (or a quote inside a
# comment or char literal) is handled correctly. Verbatim (@"..", multi-line, "" escapes), interpolated ($"..") and
# char literals are supported; an unterminated block comment runs to the end of the file.
_STRIP = re.compile(
    r"""(?P<str>@"(?:[^"]|"")*"|\$@?"(?:[^"\\\n]|\\.)*"|"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.){1,8}')"""
    r"""|(?P<com>//[^\n]*|/\*.*?\*/|/\*.*\Z)""", re.S)
_NS = re.compile(r"^\s*namespace\s+([\w.]+)", re.M)
_TYPE = re.compile(
    r"(?:^|(?<=[{};]))\s*(?:\[[^\]\n]*\]\s*)*(?:(?:public|internal|private|protected|static|abstract|sealed|partial)\s+)*"
    r"(class|interface|struct|enum)\s+(\w+)(?:\s*<[^>{;]{0,200}>)?(?:\s*:\s*([^{;]{1,400}))?", re.M)
_NOT_A_TYPE = (r"(?!(?:return|new|else|await|throw|yield|using|lock|if|for|foreach|while|switch|catch|case|goto|var"
               r"|typeof|nameof)\b)")
_METHOD = re.compile(
    r"(?:^|(?<=[{};]))[ \t]*(?:(?:public|private|protected|internal|static|virtual|override|abstract|async|sealed|extern)[ \t]+)*"
    + _NOT_A_TYPE + r"[\w<>\[\],.?]+[ \t]+(\w+)[ \t]*(?:<[^>(\n]{0,80}>)?[ \t]*\([^)]{0,600}\)[ \t]*"
    r"(?:where\b[^{;=]{0,200})?(?:\{|=>|;|\r?$)", re.M)
_FIELD = re.compile(r"(?:^|(?<=[{};]))\s*(?:\[SerializeField\]\s*)?(?:(?:public|private|protected|internal|static|readonly)\s+)+"
                    r"([\w<>\[\],.?]+)\s+(\w+)\s*(?:=[^;]*)?;", re.M)
_COMPONENT_REF = re.compile(r"(?:GetComponent|AddComponent|FindObjectOfType|RequireComponent)\s*"
                            r"(?:<\s*|\(\s*typeof\s*\(\s*)(\w+)")
_USING = re.compile(r"^\s*using\s+([\w.]+)\s*;", re.M)
# The file token must START at a line start or after whitespace and is at most 300 characters: without that anchor a long run of
# non-space characters is re-scanned from every position (quadratic; a 10 MB crafted log took ~170 s - found by the WP12 measurements).
_COMPILER_ERR = re.compile(r"(?:^|(?<=\s))(?P<file>[^\s(]{1,300}\.cs)\((?P<line>\d+),(?P<col>\d+)\):\s*(?P<sev>error|warning)\s+"
                           r"(?P<code>CS\d+):\s*(?P<msg>.*)", re.M)
_MONO = re.compile(r":\s*(?:[\w.]*\.)?MonoBehaviour\b|:\s*(?:[\w.]*\.)?ScriptableObject\b")
_NOT_METHODS = {"if", "for", "foreach", "while", "switch", "using", "lock", "catch", "return"}


def parse_source(text: str) -> dict:
    """Inventory of one C# source string (comments and string literals removed first). Never raises on malformed input."""
    clean = _STRIP.sub(lambda m: '""' if m.group("str") is not None else " ", text)
    types = []
    for m in _TYPE.finditer(clean):
        raw_bases = re.split(r"\bwhere\b", m.group(3) or "")[0]
        bases = [" ".join(b.split()) for b in raw_bases.split(",") if b.strip()]
        types.append({"kind": m.group(1), "name": m.group(2), "bases": bases})
    return {
        "namespaces": sorted(set(_NS.findall(clean))),
        "types": types,                       # flat list: nesting is not represented
        "methods": sorted({m for m in _METHOD.findall(clean) if m not in _NOT_METHODS}),
        "fields": sorted({f"{t} {n}" for t, n in _FIELD.findall(clean)}),
        "component_references": sorted(set(_COMPONENT_REF.findall(clean))),
        "usings": sorted(set(_USING.findall(clean))),
        "unity_behaviour": bool(_MONO.search(clean)),
    }


def inventory(project_path: str | Path) -> dict:
    """Scan Assets/ (never following symlinks or junctions) and return per-script inventory plus a basic dependency map."""
    root = _resolve_dir(project_path)
    assets = root / "Assets"
    if not assets.is_dir():
        raise ValidationFailed("no Assets folder")
    scripts, skipped = [], []
    for f in _walk(assets):
        if f.suffix != ".cs":
            continue
        if len(scripts) >= MAX_FILES:
            skipped.append("(file limit reached)")
            break
        rel = f.relative_to(root).as_posix()
        if f.stat().st_size > MAX_FILE_BYTES:
            skipped.append(f"{rel} (too large)")
            continue
        data = parse_source(f.read_text(encoding="utf-8", errors="replace"))
        data["path"] = rel
        scripts.append(data)
    defined = {t["name"]: s["path"] for s in scripts for t in s["types"]}
    deps: dict[str, list[str]] = {}
    for s in scripts:
        refs = set(s["component_references"])
        for t in s["types"]:
            refs.update(t["bases"])
        targets = sorted({defined[r] for r in refs if r in defined and defined[r] != s["path"]})
        if targets:
            deps[s["path"]] = targets
    return {"analysis": "basic_regex_not_semantic", "script_count": len(scripts), "scripts": scripts,
            "dependencies": deps, "skipped": skipped, "naming_warnings": naming_warnings(scripts),
            "type_count": sum(len(s["types"]) for s in scripts)}


def naming_warnings(scripts: list[dict]) -> list[str]:
    """Unity binds a MonoBehaviour/ScriptableObject to its FILE: the class must be named like the file. A second such class in a
    file (or a mismatched name) works in the editor but its serialized references break in a built player (found by the WP8
    real-Unity validation: a scene referencing the second class in a shared file produced a player that crashed on load).
    Regex-based and advisory, like the rest of this module."""
    behaviours = {t["name"] for s in scripts for t in s["types"]
                  if any(b.split(".")[-1] in ("MonoBehaviour", "ScriptableObject") for b in t["bases"])}
    changed = True
    while changed:                                        # classes deriving from an in-project behaviour are behaviours too
        changed = False
        for s in scripts:
            for t in s["types"]:
                if t["name"] not in behaviours and any(b.split(".")[-1] in behaviours for b in t["bases"]):
                    behaviours.add(t["name"])
                    changed = True
    out = []
    for s in scripts:
        stem = s["path"].rsplit("/", 1)[-1][:-3]
        for t in s["types"]:
            if t["kind"] == "class" and t["name"] in behaviours and t["name"] != stem:
                out.append(f"{s['path']}: class {t['name']} is a MonoBehaviour/ScriptableObject but the file is named {stem}.cs; "
                           "Unity needs the class and file names to match (one such class per file), otherwise references to it "
                           "can break in a build")
    return out[:50]


# Diagnostic classification by C# compiler code (advisory; unknown codes are 'other').
_CATEGORIES = {
    "syntax": {"CS1001", "CS1002", "CS1003", "CS1513", "CS1514", "CS1519", "CS1525", "CS1026", "CS1022", "CS8803"},
    "missing_reference": {"CS0103", "CS0246", "CS0234", "CS0117", "CS1061", "CS0122", "CS0012", "CS0006"},
    "type_error": {"CS0029", "CS0266", "CS0019", "CS1503", "CS0165", "CS0161", "CS0120", "CS0050", "CS0051"},
    "obsolete": {"CS0618", "CS0612"},
    "unused": {"CS0168", "CS0219", "CS0169", "CS0414", "CS0649", "CS0067"},
}
_SUCCESS_MARKERS = ("Build Finished, Result: Success", "Build completed with a result of 'Succeeded'")
_FAILURE_MARKERS = ("Build Finished, Result: Failure", "Build completed with a result of 'Failed'", "Build failed",
                    "Scripts have compiler errors", "Aborting batchmode due to failure")
_OTHER_ERRORS = re.compile(r"^(?:Shader error in|Unhandled exception|Assertion failed|.*: error:.*)", re.M)


def classify_diagnostic(code: str) -> str:
    for name, codes in _CATEGORIES.items():
        if code in codes:
            return name
    return "other"


def result_marker(text: str) -> str | None:
    """'failure' if the log carries a Unity failure marker, 'success' if only a success marker, else None (unknown).
    A failure marker always wins; a success marker is never sufficient on its own for a build to count as successful."""
    sample = text[:20_000_000]
    if any(m in sample for m in _FAILURE_MARKERS):
        return "failure"
    return "success" if any(m in sample for m in _SUCCESS_MARKERS) else None


def ingest_compiler_log(text: str, limit: int = 500) -> dict:
    """Extract `file(line,col): error CSxxxx: message` diagnostics from Unity/MSBuild log text, classified by category."""
    errors, warnings = [], []
    for m in _COMPILER_ERR.finditer(text[:20_000_000]):
        item = {k: m.group(k) for k in ("file", "line", "col", "code", "msg")}
        item["category"] = classify_diagnostic(item["code"])
        (errors if m.group("sev") == "error" else warnings).append(item)
    by_cat: dict[str, dict[str, int]] = {"errors": {}, "warnings": {}}
    for kind, items in (("errors", errors), ("warnings", warnings)):
        for i in items:
            by_cat[kind][i["category"]] = by_cat[kind].get(i["category"], 0) + 1
    other = len(_OTHER_ERRORS.findall(text[:20_000_000]))          # lines that are errors but not CS-coded
    return {"errors": errors[:limit], "warnings": warnings[:limit], "error_count": len(errors),
            "warning_count": len(warnings), "by_category": by_cat, "other_error_lines": max(0, other),
            "marker": result_marker(text)}
