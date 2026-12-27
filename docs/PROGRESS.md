# Progress

One entry per task of `tasks.md`: each "done when" line, what proves it, what was not tested.
The commit of a task is the one whose subject starts with its id.
"Local" means a build machine with PostgreSQL 18.7 in Docker. Entries below describe local runs unless they say otherwise. Nothing has run on a server.

**First CI run (2026-12-25, commit a13a9f7):** both jobs passed on GitHub: `test` (unit, database,
failure and browser tests on Chromium and WebKit, production checks, dependency audit) and `images`
(both real images built, then the compose smoke test). Lines below that say these never ran are older.

## Stage 0: repository and skeleton

### S1: uv project, pinned deps, split settings
| done when | proof | result |
|---|---|---|
| `uv sync --locked` | command | passed, local |
| `manage.py check` | command | passed, local |
| `check --deploy --fail-level WARNING` on prod settings with dummy env | `tests/unit/test_settings.py::test_prod_passes_the_deploy_checks` | passed |
| prod refuses to start without `PROVIDER_SMS` and `PROVIDER_EMAIL` | `test_prod_refuses_to_start_without_a_provider`, `test_a_provider_is_only_fake_or_live` | passed |

**Tested:** the lines above; the `NAME_FILE` helper and the `DATABASE_URL` split with a separate password.
**Since (2026-12-25):** the private repository exists and the code is in pull request 1. The first CI run
did not start (account billing). The repository was then made public and CI ran (see the top).

### S2: app skeletons and the custom User
| done when | proof | result |
|---|---|---|
| `migrate` on empty postgres:18.7 | command, and every database test run | passed, local |
| `createsuperuser` by email | `tests/db/test_accounts.py::test_createsuperuser_takes_an_email` | passed |
| `makemigrations --check --dry-run` | `test_checks_are_clean_and_no_migration_is_missing` | passed |
| `check` clean (no auth.E002) | same test | passed |

**Tested:** also email lowercasing, case-insensitive uniqueness in the database, the seven custom permissions.
**Not tested:** the groups that hold those permissions (task A4). No user screen is registered yet (task A4).

### S3: test harness and CI
| done when | proof | result |
|---|---|---|
| CI green | `.github/workflows/ci.yml` | passed on GitHub, 2026-12-25 |
| an outside socket call fails a test | `tests/unit/test_network_block.py::test_an_outside_socket_call_fails_the_test` | passed |
| `import django` in chatengine fails `lint-imports` | `tests/unit/test_import_contracts.py::test_a_forbidden_import_breaks_the_build` | passed |

**Tested:** all three import contracts (each breaks on the import it forbids); `run_jobs` runs deferred
jobs, a rolled-back defer leaves no job, periodic tasks do not run; `ruff`, `lintmigrations`,
`check --deploy`, `pip-audit` (no known vulnerabilities on 2026-12-25) run locally; the action tags
`checkout@v7`, `upload-artifact@v7` and setup-uv `v10.4.0` exist on GitHub.
**Not tested:** any workflow run on GitHub; Dependabot.
**For task A2:** when `apps/core/normalize.py` exists, add an import contract that it imports no Django
(the chatengine contract ignores that one edge, so it does not follow it).

### S4: containers and proxy
The done-when line is one script, `ops/smoke.sh`, which CI runs after building both images.

| done when (on a laptop and in CI, local `SECRETS_DIR`, no GPG key) | result on stand-in images, local |
|---|---|
| compose up, both workers stay up, `migrate`, `/healthz/web` 200 | passed |
| a file written by web is readable in worker | passed |
| `barman-cloud-wal-archive --version` runs in db | **not run** in the database image |

**The real images have never been built.** The build machine cannot reach `deb.debian.org`,
`apt.postgresql.org` or ghcr.io, so the local run used stand-ins: `ops/web.Dockerfile` without its
`apt-get` step (and with the build machine's proxy certificate), and plain `postgres:18.7-trixie` with
`ops/db/init/`. Separately, barman 3.21.0's `barman-cloud-*` commands were installed and run on a Debian
trixie Python image.

**Tested:** compose files parse (with and without `compose.prod.yaml`); `caddy validate`; `uv sync
--locked --no-dev` and `collectstatic` with prod settings in the web image; migrations through the
`portal` role made by the init script; a static file and `/healthz/web` through Caddy over HTTPS;
`/healthz/web` answers 503 `fail` without a database (`tests/db/test_health.py`).
**Not tested:** both `apt-get` steps (so `postgresql-client-18`, `gnupg` and the Barman compile); the GPG
key import with a key file; the `gcplogs` driver; anything on GitHub or a server.
**Role matrix (task A5):** `/healthz/web` needs its row (everyone).

### S5: vendored browser files with hashes
| done when | proof | result |
|---|---|---|
| CI `sha256sum -c` | `ci.yml` step "Vendored files match VENDORED.md"; `tests/unit/test_vendored.py::test_every_vendored_file_is_listed_with_its_hash` | command and test passed, local; the CI step has not run |
| no CDN URL in any template | `test_no_template_loads_from_another_host` | passed |

**Tested:** the npm tarballs matched the registry's SHA-512 integrity values; the six editor files are
byte for byte the ones the flow editor prototype used; `collectstatic` with prod settings (manifest
storage) processes them.
**Not tested:** htmx in a browser (task B with the chat). Note for that task: `htmx.min.js` contains
`eval` paths, which the chat must switch off (`allowEval: false`, chat.md section 5).

### S6: CSP middleware and the strict-CSP spike for Vue Flow
**Result: in Chromium, Vue Flow works under the strict policy with no relaxation.**

| done when | proof | result |
|---|---|---|
| Chromium draws, drags and connects with no `securitypolicyviolation` | `tests/browser/test_csp_vueflow.py::test_vue_flow_draws_drags_and_connects_under_the_strict_policy` | passed, local (Chrome for Testing 159) |
| WebKit does the same | same test with `--browser webkit` | **not run**: WebKit cannot be installed on the build machine; CI runs it |
| if blocked, smallest relaxation recorded | nothing was blocked in Chromium | nothing to record for the editor |

**Tested:** nodes and lines drawn; a box dragged and snapped to the grid; a line drawn by dragging and
by two taps; a line end moved to another box; pan, zoom, fit view; no page or console errors; a control
step proves the listener reports a violation. Admin pages: Django's admin login and index under the
admin policy (`test_admin_pages_work_under_their_policy`); once, by hand, the same pages with Unfold
switched on (login, index, group add and save, list selection, job list): no violations.
**Not tested:** WebKit, Firefox, real phones; the flow editor itself (not built yet); allauth's pages
(task A4) and the rest of Unfold (task A5) under these policies.
**For later tasks:** the chat frame and the editor's test frame set their own
`Content-Security-Policy` in the view (chat.md sections 5 and 7). Unfold's horizontal filter template has
an inline `oninput`, which the admin policy blocks. With Unfold's login page and no allauth, sign-in
lands on `/accounts/profile/` (A4 replaces that login).

## Stage a: login, settings, contacts, import

Test data only (`+1 904 555 01xx`, `@example.com`); providers stay `fake`.

### A1: core models and both safety switches
| done when | proof | result |
|---|---|---|
| looser hours or caps are refused by the database | `tests/db/test_core.py::test_the_database_refuses_looser_values` | passed |
| main number equal to a sending number is refused by the database | same test | passed |
| `test_mode` defaults on | `test_test_mode_is_on_until_someone_turns_it_off` | passed |
| `PROVIDER_SMS`, `PROVIDER_EMAIL` default `fake`; `FORCE_TEST_MODE` defaults on; `FAKE_DELIVERS` off in production | `tests/unit/test_settings.py::test_the_safety_switches_in_production` | passed |

**Tested:** also the single settings row, stricter values accepted, the test list unique per channel,
and the counter's upsert statement. `RateSlot` comes with task D6 and `Secret` with task A7.
**Not tested:** any screen for these tables (tasks A5 to A7).

### A2: phone and email normalisation
| done when | proof | result |
|---|---|---|
| `9045550112.0`, extension, several numbers in a cell, `textable`, email trimming | `tests/unit/test_normalize.py` | passed |
| no Django import | `test_it_does_not_load_django` and the import contract "core.normalize imports no Django" (`test_a_forbidden_import_breaks_the_build`) | passed |

**Tested:** also full-width digits and reserved email domains. The toll-free, premium, Canadian and UK
numbers in the `textable` table are from ranges reserved for fiction; nothing can send to them.
**Not tested:** real Towbook cells (task A21 and errand X4).

### A3: job foundation
| done when | proof | result |
|---|---|---|
| `scheduled_at` shows 60, 300, 1800, 7200 s | `tests/db/test_jobs.py::test_transient_failures_climb_the_ladder_then_stop` | passed |
| a killed worker's job reruns | `tests/failure/test_worker.py::test_a_killed_workers_job_runs_again` (SIGKILL of a real worker process) | passed |
| `/healthz` 503 when a heartbeat is over 180 s old | `test_healthz_needs_both_workers` | passed |
| periodic tasks take `timestamp` | `test_every_periodic_task_takes_a_timestamp`, `test_real_workers_write_both_heartbeats` | passed |
| a rollback inside a task run by `run_jobs` leaves no job | `test_a_rollback_inside_a_task_run_by_run_jobs_leaves_no_job` | passed |

**Tested:** the same rollback in a real worker process (`test_a_rollback_in_a_real_worker_leaves_no_job`,
which also shows that a plain `.defer()` there survives the rollback); a taken `queueing_lock` leaves the
caller's transaction usable; the heartbeat pings `HEARTBEAT_URL` and survives it being down.
**Not tested:** `ops/smoke.sh` has a new `/healthz` step that has not run (no real images can be built
here). The rescue after a real outage of more than a few seconds, and on a server.

### A4: roles, login, lockout, second code
| done when | proof | result |
|---|---|---|
| owner, Admin or Manager without TOTP reaches enrolment and finishes it, no loop, also with an unverified `EmailAddress` row | `tests/db/test_login.py::test_without_a_second_code_login_leads_to_setting_one_up`; in Chromium `tests/browser/test_sign_in.py` | passed |
| repeated bad logins lock out | `test_repeated_bad_passwords_lock_the_account_out` | passed |
| signup is closed | `test_signup_is_closed` | passed |
| an Admin posting `is_superuser`, `user_permissions` or `disable_test_mode` changes nothing | `tests/db/test_user_admin.py::test_an_admin_cannot_grant_ownership_or_a_permission`, `..._cannot_add_an_owner`, `..._cannot_change_what_a_role_may_do` | passed |
| an Admin changing the owner or the owner's password changes nothing | `test_an_admin_cannot_change_the_owner_or_their_password` | passed |

**Tested:** the groups against the role table (`tests/db/test_role_groups.py`); only the three roles are
offered; no user deletion; authenticator and email records are the owner's alone; the admin has no
password form of its own; with TOTP set up, the password alone does not sign in; sign-in, enrolment and
adding a user in Chromium under both CSP policies with no violation.
**Not tested:** WebKit and real phones; a real authenticator app (codes are computed in the test); the
per-IP login limit behind Caddy; password reset (no mail until A8).
Chromium logs that Django's admin script uses the refused `unload` event; the test ignores that message.
**Since (2026-12-25):** allauth's pages have one stylesheet in the admin theme's colours
(`apps/accounts/static/accounts/auth.css`), still under the strict policy;
`tests/browser/test_auth_pages.py` walks them in Chromium at desk and phone width.

### A5: staff shell, activity log, failed jobs, role matrix
| done when | proof | result |
|---|---|---|
| the harness fails on any URL with no declared row | `tests/db/test_roles.py::test_every_url_has_a_row_and_every_row_a_url`, `test_an_undeclared_url_is_noticed` (adds a page and sees it reported) | passed |
| logins are logged | `tests/db/test_shell.py::test_a_login_is_recorded_once_the_second_code_is_accepted` | passed |
| settings changes are logged | `test_a_settings_change_is_in_the_audit_log`; people: `test_changes_to_people_name_who_made_them_and_carry_no_password` | passed |

**Tested:** every URL as a visitor, Staff, Manager, Admin and the owner; the header badge (test mode,
pause, fake providers); retrying a job that a worker failed, then running it; the log, audit and job
pages and the retry button in Chromium under the admin policy. Found by the matrix and closed: any
signed-in person could change their own sign-in address (D-016).
**Not tested:** the matrix sends GETs only, so each screen's own tests cover what may be posted; static
files are not URLs and are not in it; WebKit. A settings change made on a screen gets its test with the
screen (A6).

### A6: settings screens and test-list guard
| done when | proof | result |
|---|---|---|
| an Admin cannot add a `TestAddress` or turn test mode off | `tests/db/test_settings_screens.py::test_only_the_owner_adds_or_changes_the_test_list` (also Manager, Staff), `test_an_admin_cannot_turn_test_mode_off` | passed |
| the main number must be textable and differ from the senders | `test_the_main_number_must_be_able_to_get_texts`, `test_the_main_number_cannot_be_a_sending_number` | passed |

**Tested:** numbers and emails stored normalised; the test-list rule for the main number, with the
database switch or `FORCE_TEST_MODE`; a new main number clears "tested at"; looser marketing limits
show as errors; settings changes are logged with who made them; password and code are asked for the
switch and the test list, wrong ones change nothing, tries are limited; removals are logged; an error
report from a failing form shows no posted value; the three pages in Chromium with no CSP violation.
**Not tested:** the mail to the owner is only seen in the tests' memory outbox: **nothing is delivered
until A8** adds a mail backend. WebKit. `frame_ancestors` and the reply domain are stored as typed (the
chat and mail tasks check them when they use them). A settings page left open writes back what it
showed: if a later task pauses sending by itself, saving an old page could unpause it.

### A7: encrypted keys and provider connections
| done when | proof | result |
|---|---|---|
| the value is never rendered or in auditlog | `tests/db/test_secrets.py::test_the_key_is_in_no_page_record_or_log` (every key page, the activity and audit logs, the logs with SQL on) | passed |
| rotation with two keys works | `test_rotating_with_two_keys` (runs `manage.py rotate_secrets`) | passed |
| a wrong key raises | `test_a_wrong_key_raises_and_changes_nothing` | passed |

**Tested:** stored encrypted; saving and removing are logged by name only; only Admins and the owner;
an error report from a failing key form shows no value; the pages in Chromium under the admin policy.
**Not tested:** real provider keys (none exist here) and whether a saved key works with its provider
(tasks X2, B14); rotation on a server; WebKit.

### A8: Django mail behind the test list
| done when | proof | result |
|---|---|---|
| test mode drops reset mail to an unlisted address | `tests/db/test_mail.py::test_test_mode_drops_reset_mail_to_an_unlisted_address` (the switch and `FORCE_TEST_MODE`) | passed |
| fake mode never opens a socket | `test_the_fake_provider_never_opens_a_socket` (every Python socket blocked, with a live-provider control) | passed |
| a forced 500 on a key form mails no POST value | `test_a_forced_500_on_a_key_form_mails_no_posted_value` (the request anymail would post to Postmark) | passed |
| SPF and DKIM pass on one live mail | none | **open**: needs the Postmark account (X2) and DNS (X3); steps in the RUNBOOK |

**Tested:** only listed recipients are kept, also with a listed address as the display name, two
addresses in one string and anymail's `esp_extra`; with test mode off the sender from Settings; no
token and a Postmark error raise without an address or key; a job failed in an in-process worker
mails the admins; an unknown address gets no reset mail.
**Not tested:** any call to Postmark (the HTTP request is replaced in every test); delivery, SPF,
DKIM; error mail from a worker in its own container.

### A9: Google Cloud VM and keys
`ops/gcp.md` (the set-up, step by step) and `ops/fetch-secrets.sh`. **Nothing was run against Google
Cloud: there is no account yet (errands X2, X3), so the task stays open.**

| done when | proof | result |
|---|---|---|
| SSH only through IAP | the firewall commands in `ops/gcp.md` sections 3 and 5 | **open**: no machine |
| secret files have the listed owners and modes | `tests/unit/test_ops_scripts.py::test_the_secret_files_get_their_values_owners_and_modes`, `test_as_root_the_owners_really_change` (stand-in `gcloud`) | passed locally; **open** on the VM |
| upgrades timer active | `ops/gcp.md` sections 4 and 5 | **open**: no machine |

**Tested:** the script against a stand-in `gcloud` (values, owners, modes, a secret that fails or is
empty changes nothing, a second run); `bash -n` and shellcheck 0.12.0 on every script; the shell
blocks of the guide parse.
**Not tested:** every `gcloud` command in the guide (none was run, flags are as the spec and Google's
documentation give them); Docker's install steps on Debian 13; the DNS record.

### A10: keyless deploy and rollback
`ops/deploy.sh`, `ops/install.sh`, `.github/workflows/deploy.yml`. **No release has run on Google
Cloud or GitHub, so the task stays open.** "Trial stack" below: `install.sh` run on the build machine
against the real `compose.yaml` with stand-in images (no apt packages) from a local registry, other
ports instead of 80 and 443, `gcplogs` and image pruning left out.

| done when | proof | result |
|---|---|---|
| green sha gives HTTPS `/healthz` 200 | trial stack: first release, `/healthz` ok through Caddy | passed on the trial stack; **open** on the server |
| red sha refused | `tests/unit/test_deploy.py::test_only_a_commit_that_passed_ci_is_released` (stand-in `gh`) | passed; **open** on GitHub |
| previous sha rolls back | trial stack: v2, then v1 again | passed on the trial stack; **open** on the server |
| failed healthcheck restores the old TAG | `test_a_release_that_does_not_come_up_puts_the_old_tag_back`; trial stack: a web image that cannot start, one that is unhealthy, a worker that exits | passed |
| memory use recorded | `memory.log` on the trial stack | recorded there (16 GB machine); **open** on the e2-small |
| a second deploy passes while `backup.sh` does not exist, and a changed ops file is then in `/opt/portal` | trial stack; `test_install_copies_the_release_and_keeps_the_servers_own_files` (the test for a missing `backup.sh` was replaced by A11's opposite one) | passed (task A11 then removes the first half, as planned) |

**Tested:** also a failed first release, a rollback that fails too, the server's `.env` and `app.env`
kept, the Caddyfile updated in place; the workflow's shell steps with stand-ins (stops when variables
are missing, builds only missing images, empties `/tmp/ops` first); actionlint 1.7.12 on both workflows.
**Not tested:** the workflow on GitHub; Google's sign-in, `gcloud compute ssh`/`scp` through IAP and
their flags; building the real images; an e2-small.

### A11: continuous backup and monitoring
`ops/backup.sh`, `ops/systemd/portal-backup.{service,timer}`, the `core.backup` task, `/healthz/backup`,
`manage.py heartbeat`, `ops/gcp.md` sections 7 and 9. **Nothing was run against Google Cloud, so the
task stays open.** "Rehearsal" below: the real `compose.yaml` and scripts with stand-in images and a
local storage emulator (fake-gcs-server, plus a small shim for the XML multipart upload that Barman
uses and the emulator lacks).

| done when | proof | result |
|---|---|---|
| `barman-cloud-check-wal-archive` first | rehearsal, as written in `ops/gcp.md` section 9 | passed on the emulator; **open** on Cloud Storage |
| WAL within 5 min | rehearsal: in the bucket 295 s after a write, no manual switch | passed on the emulator; **open** |
| base backup listed | rehearsal: one from `backup.sh`, one from the next release | passed on the emulator; **open** |
| forced archive failure gives 503 and an alert email | `tests/db/test_backup.py`; rehearsal: bucket stopped, 503 after about 2 min with the reason logged, 200 about 10 s after it returned | 503 passed; **the alert email is open** (Google uptime check) |
| one dump decrypts with the offline private key | `test_the_dump_is_encrypted_to_the_owners_key`; rehearsal: the worker's dump, unreadable for the server, `PGDMP` with a throwaway private key | passed with a test key; **open** with the owner's (errand X10) |
| a deploy without an executable `backup.sh` fails | `test_without_a_backup_nothing_is_released` | passed |

**Tested:** also every reason `/healthz/backup` can fail; no database; `backup.sh`'s order, a failed
step leaving no heartbeat, a missing bucket; `install.sh` installing the timer (stand-in `systemctl`);
`systemd-analyze verify` on the units and the timer's calendar line.
**Not tested:** Cloud Storage and its permissions; the real images (the stand-ins have no apt packages);
the timer firing under systemd; `barman-cloud-backup-delete` removing anything (no backup is 30 days
old); the 90-day lifecycle rule; uptime checks and alert policies; CI's new client-tools step.

### A12: rebuild on a fresh server
`ops/db/restore.sh` (database image tag now `18.7-2`), `manage.py restore_check`, and in
`docs/RUNBOOK.md` the monthly drill, the quarterly check of a nightly dump and the replacement of a
lost server. **No drill has run on Google Cloud, so the task stays open.** "Rehearsal" is as under A11:
stand-in images and a storage emulator, on the build machine.

| done when | proof | result |
|---|---|---|
| new drill VM: image, database and keys rebuilt | rehearsal: a second compose project with an empty volume, from the bucket | passed on stand-ins; **open** on a VM |
| `restore_check` passes | `tests/db/test_restore_check.py`; rehearsal | passed; **open** |
| a secret decrypts with Secret Manager keys and with the offline copy | rehearsal: with the server's key file and with a copy; a wrong copy refused | passed with test keys; **open** |
| time and data age recorded | the drill log table in the RUNBOOK | **open**: the rehearsal's database is tiny, so its time says nothing about the real one |
| the newest dump restores by the laptop steps, written in RUNBOOK | rehearsal: the steps as written, a key with a passphrase | passed with a test key; **open** with the owner's |

**Tested:** `restore.sh` with a stand-in Barman (latest and point in time, a failed restore, no server
name); rehearsal also of a restore to a chosen time (the row written after it is absent), of replacing
a lost server (restore from `portal`, archive and base backup under `portal2`), of signing in on the
restored copy, and of `restore.sh` refusing a data directory in use.
**Not tested:** Cloud Storage, a VM, IAP, every `gcloud` command in the drill; the real images; a
database of real size; `manage.py after_restore`, which is task B17 and does not exist yet.

### A13: catalog and ZIP list
| done when | proof | result |
|---|---|---|
| seed: 317G and 325G take four, 35P hammer and bucket | `tests/db/test_catalog.py::test_the_seed_says_what_each_machine_takes` | passed |
| no price is shown by default | `test_no_price_is_shown_by_default`, `test_the_add_forms_start_unticked` | passed |

**Tested:** a price is for exactly one thing and one period; `load_zips` keeps Florida and Georgia,
updates names on a second load, keeps delivery zones and changes nothing on a wrong file (with a small
made-up file); the GeoNames credit is on the ZIP codes screen; only Admins and the owner reach the
screens; a change to what a machine takes is in the audit log; the screens in Chromium under the admin
policy.
**Not tested:** the real GeoNames file (geonames.org is blocked on the build machine), so its column
layout is from its documentation; WebKit. The seeded unit counts and kinds are for the owner to check
(task E4).

### A14: message templates, merge renderer, segment counter
| done when | proof | result |
|---|---|---|
| unknown field rejected | `tests/unit/test_merge_and_segments.py::test_an_unknown_field_or_stray_bracket_is_rejected`, `tests/db/test_templates.py::test_an_unknown_field_is_rejected_on_the_screen` | passed |
| 160/153 and 70/67 boundaries | `test_gsm7_segments`, `test_ucs2_segments` | passed |
| only Admin edits system and visitor templates | `test_a_manager_cannot_change_a_system_template` (all seven), `test_a_manager_cannot_touch_or_make_a_visitor_template`, `test_an_admin_changes_system_and_visitor_templates` | passed |

**Tested:** typed-in values are not read as fields again; a subject stays on one line; no bulk delete;
a system template cannot be deleted on screen or moved to another channel or category; the screens in
Chromium under the admin policy.
**Not tested:** nothing is sent yet (tasks A8, B11), so no seeded text has been through a phone or a
mail program. The segment count does not allow for Twilio's smart encoding, which turns curly quotes
into plain ones, so it can only count high. `email_confirm` has no confirmation link yet (task D1).
All seeded wording is a draft until the lawyer approves it (X5). WebKit.

### A15: contacts, groups, tags, filters, export
| done when | proof | result |
|---|---|---|
| (kind, value) unique | `tests/db/test_contacts.py::test_a_number_or_address_belongs_to_one_contact_once`, `test_the_screen_refuses_a_number_twice` | passed |
| a cell starting `=` is prefixed on export | `test_the_export_prefixes_formulas`, `test_a_cell_a_spreadsheet_would_run_is_prefixed` (also `+ - @`, tab, CR; a plain number is left alone) | passed |
| Staff view but cannot import | `test_staff_view_contacts_and_cannot_import_change_or_export` | passed |

**Tested:** numbers and emails stored normalised with what was typed kept; one primary per kind; search
by formatted or partial number, email, name, company and a misspelt name; a group's members plus its
saved filter; a filter with an unknown name or unreadable value raises instead of matching everyone,
and no filter adds nobody; tag and group actions; export of the selected; only Admins delete; the
contact, group, export and member-picker screens in Chromium under the admin policy.
**Not tested:** "cannot import" is the missing permission: the import screens come with tasks A18 to
A21. Search speed with a large list (the trigram index serves the fuzzy match only). Opening the CSV in
Excel. WebKit and phones.

### A16: consent and opt-out core
| done when | proof | result |
|---|---|---|
| UPDATE and DELETE raise | `tests/db/test_consent.py::test_consent_history_cannot_be_updated_or_deleted` (model, queryset and raw SQL), `test_published_wording_never_changes`, `test_an_opt_out_is_never_deleted` | passed |
| suppression survives contact delete and re-add | `test_an_opt_out_survives_deleting_and_adding_the_contact_again`, `tests/db/test_consent_screens.py::test_deleting_a_contact_in_the_admin_keeps_history_and_opt_outs` | passed |
| a lift never restores consent | `test_a_lift_never_gives_consent_back` (every reason that can be lifted) | passed |
| an address added to a do-not-contact contact is suppressed | `test_an_address_added_to_such_a_contact_is_opted_out`, `test_a_number_typed_on_a_do_not_contact_contact_is_opted_out` (contact page) | passed |

**Tested:** every rule of backend.md section 5 that needs only these tables: unticked box, quote tick,
the four cases of an offers tick, a standing STOP, unknown or draft wording, offers by text before
their registration, one deferred confirmation job and none after a rollback; opt-outs, their scope and
normalisation; which way lifts which opt-out, and that only an Admin with a reason lifts by hand; the
address lock (the two tests fail when the lock is removed); the screens for wording, history, opt-outs
and Do not contact, also in Chromium under the admin policy.
**Not tested, because it is not built yet:** sending the confirmation and `confirm()` (D1: the job now
only ends the wait); blocking queued messages on an opt-out and reading the lock in the send gate (B11);
campaign recipients (D6); STOP words and error 21610 (B16); Postmark suppression delete on a lift (B15,
D7). **Also not tested:** WebKit and phones. The database triggers do not stop `TRUNCATE` or a
person with owner rights on the database.

### A17: merge duplicate contacts
| done when | proof | result |
|---|---|---|
| methods and tags move | `tests/db/test_merge.py::test_phones_emails_tags_and_groups_move_and_nothing_is_deleted` | passed |
| no ConsentEvent is updated, history follows `merged_into` | `test_consent_history_is_not_updated_and_follows_the_merge` (every consent row compared before and after) | passed |
| the earliest `do_not_contact_at` and `_by` are kept, new addresses suppressed | `test_the_earlier_do_not_contact_wins_and_covers_every_address` (marked winner, loser and both), `test_an_older_mark_on_the_loser_replaces_a_newer_one` | passed |
| loser hidden, nothing deleted | `test_a_merged_contact_is_hidden_and_its_page_leads_to_the_keeper` (list, search, group, member picker) | passed |

**Tested:** a later write to a merged contact lands on the one kept; merged twice stays one step from
the keeper; no self-merge or second merge; Managers and Admins merge two chosen from the list, Staff
cannot; a contact that others were merged into cannot be deleted; the merge page in Chromium under the
admin policy.
**Not tested:** two people merging the same pair at the same moment (the rows are locked in one order);
a large number of methods. Leads, messages and campaign recipients do not exist yet: their tasks must
move them in `contacts/services.merge`. WebKit and phones.

### A18: import, upload and read
| done when | proof | result |
|---|---|---|
| xlsx, xls and cp1252 csv fixtures | `tests/db/test_import.py::test_each_format_is_uploaded_and_read` (three files, `tests/db/fixtures/imports/`) | passed |
| size and row limits enforced | `test_a_file_over_10_mb_is_refused`, `test_an_xlsx_that_unpacks_past_100_mb_is_refused` (also with a false declared size), `test_more_than_50000_rows_are_refused_by_the_worker`, `test_50000_rows_below_the_headings_are_taken`; see also Review fixes below | passed |
| worker reads the file web saved | `tests/failure/test_worker.py::test_a_real_worker_reads_the_file_the_web_saved` (a real worker process) | passed |

**Tested:** UTF-8 (with a byte order mark) and Windows-1252; comma, semicolon, tab and bar files; a
phone typed into Excel as a number and a date come out as text; the header row is guessed below title
rows; blank and repeated headings get names; unreadable, empty and UTF-16 files say why; a repeated
file is warned about; Staff are refused; a file that keeps stopping the worker is given up. A workbook that declares a
stray cell far below its data is refused before it is parsed (D-080); one that does not say so is stopped
by the reader's memory limit (D-087); the separator of a CSV file is found
also when titles and names hold commas (D-049).
**Not tested:** a real Towbook export (errand X4): the fixtures are made up by
`make_fixtures.py`. An `.xls` or `.xlsx` saved by Excel itself (they are written by xlwt and openpyxl).
The shared upload folder between containers (the compose smoke test covers it, and images do not build
here).

### A19: import, column mapping and rentals-only rule
| done when | proof | result |
|---|---|---|
| reordered headers reuse the mapping | `tests/db/test_import.py::test_reordered_headings_reuse_the_mapping` (`calls_newer.csv`) | passed |
| licence, VIN, DOB columns cannot be mapped | `test_private_headings_are_locked`, `test_private_columns_cannot_be_mapped_or_used_as_the_rule` (also posted by hand), `test_a_wordy_title_line_does_not_unlock_the_private_columns` | passed |
| excluded rows store empty raw | `test_excluded_rows_store_nothing_and_others_only_mapped_columns` | passed |

**Tested:** targets suggested from headings and cells; other headings pre-filled from matching names;
private cells never in the mapping page; the rule is mandatory and its values are listed with counts;
a heading row other than the guess is remembered; another sheet of a workbook can be read; a stale or
finished import is refused; upload, mapping and preview button in Chromium under the admin policy
(`tests/browser/test_import_screens.py`).
**Not tested:** real Towbook headings (X4), so the suggestions and the locked words are untried on them.
WebKit and phones.

### A20: import preview
| done when | proof | result |
|---|---|---|
| one fixture yields every outcome and flag, `opted_out` included | `tests/db/test_import.py::test_one_fixture_yields_every_outcome_and_flag` (`calls.xlsx` against made-up contacts and one opt-out) | passed |

**Tested:** parsing of names, numbers, extensions, emails, free text, tags and notes; rows that lean on
each other; two people behind one row; offers-only opt-outs, Do not contact and merged contacts; the
preview writes no contact and no consent row; a changed mapping replaces the rows; counts and filters
on the page; the preview in Chromium under the admin policy.
**Not tested:** free text and full names as a real export writes them (X4). A preview of 50,000 rows for
speed. WebKit and phones.

### A21: import commit, conflicts screen and 30-day purge
| done when | proof | result |
|---|---|---|
| the same file twice adds nothing | `tests/db/test_import.py::test_the_same_file_twice_adds_nothing` | passed |
| a newer reordered export adds only new people | `test_a_newer_reordered_export_adds_only_new_people` | passed |
| opted-out stays out | `test_an_opted_out_person_stays_opted_out_after_a_reimport`, `test_an_address_added_to_a_do_not_contact_person_is_opted_out` | passed |
| bad values flagged, rows with neither held | `test_bad_values_are_flagged_and_rows_with_neither_held` | passed |
| a committed import is in the activity log | `test_an_import_writes_contacts_and_no_consent` | passed |
| the X4 sample | none: the real Towbook export does not exist yet | **not done** |

**Tested:** no consent grant from a file; matching again at write time; a run stopped part way and
finished; Import pressed twice; import jobs share one lock; the conflicts screen (use, keep, dismiss,
Staff refused); a merge moves the rows; the purge; upload to conflicts screen in Chromium under the
admin policy (`tests/browser/test_import_screens.py`).

**Run by hand (2026-12-25, dev settings, a real web server and a real worker, made-up data):** signed in
with password and authenticator code; `calls.xlsx` gave 6 new and 2 updated; one name conflict settled;
`calls_newer.csv` added only its 2 new people; `calls.xlsx` again, `calls.xls` and `calls_cp1252.csv`
added nobody; no browser or policy errors.

**Speed, 50,000 made-up rows (all new, email only) on this build machine:** read 1 to 2 s, preview 11 to
12 s, commit 15 minutes (CSV; about 55 rows a second, 19 queries a row), worker memory about 220 MB.
The XLSX run was stopped before its commit.

**Not tested:** a real Towbook export (X4). A commit of 50,000 rows that updates contacts, or that runs
while the worker is redeployed. The purge started by its schedule (the job was deferred by the test).
Images, the shared upload folder between containers, WebKit and phones.

### A22: stage a gate
| done when | proof | result |
|---|---|---|
| matrix green for Admin, Manager, Staff, anonymous | `tests/db/test_roles.py`: every URL has a row (`test_every_url_has_a_row_and_every_row_a_url`), each asked as the four and the owner; a POST is refused wherever a GET is (`test_a_post_is_refused_wherever_a_get_is`) | passed, local |
| on CI | `.github/workflows/ci.yml` | **open**: no GitHub repository yet |
| on the server | none | **open**: no server yet (X2, X3); the real names and addresses are errand X8 |

**Full run from an empty database (2026-12-25, local, `stage-a` with the server work merged in):**
`migrate` (seeds included), `createcachetable`, `load_zips` with the sample file; `pytest -m "not
browser"` 631 passed, none skipped; browser tests 9 passed on Chromium; `ruff`, `lint-imports` (4
kept), `makemigrations --check`, `check`, `check --deploy` on prod settings, `shellcheck`,
`actionlint`, the vendored hashes, `pip-audit` and `docker compose config` clean; `lintmigrations` no
errors and 3 warnings (indexes built while `contacts` is locked, harmless while it is empty). The
nightly dump test used the database container's `pg_dump` 18, as this machine has only 16.

**Also run by hand:**
- The app as `runserver` plus both workers, clicked through with Playwright on Chromium: the owner,
  an Admin and a Manager enrolling an authenticator, a second sign-in with a code, adding people,
  the test list, settings, a provider key, consent wording, an opt-out and its lift, contacts (tags,
  group, search, filter, export, merge, Do not contact), two imports with a conflict, the activity
  log. No page errors and no policy violations.
- A database set up by `ops/db/init/10-app.sh` in plain `postgres:18.7-trixie` (the app's role is not
  a superuser): all migrations ran as that role, and a `dbbackup` dump of the click-through data
  restored into an empty database with `dbrestore` (unencrypted), with the same row counts, the
  consent triggers and `pg_trgm`.

**Found and fixed:** a health check answering "fail" would have mailed the admins on every probe
(D-085); the sign-in pages offered "Sign Up" (closed) and "Change Email" (a 404).

**Seen and left as it is:** the sign-in and password pages are allauth's, with no styling; the import
preview names a differing field as `first_name`.

**Not tested:** WebKit (CI runs it); Firefox and real phones (one phone-size look only); the container
images (they cannot be built here); gunicorn and Caddy in front of the merged app; anything on GitHub,
Google Cloud or with a provider; a real Towbook export (X4).

## Review fixes (two reviews of stage a, after A22)
Commits whose subjects start "Review:". All eight findings held and were fixed; each has a test that
failed before its fix.

| finding | proof |
|---|---|
| CI's second browser would fail on a job left queued by the first | the browser run with `--browser chromium` twice: 1 failed before, 18 passed after |
| a wordy title line was taken for the heading row, leaving licence and DOB columns open (D-086) | `test_the_header_row_guess`, `test_a_wordy_title_line_does_not_unlock_the_private_columns` |
| the upload limits could be passed: bytes after a zip, OpenDocument named `.xlsx`, a sheet with no or a single-quoted dimension (D-087) | `test_bytes_after_a_zip_do_not_get_it_past_the_checks`, `test_a_file_that_is_not_what_its_name_says_is_refused`, `test_a_sheet_that_stretches_far_past_its_data_is_refused`, `test_a_sheet_that_needs_too_much_memory_stops_only_its_reader`, `test_blank_lines_of_a_csv_are_not_built_into_rows` |
| "Read again" parsed an unread sheet inside the web process | `test_another_sheet_of_a_workbook_is_read_by_a_worker`, `test_a_choice_the_worker_cannot_read_keeps_what_was_read_before` |
| saving a contact's page undid a Do not contact or a merge made meanwhile | `test_saving_the_page_keeps_a_do_not_contact_made_meanwhile`, `test_saving_the_page_keeps_a_merge_made_meanwhile` |
| numbers and addresses reached the log, error mail and the database server's log (D-088) | `test_what_postgresql_quotes_from_a_row_is_neither_logged_nor_mailed`, the two forced-500 tests of `tests/db/test_mail.py`, `test_the_database_server_logs_no_row_values` |
| the guide put the private dump key and an opened dump into the checkout | `test_keys_and_dumps_left_in_the_checkout_are_ignored`, `test_the_guide_writes_no_key_or_dump_into_the_checkout` |
| "Do not contact" for a few hundred contacts answered 414 | `test_do_not_contact_for_every_contact_on_a_long_list` (1,101 contacts) |

**Full run after the fixes (2026-12-25, local):** unit 165 passed, database 481 passed, failure 4
passed, none skipped; browser 9 passed on Chromium, and 18 passed with `--browser chromium` given
twice. There are no provider tests yet: the providers come with later tasks. `ruff`, `lint-imports` (4
kept), `makemigrations --check`, `check`, `check --deploy` on prod settings, the vendored hashes,
`actionlint` and `docker compose config` clean; `lintmigrations` no errors, the same 3 warnings.

**Also run by hand:** gunicorn and one real worker on a fresh database, driven with Chromium: a titled
CSV, `calls.xlsx`, "Read again" with another row, a padded `.xlsx`, and Do not contact for 700 contacts
chosen with "Select all". The database log settings were tried on a throwaway PostgreSQL 18.7
container. The image build context was listed with the new `.dockerignore`.

**Speed and memory of the reader:** 50,001 rows of 14 columns 1.5 s, of 30 columns 3 s, of 200 mostly
empty columns 5 s and about 430 MB; its limit is 768 MiB.

**Not tested:** WebKit (CI runs it); the images, and so the reading process inside a container; the
reader's limit on the e2-small itself; `pip-audit` was not run again (no dependency changed).

## Review fixes, second round (a review of the fixes above)
All eight findings held, each reproduced or read in the code before anything was changed, and were
fixed. Of 29 new tests, 27 fail without their fix (the row lock's checked by taking the lock out);
the other two guard against a fix reaching too far.

| finding | what it did before | proof |
|---|---|---|
| a group line, or a title with "vin", "card" or "plate" in a word, was taken for the headings (D-089) | licence and birth date columns open, shown and imported | `test_a_line_above_the_headings_is_not_taken_for_them`, `test_a_heading_written_over_two_lines_locks_its_columns`, `test_choosing_the_wrong_heading_row_does_not_unlock_the_columns`, `test_a_word_such_as_card_in_the_data_locks_nothing` |
| nothing limited how many reading processes ran (D-090) | 8 mapping pages at once: 8 readers, 1.9 GB; now 1 reader, 0.4 to 0.65 GB | `test_only_one_reading_process_runs_at_a_time`, `test_the_web_says_busy_while_another_file_is_read`, `test_the_worker_waits_for_its_turn` |
| the reader's answer had no limit (D-090) | a 455 KB file: caller 22 to 669 MB; now refused | `test_a_file_that_holds_too_much_text_is_refused`, `test_a_long_cell_is_cut_short`, `test_the_web_pages_are_given_a_summary_and_not_the_rows` |
| one long cell made the address patterns quadratic | that upload's page was killed by gunicorn after 31 s; now 0.2 s | `test_a_long_cell_without_spaces_costs_next_to_nothing`, `test_addresses_are_still_found_in_a_long_list_without_spaces` |
| an endless cell name in a sheet's dimension | minutes of CPU in the web process, before the reader | `test_a_dimension_with_endless_letters_is_refused_at_once` |
| one reading process for every empty sheet (D-090) | 4 KB of 300 sheets: 44 s; 100,000 sheets: hours | `test_a_workbook_of_more_than_50_sheets_is_refused`, `test_one_reading_process_finds_the_first_filled_sheet` |
| Caddy logged the query and Referer of every 502 (D-092) | searched numbers in gcplogs | `test_caddy_logs_no_query_no_referrer_and_no_link_token` |
| saving a contact's page wrote over later changes (D-091) | notes and tags added meanwhile lost | `tests/db/test_contacts.py`: the five tests from `test_saving_an_untouched_page_changes_nothing_in_the_notes` on; `test_the_consent_screens_work` in Chromium |

**Full run after these fixes (2026-12-25, local):** unit 166 passed, database 509 passed, failure 4
passed, none skipped; browser 11 passed on Chromium, and 22 passed with `--browser chromium` given
twice. `ruff`, `lint-imports` (4 kept), `makemigrations --check`, `check --deploy` on prod settings
and the vendored hashes clean; `lintmigrations` no errors, the same 3 warnings.

**Also run by hand:** gunicorn with 2 workers of 4 threads under 8 mapping pages at once, a long cell
and eight padded uploads; the contact page saved in Chromium; the Caddyfile validated and its error
log read from `caddy:2.11.9` with no upstream; the lock held from one container and refused in a
second, both on one Docker volume.

**Speed and memory:** reading 50,001 rows of 30 columns 3 s, of 200 mostly empty columns 6 s and about
420 MB in the reader; a worker asking for those rows grows by about 170 MB, and by about 230 MB for a
sheet of the most text allowed in non-Latin letters.

**Not tested:** WebKit (CI runs it); the images and the compose stack; the reader's limit and the lock
on the e2-small itself; a real Towbook export (X4), so the heading and lock rules are untried on real
headings; `pip-audit` (no dependency changed).

**Fixed afterwards:** the phone and email rows of the contact page were still compared with the
database at the time of the save, so a page left open put back a number that somebody else had
corrected since, or removed it. The rows now carry the value they were shown with, like the other
fields (D-091): `test_an_older_page_does_not_put_back_a_corrected_number`,
`test_an_older_page_cannot_change_a_number_corrected_meanwhile`,
`test_an_old_number_given_to_somebody_else_does_not_block_the_older_page`,
`test_the_page_still_edits_and_removes_its_own_numbers`. All five cases failed before the fix.

## Review fixes, third round (a review of the second round)
All eight findings held and were fixed. Each was reproduced before the fix with a test that failed.
The import's guess and lock were rewritten with fewer rules (D-093, D-094) rather than added to.

| finding | what it did before | proof |
|---|---|---|
| a line of data was taken for the headings | an ordinary export could not be imported | `tests/unit/test_import_sheets.py`: `test_a_sheet` (49 layouts, from all three reviews and made-up exports), `test_a_generated_sheet` (400 seeds) |
| a private word in a title above the headings | phone or name column never read | the same |
| a line under the headings holding "Company" | equipment and deposit columns never read | the same |
| Preview while another file was read (D-095) | the choices were thrown away | `test_what_was_chosen_is_kept_while_another_file_is_read`, `test_the_import_screens_work` in Chromium |
| a tag with a quote or a line break (D-096) | every save refused as out of date | `test_a_tag_that_a_text_box_cannot_hold_does_not_block_the_page` |
| a lone CR in the notes (D-096) | every save refused as out of date | `test_a_lone_carriage_return_does_not_block_the_page` |
| Save pressed twice (D-096) | "nothing was saved", though it was | `test_save_pressed_twice_is_not_taken_for_a_change_by_somebody_else`, `test_the_contact_page_saves_what_a_browser_cannot_show` in Chromium |
| more than about 163 phones and emails (D-097) | HTTP 400 | `test_a_contact_with_hundreds_of_numbers_and_addresses_can_be_saved` |

The table test also found, and the new rules close: private columns left open when a title two or more
rows above the headings was chosen as the heading row, and "License" and "Birth" left open on a second
heading line with blanks.

**Full run after these fixes (2026-12-25, local):** unit 617 passed, database 531, failure 4, none
skipped; browser 12 passed on Chromium, and 24 passed with `--browser chromium` given twice. `ruff`,
`lint-imports` (4 kept) and `makemigrations --check` clean.

**Also tried, with scripts that are not in the repository:** 4,000 made-up sheets harder than the
test's (unknown name headings, "N/A" for a missing phone, unnamed columns): no private column open,
whichever row was chosen, and no phone or email column closed; 42 had another column closed, 15 a wrong
guess and 3 a wrong delimiter.

**Still wrong, and known:**
- On a sheet with unknown headings, unnamed columns or "N/A" for missing phones the guess can still
  miss; the manager then corrects the row.
- A column with an unknown heading ("Account Name") directly under a title with a private word is
  closed; a group line parted from its headings by an empty row closes nothing.
- A heading that only contains a locked word ("Template", "Moving") is still closed by its own text.
- A row of data chosen by hand as headings shows its values as column names.
- Editing the tag box of a contact with a quoted tag still splits that tag.
- Save pressed twice while adding a new number saves it, then says a contact already has it.

**Not tested:** WebKit (CI runs it); the images and the compose stack; the new page under gunicorn; a
real Towbook or rental export (X4), so the guess and lock rules are still untried on real headings;
`check --deploy` and `pip-audit`.

## Review fixes, fourth round (a check of the third round)
Both findings held. Each was reproduced first, then covered by sheets that failed before the fix.
A third fault of the same kind came out of the wider generator and was fixed too (D-098 to D-100).

| finding | what it did before | proof, in `tests/unit/test_import_sheets.py` |
|---|---|---|
| a name or phone heading also wrapped onto the second line | licence and birth date columns open | `test_a_sheet`: the five "two lines" sheets for names, phones and types; `test_a_generated_sheet` now wraps those headings |
| a letterhead of three or more cells with a phone, over a list no wider | the letterhead taken for the headings; card and birth date columns could be shown | `test_a_sheet`: the five "letterhead" sheets as wide as the list or wider |
| (found here) a letterhead holding "Phone:" or "Email:" chosen by hand | a column closed by the second heading line opened | `test_a_sheet`: "letterhead of usual words over two lines"; the generator now writes letterheads of three and four cells |

**Full run after these fixes (2026-12-25, local):** unit 628, database 531 and failure 4 in one run of
1163, none skipped; browser 12 passed on Chromium. `ruff`, `lint-imports` (4 kept) and
`makemigrations --check` clean.

**Also tried, with scripts that are not in the repository:**
- Seven of the reported sheets as CSV and .xlsx through upload, worker, mapping page and import, also
  with another heading row chosen: no licence, card or birth date value shown or stored. All 14 cases
  failed on the code before.
- 8,000 sheets from the checker's generator, old code against new: no column that was closed is open,
  at any row; wrong heading rows 10 to 1; sheets with a private column open 353 to 343. Of the 343,
  339 are "Social" over "Security #" and 4 the word in column A (`OPEN.md`). Some columns that are not
  private are newly closed, only when a row other than the guessed or the true one is chosen.

**Not tested:** WebKit (CI runs it); the images and the compose stack; a real Towbook or rental export
(X4); `check --deploy` and `pip-audit` (no setting or dependency changed).

**Last fix (D-101):** a private heading wrapped inside its cell is closed. Its three new cases failed on
the code before.

## After stage a: optional two-factor and the two-section portal (owner's requests, 25 December)

**Tested:** ruff, import contracts, `manage.py check`, 1204 non-browser tests, 17 Chromium browser
tests; screenshots of the home page and sidebar at desktop and phone widths.

**Not tested:** WebKit (CI runs it); the demo server; the compose stack.

**Open:** for a person who skipped, the password alone is enough to add an authenticator and then
lift a safeguard (D-102). No Messenger or Google Ads connector is built yet (stage b).

## Stage b: website chat, leads and team alerts (first working path, 25 December)

Built: tasks B1 to B8, B10, B12 and B13; B9 without real Turnstile keys; B11 in part (D-110); a Google
Ads lead form webhook (D-124). A visitor chats, a lead is saved, the team is told and staff work it
under Leads. Made-up data only; nothing was sent to anyone.

Fixes from two reviews of the stage b work: a padded phone number no longer passes the 5-a-day limit;
a deeply nested or keyless Google Ads post no longer mails errors; a lead with an unreadable phone can
be worked; with no consent wording the consent screen is skipped; new wording is shown before a tick
counts; a chat stops at 300 lines; a later request for a person or a sent request alerts again;
alert email goes through Postmark when `PROVIDER_EMAIL=live`; the alert says more; the home page lists
what is unset; the lead list and page show the job on a phone; decision numbers are unique.

**Tested** (`pytest`, this container, PostgreSQL 18 in Docker): 1458 non-browser tests and 25 Chromium
browser tests pass; ruff format and check, import contracts, `makemigrations --check`,
`lintmigrations`, `check --deploy` with production settings and the vendored-file checksums pass.
Screenshots (`stage-b-*.png`) were taken at phone and desktop widths.

**Not tested:** Postmark itself (only its HTTP answers, stubbed); any real text; real phones, Safari,
Firefox and WebKit; a screen reader; the compose stack and the Caddy changes; the demo server;
`pip-audit`; load.

**Stage b still lacks:**
- Alert texts (Twilio adapter, B14): with `PROVIDER_SMS=live` they fail as `not_configured`.
- Delivery and bounce reports for email (rest of B15), STOP and replies (B16), reconcile (B17).
- The website quote form (B18, B19, B22): it does not reach the Leads tab.
- Live setup and the check on real phones (B21): Postmark account, DNS, consent wording, Turnstile
  keys, the script tag on the website (`RUNBOOK.md`, "Put the website chat in front of visitors").
- The full phone suite of B20 (every path on WebKit with axe).
- Not built from the reviews: sending a failed alert again; name and need after "Something else"
  (`OPEN.md` 11); phone earlier in the flow (`OPEN.md` 10); staff alerts past the test list
  (`OPEN.md` 9).

## Lead outcomes and the Money page

Statuses now include Pending, Inquiring only and Converted (was Won). Converting records who, when
and an optional rental amount. Spend is typed under Web chat, Spend; the Money page sets it against
the rentals of the leads received in the same period. A ZIP is "outside our list" only once a ZIP
list is loaded.

**Tested:** `tests/db/test_money.py`, the role matrix, the Leads tab and home page tests, and the
Leads browser test at 1440 and 390 wide in Chromium.

**Not tested:** real phones and WebKit outside CI.

## Towbook import by sign-in (owner's request, 25 December)

A page under Import from Towbook signs in with the person's own Towbook user, a job reads the call
search, and the customers go into the existing import (D-130 to D-135).

**Tested, on made-up data only:** ruff, import contracts, the migration check and linter, 1381
non-browser tests, 18 Chromium browser tests; screenshots of the pages at desktop and phone width.
The extension's new report against the portal's rules on 1,501 made-up sets of calls: same rows and
counts; the report loaded and used in Chromium; a file it made imported into the portal. The real
transport against a local TLS server: an untrusted certificate is refused, and a reply that dribbles
in is cut at the time limit.

**Reviewed three times.** First round: about 16 distinct defects, none high. Second, on the fixes:
one medium (a shared phone number merged two people into one row) and several low. Third, on the
new matching rules: three medium (some valid numbers were dropped, among them) and four low. All
fixed with tests; the third round's fixes were checked by rerunning its own cases, not by a further
review.

**Not tested:** any live Towbook sign-in or read; real call data; PostgreSQL 18 and WebKit (CI runs
them); the images and the compose stack; the extension against Towbook.

## Driver return inspection (the owner's request, 25 December)

A phone form under `/inspect/` that a driver fills in when a rented machine comes back (D-150 to
D-155), in `apps/inspections`. The office reads the records under "Equipment returns".

**Proof:** `tests/db/test_inspections.py` (rules, access, photos, the Discord text, the register
loader), `tests/db/test_roles.py` (a row for every new address), `tests/browser/test_inspection_screens.py`
(a return on a phone-sized screen, and photos and answers on a bad connection).

**Full run (2026-12-26, local, with the Towbook import merged in):** 1,456 non-browser tests passed,
2 skipped; 29 browser tests passed on Chromium; `ruff`, `lint-imports`, `makemigrations --check`,
`lintmigrations` and `check --deploy` clean; `pip-audit` clean but for one advisory passed over (D-154).

**Reviewed** by separate readers before the pull request: what they found was reproduced, fixed and
covered by tests.

**Not tested:** WebKit and a real iPhone (CI runs WebKit); a real camera photo of any phone; the
images and the compose stack with the media volume; the demo server; nothing has been used by a
driver.

## Stage c: the chat editor (C1 to C9)

"Chat editor" in the sidebar draws the flow, edits it, tests it and publishes it. Publishing is
refused while anything would break a chat; an old version comes back in one click.

Two reviews (one of the code, one walking through it as someone new) were checked and their findings
fixed: a colleague's work can no longer be written over or published unseen, typed words from a chat
cannot reach a typed-in address in a visitor message, and the publish rules and question say more
(D-196 to D-199).

**Tested:** the non-browser suite; Chromium browser tests, `tests/browser/test_editor.py` among them
(a Manager changes wording, adds and reroutes a button, attaches an email, publishes and chats: one
email; two people at once, including a field typed over a colleague's change and Publish and Discard
asked while the chart changes; replies 1.5 s late; an 820x1180 touch screen; the questions before a
step or its buttons are removed); no CSP violation on the editor; screenshots at 1440x900 and
820x1180.

**Not tested:** Firefox, WebKit, real phones and tablets, a screen reader, keyboard use beyond the
panel's lists, phone width (under 700), a chart near 200 steps, two writers racing for the lock, the
XSS and CSRF points in a browser, real email delivery.

**Still to do:** C10, a teammate who has never seen it doing the run unaided on the server. Known and
left: no preview of an old version before Restore (`OPEN.md` 13); "Goes to" offers no "new step"
(`OPEN.md` 14); step numbers skip, because buttons and actions share the counter; "Show all" on a
small screen is too small to read (zoom in); alerts to the team from flow actions have no hourly cap,
only the bot check and the per-address limits on starting a chat.

## Stage d groundwork: texting provider, webhooks, replies and confirmation (26 December)

B14, the parts of B15 marketing needs, B16, B17 and D1, against stand-ins only (D-200 to D-209).

| task | done when | proof |
|---|---|---|
| B14 | stub-client outcomes; bad signature 403; repeated event once | `tests/db/test_webhooks.py` |
| B15 | delivery, bounce, complaint, inbound; a soft bounce suppresses nothing; no secret, no access | same file |
| B16 | stop table; "OPT OUT" gets one answer; next text blocked; review queue; Do not contact on contact and lead | `tests/db/test_inbound.py`, `test_replies_screens.py` |
| B17 | a STOP sent during an outage is found; sweep; `after_restore` | `test_webhooks.py` |
| D1 | one confirmation; only YES or a POSTed link confirms; caps; STOP sends nothing | `test_inbound.py` |

**Tested:** the non-browser suite and the Chromium browser tests; the real anymail backend building a
Postmark request with the HTTP call replaced.
**Not tested:** any call to or from Twilio or Postmark; the webhook payload shapes against live ones;
a 40 MB inbound post; the reply screens and the confirm page in a browser; WebKit.
**Left:** `reply+id.signature` reply addresses (D8); the broadcast stream, unsubscribe footer and
Postmark `suppressions/delete` on a lift (D7); `after_restore` for campaigns (D6); offers boxes from
the website form and `/offers` (D2, D11); a screen for `ProviderEvent`; Alert on a failed reply notice.

## Stage d: campaigns, marketing rules, preview and sending (26 December)

D3 to D6 and D10, against the fake provider only (D-210 to D-219).

| task | done when | proof |
|---|---|---|
| D3 | one recipient per contact and per address | `tests/db/test_campaigns.py`, the two constraints |
| D4 | clock tests (2027-03-14, 2027-11-07, 850-222, 850-432); unconfirmed not sent to; over-cap blocked; email at 3 AM waits for 9 | same file |
| D5 | counts equal gate results; test only to self or test list | same file |
| D6 | scheduled leaves on time, nothing outside hours; retries never duplicate; restore sends nothing again; actions in the activity log | same file |
| D10 | a worker killed mid-campaign: at most one FakeCall each, unknown not resent | `tests/failure/test_campaign.py` |

**Screens:** Campaigns in the sidebar and on the home page (Admin, Manager): write it, save, "Check and
send" (preview, who is left out and why, cost estimate, test, send now or later, pause, resume, cancel).
**Tested:** the non-browser suite; `tests/browser/test_campaign_screens.py` (Chromium, 1280 and 390 wide,
no CSP violation).
**Not tested:** Twilio or Postmark; a large audience (only a handful of contacts); the send rate over
time; WebKit; tags and groups pickers, Pause and Cancel buttons in a browser.
**Left:** offer emails stay blocked until D7; reply addresses (D8); the campaign report and export (D9).

## Stage d: unsubscribe, replies, results and sign-up (26 December)

D7, D8, D9 and D11, against the fake provider and stubbed Postmark calls only (D-220 to D-229).

| task | done when | proof |
|---|---|---|
| D7 | unsubscribe or STOP skips the next campaign; broadcast stream, link, footer; lift reaches Postmark | `tests/db/test_campaign_report.py` |
| D8 | reply address signed and tied to its message; replies listed by campaign | same file |
| D9 | exact counts over a fake run with a reply, a STOP, a refusal, a bounce; CSV; Money page | same file |
| D11 | one confirmation; only YES or the button counts; an imported contact can sign up | `tests/db/test_signup.py` |
| journey | opt in, compose, preview, send, reply, STOP, report at 1440 and 390 wide, no CSP violation | `tests/browser/test_campaign_journey.py` |

**Screens:** the campaign page shows results, who did something and a CSV; the Money page lists offers
sent; `/offers` is the public sign-up page; Record opt-in is on each contact.
**Not tested:** Twilio or Postmark; the broadcast stream, unsubscribe link and reply domain for real;
Turnstile on `/offers`; a large audience; WebKit.
**Left:** D2 (offers boxes from the website form); D12 (stage gate with live email to the test list).

## Stage d: fixes from review (26 December)

Three reviews of stage d (two of the code, one walk through the screens as the owner).

| fixed | proof |
|---|---|
| Buttons on a reply answered 403 in a browser (a form inside a form) | `tests/browser/test_campaign_screens.py`, the four buttons |
| A later `/offers` request could set the name on a real person's new contact | `tests/db/test_campaign_review_fixes.py` |
| YES confirmed while the confirmation was still queued | same file |
| A retried START lifted a later STOP | same file |
| Offers went to a person after "please stop texting me", or to their other number after a STOP | same file |
| Replies credited to failed or later offers; text cost of unsent texts; opt-outs counted twice in the total | same file |
| Audience date boxes used UTC days | same file |
| A NUL character gave a server error, or lost an inbound message | same file |
| Screens: what is missing before offers can go; test mode warning on Record opt-in; "Offers" column on contacts; the hour a waiting campaign starts; Publish button on consent wording | same file and the browser file |

**Not changed, on purpose:** replies do not become leads by themselves (staff press "Make a lead");
the reply rate divides by the whole set (D-223); "no thanks" counts as a reply unless staff press
"Stop messaging them"; confirmations have no quiet hours and `/offers` limits stay (`OPEN.md` 17, 18);
the site's bare address is still "not found"; the "alerts failed" notice on lead pages is stage b.
**Not tested:** Twilio or Postmark for real; WebKit; several workers claiming at once; migrating a
database that already holds data; a large audience.

## Facebook Messenger (the owner's request, 26 December)

A message to the company's Page runs the published website chat and makes a lead with source
"Messenger", with the usual alerts. New app `apps/messenger`; "Messenger chats" and "Messenger
settings" under Web chat. Off until an Admin turns it on. Setup: `RUNBOOK.md`, "Connect Facebook
Messenger". Decisions D-230 to D-237, open questions M1 to M4.

A review by three readers reported 30 things; 28 were confirmed on checking, 1 was a matter of
choice (also done) and 1 was rejected (a date typed without a year means the next one). The
confirmed ones are fixed, each kind with a test. Among them: an alert for "talk to a person" could be
swallowed by an earlier alert for the same chat, queued replies went out after Messenger was
switched off, and deleting a person kept their transcripts.

A second check of those fixes reported 15 more (some the same one seen twice); all are fixed. Most
came from several separate rules for "somebody wants a person", which are now one. A last attempt
to break that rule found 8 more, each with a failing test; all are fixed. Among them: five taps
could text the main number five times, and a request made while another app held the conversation
reached nobody.

**Tested:** the non-browser suite (2170 tests, 2 skipped) and 55 Chromium browser tests on this code
merged with stage d, one browser test new for the two Messenger screens (connect panel, page menu
button, marking a tester with password and code, no CSP violation); lint, import contracts,
migration and production checks as CI runs them. All against a pretend Meta.

**Not tested:** anything against the real Facebook (webhook delivery, sending, the page menu, App
Review, Business Verification), a phone's Messenger app, WebKit.

## Connect your accounts (the owner's request, 27 December)

One page under Settings with a box for every value or key that waits on the owner, grouped by task,
with what is missing at the top, steps, webhook addresses, consent wording status and a verify token
to copy. New optional settings: EIN and Turnstile site key. Change history does not keep the
EIN (D-242). Decisions D-240 to D-247; `RUNBOOK.md`, "Connect your accounts".

**Tested:** `tests/db/test_connect.py` (boxes, saving each part, EIN check, write-only keys, no
values in logs, activity, change history or an error report, permissions, no authenticator app);
rows in the role, sidebar and home tests; `tests/browser/test_connect_screens.py` at 1280 and 390
wide in Chromium, no CSP violation, screenshots looked at (`SHOTS=folder`).
**Not tested:** WebKit; any real provider account; the providers' screens against the steps.

## Towbook import: practice mode asks for no login (27 December)

The owner typed their Towbook login into the practice page on the demo and got made-up people. In
practice mode the page now has no login boxes and says the server is not connected. `ops/demo.sh`
keeps a server's own settings from `/etc/portal/demo.env`.

**Tested:** ruff, import contracts, the whole suite without browser tests (2174 passed, 1 skipped),
the import browser tests, and the settings block of `ops/demo.sh` on sample files.

**Not tested:** `ops/demo.sh` as a whole on a server; any live Towbook sign-in or read.

## Towbook import: the rentals box is optional (27 December)

The owner asked for the box to be a choice: without it the import brings in everyone. It now starts
unticked. Unticked, motor-club and cancelled calls count too, every row is offered for import, and
each customer is tagged by kind, so that renters can be picked out.

**Tested:** ruff, import contracts, the whole suite without browser tests (2175 passed, 1 skipped)
and the import browser tests.

**Not tested:** a live read with the box unticked.
