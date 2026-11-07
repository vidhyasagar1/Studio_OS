# Project memory files

Per-project knowledge lives in SQLite (Studio Memory, scope `project`) and is isolated per project.
Markdown files for a project live in `projects/<project_id>/` at the repository root and can be
imported with `MemoryManager.import_markdown_file`.
