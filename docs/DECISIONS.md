# Decisions

`id | date | decision | why | approved by | replaces`

"builder" in "approved by" means the builder chose it and nobody has confirmed it yet.

| id | date | decision | why | approved by | replaces |
|---|---|---|---|---|---|
| D-001 | 2026-12-25 | A provider value other than `fake` or `live` stops the start in every environment; an empty value counts as unset. | A typo must not be read as either mode. | builder | adds to platform.md section 3 |
| D-002 | 2026-12-25 | `procrastinate.contrib.django` joined `INSTALLED_APPS` in S3, not S4. | The `clean_queue` and `run_jobs` fixtures need its tables. | builder | tasks.md row S4 |
| D-003 | 2026-12-25 | Added empty `messaging/{send,webhooks,reconcile}.py`, `messaging/providers/` and `consent/services.py`. | import-linter fails on a contract naming a module that does not exist, so without them the contracts could not be on from the start. | builder | adds to S3 |
| D-004 | 2026-12-25 | The "imports never imports `consent.services`" contract checks direct imports only. | `contacts.services.add_method` must call `consent.services` to suppress addresses (backend.md section 5), and imports call it. | builder | reads backend.md section 1 |
