#!/bin/sh
# Starts GBrain on its own database. All it knows is there, so the container itself keeps nothing.
set -eu
# Every talk goes to this address to be given its meaning, so it must be one of ours: a container, this machine or a private network.
maker=$(echo "$OLLAMA_BASE_URL" | sed -nE 's#^https?://([^/:@]+)(:[0-9]+)?(/[^@]*)?$#\1#p')
case $maker in
  host.docker.internal | 10.* | 127.* | 192.168.* | 172.1[6-9].* | 172.2[0-9].* | 172.3[01].*) ;;
  "" | *.* | *[!a-zA-Z0-9_-]*) echo "STOP: OLLAMA_BASE_URL is not a server of our own" >&2; exit 1 ;;
esac
gbrain init --db-only --non-interactive --url "$GBRAIN_DATABASE_URL" --embedding-model ollama:nomic-embed-text --embedding-dimensions 768 >/dev/null
gbrain apply-migrations --yes >/dev/null

# GBrain keeps a deleted page for 72 hours. A chat that somebody deleted is to be gone (src/services/gbrain.py): once a quarter of
# an hour what was deleted is removed for good, with its older versions, also when it is more than half of all (without the last
# word GBrain takes that for a mistake and removes nothing).
while sleep 900; do
  gbrain pages purge-deleted --older-than 0h --yes --allow-bulk-purge >/dev/null || echo "deleted pages could not be removed for good; tried again in 15 minutes" >&2
done &
exec gbrain serve --http --port 3131 --bind 0.0.0.0 --surface full
