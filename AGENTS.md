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

- **Runtime**: two copies, each with its own data. On the Mac, build and verify with `scripts/deploy.sh`; the application is served at `http://localhost:8000`. On the server, a deploy is: merge on GitHub, fast-forward the server's checkout to `origin/main`, rebuild the app image if the frontend, `requirements.txt` or a Dockerfile changed and the map server's if `services/rasterd` did, recreate the services the change touches, then check the site. **The app is released with `scripts/release.sh`, run from the folder the image was built from**: the new version starts beside the old one and visitors never see an error page (Roger, 2026-12-28; `mundi-front` in `compose.front.yml` holds the app's port). While it runs, both versions use the database, so a migration must leave the old version able to work. Always pass all three Compose files, `docker-compose.yml`, `compose.server.yml` (kept only on the server) and `compose.front.yml`: without the second, Docker opens MinIO, rasterd and Grafana to the internet; without the third, the app asks for a port that is taken and does not start.
- **Sage LLM**: openai SDK 2.36 → an OpenAI-compatible endpoint. **Since 2026-10-10 the Mac and the server use Claude through Anthropic's OpenAI-compatible endpoint (`https://api.anthropic.com/v1/`)**: `claude-haiku-5-5` for small talk, search rewording, the drone cards and farm documents (`DRONE_VISION_MODEL`, `src/services/drone_vision.py`), and for Sage on the Mac; on the server Sage runs on `claude-sonnet-5-6` since 2026-12-23 (Roger's decision; `claude-opus-5-6` the day before). **Sage's chat goes over Anthropic's own Messages API** (`src/services/claude_chat.py`), because only there repeated text costs a twentieth: what comes before `<RuntimeHarness>` in the instructions, and the tools, must stay the same from one question to the next, and nothing already sent may change between two steps of an answer. The log line `llm sage: …` says how much of each prompt was read from the cache; 0 at the second step of an answer means that something broke it. The endpoint refuses requests that other providers take: `src/_test_anthropic_api.py` refuses the same ones, so test what we send to Claude against it. Claude calls are priced from their tokens (`src/services/llm_cache.py`). Before that (2026-10-06 to 2026-10-10, still the code's default): OpenRouter (`https://openrouter.ai/api/v1`) → `openai/gpt-6-luna` (Roger's decision: paid OpenRouter credits, $0.10 per million input tokens and $0.50 per million output; it reads images, calls tools and returns strict JSON). No fallback model is configured. FastSAM stays the mask engine. The model before Luna, `nvidia/nemotron-3-super-120b-a12b:free`, needs no credits (20 requests/minute, 1,000/day) and is the way back if paid credits run out. The abdication guard is on (`SAGE_ABDICATION_GUARD=1`). The routing eval stands at 97.4% (Haiku 5.5, 2026-11-23; not yet measured with Opus): all scores and what they do not show are in `evals/sage_routing/BASELINES.md`.
- **Turn loop**: every Sage turn runs on the app's own loop, `process_chat_interaction_task` in `src/routes/message_routes.py`, with the request built in `src/dependencies/sage_turn_request.py`. The deterministic administrative, raster-object (FastSAM), raster-context and raster-fact routes (`_run_first_fast_path`) answer first.
- **Removed runtimes**: Hermes Agent (`MUNDI_USE_HERMES`, `hermes_integration/`, the `/internal/tool-call` callback) was removed on 2026-10-12; it was off in production and on the Mac at removal (switched on only for local validation runs). Messaging channels (WhatsApp/Telegram senders, inbound `/internal/inbox`, alert cron, `render_map_snapshot`) were removed on 2026-10-02; Sage runs in the web app only.
- **DB roles**: `mundiuser` (app, `rolsuper=False`, `rolbypassrls=False`); RLS is FULLY ENFORCED on brain/maps/layers tables since ~Apr 22, 2026. `mundi_admin` is a superuser for maintenance, reachable only over the container's local socket (`docker exec -u postgres mundiai-postgresdb-1 psql -U mundi_admin -d mundidb`). Check query plans and timings as `mundiuser`: RLS changes them (CODING_STANDARDS.md Lessons log).
- **PostHog**: the app sends its own events through `src/services/posthog_analytics.py`. Sage's turn times, tool calls and model errors are in Grafana (Monitoring, below).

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
- **Database** (`src/database/`): SQLAlchemy 2.0 async with asyncpg driver. Connection pool min=2, max from `DB_POOL_MAX_SIZE` (default 10), with per-request exclusive connections
- **Models**: 8+ tables — projects, maps, layers, styles, conversations, chat messages. Maps use a DAG structure (`parent_map_id`) for version lineage

### Frontend: React + TypeScript + MapLibre GL
- **Location**: `frontendts/`
- **Stack**: React 18, Vite, Tailwind CSS 4, Radix UI + shadcn/ui, TanStack Query, MapLibre GL + deck.gl for 3D visualization
- **Linter**: Biome (configured in `biome.json`)
- **Built SPA** served by FastAPI at `/` with catchall routing for client-side routes
- **Sage's side of the drawer** (`VersionVisualization.tsx`, the box in `MapLibreMap.tsx`, `SageLive` in `SageReply.tsx`) reads as one conversation, the way chat apps do (Roger, 2026-11-23). With no chat open: three questions to start from (`lib/sageStarters.ts`, by industry, whether a photo is on the map, and the parcel or place that is open) and the recent chats; a search shows only past 6 chats. With a chat open: the messages, newest at the end; a question is shown the moment it is sent; while Sage works, one line at the end says only that (`SageWorking`), from the moment a question is sent until her answer stands there and never longer, whatever the line to the server or another chat did meanwhile (`lib/sageLine.ts`); the answer is on the screen once, with its sources as chips and "Was this answer right?" under the last one; a turn taller than the column opens at its question, so a long answer is read from its first line. The question box is the last thing in the column, with one button that sends and, while Sage works, stops; over it stands the parcel or place the question will be about, with its five satellite maps (`LandInChat.tsx`, Roger, 2027-01-02). The steps Sage took are never shown, in any words, and which tools it used does not leave the server (Roger, 2026-12-24; `SanitizedMessage` in `src/models/messages.py`, held by `src/models/test_messages_for_the_browser.py`). What went wrong in the chat is said in a calm box (`TroubleBox`), not in red. Each starter question is a case of the routing test word for word (`evals/sage_routing/cases/starters.jsonl`, held by `src/dependencies/test_sage_starters.py`); reword one only together with its case, and run the cases. The old placing (`?drawer=0`) keeps the answer card over the map.

### AI/LLM Integration
- OpenAI function calling with tools defined in `src/geoprocessing/tools.json`
- `src/dependencies/chat_completions.py` and `src/dependencies/pydantic_tools.py` wire up tool dispatch
- `src/tools/` contains Pydantic tool handler modules (SAR, WaPOR, insurance, spectral index, raster interpretation, etc.)
- `src/symbology/llm.py` generates MapLibre styles via LLM
- WebSocket streaming for real-time chat completions and tool execution updates

### Sage Tool Surface
- **Phase 1 raster interpretation** (`src/tools/raster_interpret.py`): mechanical (`describe_user_raster`, `compute_zonal_stats`, `get_value_distribution`, `read_pixel_at`, `find_stress_zones`) + verdicts (`interpret_raster_health`, `compare_rasters`, `evaluate_insurance_trigger`)
- **Farm emissions** (`get_farm_emissions`, `src/services/farm_emissions.py`): EDGAR estimates (European Commission) for farming only, 2018 to 2022, for a district, a province or Rwanda, from `emissions_annual_cache`. The rows were rebuilt on 2026-11-20 by sharing each 0.1 degree square by district outline (`scripts/build_edgar_district_emissions.py`, seed in `alembic/seeds/`, migration `d4a9e2b6c1f3`); the older rows summed the rectangle around each district and counted 100 of 237 squares twice or more. The reader gives each source's total and share so Sage adds nothing itself, and every answer says: estimates, farming only, not the place's total. Checked against EDGAR's own Rwanda table on 2026-11-20: nine gas-source pairs match within 1.2%, rice methane runs about 5% high, and farm carbon dioxide had no national row, so it is removed (migration `e7b3c5d9a2f4`) and never read. Indirect nitrous oxide is not in the rows; the note says so.
- **Satellite view of a drone photo** (`show_plants_and_soil_from_satellite`, `src/services/satellite_view.py`, layers in `satellite_layers.py`): in farm projects a question about the crops on a drone photo is answered from the satellite, not from the photo's colours (Roger, 2026-11-22/23). It puts one of five maps on the photo, the one the question asks for: plants (NDVI), growth, leaf water, soil moisture (WaPOR) and slope (`src/services/land_maps.py`). The question card, each field's facts, the list of maps and Sage read the same kept readings, so none of them reads a satellite itself. Before you change the drawing, the map key or the sentences, read `docs/rules/SATELLITE_VIEW_RULES.md`: Roger's display decisions and what was tested are there.
- **Insurance intelligence** (`src/services/insurance_engine.py`): location-based agricultural reports combining CHIRPS rainfall, the Digital Earth Africa monthly NDVI anomaly, WaPOR ET and soil moisture across Rwanda's Season A/B/C calendar

### Storage & Services
- **PostgreSQL 15 + pgvector 0.8.2**: App metadata, PostGIS spatial data, brain page embeddings (768-dim from Ollama nomic-embed-text)
- **MinIO/S3**: File storage for layers (FlatGeoBuf, GeoJSON, LAZ, GeoTIFF)
- **Cloudflare R2** (optional, when 4 R2_* env vars set): transit upload layer for fast uploads from Africa edges; background worker pulls R2 → MinIO. 1-day lifecycle delete on R2 bucket.
- **Redis**: Caching layer
- **Ollama**: Local LLM runtime for Gemma 4 12B QAT and nomic-embed-text Brain embeddings. Hosted Sage runs on Claude (Sage LLM, above); local Sage defaults to `ollama:gemma4:12b-it-qat`. Keep strict tool schemas enabled for OpenAI/Gemma/Ollama/Nemotron so required tool fields are not silently dropped.
- **GBrain** (`gbrain` service, `src/services/gbrain.py`): the real program, one pinned release, finds a person's earlier talks with Sage and their notes; our own tables tell the words. Rules and measurements: `docs/rules/SAGE_MEMORY_RULES.md`.
- **Life-Harness runtime guard** (`src/services/life_harness.py` + `external/life-harness` submodule): production adaptation of the pinned upstream Life-Harness benchmark. Adds H2 required-argument validation, H3 tool-contract hints, H4 repeated-call blocking, and H5 task-relevant agriculture procedure retrieval around the frozen brain model.
- **Backups**: `scripts/backup.sh` (container `backup`) every night at 04:00 Kigali, seven days kept, each read back after it is stored. `bash scripts/restore.sh <file.sql.gz> <new database>` brings one back: a plain `psql` leaves tables the app may not read.
- **Monitoring** (`monitoring/`): Prometheus (`:9090`), Grafana (`:3000`; on the server https://grafana.nozalabs.rw behind Cloudflare Access), Loki, Tempo and Alertmanager; alarms reach Roger's phone through ntfy. Everything is watched and reported in the order problems are traced, bottom up: 1 server, 2 containers, 3 data stores, 4 public access, 5 app features, 6 data jobs, 7 outside data, 8 backups, 9 monitoring itself. Every alert in `monitoring/alerts.yml` has an `area` label and a `where` annotation; test them with `promtool test rules monitoring/alerts_test.yml`. When an alarm fires, read `.claude/skills/investigate-alarm/SKILL.md`. How the parts fit together: `monitoring/README.md`.

### GIS Toolchain (built in Dockerfile)
- GDAL 3.11.3, Tippecanoe (vector tiles), PMTiles CLI, LAStools (point clouds), MapLibre GL Style Spec validator

## Testing

- **Framework**: pytest with pytest-asyncio (async mode: auto) and pytest-xdist (parallel)
- **Timeout**: 60 seconds per test (`pytest.ini`); heavy chat tests set `@pytest.mark.timeout(120)`
- **Markers**: `s3`, `postgres`, `anyio`, `asyncio`
- **Fixtures** in `conftest.py`: `client` (async httpx), `auth_client` (requires `MUNDI_AUTH_MODE=edit`), `test_map_with_vector_layers` (pre-populated Barcelona/Idaho layers)
- **Test data**: `test_fixtures/` contains FlatGeoBuf, GeoJSON, and reference images
- Tests live in `src/` beside the code they test, and in `tests/` (pattern: `test_*.py`)
- **Browser tests** (`frontendts/e2e/`, Playwright): before committing a change a person could see, run the `verify-app` skill (`.claude/skills/verify-app/SKILL.md`). `scripts/e2e_app.sh up` starts a no-sign-in copy of the app on `:8011` with its own database and seeds a test farm (`scripts/e2e_seed.py`); `scripts/e2e_app.sh test` runs the tests against it. The app on `:8000` cannot be used: its sign-in is fixed at build time and it reads `mundidb`.

## CI/CD

- **cicd.yml**: on pull requests and pushes to main, builds the image with `docker compose build`, then runs the tests and the browser smoke tests. It pushes no image and deploys nothing. The base image goes to ghcr.io through `build-base-image.yml`
- **lint.yml**: coding-standards gate (`standards` job, see `CODING_STANDARDS.md`) + Ruff + basedpyright (`scripts/check_types.py`: a change may add no type error to product code) + Biome (runs on push to main and PRs)

## Settings and switches

`docs/SETTINGS.md` lists every environment variable with its default and what was measured. Read it before you add, change or rely on one, and add a new one there in the same change. Which model does which job: Sage LLM, above. Never print a value from `.env`.

## Code index

GitNexus indexes this repo as `ingabe` (tools `mcp__gitnexus__query`, `mcp__gitnexus__context`, `mcp__gitnexus__impact`). It helps when you trace a flow through code you don't know. Check its date first in `gitnexus://repo/ingabe/context`; it can be months behind the code. For a contract change, list every caller with a plain grep instead (CODING_STANDARDS.md, lesson of 2026-10-08).

## Skill routing

When a request matches a skill in this session's list, use that skill. Answer quick questions and make small edits directly.

Key routing rules:
- Before you open a pull request → /review. After a deploy → /qa. A change to sign-in, keys or permissions → /cso. (On 2026-10-22 Roger asked for gstack's skills to be used, not only /browse.)
- An alarm fired (phone push, Health page, Grafana), "is the server OK" → read `.claude/skills/investigate-alarm/SKILL.md`
- Repeated Sage workflow, "make this permanent", "we asked twice", "thin harness/fat skills", resolver, skill, or cron design → read `.claude/skills/sage-harness-upgrade/SKILL.md`
