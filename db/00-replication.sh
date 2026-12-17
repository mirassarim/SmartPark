#!/bin/sh
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    -v replication_password="$REPLICATION_PASSWORD" <<'SQL'
CREATE ROLE smartpark_repl WITH LOGIN REPLICATION PASSWORD :'replication_password';
SQL

printf '\nhost replication smartpark_repl all scram-sha-256\n' >> "$PGDATA/pg_hba.conf"
