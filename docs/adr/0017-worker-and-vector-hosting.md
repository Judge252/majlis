# ADR-0017: Workers on Heroku, Qdrant Cloud for vectors, compose for development only

Status: accepted

## Context

ADR-0016 reintroduced a worker service for transcription and indexing. The API already runs on Heroku's container stack (ADR-0012) and the SPA on Cloudflare Pages (ADR-0013); docker-compose runs Redis and Qdrant locally. There is no Qdrant process type on Heroku, so production needs a separate home for the vector store and a process type for the Celery workers.

## Decision

- Production runs Celery as a Heroku **worker** process type, using the Heroku Key-Value Store over `rediss://` as broker/result backend.
- Production vectors live in **Qdrant Cloud** (free tier: 0.5 vCPU / 1 GB RAM / 4 GB disk), addressed by URL + API key; one collection per course as before.
- `docker-compose` keeps Redis, Qdrant and a worker service for local development and parity only; it is not a production target.

## Consequences

- A new billable worker dyno is required in production; one dyno per process type on basic dynos.
- Qdrant Cloud free tier caps index size, which is acceptable for a single study circle; upgrading is a config change, not a code change.
- The Qdrant Cloud API key is an infrastructure secret managed in Heroku config vars, not a provider LLM key (ADR-0006 still governs those).
