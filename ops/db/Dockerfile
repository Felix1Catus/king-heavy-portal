# Build: docker build -t local/db:18.7-2 ops/db
# Barman's cloud client tools run inside the database container (platform.md section 5).
# Releases do not rebuild a tag the registry has: raise it in compose.yaml when this image changes.
FROM postgres:18.7-trixie
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3-venv python3-dev libpq-dev gcc ca-certificates \
 && python3 -m venv /opt/barman \
 && /opt/barman/bin/pip install --no-cache-dir 'barman[cloud,google]==3.21.0' \
 && ln -s /opt/barman/bin/barman-cloud-* /usr/local/bin/ \
 && apt-get purge -y gcc python3-dev \
 && rm -rf /var/lib/apt/lists/*
COPY --chmod=755 init/ /docker-entrypoint-initdb.d/
COPY --chmod=755 restore.sh /usr/local/bin/
