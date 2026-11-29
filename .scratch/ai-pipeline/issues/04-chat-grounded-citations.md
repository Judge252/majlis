# 04: Chat with grounded citations

**What to build:** an approved student can ask the per-course chat in Arabic and get an answer drawn only from the lessons, with a citation that names where the sheikh said it and jumps to that moment in the recording. Questions outside the lessons get a clear refusal, and cost is bounded by a daily quota and response cache.

**Blocked by:** 03 Knowledge base — Book passages, Explanation links, RAG + quality gate.

**Status:** ready-for-agent

- [ ] Per-course chat UI is Arabic-first and RTL; only approved members can use it, and the existing writer preview path keeps its current visibility rules.
- [ ] Prompting is sources-only. When the knowledge base does not cover a question, the answer is a clear Arabic refusal with its own detail — never an invented answer.
- [ ] Every grounded answer cites lesson title, page and a link to the exact timestamp from the Caption track; following the link lands at that moment in the recording.
- [ ] A student gets 30 queries per day and repeated questions hit the response cache; when keys are exhausted the UI shows a graceful Arabic "AI busy" message.
- [ ] Chat is unavailable while the quality gate from ticket 03 has not passed.
- [ ] No correct_index, correct_answer or raw transcript text leaks through any chat response or error.
- [ ] Backend API-level tests on Postgres with fakes at the Knowledge core seam; frontend tests and Playwright at desktop and 390px; error-detail catalog coverage and the generic-fallback rule hold.

## Notes

Supersedes majlis-v1 ticket 12. Enrollment checks continue to use membership, never `role == "student"`. Caching here is for answers; caption/WebVTT caching from ticket 02 stays separate.
