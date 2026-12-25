#!/bin/bash
# Run by the postgres image once, on an empty data directory: the portal's role and database.
set -euo pipefail
psql -v ON_ERROR_STOP=1 -U postgres -v pw="$(cat /run/secrets/db_password)" <<'SQL'
CREATE ROLE portal LOGIN PASSWORD :'pw';
CREATE DATABASE portal OWNER portal;
SQL
