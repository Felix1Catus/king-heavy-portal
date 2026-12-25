# Build from the repository root: docker build -t local/web:dev -f ops/web.Dockerfile .
FROM python:3.13.18-slim-trixie

# pg_dump and pg_restore for the nightly dump: trixie ships 17, which cannot dump 18.
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-common ca-certificates gnupg \
 && /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh -y \
 && apt-get update \
 && apt-get install -y --no-install-recommends postgresql-client-18 \
 && rm -rf /var/lib/apt/lists/*

# uv from PyPI: ghcr.io, where the official uv image lives, is not reachable from every builder.
RUN pip install --no-cache-dir uv==0.14.0

WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never UV_COMPILE_BYTECODE=1
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev

COPY . .
# The default for every command in the image, so manage.py never falls back to dev settings.
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 DJANGO_SETTINGS_MODULE=config.settings.prod
RUN DJANGO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(50))')" \
    PROVIDER_SMS=fake PROVIDER_EMAIL=fake python manage.py collectstatic --noinput

# The app can write only to /app/media; a new volume mounted there takes its owner.
RUN useradd --uid 10001 --create-home app && mkdir /app/media && chown app:app /app/media
USER 10001
ENV HOME=/home/app
# The nightly dump is encrypted to the owner's public key, once that is committed (errand X10).
RUN if [ -f ops/backup-public.asc ]; then gpg --batch --import ops/backup-public.asc; fi
