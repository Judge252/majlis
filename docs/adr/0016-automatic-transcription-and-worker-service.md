# ADR-0016: Automatic transcription and a background worker service

Status: accepted

## Context

ADR-0001 removed the worker service because its only V1 job was video transcoding, and ADR-0002 kept transcription manual (local Whisper script + pasted text) with automatic transcription deferred to V2. We now promote that work into V1: the recording itself must produce the voice transcript (via Groq Whisper large-v3), a correction pass, a caption track and RAG source text, without the teacher pasting it.

## Decision

- Add a worker service (Celery over the existing Redis) to docker-compose and as a worker process type in production; it runs transcription, correction and indexing jobs.
- Transcription starts automatically when the audio upload is confirmed; the teacher sees its status and can retry a failed job.
- Keep both the raw Whisper output and the corrected version; the corrected version is what feeds captions and RAG.
- Chunk the audio temporarily to fit the provider's file-size limit (configurable, default 20 MB) and delete the chunks after the job. The original audio stays a single object in R2.

## Consequences

- Supersedes the "no background worker service" clause of ADR-0001 and the manual-paste/V2 clause of ADR-0002.
- New worker service in compose and a new process type in production; media bytes still never pass through the API.
- Provider file limits are tier-dependent (Groq: 25 MB free, 100 MB dev tier), so the chunk size is configuration, not a constant.

## Rejected alternatives

- Keeping manual paste: rejected — the recording already exists and the teacher should not retype it.
- FastAPI BackgroundTasks in the web process: rejected — long ffmpeg/API jobs must survive web restarts and stay retryable.
