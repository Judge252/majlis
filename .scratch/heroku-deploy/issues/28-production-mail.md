# 28: Production mail

**What to build:** real transactional email from `Majlis <no-reply@majlis.elsaeed.dev>` through Resend's SMTP relay, replacing Mailpit in production, so verification, password-reset and teacher-invite links reach real inboxes. Moved out of ticket 13.

**Blocked by:** 26 Cloudflare Pages + GitHub Actions

**Status:** ready-for-agent

- [x] The transport negotiates STARTTLS and authenticates before sending; credentials are never sent in the clear
- [x] Production credentials come from environment configuration, while local development still defaults to Mailpit with no auth
- [x] A real signup on the live site delivers a verification email, and the link opens the site and activates the account
- [x] Password-reset and teacher-invite emails arrive from the same verified sender
- [x] Email bodies stay Arabic and subjects stay legible in RTL clients
- [x] Ticket 13 no longer carries the SMTP criterion and points here

## Comments

- **2026-11-25 — implementation (agent):** `app.core.mail.send_email` now opens
  SMTP with `starttls()` before `login()` on 587, or `SMTP_SSL` on 465, using a
  verifying `ssl` context. A credential pair with `SMTP_TLS=none` is refused
  before a socket opens; a half-set pair is rejected by
  `Settings.smtp_credentials()`. Production variables are `SMTP_HOST`,
  `SMTP_PORT`, `SMTP_TLS`, `SMTP_USERNAME`, `SMTP_PASSWORD` and `SMTP_FROM`;
  local/compose keep Mailpit with no auth. All three emails use the same
  `SMTP_FROM`, with Arabic UTF-8/base64 bodies and RFC 2047 subjects. Seven new
  transport tests plus config and reset-failure tests; ADR-0015 records the
  decision. A live `openssl s_client -starttls smtp -connect smtp.resend.com:587`
  probe negotiated TLSv1.3 with `CN=*.resend.com`, `Verification: OK`.
  Criteria 11–12 still need the operator's Resend key and a real inbox check —
  nothing is committed or deployed yet.
- **2026-11-26 — live delivery (agent + operator):** committed `1e19831` and
  pushed to Heroku; release **v21** (deploy) and **v22** (`SMTP_*` config vars)
  both succeeded, `/health` 200. Live API: signup `201` (router `service=1156ms`,
  SMTP send included), password-reset request `200`, teacher invite `201`; no
  `Failed to send …` lines and no 502/500 in `heroku logs`. The operator received
  the verification email from the verified sender and clicked its link; a
  one-off query confirmed `is_verified=true` for
  `eng.mahmoud.cse+majlis28@gmail.com`. Probe user and invite were deleted:
  `total_users=1` (only the seeded admin), `teacher_invites=0`. The operator
  then confirmed that all three messages arrived, all carried the same
  `Majlis <no-reply@majlis.elsaeed.dev>` sender, and the Arabic subjects and
  bodies render correctly in the RTL inbox.
