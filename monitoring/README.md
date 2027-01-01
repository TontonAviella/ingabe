# Monitoring

How the parts fit together. When an alarm fires, start from `.claude/skills/investigate-alarm/SKILL.md`.

**Monitoring** (`monitoring/`): Prometheus (`:9090`, 30 days) and Grafana (`:3000`; on the server at https://grafana.nozalabs.rw behind Cloudflare Access: one-time email code for allowed people, the tunnel rejects requests without a valid Access token, and Grafana signs that person in from Cloudflare's signed pass (GF_AUTH_JWT_*), so no second password; set up by `scripts/cloudflare_grafana_access.py`) with one dashboard per area (Ingabe Health, App, Sage, AI model, Dagster, Database and backups, Server, Logs).

## Sources

Sources: the app's internal `/metrics` (requests, plus Sage turn/tool/model counters from `src/dependencies/health_metrics.py`; refused when a request came through a public proxy), `postgres-exporter` (`pg_up`, `pipeline_cache_age_seconds`), `postgres-exporter-dagster` (failed jobs, stuck runs, daemon heartbeat), `blackbox-exporter` (the public address from outside), `node-exporter` (memory, disk, and the nightly backup's result from `scripts/backup.sh`), and Loki + Alloy (every container's logs, 14 days).

## The watch from outside

Cloudflare watches from outside: if the server's tunnel goes down it emails Roger and pushes to the same ntfy channel (`scripts/cloudflare_tunnel_alert.py`), so a dead server is still reported.

## The order problems are traced in

Everything is watched and reported in the order problems are traced, bottom up: 1 server (Contabo: disk, memory, CPU, steal, reboots, clock, with forecasts such as "disk full within 7 days"), 2 containers (`scripts/container_watch.py` reads Docker: missing or stopped, restarting, near memory limit, out-of-memory; cAdvisor sees nothing on Docker 29), 3 data stores (Postgres, Redis, MinIO), 4 public access (site, certificate, domain), 5 app features (Sage, AI model, maps, component checks), 6 data jobs (Dagster, freshness), 7 outside data, 8 backups, 9 monitoring itself (Prometheus, Grafana, Loki, Alloy, Alertmanager, notifier); the morning message, the Health page and the Grafana overview all use these steps.

## Alarms

Alarms reach Roger's phone from the server: Prometheus → Alertmanager (`monitoring/alertmanager.yml`) → `scripts/alert_notifier.py` → ntfy (private channel `NTFY_TOPIC` in `.env`), in plain words with what it means and where to look, when fixed too, plus a morning check-in at 08:00 Kigali (a missing morning message means the alarm path itself is down). The chain is watched as well: the notifier asks every minute whether Prometheus still works out the rules and Alertmanager is there, and `scripts/container_watch.py` whether the notifier is healthy; five minutes of silence of any one part is pushed by another that still works, without going through the broken one (`Outage` in `scripts/alert_notifier.py`, `src/test_alarm_chain.py`). Only the notifier and the container watch stopping together is told by nothing but the missing morning message. Every alert in `monitoring/alerts.yml` has an `area` label and a `where` annotation; test them with `promtool test rules monitoring/alerts_test.yml`.

## Component self-tests

Component self-tests (`src/dependencies/component_checks.py`) ask PostGIS, GeoPandas, Redis, MinIO, GDAL, rasterio+COG, rasterd, the map tile route, DuckDB+GeoParquet, Dask, Ollama, the AI model, GBrain (which also asks that a page reaches nobody but its reader), WorkOS and the outside feeds (Digital Earth Africa, Planetary Computer, Earth Search, CHIRPS, Open-Meteo, WaPOR) to do their job with a known answer (details at `/internal/component-checks`, internal only), and browsers report MapLibre/deck.gl health to `/api/client-health`. Claude Code reads the same data through the Grafana MCP server.

## Traces

Every request is traced (Tempo, `monitoring/tempo.yml`, 7 days; `TraceRequestMiddleware` in `src/wsgi.py` names each span by its route, and the database queries (asyncpg) and outside calls (httpx, requests) are steps inside it; log lines carry `trace_id` and open the trace in Grafana). It is on when the server `.env` has `OTEL_EXPORTER_OTLP_ENDPOINT=http://tempo:4318` (empty elsewhere, so tests and laptops send nothing). Tempo's span metrics give per-route calls, errors and time in Prometheus (`traces_spanmetrics_*`; Grafana Requests).

## Slow database queries

Slow database queries come from `pg_stat_statements` (loaded by the `postgresdb` command; once per database as admin: `CREATE EXTENSION pg_stat_statements` and `GRANT pg_read_all_stats TO mundiuser`, without which postgres-exporter v0.15 gets duplicate `queryid="unknown"` series for other roles' queries and its whole scrape fails).

## Browser errors and ratings

Errors in people's browsers (`frontendts/src/lib/browserErrors.ts` → `/api/client-error`, logger `src.browser_errors`) and people's 👍/👎 on Sage's answers (`src/services/sage_answer_ratings.py`, shown with the turn that wrote each answer) are on the Ingabe Health page with alarms.
