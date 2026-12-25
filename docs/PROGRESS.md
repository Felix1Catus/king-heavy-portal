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
