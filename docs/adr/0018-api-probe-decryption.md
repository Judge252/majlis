# ADR-0018: API-process decryption for the ticket-01 key probe

Status: accepted

## Context

ADR-0003 stores provider keys Fernet-encrypted in Postgres and says they are
decrypted only in worker memory. The ai-pipeline spec repeats that rule. But
ticket 01 must prove the vault works on its own before chat or transcription
exists, and its demoable slice is an admin **test key** action: add a Groq key,
press test, see the call in the usage log. There is no worker process until
ticket 02 (ADR-0016/0017), so the probe has nowhere else to run.

## Decision

For ticket 01 only, the probe decrypts one provider key in the API process,
held in a local variable for the duration of one HTTP call. Decryption lives
in one module (`app/core/llm/crypto.py`); no other code path decrypts a key.
The plaintext is never persisted, logged, returned by an endpoint, or sent to
the browser. The one deliberate exception is `key_hint`: the last four
characters of the plaintext, derived at add/rotate time and stored as a
display suffix. It is not a credential and is never enough to use the key.
The master encryption key is the only provider-related secret in the
environment; provider keys stay in Postgres as ciphertext and never appear in
`.env` or a frontend bundle.

Provider diagnostics are redacted on every surface before they are stored:
response body, request URL, and transport exception text.

## Consequences

- The API process briefly holds a provider secret in memory. This is a
  deliberate, temporary deviation from "worker memory only", not a precedent.
- Ticket 02 must move the call path into the Celery worker and remove the
  API-side decrypt; the vault service interface is already worker-compatible
  (it owns its transaction and takes a provider registry as an argument).
- If a probe is ever exposed to a non-admin, this exception must be revisited
  before that surface ships.
- Master-key rotation is a config change: `MASTER_ENCRYPTION_KEY` accepts a
  comma-separated list; the first key encrypts and all keys decrypt.
