# Third-party software

## Rules (platform.md section 12)
- **psycopg is LGPL-3.0** and **Barman (in the database image) is GPL-3.0**. Use both unchanged, and do
  not ship the container images outside the company.
- axe-core (MPL-2.0) and text-unidecode (Artistic or GPL, pulled in by pytest-playwright) are test only.
- Keep the `LICENSE.*` file beside each vendored browser file (Vue MIT, Vue Flow MIT, htmx 0BSD);
  versions and hashes are in `VENDORED.md`. Copied BSD or MIT code keeps its header.

## Data
- ZIP codes: the GeoNames postal file (https://www.geonames.org/), licensed CC BY 4.0. The file is not
  in the repository; `manage.py load_zips` loads it, and the ZIP codes screen shows the credit.

## Python packages (runtime and development)
Made with `uv run pip-licenses --from=mixed --format=markdown --output-file=THIRD_PARTY.md`; the names
of a few licences whose full text it printed are shortened by hand, and this heading was added.

| Name | Version | License |
|---|---|---|
| aiohappyeyeballs | 2.7.1 | PSF-2.0; Python Software Foundation License |
| aiohttp | 3.14.5 | Apache-2.0 AND MIT |
| aiohttp-retry | 2.9.1 | MIT; MIT License |
| aiosignal | 1.4.0 | Apache 2.0; Apache Software License |
| appdirs | 1.4.4 | MIT; MIT License |
| asgiref | 3.14.0 | BSD-3-Clause |
| attrs | 26.1.0 | MIT |
| axe-playwright-python | 0.1.10 | MIT (from its LICENSE file); bundles axe-core, MPL-2.0 |
| certifi | 2026.11.20 | MPL-2.0; Mozilla Public License 2.0 (MPL 2.0) |
| cffi | 2.1.1 | MIT-0 |
| charset-normalizer | 3.5.3 | MIT |
| click | 8.5.1 | BSD-3-Clause |
| coverage | 7.18.0 | Apache-2.0 |
| croniter | 8.0.1 | MIT |
| cryptography | 51.0.1 | Apache-2.0 OR BSD-3-Clause |
| diff-match-patch | 20241021 | Apache Software License |
| Django | 5.2.20 | BSD-3-Clause |
| django-allauth | 65.23.3 | MIT |
| django-anymail | 15.3 | BSD-3-Clause |
| django-auditlog | 3.4.3 | MIT; MIT License |
| django-dbbackup | 5.4.5 | BSD-3-Clause |
| django-filter | 26.2 | BSD License |
| django-htmx | 1.29.0 | MIT |
| django-import-export | 4.4.8 | BSD License |
| django-migration-linter | 7.0.0 | Apache-2.0 |
| django-storages | 1.14.6 | BSD License; BSD-3-Clause |
| django-taggit | 7.0.0 | BSD; BSD License |
| django-unfold | 0.113.0 | MIT |
| dnspython | 2.9.2 | ISC |
| email-validator | 2.4.0 | The Unlicense (Unlicense); Unlicense |
| factory_boy | 3.3.3 | MIT; MIT License |
| Faker | 40.83.0 | MIT License |
| fido2 | 2.3.0 | BSD License; Apache Software License; Mozilla Public License 2.0 |
| frozenlist | 1.8.0 | Apache-2.0 |
| google-api-core | 2.46.2 | Apache 2.0; Apache Software License |
| google-auth | 2.63.7 | Apache 2.0; Apache Software License |
| google-cloud-core | 2.9.2 | Apache 2.0; Apache Software License |
| google-cloud-storage | 3.18.2 | Apache Software License; Apache-2.0 |
| google-crc32c | 1.9.1 | Apache-2.0 |
| google-resumable-media | 2.11.1 | Apache 2.0; Apache Software License |
| googleapis-common-protos | 1.76.0 | Apache-2.0 |
| greenlet | 3.5.6 | MIT AND PSF-2.0 |
| grimp | 3.21 | BSD 2-Clause License; BSD License |
| gunicorn | 27.0.1 | MIT |
| idna | 3.22 | BSD-3-Clause |
| import-linter | 2.18 | BSD 2-Clause License; BSD License |
| iniconfig | 2.3.1 | MIT |
| jsonschema | 4.26.0 | MIT |
| jsonschema-specifications | 2025.9.1 | MIT |
| markdown-it-py | 4.4.0 | MIT License |
| mdurl | 0.1.2 | MIT License |
| multidict | 7.3.0 | Apache-2.0 |
| opentelemetry-api | 1.46.2 | Apache-2.0 |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| phonenumbers | 9.0.46 | Apache-2.0 |
| playwright | 1.66.1 | Apache-2.0 |
| pluggy | 1.7.0 | MIT; MIT License |
| procrastinate | 3.12.0 | MIT License |
| propcache | 0.5.4 | Apache-2.0 |
| proto-plus | 1.29.0 | Apache 2.0; Apache Software License |
| protobuf | 7.37.1 | BSD-3-Clause |
| psycopg | 3.3.11 | LGPL-3.0-only |
| psycopg-binary | 3.3.11 | LGPL-3.0-only |
| psycopg-pool | 3.3.4 | LGPL-3.0-only |
| pyasn1 | 0.6.5 | BSD-2-Clause |
| pyasn1_modules | 0.4.2 | BSD; BSD License |
| pycparser | 3.12 | BSD-3-Clause |
| Pygments | 2.21.1 | BSD-2-Clause |
| PyJWT | 2.15.1 | MIT |
| pytest | 9.2.0 | MIT |
| pytest-django | 4.14.0 | BSD License |
| pytest-playwright | 0.10.0 | Apache License |
| pytest-socket | 0.8.1 | MIT |
| pytest-timeout | 2.4.0 | DFSG approved; MIT; MIT License |
| python-calamine | 0.11.0 | MIT |
| python-dateutil | 4.0.0 | BSD-3-Clause |
| python-gnupg | 0.5.7 | BSD; BSD License |
| python-slugify | 9.2.1 | MIT |
| qrcode | 8.3.1 | BSD-3-Clause |
| referencing | 0.37.0 | MIT |
| requests | 2.34.2 | Apache Software License; Apache-2.0 |
| rich | 15.0.0 | MIT; MIT License |
| rpds-py | 2026.12.2 | MIT |
| ruff | 0.17.8 | MIT |
| sqlparse | 0.6.1 | BSD License |
| tablib | 3.10.0 | MIT License |
| text-unidecode | 1.3 | Artistic License; GNU General Public License (GPL); GNU General Public License v2 or later (GPLv2+) |
| time-machine | 3.6.0 | MIT |
| twilio | 9.14.1 | MIT; MIT License |
| typing_extensions | 4.16.0 | PSF-2.0 |
| tzdata | 2026.6 | Apache-2.0 |
| urllib3 | 2.8.1 | MIT |
| whitenoise | 6.12.0 | MIT |
| yarl | 1.25.1 | Apache-2.0 |
