Status: ready-for-agent

## Problem Statement

A teacher's recording already contains everything that was said, but today the teacher must paste a Transcript (voice) into a textarea by hand before students can use the lesson. That is slow, error-prone, and duplicates work the machine can do. The pasted Transcript (book) has no explicit link to the part of the recording where the sheikh explained it, so a future answer cannot say "this was explained in that lesson, at that moment". Students have no Caption track to follow along while listening.

The AI promises in the original spec are still unbuilt: the Key vault, the RAG core and the Chat surface have no implementation, and the manual quality gate has never run. Exam authoring is entirely manual, so a teacher who wants a starter exam faces a blank Exam and types every Question.

Finally, the platform explicitly decided it had no background worker service. Long transcription, correction and indexing work cannot be done inside a web request: it needs retryable jobs with visible status, and the earlier "no worker" decision must be reversed rather than worked around.

## Solution

A single epic that replaces the unimplemented tickets 10–12 and adds the new capabilities:

- When the browser confirms a lesson audio upload, a worker job automatically transcribes the recording with Groq Whisper large-v3, applies a light AI correction pass, and stores both the raw output and the corrected Transcript (voice). Only the corrected version is used for the Caption track and for RAG.
- The Caption track is stored as timed segments in Postgres, editable by the teacher, and rendered as WebVTT for the audio player. Rendered WebVTT and caption reads are cached in Redis and invalidated when the teacher edits them; the media itself stays in R2 and is cached at the edge.
- The pasted Transcript (book) is split by an AI workflow into Book passages with IDs, each linked by Explanation links to one or more Caption segments in which the sheikh explained it. The teacher reviews and edits the proposed links. A passage carries its page reference so a citation can name the page.
- The Knowledge core indexes the corrected Transcript (voice) and the Book passages into one Qdrant collection per course, using embeddings from Google/Gemini through the Key vault. The manual quality gate stays before the Chat surface is enabled. Chat answers cite lesson title, page and a link to the exact timestamp.
- A teacher can generate a whole Exam from scratch over a chosen scope (one lesson, several lessons, or the whole Course), with chosen Question types, counts, scores, difficulty, example questions and language. A LangGraph workflow produces structured output validated against a strict schema; the Exam is saved as a draft for the teacher to review, edit and publish. Students see an ordinary Exam.
- Production runs a Celery worker dyno over Heroku Redis and uses Qdrant Cloud for vectors; docker-compose keeps Redis, Qdrant and a worker for local development only.

## User Stories

1. As a teacher, I want the Transcript (voice) of my recording generated automatically after I confirm the upload, so that I never retype what was said.
2. As a teacher, I want to watch the transcription job move through its statuses to ready, so that I know when the lesson is usable.
3. As a teacher, I want a failed transcription to show a short Arabic explanation on the lesson, so that I know something went wrong without reading logs.
4. As a teacher, I want to retry a failed transcription, so that a temporary provider failure does not force me to upload the recording again.
5. As a teacher, I want the raw Whisper output kept beside the corrected Transcript (voice), so that a bad correction can be audited or redone without re-transcribing.
6. As a teacher, I want an AI correction pass that fixes obvious speech-to-text errors without inventing content, so that wrong words do not reach students or RAG.
7. As a teacher, I want only the corrected Transcript (voice) indexed and displayed, so that two competing versions never appear.
8. As a teacher, I want my 100–150MB recording kept as one object in R2, so that upload, playback and storage contracts stay unchanged.
9. As a teacher, I want long audio split into temporary ~20MB chunks for transcription and deleted afterwards, so that provider file limits do not block me and no temporary copies linger.
10. As an admin, I want the chunk size configurable, so that a change in provider tier does not require a code deploy.
11. As a student, I want to read a Caption track aligned to the recording while I listen, so that I can follow the sheikh sentence by sentence.
12. As a student, I want captions that stay in sync after I seek, pause or resume, so that the text always matches the audio position.
13. As a teacher, I want to edit Caption segments after generation, so that I can fix a name or a misheard term.
14. As a teacher, I want my caption edits to appear immediately for students, so that no stale cached text is shown.
15. As a teacher, I want the Caption track exportable as WebVTT, so that a standard audio element can render it.
16. As an admin, I want rendered WebVTT and caption reads cached in Redis, so that simple reads do not hit Postgres every time.
17. As a teacher, I want approved students and only them to see captions, so that course content stays private.
18. As a teacher/admin, I want to preview captions without being enrolled, so that I can check a lesson before release.
19. As a teacher, I want to keep pasting my Transcript (book) for now, so that my existing workflow does not change more than necessary.
20. As a teacher, I want the AI workflow to split my book text into Book passages with IDs, so that each part can be referenced on its own.
21. As a teacher, I want every Book passage linked to the Caption segments where the sheikh explained it, so that an answer can point to the exact explanation.
22. As a teacher, I want one Book passage to link to several Explanation links, so that a passage revisited in a later session is still covered.
23. As a teacher, I want to review and edit proposed Explanation links, so that a bad automatic match never becomes a wrong citation.
24. As a teacher, I want a Book passage to carry its page number, so that a citation names the right page of the book.
25. As an admin, I want Book passages and Explanation links stored as queryable records rather than an opaque document, so that RAG and future sources can use them.
26. As a teacher, I want to know that future image uploads will become Book passages too, so that I will not have to paste book text forever.
27. As an admin, I want provider keys stored in the Key vault and rotated, so that free-tier rate limits do not stop transcription or chat.
28. As an admin, I want embeddings generated through the Key vault into one Qdrant collection per course, so that retrieval is cheap and courses stay isolated.
29. As an admin, I want production vectors in Qdrant Cloud and local vectors in compose, so that development and production stay consistent without a Qdrant dyno.
30. As an admin, I want workers to run as their own process type in production, so that long jobs never block a web request.
31. As an admin, I want each AI call logged with provider, model, tokens, latency and error, so that usage and rotation are visible.
32. As an admin, I want to grade 20–30 eval answers myself before the Chat surface is enabled, so that students never meet an unreviewed knowledge base.
33. As a student, I want to ask the per-course chat in Arabic and get answers only from the lesson content, so that I can trust what it tells me.
34. As a student, I want each answer to cite the lesson title, the page and a link to the exact timestamp, so that I can check the sheikh's words myself.
35. As a student, I want a clear refusal when a question is not covered in the lessons, so that I do not receive invented answers.
36. As a student, I want a graceful "AI busy" message when keys are exhausted, so that I understand the failure is temporary.
37. As a student, I want a daily query quota and cached answers, so that the service stays available for the whole circle.
38. As a teacher, I want to generate an Exam from scratch over one lesson, several lessons or the whole Course, so that I start from a ready draft instead of a blank page.
39. As a teacher, I want to choose whether the generated Exam uses MCQ, True/False, essay, or a chosen number of each, so that it matches my plan.
40. As a teacher, I want to set the score for each Question type, so that the generated grading makes sense.
41. As a teacher, I want to set difficulty and supply example questions, so that the generated Questions sound like my teaching.
42. As a teacher, I want Arabic as the default generation language with an option to change it, so that the Exam fits the circle.
43. As a teacher, I want generation to draw only on my course's Book passages, Explanation links and Transcript (voice), so that Questions stay grounded in what was taught.
44. As a teacher, I want every generated Question validated against a strict schema before it is saved, so that a malformed model answer cannot create a broken Exam.
45. As a teacher, I want the generated Exam saved as a draft, so that I can review it before any student sees it.
46. As a teacher, I want to edit, add and remove generated Questions, so that the final Exam is mine.
47. As a teacher, I want to publish the reviewed draft, so that students sit an ordinary Exam.
48. As a teacher, I want regeneration to create a new draft rather than overwrite my edits, so that my work is never lost.
49. As a student, I want an AI-generated Exam to look like any other Exam, so that I do not treat it differently.
50. As an admin, I want generation to run as a background job, so that a slow model never times out the request.

## Implementation Decisions

- **Seams.** Add exactly one new seam: **Transcription & caption generation** in the worker. All other work extends existing seams: Storage triggers the job on upload confirm; Knowledge core owns indexing, embeddings and retrieval; Assessment authoring owns generated Exams and Questions; Chat surface owns citations and quota. Reuse the highest existing seam everywhere else.
- **Worker service.** Celery over Redis; a worker process type in production and a worker service in compose. A job is enqueued on upload confirm; the lesson carries a visible status for processing and failure, and a failed job can be retried without re-uploading. Reverses the "no background worker service" clause of ADR-0001; see ADR-0016 and ADR-0017.
- **Transcription contract.** Groq Whisper large-v3 produces a raw transcript; a light AI correction pass produces the corrected Transcript (voice). Both are kept. Only the corrected text is stored for display, captions and indexing. No model fine-tuning.
- **Chunking.** Audio is chunked temporarily to fit the provider's file-size limit; the limit is configuration with a default of 20MB (Groq free tier accepts 25MB, dev tier 100MB). The original audio remains one R2 object. Temporary chunks are removed on success or failure, not by a delayed TTL.
- **Captions.** Caption segments live in Postgres as the source of truth, with timing, text and teacher edits. WebVTT is generated from them for the audio element. Rendered WebVTT and caption reads are cached in Redis with explicit invalidation on any transcript or caption edit and a short TTL as fallback; media caching remains at the R2 edge. Visibility follows the lesson's enrollment gate; teachers and admins can preview.
- **Book passages and Explanation links.** The pasted Transcript (book) is split into Book passages with IDs, page references and links to Caption segments. Stored as related records, not an opaque document, so retrieval, citations and future image-derived passages can query them. The AI workflow proposes links; the teacher reviews and edits them. A passage can have several Explanation links.
- **Knowledge core.** Indexing reads the corrected Transcript (voice) and the Book passages from Postgres, never media files. Chunks carry lesson, course, page range, passage and segment identifiers and a source type that can later include images. One Qdrant collection per course; production uses Qdrant Cloud, development uses compose. Embeddings go through the Key vault as in ADR-0003 and ADR-0006.
- **Quality gate.** The admin grades 20–30 eval answers with the eval script before the Chat surface is enabled. Chat keeps sources-only prompting, refusal, 30 queries/day/student and response caching. Citations name lesson title, page and a timestamp link into the Caption track.
- **Exam generation.** Structured output is validated against a strict schema before persistence; invalid Questions are dropped rather than failing the whole run. Generation runs in the worker as a LangGraph workflow where state, branching and the human review gate matter; the transcription pipeline stays a linear task. The Exam is created as a draft; the teacher edits and publishes it, and normal enrollment and publish rules then apply. Generation never labels the Exam as AI-made for students.
- **Errors and i18n.** Backend messages stay English; the frontend shows Arabic. New error details (transcription failure, exhausted quota, oversized chunk) need entries in the Arabic detail catalog and must never tell the user to retry when retrying cannot help. Raw provider diagnostics go to logs and are visible to admins, not to teachers or students.
- **Cross-cutting rules.** Membership gates check enrollment, never role equality; inviting a student promotes the same account. Fixed vocabularies remain Postgres native enums. Migrations stay synchronous, application code async, and the event loop is never blocked. Tests run on Postgres, never SQLite, with per-test isolation.

## Testing Decisions

A good test exercises external behavior at a seam boundary and never asserts implementation details. No R2, LLM, Groq, Gemini or Qdrant network calls in unit tests — fake at the seam. Prior art is the existing per-test Postgres fixture that drops and recreates the schema, the storage and mail fakes, the frontend unit tests with local API stubs, the Playwright specs, and the error-detail contract tests that require Arabic catalog coverage.

- **Storage seam:** after upload confirm, exactly one transcription job is enqueued and the lesson status changes; confirm still marks the lesson ready and media bytes never pass through the API.
- **Transcription seam:** with a fake provider and correction model, assert raw and corrected transcripts are both stored, only corrected text reaches captions/indexing, the chunk boundary follows configuration, temporary chunks are cleaned on success and failure, a retry re-runs the job, and each failure produces the right Arabic detail.
- **Caption surface:** with seeded caption segments, assert WebVTT generation, cache invalidation after a teacher edit, seek/resume alignment, enrolment gating and admin preview.
- **Book passage mapping:** assert proposed links between passages and segments, teacher edits, one-to-many links, page references, and that retrieval sees passage and segment identifiers.
- **Knowledge core:** with seeded Postgres text and fake embeddings/vector store, assert chunks carry the required metadata, answers cite lesson, page and timestamp, out-of-scope questions are refused, and the quality gate blocks chat until the admin passes it.
- **Assessment authoring:** with a fake structured-output model, assert schema validation, malformed Questions dropped, draft state, teacher edit/add/remove and publish gates, scope and type/count configuration, and that students see an ordinary Exam.
- **Chat surface:** with fake retrieval, assert quota, cache hit, refusal, busy message and Arabic copy.
- **Worker infrastructure:** tasks are invoked directly with fakes in unit tests; one integration test exercises the worker against compose Redis and Postgres.
- **Migration checks:** enum changes are hand-written and reversible; upgrade and downgrade are both proven on Postgres.

## Out of Scope

- OCR or image-derived Book passages: the source type stays extensible, but no upload or extraction UI now.
- Fine-tuning or training any model; the corrected transcript is only an indexing source.
- Word-level captions; start with segment-level WebVTT.
- Changing the manual paste of Transcript (book); it remains a textarea.
- Automatic publishing of generated Exams, or showing students that an Exam was AI-generated.
- A Qdrant dyno in Heroku or self-hosted Qdrant in production; Qdrant Cloud is the production target.
- Removing the manual RAG quality gate or automating its grading.
- Video, transcoding and compression; ADR-0001 still governs audio-only V1 media.
- Multi-organization, public course discovery, proctoring and native mobile apps.

## Further Notes

- This spec supersedes tickets 10 (Key vault + rotation), 11 (RAG core) and 12 (Chat UI) in the majlis-v1 tracker; those tickets should be closed or replaced when this epic is split into tickets. Ticket 13's hardening criteria are satisfied by the ship tickets and the final smoke proof, except that chat-related checks follow this epic.
- Decisions are recorded in ADR-0016 (automatic transcription and worker service) and ADR-0017 (worker and vector hosting), with ADR-0001 and ADR-0002 marked as partially superseded. The domain glossary now defines Transcript (voice), Transcript (book), Caption track, Book passage, Explanation link and Generated question set.
- The original spec pinned LangGraph 1.2.9; use it only where state, branching or human review is real, not as a wrapper around a linear pipeline.
- Production database backups and the ship proof runbook from the heroku-deploy epic are unchanged by this work.
- Sequencing hint for `/to-tickets`: Key vault → worker and transcription → captions and passage mapping → indexing and quality gate → chat → exam generation. Each ticket should declare its blocking edges, and the manual quality gate remains a human step between indexing and chat.
