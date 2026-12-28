#!/usr/bin/env bash
# Put the pinned GBrain beside the app (src/services/gbrain.py). A release runs it (scripts/release.sh); run twice, it changes nothing.
#
#   bash <folder of the version>/scripts/gbrain.sh
#
# The first time it makes GBrain's own database and database user, and three secrets that go into .env and are never shown. After
# that, and for a new GBrain, it builds the image named in docker-compose.yml unless it is made from these files, and starts it.
set -euo pipefail
CODE=$(cd "$(dirname "$0")/.." && pwd)
LIVE=${LIVE:-/home/ingabe/ingabe}
cd "$LIVE"
compose() { # it reads nothing: it would swallow what is meant for the database
  docker compose --project-directory "$LIVE" -f "$CODE/docker-compose.yml" -f "$LIVE/compose.server.yml" --profile gbrain "$@" </dev/null
}
say() { echo "$(TZ=Africa/Kigali date +%H:%M:%S) gbrain: $*"; }
has() { grep -qE "^$1=.+" .env; }
keep() { # <name> <value>: into .env, over an empty one of that name
  local rest
  rest=$(grep -v "^$1=" .env || true)
  (umask 077 && printf '%s\n%s=%s\n' "$rest" "$1" "$2" > .env.gbrain) && chmod --reference=.env .env.gbrain && mv .env.gbrain .env
}
admin() { docker exec -i -u postgres "$(compose ps -q postgresdb)" psql -qAt -v ON_ERROR_STOP=1 -U mundi_admin -d "$1"; }

[ -s .env ] || { say "STOP: no .env in $LIVE"; exit 1; }
for name in GBRAIN_DB_PASSWORD GBRAIN_ADMIN_TOKEN; do has "$name" || keep "$name" "$(openssl rand -hex 24)"; done
databases=$(admin postgres <<< "SELECT count(*) FROM pg_database WHERE datname = 'gbrain'")
[ -n "$databases" ] || { say "STOP: the database server did not answer"; exit 1; }
password=$(sed -n 's/^GBRAIN_DB_PASSWORD=//p' .env)
admin postgres <<SQL
SET pg_stat_statements.track_utility = off; -- else the password would stand in the statistics, which the app may read,
SET log_min_error_statement = panic; -- and, should it fail, in the log
DO \$\$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gbrain') THEN CREATE ROLE gbrain; END IF; END \$\$;
ALTER ROLE gbrain LOGIN CONNECTION LIMIT 30 PASSWORD '$password';
SQL
if [ "$databases" = 0 ]; then
  say "its database is made"
  keep GBRAIN_TOKEN "" # that of a database before
  admin postgres <<< "CREATE DATABASE gbrain OWNER gbrain"
fi
# All three by the superuser: GBrain would make pgcrypto itself, but its commands run as the database's first user, and on the server
# that one (mundiuser) is no superuser any more, so it is refused ("permission denied for schema public", 2026-12-28).
admin gbrain <<SQL
REVOKE CONNECT ON DATABASE gbrain FROM PUBLIC;
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
SQL
pages=$(admin gbrain <<< "SELECT to_regclass('public.pages')")
if [ -z "$pages" ] || [ "$(admin gbrain <<< "SELECT count(*) FROM pages")" = 0 ]; then
  # It knows nothing, so the app gives it everything again.
  app_db=$(sed -n 's/^POSTGRES_DB=//p' .env)
  admin "${app_db:-mundidb}" <<< "DO \$\$ BEGIN IF to_regclass('gbrain_pages') IS NOT NULL THEN DELETE FROM gbrain_pages; END IF; END \$\$"
fi

image=$(compose config --images | grep '^mundi-gbrain:')
from=$(cat "$CODE/deploy/gbrain/Dockerfile" "$CODE/deploy/gbrain/start.sh" | sha256sum | cut -c1-16)
if [ "$(docker image inspect -f '{{index .Config.Labels "made_from"}}' "$image" 2>/dev/null)" != "$from" ]; then
  say "$image is built"
  docker build -q --label "made_from=$from" -t "$image" "$CODE/deploy/gbrain" >/dev/null
fi
compose up -d --no-deps gbrain
for _ in $(seq 90); do
  [ "$(docker inspect -f '{{.State.Health.Status}}' mundi-gbrain)" = healthy ] && break
  sleep 1
done
[ "$(docker inspect -f '{{.State.Health.Status}}' mundi-gbrain)" = healthy ] || { docker logs --tail 20 mundi-gbrain >&2; say "STOP: it does not answer"; exit 1; }

if ! has GBRAIN_TOKEN; then
  # The app's one key: it may read and write, and only as somebody, whom it names in every call.
  docker exec mundi-gbrain gbrain auth revoke ingabe >/dev/null 2>&1 || true # one that a stopped set-up left behind
  made=$(docker exec mundi-gbrain gbrain auth create ingabe --scopes read,write --reads-unscoped --yes 2>&1) || { say "STOP: no key was made"; exit 1; }
  key=$(grep -oE 'gbrain_[A-Za-z0-9_-]+' <<< "$made" | head -1)
  [ -n "$key" ] || { say "STOP: no key was given"; exit 1; }
  docker exec mundi-gbrain gbrain auth rescope --token ingabe --may-act-for '*' >/dev/null 2>&1 || { say "STOP: the key may not act for anybody"; exit 1; }
  keep GBRAIN_TOKEN "$key"
fi
say "$(docker exec mundi-gbrain gbrain --version) is up"
