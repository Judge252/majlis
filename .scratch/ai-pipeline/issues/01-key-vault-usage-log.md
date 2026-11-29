# 01: Key vault + LLM usage log

**What to build:** the admin can add, disable and rotate provider API keys entirely inside the app — without touching environment variables — and can see every AI call that was made with them. A test action proves the vault works on its own before any chat or transcription exists: add a Groq key, press test, see the call in the usage log, and watch a failing key get skipped on the next call.

**Blocked by:** None (can start immediately).

**Status:** ready-for-agent

- [ ] Admin-only CRUD for keys: provider, model, encrypted key, weight, active flag and quota; teachers and students cannot reach any part of it.
- [ ] The master encryption key is the only secret in the environment. Provider keys never appear in env vars, logs, errors shown to non-admins, or frontend bundles; they are Fernet-encrypted at rest and decrypted only in worker memory.
- [ ] Selection is least-recently-used, skips keys that return 429/5xx, and keeps a fast pointer in Redis. A test proves a failing key is bypassed and that the log records the skip.
- [ ] Every call records provider, model, tokens, latency and error; the admin can read the log and see rotation decisions.
- [ ] A "test key" action makes a real call through the same selection path and writes a usage row — this is the demoable slice.
- [ ] Provider and model are data, not code: adding a new model requires no code deploy.
- [ ] When all keys are exhausted or disabled, callers get a graceful busy error mapped to Arabic copy in the detail catalog; the generic fallback never says "try again".
- [ ] Migrations follow the repo flow (models → autogenerate → read → fix → upgrade → test), are synchronous, and are reversible on Postgres; tests run on `majlis_test` with per-test isolation, never SQLite.

## Notes

Supersedes majlis-v1 ticket 10. Follows ADR-0003 (encrypted keys in DB, rotation) and ADR-0006 (Groq/OpenRouter generation, Gemini embeddings, never in `.env`). This is the only tile in the epic that creates provider-key infrastructure; every later AI ticket consumes it.
