# CODING_STANDARDS.md

The single home for how code is written in this repo. AGENTS.md and CLAUDE.md
point here; do not copy these rules anywhere else.

This file is meant to grow. Every meaningful thing an agent (or a human) gets
wrong goes into the **Lessons log** at the bottom, via the `standards-retro`
skill (`.claude/skills/standards-retro/SKILL.md`) or by hand. A file that stays
unchanged for weeks means mistakes are being fixed without being learned from.

## Layers in this repo

Name the one layer of the file you are editing before you edit it.

| Layer | Where | May import |
|---|---|---|
| Domain | `src/services/<domain>.py` (and subpackages) | other domain modules, `src/database`, stdlib, third-party compute libs |
| Persistence | `src/database/models.py`, `alembic/` | SQLAlchemy only |
| Orchestration | `src/pipelines/` (Dagster) | domain |
| Adapters / routing | `src/routes/`, `src/tools/` (Sage tool handlers), `src/dependencies/`, `src/wsgi.py` | domain, persistence |
| Presentation | `frontendts/`, `src/renderer/` | API responses only |

## Design principles

Constraints, not a checklist. When two conflict, choose the option with the
lowest future cost for this repo and say which one you chose in the commit
message. H1–H3 below are the hard, CI-enforced form of these.

- **Separation of concerns.** One layer per file (table above).
- **Encapsulation.** Use other modules through their public functions. Never
  read another module's tables, caches, or `_private` helpers directly.
  (Gated: importing a `_name` from another `src.*` module fails CI.)
- **Cohesion / coupling.** One rule change touches one module.
- **DRY, correctly.** Search before writing logic: one home per rule,
  threshold, format, or schema fact. Do not merge code that is only
  coincidentally similar.
- **KISS / YAGNI.** Simplest shape that works; a function before a class; no
  speculative hooks, flags, or frameworks.
- **Single responsibility.** If describing a function needs "and", split it.
  Names state intent; comments state why.
- **Depend on contracts.** Domain code takes and returns plain values
  (dicts, dataclasses, Pydantic models, numpy/xarray). It never imports
  FastAPI, Starlette, `Request`, WebSocket helpers, or `src.routes` /
  `src.dependencies`.
- **Composition over inheritance.** Open/closed only where a change has
  already happened twice. No `a.b.c.d` reach-through chains.
- **Fail fast.** Validate at the edges (tool arguments, uploads, external API
  responses). Never swallow an exception; a `except Exception: pass` or a
  silent default on a data fetch is a bug (see Lessons log).
- **Missing is not zero, and zero is not missing.** Only None means "no
  data". A total over days, pixels or areas with gaps is unknown below its
  coverage threshold, never the sum of what arrived; a real 0 is a value.
  Both mistakes are in the Lessons log (2026-10-04).
- **Numbers shown to users come from a real source.** A normal, baseline,
  climatology or z-score that a reader sees or a trigger fires on is computed
  by committed code from a named dataset, and says which. A model that stands
  in for a missing signal is used only after it was measured against that
  signal; until then the value is missing. Hand-entered "normals" and a
  z-score against invented constants both reached insurance reports (Lessons
  log 2026-10-04, 2026-10-07).
- **Optimise for deletion.** Prefer code that is easy to remove over code
  that is easy to extend.
- **Boring tech.** Reuse the stack already in the repo before adding a
  dependency or a service.

## Hard invariants (never violate; enforced by `scripts/check_standards.py`)

**H1. One owning module per domain.** Each business domain's logic lives in
one module, with its rules doc, and everyone else calls it. Consolidate a
scattered domain before adding to it. Extend the domain's existing module;
create a new one only when you can state why the existing one cannot own it.
A new rule goes in its domain owner, not in the first feature that needs it.
A function-level import used to dodge an import cycle means the logic is in
the wrong module. (A lazy import for a genuinely heavy or optional
dependency is allowed when the line carries `# lazy: <reason>`.)

| Domain | Owner | Status |
|---|---|---|
| Insurance triggers, indices, payouts | `src/services/insurance_engine.py` | Scattered: logic also in `src/routes/message_routes.py`, `src/tools/raster_interpret.py`, `src/services/legacy_tool_shim.py`, `src/dependencies/system_prompt.py` |
| Vegetation-index classes (NDVI/EVI breaks, labels, colours, expected NDVI per crop stage) | **none yet** | Scattered across 13 files with conflicting breaks (0.15/0.2/0.3/0.35/0.4/0.6…), plus a crop-stage NDVI table living in the adapter `src/tools/raster_interpret.py`. Create one owner before any new NDVI rule. |
| Weather forecast + fusion | `src/services/forecast_service.py`, `forecast_fusion.py` | |
| Weather of past days (which source each answer comes from, the sums, from when a day or a week is called warmer) | `src/services/weather_service.py`, rules `docs/rules/PAST_WEATHER_RULES.md` | |
| Forecast accuracy metrics (POD/FAR/HSS/CSI) | `src/services/weather_accuracy.py` | |
| Administrative boundaries | `src/services/admin_boundaries.py` | |
| Rwanda crop calendar (planting date, days to harvest, current season) | `src/services/crop_calendar.py` | |
| Rain impact | `src/services/rain_impact.py` | |
| Sage and AI-model health counters (turn outcomes, tool calls, model errors by kind, API key end date) for `/metrics` | `src/dependencies/health_metrics.py` | Alert rules in `monitoring/alerts.yml` |
| Component self-tests (each part of the stack asked to do its job with a known answer; one runner, results in Redis and /metrics) | `src/dependencies/component_checks.py` | Alert rules in `monitoring/alerts.yml` (components group) |
| Map health from people's browsers (MapLibre, deck.gl events counted) | `src/routes/client_health_routes.py` | Browser side `frontendts/src/lib/mapHealth.ts` |
| Ground temperature per district and its heat condition (month mean of clear composites, normal = same month since 2003, harvest note only where the link was measured; context, never a trigger) | `src/services/land_surface_temperature.py` | |
| Reader roles (Telecom Towers only: owner, manager, technician; the voice each role's answers are written in; the saved role). What a farm photo says is written once, for everybody | `src/services/reader_roles.py` | The two voices of the tower answers stay in `src/services/tower_cards.py`; who a farm report is for is asked with the report (`insurance_engine.normalize_audience`) |
| What a reader saw of a photo's question cards (the day's set, answers that changed since they last looked, cards opened today) | `src/services/card_memory.py` | Used by the drone and tower card routes; the tower questions' wordings per role live in `tower_cards._ROLE_WORDS` |
| Questions people ask Sage about their photos (kept with industry, role and asker; read once by the model as a card, a learned question, a new general question with no names or numbers, or skipped; learned questions offered across the industry once 3+ people asked; own words dropped after 90 days) | `src/services/asked_questions.py` | Endpoints in `src/routes/drone_card_routes.py` and `src/routes/tower_routes.py` (`/asked`); the card questions it compares with come from `drone_cards.general_questions` / `tower_cards.general_questions` |
| Question cards asked in the chat (which card a typed question asks for, by its words alone; the card's answer as Sage says it; one plot's facts, what was asked first) | `src/services/card_questions.py`, rules `docs/rules/CARD_QUESTIONS_RULES.md` | New 2026-12-24. The answers stay `drone_cards.py`'s and one plot's facts `field_facts.py`'s: this module only finds and shortens them. Read by `sage_routing._question_card` (the quick reader) and by `asked_questions.learn` (filing) |
| Industries (the three industries; which capability serves which, and its switch; a user's, a company's and a project's industry; the industry the user works in now, which new projects take and the home lists; which industries are open to somebody without a company) | `src/services/industry.py` | Rules in the module docstring (no rules doc yet) |
| Who can open a project, and sharing it (owner rule; whoever works on a map gives anyone a map of their own from it, for good: a colleague = same organization at once, anybody else when the invited address signs in or opens Home; the editors and viewers of projects shared before 2026-12-23) | `src/services/project_people.py` (who may give, to whom, invitations); `src/services/map_copies.py` (what goes along and what stays, one stored file for every map that shows it, a file deleted only with its last layer); `src/services/sharing_record.py` (every sharing, for the owner of Ingabe: the Sharing page); `src/services/allowances.py` (how much one person may ask Sage and upload) | Owner/editor checks also in `src/dependencies/dag.py` (`_can_access_project`, `_can_edit_project`) |
| Access requests (people without an invitation asking to join: the Request access form, WorkOS' refused sign-ups and waitlist entries folded in, one open request per address, the phone push and when it repeats, approve with an invitation / decline) | `src/services/access_requests.py` (+ `phone_push.py`: pushes to staff's phones) | Rules in the module docstring. Endpoints: `src/routes/access_request_routes.py` (the form), `src/routes/companies_routes.py` (approve / decline); the alarm path keeps its own sender in `scripts/alert_notifier.py` (standalone, standard library only) |
| Removing access (taking someone out of a company, blocking a person from Ingabe, ending their sessions so the cut-off applies at their next request, never oneself or Ingabe staff) | `src/services/access_removal.py` | Rules in the module docstring. Separate from access requests: admission and removal have different triggers and checks. Read by `src/dependencies/workos_session.load_session` (every page request and WebSocket); endpoints in `src/routes/companies_routes.py` (staff) and `src/routes/auth_routes.py` (a company's admins) |
| H3 aggregation / risk levels | `src/services/h3_spatial_insight.py` | `_risk_level` duplicated in `src/tools/raster_h3_context.py` |
| Answer levels for objects the YOLOE visual-prompt finder (yoloe-11s-seg) finds in a picture (count / check / estimate / rough / area / can't tell; the per-target size gate in the finder's pixels; countability; measured limits per object kind) | `src/services/answer_levels.py` (+ `answer_levels_targets.json`, `answer_levels_evidence.json`), rules `docs/rules/ANSWER_LEVELS_RULES.md` | New 2026-10-11, behind `ANSWER_LADDER` (off). Scattered for other finders: `src/services/raster_object_candidates.py` and `src/routes/message_routes.py` (FastSAM candidates: `count_semantics`, `evidence_level`), `src/dependencies/sage_routing.py` (`candidate_count_until_validated`) and `src/services/plant_counts.py` (green crowns, 5 cm per pixel floor) word their own counts; they stay separate until their finder is measured, and `decide` refuses another finder's output |
| How a stored drone map is packed, and when it may take the place of the stored one | `src/services/map_packing.py` (one file, and "the same picture"), `src/services/map_repacking.py` (the store: every night and by hand) | A map's file changes only after the map server let go of it (`src/services/raster_engine.py`), and lets go again after: 60 of 64 pictures failed without. |
| Maps saved as picture tiles in a KMZ (which KMZ files are maps, their limits, the one GeoTIFF made from the most detailed tiles) | `src/upload/kmz_map.py` | Rules in the module docstring. Every other KMZ stays with `src/upload/handlers/vector_handler.py` |
| Photo inspections (which uploads are photo sets, limits, photo facts from EXIF/XMP, storage keys, camera points) | `src/services/photo_inspections.py` | Rules: `docs/rules/PHOTO_INSPECTIONS_RULES.md` |
| A HEIC photo as the JPEG that is kept | `src/services/heic_photos.py` | Opened in a process of its own. Rules: `docs/rules/PHOTO_INSPECTIONS_RULES.md` |
| Tower inspections (a person's work on a photo inspection's photos per part: marks, look-alike marks from the measured settings, the finder's suggestions and their review; counted by you only after a full review, as `answer_levels.decide` allows; "at least N" across overlapping photos; photos to check; camera facts; the same site before; the tower cards and the facts Sage's tower tools read) | `src/services/tower_inspection.py` (+ `tower_cards.py`: the cards and Sage's facts), rules `docs/rules/TOWERS_RULES.md` | New 2026-10-11, behind `TOWERS` (off). Levels and the finder's settings are read from `answer_levels` / `example_finder`, never copied; the card status values are shared with the drone cards (`src/services/card_status.py`) |
| Example finder ("mark 3, find the rest": YOLOE-11s visual prompts on the same picture as measured, only on pictures like the measured ones (view and size gate from `answer_levels`), the picture it reads, the one process the model runs in, jobs in one capped first-come line shared through Redis and finds kept per project) | `src/services/example_finder.py` (+ `example_finder_model.py`: the weights and the finder process; `example_finder_pictures.py`: picture sources and their coordinates), rules `docs/rules/EXAMPLE_FINDER_RULES.md` | New 2026-10-11, behind `EXAMPLE_FINDER` (off). Its settings per target are read from `answer_levels`, never copied. FastSAM candidates (`raster_object_candidates.py`) are another finder and stay separate |
| Field outlines from taps (the prepared grid of windows on a drone photo, the tap model, one tap to three outlines, corrections, kept outlines and their area; what was measured) | `src/services/field_taps.py` (+ `ground_area.py`: hectares of a shape, shared with the plots and cards), rules `docs/rules/FIELD_TAPS_RULES.md` | New 2026-11-12, behind `FIELD_TAPS` (off). The heavy half runs only in `scripts/prepare_field_taps.py`, never in the app. The plot finder (`drone_plots.py`, Delineate Anything) is another way to get outlines and stays separate |
| Registered parcels (the National Land Authority's parcels, the level of places below the village, and which of them a field lies on) | `src/services/registered_parcels.py`, rules `docs/rules/REGISTERED_PARCELS_RULES.md` | New 2026-12-28, behind `REGISTERED_PARCELS` (off). `admin_boundaries.resolve_admin_geometry(parcel=…)` gives one as any other unit. A parcel is not a field |
| Plots put right by a person (a moved line, a plot taken off, a name; the person's own fields among the plots Ingabe found, and whose land is whose) | `src/services/plot_corrections.py`, rules `docs/rules/PLOT_CORRECTIONS_RULES.md` | New 2026-12-22. Not in `drone_plots.py`: found plots belong to the image, which copies of a layer share across projects; a correction belongs to one layer. Read through `photo_plots.current_plots`, never around it |

Add a row when a new domain appears. Each owner gets a rules doc under
`docs/rules/<DOMAIN>_RULES.md` when it is consolidated.

**H2. Never duplicate logic.** On the second use of existing logic:
(1) move it to the owning or shared module, (2) switch the original caller
with tests green and no behaviour change, (3) only then build the new use.
First search for the expression itself (the arithmetic, the format string,
the threshold) and list every copy; the move switches all of them or the
commit names each one left and why. A new helper next to old copies is one
more duplicate. The move preserves each caller's exact results (guards,
rounding, clamps, nodata handling, CRS); any behaviour change is a separate
commit. Same for schemas (one fact, one column) and UI (one component per
repeated piece).

**H3. No business logic in rendering.** Routes, Sage tool handlers, React
components and view builders only display values. They never compute
indices, thresholds, classifications, risk levels, or payouts. Arithmetic or
rules on business data there is a bug: move it to the owning domain module
and return the result (value, class, label, colour key) in the API response.
Which user or partner sees a value is decided in Python, not by a template or
component conditional.

## How to work

**Refactor first, then change.** Make a behaviour-preserving refactor with
tests green, then make the change, as separate commits. For domains where
numbers matter (insurance indices, payouts, NDVI classes, accuracy metrics),
the refactor commit also includes a before/after output dump on fixed inputs
showing identical results. Never mix both in one unverifiable diff.

**Gates, not promises.** A rule written only as "never" in a prompt does not
protect the source of truth. A rule that matters is enforced by CI, a test,
or a hook. When you add a rule here, add or extend its gate in
`scripts/check_standards.py` or a test, or write in the rule why it cannot be
checked mechanically.

**Mocks match the real thing.** A mock returns the shape the real function
returns: copy it from the function's code or a recorded real call, never from
what the caller expects. A path that tests only meet through mocks keeps one
test against the real function or library. Three bugs hid behind mocks of a
contract the real code never had (Lessons log 2026-10-05, 2026-10-06,
2026-10-07). Gate: review only (whether a mock matches needs the real code).

**The Docker VM is a shared memory budget.** The local stack runs in one
Docker VM (12 GB with 4 GB of swap since 2026-10-04; it was 7.7 GB with 1 GB
when Postgres crashed), and Postgres is the first thing to fail
when it runs short (backends exit with code 2, then crash recovery). Before
starting a service or a heavy job, check swap as well as available memory:
if `DockerVMSwapNearlyFull` is firing, do not start more load, whatever
`free -m` says. Every long-running service sets `mem_limit`. Gate: the
`compose-mem-limit` check and the `DockerVMSwapNearlyFull` /
`PostgresRecoveredRecently` alerts; starting load is a judgement call.

### The standards gate

- `python scripts/check_main_loop.py` runs beside it: it follows every call from an `async def` through our own functions
  and refuses one that reads a file, a picture or another machine without `await asyncio.to_thread(...)`.
- `python scripts/check_standards.py` runs in CI (`lint.yml`, job
  `standards`) and as a Claude Code Stop hook (`.claude/settings.json`).
- Existing debt is listed in `scripts/standards_baseline.json`. The baseline
  is a ratchet: new violations fail; fixed violations must be deleted from the
  baseline in the same commit; on PRs the baseline may not grow versus the
  base branch.
- `--write-baseline` exists only to bootstrap. Never use it to admit new
  debt.

Debt at adoption (2026-10-02), 290 entries: 138 cycle-dodging
function-level imports in `src/services/`, 50 web-layer imports in domain
modules (mostly `legacy_tool_shim.py` and `hermes_runtime.py`), 60 imports of
another module's private names, 26 business-threshold comparisons in routes,
Sage tool handlers and React components, 16 duplicated function bodies.
`python scripts/check_standards.py --list` prints every entry with its line.

Hygiene checks (no baseline debt): `caplog` (a test takes pytest's `caplog`
fixture), `compose-mem-limit` (an opt-in compose service without `mem_limit`),
`compose-restart` (a long-running compose service without `restart:`),
`zero-as-missing` (a number tested for truth before rounding), `ui-colour` (a colour
typed into a class instead of named by its role), `unfinished-answer` (a model's answer
read without asking whether it finished), `nobody-named` (the database opened without
`user_id=` and without `# no user: <why>` on that line), `hidden-refusal` (an `except Exception`
around a question to the database that neither raises nor warns nor says `# quiet: <why>`) and `agents-md-sync` (CLAUDE.md must
only import AGENTS.md, the single source of agent guidance).

What the gate cannot see, so review and `standards-retro` must: duplicated
expressions inside larger functions (H2 only matches whole function bodies),
domain rules on terms outside its keyword list (H3), and the judgment
principles (single responsibility, KISS, Demeter, refactor-then-change).

## Lessons log

One entry per real mistake: date, what went wrong, the rule that prevents
it, and the gate if there is one. Newest first. Keep each entry to three
lines; promote a lesson that recurs into the sections above.

- **2026-12-23** The next pictures of a map were never fetched ahead on the live site, though every test passed: the test and the measuring
  page wrote short addresses where the app writes full ones, and the code spared "3g", which is what the browser calls any long trip. Rule: a
  test uses the values the app really passes and the connection its people have. Gate: `frontendts/src/lib/nextPictures.test.ts`.
- **2026-12-22** A phone's photo lay 3.8 km from its farm though the phone had written "within 3,781 m" beside the position, and the
  map's own tiles moved a lone point by 158 m. Rule: a position is read with the error its device states, and what the map draws is
  measured against what was put in. Gate: `tests/test_pmtiles_commands.py`, `frontendts/e2e/phone-photos.spec.ts`.
- **2026-12-22** Two deploys in an hour rang the alarm for a container that keeps crashing: it counted changes of the start time, which a deploy
  changes too, and twice when the new container is seen before it starts (start time 0). Rule: an alarm measures the fault itself, not
  something that also moves when all is well, and its test holds a healthy busy day. Gate: `monitoring/alerts_test.yml` (three deploys).
- **2026-12-22** GitHub's type check could not fail for ten months: before each check it wrote its list of known errors from the
  very code it was about to check. Rule: a gate compares with something the change did not write, and before it is trusted it is seen
  to fail on a planted fault. Gate: `scripts/check_types.py`, `tests/test_check_types.py`.
- **2026-12-22** An insurance report that had checked no limit recommended starting a claim: the function gave its last sentence to every status
  it did not know. Rule: the last branch names its case and anything else raises; what was not checked is said to be so, never given a number
  (it rated itself 50 of 100). When the limits could not be read, six stand-ins that belong to no crop took their place and could say
  "payout likely" as well (found in review, before merging): a failed read is said to have failed; no invented value steps in. Gate:
  `test_insurance_engine.py` (`TestNothingChecked`, `TestLoadTriggers`).
- **2026-12-22** An insurance score that was 60% "share of rainy days caught" gave 60 of 100 to a record saying rain
  every day, more than our real record in 20 of 30 districts. Rule: before a score is shown, run it on false inputs
  (always yes, always no, shifted days, another place's data); one that scores near the real input measures nothing.
  Gate: `test_weather_accuracy.py` (a record that says the same every day scores 0).
- **2026-12-22** The insurance rating could say 100 of 100 on 31 days of rain: a nightly job deleted the rest, a deleted day counted as dry, a part
  that failed was left out and the others weighed more, and text dates made every season's rating fail behind a debug log. Rule: a score needs
  all its parts and says what is missing; a missing part never raises it. Gate: `test_weather_accuracy.py`, `test_daily_weather_ingest.py`.
- **2026-12-22** The words of the satellite's key became plain ones, but a map that had the layer would have kept the old ones: a layer is used
  again while its stamp is the same, and the stamp had not moved (found in review, before merging). Rule: what is kept is stamped with
  everything it shows, words, colours and place too. Gate: `test_satellite_layers.py` (the drawing's name and what it says change together).
- **2026-12-22** A test asked by its number whether a stopped program was gone; it passed on the Mac and failed on GitHub, where nothing in the
  container takes an ended program off the list. Rule: a test asks what a thing does, not whether it is still listed. Gate: review only.
- **2026-12-22** A new test passed on the Mac and failed on GitHub: its case was a made-up PDF without a name of its own, so its name was the
  whole PDF: 545,724 letters, which pytest puts in an environment variable, and Linux starts no process with one over 128 KB. Rule: a case made
  of a file gets a name, `pytest.param(..., id="...")`. Gate: conftest `pytest_runtest_setup`, `tests/test_test_names.py`.
- **2026-12-22** The test of two people's insurance reports asked Open-Meteo and Digital Earth Africa: its list of stand-ins was copied from the
  engine's own tests, which later gained two. On a slow day it used up its 60 s and stopped the whole run, on unchanged code. Rule: a test
  replaces every outside service that its code asks. Gate: review only: other tests still use the network.
- **2026-12-22** Anthropic refused five kinds of request we sent to Claude, and nobody saw it: search rewording (it carried a `temperature`), farm documents sent as a PDF file, photos too large or named as another kind of picture, and Sage's second try with a tool (all six in 14 days of logs). The tests' mocks took any request, and the rewording's failure was logged at debug level. Rule: what we send to an outside service is tested with the real client against a stand-in that refuses what the service refuses; a fallback that hides a failure logs a warning; a refusal met once is looked for in every caller. Gate: `src/_test_anthropic_api.py`; review only for new callers.
- **2027-01-01** Each Sage turn held a database connection and asked the pool for a second one; with ten turns at once every connection was held by somebody who waited, and the whole app stood still. Rule: whoever holds a connection passes it on, and never asks for another. Gate: `src/database/test_one_connection.py`.
- **2027-01-01** A request cancelled while its connection was opened or given back kept it: `except Exception` does not catch a cancellation. And on Python 3.11 `asyncio.wait_for` loses one that comes in the same instant as the result: a listener went on for ever and the app could not close (seen as a test that hung once in six runs). Rule: what was taken is given back on `BaseException`; a time limit is `src/time_limit.py` `within`; a test that hangs now and then is a fault until its instant is found. Gates: `test_cancelled.py` (cancelled at every turn of the loop), `test_time_limit.py`.
- **2027-01-01** A migration that changed the rules of two tables in one transaction could deadlock with every visitor who opens a map (found in review, made to happen in `test_rules_change_while_visited.py`). Rule: a migration that locks tables visitors read takes one table per transaction, with a `lock_timeout` and another try, and can be run twice. Review only.
- **2027-01-01** Two windows each read a map's list of layers, changed it and wrote it back, and the later one wiped what the earlier had added (300 of 300 pairs); so did twelve places that write a layer's facts. Rule: a list or a record that several may change is changed in the database in one statement, or under a lock taken before it is read. Gates: `test_changes_at_one_moment.py`, which also refuses a new place that writes them.
- **2027-01-01** Sixteen places did slow work on the app's one line although the rule was three months old, because nothing checked it: satellite indices held everybody up for 30 s. Gate: `scripts/check_main_loop.py`.
- **2027-01-01** Ultralytics replaces Pillow's `Image.open` for the whole process when it is imported, and at a picture that cannot be opened it has pip install a library (found by a test that failed only after another had outlined a field; not seen live). Rule: a library that changes the process or reaches the internet by itself comes in through one module of ours that closes it off, and whoever only asks for its version does not load it. Gate: `test_ultralytics_import.py`.
- **2027-01-01** Kept answers were found by less than what they answer: the indices of a past week were kept and told as this week's, and two cells of one name shared one figure. Rule: what is kept is found by everything it depends on (the place's key, not its name; its days; the measure). Gate: `test_place_indices.py`; review only for new ones.
- **2027-01-01** Three tools were described to Sage as needing no dates and refused the call without them, and the function behind her styling tool got new inputs that her tool did not know. Rule: one description of an input; a handler's test goes through the real function, not a stand-in for it. Gates: `test_a_tool_takes_what_sage_was_told_it_takes`, `test_sages_look_for_a_layer_is_written_on_this_map_in_her_askers_name`.
- **2027-01-02** Sage's weather tool took the older days from our record and the newest from the weather service, and "this week against last week" was the one against the other: the two read the same day 1 °C and 2 mm apart on half of the days, and the warmer week was told as the colder one in 29 of 100 cases. Rule: two figures are compared only when one source gave both; an answer that needs two sources names the days of each and compares nothing across them; a word for a change has a limit that was tried against another record. Gate: `test_past_weather.py`.
- **2027-01-02** Sage's weather tool gave the database its days as text. The database refused them, the refusal went to the debug log, and for any days a person named our own record was told as "not in our record". The check of her tools had passed it, because a polite "not known" counted as an answer. Rule: what the database refuses is raised or warned of, and a check of a tool asks for something that is there and looks for it in the answer. Gate: `hidden-refusal`; `src/services/test_weather_accuracy.py`.
- **2027-01-01** 137 of 206 places opened the database in nobody's name, where its own rules let everything through, and none said why. Writing the reason down at each one showed five addresses that change a project and had asked only whether the person may look, and one that took a map's number from the message unasked. Rule: the database is opened for a person (`user_id=`), or the line says who has let them in; an address that changes something depends on `edit_map`, `edit_layer` or `edit_project`. Gates: `nobody-named`, `src/routes/test_who_may_change.py`.
- **2026-12-22** A soil report of 30 samples ran past the room for an answer, and its reader would have been told "Unterminated string starting at: line 1 column 1500": eight places read a model's answer without asking whether it finished, and six of them kept an empty one for good. Rule: a model's answer is read with `llm_cache.finished_text`, `finished_json` or `finished_calls`, and what a person is told is written by us, never an exception's own text. Gate: `unfinished-answer`.
- **2026-12-22** The first version of the PDF reader opened files inside the app, in a thread behind a lock (found in review, before merging). A page with a million lines held it for over 80 s, a PNG of 0.6 MB took 1.5 GB, a crash in PDFium would have ended the app, and uploads waiting for the lock would have held the threads that sign-in uses. Rule: a file from outside is opened by a library in a process of its own, with a time limit, one at a time in each worker, and whoever waits for a turn holds no thread. Gate: `test_document_pages.py`; review only for new readers.
- **2026-12-22** A page of a scan went to the model as its picture and as the text a scanner's app had read off it, without a word on which one counts. On a poor scan Haiku 5.5 copied 8 of 8 misread numbers from the text; told that the picture counts, none of them, though on a scan that is hardly readable still 5 or 6, with a warning (found in review, before merging). Rule: a model that is shown the same fact twice is told which one counts, and this is tried with the two disagreeing. Gate: `test_document_pages.py`; review only for new cases.
- **2026-12-22** Screens said "something went wrong" in caramel, the colour of the buttons, in 14 files and in seven typed reds
  elsewhere. Rule: a colour has one meaning and is named by its role (`frontendts/src/index.css`); what went wrong is said with
  `components/Trouble.tsx`. Gate: `ui-colour`.
- **2026-12-19** Signed-in pages hung for minutes after each restart: the tool shortlist's warm-up sent ~55 Ollama embeddings at once through `run_in_executor(None, ...)`, each took 30-60 s on the server's CPU, and sign-in checks (`asyncio.to_thread`) queued behind them in the loop's shared pool; the 2026-10-07 rule asked for a cap and this path had none. Rule: slow outside calls that come in bursts run on a small pool of their own, sized to what the service serves fastest, never on the shared pool sign-in uses. Gate: `test_ollama_calls_leave_the_shared_threads_to_sign_in_checks`; review only for new callers.
- **2026-12-16** Sage called a 480 m² plot the largest beside one of 0.10 ha, and offered a plant count its own tool refuses. Rule: what a model is asked to compare is given in one unit, with the ranking already worked out; a tool's answer says what cannot be done here before the model can offer it. Gate: `test_drone_photo_tools.py`, `test_no_answer_tells_anyone_to_fly`.
- **2026-12-16** Sage told a person asking about a farm full of crops that 2.3 of its 2.9 ha was bare ground: the colour rule was checked on one photo in white light, and this one was taken in golden sun. Rule: a rule read off colours checks first that the light is like the light it was tested in, and says "can't tell" when it is not; every new photo's answers are read beside the photo once. Gate: `test_colour_answers_are_withheld_in_golden_sun`.
- **2026-12-16** Fields and Questions worked on one photo only: outlines needed a script run by hand for each photo, and the plot finder found nothing on photos under 512 m (the model library enlarged them). Nobody saw it, since every check used that one large photo. Rule: a tool for photos is done when it works on a photo nobody prepared, and it is tried on a small one, a large one and one just uploaded. Gate: `test_field_prepare.py`, `test_a_small_photo_is_read_at_its_true_detail`.
- **2026-12-16** With one switch on, a background scan nobody asked for would send farm photos to Roboflow; 172 client photos were spared only by their size. Rule: a photo of client land leaves our server only when a person asks for that, for that photo, knowing where it goes; never from background work. Close look did it too, when a map was first opened; it now starts only from its button. Gate: `test_no_photo_is_sent_to_an_outside_detector`, `CloseLookBubbles.test.tsx`.
- **2026-12-16** Opening a project froze the app: the seedling scan refused all 172 photos for their size after fetching each one (10 GB), ended with nothing done, and the page, which asks every 4 seconds while a scan runs, started it again without end. Rule: background work a page can start remembers that it ran, also when it did nothing, and checks a recorded fact before fetching a file. Gate: `test_tower_inspection.py`.
- **2026-12-16** A 2.4 GB drone map saved as a KMZ was refused after 35 minutes of sending: every KMZ was taken for points and outlines. Its first converter could also lose the map: GDAL's compression threads drop write errors, so a full disk gave a GeoTIFF with holes, and the original was then deleted. Rule: before an uploaded file is deleted in favour of a converted one, the converted file is read back and checked whole. Gate: `src/upload/test_kmz_map.py`.
- **2026-12-15** 172 drone photos added together saved nothing: every file started at once, so one connection was split over hundreds of pieces and all hit their fixed 15-minute limit; each file also forked the same map version, so only the last layer would have shown. Rule: a limit on parallel work holds across everything a person starts, not per item; a transfer is given up when nothing moves, not after a fixed time. Gate: `uploadTransfer.test.ts`, `e2e/many-photos.spec.ts`.
- **2026-12-01** Every Dagster run that read rasters hung for ever after succeeding: a run is a multiprocessing child, and multiprocessing joins its children (the `raster_process` workers) before Python's pool shutdown runs. Runs then killed for memory left their workers behind; a dozen filled the 2 GB container and every job was killed at start for two days. Rule: a process pool started inside a child process is shut down explicitly (a `multiprocessing.util.Finalize` above priority 10), and its workers exit when their parent dies. Gate: `test_raster_process.py` (a spawned child that used the pool must exit; workers of a killed parent must exit).
- **2026-11-14** The plant counter gave a 697 m² field 4,987 plants: local peaks were taken as `density == maximum_filter(density)`, and on the flat top of a solid green patch every pixel equals the maximum (`plant_counts.crowns`). Its tests only had round crowns on soil. Rule: a number read from a picture is tested on the case that breaks its method (a peak finder on a flat top, a threshold on a uniform field) and against a physical bound it cannot exceed (here: no denser than its own spacing allows). Gate: review only: the bound belongs to each measure; `test_plant_counts.py` holds this one.
- **2026-11-08** The "Plots from" list excluded Sage's outline layers by one `source` value, so Sage's hexagon grids were still offered as a reader's plot map and one photo's plots became 4,221 hexagons. Rule: when a list means "the reader's own data", exclude everything Sage made by what it shares (`analysis_kind`, or the platform's own Rwanda connection), not one kind at a time.
- **2026-11-07** To build a noza-web worktree faster I symlinked its `node_modules` to the main checkout's; `next build`
  (`output: "standalone"`) then rewrote the shared folder and left the main checkout's noza-web with one package. Rule: each
  checkout gets its own `npm ci`; never share `node_modules` between checkouts by symlink. Gate: review only (a local folder, not code).
- **2026-10-12** The TOWERS switch leaked where a gate used `industry.serves` (industry only): replayed chat history kept tower counts
  with the switch off, Hermes registered the tower tools for every project, and the routing eval sent farm cases the unfiltered tool
  list. Rule: offering, running, replaying and showing follow `industry.available` (industry and switch). Gate: `industry-serves-gate`.
- **2026-10-12** A router-level switch dependency runs after FastAPI parses the body, so a switched-off route answered bad JSON with a
  422 that showed it exists. Rule: a switched route checks its switch before the body is read (`src/routes/switched_routes.py`).
  Gate: malformed-body tests in `test_tower_routes.py`, `test_example_finder_routes.py`.
- **2026-10-11** The example finder's docs said "the size gate in answer_levels refuses objects too small", but no code called it, so 2048 px
  windows of 40 px plants ran far below the measured size; and its branch, rebuilt on an old base, deleted a function #177 had just started
  calling. Rule: a claim that another module enforces something has a test that it is called; re-grep callers on the current base. Gate: size-gate tests in `test_example_finder.py`; review only for callers.
- **2026-10-11** The example finder's FINDER_THREADS=1 still kept ~5.8 cores busy: Ultralytics' select_device resets torch to CPU-1 threads
  on every model setup; and the spec's YOLO_OFFLINE=1 is not offline (Ultralytics 8.4 reads only "true"). Rule: a cap or switch handed to a
  library is checked against the library (CPU time over wall time; the library's own flag), not assumed. Gate: `test_example_finder_model.py`, `test_example_finder.py`.
- **2026-10-11** A regex reading the XMP packet of an uploaded photo backtracked quadratically (9.8 s on one crafted 60,000-letter
  field); Python's `re` holds the GIL, so `asyncio.to_thread` did not keep the app answering. Rule: a regex run on uploaded text is
  linear (anchored on a literal) and its input is length-capped. Gate: `test_a_crafted_xmp_packet_is_read_in_linear_time`.
- **2026-10-08** "Remera sector in Gasabo district" drew all four Remera sectors: the admin parser dropped the parents after the level
  word, and a name shared by several units was drawn in full ("Matches"). Rule: a request for one thing delivers exactly one or nothing, and
  then says where each candidate is. Gate: `src/services/test_admin_boundary_resolve.py`, `tests/test_admin_boundary_one_unit.py`.
- **2026-10-08** Changing `render_map_internal` to take a style dict, the caller search covered two callers; `basemap_routes` still passed a
  string, and CI caught it (its local test was hidden by a cached thumbnail). Rule: a contract change lists every caller from a plain grep,
  not the code index (GitNexus showed none), and runs each caller's test with caches empty. Gate: review only; `src/test_basemap.py` in CI.
- **2026-10-08** Every project card showed the default basemap: the static renderer (no page origin, no session) cannot fetch the app's relative
  `/api/layer/...` tile URLs, so any map with a drone raster or PostGIS layer failed with a RenderError, and the preview test mocked both the style
  and the renderer. "Mocks match the real thing" is review only, so it did not fire. Gate: `tests/test_project_social_preview.py` (real upload + render).
- **2026-10-07** drought_cache was empty: detect_drought returned numpy floats, psycopg2 wrote them as `np.float64(...)` and the weekly scan failed;
  fixed as-is it would have published "Bugesera severe drought" from 13 weeks, VCI over one year reading the dry season as drought. Rules: values
  leaving numpy for SQL or JSON are plain Python; an anomaly index compares the same season across years. Gate: `test_drought_seasonal_vci.py`.
- **2026-10-07** Failed Sentinel-2 searches return `{"error": ...}`; SAR→NDVI training logged "0 observations" and four Sage tools said "no (cloud-free)
  scenes", so an outage read as no data; drought also used `"error"` for "too few scenes". Rule: check a returned `"error"` first, and keep `"error"`
  for failures (Fail fast; Missing is not zero). Gate: review only (needs to know which functions return error dicts); `test_sar_ndvi_search_errors.py`.
- **2026-10-07** With the NDVI cache empty, every insurance report's NDVI z-score was a Sentinel-1 prediction (model fitted on the first place asked)
  scored against invented constants 0.45 +/- 0.15; it did not follow the real anomaly (r -0.01, docs/SAR_NDVI_SKILL.md) and fired a 0.8 trigger
  in rainy weeks. Second invented baseline after 2026-10-04: promoted to "Numbers shown to users come from a real source". Gate: engine test; review only elsewhere.
- **2026-10-07** The STAC raw HTTP fallback posted bare dates ("2026-09-07/2026-10-07"); Earth Search and CDSE answer 400, so every fallback
  search found nothing, and its only payload test mocked `post` and asserted the bare range. Rule: a request to an external API has one test
  against a server that answers like the real one (its validation, a recorded response). Gate: `test_stac_http_search.py`; review only elsewhere.
- **2026-10-07** `asyncio.to_thread` did not keep the app answering during remote raster reads: rasterio 1.4.4 holds the GIL during part of a
  read of a remote COG, so one WaPOR point read stalled the event loop ~2.5 s and a report's reads 10-24 s. Rule: reads of remote rasters go
  through `src/services/raster_process.py` (worker processes), not a thread. Gate: `test_raster_process.py` (loop delay); review only for new readers.
- **2026-10-07** `get_insurance_intelligence` took 384 s (104 s warm), so Sage's 120 s limit cut it: SAR-predicted NDVI waited for the other reads,
  ~100 CHIRPS files were downloaded per report for one pixel each, and GDAL, pystac-client and planetary_computer had no network timeout. Rule: a tool's
  remote reads run together under one deadline below the tool limit, name what missed it, keep what does not change, and each call has its own timeout
  (a deadline abandons a thread, it does not stop it). Gate: `test_gdal_http.py` (silent server), engine deadline tests; review only elsewhere.
- **2026-10-07** `_fetch_sar_backscatter` read up to 20 Sentinel-1 scenes per insurance report and returned None every time since #17: it looked for
  a `statistics` key `get_backscatter` never returns, and its tests mocked that key. Promoted: "Mocks match the real thing" (How to work). Gate: review only.
- **2026-10-07** Migration b8d4f0a2c6e1 said "updated_at is left alone", but copying a page's scope to its timeline entries fired a trigger that
  stamped all 34 live pages with the same updated_at, and the packet's viewport query (ORDER BY updated_at) lost the user's orthophoto. Rule: a
  migration's claim about side effects is tested on a copy, including triggers it sets off. Gate: `tests/brain/test_brain_timeline_trigger.py`.
- **2026-10-07** A Brain page with no access_scope was public: RLS granted NULL ("legacy rows pre-backfill"; the backfill never came) and put_page wrote
  NULL by default, so one user's 33 pages (orthophotos, an insurance report) were readable by every user and partner through search_brain. Rule: a missing
  value never grants access; access columns are NOT NULL with a fail-closed default. Gate: NOT NULL + `test_no_policy_grants_a_page_by_its_missing_scope`.
- **2026-10-07** Sage's memory packet padded an empty result with the 8 newest Brain pages RLS showed: 7 were other owners' test pages
  ("Rwanda has two rainy seasons"), and the user's own orthophoto page had been dropped by a filter that parsed only `layer-` slugs. Rule: context
  put into a turn matches the question or the viewport and is in the user's scope; never pad it. Gate: `test_brain_context_packet.py`, `test_brain_user_scope.py`.
- **2026-10-07** The live-database guard trusted an override flag (MUNDI_TEST_DB_IS_DISPOSABLE=1) that the CI command passes, so that
  command copied to a laptop would run the suite on mundidb. Rule: a guard that protects live data has no override a copied command
  can carry; CI gets its own database name. Gate: conftest `_refuse_the_live_database`, `tests/test_refuse_live_database.py`.
- **2026-10-07** The drone crop map shipped a vision model's labels unmeasured: on unmistakable plots it was wrong 4 times in 9
  (maize read as cassava). Rule: a model's labels are measured against checked examples before they show, abstain ("not sure")
  when two independent looks disagree, and say the measured rate. Gate: review only (needs labelled examples per domain).
- **2026-10-07** `get_cell_ndvi_stats` ran a blocking 40 s satellite read per sector inside `async def`: one Sage question froze
  every request (one uvicorn worker) for ~10 min, and no `wait_for` limit could fire. Rule: blocking I/O in async code goes
  through `asyncio.to_thread` with a cap and a deadline. Gate: `scripts/check_main_loop.py` since 2027-01-01.
- **2026-10-06** WorkOS signed users out 13 times in a day: zero JWT leeway against a clock 0.5-0.9 s off, and the SDK's refresh dropped new tokens
  after spending the old refresh token; the mocked tests replaced `session.refresh` and saw none of it. Rule: token checks allow clock leeway, and code that
  spends a single-use credential keeps what it got back before checking it. Gate: `test_workos_auth.py` / `test_workos_session.py` (real SDK, fake clock).
- **2026-10-05** `src/duckdb.py` shadowed the `duckdb` package: src/ has no `__init__.py`, so pytest put it on sys.path and
  `import duckdb` in layer_describer loaded our module; once it stopped re-exporting duckdb names, attribute sampling failed silently.
  Rule: no module directly under src/ is named like a dependency. Gate: `shadow-package`.
- **2026-10-05** WorkOS sign-in never worked: the cookie secret was 64 hex chars but the SDK feeds it to Fernet, and every login test
  mocked the code exchange, so no test ever sealed a cookie; the failed callback then bounced back to the provider in a loop. Rule: an auth
  or crypto path has one test that runs the real library on a realistic secret, and a failure page never auto-redirects. Gate: review only (test_workos_auth seals for real).
- **2026-10-05** Local test runs used the live database (mundidb): 4,727 test projects and ~431,000 brain pages (Barcelona shops,
  US counties) piled up among real data and were nearly assigned to BK as its knowledge. Rule: tests never touch the live database; run
  them on a copy. Gate: conftest `_refuse_the_live_database` (no override; CI runs on its own database, mundidb_ci).
- **2026-10-04** Migration b2c3d4e5f6a7 downloaded Rwanda boundaries from geoboundaries.org and raised on
  failure; the API timed out and CI failed on unchanged code. Rule: migrations read seed data from vendored
  files, never the network. Gate: `tests/test_rwanda_boundary_seed_offline.py` (network blocked).
- **2026-10-04** Insurance season rainfall summed only the CHIRPS days it downloaded: with the final product weeks behind,
  every Season A report read 0 mm and fired the rainfall trigger, and late in a season the unfetched early weeks undercounted.
  Rule: "Missing is not zero" (Design principles). Gate: review only (needs the data's coverage); tests in `test_insurance_engine.py`.
- **2026-10-04** 63 places formatted numbers with `round(x, n) if x else None`, so a real 0 became "missing":
  NDVI 0.0, z-score 0 and VCI 0 (the most extreme drought) vanished from results. Rule: only None is missing
  (`src.services.numbers.round_or_none`). Gate: `zero-as-missing`.
- **2026-10-04** I ran `git worktree remove --force` on a worktree holding uncommitted scripts and lost them
  (rebuilt from the session). Rule: commit (or push a WIP commit) before removing a worktree; never `--force`
  without `git status` first. Gate: review only.
- **2026-10-04** A verification script re-downloaded 16 months of Open-Meteo forecasts for 120 district-model
  pairs twice in an hour and hit the hourly limit the live app's forecasts share (429 for up to an hour).
  Rule: analysis scripts on a shared external quota cache responses and stop on 429. Gate: review only.
- **2026-10-04** Insurance rainfall normals labelled "CHIRPS v2.0 2000-2023" were hand-entered and 23-28%
  too low; the season SPI also compared rainfall so far with full-season normals (drought on normal rain).
  Rule: reference data derived from a dataset is generated by a committed script, stored with its source. Gate: review only.
- **2026-10-04** I ran test jobs with `dagster job execute` against the shared Dagster instance: the
  runs held the queue's single slot (one orphaned when I removed its container) and re-runs duplicated cache rows.
  Rule: out-of-band runs use a throwaway `DAGSTER_HOME`. Gate: review only (operator action).
- **2026-10-04** Applying new Docker Desktop resources restarted the engine; Postgres, the app, Redis
  and QGIS had no restart policy and stayed down until started by hand.
  Rule: every long-running compose service sets `restart:`. Gate: `compose-restart`.
- **2026-10-04** I restarted Dagster and ran test jobs while swap was 100% full (2.3 GB "available");
  Postgres crashed twice (02:13, 04:14 UTC). Second time after 2026-10-03: promoted to
  "The Docker VM is a shared memory budget" under How to work. Gate: alerts, plus judgement.
- **2026-10-04** The Dagster daemon (no restart policy, no mem_limit) stopped running schedules on
  2026-08-12 and exited on 2026-10-02; nobody noticed, so Sage answered from 7 weeks of missing weather/NDVI.
  Rule: long-running compose services set `restart:` and `mem_limit`. Gate: alert `DataPipelineStale` (cache age).
- **2026-10-03** I checked a new index's plan as the superuser (RLS bypassed); under the
  app role's RLS the planner switched to a nested-loop anti-join that ran 33+ minutes.
  Rule: time and EXPLAIN queries as the app role. Gate: review only (plans need a live DB).
- **2026-10-03** Adding self-hosted Langfuse (~2.5 GB) to the 7.7 GB Docker VM filled
  swap; Postgres background workers exited with code 2 and the DB looped through crash
  recovery. Rule: every opt-in compose service sets `mem_limit`. Gate: `compose-mem-limit`.
- **2026-10-03** A test asserted a warning through `caplog`; it passed alone and failed in
  CI, because once lifespan runs, `src` loggers stop propagating to caplog's handler.
  Rule: assert on a module's logs by patching its logger. Gate: `caplog`.
- **2026-10-02** Sage's deterministic fast paths matched generic words ("layer",
  "field", "zoom to X"): 25 of 279 eval requests took the wrong tool with no model
  call. Rule: a deterministic route needs negative cases too. Gate: eval-corpus test.
- **2026-10-02** CI workers all died at 60 s (`node down`). I first blamed OOM; the
  evidence said pytest-timeout killed them while an autouse fixture ran migrations.
  Rule: capture the evidence (dmesg, timings) before fixing a crash. Gate: CI diagnose step.
- **2026-10-02** The forecast outlook told users "the payout threshold is 300 mm"
  while evaluation applied the 100 mm maize trigger from `insurance_triggers`. Rule
  (H2): a threshold shown to users reads from the source evaluation uses. Gate: test.
- **2026-10-02** `Dockerfile.postgres` builds on Debian 11 (EOL); apt.postgresql.org
  archived `bullseye-pgdg`, so CI failed on unchanged code. Rule: an image on an
  EOL distro points apt at the archive explicitly; plan the base upgrade. Gate: review only.
- **2026-10-02** The ruff CI action was unpinned, so it silently moved from
  0.15.21 to 0.16.10 and failed on 3,383 findings in unchanged code. Rule:
  pin every CI tool version; upgrade it in its own PR. Gate: review only.
- **2026-10-02** Seeded from CHANGELOG. Seven service-status checks in
  `insurance_engine.py` compared against `"ok"` while services return
  `"success"`, silently dropping accuracy metrics from every report.
  Rule: status values are constants owned by the producing module; compare
  against the constant, never a string literal.
- **2026-10-02** Seeded from CHANGELOG. A missing import in brain context
  injection failed silently on every chat message. Rule: fail fast; an
  exception handler around a data fetch must log and re-raise or return an
  explicit error value the caller checks, never a silent default.
