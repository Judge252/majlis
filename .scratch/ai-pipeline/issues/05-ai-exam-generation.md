# 05: AI exam generation — draft → review → publish

**What to build:** a teacher can create a whole Exam from scratch in one action instead of facing a blank authoring page. The generated Exam is grounded in the course's Book passages, Explanation links and corrected Transcript (voice), arrives as a draft for review, and becomes an ordinary Exam only when the teacher publishes it. Students never see that it was AI-generated.

**Blocked by:** 03 Knowledge base — Book passages, Explanation links, RAG + quality gate.

**Status:** ready-for-agent

- [ ] The teacher can choose the scope (one lesson, several lessons, or the whole Course), the Question types and count for each (MCQ, True/False, essay), scores, difficulty, optional example questions and language, with Arabic as the default.
- [ ] Generation draws only on that course's Book passages, Explanation links and corrected Transcript (voice); no question is sourced from outside the course content.
- [ ] A LangGraph workflow produces structured output validated against a strict schema before anything is persisted. Malformed questions are dropped rather than failing the whole run, and generation runs in the worker so a slow model never times out the request.
- [ ] The Exam is saved as a draft. The teacher can edit, add and remove questions, and publishing is an explicit action; normal enrollment and publish-setting gates then apply to students.
- [ ] Regeneration creates a new draft and never overwrites the teacher's edits.
- [ ] Students see an ordinary Exam: attempts, auto-grading, essay grading and gradebook are unchanged, and no "AI-generated" label is shown.
- [ ] Generation calls go through the vault and appear in the usage log; exhausted keys produce the Arabic busy detail.
- [ ] Tests fake the structured-output model at the Assessment authoring seam (no network): schema rejection, draft state, review/edit/publish, scope and type/count configuration, and student visibility. Postgres isolation, frontend tests and Playwright throughout. This extends the existing Assessment authoring seam; no new seam is added.

## Notes

New ticket for this epic. Uses the Generated question set glossary term. Can be worked in parallel with ticket 04 once ticket 03 is done — it does not depend on the chat surface.
