# Decisions

`id | date | decision | why | approved by | replaces`

"builder" in "approved by" means the builder chose it and nobody has confirmed it yet.

| id | date | decision | why | approved by | replaces |
|---|---|---|---|---|---|
| D-001 | 2026-12-25 | A provider value other than `fake` or `live` stops the start in every environment; an empty value counts as unset. | A typo must not be read as either mode. | builder | adds to platform.md section 3 |
