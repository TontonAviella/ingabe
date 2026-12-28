# Changelog

All notable changes to mundi.ai will be documented in this file.

## Unreleased

### Added
- A release no longer shows an error page. The new version starts beside the old one, visitors go to it once it answers, and whatever they are sending or loading is finished first (`scripts/release.sh`, `compose.front.yml`, `deploy/front/Caddyfile`). Tried on a copy: of 4,710 pages asked during a release none failed, where the last release answered with an error for 52 seconds. An open chat line is cut and comes back by itself in under a second.
- Sage looks back into a person's other chats when they ask about one ("what did you tell me yesterday?", "wambwiye iki kuri Gahondo?"), by meaning as GBrain does and by words: "nutrients in the ground" finds the talk about phosphorus. Only their own chats, on maps of the same industry and company; nothing is sent out for it, and a deleted chat leaves nothing here. Of 41 questions written beforehand 35 were answered right (`src/services/chat_memory.py`, table `chat_meanings`, `docs/rules/SAGE_MEMORY_RULES.md`).
- What a person asks Sage to remember ("remember that plot 4 was planted with maize on 3 October") comes back in every later chat of theirs, and to nobody else, by its name, its words or its meaning. Until now the note was kept, and Sage was shown only "Notes about plot 4, as people reported them." (`notes_for` in `src/services/brain_service.py`).
- Whoever a map is shared with sees only the industry of that map: no question at the first visit, no industry tabs, and new projects are of that industry. On the Sharing page the owner of Ingabe opens the other one for them, person by person, or closes it again (`src/services/industry.py`, table `industry_access`). Somebody of a partner company who works as "Yourself, in no team" keeps the company's industry; until now that way out let them choose the other one.
- A question in Sage's chat that a question card of the drone photo answers whole ("How many plants came up?", "How big is plot 5?") is answered from the card at once, with no model, and the card comes up on the map with its plots. "See the whole answer" under the reply opens it. Until now all 50 wordings of the cards' own questions went to the model, which read the same cards and was paid to say them again. One word more (another time, one crop, "which has the most") and the model reads the question as before (`src/services/card_questions.py`).
- The key of a satellite map is a drawing of what it measures (`frontendts/src/components/LandScene.tsx`): plants that thicken, a leaf that fills with water, drops that soak the ground, a hill that gets steeper. The land's own level stands forward and is named among the others ("Thick plants 0.64"), and one line says what is measured. The same small drawing stands for each map in the key, in Layers and on a field's card, and the other maps of the land are one tap away in the key.
- Leaf water and soil moisture for every village, cell, sector and district, as the plants had: Sage shows the one that was asked for, the other two are read behind it, and each has its earlier days.
- Whoever a map is shared with gets a map of their own, for good: the same drone maps, photos and files, with their own chats, questions, field names and edits. What one person changes or deletes never touches the other's. Only that one map is shared, never the giver's other maps, chats, notes or what Sage drew. Whoever works on a map can share it, not only its owner, and so can whoever was given one. A colleague has theirs at once; anybody else when they open Ingabe with the invited address (the invitation waits 30 days and can be withdrawn until then). No file is stored twice, and a file is deleted only with the last map that uses it (`src/services/map_copies.py`, `src/services/project_people.py`; the table `project_guests` becomes `given_maps`).
- Sharing (`/admin/sharing`, in the Account menu of the owner of Ingabe only): every map that was shared, with who gave it to whom, when, where the map is, what went along, whether the person has it, waits, never opened it or deleted it, and who came to Ingabe for it.
- Limits for each person outside Ingabe's own company: 30 questions to Sage a day and 10 GB of uploads (`SAGE_QUESTIONS_A_DAY`, `UPLOAD_ALLOWANCE_GB`; `src/services/allowances.py`). A map they were given takes none of their room. On the Sharing page the owner decides person by person: no limit, so many questions a day, or Sage off, which also stops close looks at photos and the reading of farm documents (table `sage_allowances`). Staff get a message on their phones when somebody comes to Ingabe for a map that was shared with them.
- Take a photo in Ingabe: on a phone or tablet, "Add a photo or file" in Layers opens the camera, and each photo goes on the map where the phone was when it was taken, with how far off that may be. The phone's browser leaves the place out of a photo taken in a page, so the phone is asked for it, with its owner's permission and only while that window is open.
- HEIC photos, as iPhones save them, can be added alone, together or in a ZIP. Each is kept as a JPEG that any browser shows, with its place, time and colours; it is opened in a process of its own that knows none of the app's keys (`src/services/heic_photos.py`).
- Sage's close look at a phone photo (`GROUND_LOOK`, off by default): in farm projects, a person can ask Sage to look at one photo of a photo inspection that was taken on the ground. The photo's card then shows the crops it names, what it thinks is wrong with them ("Sage thinks: Bean rust. Angular leaf spot is also possible.", or that it is not sure) and the signs it saw, with where, for a person to check. Measured first, on 130 expert-labelled phone photos of bean leaves (`docs/evidence/ground_look_cause_2026_12_22/results.md`): right on 64 of the 66 sick leaves where it named a cause, and a cause on 2 of 43 healthy ones. The photo goes to the AI model behind Sage only when a person asks, for that one photo, with its date and its place by name, or else its position to about 1 km; its look is kept with the photo's layer.
- Claude Opus 5.6 can be chosen for Sage and for a close look: its price, its name and the requests it takes are known (`src/services/llm_cache.py`, `src/llm_defaults.py`). It is not switched on. The settings of the close look (`CLOSE_LOOK`, `CLOSE_LOOK_MODEL`, `CLOSE_LOOK_DAILY_USD`) now reach the app. A model whose price nobody knows switches close looks off, because its calls would count as free and the day's limit would never stop them; so does a limit that is no number.
- A person can put right what Ingabe found on a drone photo (`src/services/plot_corrections.py`), and their word wins in every answer, in Sage and in the downloads: move a plot's line (one corner at a time, the rest of the line stays), take off a plot that is no field and put it back, name it, say its crops, or add a field Ingabe missed, which takes its land out of the plots around it. No land is in two places: a field ends where another begins, and a plot that a field was drawn across keeps its pieces on both sides. No two pieces of land on a map share a name. A plot keeps its number, Ingabe's own line is kept underneath, and a plot whose land changed is counted again. `PATCH /api/layer/{layer_id}/plots/{number}`, `POST .../plots/{number}/check`, `PUT /api/layer/{layer_id}/field-taps/kept/{field_id}/line`.
- The day a photo was flown stands under the photo in Layers. When its file or the drone's own photos of the place give a day it is offered, and becomes the photo's day only when a person says so.
- A way back: a layer taken off a map (in its old place) and a deleted map can each be put back from the note that says it is gone; "Recently deleted" on Home lists the deleted maps only (`POST /api/projects/{project_id}/restore`; the list's `include_deleted` is now `deleted`).
- `list_admin_units` Sage tool: Rwanda's districts, or the sectors, cells or villages inside a named district, sector or cell, with an exact count. It replaces model-written SQL for these questions (every SQL call in local usage was such a lookup). A sector or cell name that exists in more than one district is refused with the candidates rather than merged, and a misspelt name gets close matches.
- Result checks for Sage tool calls (`src/services/sage_result_checks.py`), on the chat loop: a known, repairable failure gains `error_kind`, a `next_step` and the facts to fix it — the project's real PostGIS connection ids for an unknown connection, the referenced tables' real columns for an unknown column, the admin-boundary tool for a geocoding miss on a Rwandan admin unit, and the LIMIT rule. Connection URIs are never included. Repaired turns are tagged `result_checked:<kind>` in the flight recorder.
- Sage flight recorder: self-hosted Langfuse (`docker compose --profile langfuse`, set up by `scripts/setup_langfuse.py`) receives one trace per Sage turn with the routing decision and tool shortlist, every model call including fallbacks, every tool call with arguments and result, and the abdication guard. Problem turns are tagged (`abdication`, `guard_fired`, `guard_recovered`, `tool_error`, `llm_error`, `fallback_model`, `step_limit`, `cancelled`, `fast_path:*`), and routing-eval runs are traced under the `eval` environment tagged by variant and outcome. Off unless Langfuse keys are set; uses its own tracer provider so Tempo traces are unchanged.
- Abdication guard for Sage (`SAGE_ABDICATION_GUARD`, off by default): on the first model call of a turn, a prose answer to a request that needs a tool is retried once with a forced tool call over the 5 best-ranked tools; streamed prose is held back until that is decided. Small talk, explanation requests and short clarifying questions are left alone.
- Per-turn tool shortlist for Sage (`SAGE_TOOL_SHORTLIST_K`, off by default): ranks the full tool catalog against each turn with keyword BM25 fused with local `nomic-embed-text` similarity and sends the top K. Offline on the routing eval it keeps an accepted tool for 98.5% of model-bound requests at K=15 (current routing: 89.7% with a median of 47 tools). Falls back to keywords, with a warning, when embeddings are unavailable.

### Removed
- "Can edit", "Can view" and the 1, 7 or 30 days of a guest in Share: a shared map is the other person's own. Maps shared the old way stay as they are until their owner stops sharing them.
- "Written for" and "Plots from" on farms. An answer has one wording, in words anyone can read, instead of up to four and a role to pick (four people in five had never picked one and read the most technical); a hard word is explained in the answer that uses it. A photo's plots are the ones on it, whoever outlined them: an uploaded map of parcels can no longer be picked in their place. Telecom keeps Owner, Manager and Technician. `PUT /api/layer/{layer_id}/plots/source` is gone, and a report is written for a farmer, insurer or scientist only when the question to Sage says so.
- Marking maize plants on a farm's single photos ("Photo checks", since October 2026): no photo was ever finished, and plants are counted on the map itself. The marks stay stored. Tower photos are marked as before.
- The map's own plant rings (since 19 Dec 2026, PR #339): from close in, every counted plot showed a white ring on each plant the counter saw, though nobody had asked, and the rings hold only about 83 in 100 of each count's plants, so they looked wrong beside it. Rings now come only when a person asks Sage for a plot's count; the counts in Fields, Questions and Sage are unchanged. `GET /api/layer/{layer_id}/field-taps/plants` is gone with them.
- Hermes Agent runtime, off in production and on the Mac at removal (it was switched on only for local validation runs): `src/services/hermes_runtime.py`, the `ingabe-sage` plugin and its tool catalogs (`hermes_integration/`), the `/internal/tool-call` callback and its HMAC check (`src/routes/tool_call_routes.py`, `src/dependencies/hermes_auth.py`), `scripts/install-hermes-plugin.sh`, `runtime-audit --deep`, the `MUNDI_USE_HERMES`, `MUNDI_TOOL_CALL_ENABLED`, `HERMES_GATEWAY_SECRET`, `HERMES_ACCEPT_HOOKS` and `MUNDI_APP_URL` settings, and `hermes-agent` with the 16 packages only it needed (`git` is no longer installed in the image's build stage). Every Sage turn runs on the app's own chat loop, as before.
- Clerk sign-in, replaced by WorkOS (`AUTH_PROVIDER=workos`): the Clerk JWT/JWKS path in `src/dependencies/session.py` (including `CLERK_ALLOW_LEGACY_FALLBACK`), the `CLERK_*` and `VITE_CLERK_*` settings, the Clerk hosts in the CSP, `@clerk/clerk-react` with the browser token manager and Bearer headers, and `tools/mundi-up.py` (a Clerk-JWT upload CLI). Without `AUTH_PROVIDER=workos`, `MUNDI_AUTH_MODE` decides as before. Users from the Clerk era keep their ids; the unused `users.clerk_id` and `organizations.clerk_org_id` columns stay.
- 44 Sage tools outside the MVP (farmers, insurers, agronomists and scientists; drone imagery first), from every dispatch layer (tools.json, the Pydantic registry, the chat loop, the Hermes shim and catalogs, routing, prompt and the routing eval):
  - GIS-team tools: the 16 QGIS algorithms (buffer, clip, dissolve, reproject, ...), DuckDB and PostGIS SQL queries, vector zonal statistics, the Rwanda lakehouse zonal query, OpenStreetMap download and the GeoLibre/spatial-engine/pipeline-evidence probes.
  - Answers that could mislead: the rain-impact estimate (a synthetic curve), the H3 insight layer (scores supplied by the model), crop identification and classification (no validated crop classifier), and a crop confirmation that reported a save it never made.
  - Research and experiments: CYGNSS, ALOS L-band, SAR water bodies, Open Buildings exposure, Sphere flood loss, EDGAR emissions, FEWS NET food security, and the Sentinel Hub management-zone, prescription and soil-sampling tools.
  - The routing eval keeps those requests as "unsupported" cases whose right answer is a plain reply saying Sage cannot do it.
- Backend services, routes and jobs nothing in the MVP uses:
  - Sentinel Hub (expired credentials): its router, tiles, basemaps and the precision-ag service.
  - The lakehouse/Iceberg layer, the layer-enrichment endpoints, and the `/rwanda` dashboard endpoints (including `/rwanda/admin/backfill-caches`, which any signed-in user could trigger).
  - Research services behind the removed tools; openEO, DSSAT and NASA POWER; TESSERA, Forge3D and GeoLibre/Whitebox.
  - The legacy APIs on ports 8001/8002.
  - Dagster jobs, sensors and assets with no consumer (raster/vector processing, Iceberg maintenance, cache warm-up, the old Rwanda ingestion/NDVI/ML jobs).
- Compose services tempo, superset, geokernel, qgis-processing and Langfuse (with their volumes); the `qgis-processing/` sidecar code.
- Python dependencies only those used: openeo, sentinelhub, agent-client-protocol, dagster-aws, dagster-webserver, pyiceberg, niyamit-sphere, whitebox, geolibre-wasm, wasmtime. `uvicorn[standard]` keeps uvloop and httptools, which used to arrive only through dagster-webserver.
- WhatsApp and Telegram integrations: the two sender services, the inbound `/internal/inbox` route, the Kinyarwanda voice-note service, the proactive alert cron (`sage_alerts`, `cron_expr`) and the `render_map_snapshot` tool, which only delivered through them. A migration drops `user_channel_bindings`, `channel_bind_codes` and `alert_subscriptions` (downgrade restores the empty tables).

### Changed
- The first question about a cloudy village, cell, sector or district is answered sooner: the search for its newest clear day goes back a month at a time and stops at the first picture, instead of reading 13 months before it answers. The rest is read behind the answer.
- An answer the code gives by itself no longer waits for the description of the whole map, which only Sage's model reads (2 to 6 s on a map with many layers).
- A satellite map stands on the page sooner after it is drawn: each hexagon is saved only for the zooms it is shown at, about half the bytes, and the tiles are made straight from the drawing (`src/services/h3_layer_persistence.py`, `src/upload/pmtiles.py`).
- A question about the plants of a village, cell, sector or district is answered sooner the first time. Which days the satellites saw the ground without clouds is kept for the whole country on our own disk and added to every night (`src/services/clear_days.py`, job `nightly_clear_days`), and so is Rwanda's part of the yearly land map, which also draws the land cover layer; the pictures are read from the nearer of two archives, with the same numbers (`src/services/sentinel_passes.py`). A place that takes long all the same is said to be still read, and no question goes on to the paid model for being slow. The land cover layer now ends some 40 km outside Rwanda's border.
- The squares of a map no longer stand in line at the sign-in check. A sign-in that was good counts for 10 seconds, on threads of its own, and the row that says who belongs to a company is written when somebody comes, not on every request (150,000 times for four rows by 24 December 2026). Somebody who is blocked or taken out of a company is refused on their next request, as before.
- A drone map is sharp sooner after a zoom. While the map rests, the pictures one step in and one step out are fetched ahead (`frontendts/src/lib/nextPictures.ts`; not for someone who saves data or has a slow connection); a picture seen once stays in the browser for a week instead of being asked about again every 5 minutes; the map server draws four pictures at a time instead of one; and a sharp picture fades in three times as fast. In a test with the delay measured from Rwanda, the blur after a zoom went from 2.9 to 0.6 seconds.
- New drone maps are packed smaller every night at 23:00 in Kigali, to about 40% of their size with the same picture in every pixel (`src/services/map_repacking.py`, job `nightly_map_packing`). A map stays as it is when one pixel differs, when the disk is too full, or when the map server cannot be told.
- The guide for coding agents (`AGENTS.md`) is 19 KB instead of 49 KB, and what it says is true today. The satellite view, the monitoring, the settings and the routing scores moved word for word to `docs/rules/SATELLITE_VIEW_RULES.md`, `monitoring/README.md`, `docs/SETTINGS.md` and `evals/sage_routing/BASELINES.md`. The order to query a code index before every edit is gone: the index was five months old. The `verify` skill is now `verify-app`, because another tool brings a skill with the same name.
- Pillow 12.2.0 is now 13.0.0: every photo that is added is read with it, and 12.2.0 could be made to write past its memory by a harmful JPEG (CVE-2026-112398, CVE-2026-112403, rated critical).
- People meet one helper, Sage. The close looks and the answers about a drone photo no longer name the AI model behind them; before a photo is sent, the screen still says that it goes to an AI model outside Ingabe, and the privacy policy still names the company, now with what is sent for a close look: the photo or pieces of it, its date and roughly where it was taken (`src/test_one_name.py` holds the rule).
- One rail on every page, each thing with its name under its picture: Home, Answers (was Questions), Fields, Ask Sage and Layers on a map; Home, Team and Account elsewhere; along the bottom on a phone. The map's name, its place and Share stand at the top of the map; everything that decides what the map shows is in Layers (borders, hills in 3D and the background were buttons on the map); the right side only moves the map and has "Whole farm". Fields lists every plot found, draws them while it is open, and gives every piece of land the same card.
- Farm answers, the satellite's two layers and a tapped hexagon say what they show in words anyone can read, and give the exact name and figure after them or under "More about this answer": "Green plants", then NDVI 0.52; "The soil is close to its wettest of the past year", then 68%; "1.2 litres of water a day on each square metre", then 1.2 mm. They used to open with the index and its classes ("By greenness (NDVI): 58% cropland or moderate vegetation"). A test reads every answer, on a sharp and a coarse photo, for the words of experts.
- The soil question asks what its answer can say, "Is the soil here acid?", instead of "What is this soil likely short of?". Nitrogen, phosphorus and potassium moved under "More about this answer", which says why they are not judged: no guide fits these estimates yet.
- The crop answer counts every plot on the photo; it left out a field that could not be measured on it.
- The close look at a farm photo is one of the questions in Answers: what to check on the ground. Its list of things to check was kept and shown nowhere; it is now the answer, Sage reads it too, and the places it saw up close are marked on the land with letters, only while that answer is open (they were numbered circles on every farm map, beside the numbers of the plots). It is still taken only when a person who may change the map asks. One that gave no answer now says so and can be asked for again, and a day whose limit is reached says that; both used to look as if nobody had asked. `GET /api/layer/{layer_id}/close-look` is gone: the card `close_look` answers instead, and the `POST` returns only how the look stands.
- Answers say first what the photo tells, then what it cannot, once for each reason. The questions Sage offers are the photo's own. Each question in the list is answered with its own figure: the soil's acidity and the water used are read once for a photo's place, in the background, and kept (`src/services/place_readings.py`); the plant count says how many plants a plot holds as well as how many to the square metre; and whether the crop is greener than some weeks ago is asked only while the satellite has an earlier look to compare with.
- A plot gets a plant count only when at least half of its green things are known to be crop plants; otherwise it says "plants too small to count yet" (nearly bare soil) or "too much other green to count". This limit was set after its test missed its mark (12 of 13 plots; one farm, one flight): it can only take numbers away.
- A map opens on the farm. The background, borders and hills are kept on each person's device; two backgrounds that stamped "API KEY REQUIRED" are gone.
- Someone who may only look at a map sees no button that would be refused (`ProjectResponse.can_edit`).
- The picture on a map's card (`GET /api/projects/{project_id}/social.webp`) is asked for with the same check as the map itself, and kept by the person's own browser, for five minutes.
- What went wrong is said in one look and in plain words everywhere, and never in the colour of a button (gate `ui-colour` in `scripts/check_standards.py`).
- The privacy page names the companies data really goes to.
- The map loads drone and other stored raster layers as WebP tiles (`/api/layer/{id}/{z}/{x}/{y}.webp`). Photos are lossy WebP at quality 90: they look the same as the PNG tiles and are 5 to 11 times smaller (a screen of drone tiles was 5 to 7 MB). Colour layers (NDVI, plant heights) are lossless WebP, every colour as drawn for the legend, and still smaller than the PNG. The tile engine still draws PNG; the app turns it into WebP once, on four threads of its own, and keeps it in the Redis tile cache under `webp:`, which a layer change clears with the rest; a photo's tile already kept as PNG is converted, not drawn again (a colour layer's is drawn again, since its centre was kept grey). The `.png` route is unchanged for anything else that asks for it. Safari on macOS 10.15 Catalina cannot show WebP, so drone layers look blank there; Chrome and Firefox on those Macs show them.
- Use 4-million-pixel direct FastSAM masks for building review and remove the low-precision color-only roof supplement; label candidate confidence as a heuristic screening score rather than a model probability.

### Fixed
- A district is an alert only when its greenness fell by 0.05 or more, besides being unusual for that district. Where the weeks hardly differ a drop of 0.01 counted: all six alerts of 28 December 2026 were drops of 0.01 to 0.04, less than two satellites differ over one place (`STEADY` in `src/services/ndvi_classes.py`, which the farm maps use for "about the same").
- Sage tells the alerts, yield warnings and growth stages of the newest weekly scan. She read the worst 30 alerts of the last month, so an alert was still told after its week's figure had been put right, and a district could have two answers. An alert also keeps the greenness it saw and the one it expected; both were stored empty. A district the scan could not judge is told as unknown, not as well.
- A district whose last weeks were too cloudy is told with its newest known week and date. After 14 days Sage read the satellite again by the old way, with lakes and neighbours in it; a live reading now follows the nightly rule, and an "unknown" is asked again after a day and a half instead of a week.
- The weekly greenness of a district is that of its own land. It was read from the whole box around the district, with its lakes, its neighbours and hazy squares between the clouds, and a picture that saw a corner weighed as much as one that saw everything: Rutsiro read 0.19 in the week of 15 December 2026, its own land 0.48. The weeks since July were worked out again the same way, so old and new weeks can be compared; the drought, yield and anomaly scans read them. A week in which less than 30% of the land was seen is unknown, also when a question to Sage reads it.
- A chat with Sage is now closed to everybody but its owner in the database too. The program always asked whose chat it is, but the database itself let everybody on a shared project read all its chats, and the owner of a map every message on it.
- Sage finds a place in a person's own words: "Show me Gahondo from Nyanza on map" was looked up as one name and answered "There is no Rwanda province, district, sector, cell or village named 'Gahondo from Nyanza on map'" (2026-12-27). The words are now read against the register of 17,414 places (`place_asked_for` in `src/services/admin_boundaries.py`): "from", "on map", "on my map" and "please" are understood, a name that is several places is asked about, and "there is no such place" is said only of a name one letter or two from a real one, or with its level. Other words ("show me my farm", "something in Nyanza") are left to Sage's model instead of being refused. A name not found in the district asked about now brings the nearest names of that district.
- Sage keeps what was said when a tool's answer is long. A list of 420 villages pushed the first question and Sage's own reply out of a chat, and she said "I can't see an earlier answer in this chat". Now the longest tool results are cut first, with a note that says so (`fit_request` in `src/dependencies/sage_turn_request.py`); `LLM_CONTEXT_LIMIT` is for models whose size the app does not know.
- What Brain gives a chat to remember follows the newer rules of gbrain (v0.60.890): a report about a place comes only when that place is named, the newest of each season, with its day, and names are looked for in the messages just before too. "That's not true", said about Gahondo, had brought six drought reports about other places, because the word "true" stands in them. Sage is also told what the places named in a chat are, by the register.
- On a phone the page is as high as what is seen, not as the screen without the browser's bar: the map's name no longer goes under the address bar.
- A page comes back by itself when the server was away, as it is for about a minute at every release, or when a phone lost its connection for a moment. Until now it gave up after seven seconds and stayed broken until it was loaded again: "Couldn't open this map", also over a map that was open and working, a black map, or "You're signed out" to somebody who was not. Now what is on the screen stays, one line says that Ingabe is not answering, and it is asked again every five seconds (`frontendts/src/lib/serverAway.ts`). A window left open through a release says that Ingabe was updated and loads the new one on the way to another page (`frontendts/src/lib/newVersion.ts`).
- With the 3D hills on, a map opened black and stayed so until somebody scrolled: the app moves the farm clear of the key before the hills have come, and MapLibre then kept the ground at 0 m, with the land drawn far above the camera (`frontendts/src/lib/followTheGround.ts`).
- A chat that was deleted is forgotten by every browser that had it open. Until now such a browser asked for it again and again and showed "Chat connection lost. Reconnecting…" (107 refused connections in a week, all for one chat); that notice is now only for a chat that is still there (`frontendts/src/lib/chatConnection.ts`).
- On a phone the key of a satellite map no longer covers the farm when the map is switched on after the page has opened: the farm moves out from under it. Somebody who has zoomed in stays where they are.
- Stop ends only one's own answer. It was kept per map, so with two people asking Sage on one map, one person's Stop could end the other's answer.
- A note a person asks Sage to save goes on a page that person alone can read. It could land on a page the whole company reads.
- A drone map (or any other picture put on a map) is stored once, however often and by whomever it is uploaded. Only the optimised file was shared between identical uploads; each upload kept its own original, also after its map was deleted, and on the live server 26 copies of four drone maps took 67 GB. The original is now kept under its own fingerprint, which names no person or project, and every map with that photo points at it (`keep_one_original` in `src/services/photo_content.py`). What a person says about their land stays with their own map. `scripts/keep_one_original.py` does the same for the photos that were already there.
- A new drone map takes about a third less space and is ready in about half the time, with the same picture: each pixel is stored as its difference from its neighbour, on four cores instead of one (`src/services/map_packing.py`, now the one place that says how a map is packed). `scripts/repack_maps.py` packs the maps already stored smaller still (40% of the space in a test on a piece of a real map), compares every pixel before anything is replaced, and keeps each map's name, so its fields, counts and answers stay.
- With the 3D hills on, every change of the map's style threw the whole map away and built it anew, and reported an error each time: MapLibre 5.18 cannot take the hills off while it compares two styles. They now come off just before the change and go back on after it (`changeStyle` in `frontendts/src/lib/StyleBridge.ts`, the only way the app changes a style).
- Going back from "Light streets" to another background left the map blank until the page was loaded again: the street map's plain colour stayed on top of the new picture. All of the old background now goes (`onBackground` in `frontendts/src/lib/background.ts`). With the hills on, a change of background also still built the map anew, because the new style was made from the old one, hills included; `changeStyle` takes them out of it.
- A page left open during a release crashed just before it loaded itself again for the new files. It now waits for them. A file that stays missing ends in a message; before, the page could load itself again without end (`frontendts/src/lib/lazyPage.ts`).
- Sage says when an answer is not whole. A reply the AI model did not finish (cut at its length limit, or ended for another reason) was shown and kept as if it were complete; it now ends with a line that says so. A tool call that was cut half-written was run with no arguments, which for most tools means all of Rwanda; it now goes back to the model, which sends it again. An empty reply is no longer kept in the chat. Both show in the log of Sage's turns as "Reply cut short" and "No answer". In the live log since 16 December no answer had been cut: the longest of 48 used 689 of the 4,096 tokens allowed.
- A map of a farm with outlined fields comes to rest. Every small change on the screen handed the map a fresh copy of the same outlines; the map then drew everything again, the screen followed the map, and that made the next copy: 60 pictures a second on a map nobody touched, which kept the reader's computer busy and slow. Outlines are now given to the map only when they are others (`frontendts/src/hooks/useOutlines.ts`).
- Places are drawn where they are. A layer with few points was stored so coarsely that the map moved them: one photo by 158 m, two farms 70 km apart by 3.9 km, 20,000 points across Rwanda by up to 108 m. Points are now kept at zoom 14 or closer (under 1 m, `PLACES_ZOOM` in `src/upload/pmtiles.py`). Layers added before keep their old tiles until they are made again.
- A phone's photo that the phone itself was not sure about no longer lands kilometres away in silence: it stands with the surer photo taken moments before or after, or its card says how far off it may be (`settle_places` in `src/services/photo_inspections.py`). Photos on one spot can each be opened: the card steps through them.
- A map opens no closer than a field's width. On the globe MapLibre forgets the closest zoom it was asked for, so a map holding one photo, or photos of one plant, opened half a metre wide (`frontendts/src/lib/keepZoomLimit.ts`).
- Photos taken on the ground show from the start on a farm that has a drone map. They were hidden with the places the drone's own photos were taken from (`shownAtFirst` in `frontendts/src/lib/openingView.ts`).
- A photo tile that arrives cut short is asked for once more (`frontendts/src/lib/cutTiles.ts`). The browser took it as whole, its picture could not be opened, and the photo kept a hole there until the page was opened again.
- Two alarms rang for nothing. "Restarted more than twice in the last hour" counted deploys, some of them twice; it now counts only a container that stopped by itself (the alarm, the Health page and Grafana). "More than 1 in 5 maps hit an error" rang for a single error in a quiet hour; it now takes two.
- The insurance report says how many of a crop's drought limits were checked, which were not, and why, to every reader and to Sage. With only some of them checked it said "SAFE" and "progressing normally. No intervention needed"; it now says that no limit was crossed but not all could be checked. The limit on plant cover seen by radar is named as one that Ingabe does not measure.
- The usage statistics (PostHog) hold no name a person gave: no words, labels or addresses of what is pressed, only its kind, its place on the page and, for the map's tools and questions, a name of ours (`data-ph-capture-attribute-button`). A new button is covered by itself (`frontendts/src/lib/analytics.ts`).
- The app can be used without a mouse in more places, and by people who hear the page. A plot's card or an answer takes the focus when it opens and gives it back to its row (`frontendts/src/hooks/useCardFocus.ts`), a window gives it back to the button or menu that opened it, and Sage's steps open from the keyboard; before, the place was lost each time. The map and its buttons show when they are selected. Every page has its own title (not sent with the usage statistics, for on a map it is the farm's name: `property_denylist` in `frontendts/src/lib/analytics.ts`). The whole page is no longer a stop for the Tab key that opened the file dialog. The makers' names on a light map can be read, and buttons are 44 px high on a phone (40 where tower photos are marked). Outlining a field still needs a mouse or a finger.
- GitHub's type check (`basedpyright` in `lint.yml`) can fail again, for the first time since 2026-02-22: it had kept its list of known errors by writing it anew from the code it was about to check. `scripts/check_types.py` checks the code a change starts from in the same run instead, and fails when the change adds an error to product code. The list `.basedpyright/baseline.json` is gone.
- An insurance report that had no drought limit to check (no crop named, none for that crop and season, or no measurement arrived) says so and why, for every reader. It recommended starting a claim ("Payout conditions likely met"), rated itself 50 of 100, and gave a payout risk against 100 mm of rain, which is no crop's limit. The projected rain is still told, without a payout risk. The same goes when the limits can't be read from the database: six stand-in limits that belong to no crop took their place, and could say "payout likely" too. Sage is told the same; it was told that such a report is about maize.
- The insurance report finds a crop's limits however the crop is written: "Irish potato", "sweet potatoes" and "bean" found none.
- `GET /api/maps/{map_id}/render.png` names the layers it could not read this time in the header `X-Layers-Not-Read`; the picture came without them and without a word.
- A soil report or a harvest list added as a PDF is read, typed or scanned, up to 20 pages. Claude's service takes no PDF, so each page goes as a picture with the text the file holds; every PDF failed before. Where a scanner's app has put its own reading into a scan, the picture is what counts. A photo of a page that is too large for the service (over 7.5 MB, or 8,000 pixels a side) is made smaller, and one whose name says another kind of picture than it is gets its right name; both failed too. A file is opened in a process of its own (`src/services/document_pages.py`) and given up after 45 seconds, so that a damaged one cannot hold up the app. It is sent once per click (a refused one went twice), one that takes over 100 seconds is given up in plain words, and the same file added again counts once. Long lists are read to their end (tried up to 45 lab samples and 170 harvest rows; 30 samples or 80 rows were cut before), and a document that cannot be read is refused in plain words.
- When Sage answers in words a question that needs a look-up, it tries once more with its tools. Claude's service refused every such second try, so Sage kept the first answer (`guard_request` in `src/dependencies/sage_turn_request.py`, now the same for the app and the routing test). A second try that is cut off leaves the first answer standing.
- A search in the Brain is also made in three other wordings, which fit farms, towers and the people who work with them. Claude's service refused every rewording, and nothing said so. A search waits at most 10 seconds for them.
- An answer that a model did not finish is neither used nor kept: in close looks, plot looks, documents, questions people ask, chat names, search wordings, database notes and Sage's second try (`llm_cache.finished_text`, `finished_json`, `finished_calls`). A close look asks such a question once more, and an answer that was kept empty before is asked for again.
- Only a layer you may change can be put on a map (`PUT /api/maps/{map_id}/layer/{layer_id}`).
- A map's card on Home shows the map as it is now. Its first picture was kept for good, so a card went on showing a photo that had been replaced; it is now drawn again when a layer, its place, its look or colours, or the background has changed. The dots where single photos were taken are left out of it when the map has a photo of the whole land, which they covered. A picture that had to be drawn without its photo, or without a layer from somebody's own database, because that could not be read just then, is drawn again an hour later. A drawing that does not end is stopped after a minute, and a database that does not answer is given up after nine.
- A plot is drawn with its own number: a plot renumbered by hand was still drawn with its old one.
- One wrong value kept in a browser no longer stops the map from opening, and one tool that breaks no longer takes the map away: Answers, Fields, Ask Sage and Layers each say so in their own place while the map and the others go on.
- A lost connection is said in the open, under the map's name (it stood behind the question box and, on a phone, over the zoom buttons), and a browser that cannot draw the map says so instead of showing black.
- What you look at stays in view. On a phone the map moves up beside an open tool or a tapped thing's card, and back when it closes; before, they lay over the farm. One thing is open at a time: a tapped photo's card gives way to a field or plot you pick and to a line you draw. A tapped photo's dot stands out in amber among the others, "Zoom to it" stops while the land around it is still seen, and a list is back where you left it after a card, with what you had unfolded.
- The question box says what a question is about: the plot or field that is picked, or the photo you tapped. Before, a tapped photo went along with every question and only an icon without a name told so, and under Ask Sage a picked field was not said at all.
- Signed-in pages no longer hang for minutes after the app restarts. After each restart, the first time Sage's abdication guard ranked tools it embedded the ~55 tool descriptions in Ollama, all at once, on the event loop's shared thread pool (12 threads on the server). On the server's CPU one text takes 3-5 s and a crowd of them up to 60 s each, so the pool stayed full for minutes, and sign-in checks (`asyncio.to_thread`) waited behind it: pages that need sign-in hung while pages that need none answered at once (19 Dec 2026, after two restarts). A warm-up that timed out kept nothing and started again on the next guarded answer. Ollama's calls now run on two threads of their own (`brain_embeddings._ollama_pool`; two at a time was the fastest measured: 8 texts in 17 s, four at a time 34 s), so a caller that stops waiting leaves at most two calls running instead of twelve, the calls not yet started are dropped when one of them fails (they used to run anyway), and the warm-up sends one description at a time and keeps each, so it holds one of the two threads at most and resumes where it stopped; a description that fails is left for the next warm-up while the others go on, and three failures in a row (Ollama down) end the warm-up with one warning.
- A layer's old map tiles no longer come back after the layer changes. A tile still being drawn from the old photo when the layer changed was kept after the change had cleared the layer's tiles, and every view got it for up to 7 days; the same could happen after a rollback. Kept tiles are now named with the version of the layer they were drawn from (its `last_edited`, to the microsecond: `{fmt}:{layer}:{version}:{z}:{x}:{y}`), so a tile of an older version is never read again and expires on its own, and the tiles drawn ahead when an optimised photo is ready are kept under the version that step wrote. The same version is in each tile's check tag (ETag) and in the tile address the map asks for (`?v=`), now to the microsecond, so two changes within one second no longer leave a browser on the first one's tile. Vector tiles had a second cache inside `fetch_mvt_tile` under the same names; it is gone, and the route keeps what it kept (an empty tile for 5 minutes). When this deploys, tiles kept before are not read: each is drawn again on its first view, once, and the old copies expire within 7 days. WorldCover and remote COG tiles keep their names. Renaming a layer moves its `last_edited` too, so its tiles are drawn again on their next view, once (a rename used to keep them). Making a photo's optimised copy on demand (opening its `.cog.tif` before the background copy is ready), or linking one already stored, now moves the layer's version as well: tiles drawn before from the raw upload, black where the photo has no picture, were kept by browsers and could stay in the tile cache.
- A new colour layer (NDVI, plant heights) no longer shows grey tiles at its centre for up to 7 days: the tiles drawn ahead when its optimised copy is ready were the tile engine's grey drawing, which the map itself never uses for colour layers. They are no longer drawn ahead.
- Map tiles that need sign-in are no longer marked for shared caches. The Cache-Control middleware gave every tile reply (`.png`, `.webp`, `.mvt`, `.pmtiles`, `.pbf`) `public, s-maxage=3600`, including a layer's tiles and a map's picture, and the satellite-picture tiles (`/api/cog-tiles/`) that Sage draws from our own layers, so a CDN such as Cloudflare was allowed to keep one for an hour and hand it to the next request for the same address, signed in or not, and to keep doing so for up to an hour after someone's access was removed. It also turned a tile route's own `no-cache` (a stand-in while the real tile cannot be made) into a cacheable reply. Tiles that need sign-in are now `private, max-age=300` (the viewer's browser only, 5 minutes as before; the ETag keeps rechecking cheap), a route's own `no-cache`, `no-store` or `private` is kept, and only tiles of public data (basemaps, land cover, satellite pictures from public addresses) may still be kept by the CDN; the satellite-picture route sends a tile drawn from one of our own layers `private`, and its blank stand-in when such a tile cannot be drawn `private, no-store`. A layer's tile routes no longer claim `public` themselves: the middleware is the one owner of tile caching and replaces any other Cache-Control a tile route sets. A layer's GeoJSON is `private` too. Error replies now say `no-store` unless their route said otherwise: with nothing said, Cloudflare keeps a 404 or 410 at an address that looks like a file for 3 minutes, so the "not found" answered to someone who may not see a layer could reach the layer's owner in place of its tile. The stand-in sent when a basemap preview or a project's link-preview picture cannot be drawn is `no-cache`, so it does not outlast the failure. A reply that renews or removes someone's sign-in cookie is `private, no-store` whatever its route said (a basemap tile is public data), so no shared cache can keep that cookie and hand it to the next request.
- WorkOS sign-outs while working (13 on 2026-10-06, each logged as "refresh denied: invalid_jwt" about 3 ms after WorkOS answered the refresh with 200). WorkOS' clock ran 0.5-0.9 s ahead of ours, so PyJWT, with no leeway, took each fresh token as not yet valid, and the SDK's refresh then dropped the new tokens with the old refresh token already spent. Token checks now allow 60 s of clock difference, and the refresh is ours: the new cookie is sealed before it is checked, and if the check still fails the request gets 503 with the new cookie instead of a sign-out. Requests sharing an expired cookie share one refresh outcome, so one tile can no longer delete the cookie another just renewed. The chat WebSocket handshake no longer refreshes (it could not send the new cookie back); it closes with 4401 and the page refreshes over HTTP, then reconnects. WorkOS being unreachable answers 503, not 401, so a network blip no longer sends the page to the sign-in screen. Every signed-out path logs its reason.
- Sign-in fails closed under WorkOS. With `AUTH_PROVIDER=workos`, a request carrying any `Authorization: Bearer` header or WebSocket `?token=` skipped WorkOS and fell through to the old Clerk check, and with a WorkOS key missing it fell through to `MUNDI_AUTH_MODE=edit`: an anonymous request created a map as the shared user (verified on the old code). WorkOS now decides alone; missing keys answer 503 (WebSocket 1011).
- Brain source errors no longer keep credentials: URLs in `brain_sources.last_error` lose their `user:pass@` and query string (an API key in `?token=` was stored in plain text, readable by anyone who can read the source table). Ported from #4.
- The nightly database backup never produced a backup: pg_dump as the app user failed on the brain tables' forced row-level security, the MinIO client download now returns 410, and the container restarted in a loop after the first failure. It now dumps with `--enable-row-security` (the app user with no user/partner context sees every row: same counts as the superuser on all 24 protected tables), installs Alpine's `minio-client`, keeps the nightly cron running if a run fails, and its pruning works with busybox `date` and `grep`.
- Sage's Brain graph tools (`brain_graph_query`, `brain_trajectory`) were described in the prompt but offered only through Hermes; in the normal chat loop a call to them failed the turn. They are now regular tools, and the chat loop runs any tool without its own branch through the shared legacy-shim handler.
- Tool descriptions that contradicted the code: field health named Sentinel Hub (it reads Sentinel-2 L2A from Digital Earth Africa), satellite search named Landsat (Sentinel-2 only), four tools named a DuckDB cache (PostgreSQL). Yield risk now says it is a vegetation trend, not a yield in tonnes.
- `run_weather_ingest.py` no longer logs part of the CDS API key.
- The training manual describes the app as it is: drone and map uploads, documents for Sage, the admin outlines, and what Sage answers from which data.
- Runtime and deploy audits use the container virtual environment.

## [0.5.5.1] - 2026-07-12

### Added
- Add a local runtime audit that proves FastSAM, GeoLibre, Life-Harness, Hermes gating, database delivery, and explicitly excluded engines instead of inferring readiness from installed packages.
- Add ordered procedural workflow evidence so raster analysis validates its source, executes the selected engine, validates outputs, persists artifacts, and verifies frontend delivery before reporting a visible result.

### Changed
- Run deterministic Rwanda boundary, FastSAM, and raster routes before optional Hermes reasoning; keep Hermes off by default and restrict its enabled tools to Ingabe-owned toolsets.
- Align FastSAM's internal and chat timeouts with measured full-orthophoto runs, while enforcing the strict displayed building-confidence threshold above `0.65`.
- Make Docker Compose the supported local runtime and GitHub the source/CI publication target; remove retired Hetzner, Sliplane, Render, nginx, and production-server deployment paths.

### Removed
- Remove the direct Forge3D runtime dependency and keep only its optional adapter contract; continue excluding HarnessX, bulk third-party skills, Clay, TerraMind, and SAMGeo from the operational path.

### Fixed
- Verify persisted raster layers can be retrieved from MinIO and the database before Sage claims users can see them, and return a truthful delivery failure otherwise.
- Replace repeated full Brain table scans with bounded aggregate queries so health and statistics checks complete against the real local dataset.
- Prevent local frontend authentication from redirecting project routes to an unavailable port by passing the correct Vite Clerk variables during image builds.

## [0.5.5.0] - 2026-07-11

### Added
- Add persisted, filled FastSAM review masks for buildings, trees, roads, crops, field boundaries, and bare soil across tiled full-resolution orthophotos, with strict 0.65 building confidence and bounded inference time.
- Add scheduled public satellite discovery for Earth Search, Planetary Computer, and Copernicus Data Space, with durable retry-safe cursors and pipeline evidence.
- Add authenticated remote COG layer persistence so satellite results survive reloads and remain traceable to their source scene and provider.

### Changed
- Make raster analysis follow an explicit procedural flow: validate the source, tile and segment it, classify and deduplicate masks, enforce confidence and coverage limits, persist reviewable polygons, and report only measured results.
- Restore the complete locked geospatial runtime for Dagster, STAC, GeoParquet, Iceberg, COG tiling, LAZ point clouds, document ingestion, and satellite connectors while keeping Torch CPU-only in the production image.
- Reduce Docker build context from roughly 2 GB to under 1 MB of changed inputs by excluding the local GitNexus index, and remove undeclared runtime package overrides.

### Fixed
- Parse Rwanda administrative prompts such as "show me the sectors of Nyanza" by selecting the requested place instead of filler words.
- Prevent FastSAM mask timeouts, duplicate tiled polygons, global-size mask allocations, crude raster fallbacks, and misleading capped counts from reaching users as confirmed buildings.
- Enforce exact trusted HTTPS hosts for remote COGs, reject private or forged URLs, preserve authoritative provenance, and allow project editors to attach styles only to maps they can edit.
- Keep JWKS fallback bounded by cache age, isolate background workers during tests, serialize nested vector attributes safely, and replay missed WebSocket messages reliably.
- Validate nested frontend map responses, retain layers through reload/auth races, restore responsive map controls, and remove unsupported Clay similarity tool exposure.
- Repair reproducible container startup for Uvicorn, DuckDB, Dagster, LAZ decompression, and OpenTelemetry; dependency audits now report no known Python or npm vulnerabilities.

## [0.5.4.1] - 2026-06-25

### Added
- Route uploaded orthophoto object-candidate analysis through FastSAM masks, refining them with raster evidence for roof/building, road/track, tree, crop/vegetation, field-boundary, bare-soil, and water review polygons.
- Ship the FastSAM small checkpoint with the local/Docker runtime and mount it in Compose so development containers can use the same object-mask path.

### Removed
- Remove the Clay/Qdrant visual-similarity pipeline, TerraMind/TerraTorch dependencies, and SAMGeo/segment-geospatial routing remnants from the raster object workflow.

## [0.5.4.0] - 2026-06-23

### Fixed
- Prevent cancelled Sage background work from leaving the chat stuck on "Sage is thinking..." by recording failure telemetry, sending a final stream-done event, and showing a plain retry message.
- Make GeoLibre runtime proof and pipeline-evidence writes resilient to root-owned Docker cache volumes, with app-owned cache initialization and fallback cache paths.
- Harden local Docker startup by reusing the Bitnami MinIO client, disabling Redis protected mode on the internal Compose network, and allowing `REDIS_IMAGE` overrides for local recovery.
- Stop Vite dev dependency scanning from indexing the local `opensrc` source cache.

## [0.5.3.1] - 2026-06-23

### Fixed
- Clarify capped raster object results so Sage says how many review marks were shown, not how many houses or objects were counted.

## [0.5.3.0] - 2026-06-22

### Added
- Sage can now run GeoLibre-Rust/Whitebox-backed geoprocessing through a generic runner, including Open Buildings-style vector conversion and satellite raster index smoke flows with PostHog and pipeline-evidence proof.
- Uploaded-raster house, road, crop, tree, and boundary questions now route to visible object marks first, while keeping satellite imagery, spectral indices, H3 zones, and known vector datasets available as supporting context.
- Dagster now includes a GeoLibre runtime probe so scheduled evidence can show whether Rust geospatial tools are available and producing outputs.

### Changed
- Sage explains raster object results in plain language: likely roof/house shapes are a reviewable map estimate, H3 cells are area/zone summaries, and backend names stay out of normal answers unless the user asks for diagnostics.
- Open Buildings exposure planning can hand small vector extracts through GeoLibre conversion so building context and raster/satellite context can share the same processing path.

## [0.5.2.1] - 2026-06-22

### Fixed
- Persist raster object/building candidate results as real PMTiles vector map layers, so users can see the mapped polygons instead of only receiving an inline chat summary.
- Make Sage's raster object replies point to the visible `Object Candidates - <layer>` vector layer and clearly describe counts as likely candidate polygons, not confirmed houses.

## [0.5.2.0] - 2026-06-21

### Added
- GeoParquet is now the primary vector analytics artifact for uploads and generated H3 insight layers. Vector processing writes a GeoParquet copy alongside PMTiles, stores the S3 key and analytics metadata, and DuckDB queries prefer the GeoParquet path before falling back to GeoPackage.
- Browser-side DuckDB-WASM is now a real bundled dependency instead of a Vite stub, with a loader and smoke test proving the app resolves the actual `@duckdb/duckdb-wasm` package.
- Rust geospatial acceleration work for rasterd/geokernel, H3 overlap, raw drone TIFF tile fallback, H3 insight persistence, Forge3D mesh benchmarks, and zoom-adaptive raster/H3 map layers.
- PostHog and pipeline-evidence observability for backend workflows, Dagster/satellite evidence checks, Sage tool lifecycle telemetry, and raster/H3 processing visibility.
- Sage/Hermes geospatial tools for rain impact, Sphere flood impact, spatial engines, raster-H3 context, Open Buildings exposure planning, render snapshots, Telegram/WhatsApp senders, Kinyarwanda voice, and partner skill filtering.
- The upstream Life-Harness repo is pinned as a submodule at `external/life-harness`, with Hermes/Sage adopting its runtime harness pattern for pre-execution tool validation, explicit tool contracts, repeated-tool-call blocking, and task-relevant agriculture procedure retrieval.
- PESTEL analysis docs and operating notes for shifting the same geospatial intelligence system across agriculture, housing, environment, and infrastructure contexts.

### Changed
- Vector analytics now treat GeoJSON/GeoPackage/Shapefile formats as ingest inputs, not the long-term analytics store. PMTiles remains the rendering artifact; GeoParquet is the query artifact.
- Live Sage map previews now gzip large GeoJSON layer updates over the WebSocket when that is smaller than raw JSON, while keeping GeoParquet as the analytics artifact.
- Raster object candidate replies now distinguish likely building/roof candidate polygons from confirmed house counts, so Sage does not overstate what an orthophoto-only screening pass proves.
- Server-side map snapshots and social previews generate inline PMTiles URLs with the internal S3 endpoint so Docker renderers do not try to fetch `localhost:9000`.
- Renderer output is now validated after MBGL runs; empty PNG output becomes an explicit 500 with renderer diagnostics instead of silently producing blank previews.
- H3 spatial insight persistence now reuses the shared vector processing path, so H3 layers get the same PMTiles and GeoParquet metadata as uploaded vector layers.
- Hosted Sage/Hermes returns to Nemotron Super 3 (`nvidia/nemotron-3-super-120b-a12b:free`) through `OPENAI_BASE_URL=https://openrouter.ai/api/v1`; local Docker keeps `ollama:gemma4:12b-it-qat` for offline/no-API operation.
- Local QAT tool-call hardening: Hermes now keeps strict tool schemas for Gemma/Ollama, and the Gemma smoke test uses explicit required-field descriptions for `field_name`, `risk`, and `action`. This fixes the earlier `{"action":"scout"}` incomplete-argument failure observed on 2026-06-11.

### Fixed
- Added missing `pydantic-settings` and `psycopg2-binary` project dependencies to the `uv` lock path so local `uv run pytest` imports match the Docker/runtime environment.
- Fixed compressed GeoJSON preview replay after map style refreshes, so Sage-added vector layers remain renderable after basemap/style changes.
- Fixed pipeline evidence tool schemas to keep strict required-field compatibility for Sage/Hermes tool calling.
- Fixed map snapshot tests and MBGL renderer tests around the new internal-S3 render path.

## [0.5.1.0] - 2026-05-14

### Added
- RLS partner-isolation hardening across 10 tables: `WITH CHECK` clauses on the brain writeside (`brain_pages`, `brain_content_chunks`, `brain_tags`, `brain_raw_data`, `brain_timeline_entries`, `brain_page_versions`, `brain_links`, `brain_files`) prevent INSERT spoofing of `owner_uuid`. `brain_pending_hooks` and `brain_ingest_log` gain an `owner_uuid` column with a `NULLIF(current_setting('app.user_id', ''))::uuid` default plus a tenant-isolation policy. `brain_entity_refs` policy switches to `AS RESTRICTIVE` so partner-isolation's public-access branch can't OR-defeat owner scoping. `maps`, `map_layers`, `map_styles`, `chat_messages`, and `postgis_connections` get matching tenant-isolation policies wired through to `app.user_id`.
- Two new tables as Phase 3/4 scaffolds, unused by code yet: `alert_subscriptions` (per-partner cron-driven snapshot reports → existing WhatsApp/Telegram sender pipeline; `src/cron/sage_alerts.py` is the planned consumer) and `partner_skills` (per-partner tool allowlist for Sage runtime to filter the LLM's tool payload).

### Changed
- Existing RLS policies that join via `ANY(uuid[])` rewrap `current_setting('app.user_id', true)::uuid` with `NULLIF(..., '')` so INSERTs under empty-GUC admin context no longer throw `invalid input syntax for type uuid`.

### Notes
- All new policies are inert on production today because `mundiuser` still has `BYPASSRLS` (rolsuper). They become active once `mundiuser` is downgraded to a non-superuser app role — a separate operational change tracked outside this PR. Landing this PR now reconciles main with prod's already-running schema (prod alembic head was already `c1d2e3f4a5bc` from a prior bind-mount migration apply) and gives the policies a soak window before the BYPASSRLS flip.

## [0.5.0.0] - 2026-05-04

### Added
- Sage's analytical tools now paint the map. Ask "show me NDVI in Cyampirita" or "any flood damage in Eastern Province?" and Sage paints the actual layer instead of just typing back numbers. Two new tools — `display_layer` (raster overlays from public COG URLs) and `display_geojson_layer` (vector polygons with categorical fills) — backed by 28 typed style presets covering soil chemistry, vegetation indices, drought, soil moisture, evapotranspiration, SAR backscatter, food security IPC phases, insurance trigger scores, and visual similarity gradients.
- 12 existing analytical tools retrofitted to surface map output: `get_soil_properties`, `get_soil_moisture`, `get_evapotranspiration`, `evaluate_insurance_trigger`, `interpret_raster_health`, `analyze_rgb_field`, `find_stress_zones`, `find_similar_tiles`, `detect_water_bodies`, `detect_flood_extent`, `compute_zonal_stats`, `get_food_security_alerts`, `get_alos_l_band_stats`. Each now returns a `displayable_layers` or `displayable_geojson` payload that Sage dispatches via the new display tools.
- AOI grounding for every spatial tool call. New `<CurrentAOI>` system block synthesizes the user's spatial focus from `selected_feature` (parcel clicked on map) → `viewport_bounds` → country default. Sage stops defaulting to district names when a parcel is selected.
- Drone multispectral display path. `describe_user_raster` surfaces a 6-hour presigned COG URL plus per-band style hints for known layouts: 4-band [R, NDVI, NDRE, alpha] drone exports auto-suggest band 2 (`ndvi_band` style) and band 3 (`ndre_band` style); single-band NDVI/NDRE rasters auto-detect from filename. Multispectral with unknown band semantics asks the user to confirm.
- New raster style presets: `ndvi_band`, `ndre_band`, `sar_backscatter_db`. New vector style presets: `insurance_composite_score`, `field_health`, `rgb_field_health`, `stress_zones`, `outline`, `water`, `flood_extent`, `similarity_score`, `food_security_ipc`.
- COG tile router (`/api/cog-tiles/{z}/{x}/{y}.png`) gains a `single_band` rendering mode with per-request `colormap`, `rescale`, and `band_index` params. Reads any band of any public COG and renders it with a colormap, regardless of the source raster's intended band layout.
- Frontend handler in `ProjectView.tsx` for the new `add_geojson_layer` WebSocket action. Renders a fill + stroke layer pair per source, using a MapLibre `step` color expression keyed off categorical stops.

### Changed
- `cog_tile_router` `single_band` mode now uses rio-tiler's `ImageData.mask` instead of hardcoded `band == 0` for nodata. Fixes an issue where valid bare-soil pixels (NDRE ≈ 0), at-mean anomaly z-scores (z = 0), and 0°C temperature pixels would render as transparent holes in the new style presets. iSDAsoil rasters keep masking 0 correctly because their COG nodata tag says so.
- `pool.py:get_async_db_connection` and the related read-replica/sync helpers now thread `viewport_bounds` through to `map_state.get_system_messages` so the AOI block reflects the actual user view at the time of the chat turn.

### Deferred
- CYGNSS family display (service computes water_fraction from netCDF in-memory but doesn't preserve a rasterio transform to vectorize from). Service-level change required.
- `compare_rasters` display (diff lives in numpy memory, no public URL). Would need to write the diff to S3 first.
- Hyperspectral support. `describe_user_raster` does not auto-suggest layers for >>10 band cubes. Would need a dedicated tool to pick RGB-equivalent bands from spectral cubes.

## [0.4.0.0] - 2026-05-02

### Added
- Phase 1 raster interpretation tool surface for Sage. Five mechanical tools (`describe_user_raster`, `compute_zonal_stats`, `get_value_distribution`, `read_pixel_at`, `find_stress_zones`) plus three semantic verdict tools (`interpret_raster_health`, `compare_rasters`, `evaluate_insurance_trigger`) that turn drone NDVI/RGB orthophotos into queryable insurance-grade verdicts.
- Phase 2 visual similarity search via Clay v1.5 foundation model + Qdrant. New Sage tool `find_similar_tiles` lets a user point at a stressed patch in one drone flight and surface visually similar tiles across all their other rasters. Embeddings are auto-generated when COG conversion completes; partner-isolated by default.
- Brain pipeline now runs entirely on local infrastructure. Embeddings switch from OpenAI `text-embedding-3-large` to local Ollama `nomic-embed-text` (768-dim), removing the cloud auth dependency for partner-internal documents and silencing the upstream 401 storm.
- Brain timeline auto-write from Phase 1 verdict tools and Phase 2 Clay status, so every Sage tool call leaves a permanent trace on the relevant `raster-{layer_id}` brain page.

### Changed
- Replaced Milvus standalone with Qdrant 1.17.1 for Clay tile embeddings. Single Rust binary, ~50-100 MiB resident vs Milvus's ~180 MiB plus bundled etcd/minio. Same public API in `qdrant_client.py` so call sites needed only import-line changes.
- Insurance Intelligence Engine refactored: 638-line gut renovation removing pre-Phase-1 prototype paths in favor of the composition layer that ships in this PR.
- Drone orthophoto rendering now serves at full resolution with no edge flicker, even for large uploads (multi-gigabyte COGs handled cleanly through proxy_request_buffering).
- All Sage chat completions now route through `OPENAI_BASE_URL=https://ollama.com/v1` with `gemma4:31b` as primary and `ollama:qwen2.5:7b-64k` (local) as fallback. Frees ~12 GB on the Hetzner box that previously hosted Milvus.

### Fixed
- Brain maintenance scheduler stops crashing on every tick. Frontmatter is now defensively parsed when arriving as a JSON string, and `embed_all_stale` SELECT applies the same partner-aware filter that `get_page` applies, eliminating the "page not found" WARN spam at ~36 lines/min.
- Brain hook processor (which runs every 30s in each of 6 uvicorn workers) now uses `pg_try_advisory_lock` to ensure only one worker per tick runs the embed cycle, mirroring the per-source ingest job pattern.
- pgvector dimension migrated from `vector(1536)` to `vector(768)` with HNSW index rebuilt for the new Ollama embeddings.
- Multiple Sage tools converted to strict-mode arg models (Field(...) sentinels) to match OpenAI tool-calling format.

### Removed
- `src/services/milvus_client.py` and `milvus/*.yaml` configs. Milvus standalone container retired in favor of Qdrant.

## [0.3.0.0] - 2026-04-24

### Added
- Insurance Intelligence Engine (`src/services/insurance_engine.py`) — composition layer connecting 7 existing satellite/weather services (CHIRPS rainfall, crop calendars, dry spells, NDVI anomaly, NDVI concordance, WaPOR ET, WaPOR soil moisture) into unified parametric insurance reports for BK Insurance.
- Four audience-specific formatters: farmer (WhatsApp-ready), insurance worker (trigger assessment table), agronomist (technical + recommendations), scientist (full JSON with methodology and provenance).
- Growth-phase rainfall accumulation connecting CHIRPS daily precipitation to crop calendars, splitting the growing season into planting/vegetative/flowering/grain_fill/maturity phases with per-phase cumulative totals.
- Parametric trigger evaluation engine loading thresholds from `insurance_triggers` table (data, not code) so BK Insurance can customize per district without engineering involvement.
- Alembic migration `a1b2c3d4e5f7` creating `insurance_triggers` table with 568 seed rows covering 52 crops across Seasons A and B. Check constraints, composite unique index, and `updated_at` trigger.
- New Sage tool `get_insurance_intelligence` registered in `tools.json` and wired in `message_routes.py` with Brain persistence (put_page + timeline entry) for audit trail.
- `brain_service.py` `put_page()` extended with `access_scope` and `partner_id` parameters for future partner isolation support.
- 162 unit tests covering pure functions, async mocked integration, and migration integrity.

### Fixed
- Status string mismatch in insurance engine made `accuracy_components` dead code. Seven upstream service checks compared against `"ok"` when services return `"success"`, so weather accuracy metrics (POD/FAR/HSS/CSI) were silently dropped from every report. Now properly hoisted from nested `components.binary_accuracy.overall_binary`.

## [0.2.1.1] - 2026-04-21

### Fixed
- Partner users asking Sage questions now see their own private documents. The org context from Clerk was not flowing through to the 4 brain database connections in `send_map_message()`, so the `app.partner_id` GUC was never set during chat interactions.

## [0.2.1.0] - 2026-04-18

### Added
- ALOS-2 PALSAR-2 L-band SAR service (`src/services/alos_palsar.py`) via Digital Earth Africa STAC, with annual 25m gamma-naught mosaics, HH/HV ratio, and multi-year temporal variation. Sees through clouds and into canopy for biomass and structural monitoring.
- NASA CYGNSS GNSS-R service (`src/services/cygnss.py`) via NASA CMR + PO.DAAC using earthaccess auth. Exposes 9km/36km soil moisture and 1km watermask products. Returns `auth_required` gracefully when Earthdata credentials are missing.
- Five new Sage (LLM) tools wired through `src/geoprocessing/tools.json` and `src/routes/message_routes.py`: `get_alos_l_band_stats`, `get_alos_temporal_variation`, `check_cygnss_availability`, `get_cygnss_soil_moisture`, `get_cygnss_watermask`.
- 24 mocked unit tests in `src/services/test_alos_cygnss_services.py` covering the gamma-naught conversion, band stats, ALOS + CYGNSS service methods, and full tool-registration integrity (tools.json schema, message_routes dispatch, system prompt capabilities).
- Capability and data-attribution entries for the two new sensors in `src/dependencies/system_prompt.py` so Sage can cite sources correctly.

## [0.2.0.0] - 2026-04-17

### Added
- Brain ingestion Phase 0: per-source APScheduler cron jobs that fetch HTML content on a schedule and write it into the brain as pages with full partner-scoped access control
- HTML fetcher with conditional GET (ETag / Last-Modified), robots.txt compliance, per-host rate limiting, and exponential-backoff retry
- Source registry + config builder that materializes DB rows into typed SourceConfig objects (public/partner_internal access scopes)
- Normalizer that persists FetchedContent as brain_pages + brain_timeline_entries atomically in a single transaction, so partner_internal content cannot leak as public on a mid-write crash
- Postgres advisory-lock coordination (pg_try_advisory_lock on a per-source key) so uvicorn's 6 workers don't multiply every cron tick by 6
- Concurrency + cost guardrails module for future OCR (semaphore, token-bucket rate limit, Redis daily-budget counters, per-source 40% cap)
- scripts/deploy.sh rsync-based deployer for the Hetzner prod host with bounded boot-health poll (`--since` log scan, 120s deadline)
- 17 brain tests covering scheduler happy path, all-items-failed stamping last_error, paused-source skip, unknown-fetcher-type no-op, advisory-lock contention, partner isolation, and concurrency guards

### Fixed
- Scheduler held one asyncpg connection for an entire ingest run; split into dedicated lock-holder + per-item pool connections so slow HTTP fetches no longer starve the writer pool
- Advisory lock released only via implicit session close; under lifespan shutdown(wait=False) or future PgBouncer transaction pooling this stranded the lock indefinitely. Now explicitly unlocked in finally, guarded by lock_held
- Scheduler recorded fetch_success when every item in a run crashed (items_fetched=0, items_failed=N), masking broken sources behind a green last_success timestamp. Now calls record_fetch_failure on all-items-failed runs
- write_page's three writes (put_page, UPDATE access_scope/partner_id, add_timeline_entry) ran without a transaction; wrapped in `async with conn.transaction():` so access_scope is never NULL between steps (RLS treats NULL as public)
- deploy.sh used `sleep 8` + `docker logs --tail=200 | grep` which false-failed on cold starts and could match a previous container's log. Replaced with bounded poll against container Up status + `docker logs --since ${DEPLOY_START_TS}`

## [0.1.0.0] - 2026-04-13

### Added
- Postgres-native knowledge brain (gbrain) for Sage AI, with full CRUD, keyword/hybrid search, timeline, entity graph, tags, versioning, and spatial queries
- 3 new Sage tools: search_brain, get_entity, add_observation for querying and updating the knowledge brain
- Brain context injection into every Sage chat message (spatial-aware, 2000-token budget)
- Background hook processor that auto-creates brain pages from vector and raster layer uploads
- Brain embedding pipeline with text chunking and OpenAI text-embedding-3-large (1536 dims)
- 10 brain tables via Alembic migration with Row Level Security
- 19 brain unit tests covering service CRUD, search, spatial queries, and hook processor helpers
- SAR-based water body detection from Sentinel-1 radar imagery, works through clouds and vegetation canopy for aquaculture pond monitoring
- Flood extent delineation by comparing pre/post SAR imagery for insurance claim validation
- SAR-to-NDVI prediction using 30-day Sentinel-1 backscatter trajectory when Sentinel-2 optical imagery is blocked by clouds
- Shared Sentinel-1 RTC access layer via Planetary Computer STAC (gamma-naught backscatter, VV/VH polarizations)
- Weather accuracy engine for agricultural insurance with multi-model fusion, terrain correction, and GPM satellite calibration
- WaPOR evapotranspiration, soil moisture, and FEWS NET food security tools
- DE Africa STAC integration as free fallback when Sentinel Hub credentials expire
- Satellite analytics service for vegetation index time series
- Vitest framework with 19 auth token lifecycle tests for frontend
- 27 unit tests for SAR service pure-computation functions

### Fixed
- Missing await on async _create_layer_summary_page in PMTiles fallback path (brain hook processor)
- Missing import for get_async_db_connection in brain context injection (was silently failing on every chat message)
- WebSocket 403 storm and infinite spinner when Clerk session expires
- Auto-refresh expired presigned S3 URLs that cause 403 tile errors
- TokenManager consolidates Clerk JWT refresh, prevents blank tiles on tab return
- Style.json refetch oscillation from stale TanStack Query cache
- Guard selectFeature against deleted sources and auto-reload on stale chunks
- Degrade broken MVT layer queries to 422 with actionable error instead of 500
- Force-refresh Sentinel Hub OAuth token on 401 to recover from server-side revocation
- FEWS NET service crash bugs (HTTP errors, type coercion, scenario matching)
- Prevent Sage from fabricating data update schedules via DataFreshness system prompt section

### Changed
- Agri indices now route through DE Africa (free) with Sentinel Hub fallback
- Satellite analytics route through DE Africa to bypass SH token expiry
