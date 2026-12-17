#!/bin/sh
set -eu

export PGPASSWORD="$REPLICATION_PASSWORD"
if [ ! -s "$PGDATA/PG_VERSION" ]; then
    until gosu postgres pg_isready -h primary -U "$POSTGRES_USER" -d "$POSTGRES_DB"; do
        sleep 1
    done
    stage="$(dirname "$PGDATA")/bootstrap"
    # This path contains only an incomplete bootstrap from a previous start.
    rm -rf "$stage"
    install -d -m 0700 -o postgres -g postgres "$stage"
    gosu postgres pg_basebackup -h primary -U smartpark_repl -D "$stage" -X stream
    touch "$stage/standby.signal"
    printf "\nprimary_conninfo = 'host=primary port=5432 user=smartpark_repl application_name=smartpark_standby'\n" >> "$stage/postgresql.auto.conf"
    mv -T "$stage" "$PGDATA"
fi

exec gosu postgres postgres -D "$PGDATA" -c hot_standby=on -c listen_addresses='*'
