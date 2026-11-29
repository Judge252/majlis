# 02: Recording → Transcript (voice) + Caption track

**What to build:** when a teacher confirms a lesson audio upload, the system transcribes the recording automatically and gives the student a caption track to read while listening. The raw Whisper output and a corrected version are both kept, but only the corrected text reaches students and the knowledge base. The teacher sees job status, can edit captions and can retry a failure without re-uploading the recording.

**Blocked by:** 01 Key vault + LLM usage log.

**Status:** ready-for-agent

- [ ] Confirming an upload enqueues exactly one transcription job and the lesson shows processing/ready/failed status; repeating confirm does not duplicate jobs.
- [ ] The original recording stays a single object in R2 and playback is unchanged. Long audio is split into temporary chunks sized by configuration (default 20MB) and every chunk is deleted on success or failure; no temporary copy remains.
- [ ] Transcription uses Groq Whisper large-v3 through the vault. A light correction pass fixes obvious speech-to-text errors without inventing content; raw and corrected transcripts are both stored, and only the corrected one is used for captions and RAG.
- [ ] Caption segments (timing + text) are stored in Postgres as the source of truth and rendered as WebVTT in the audio player; they stay in sync after seek, pause and resume.
- [ ] The teacher can edit Caption segments; edits appear immediately for students because the rendered WebVTT and caption reads are invalidated in Redis (short TTL only as fallback). Media caching stays at the R2 edge.
- [ ] Approved students see captions; pending, blocked and outsider students do not. Teachers and admins can preview a lesson without enrollment.
- [ ] A failed job shows a specific Arabic detail (`transcription_failed`, `transcription_quota_exceeded`, `audio_chunk_too_large`) with entries in the Arabic detail catalog, plus a retry action. Raw provider diagnostics go only to logs and the admin view.
- [ ] Transcript text is no longer required from the client on lesson create/edit — the worker supplies the voice transcript; book text is still pasted.
- [ ] A Celery worker runs in compose and as a worker process type in production; long jobs never block a web request or the event loop.
- [ ] Tests fake the provider and correction model at the seam (no network): chunk boundary follows config, cleanup happens on both paths, retry re-runs the job, cache invalidates on edit, and gating/preview hold. Playwright checks caption sync and editing. Postgres isolation and reversible migrations throughout.

## Notes

Merges old tickets 02 and 03 of this epic. Implements ADR-0016 (automatic transcription and worker service), ADR-0017 (worker + Qdrant hosting) and partially supersedes ADR-0001/ADR-0002. Adds the epic's only new seam — Transcription & caption generation — at the worker boundary.
