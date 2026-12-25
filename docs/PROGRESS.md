# Progress

One entry per task of `tasks.md`: each "done when" line, what proves it, what was not tested.
The commit of a task is the one whose subject starts with its id.
"Local" means a build machine with PostgreSQL 18.7 in Docker. Nothing has run on GitHub or on a server.

## Stage 0: repository and skeleton

### S1: uv project, pinned deps, split settings
| done when | proof | result |
|---|---|---|
| `uv sync --locked` | command | passed, local |
| `manage.py check` | command | passed, local |
| `check --deploy --fail-level WARNING` on prod settings with dummy env | `tests/unit/test_settings.py::test_prod_passes_the_deploy_checks` | passed |
| prod refuses to start without `PROVIDER_SMS` and `PROVIDER_EMAIL` | `test_prod_refuses_to_start_without_a_provider`, `test_a_provider_is_only_fake_or_live` | passed |

**Tested:** the lines above; the `NAME_FILE` helper and the `DATABASE_URL` split with a separate password.
**Not tested:** creating the private GitHub repository (there is no remote yet; commits are local).

### S2: app skeletons and the custom User
| done when | proof | result |
|---|---|---|
| `migrate` on empty postgres:18.7 | command, and every database test run | passed, local |
| `createsuperuser` by email | `tests/db/test_accounts.py::test_createsuperuser_takes_an_email` | passed |
| `makemigrations --check --dry-run` | `test_checks_are_clean_and_no_migration_is_missing` | passed |
| `check` clean (no auth.E002) | same test | passed |

**Tested:** also email lowercasing, case-insensitive uniqueness in the database, the seven custom permissions.
**Not tested:** the groups that hold those permissions (task A4). No user screen is registered yet (task A4).
