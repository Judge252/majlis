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

## Comments

Implementation record (review decisions that are reversible in data/config, so they are recorded here rather than in an ADR):

- **Weight = LRU tie-break.** Selection is `last_used_at NULLS FIRST, weight DESC, created_at ASC`; weight decides between equally-stale keys (fresh keys at setup), not a priority tier or weighted fair-share. LRU governs steady state.
- **Quota = attempted calls per UTC day** (`date_trunc('day', ... UTC)`). `success`, `rate_limited`, `provider_error`, `client_error` and `network_error` count; `skipped_cooldown` and `skipped_quota` do not. Quota is counted from the usage log, so there is no counter to drift.
- **No Redis rotation pointer in ticket 01.** There is no hot path yet (chat/transcription arrive in later tickets) and a cached ordering goes stale as soon as `last_used_at` changes. The indexed Postgres query is the source of truth; a pointer can be added with the real hot path without changing the service interface.
- **Cooldown covers 429, 5xx and network errors.** A `client_error` (rejected key or model) disables the row instead of cooling it down, because waiting cannot fix it; an admin re-enables or rotates explicitly.
- **`last_used_at` is written on every attempt, including failed ones, never on skips.** Skip rows are written only for ineligible keys actually reached in LRU order before a call succeeds (or before the candidate list is exhausted), so a cold key that is not in the way does not log a row on every call.
- **Native PG enums** for provider, purpose and outcome (`llm_provider`, `llm_purpose`, `llm_call_outcome`); `model` stays `varchar(120)` so adding a model is a row, not a deploy. Future enum value additions need a hand-written reversible ALTER.
- The API-process decrypt for the probe is the one non-reversible-in-data deviation and is recorded in ADR-0018.
- Migration proof on `majlis_test` (Postgres 18.6): `alembic upgrade head` creates the three enum types (`llm_provider`, `llm_purpose`, `llm_call_outcome`); `alembic downgrade -1` drops all three (count 0); `alembic upgrade head` recreates them (count 3). Reversible in both directions.
- Quota is enforced at selection time from the usage-log count. Concurrent probes for the same provider can both observe a below-quota count and overshoot by one; the admin test path is single-user and low-volume, so this is accepted for ticket 01. Ticket 02's hot path must make the increment atomic (a conditional counter update or a per-provider lock) before callers can run concurrently.
