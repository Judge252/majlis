# 03: Knowledge base — Book passages, Explanation links, RAG + quality gate

**What to build:** the teacher pastes Transcript (book) as today, and the system turns the lesson content into a knowledge base students can later ask about. An AI workflow splits the book text into Book passages with IDs and page references and proposes Explanation links to the Caption segments where the sheikh explained them; the teacher reviews the proposals. The corrected voice transcript and the passages are then indexed into Qdrant through the vault, and an admin manually grades an eval set before chat may be enabled.

**Blocked by:** 02 Recording → Transcript (voice) + Caption track.

**Status:** ready-for-agent

- [ ] Pasted Transcript (book) stays a textarea. The workflow splits it into Book passages with IDs and page references; a passage may have several Explanation links to Caption segments, and links are stored as queryable records rather than an opaque document.
- [ ] The teacher can review, add, edit and remove proposed Explanation links before they affect retrieval; the page number appears in citation metadata.
- [ ] Indexing reads the corrected Transcript (voice) and Book passages from Postgres, never media files. Chunks carry lesson, course, page range, passage and segment identifiers plus a source type (voice|book) that can later include images.
- [ ] Chunk size and overlap are configuration (~800 tokens / ~150 overlap), not constants. One Qdrant collection per course: Qdrant Cloud in production, compose for development. Embeddings go through the vault as in ADR-0006.
- [ ] Retrieval and answer generation are callable from a CLI or an endpoint and return citations; out-of-scope questions are refused, and no raw transcript, correct_index or correct_answer leaks through the path.
- [ ] An eval script answers 20–30 realistic Arabic questions and logs each answer with its citations. The admin grades the set manually and records pass/fail; chat stays unavailable until a pass is recorded — enforced, not merely documented.
- [ ] Failing or rate-limited keys are skipped and logged via ticket 01; every AI call appears in the usage log.
- [ ] Tests use fakes at the Knowledge core seam (no LLM, embedding, Qdrant or R2 network): mapping edits, chunk metadata, no-leak, citations, refusal and gate enforcement. Postgres isolation and reversible migrations throughout; no new seam beyond the existing Knowledge core.

## Notes

Merges old tickets 04 and 05 of this epic. The quality gate is a deliberate human step inside this ticket; a following ticket cannot be picked up until the admin has graded the eval set. Glossary terms: Book passage, Explanation link, Caption track, Chunk, Quality gate.
