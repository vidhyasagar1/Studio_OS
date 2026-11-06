# Unity Integration (Phase 7)

Target: Unity 2022.3 LTS, Windows, PC/Steam. Everything below was tested against **synthetic** Unity project folders and a
**fake editor script**; no real Unity project or editor was used. Real-editor behaviour was unverified at that time; **superseded for the basic path by "Real Unity validation (Phase 9)" at the end of this file** (minimal probe project only).

## Registry (`integrations/unity/registry.py`) - COMPLETE (synthetic)
* One Unity project per StudioOS project. Registration needs a verified human (`operate`). The folder must be absolute, resolve
  (links followed) inside `STUDIOOS_UNITY_ROOTS`, contain `Assets/` and `ProjectSettings/ProjectVersion.txt`, and not overlap an
  already registered project (equal, parent or child).
* The path is re-validated against the approved roots on **every** use (inspection, asset checks, builds), so a changed root or a
  moved folder is detected (`status=missing`).
* Inspection is read-only and stored: editor version, validation issues, build settings and scene list, scene manifest,
  asset manifest (by category/extension, missing `.meta`), source structure, package manifest, assembly definitions,
  C# inventory. A test hashes the whole project tree before and after to prove nothing is modified.
* Health: `ok` / `warning` / `error`; `status`: registered / valid / invalid / missing. A non-2022.3 editor is an error.

## C# inspection (`csharp.py`) - basic, **regex-based, not full C# semantic analysis**
Comments and string literals (regular, verbatim, interpolated, char) are stripped in one left-to-right pass, then patterns find
namespaces, classes/interfaces/structs/enums, base types, methods, fields, `GetComponent/AddComponent/RequireComponent`
references, usings and a basic in-project dependency map. The result states `analysis: basic_regex_not_semantic`.
**This is regex-based inspection, not full C# semantic analysis.** Known limits: constructors, properties, preprocessor
directives, raw string literals and attributes with arguments are not understood; nesting is not represented (flat type list);
methods/fields are matched by statement pattern and can be missed (e.g. members without a return type or modifiers it expects) or
over-reported; partial classes are not merged; files over 1 MB are skipped. Source text is never compiled, loaded or executed
(a test checks the module imports nothing that could). It does not resolve types or run a compiler.
Compiler diagnostics (`file(line,col): error CSxxxx`) are ingested from logs. Generated C# lives in deliverables
(`code_proposal`), never inside a Unity project, until a human reviews it.

## Asset manifest - COMPLETE (synthetic)
Statuses `planned, requested, in_production, imported, reviewed, approved, rejected` (forward-only; `approved` is final).
Listing an asset never asserts that it exists: **imported** requires a real file inside *this project's* registered folder
(`file_verified`). `reviewed`, `approved`, `rejected` need a verified human; agents may only move work through
planned/requested/in_production/imported. `reconcile_assets` reports files that vanished.

## Runner (`runner.py`) - COMPLETE but disabled by default; dependent on external configuration
Enabled only when `STUDIOOS_UNITY_EXECUTION_ENABLED=true` **and** `STUDIOOS_UNITY_EDITOR_PATH` points at an existing file, the
project is registered and `valid`, the project's execution mode is not `planning_only`, and a verified human with `operate`
asks, **for a task of the same open project** (every run is tied to a project, a task and audit events). Policy rule
`unity.execute` enforces the mode and enablement; registration, inspection and asset changes use `unity.register`,
`unity.inspect`, `unity.asset_update`. The editor executable must be absolute, an existing file named `Unity.exe`/`unity`, and located
outside any project, evidence or import folder.
* Subprocess: `shell=False`, argument list only, fixed flags (`-batchmode -nographics -quit -projectPath ... -logFile ...
  -buildWindows64Player` / `-runTests -testPlatform ... -testResults ...`), values validated against allowlists
  (target `StandaloneWindows64`, configuration Debug/Release, platform EditMode/PlayMode), cwd = a run directory under the
  evidence root, stdin closed, output captured, `STUDIOOS_UNITY_RUN_TIMEOUT` with process-tree termination (`taskkill /T /F`
  on Windows) on timeout, audit entries for start and result. The Unity project is never written to.
* **Success is evidence-based.** `succeeded` needs exit code 0 **and** a non-empty log **and** the expected build output
  (non-empty `Game.exe`) **and** zero compiler errors; test runs need a parseable NUnit XML with no failures. Otherwise the
  status is `failed`, `timed_out` or `evidence_missing`.
* Not done: passing `-executeMethod` (it would require a script inside the project), other build targets, PlayMode CI,
  Steam upload.

## Records
`unity_runs` (build/test runs with version, target, configuration, timestamps, exit code, log/output paths, errors,
warnings, test counts), plus the Phase 1 `unity_builds` (human-recorded, evidence file required) and `unity_test_runs`
(ingested XML). Release plans may attach only a *succeeded* build run of the same project.

## Agents
Technical Director, Unity Programmer, Art Director, Asset Creator, Audio Designer, QA Engineer and Release Manager appear as
stage owners in the A-J pipeline (`PRODUCTION_PIPELINE.md`). They work through tasks and deliverables; none can run Unity or
approve assets.

## Continuation additions (synthetic projects at the time; see the Phase 9 real-Unity validation below)
* **Build configuration validation** (`UnityRegistry.validate_build_configuration`): errors (no scenes, all scenes disabled, enabled
  scene missing or outside `Assets/`, editor not 2022.3) **block StudioOS from launching a build**; warnings (duplicate scene, missing
  productName/companyName/Packages manifest, non-numeric bundleVersion) are reported. Read-only.
* **Asset validation** (`validate_assets`): duplicate GUIDs, manifest assets missing on disk (errors); missing `.meta` and empty files
  (warnings). Reports only; never fixes.
* **Diagnostics:** compiler errors/warnings are classified (syntax, missing_reference, type_error, obsolete, unused, other) by C# error
  code; a Unity failure marker in the log makes a run `failed` even with exit code 0; a success marker alone never makes a build succeed.
* **Test results:** failing test names and messages (truncated) are included in the run detail.
* **Restart recovery:** runs left `running` by a crash are closed as `failed` ("outcome unknown") by `recover_after_restart`.
* Execution authorization is project-level: policy `unity.execute` plus the `execute` capability on members-only projects.
Not done: validation against a real Unity project, real log format coverage beyond the markers above, other build targets, `-executeMethod`.


## Real Unity validation (Phase 9, 2026-11-06) - minimal probe project only
Environment: Unity Hub with Editor `2022.3.28f1` installed under `C:\Program Files\Unity\Hub\Editor\2022.3.28f1`. Unity reports
`Version is '2022.3.28f1 (6bae5ce6b222) revision 7056988'`. A **minimal probe project** (one script, one scene, no packages, created for
this validation; **not a game**) was driven in an isolated scratch directory with an isolated database:

| Step | Observed result |
|---|---|
| Open + quit in batchmode (`-batchmode -nographics -quit`) | exit 0, "Exiting batchmode successfully now!", 0 compiler errors; Unity generated 20+ `ProjectSettings` files and `.meta` files; first open ~10-15 s |
| Registry `register` + `inspect` | `valid` / `ok`, editor version `2022.3.28f1` |
| `validate_build_configuration` before a scene existed | **not buildable: "no scenes in EditorBuildSettings"** - StudioOS refused to start a build (correct) |
| Editor script creating a scene + build settings | exit 0, `Probe.unity` and its `.meta` created by Unity |
| `validate_build_configuration` / `validate_assets` afterwards | buildable / valid, no issues |
| Build through `UnityRunner.run_build` (clean project) | **succeeded**: exit 0, log present, `Game.exe` and `Game_Data` produced, 0 errors; the log contains `Build Finished, Result: Success.`; about 23 s |
| Build through the runner with a script containing syntax errors | **failed**: exit 1, 3 errors `CS1525` classified `syntax`, marker `failure`; real compiler diagnostics parsed (file paths use backslashes) |

Observed in Unity's log: licensing-client messages (`Code 10 while verifying Licensing Client signature ... ignoring`, `Access token is
unavailable`) followed by `Successfully updated license`; builds were not blocked.

**Not verified:** a real game project, package resolution / registry access, the Unity Test Framework (`-runTests`), IL2CPP or other
platforms, long builds, concurrent runs, another Unity patch version. Treat the integration as **validated for the basic open / inspect /
build / error-classification path on a minimal project**, not as production-proven. The repeatable procedure is in
`OPERATIONAL_RUNBOOK.md` (section 7).
