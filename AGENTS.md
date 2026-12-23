# AGENTS.md

Guidance for every coding agent working in this repository (Claude Code, Codex, others). This file is the single source: `CLAUDE.md` only imports it (`@AGENTS.md`), and `scripts/check_standards.py` fails if guidance is duplicated there. Edit this file, never a copy.

## Coding standards (read first)

`CODING_STANDARDS.md` is the single source of rules for how code is written in this repo: layers, design principles, hard invariants H1–H3, and the Lessons log. It overrides any conflicting habit or older note in this file. Do not copy its rules here or into prompts — point to it.

- Gate: `python scripts/check_standards.py` (CI job `standards` in `lint.yml`, and a Stop hook in `.claude/settings.json`). New violations fail; fixed debt must be deleted from `scripts/standards_baseline.json` in the same commit; never use `--write-baseline` to admit new debt.
- After any real mistake, run the `standards-retro` skill (`.claude/skills/standards-retro/SKILL.md`) to log the lesson and gate it where possible.

## Harness Discipline

- Keep agent instructions as pointers, not long prompt dumps.
- When a repeated Sage/Codex workflow appears, read `.claude/skills/sage-harness-upgrade/SKILL.md`.
- Push judgment into skills, execution into deterministic tools/tests/telemetry, and user-facing Sage language into outcomes plus evidence.

## Where Ingabe runs

- Development runs on the Mac, on the local Docker Compose stack.
- Partners use the live site, https://gis.nozalabs.rw, which runs `main` on a rented server ("the server" in this file). Merged work that passes its tests is deployed there as part of the same job, without waiting for Roger's yes, unless it can't run there or brings a problem; then say what the problem is (Roger, 2026-11-14 and 2026-12-22).
- Code reaches the server only through `main` on GitHub. Never copy code files onto it: on 2026-05-13 a copied file took the site down.
- Deleting or pruning anything on the server (data, files, volumes, images) needs Roger's yes each time: partners are using it, and a deletion can't be undone. So does restarting, re-running a job, editing `.env` or silencing an alarm, unless it is a step of a deploy.
- `scripts/deploy.sh` is the canonical local build/start/verification command. `scripts/deploy.sh --check-only` verifies the running stack without rebuilding it.
- The packaged local application is `http://localhost:8000`; Vite development is `http://localhost:5173` when started separately from `frontendts`.
- A geospatial workflow is not complete when an algorithm returns. It is complete only after source resolution, data-shape inspection, deterministic planning, execution, output validation, artifact persistence, local delivery verification, and an evidence-backed response.

## What is Mundi.ai

AI-native web GIS by Ingabe, credited to Roger. Supports vector, raster, and point cloud data. Connects to PostGIS databases and uses LLMs (OpenAI function calling) to invoke geoprocessing algorithms and edit symbology.

**Multi-partner platform.** Mundi.ai serves N partner organizations (BK Insurance is the first active pilot). Every architecture decision must pass the "what if Partner #2 shows up next month" test. Per-partner isolation via WorkOS organization + Postgres RLS on `app.partner_id` GUC. Sage's identity stays "Sage" to every partner; per-partner skills/prompts/context are composed on top of a base persona.

## Runtime reality (verified 2026-07-11; roles, fallbacks and embeddings re-verified 2026-10-03; deploy steps as of 2026-12-19)

- **Runtime**: two copies, each with its own data. On the Mac, build and verify with `scripts/deploy.sh`; the application is served at `http://localhost:8000`. On the server, a deploy is: merge on GitHub, fast-forward the server's checkout to `origin/main`, rebuild the app image if the frontend, `requirements.txt` or a Dockerfile changed, recreate the services the change touches, then check the site. Always pass both Compose files, `docker-compose.yml` and `compose.server.yml` (kept only on the server): without the second, Docker opens MinIO, rasterd and Grafana to the internet.
- **Sage LLM**: openai SDK 2.36 → an OpenAI-compatible endpoint. **Since 2026-10-10 the Mac and the server use Claude through Anthropic's OpenAI-compatible endpoint (`https://api.anthropic.com/v1/`)**: `claude-haiku-5-5` for small talk, search rewording, the drone cards and farm documents (`DRONE_VISION_MODEL`, `src/services/drone_vision.py`), and for Sage on the Mac; on the server Sage runs on `claude-opus-5-6` since 2026-12-22 (Roger's decision after comparing it with `claude-opus-5-5`, which ran there from 2026-12-19; about $0.19 a question). The endpoint refuses requests that other providers take: `src/_test_anthropic_api.py` refuses the same ones, so test what we send to Claude against it. Claude calls are priced from their tokens (`src/services/llm_cache.py`). Before that (2026-10-06 to 2026-10-10, still the code's default): OpenRouter (`https://openrouter.ai/api/v1`) → `openai/gpt-6-luna` (Roger's decision: paid OpenRouter credits, $0.10 per million input tokens and $0.50 per million output; it reads images, calls tools and returns strict JSON). No fallback model is configured. FastSAM stays the mask engine. The model before Luna, `nvidia/nemotron-3-super-120b-a12b:free`, needs no credits (20 requests/minute, 1,000/day) and is the way back if paid credits run out. The abdication guard (`SAGE_ABDICATION_GUARD=1`) was measured with Luna: routing eval 78.1% → 81.7% (+3.6 pp, CI −0.4..+7.7), prose-instead-of-tool 14.4% → 2.8%, NDVI 40% → 81%, but unsupported requests 71% → 49%. With Haiku (`claude-haiku-5-5`, guard on, the server's switches, main 43999575, 2026-11-19, 3 repeats, 1,035 model calls, no errored case) the routing eval's first baseline is 87.7% (291/332, 95% interval 83.7-90.8): right first tool with valid arguments 89.3% (233/261), plain words when no tool fits 81.7% (58/71), chains finished 88.2% (30/34), wrong tool 9.2%, prose-instead-of-tool 1.5%; weakest are saving a note (7/11: `search_brain` called to write one), styling a layer (map_ops 9/14), unsupported requests (31/42) and farm questions in a Telecom project (0/2). It is a first measurement on a larger corpus than Luna's, not a comparison with it; 12 cases were unstable across their repeats. Current baseline (main 0af6ac36, same day and settings, no errored case): 93.1% (309/332, 95% interval 89.8-95.3): right first tool with valid arguments 96.2% (250/260), plain words when no tool fits 81.9% (59/72), chains finished 91.7% (44/48), wrong tool 2.7%, prose-instead-of-tool 1.2%; 11 cases unstable. On the 327 cases whose wording did not change it is 89.0% → 93.0% (+4.0 pp, 95% interval +0.6 to +7.9; 16 fixed, 3 broke: `p-flood-3`, `obs-coord-03`, `obs-weather-01`). Most of that gain is the score, not Sage: a place lookup or `describe_user_raster` before the expected tool now counts as right when the tool follows within 3 steps (about 12 cases), and 4 cases were corrected; Sage itself changed for saving a note (now 11/11) and for comparing two flights with `compare_rasters`. Weakest now: requests that fit no tool (unsupported 31/42, decline 0/2) and coordinates (2/4). The guard on against the guard off was not measured with Haiku. These runs had a guard the live app did not: Anthropic refused the live retry until it and the eval's were made one (`guard_request`, 2026-12-22). None of this was measured with Opus.
- **Turn loop**: every Sage turn runs on the app's own loop, `process_chat_interaction_task` in `src/routes/message_routes.py`, with the request built in `src/dependencies/sage_turn_request.py`. The deterministic administrative, raster-object (FastSAM), raster-context and raster-fact routes (`_run_first_fast_path`) answer first.
- **Removed runtimes**: Hermes Agent (`MUNDI_USE_HERMES`, `hermes_integration/`, the `/internal/tool-call` callback) was removed on 2026-10-12; it was off in production and on the Mac at removal (switched on only for local validation runs). Messaging channels (WhatsApp/Telegram senders, inbound `/internal/inbox`, alert cron, `render_map_snapshot`) were removed on 2026-10-02; Sage runs in the web app only.
- **DB roles**: `mundiuser` (app, `rolsuper=False`, `rolbypassrls=False`); RLS is FULLY ENFORCED on brain/maps/layers tables since ~Apr 22, 2026. `mundi_admin` is a superuser for maintenance, reachable only over the container's local socket (`docker exec -u postgres mundiai-postgresdb-1 psql -U mundi_admin -d mundidb`). Check query plans and timings as `mundiuser`: RLS changes them (CODING_STANDARDS.md Lessons log).
- **PostHog observability**: traces exist for `$ai_generation` events. Current p50 latency ~26s, p95 ~60s. Input tokens 124k-136k/turn (system prompt + tools dominates). 0 errors over the last 7 days. `traceName` / `partner_id` not yet attached to traces — observability work pending.

## Build & Run Commands

### Docker (primary development method)
```bash
docker compose up                              # Start all services (app, postgres+pgvector, redis, minio, rasterd, dagster-daemon, monitoring)
docker compose build                           # Rebuild images
docker compose run -e POSTGRES_DB=mundidb_pytest_x app pytest -xvs -n auto  # Run all tests in Docker, on a copy (conftest refuses mundidb)
```

### Dep upgrades — Dockerfile installs from requirements.txt, NOT pyproject.toml

When bumping any Python dep, you MUST update `requirements.txt` (the actual install source for the image). Bumping `pyproject.toml` + `uv.lock` alone does not change what's in the running container. Audit transitive deps too: `openai==2.36.0` needs `typing-extensions>=4.14` and `jiter>=0.10.0`, not the older pins. Memory `feedback_dockerfile_uses_requirements_txt` has the full story.

### Python Backend
```bash
python scripts/check_types.py                  # Type checking: what your change adds to origin/main (plain `basedpyright` lists the old errors too)
ruff check .                                   # Linting
pytest -xvs -n auto                            # Run all tests (parallel)
pytest -xvs src/routes/test_postgres_routes.py  # Single test file
pytest -xvs -k "test_name"                     # Single test by name
alembic upgrade head                           # Run migrations
alembic revision -m "description"              # Create migration
```

### Test isolation under pytest-xdist

Every shared identifier in tests that touch postgres must be namespaced per worker with `RUN_TAG = uuid.uuid4().hex[:8]` (module-level). Hardcoded slugs collide across workers on the shared DB. Pattern used in `tests/brain/test_partner_isolation.py`. See `feedback_xdist_run_tag_pattern` memory.

### Frontend (frontendts/)
```bash
npm run dev                                    # Vite dev server
npm run build                                  # Production build (tsc + vite)
npm run lint                                   # Biome linter
npm run watch                                  # Watch mode (tsc + vite)
```

## Architecture

### Backend: FastAPI + async PostgreSQL
- **Entry point**: `src/wsgi.py` — FastAPI app with lifespan that auto-runs Alembic migrations on startup
- **Routes** (`src/routes/`): API endpoints mounted under `/api`. The largest are `postgres_routes.py` (map/layer CRUD) and `message_routes.py` (LLM chat streaming)
- **Dependencies** (`src/dependencies/`): FastAPI dependency injection modules for auth, DB pools, LLM clients, map state, PostGIS connections, session management
- **Database** (`src/database/`): SQLAlchemy 2.0 async with asyncpg driver. Connection pool min=1, max=10 with per-request exclusive connections
- **Models**: 8+ tables — projects, maps, layers, styles, conversations, chat messages. Maps use a DAG structure (`parent_map_id`) for version lineage

### Frontend: React + TypeScript + MapLibre GL
- **Location**: `frontendts/`
- **Stack**: React 18, Vite, Tailwind CSS 4, Radix UI + shadcn/ui, TanStack Query, MapLibre GL + deck.gl for 3D visualization
- **Linter**: Biome (configured in `biome.json`)
- **Built SPA** served by FastAPI at `/` with catchall routing for client-side routes
- **Sage's side of the drawer** (`VersionVisualization.tsx`, the box in `MapLibreMap.tsx`, `SageLive` in `SageReply.tsx`) reads as one conversation, the way chat apps do (Roger, 2026-11-23: people could not work out how to use Sage, and too much asked for the eye at once; before, the question box was on top, the last answer stood in a card of its own and again in the chat below it, and three rows of buttons did overlapping things). With no chat open: three questions to start from (`lib/sageStarters.ts`, by industry and whether a photo is on the map) and the recent chats; a search shows only past 6 chats. With a chat open: the messages, newest at the end; a question is shown the moment it is sent; what Sage is doing is one line at the end; the answer is on the screen once, with its sources as chips and "Was this answer right?" under the last one; a turn taller than the column opens at its question, so a long answer is read from its first line. The question box is the last thing in the column, with one button that sends and, while Sage works, stops. A step Sage took is read in plain words (`TC_TAGLINE_MAP` in `src/models/messages.py`, one line for every tool, held by `src/models/test_tool_step_lines.py`), never by its tool's name. Each starter question is a case of the routing test word for word (`evals/sage_routing/cases/starters.jsonl`, held by `src/dependencies/test_sage_starters.py`): 9 of 9 right on 2026-11-23 (3 repeats, $0.07); reword one only together with its case, and run the cases. The old placing (`?drawer=0`) keeps the answer card over the map and is unchanged.

### AI/LLM Integration
- OpenAI function calling with tools defined in `src/geoprocessing/tools.json`
- `src/dependencies/chat_completions.py` and `src/dependencies/pydantic_tools.py` wire up tool dispatch
- `src/tools/` contains Pydantic tool handler modules (SAR, WaPOR, insurance, spectral index, raster interpretation, etc.)
- `src/symbology/llm.py` generates MapLibre styles via LLM
- WebSocket streaming for real-time chat completions and tool execution updates

### Sage Tool Surface
- **Phase 1 raster interpretation** (`src/tools/raster_interpret.py`): mechanical (`describe_user_raster`, `compute_zonal_stats`, `get_value_distribution`, `read_pixel_at`, `find_stress_zones`) + verdicts (`interpret_raster_health`, `compare_rasters`, `evaluate_insurance_trigger`)
- **Farm emissions** (`get_farm_emissions`, `src/services/farm_emissions.py`): EDGAR estimates (European Commission) for farming only, 2018 to 2022, for a district, a province or Rwanda, from `emissions_annual_cache`. The rows were rebuilt on 2026-11-20 by sharing each 0.1 degree square by district outline (`scripts/build_edgar_district_emissions.py`, seed in `alembic/seeds/`, migration `d4a9e2b6c1f3`); the older rows summed the rectangle around each district and counted 100 of 237 squares twice or more. The reader gives each source's total and share so Sage adds nothing itself, and every answer says: estimates, farming only, not the place's total. Checked against EDGAR's own Rwanda table on 2026-11-20: nine gas-source pairs match within 1.2%, rice methane runs about 5% high, and farm carbon dioxide had no national row, so it is removed (migration `e7b3c5d9a2f4`) and never read. Indirect nitrous oxide is not in the rows; the note says so.
- **Satellite view of a drone photo** (`show_plants_and_soil_from_satellite`, `src/services/satellite_view.py`, layers in `satellite_layers.py`): in farm projects a question about the crops on a drone photo is answered from the satellite, not from the photo's colours (Roger, 2026-11-22/23; the fast path swaps away from `create_raster_h3_context_layer`, which stays for other screening). Two saved layers, each with its own switch: NDVI on every 10 m square (each square's newest clear Sentinel-2 look, read back up to 180 days until the photo is covered; haze the scene's cloud map misses is screened by the blue band) and FAO WaPOR soil moisture in 100 m squares for the newest published ten days, placed in the photo centre's own last year. Both are drawn as H3 hexagons in up to three sizes that take over from one another as the map is zoomed in (Roger, 2026-11-23: the first drawing, 10 m squares under outlined 100 m squares, could not be read); none is finer than the data, hexagons are cut to the photo's frame, an older look is drawn in grey (in colour a month-old look read as a sick crop beside the fresh part), and soil moisture is a fine outline in one ink with a small figure and nothing filled, so the plants show through and a tap inside reaches the plants hexagon (Roger, 2026-11-23, on rims 4.5 pixels wide in five blues with bold black figures, and a legend of two lists of thirteen swatches: immature; everything must be professional and minimal, and say what it has to say in a creative way. Across one photo soil moisture spans a point or two of its bands, so the blues said nothing the figure did not). The map's key (`MapLegends.tsx`) is one quiet card with a block for each layer, and a block can be more than a list of colours (`plants_legend`, `soil_legend`): the plants' is one strip of the shades with the photo's own middle square marked on it, soil moisture's is one figure with a gauge of where the photo's readings sit in the range of the year before; both say the sentences' own numbers (`middle_ndvi`, `soil_spread`, `soil_year_place`). A layer that only lists colours keeps a short list. On a phone the key waits behind a "Legend" button. Layers drawn the old way stay as they were until the photo is asked about again (`DRAWING` is part of each layer's stamp). The same evening, for the same reason: what is tapped on the map opens one quiet card (`FeaturePanel.tsx`), not a table headed "Attribute | Value": a hexagon of the satellite view leads with its reading (`featureReading`: the figure, what it means, the day it is for) and keeps the rest small under it, anything else is a short list; the close-look marks (`CloseLookBubbles.tsx`, styles in `index.css`) are small numbered dots whose picture shows while a pointer rests on them and in the card a tap opens (they were round pictures 46 px wide, each with a badge and a tail, and hid the ground they were pinned to); and Sage's answer for the satellite view (`tools/satellite_view.reply`) is one bold line that says the finding, three short points (plants, soil moisture, what to read with care) and the sources, about half the words of the first answer, which said every sentence the view holds. The points are the view's own numbers in one line each (`plants_facts`/`soil_facts` "short") and its own cautions ("care": ground no pass saw, a look weeks older or newer, haze, and that soil moisture is the season's level); every sentence is still said by the satellite question card. The map's click handler keeps only what is drawn at its zoom (`drawnAtZoom`): MapLibre also answers a tap with layers outside their zoom range. The sentences (`satellite_view.words`) are measured facts; "together" is said only when greenness has a direction and the soil a place in its year. What was measured first, and what was not (WaPOR follows seasons but failed the rain test; the haze rule was judged by eye at one place), is in the module's docstring. A first view took 30 s to 2 minutes in the local containers (2026-11-23: the search for passes 8 s, their cloud maps 5 to 10 s, their bands 17 s, soil moisture 22 s the first time, our own maths under 0.3 s; not yet timed on the server) and a repeat ask under half a second. So views are made ahead: each night at midnight UTC the pipelines' `nightly_satellite_views` goes through the drone photos on maps of farm projects (`src/services/satellite_ahead.py`) and `satellite_view.refresh` keeps a fresh view of each, reading the satellites again only when one search shows a pass newer than the kept view knew of, and soil moisture only when FAO can hold something newer. A view is used for 26 hours (memory and `SATELLITE_VIEW_CACHE_DIR`), to the next night's run and a little over; the app drops its copy in memory when the night has written a newer file. A photo the night has not reached is still started in the background when its question cards are opened (`_warm_satellite_view`; a view with a part missing fails that job, and the deck leaves a failed making alone for 15 minutes so that its 15-second refresh cannot read the satellites over and over). The night draws nothing and touches no map. **One body (2026-11-23):** the same kept view is read by three more surfaces, none of which reads a satellite (`satellite_view.ready`): the question card `satellite` ("How are my plants and the soil doing, seen from the satellite?", `drone_cards._satellite`) says `satellite_view.words`' own sentences, and its first question for Sage, "Show it on the map", is worded so the fast path puts the two layers on the map with no model (naming NDVI in it would send it to the model; a test holds the wording); each field's facts (`field_facts.FieldFacts.satellite_said`, `satellite_note`) carry the field's own NDVI, the middle of the 10 m squares lying wholly inside its outline on the one day most of them were seen, said only when there are at least 4 (`FIELD_SQUARES`; a square on the edge takes in the neighbours), with the soil moisture of the 100 m square under the field's middle said as the season's level; the field panel shows those sentences and Sage's `get_drone_photo_findings` gives `from_satellite` per field. The pass search is one plain HTTP request (`STACService(use_pystac=False)`): about 1 s against about 4.5 s through the catalogue client, with the same passes, days and addresses (measured three times on the Cyampirita box, 2026-11-23). Tested the same day with bars written first (`reports/satellite_open_items_PREREG_2026-11-23.md`): at 11 other farming places (boxes of 108 ha, three also at 9 ha, both satellite zones) a whole view was made every time, every square had a clear look, the kept NDVI equalled a separate read of the same files on every square, and the hexagons covered the box; a first view took 85 s to 4 minutes there in the local container (11 to 74 s for the small boxes). At 5 of those 11 places the main look was the older one and a newer look covered 6% to 40% of the box in the same colours, so the sentences now say so (`parts["newer"]`). How to draw it was decided the same evening (Roger: work on it): one moment is in colour, the day most of the photo was seen with looks within two weeks of it, and a look two weeks or more from it is grey whichever side it lies on, with the legend's note saying which ("an older look", "a newer look", "seen on another day"), the hexagon's note and a field's own figure saying it too. The day in colour stays the one most of the photo shares and is not swapped for the newest: the coloured part is then never less than the largest day's share (45% to 97% at the 11 places, read from their "Seen" sentences) and no share of the photo decides by a point or two which day is the picture. The cost: where clouds let the newest pass see only a part (5% to 40% of the box at 7 of the 11 places), that fresher part is the grey one. Not seen by eye on a real photo: Cyampirita, the one photo there is, has only an older look. On the Cyampirita photo 87 of 445 plots hold 4 whole squares and get an NDVI of their own, 46% of the plots' land (196 hold none): the first rule tried, a square's middle 7 m inside the line, failed its own test by dropping squares that lie wholly inside along a straight edge, and was replaced by exact geometry (`_whole_squares`). Through the model with no shortcut (`--model-only`, 30 drone and satellite cases, 3 repeats, $0.32): the six satellite questions 6 of 6, the 22 drone, weather and history questions 21 of 22 with none sent to the satellite view by mistake; `p-grvi-2` and `p-grvi-3` (greenness of an orthophoto) went to `describe_user_raster` first. The full routing eval was then rerun on this branch (9a45d7dc, 2026-11-23, the baseline's settings, 3 repeats, 1,116 model calls, $3.64, no errored case), with bars written first (`reports/sage_full_routing_PREREG_2026-11-23.md`): 97.4% (332/341, 95% interval 95.1-98.6), right first tool with valid arguments 96.7% (263/272), plain words when no tool fits 100% (69/69), chains finished 93.8% (45/48), 8 cases unstable, drone and satellite cases 27 of 28 (`ds-03` reads the photo's findings where it should count the plot). On the 316 cases unchanged since the baseline run it is 97.2% → 97.5% (+0.3 pp, 95% interval -1.0 to +1.7; 3 fixed, 2 broke on 2 of 3 tries: `mt-capabilities-then-ask`, `obs-weather-03`): the satellite work did not change Sage's routing. The rise in the headline figure since the baseline (93.1%) is 16 corrected cases and 9 new ones, not Sage. Weakest: coordinates (2/4).
- **Insurance intelligence** (`src/services/insurance_engine.py`): location-based agricultural reports combining CHIRPS rainfall, the Digital Earth Africa monthly NDVI anomaly, WaPOR ET and soil moisture across Rwanda's Season A/B/C calendar

### Storage & Services
- **PostgreSQL 15 + pgvector 0.8.2**: App metadata, PostGIS spatial data, brain page embeddings (768-dim from Ollama nomic-embed-text)
- **MinIO/S3**: File storage for layers (FlatGeoBuf, GeoJSON, LAZ, GeoTIFF)
- **Cloudflare R2** (optional, when 4 R2_* env vars set): transit upload layer for fast uploads from Africa edges; background worker pulls R2 → MinIO. 1-day lifecycle delete on R2 bucket.
- **Redis**: Caching layer
- **Ollama**: Local LLM runtime for Gemma 4 12B QAT and nomic-embed-text Brain embeddings. Hosted Sage runs on Claude (Sage LLM, above); local Sage defaults to `ollama:gemma4:12b-it-qat`. Keep strict tool schemas enabled for OpenAI/Gemma/Ollama/Nemotron so required tool fields are not silently dropped.
- **Life-Harness runtime guard** (`src/services/life_harness.py` + `external/life-harness` submodule): production adaptation of the pinned upstream Life-Harness benchmark. Adds H2 required-argument validation, H3 tool-contract hints, H4 repeated-call blocking, and H5 task-relevant agriculture procedure retrieval around the frozen brain model.
- **Monitoring** (`monitoring/`): Prometheus (`:9090`, 30 days) and Grafana (`:3000`; on the server at https://grafana.nozalabs.rw behind Cloudflare Access: one-time email code for allowed people, the tunnel rejects requests without a valid Access token, and Grafana signs that person in from Cloudflare's signed pass (GF_AUTH_JWT_*), so no second password; set up by `scripts/cloudflare_grafana_access.py`) with one dashboard per area (Ingabe Health, App, Sage, AI model, Dagster, Database and backups, Server, Logs). Sources: the app's internal `/metrics` (requests, plus Sage turn/tool/model counters from `src/dependencies/health_metrics.py`; refused when a request came through a public proxy), `postgres-exporter` (`pg_up`, `pipeline_cache_age_seconds`), `postgres-exporter-dagster` (failed jobs, stuck runs, daemon heartbeat), `blackbox-exporter` (the public address from outside), `node-exporter` (memory, disk, and the nightly backup's result from `scripts/backup.sh`), and Loki + Alloy (every container's logs, 14 days). Cloudflare watches from outside: if the server's tunnel goes down it emails Roger and pushes to the same ntfy channel (`scripts/cloudflare_tunnel_alert.py`), so a dead server is still reported. Everything is watched and reported in the order problems are traced, bottom up: 1 server (Contabo: disk, memory, CPU, steal, reboots, clock, with forecasts such as "disk full within 7 days"), 2 containers (`scripts/container_watch.py` reads Docker: missing or stopped, restarting, near memory limit, out-of-memory; cAdvisor sees nothing on Docker 29), 3 data stores (Postgres, Redis, MinIO), 4 public access (site, certificate, domain), 5 app features (Sage, AI model, maps, component checks), 6 data jobs (Dagster, freshness), 7 outside data, 8 backups, 9 monitoring itself (Prometheus, Grafana, Loki, Alloy, Alertmanager, notifier); the morning message, the Health page and the Grafana overview all use these steps. Alarms reach Roger's phone from the server: Prometheus → Alertmanager (`monitoring/alertmanager.yml`) → `scripts/alert_notifier.py` → ntfy (private channel `NTFY_TOPIC` in `.env`), in plain words with what it means and where to look, when fixed too, plus a morning check-in at 08:00 Kigali (a missing morning message means the alarm path itself is down). Every alert in `monitoring/alerts.yml` has an `area` label and a `where` annotation; test them with `promtool test rules monitoring/alerts_test.yml`. Component self-tests (`src/dependencies/component_checks.py`) ask PostGIS, GeoPandas, Redis, MinIO, GDAL, rasterio+COG, rasterd, the map tile route, DuckDB+GeoParquet, Dask, Ollama, the AI model, WorkOS and the outside feeds (Digital Earth Africa, Planetary Computer, Earth Search, CHIRPS, Open-Meteo, WaPOR) to do their job with a known answer (details at `/internal/component-checks`, internal only), and browsers report MapLibre/deck.gl health to `/api/client-health`. Claude Code reads the same data through the Grafana MCP server. Every request is traced (Tempo, `monitoring/tempo.yml`, 7 days; `TraceRequestMiddleware` in `src/wsgi.py` names each span by its route, and the database queries (asyncpg) and outside calls (httpx, requests) are steps inside it; log lines carry `trace_id` and open the trace in Grafana). It is on when the server `.env` has `OTEL_EXPORTER_OTLP_ENDPOINT=http://tempo:4318` (empty elsewhere, so tests and laptops send nothing). Tempo's span metrics give per-route calls, errors and time in Prometheus (`traces_spanmetrics_*`; Grafana Requests). Slow database queries come from `pg_stat_statements` (loaded by the `postgresdb` command; once per database as admin: `CREATE EXTENSION pg_stat_statements` and `GRANT pg_read_all_stats TO mundiuser`, without which postgres-exporter v0.15 gets duplicate `queryid="unknown"` series for other roles' queries and its whole scrape fails). Errors in people's browsers (`frontendts/src/lib/browserErrors.ts` → `/api/client-error`, logger `src.browser_errors`) and people's 👍/👎 on Sage's answers (`src/services/sage_answer_ratings.py`, shown with the turn that wrote each answer) are on the Ingabe Health page with alarms.

### GIS Toolchain (built in Dockerfile)
- GDAL 3.11.3, Tippecanoe (vector tiles), PMTiles CLI, LAStools (point clouds), MapLibre GL Style Spec validator

## Testing

- **Framework**: pytest with pytest-asyncio (async mode: auto) and pytest-xdist (parallel)
- **Timeout**: 30 seconds per test
- **Markers**: `s3`, `postgres`, `anyio`, `asyncio`
- **Fixtures** in `conftest.py`: `client` (async httpx), `auth_client` (requires `MUNDI_AUTH_MODE=edit`), `test_map_with_vector_layers` (pre-populated Barcelona/Idaho layers)
- **Test data**: `test_fixtures/` contains FlatGeoBuf, GeoJSON, and reference images
- Tests live alongside source in `src/` (pattern: `test_*.py`)
- **Browser tests** (`frontendts/e2e/`, Playwright): before committing a change a person could see, run the `verify` skill (`.claude/skills/verify/SKILL.md`). `scripts/e2e_app.sh up` starts a no-sign-in copy of the app on `:8011` with its own database and seeds a test farm (`scripts/e2e_seed.py`); `scripts/e2e_app.sh test` runs the tests against it. The app on `:8000` cannot be used: its sign-in is fixed at build time and it reads `mundidb`.

## CI/CD

- **cicd.yml**: Docker build via Depot → run tests → push to GCP Artifact Registry
- **lint.yml**: coding-standards gate (`standards` job, see `CODING_STANDARDS.md`) + Ruff + basedpyright (`scripts/check_types.py`: a change may add no type error to product code) + Biome (runs on push to main and PRs)

## Key Environment Variables

| Variable | Purpose |
|----------|---------|
| `AUTH_PROVIDER` | `workos` turns on WorkOS sign-in (needs `WORKOS_API_KEY`, `WORKOS_CLIENT_ID`, `WORKOS_COOKIE_PASSWORD`); see `src/services/workos_auth.py` |
| `WORKOS_SELF_SIGN_UP` | Empty/`0` (default): Ingabe is invite-only (match the WorkOS dashboard's "Sign up" switch), so `/auth/login?screen_hint=sign-up` and the app's `/sign-up` lead to `/request-access`. `1`: sign-up links go to WorkOS' sign-up page. Requests, and WorkOS' refused sign-ups and waitlist entries (read every 5 minutes), reach staff by phone and are approved or declined on the Companies page (`src/services/access_requests.py`). |
| `NTFY_TOPIC` / `NTFY_URL` / `PUBLIC_APP_URL` | The app's own phone pushes to staff (`src/services/phone_push.py`): the same private ntfy channel as the alarms; `PUBLIC_APP_URL` (e.g. `https://gis.nozalabs.rw`) makes a push open the page it names. Tests drop `NTFY_TOPIC` (conftest). |
| Sign-in step (no setting) | `/auth/login` sends a browser that has never signed in (no `ingabe_signed_in_before` cookie, no session) to the app's `/sign-in` first: WorkOS emails codes only to invited addresses and its page does not say so, so people who were not invited waited for a code (2026-11-07). The step says so, in English or French (`lang=en|fr` is passed through), and offers Request access; its button returns with `confirmed=1`, as do the invitation callback and the sign-in retry links. Company switches (`organization_id`) and sign-ups skip it. It says nothing about any address. |
| `MUNDI_AUTH_MODE` | `edit` or `view_only`: the legacy single-user mode used when no sign-in provider is set |
| `S3_*` | S3/MinIO connection (ACCESS_KEY_ID, SECRET_ACCESS_KEY, ENDPOINT_URL, BUCKET, DEFAULT_REGION) |
| `POSTGRES_*` | Database connection (HOST, PORT, DB, USER, PASSWORD) |
| `REDIS_HOST/PORT` | Redis cache |
| `OPENAI_API_KEY` | LLM provider key (used as bearer for `OPENAI_BASE_URL`). Since 2026-10-10 an Anthropic API key (an OpenRouter key, `sk-or-v1-…`, before). Rotate it in the provider's console, update the local `.env`, then recreate the app (`docker compose up -d --no-deps --force-recreate app`). |
| `OPENAI_BASE_URL` | LLM endpoint. **Mac and server since 2026-10-10: `https://api.anthropic.com/v1/`** (OpenRouter, `https://openrouter.ai/api/v1`, before). |
| `OPENAI_MODEL` | Primary chat model. **Server since 2026-12-22: `claude-opus-5-6`; Mac since 2026-10-10: `claude-haiku-5-5`** (`openai/gpt-6-luna` on paid OpenRouter credits before; `nvidia/nemotron-3-super-120b-a12b:free` is the no-cost way back). Local Docker/offline default can use `ollama:gemma4:12b-it-qat`. A new Claude model first needs its price (`src/services/llm_cache.py`), its name and, if it takes no forced tool call, a place in `_NO_FORCED_TOOL_CALL` (both `src/llm_defaults.py`). Reasoning tokens count toward `max_tokens`: give even a short answer 400 (Luna gave no chat title at 20; Haiku 5.5 has used 242 to reword a search). |
| `DRONE_VISION_MODEL` | Vision model that looks at each drone plot for the cards and reads farm documents (code default `openai/gpt-6-luna`; the Mac and server set `claude-haiku-5-5` since 2026-10-10). The cards name it from this setting (`drone_vision.model_name`; names in `MODEL_NAMES`, `src/llm_defaults.py`). |
| `DRONE_VISION_SURVEY` | Off by default since 2026-10-12 (Roger: a model must not judge pixels; Haiku said yes to 289 of 290 weed candidates). `1`: the vision model looks at each plot twice for the cards (two paid calls a plot; 445 plots on Cyampirita). `0` (default): no plot is looked at and no paid call is made (`drone_vision.survey_enabled`); each plot's crop then comes from its DINOv2 fingerprint call and the field checks alone, and the stage, weeds and problems cards say "Can't tell yet from this photo". Until fingerprints are kept, the crop card names the checked plots only and shows the fingerprint job's progress, or says it failed (`Here.fingerprint_job`). A survey already kept is not read while off. |
| `DRONE_VISION_REQUESTS_PER_MINUTE` | Spaces the vision model's calls under a free tier's per-minute limit (e.g. 12 for Gemini 3.5 Flash-Lite's 15); unset or 0 for paid models. |
| `CLOSE_LOOK` | Empty or `1` (default): a person can ask for a close look at one photo, a paid call (`src/services/close_look.py`). `0`: it is not offered. |
| `CLOSE_LOOK_MODEL` | The model that takes the close look (empty = `claude-opus-5-5`). A model whose cost nobody can tell (no price in `src/services/llm_cache.py`, and none sent by its provider) switches close looks off: the day's limit could not stop it. |
| `CLOSE_LOOK_DAILY_USD` | The most that close looks may cost in a day, in US dollars (empty = 5). `0`, or a value that is no number (`2,50`), switches them off. |
| `OPENROUTER_FALLBACK_MODELS` | Comma-separated fallback chain, tried on upstream 5xx, payload 400s and a daily-cap 429. `ollama:<tag>` entries route to the local Ollama container. Empty by decision (no paid fallback). |
| `ANSWER_LADDER` | `0` (default): consumers behave as before. `1`: they show answer levels for objects the YOLOE visual-prompt finder found in a picture (count / count after checking / estimate / rough / area / can't tell) from `src/services/answer_levels.py`; rules in `docs/rules/ANSWER_LEVELS_RULES.md`. |
| `EXAMPLE_FINDER` | `0` (default): the example finder's routes (`POST /api/layer/{layer_id}/finder`, `GET /api/layer/{layer_id}/finder/{job_id}`) answer 404, as before. `1`: mark 1-20 objects in a window of a drone orthophoto and YOLOE-11s (visual prompts) finds the rest, as it was measured (`src/services/example_finder.py`; rules in `docs/rules/EXAMPLE_FINDER_RULES.md`): only targets measured on pictures looking straight down, and only marks at least as big as measured (`answer_levels.size_gate`); anything else is a 422 with the reason. Jobs wait in one line for the whole app (10 places, 3 a user: 429 / 503 when full) and one finder process runs at a time (up to 3.3 GB at its peak). The weights come only from object storage (`models/yoloe-11s-seg-8e439445c87338b7.pt`, checked by sha256). |
| `FIELD_TAPS` | `0` (default): the routes under `/api/layer/{layer_id}/field-taps` answer 404. `1`: on a farm project's drone photo (prepared by itself after the upload or when Fields is first opened, one photo at a time in a low-priority process: `src/services/field_prepare.py`, Segment Anything ViT-H's heavy half over a 60 m grid of 120 m windows, 2 MB stored a window; `scripts/prepare_field_taps.py` does the same on another machine), a person taps a field, picks one of up to three outlines, corrects it with up to two more taps and keeps it; the app runs only the light half (one 16 MB ONNX file from object storage, checked by sha256; about 0.5 s for a first tap on the server with cleaning and shaping its three outlines, measured 2026-11-13). Rules and what was measured: `src/services/field_taps.py`, `docs/rules/FIELD_TAPS_RULES.md`. |
| `TOWERS` | `0` (default): nothing of the tower work exists: its routes (`/api/towers/layer/{layer_id}/...`) answer 404 and Sage is offered no tower tool (`industry.SWITCHES`). `1`: in Telecom Towers projects, a person marks dishes, antennas or radio units on a photo inspection's photos, the example finder suggests the rest, the person checks every suggestion, and only then is anything counted ("counted by you"; "at least N" across overlapping photos); the tower cards (owner, technician) and Sage's `get_tower_inspection_findings` / `tower_photos_needing_review` read the same facts (`src/services/tower_inspection.py`, `tower_cards.py`; rules `docs/rules/TOWERS_RULES.md`). Needs `PHOTO_INSPECTIONS`, and `EXAMPLE_FINDER` to find. |
| `FINDER_THREADS` | Torch threads in the example finder's own process (default 4; a whole number of 1 or more, anything else raises). Measured 2026-10-11 in the amd64 image on an M1 Mac with 4 threads, a new process / a warm one: read at 640 px 18 / 5 s, at 1280 px 28-39 / 14-18 s (26 s warm with 1 thread), at 2560 px (radio units) 78-137 / 60-89 s. |
| `MUNDI_AGENT_HARNESS` | Runtime Life-Harness-style guard for Sage tool calls. Enabled by default; set `0`/`false` to disable. |
| `SAGE_TOOL_TIMEOUT_SECONDS` | Longest one tool call may run in the hand-rolled loop (default 120, at least 15). Past it the tool is stopped and the model told to answer with what it has. Blocking work inside a tool must still run off the event loop (`asyncio.to_thread`), or it freezes every request and this limit cannot fire. |
| `PHOTO_INSPECTIONS` | `0` (default) keeps today's uploads. `1`: a ZIP of photos (no shapefile in it), one HEIC, or one JPG/PNG with no map position, uploads as one photo inspection: a vector layer of camera points whose photos open from the feature panel. Rules: `docs/rules/PHOTO_INSPECTIONS_RULES.md`. |
| `GROUND_LOOK` | `0` (default): no close look at phone photos; its routes answer 404. `1`: in farm projects, a person can ask Claude (`CLOSE_LOOK_MODEL`) to look at one photo of a photo inspection that was taken on the ground (no drone height or gimbal angle); the photo panel then shows the crops it names, the cause it is surest of ("Sage thinks") and the signs it saw, for a person to check (measured 2026-12-22 on 130 expert-labelled bean-leaf photos: right on 64 of the 66 sick leaves where it named one; `docs/evidence/ground_look_cause_2026_12_22/results.md`). Rules: `docs/rules/PHOTO_INSPECTIONS_RULES.md`. Needs `PHOTO_INSPECTIONS`. |
| `SATELLITE_VIEW_CACHE_DIR` | Where each drone photo's satellite view (NDVI squares and soil moisture, about 50 KB a photo) is kept for 26 hours, so that a restart does not read the satellites again and the night's run (`nightly_satellite_views`, in the dagster-daemon container, which shares this volume) can make it ahead (default `/tmp/ingabe_cache/satellite_view`, the `ingabe-cache` volume). Files older than 3 days are cleared when a new one is written. |
| `PLACE_READINGS_CACHE_DIR` | Where the soil estimate (iSDAsoil) and the water use (WaPOR) of each photo's place are kept once read, so that the list of answers gives the figures itself (`src/services/place_readings.py`; default `/tmp/ingabe_cache/place_readings`, the `ingabe-cache` volume; under 1 KB a photo). The water is read again after 5 days; delete a file to read both again. |
| `CHIRPS_CACHE_DIR` | Where the Rwanda part of each downloaded CHIRPS day is kept (default `/tmp/ingabe_cache/chirps`, the `ingabe-cache` volume; ~12 KB a day). Delete a file to force a fresh download of that day. |
| `OLLAMA_BASE_URL` | Local Ollama OpenAI-compat endpoint, e.g. `http://ollama:11434/v1` |
| `BRAIN_EMBEDDINGS_PROVIDER` | `ollama` (default, local nomic-embed-text 768-dim) or `openai` |
| `BRAIN_EMBEDDINGS_BASE_URL` | Embeddings endpoint (empty = `OLLAMA_BASE_URL`). On a Mac use `http://host.docker.internal:11434`: the native Ollama has the same `nomic-embed-text` model and answers in ~40 ms vs ~3 s on the CPU-only container. |
| `BRAIN_EMBEDDINGS_API_KEY` | Required when `BRAIN_EMBEDDINGS_PROVIDER=openai`. Distinct from `OPENAI_API_KEY` so Brain auth is isolated from Sage chat auth. |
| `R2_ENDPOINT_URL` / `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` / `R2_BUCKET` | All four required to activate Cloudflare R2 transit upload layer. Without them, uploads go direct to MinIO. |
| `QGIS_PROCESSING_URL` | QGIS service endpoint (the service is not in the compose stack) |
| `POSTGIS_LOCALHOST_POLICY` | `docker_rewrite` or `disallow` |

<!-- gitnexus:start -->
# GitNexus — Code Intelligence

This project is indexed by GitNexus as **ingabe** (13879 symbols, 19534 relationships, 282 execution flows). Use the GitNexus MCP tools to understand code, assess impact, and navigate safely.

> If any GitNexus tool warns the index is stale, run `npx gitnexus analyze` in terminal first.

## Always Do

- **MUST run impact analysis before editing any symbol.** Before modifying a function, class, or method, run `gitnexus_impact({target: "symbolName", direction: "upstream"})` and report the blast radius (direct callers, affected processes, risk level) to the user.
- **MUST run `gitnexus_detect_changes()` before committing** to verify your changes only affect expected symbols and execution flows.
- **MUST warn the user** if impact analysis returns HIGH or CRITICAL risk before proceeding with edits.
- When exploring unfamiliar code, use `gitnexus_query({query: "concept"})` to find execution flows instead of grepping. It returns process-grouped results ranked by relevance.
- When you need full context on a specific symbol — callers, callees, which execution flows it participates in — use `gitnexus_context({name: "symbolName"})`.

## Never Do

- NEVER edit a function, class, or method without first running `gitnexus_impact` on it.
- NEVER ignore HIGH or CRITICAL risk warnings from impact analysis.
- NEVER rename symbols with find-and-replace — use `gitnexus_rename` which understands the call graph.
- NEVER commit changes without running `gitnexus_detect_changes()` to check affected scope.

## Resources

| Resource | Use for |
|----------|---------|
| `gitnexus://repo/ingabe/context` | Codebase overview, check index freshness |
| `gitnexus://repo/ingabe/clusters` | All functional areas |
| `gitnexus://repo/ingabe/processes` | All execution flows |
| `gitnexus://repo/ingabe/process/{name}` | Step-by-step execution trace |

## CLI

| Task | Read this skill file |
|------|---------------------|
| Understand architecture / "How does X work?" | `.claude/skills/gitnexus/gitnexus-exploring/SKILL.md` |
| Blast radius / "What breaks if I change X?" | `.claude/skills/gitnexus/gitnexus-impact-analysis/SKILL.md` |
| Trace bugs / "Why is X failing?" | `.claude/skills/gitnexus/gitnexus-debugging/SKILL.md` |
| Rename / extract / split / refactor | `.claude/skills/gitnexus/gitnexus-refactoring/SKILL.md` |
| Tools, resources, schema reference | `.claude/skills/gitnexus/gitnexus-guide/SKILL.md` |
| Index, status, clean, wiki CLI commands | `.claude/skills/gitnexus/gitnexus-cli/SKILL.md` |
| Repeated Sage workflow, harness, resolver, skill, or cron design | `.claude/skills/sage-harness-upgrade/SKILL.md` |

<!-- gitnexus:end -->

## Skill routing

When the user's request matches an available skill, invoke it via the Skill tool. The
skill has multi-step workflows, checklists, and quality gates that produce better
results than an ad-hoc answer. When in doubt, invoke the skill. A false positive is
cheaper than a false negative.

Key routing rules:
- Product ideas, "is this worth building", brainstorming → invoke /office-hours
- Strategy, scope, "think bigger", "what should we build" → invoke /plan-ceo-review
- Architecture, "does this design make sense" → invoke /plan-eng-review
- Design system, brand, "how should this look" → invoke /design-consultation
- Design review of a plan → invoke /plan-design-review
- Developer experience of a plan → invoke /plan-devex-review
- "Review everything", full review pipeline → invoke /autoplan
- Bugs, errors, "why is this broken", "wtf", "this doesn't work" → invoke /investigate
- An alarm fired (phone push, Health page, Grafana), "is the server OK" → read `.claude/skills/investigate-alarm/SKILL.md`
- Test the site, find bugs, "does this work" → invoke /qa (or /qa-only for report only)
- Code review, check the diff, "look at my changes" → invoke /review
- Visual polish, design audit, "this looks off" → invoke /design-review
- Developer experience audit, try onboarding → invoke /devex-review
- Ship, deploy, create a PR, "send it" → invoke /ship
- Merge + deploy + verify → invoke /land-and-deploy
- Configure deployment → invoke /setup-deploy
- Post-deploy monitoring → invoke /canary
- Update docs after shipping → invoke /document-release
- Weekly retro, "how'd we do" → invoke /retro
- Second opinion, codex review → invoke /codex
- Safety mode, careful mode, lock it down → invoke /careful or /guard
- Restrict edits to a directory → invoke /freeze or /unfreeze
- Upgrade gstack → invoke /gstack-upgrade
- Save progress, "save my work" → invoke /context-save
- Resume, restore, "where was I" → invoke /context-restore
- Security audit, OWASP, "is this secure" → invoke /cso
- Make a PDF, document, publication → invoke /make-pdf
- Launch real browser for QA → invoke /open-gstack-browser
- Import cookies for authenticated testing → invoke /setup-browser-cookies
- Performance regression, page speed, benchmarks → invoke /benchmark
- Review what gstack has learned → invoke /learn
- Repeated Sage workflow, "make this permanent", "we asked twice", "thin harness/fat skills", resolver, skill, or cron design → read `.claude/skills/sage-harness-upgrade/SKILL.md`
- Tune question sensitivity → invoke /plan-tune
- Code quality dashboard → invoke /health

### The everyday loop (use these, not ad-hoc work)

Roger (2026-10-22): the workflow skills were not being used as expected. For every piece of work, run the matching
step and say which one is running:

1. **A bug or "it doesn't work"** → `/investigate` first (root cause from logs and code before any fix).
2. **Before opening any PR** → `/review` on the diff. For a PR over ~300 lines or touching error handling, tests or
   types, also run the `pr-review-toolkit` agents: `silent-failure-hunter` (swallowed errors), `pr-test-analyzer`
   (missing tests), `type-design-analyzer`, `comment-analyzer`, `code-simplifier`, or `/pr-review-toolkit:review-pr`
   for all of them.
3. **Auth, keys, permissions, uploads, anything security-related** → `/cso`. The `security-guidance` plugin also runs
   by itself on every edit and at the end of every turn: treat its findings like a failing test and fix them before
   finishing.
4. **After a deploy** → `/qa` (or `/canary`) on the copy that was deployed (the live site, or `http://localhost:8000` for
   the local stack), and say what was checked.
5. **Type errors** → `pyright-lsp` and `typescript-lsp` give live diagnostics while editing `.py` and `.ts/.tsx`;
   fix what they report before running tests. The build's own checks stay the authority (`basedpyright`,
   `npx tsc -b`).

### Business work (not code)

The `small-business` plugin (Anthropic, knowledge-work-plugins) is installed for the company side. Use it when the
request is about running the business, not the app:

- Proposals, quotes, tenders, RFPs, grants → its `proposal-builder` / `grant-rfp-writer`
- Who owes us money, invoices, cash → `invoice-chase`, `cash-flow-snapshot`
- Finding customers, outreach, call lists → `lead-finder`, `outreach-composer`, `call-list`
- Contracts (tenancy, NDAs, partner agreements) → `contract-review`
- Inbox and weekly brief → `inbox-manager`, `monday-brief`
- First use: say "get me started" (`smb-onboard`).

Its rules still apply on top of ours: nothing is sent, posted or paid without Roger's yes; no invented numbers; no
money-first pitches (lead with facts and the decision, never with prices or revenue); its tax and payroll skills follow US rules, so Rwanda (RRA) figures are
drafts for an accountant. Company facts for pitches (only these, never invented): power-line inspection for STEG
International at Bwishyura, Rubavu and Shango (missing bolts, cracked insulators, loose dampers and spacers,
damaged or missing earthing cables, missing number and danger plates); team of certified drone pilots, AI and
machine-learning engineers, and mechatronics engineers.
