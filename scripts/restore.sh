#!/usr/bin/env bash
# Bring a backup of the database (scripts/backup.sh) back to life, so that the app can work with it.
#
#   bash scripts/restore.sh <mundidb_….sql.gz> <database>
#
# The database must be new or without tables: nothing is ever overwritten. On a new server: `docker compose up -d postgresdb`, this
# with the database named in .env, then the app. On this server: give a new name, look at it, and then name it in .env (POSTGRES_DB).
#
# Why not simply `zcat … | psql`: as the database's first user that gives every table to them, and the app may read none (found on
# 2027-01-01, when a backup was brought back for the first time); as the app's user it cannot make the extensions. And the backup
# leaves out who may read what, which the read-only logins of Sage's maps need (src/database/rwanda_reader.py).
# Not in the backup: GBrain's database (scripts/gbrain.sh makes it, the app fills it again), Dagster's, and the files in MinIO.
set -euo pipefail
FILE=$1 DB=$2
LIVE=${LIVE:-$(pwd)}
PG=${PG:-$(docker compose --project-directory "$LIVE" ps -q postgresdb)}
IMAGE=${APP_IMAGE:-mundi-public:local}
say() { echo "$(TZ=Africa/Kigali date +%H:%M:%S) $*"; }
first=""
for name in mundi_admin mundiuser; do
  [ "$(docker exec -u postgres "$PG" psql -U "$name" -d postgres -Atc "SELECT rolsuper FROM pg_roles WHERE rolname = '$name'" 2>/dev/null)" = t ] && { first=$name; break; }
done
[ -n "$first" ] || { say "STOP: no first user of the database answers"; exit 1; }
admin() { docker exec -i -u postgres "$PG" psql -qAt -v ON_ERROR_STOP=1 -c 'SET client_min_messages = warning' -f - -U "$first" -d "$1"; }
app() { docker exec -i -u postgres "$PG" psql -qAt -v ON_ERROR_STOP=1 -U mundiuser -d "$DB" "$@"; }
TABLES="SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema') AND tablename <> 'spatial_ref_sys'"

[[ "$DB" =~ ^[a-z_][a-z0-9_]*$ ]] || { say "STOP: $DB is no name for a database"; exit 1; }
# The two read-only logins have passwords made from this one. By name only on the command line, where every user of the server could read it.
POSTGRES_PASSWORD=${POSTGRES_PASSWORD:-$(sed -n 's/^POSTGRES_PASSWORD=//p' "$LIVE/.env" 2>/dev/null)}
[ -n "$POSTGRES_PASSWORD" ] || { say "STOP: no POSTGRES_PASSWORD, neither set nor in $LIVE/.env"; exit 1; }
export POSTGRES_PASSWORD
gzip -t "$FILE"
[ "$(gzip -dc "$FILE" | tail -5 | grep -ac 'PostgreSQL database dump complete')" = 1 ] || { say "STOP: the backup ends in the middle"; exit 1; }
if [ "$(admin postgres <<< "SELECT count(*) FROM pg_database WHERE datname = '$DB'")" = 0 ]; then
  admin postgres <<< "CREATE DATABASE $DB OWNER mundiuser"
elif [ "$(admin "$DB" <<< "$TABLES")" != 0 ]; then
  say "STOP: $DB has tables already"; exit 1
fi

say "the extensions"
{ gzip -dc "$FILE" || true; } 2>/dev/null | sed -n '/^CREATE EXTENSION /p; /^CREATE TABLE /q' | admin "$DB"
admin "$DB" <<< "GRANT ALL ON ALL TABLES IN SCHEMA public TO mundiuser" # PostGIS's own table, to which the backup adds
say "the tables, as the app's user"
# \restrict: a line for a newer psql than the database server has
gzip -dc "$FILE" | grep -avE '^(CREATE|COMMENT ON) EXTENSION |^\\(un)?restrict ' | app --single-transaction -f - >/dev/null
say "who may read what"
docker run --rm --network none -e POSTGRES_PASSWORD \
  -v "$(cd "$(dirname "$0")/.." && pwd)/src/database/rwanda_reader.py:/rights.py:ro" --entrypoint /app/.venv/bin/python "$IMAGE" /rights.py | admin "$DB"
admin "$DB" <<< "GRANT pg_read_all_stats TO mundiuser"

kept=$(gzip -dc "$FILE" | grep -acE '^CREATE TABLE ')
made=$(app -c "$TABLES")
[ "$kept" = "$made" ] || { say "STOP: $kept tables in the backup, $made in $DB"; exit 1; }
say "$DB is ready: $made tables, $(app -c 'SELECT count(*) FROM user_mundiai_maps') maps, $(app -c 'SELECT count(*) FROM map_layers') layers, $(app -c 'SELECT count(*) FROM users') people, version $(app -c 'SELECT version_num FROM alembic_version')"
