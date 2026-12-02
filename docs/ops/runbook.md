# Production operator runbook

Scope: Heroku app `majlis-elsaeed-api` (eu, container stack), Heroku Postgres
`postgresql-fluffy-87504` (`DATABASE_URL`, essential-0), Heroku Key-Value Store
(`REDIS_URL`, mini), R2 bucket `majlis`, and the SPA at
`https://majlis.elsaeed.dev` (Cloudflare Pages, ADR-0013). This file covers
deploy, rollback, bootstrap, backups, restore, rotation, scaling and the ship
smoke; the architecture is in `docs/architecture.md` and the decisions in
`docs/adr/`.

Never commit secrets or database dumps. All commands below are run by an
operator with Heroku access to the app. Use `-a majlis-elsaeed-api` on every
Heroku command (shown once below, omitted later).

## 1. Access and configuration

```bash
heroku login
heroku ps -a majlis-elsaeed-api
heroku config -a majlis-elsaeed-api --json | jq -r 'keys[]'   # names only
heroku config:get ADMIN_EMAIL -a majlis-elsaeed-api            # value, deliberately
heroku logs --tail -a majlis-elsaeed-api
```

Config vars: `APP_ENV=prod`, `FRONTEND_URL`, `CORS_ORIGINS`,
`RATE_LIMIT_CLIENT_IP_SOURCE=xff_rightmost`, `DATABASE_SSL_REQUIRED=1`,
`REDIS_SSL_CERT_REQS=none`, `S3_*`, `SECRET_KEY`, `MASTER_ENCRYPTION_KEY`,
`ADMIN_EMAIL`, `ADMIN_PASSWORD` and `SMTP_*` (see §7). `DATABASE_URL` and `REDIS_URL` are
attached by Heroku. Config changes restart the web dyno; a release command
(`alembic upgrade head`) runs first, and a failing release keeps the previous
version live.

**Secret hygiene:** `heroku releases:info` prints the release's config vars,
including secret values, to the terminal. Do not paste its raw output into
tickets or chat. Use a filtered form instead:
`heroku releases:info vNN --json | jq '{version, status, description, eligible_for_rollback}'`.

## 2. Deploy

There are two independent deploy paths; one does not trigger the other.
`main` is the only environment — there are no previews (ADR-0013).

**Backend (API → Heroku).** Push the commit to the `heroku` remote. Heroku
builds `backend/Dockerfile`, creates a release, and runs `alembic upgrade head`
in a fresh one-off dyno before booting any web dyno. A non-zero release exits
and the previous release keeps serving.

```bash
git status --short
git push heroku main
heroku releases | head -5
heroku releases:info vNN --json | jq '{version, status, description, eligible_for_rollback}'
heroku releases:output vNN                  # release-phase output (migrations)
curl -s -o /dev/null -w '%{http_code}\n' https://api.majlis.elsaeed.dev/health   # 200
curl -s -o /dev/null -w '%{http_code}\n' https://majlis.elsaeed.dev/             # 200
```

**Frontend (SPA → Cloudflare Pages).** Pushing to `origin/main` starts
`.github/workflows/pages-deploy.yml`. It runs lint, tests and
`tsc -b && vite build`, checks `dist/_headers`, then Direct-Uploads `dist/`
with Wrangler 4.167.0. `VITE_API_URL` is baked in at build time. Any failed
step stops before publish, so the previous production deployment keeps
serving. The job needs only `CLOUDFLARE_API_TOKEN` (Pages: Edit) and
`CLOUDFLARE_ACCOUNT_ID` as GitHub secrets; neither touches DNS or R2.

```bash
git push origin main
gh run list --workflow=pages-deploy.yml --limit 3
gh run watch <run-id> --exit-status
curl -sI https://majlis.elsaeed.dev | grep -iE 'cache-control|content-security-policy'
```

**Order:** deploy the backend first, then the frontend, so a browser never
asks for an API field the old backend lacks. Schema changes must be
expand/contract across two deploys; put the app in maintenance mode for a
risky migration (§8). Every push to `main` publishes the SPA, including
backend-only commits — that is deliberate, because the header contract test
must run against both sources of the policy.

## 3. Rollback

Prefer a forward fix. Heroku rollback restores the old slug but does **not**
reverse database migrations, and it re-runs the release phase against the
current database.

```bash
heroku releases
heroku releases:info vNN --json | jq '{version, status, description, eligible_for_rollback}'
heroku releases:rollback vNN
heroku releases
curl -s -o /dev/null -w '%{http_code}\n' https://api.majlis.elsaeed.dev/health   # 200
```

Caveats, in order of importance:

- A rollback creates a **new** release and runs `alembic upgrade head` again.
  It does not downgrade the schema. Only roll back to a release whose Alembic
  head matches the live head; check with `heroku run alembic current`. If the
  database is ahead, the old slug may not even contain the newer revision
  file, so the release phase fails and the rollback is refused.
- For a destructive or forward-only migration, restore a backup (§6) instead
  of rolling back code, then deploy the corrected version.
- Config changes are part of a release. Rolling back v22 (which added the
  `SMTP_*` vars) to v21 would also drop the mail configuration and break
  verification/reset/invite email. Re-apply the config after such a rollback,
  or simply fix forward.

**Frontend.** Cloudflare Pages keeps every successful deployment. In the
dashboard: Workers & Pages → `majlis-elsaeed` → Deployments → choose the last
good *production* deployment → Rollback. The equivalent API call is
`POST /accounts/{account_id}/pages/projects/majlis-elsaeed/deployments/{deployment_id}/rollback`.
This changes only the SPA; it does not rebuild, and it does not touch the API
or database. To roll forward, revert the offending commit and push to
`origin/main`. Hard-refresh the site and confirm the asset hash changed.

## 4. First admin (bootstrap)

The only admin creation path is the seed in `backend/app/services/admin_seed.py`,
called from `main.py`'s lifespan on **every web dyno boot**. Public signup can
never create an admin or teacher. Setting the two config vars is the whole
bootstrap; the config change restarts the dyno and the seed runs.

```bash
# Source from the gitignored local env (or an operator's password manager).
admin_email=$(sed -n 's/^ADMIN_EMAIL=//p' backend/.env | head -1)
admin_password=$(sed -n 's/^ADMIN_PASSWORD=//p' backend/.env | head -1)
heroku config:set ADMIN_EMAIL="$admin_email" ADMIN_PASSWORD="$admin_password" -a majlis-elsaeed-api
unset admin_email admin_password
```

What the seed does: validates the email, looks up that address, and inserts one
`User` with `role=admin`, `is_verified=true`, `is_active=true` and an Argon2
hash of `ADMIN_PASSWORD` — only the hash is stored. If the row already exists
it returns it untouched. Missing or empty config is a no-op; an invalid email
fails boot loudly.

Verify (no password or token in the output):

```bash
cat <<'PY' | heroku run --no-tty -- python -
import asyncio, os
from sqlalchemy import text
from app.core.database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        print((await db.execute(
            text("select email, role::text, is_verified, md5(hashed_password) "
                 "from users where email = :email"),
            {"email": os.environ["ADMIN_EMAIL"].lower()},
        )).one())     # one row: a duplicate would raise here
asyncio.run(main())
PY

admin_email=$(heroku config:get ADMIN_EMAIL)
admin_password=$(heroku config:get ADMIN_PASSWORD)
body=$(jq -n --arg e "$admin_email" --arg p "$admin_password" '{email:$e,password:$p}')
curl -s -o /dev/null -w '%{http_code}\n' -X POST \
  https://api.majlis.elsaeed.dev/api/v1/auth/login \
  -H 'Content-Type: application/json' --data "$body"     # 200
unset admin_password body
```

`heroku restart` then re-runs the seed: the user count and the hash fingerprint
must stay the same. Changing `ADMIN_PASSWORD` in config alone does **not**
reset an existing admin's password (that is the idempotency contract). To
actually rotate it, set the new value and apply it once:

```bash
heroku config:set ADMIN_PASSWORD='<new-secret>'
cat <<'PY' | heroku run --no-tty -- python -
import asyncio, os
from sqlalchemy import select
from app.core.config import get_settings
from app.core.database import AsyncSessionLocal
from app.core.security import get_password_hash
from app.models.user import User
async def main():
    s = get_settings()
    email = s.ADMIN_EMAIL.lower()
    async with AsyncSessionLocal() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
        user.hashed_password = get_password_hash(s.ADMIN_PASSWORD)
        await db.commit()
        print("rotated:", user.email, user.role)
asyncio.run(main())
PY
```

Verify the old password now 401s and the new one 200s. A password change does
**not** revoke existing JWTs; if the credential was compromised, rotate
`SECRET_KEY` too (§7).

Caveats: if an account with `ADMIN_EMAIL` already exists (e.g. a public
sign-up), the seed no-ops and does not promote it — check its role explicitly.
Changing `ADMIN_EMAIL` later creates a **second** admin on the next boot; the
old one remains. With `web=0` no boot occurs, so no seed runs.

## 5. Backups

Daily logical backups use Heroku PGBackups (ADR-0014), scheduled against the
`DATABASE_URL` attachment. Essential-0 retains 7 daily + 1 weekly scheduled
backup and 5 manual backups; backups live with the add-on (in the US, not in
the EU region) and disappear after it is deprovisioned. PGBackups is for
databases up to ~20 GB. **Heroku does not notify on scheduled backup
failures** — check the list periodically.

```bash
heroku pg:backups:schedule DATABASE_URL --at "02:00 Africa/Cairo"
heroku pg:backups:schedules                 # DATABASE_URL: daily at 2:00 Africa/Cairo
heroku pg:backups                           # IDs, status, size
heroku pg:backups:info b001
heroku pg:backups:download b001 -o /tmp/opencode/b001.dump
```

Capture before risky migrations. To compare a restore against the source
*at capture time* (not at drill time), take the counts in the same quiet
window — maintenance mode prevents writes between the dump and the count:

```bash
count_tables() {  # $1 = config var to read instead of DATABASE_URL, or empty
  local override="$1"
  local cmd="COUNT_TARGET=${override} python -"
  cat <<'PY' | heroku run --no-tty -- sh -c "$cmd" | jq -c .
import os
target = os.environ.get("COUNT_TARGET")
if target:
    os.environ["DATABASE_URL"] = os.environ[target]
os.environ["DATABASE_SSL_REQUIRED"] = "1"
import asyncio, json
from sqlalchemy import text
from app.core.database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        tables = (await db.execute(text(
            "select schemaname, tablename from pg_tables "
            "where schemaname='public' order by tablename"
        ))).all()
        counts = {}
        for schema, table in tables:
            counts[table] = await db.scalar(text(f'select count(*) from "{schema}"."{table}"'))
        print(json.dumps(counts, sort_keys=True))
asyncio.run(main())
PY
}

heroku maintenance:on
heroku pg:backups:capture --wait-interval 5
count_tables "" > /tmp/opencode/source-counts.json
heroku maintenance:off
```

A schedule belongs to a database attachment: it is lost on a plan-tier change,
a swap, or a promote. After any of those, re-run `pg:backups:schedule` and
confirm with `pg:backups:schedules`.

## 6. Restore

### Rehearsal into a scratch database

Do not restore over the live database. Create a disposable database on the same
app, restore a backup into it, compare row counts with the source at capture
time, then delete it:

```bash
heroku addons:create heroku-postgresql:essential-0 --as RESTORE
# wait for State: available
heroku pg:backups:restore b001 RESTORE_URL --confirm majlis-elsaeed-api
```

Count every public table in the restored database with the same function and
compare it with the counts saved at capture time (§5):

```bash
count_tables RESTORE_URL > /tmp/opencode/restore-counts.json
diff <(jq -S . /tmp/opencode/source-counts.json) \
     <(jq -S . /tmp/opencode/restore-counts.json) && echo "ROW COUNTS MATCH"
```

Also check `select version_num from alembic_version` and the admin row
(`email`, `role`, `md5(hashed_password)`) against the source. The same
`count_tables` function is used for both databases; only the config var
changes.
Delete the scratch add-on afterwards and verify the daily schedule still exists:

```bash
heroku addons:destroy postgresql-<scratch-id> --confirm majlis-elsaeed-api
heroku pg:backups:schedules
```

A local Docker scratch is an equivalent drill when an extra add-on is not
wanted: `heroku pg:backups:download b001 -o /tmp/opencode/b001.dump`, then
`docker run --rm -d --name majlis-restore -e POSTGRES_PASSWORD=restore -p 127.0.0.1:55432:5432 postgres:18.6`,
`docker exec majlis-restore createdb -U postgres majlis_restore`,
`docker exec -i majlis-restore pg_restore -U postgres -d majlis_restore --no-owner --no-privileges < /tmp/opencode/b001.dump`.
Delete the dump file afterwards — it contains user data.

### Production recovery (destructive)

1. Put the app in maintenance: `heroku maintenance:on`.
2. Create a new empty Postgres: `heroku addons:create heroku-postgresql:essential-0 --as RESTORE`.
3. Restore into it: `heroku pg:backups:restore bNNN RESTORE_URL --confirm majlis-elsaeed-api`.
4. Verify counts, Alembic head and a login against the restored database.
5. Promote it: `heroku pg:promote RESTORE_URL`; wait for `/health`.
6. Re-create the backup schedule on the promoted `DATABASE_URL` (§5),
   then `heroku maintenance:off`.
7. Only after verification, destroy the old database — its backups go with it.

Restoring directly over `DATABASE_URL` is possible but destructive and drops
all client connections; prefer the add-on + promote path above.

## 7. Rotation

### `SECRET_KEY` (all signed tokens)

`SECRET_KEY` signs access (15 min), refresh (7 days), verification (24 h),
password-reset (1 h) and teacher-invite (72 h) tokens. There is no dual-key
grace period: rotation invalidates **all** of them immediately. Users are
logged out and must log in again; already-emailed verify/reset/invite links
become unusable and invites must be re-sent. Database-backed state (exam
attempts and saved draft answers, enrollment, grades) is unaffected — a
student logs back in and resumes the same attempt. Rotate at a quiet time,
ideally outside exam windows.

```bash
heroku config:set SECRET_KEY="$(openssl rand -hex 32)"
curl -s -o /dev/null -w '%{http_code}\n' https://api.majlis.elsaeed.dev/health   # 200
# The pre-rotation access token now returns 401; a fresh login returns 200.
```

### Mail credential (ticket 28)

Production mail goes through Resend's SMTP relay (ADR-0015) as
`Majlis <no-reply@majlis.elsaeed.dev>`. The sending domain
`majlis.elsaeed.dev` must stay verified in Resend: keep the DKIM TXT at
`resend._domainkey.majlis.elsaeed.dev` and the DNS-only CNAME
`send.majlis.elsaeed.dev → send.forge.rmta.net`. There is no DMARC record in
V1; adding `_dmarc.majlis.elsaeed.dev` with `v=DMARC1; p=none; adkim=r; aspf=r`
is a future hardening step, not a send prerequisite.

| Variable | Production value |
| --- | --- |
| `SMTP_HOST` | `smtp.resend.com` |
| `SMTP_PORT` | `587` |
| `SMTP_TLS` | `starttls` |
| `SMTP_USERNAME` | `resend` |
| `SMTP_PASSWORD` | sending-only Resend API key |
| `SMTP_FROM` | `Majlis <no-reply@majlis.elsaeed.dev>` |

The relay refuses credentials on a plaintext connection, and the app refuses
to offer them unless TLS is active (`465` + `SMTP_TLS=ssl` is the equivalent
implicit-TLS fallback if `587` egress is blocked). A half-set
`SMTP_USERNAME`/`SMTP_PASSWORD` pair is rejected when mail is sent.

To set or rotate the key, read it from the gitignored `backend/.env` without
printing it, update config, then verify with a real password-reset or invite
email before revoking the old credential:

```bash
smtp_password=$(sed -n 's/^SMTP_PASSWORD=//p' backend/.env | head -1)
heroku config:set SMTP_HOST=smtp.resend.com SMTP_PORT=587 SMTP_TLS=starttls \
  SMTP_USERNAME=resend SMTP_PASSWORD="$smtp_password" \
  'SMTP_FROM=Majlis <no-reply@majlis.elsaeed.dev>' -a majlis-elsaeed-api
unset smtp_password
heroku config -a majlis-elsaeed-api --json | jq -r 'keys[] | select(startswith("SMTP_"))'  # names only
```

Creating the new credential first avoids a send-failure window. Rotation has
**no effect on live sessions** — signatures use `SECRET_KEY`, not the mail
credential — and previously sent links stay valid. A provider outage returns
502 on signup/invite with nothing persisted, logs the cause server-side, and
still returns the usual vague 200 on password-reset requests.

### Admin password

See §4. Config alone does not change it; apply the one-off hash update.
It does not invalidate sessions — rotate `SECRET_KEY` as well for a compromise.

## 8. Scaling and maintenance

```bash
heroku ps:scale web=1                 # 0 stops the API (and the boot seed)
heroku ps:resize web=basic            # current production size
heroku maintenance:on / heroku maintenance:off
heroku ps -a majlis-elsaeed-api
```

Each dyno opens a pool of 4 + 2 overflow connections; essential-0 caps the
database at 20, including the release and one-off dynos. Scaling to multiple
web dynos multiplies that budget — check with `heroku pg:info` before doing
so. Migrations run once in the release phase, not in web dynos.

## 9. One-off command cheat sheet

| Task | Command |
| --- | --- |
| Deploy API | `git push heroku main` → `heroku releases` → `/health` |
| Deploy SPA | `git push origin main` → `gh run watch <id>` → hard refresh |
| Roll back API | `heroku releases:rollback vNN` (see §3 caveats) |
| Roll back SPA | Pages dashboard → Deployments → Rollback, or revert + push |
| Seed admin | `heroku config:set ADMIN_EMAIL=… ADMIN_PASSWORD=…` (restart; creates only if absent) |
| Rotate admin password | `heroku config:set ADMIN_PASSWORD=…` + the hash-update heredoc in §4 |
| Rotate session keys | `heroku config:set SECRET_KEY="$(openssl rand -hex 32)"` |
| Rotate mail key | create new Resend key, then the `heroku config:set SMTP_*` block in §7; revoke old key after a real send |
| Capture backup | `heroku pg:backups:capture` |
| Check backups | `heroku pg:backups` / `heroku pg:backups:schedules` |
| Restore drill | `heroku pg:backups:restore bNNN RESTORE_URL --confirm majlis-elsaeed-api` |
| Scale / freeze | `heroku ps:scale web=1` / `heroku maintenance:on` |
| Ship smoke | §10, then delete every probe row and R2 object |

## 10. Ship smoke (ticket 29)

Run on the live domain with real accounts. Use a throwaway email alias you can
read, and delete all probe data when you are done. Capture a baseline of table
counts and `courses/` keys in R2 first so cleanup can be proven.

```bash
date -u '+smoke start %FT%TZ' | tee -a /tmp/opencode/smoke-markers.txt
heroku logs --tail --no-color -a majlis-elsaeed-api > /tmp/opencode/smoke-heroku.log 2>&1 &
# ... run the journey ...
kill %1                       # stop the tail from the same shell that started it
date -u '+smoke end %FT%TZ' | tee -a /tmp/opencode/smoke-markers.txt
head -1 /tmp/opencode/smoke-heroku.log   # first captured line bounds the window
tail -1 /tmp/opencode/smoke-heroku.log   # last captured line bounds the window
```

Journey checklist. Auth tokens live in `localStorage` for the SPA origin, so
switch roles by logging out and back in rather than using two tabs:

- [ ] **Student alias:** sign up; open the emailed activation link from
      `Majlis <no-reply@majlis.elsaeed.dev>` and confirm the account activates;
      log in.
- [ ] **Teacher/admin account:** create a course and a lesson, then upload
      lesson audio through the browser (upload-url → presigned PUT → confirm).
      The lesson becomes ready.
- [ ] **Invite a student:** the teacher issues a join code and shares it with
      the student alias. The student joins with that code; the teacher approves
      the pending request.
- [ ] **Student alias:** play the lesson — the audio element advances past
      zero.
- [ ] **Teacher/admin account:** author an exam (MCQ + essay). **Student
      alias:** submit an attempt. **Teacher/admin account:** grade the essay
      and publish the results. **Student alias:** confirm the grade is visible.
- [ ] No `H12`, `H13`, `H15` or `H18` lines, no `status=5xx` router lines, and
      no app `ERROR`/`Traceback`/`Failed to send` lines in the captured log:

```bash
grep -E 'H12|H13|H15|H18' /tmp/opencode/smoke-heroku.log                       # empty
grep -E 'status=5[0-9][0-9]' /tmp/opencode/smoke-heroku.log                    # empty
grep -E 'app\[web\.[0-9]+\].*(ERROR|Traceback|Failed to send)' /tmp/opencode/smoke-heroku.log  # empty
```

- [ ] Uploads and playback are browser-to-R2. In the browser network capture,
      the media `PUT`/`GET` go to `*.r2.cloudflarestorage.com`, playback `GET`
      is `206` with `Content-Range`, and the only API calls are small JSON
      (`/upload-url`, `/confirm`, `/play`). Heroku router `bytes=` stays in the
      low kilobytes: no media-sized request or response reaches the dyno.
- [ ] Cleanup: delete the probe course (cascades lessons, exams, attempts,
      enrollments and codes), the probe user, and the R2 object; confirm the
      table counts and `courses/` keys match the pre-run baseline.

## 11. Drill log

_2026-11-24, ticket 27:_

- Admin seeded from the operator's gitignored `.env`: one row, role `admin`,
  verified; login → 200 and `/auth/me` → `admin`. After `heroku restart` the
  row count and the admin hash fingerprint were unchanged and login → 200.
- Schedule `DATABASE_URL: daily at 2:00 Africa/Cairo`; manual backup `b001`
  Completed (43.04 KB from an 8.68 MB database). Source counts were taken in
  the same maintenance window as the capture.
- Restore into a scratch `essential-0` add-on from `b001`: all 14 public table
  counts matched (`users=1`, `alembic_version=1`, the rest `0`), as did the
  Alembic head `b6419a8ca65a` and the admin's hash fingerprint. The scratch
  add-on was destroyed; the schedule and `b001` remained.
- `SECRET_KEY` rotated: the pre-rotation access token returned 401 with the new
  key, a fresh login returned 200, and `/health` stayed 200.
- Mail credential rotation is documented in §7; ticket 28 fixed the final
  `SMTP_*` names and wired the Resend relay (ADR-0015). Media backups remain
  out of scope (ADR-0005).

_2026-11-26, ticket 29 — ship smoke on release v22 (code `1e19831`):_

- Full journey passed on `https://majlis.elsaeed.dev`: signup with a Gmail
  alias → activation email from the verified Resend sender opened in the
  operator's inbox → login → admin created a course and lesson → a 960,931-byte
  MP3 uploaded directly to R2 (presigned PUT, HTTP 200, matching ETag) → the
  teacher issued a join code as the student invite → student joined and the
  admin approved → lesson played as an approved student (`currentTime` 3.37 s
  of 60 s) → MCQ + essay exam submitted → essay graded 3/3, results published,
  student saw **5 / 5**.
- Direct-to-R2 proof from the browser network capture: upload PUT carried
  960,931 bytes to `*.r2.cloudflarestorage.com`; playback GET returned `206`
  with `Content-Range: bytes 0-960930/960931` and the same ETag; the API's
  `upload-url` request/response were 29/609 bytes, `confirm` 116/548, and
  `play` 483. Heroku's router logged 171 requests with a maximum response of
  **1,355 bytes** — no media-sized body passed through the dyno.
- Log gate over 11:11–12:09 UTC, bounded by the first and last lines of the
  captured tail with `date -u` markers around it: zero `H12`/`H13`/`H15`/`H18`,
  zero `status=5xx`, zero app `ERROR`/`Traceback`/`Failed to send` lines.
  `/health` and the SPA stayed 200.
- Cleanup restored the exact baseline: `users=1` (seeded admin),
  `alembic_version=1`, zero in the other 13 public tables, and zero `courses/`
  keys in R2. The probe user, course and local password/audio files were
  deleted.
- `/code-review` ran on the docs diff along the Standards and Spec axes. Every
  finding was fixed or explicitly deferred with a reason in ticket 29's
  comment; see §10 for the smoke procedure this run followed.
- Deploy and rollback were **documented but not rehearsed** by decision: a v22
  rollback would revert the config-only release that added `SMTP_*`, and we do
  not rehearse downgrades in production. See §§2–3 for the commands and caveats.
