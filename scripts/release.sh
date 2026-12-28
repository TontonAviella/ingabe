#!/usr/bin/env bash
# Put a merged and built version live on the server without an error page.
#
#   bash <folder it was built from>/scripts/release.sh <merge commit on main> <image built from it>
#
# 1. The new version starts beside the old one, which goes on answering. 2. Once it answers, visitors go to it. 3. The app itself
# is made new, with nobody on it. 4. Visitors go back to the app, and the helper goes. If the new version does not answer in step 1,
# nothing has changed for anybody. Database changes run in step 1, so a release must leave the old version able to work with them.
#
# Whatever a visitor is still sending or loading is waited for before a container stops (up to 2 minutes), and so is an answer of
# Sage. An open chat line is cut when its container stops; the page opens it again by itself.
set -euo pipefail
CODE=$(cd "$(dirname "$0")/.." && pwd)
LIVE=${LIVE:-/home/ingabe/ingabe}
MERGE=$1 IMAGE=$2
NEXT=mundi-app-next
cd "$LIVE"
# The release's own files, on the live folder: its .env, and compose.server.yml, which is kept only there.
compose() {
  NEXT_IMAGE=$IMAGE NEXT_CODE=$CODE docker compose --project-directory "$LIVE" \
    -f "$CODE/docker-compose.yml" -f "$LIVE/compose.server.yml" -f "$CODE/compose.front.yml" "$@" </dev/null
}
say() { echo "$(TZ=Africa/Kigali date +%H:%M:%S) $*"; }

answers() { # <container> <seconds>: until it says it is healthy
  for _ in $(seq "$2"); do
    docker exec "$1" /app/.venv/bin/python -c 'import urllib.request as u; u.urlopen("http://127.0.0.1:8000/api/health", timeout=3)' \
      >/dev/null 2>&1 && return 0
    [ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" = true ] || return 1
    sleep 1
  done
  return 1
}
visitors_to() {
  local said
  said=$(docker exec -e APP="$1" mundi-front caddy reload --config /etc/caddy/Caddyfile --force 2>&1) || { say "STOP: visitors could not be sent to $1: $said"; return 1; }
  say "visitors go to $1"
}
sql() { docker exec -i "$(compose ps -q postgresdb)" sh -c "psql -qAt -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"$1\""; }
talking() { # how many questions of the last 10 minutes Sage has not finished answering (the app's own lock lasts 30 s only)
  sql '$POSTGRES_DB' <<'SQL'
SELECT count(*) FROM (
  SELECT DISTINCT ON (conversation_id) message_json::jsonb AS m FROM chat_completion_messages
  WHERE created_at > now() - interval '10 minutes' AND message_json::jsonb->>'role' <> 'system'
  ORDER BY conversation_id, created_at DESC, id DESC) newest
WHERE NOT (m->>'role' = 'assistant' AND coalesce(jsonb_array_length(nullif(m->'tool_calls', 'null'::jsonb)), 0) = 0)
SQL
}
until_quiet() {
  local left
  for _ in $(seq 60); do
    left=$(talking)
    [ "$left" = 0 ] && return 0
    sleep 2
  done
  say "$left answer(s) still not finished after 2 minutes: going on"
}

git fetch -q origin main
[ "$(git rev-parse origin/main)" = "$MERGE" ] || { say "STOP: main is not $MERGE"; exit 1; }
[ "$(git rev-parse "origin/main^{tree}")" = "$(git -C "$CODE" rev-parse 'HEAD^{tree}')" ] || { say "STOP: main is not what was built"; exit 1; }
[ -z "$(git status --porcelain --untracked-files=no)" ] || { say "STOP: the checkout has changes of its own"; exit 1; }
jobs=$(echo "SELECT string_agg(pipeline_name, ', ') FROM runs WHERE status IN ('STARTED', 'STARTING')" | sql dagster)
[ -z "$jobs" ] || { say "STOP: a data job is running ($jobs), and a release would end it"; exit 1; }
if docker top mundi-app -eo pid,args | grep "[r]epack_maps" >/dev/null; then say "STOP: a map is being packed"; exit 1; fi

bash "$CODE/scripts/gbrain.sh" || say "GBrain is not up: until it is, Sage looks back into other chats by words"

docker tag "${APP_IMAGE:-mundi-public:local}" mundi-rollback:before-release # the way back: this image, and a revert on main
say "the new version starts beside the old one"
compose --profile release up -d --no-deps --force-recreate app-next
if ! answers "$NEXT" 180; then
  docker logs --tail 30 "$NEXT"
  docker rm -f "$NEXT" >/dev/null
  say "STOP: the new version did not answer. Nothing changed: visitors are on the old one."
  exit 1
fi
if [ -n "$(docker ps -q -f name=^mundi-front$)" ]; then
  visitors_to "$NEXT"
  until_quiet
  docker stop -t 120 mundi-app >/dev/null
  git merge -q --ff-only origin/main
else # the first time: the app itself holds the port, so there is a gap of a few seconds
  until_quiet
  git merge -q --ff-only origin/main
  docker stop -t 5 mundi-app >/dev/null && docker rm mundi-app >/dev/null
  compose up -d --no-deps front
  visitors_to "$NEXT"
fi

docker tag "$IMAGE" "${APP_IMAGE:-mundi-public:local}"
compose up -d --no-deps --force-recreate app dagster-daemon
if ! answers mundi-app 180; then
  say "STOP: the app did not come back. Visitors are on $NEXT, which works; look at: docker logs mundi-app"
  exit 1
fi
visitors_to mundi-app
until_quiet
docker stop -t 120 "$NEXT" >/dev/null && docker rm "$NEXT" >/dev/null
say "live: $(git rev-parse --short HEAD)"
