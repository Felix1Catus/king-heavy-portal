# Decisions

`id | date | decision | why | approved by | replaces`

"builder" in "approved by" means the builder chose it and nobody has confirmed it yet.

| id | date | decision | why | approved by | replaces |
|---|---|---|---|---|---|
| D-001 | 2026-12-25 | A provider value other than `fake` or `live` stops the start in every environment; an empty value counts as unset. | A typo must not be read as either mode. | builder | adds to platform.md section 3 |
| D-002 | 2026-12-25 | `procrastinate.contrib.django` joined `INSTALLED_APPS` in S3, not S4. | The `clean_queue` and `run_jobs` fixtures need its tables. | builder | tasks.md row S4 |
| D-003 | 2026-12-25 | Added empty `messaging/{send,webhooks,reconcile}.py`, `messaging/providers/` and `consent/services.py`. | import-linter fails on a contract naming a module that does not exist, so without them the contracts could not be on from the start. | builder | adds to S3 |
| D-004 | 2026-12-25 | The "imports never imports `consent.services`" contract checks direct imports only. | `contacts.services.add_method` must call `consent.services` to suppress addresses (backend.md section 5), and imports call it. | builder | reads backend.md section 1 |
| D-005 | 2026-12-25 | `ops/web.Dockerfile` installs uv 0.14.0 with pip, not from `ghcr.io/astral-sh/uv`. | ghcr.io downloads are blocked for some builders; same version from PyPI. | builder | platform.md section 5 |
| D-006 | 2026-12-25 | `postgresql-client-18` comes from the PGDG apt repository, as the spec says, not copied out of the postgres image. | Copying is not clean: `pg_dump` and `psql` 18 need about ten shared libraries (libpq, GSSAPI, Kerberos, LDAP, SASL and more) that the python slim image does not have. | builder | keeps platform.md section 5 |
| D-007 | 2026-12-25 | `ops/db/Dockerfile` does not copy `restore.sh` yet. | The script is task A12's; the build would fail without it. A12 adds the line and raises the image tag. | builder | platform.md section 5 |
| D-008 | 2026-12-25 | The web image sets `DJANGO_SETTINGS_MODULE=config.settings.prod`. | `manage.py` defaults to dev settings (DEBUG on) if `app.env` lacks the variable. | builder | adds to platform.md section 5 |
| D-009 | 2026-12-25 | Added `ops/smoke.sh`, run by CI after both image builds. | One command for the S4 done-when, the same on a laptop and in CI. | builder | adds to platform.md section 10 |
| D-010 | 2026-12-25 | Admin pages (`/admin/`) get `script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; font-src 'self'`; everything else gets the strict policy of chat.md section 7. No inline scripts anywhere. | Unfold's Alpine needs `unsafe-eval` and its templates carry style blocks. platform.md says only that admin pages cannot be strict. | builder | fills in platform.md section 3 |
| D-011 | 2026-12-25 | The `textable` unit table also uses 800, 888, 900 and 416 numbers ending 555-01xx and one UK drama-range number. | A `904` number cannot show that toll-free, premium or foreign numbers are refused. All are reserved for fiction and only reach a parser. | builder | stretches the test-data rule (904 555 0100 to 0199) |
| D-012 | 2026-12-25 | Until task A8, `EMAIL_BACKEND` is Django's dummy backend: nothing is mailed, so password reset mail is dropped. | No mail may leave before the test list guards the backend. | builder | adds to backend.md section 7 |
| D-013 | 2026-12-25 | Admins do not set `is_staff`: the user screen derives it from the role (or ownership). Email verification is off (`ACCOUNT_EMAIL_VERIFICATION="none"`). | backend.md says role members are staff; an Admin types every address. | builder | fills in backend.md sections 2 and 7 |
| D-014 | 2026-12-25 | `DatabaseCache` is set in `base.py`, not only in `prod.py`. | Login limits then behave the same everywhere. Laptops need `createcachetable`. | builder | platform.md section 3 |
| D-015 | 2026-12-25 | A staff mobile number must be a textable US number and is stored normalised. No group, edited by anyone, can be given `disable_test_mode`; the owner may delete an authenticator but never sees its secret. | Addresses are stored normalised (backend.md section 2); "no group holds `disable_test_mode`". | builder | adds to backend.md section 7 |
