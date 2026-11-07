# Roadmap

Done (see `FINAL_IMPLEMENTATION_REPORT.md`): management platform, governance, central authorization, audit integrity, integer money, encrypted
backups, real AI provider clients (mock-tested), real Unity validation on a disposable game, Studio Director plans and branching, completed
dashboard, Windows operations, performance and reliability measurements.

## Next (needs a decision, credentials or a library the organization has not approved)
1. **First live AI run**: with a key, `STUDIOOS_EXTERNAL_API_ENABLED=true`, a granted and activated project, and `STUDIOOS_LIVE_PROVIDER_TESTS=1`
   run `tests/live/test_live_providers.py` (a few paid tokens) and adjust the clients to whatever the real APIs return.
2. **Backups that survive a profile loss**: an AES-GCM provider (the `cryptography` package) with an externally held key behind `EncryptionProvider`.
3. **Encryption at rest** for the live database; DB-level user separation if StudioOS ever serves more than one workstation (it has no TLS and is localhost only).
4. **Unity**: other patch versions, IL2CPP and other platforms, a content-rich game, rendering checks, PlayMode with graphics, long and concurrent builds.
5. **Memory**: embeddings behind the existing interface; chunked audit verification for multi-million-event logs.
6. **Director**: effort estimates from history instead of a placeholder, agent re-selection when an agent is unavailable, an evaluation of real local-model plans.
7. **Release**: Steamworks upload checklist automation behind a production-release approval (publishing is denied by policy today).
8. **Ops**: scheduled backups (no daemon exists), CI running the suite, a signed installer instead of `setup.bat`.

## Not planned
Unattended autonomous agents, payment processing, publishing without a human, remote access without TLS and hardening.
