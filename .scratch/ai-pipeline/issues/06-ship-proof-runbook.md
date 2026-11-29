# 06: Ship proof and runbook for the AI pipeline

**What to build:** end-to-end proof on the live domain that a real user can go from a recording to a cited chat answer and a published generated Exam, plus the operator instructions for running the new worker and vector store. This is the verification slice, not a new feature.

**Blocked by:** 04 Chat with grounded citations, 05 AI exam generation.

**Status:** ready-for-agent

- [ ] The full journey passes on the live domain: signup → email verification → login → create a course → upload lesson audio → automatic transcript and captions → paste book text and review Explanation links → ask chat and follow a citation to its timestamp → generate a draft Exam → publish it → student sits it → teacher grades and publishes.
- [ ] Worker jobs are visible and a failed transcription can be retried from the UI on production; Qdrant Cloud is reachable from the API and worker.
- [ ] No H12, H13, H15 or H18, no 5xx, and no app errors appear in the log during the smoke run; uploads and playback still go browser-to-R2 directly.
- [ ] `/code-review` is run on the working-tree diff (Standards + Spec); findings are fixed or explicitly deferred with a reason.
- [ ] The runbook covers worker deploy and rollback, Qdrant Cloud key handling, transcription retry, the manual quality gate, and an AI-feature smoke check. Probe data is cleaned up and counts return to the pre-run baseline.
- [ ] Nothing is committed without an explicit instruction.

## Notes

Mirrors the pattern of heroku-deploy ticket 29. Depends on both AI surfaces (04 and 05) so the proof covers the whole epic; it does not close or modify the parent spec.
