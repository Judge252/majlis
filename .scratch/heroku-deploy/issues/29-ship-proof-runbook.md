# 29: Ship proof and runbook

**What to build:** end-to-end proof that a real user can complete the core journey on `https://majlis.elsaeed.dev`, plus the runbook an operator needs to deploy, roll back and recover.

**Blocked by:** 26 Cloudflare Pages + GitHub Actions, 27 Production bootstrap and backups, 28 Production mail

**Status:** ready-for-agent

- [x] The full journey passes on the live domain: signup → email verification → login → create a course → upload lesson media → play it back → invite a student → join with a code → take an exam → receive a grade
- [x] No H12, H13, H15 or H18 errors appear in the Heroku log during the smoke run
- [x] Uploads and playback go browser-to-R2 directly; no large request or response passes through the dyno
- [x] `/code-review` findings are fixed or explicitly deferred with a reason
- [x] The runbook covers deploy, rollback, backup and restore, secret rotation and scaling

## Comments

- **2026-11-26 — live ship proof (agent + operator):** the full journey passed
  on release **v22** (code `1e19831`). A Gmail alias signed up, received the
  activation email from `Majlis <no-reply@majlis.elsaeed.dev>` in the
  operator's inbox, clicked its link and logged in. The seeded admin created a
  course and lesson; a 60-second, 960,931-byte MP3 was uploaded from the
  browser through upload-url → presigned PUT → confirm, and the lesson reached
  `ready`. The teacher issued a join code as the student invite; the student
  joined and the admin approved the pending request. The student played the
  lesson (`currentTime` 3.37 s / 60 s), then submitted an MCQ + essay exam. The
  admin graded the essay 3/3, published the results, and the student saw
  **5 / 5** on `/exams/{id}/mine`.
  - **Direct-to-R2 evidence (browser network capture):** the media PUT carried
    960,931 bytes to `*.r2.cloudflarestorage.com` (HTTP 200, ETag
    `bc3d7dada7cf5456df1afac738e4ea12`); playback GET returned `206` with
    `Content-Range: bytes 0-960930/960931` and the same ETag; a follow-up range
    GET returned the remaining 829,859 bytes. The first range GET was later
    marked `net::ERR_ABORTED` by the browser after it had buffered enough audio
    — the `206` had already arrived, so this is normal media seeking, not a
    failed playback. API calls were small JSON:
    upload-url 29/609 bytes, confirm 116/548, play 483. Heroku's router logged
    171 requests during the run with a maximum response of **1,355 bytes** —
    no media-sized body passed through the dyno.
  - **Log gate:** `heroku logs --tail` captured 11:11–12:09 UTC (first/last
    lines, with `date -u` markers). Zero `H12`/`H13`/`H15`/`H18`, zero
    `status=5xx`, zero app `ERROR`/`Traceback`/`Failed to send` lines; `/health`
    and the SPA stayed 200.
  - **Cleanup:** the course delete cascaded lessons, exams, questions,
    attempts, enrollments, codes and code uses; the probe user was deleted via
    one-off SQL and the R2 object via a one-off aioboto3 script. Final counts
    matched the pre-run baseline exactly: `users=1` (seeded admin),
    `alembic_version=1`, all other 13 public tables `0`, and zero `courses/`
    keys in R2. The local probe password and audio files were shredded/removed.
    Browser tabs were closed.
  - **Runbook:** `docs/ops/runbook.md` now covers deploy (§2), rollback (§3),
    bootstrap (§4), backups (§5), restore (§6), rotation (§7), scaling (§8) and
    the ship smoke (§10), with a dated drill log (§11). Deploy and rollback were
    documented but **not rehearsed**: a v22 rollback would also revert the
    config-only release that added `SMTP_*`, and downgrades are not rehearsed
    in production. A secret-hygiene note was added after `heroku releases:info`
    was observed printing config values, including secrets, to the terminal.
  - **`/code-review`:** run on the working-tree diff against `HEAD` (ticket 28's
    docs commit; no commit was made for this ticket). **Standards:** no hard
    breaches. Three judgement calls fixed — the misleading "forward-only
    migrations" phrasing, a redundant `releases:info` pointer, and an unsafe
    `pkill -f` recipe (now `kill %1`). One deferred: repeated `jq`/health
    commands across sections, because the runbook's self-contained-section
    convention and the §9 cheat sheet deliberately repeat commands.
    **Spec:** six findings fixed — the missing code-review record, the absent
    app-error grep, the unnamed student invite, the impossible cleanup baseline
    (`alembic_version` cannot be 0), the role-confused checklist, and the
    unproven log window (now bounded by `date -u` markers and the tail's
    first/last lines). One deferred: the secret-hygiene note and deploy-order
    rationale, kept because they are operationally necessary — `releases:info`
    really did print secrets, and the backend-before-frontend order prevents a
    browser calling an API that lacks a field. No app code changed, so no test
    suite was rerun. Nothing committed.
