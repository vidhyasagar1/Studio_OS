# Roadmap

## Phase 1 (this delivery) - management foundation. See PROJECT_STATUS.md for exact status.

## Phase 2 - proposed
1. **Identity**: bind approver/actor to the Windows user or SSO; session login for the dashboard.
2. **Real Unity loop**: point at an actual Unity 2022.3 project; run editor tests/builds via a supported,
   approved command runner; ingest results and logs automatically as evidence.
3. **Supported AI execution**: if/when API access and budget are authorized, implement a real provider behind
   `AIProvider` with token/cost tracking feeding the Budget Manager (still approval-gated).
4. **Memory**: FTS5 search, per-agent retrieval packs; later optional embeddings.
5. **Workflow definitions**: more pipelines (vertical slice, patch release), conditional stages, approvals as stage gates.
6. **Dashboard**: richer graphs (dependency DAG), notifications, export/import, accessibility pass.
7. **Release**: Steamworks build upload checklist automation behind production-release approval.
8. **Ops**: scheduled backups, DB encryption at rest, CI running the test suite.
