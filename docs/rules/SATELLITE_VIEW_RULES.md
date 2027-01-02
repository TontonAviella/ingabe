# Satellite maps of a drone photo's land: rules

Owners: the measuring in `src/services/satellite_view.py` (plants, soil moisture), `satellite_season.py` (growth, leaf water, a field's year) and `land_slope.py` (slope); which maps there are and what each says in `land_maps.py`; the drawing in `satellite_layers.py`; the night's run in `satellite_ahead.py`. The `reports/` files named below are not in this repository; they are in the parent folder's `reports/`.

In farm projects a question about the crops on a drone photo is answered from the satellite, not from the photo's colours (`show_plants_and_soil_from_satellite`; Roger, 2026-11-22/23; the fast path swaps away from `create_raster_h3_context_layer`, which stays for other screening).

## The five maps, one at a time

| Map | What it is | Source |
|---|---|---|
| Plants · NDVI | each 10 m square's newest clear look, read back up to 180 days until the photo is covered; haze the scene's cloud map misses is screened by the blue band | Sentinel-2 |
| Growth · NDVI | how much greener between the newest whole look and one two weeks to two months before it | Sentinel-2 |
| Leaf water · NDMI | water in the leaves, in 20 m squares, on the newest whole look | Sentinel-2 |
| Soil moisture | 100 m squares, the newest published ten days, placed in the photo centre's own last year | FAO WaPOR |
| Slope | the hillside's, from heights 30 m apart; not one terrace's | Copernicus GLO-30 |

One map shows at a time and the others are one tap away (Roger, 2026-12-23: "how those four are going to appear on map at the same time"). A question puts the map it asks for on the photo (`photo_plots.asked_for`); a question about one field shows that field, with its own figures on its card and its year as a line (`FieldYear.tsx`), because a year is not a map. Roger on the picture of the four maps: "we loved this so much, it tell the story".

## Another day than the newest

Roger, 2026-12-24, on the date in the map's key: "what if someone can choose to change the dates and the numbers changes based on what's that date holds in satellites data with total accuracy". The date is a button (`LandDates.tsx`); `land_days` owns which days there are and what each shows.

- **Only days with a picture are offered**: for plants, growth and leaf water the days of the kept year that saw the whole farm, for soil moisture every ten days of the last 13 months, for slope none. A cloudy day is not on the list and nothing is worked out between two days.
- **A day is one person's look.** It is drawn on that screen alone from its own source, never saved on the map, and the next visit starts on the newest. The key says the day in the accent colour and what the newest reads.
- **Figure, date and map change together.** The map's own layer gives way once the chosen day is drawn, never before.
- **Sage answers an earlier time from the same days** (`land_days.compared`, `months_back` or `day` of her tool): both dates and both figures in one sentence, the word (greener, drier) decided by code ("When two days are called different", below). "Last month" is a month before the newest reading, so the soil is set beside the same ten days. A time before what is kept is said, never answered with another. Such questions cost no model where the words settle the time (`sage_routing._months_back`, `_day_named`); others go to the model.
- **A field's newest figure has the field's own day** (`FieldWords.day`). Clouds hid 22 of 149 fields of one farm on its newest day (2026-12-24): each is compared and told by the day it was seen, and on the map its figure has that day beside it once it is another moment than the photo's (`OLDER_AFTER_DAYS`).
- **Words of time that the code does not read for certain go to the model** (`sage_routing._ANOTHER_TIME`): "on October 23" or "in October last year" is never answered with today's map or a guessed day.
- **One farm at a time is on an earlier day**, and its fields' figures go to that farm alone.
- **The newest of a place is looked for, not taken from what lies there.** Beside a map without days of its own (slope, soil moisture) its plants are of the newest clear day, not of the day somebody happened to ask for, which is kept 45 days (`place_land`, 2027-01-02).
- **Checked** on one farm by separate code against the satellites' own files, every day offered: 1,720 figures of fields, none different; 111 of the whole farm, 10 of them different by 0.01, because the app leaves out squares a cloud hid and a strip under one square wide at the photo's edge. Not checked on the ground.
- A photo's shape is never prepared in place (`satellite_view._prepared`): three days of one farm drawn at once ended the whole process.

## When two days are called different

Two clear days of the same land never read exactly alike: thin haze that no cloud map marks makes land look less green. So a change is said in three steps, by the two figures as they are written (`ndvi_classes.step`, `land_days._APART`):

| | About the same, up to | Perhaps, between | Said without "perhaps", from |
|---|---|---|---|
| Plants, and growth | 0.05 | with why: thin haze alone can make it | 0.10 |
| Leaf water | 0.03 | with why: two clear days can read 0.06 apart | 0.06 |
| Soil moisture | 2 points | with why: FAO's first figure is often put right later | 15 points |

- **One step has one word everywhere**: in Sage's sentence, in the key, in the list and on a card. A district's 0.07 was "greener" in an answer and "about the same" in the key until 2027-01-02. The key's strip has one colour for all from -0.10 to 0.10; its word is the finer one (`Measure.called`, `LayerLegend.words`).
- **A level and its word go by the rounded figure**: 0.598 is written 0.60 and is "thick plants" in the sentence too.
- **Measured** 2027-01-02, the marks written first, on pairs of clear days 2 to 5 days apart, when nothing had time to grow. The limits come from 660 pairs at 71 random places and were tried once on 662 others at 74: from 0.10 a change is called where there was none for 3.7 in 100 farms, 4.8 fields and 5.8 parcels, and leaf water from 0.06 for 4.6. From 0.05, as it was before, that was so for 1 in 5 farms. Two better ways of finding thin haze failed their marks and are not used.

## A village, a cell, a sector or a district

A registered parcel (Roger, 2026-12-28) is read as a village or a cell is, by its number, and counted as a field of a farm is ("Which fields get an NDVI of their own", below): by the squares that lie wholly inside it, and with fewer than four of those by every square it touches, said as "mixed with its neighbours". One that is smaller than 100 m² or so narrow that most of what the satellite sees there is other land has no figure, and its card and Sage say why (`docs/rules/REGISTERED_PARCELS_RULES.md`, rule 10).

**One parcel, one figure**: on the card it has on a farm, on its own five maps and in Sage's answer. Soil moisture and slope, whose squares are wider than most parcels, are counted by one function (`satellite_view.by_ground`), growth is the difference of its two written figures (`satellite_season.between`), and both pictures come from the satellite tile of the land's own map zone (`satellite_view.zone_of`). Until 2027-01-02 each way counted for itself: of 28 parcels at Murambi the soil differed for 23 (by up to 2 points), the slope for 13 (up to 3) and growth for 7 (up to 0.03).

Roger, 2026-12-24, on the dates: "this has to work to all over the country to any type of farm that we ask or cell or districts, depends on what the users ask ... system has to sense and know exactly what, where, how map size". All five maps are there for every registered parcel, village, cell, sector and district (`place_land.py`; Sage's `show_plants_of_a_place`, `tools/place_view.py`). Growth and slope were a farm's alone until 2027-01-02, when Roger asked about one parcel and found that the cards only worked for a drone map.

- **Growth of a place is between two of its own pictures**, as a farm's is: the newest and one two weeks to two months before it, each of which saw at least half of the ground, counted only where both saw it. Where there are no two such days the list says so. **Slope of a place** is read from the same heights as a farm's (`land_slope.read`) at the middle of each of its land squares.
- **What was asked for comes first, the other four behind it.** The answer waits for one map only; the others are read once it stands (`place_land.start_reading_others`), show in the key as still coming, and are one tap away. Leaf water is of the same day as the plants, on the same squares; soil moisture is FAO's ten days, of the place's land without its lakes (a sector on a lake read 91% with it and 88% without).

- **The size of the place decides**, nobody has to choose: squares of 10 m to 32 km2, 20 m to 128 km2, 40 m above; one clear day to 150 km2, and above that the middle of a month's clear days, because in 13 months two districts were seen whole on 9 and 17 days. The key and Sage's sentence say which day or month it is.
- **All land is counted, and open water is not.** The borders of the districts along Lake Kivu run into the lake: 20% of the ground inside Karongi's is water, and it was drawn and counted as bare land until somebody looked at the map (0.58 for November 2026 with the lake, 0.63 without). The check by separate code had agreed to four decimals, for it counted the same border: look at the picture too. The water is that of the yearly land map (`worldcover`), and when it cannot be read no figure is made.
- **Forest and towns are counted**, and the key says so: a place's figure is not one crop's.
- **Haze is looked for before a day is offered**, and two pictures are compared only over the ground both saw.
- **The first question about a place reads the weeks it is about**; the rest of the 13 months is read behind it, and the date list says that more is coming. Until then an older picture is not said to be missing. A district's first comparison takes one to two minutes; what was read is kept 45 days.
- **The search for the newest clear day stops at it** (`place_land.for_question`, 2026-12-24): it goes back from today a month at a time, so the first picture it meets is the newest there is, and only a place without one clear day is read over all 13 months. Until then a cloudy sector's first question read them all before it answered (25 to 47 s live, against 13 s for one with a clear December day). A day asked for that has no picture near it still reads them all: the nearest picture can lie on either side.
- **"Last month" of a district is the month before this one**; of a day's picture it is a month before the picture it is compared with. When clouds hid all since and the newest picture is itself of last month (or of the months back that were asked for), both figures are told, the map stays on the newest and the answer says so: on 24 December "last month" of a sector last seen on 29 November showed 23 October. Where no earlier picture can be shown the answer is the newest figure with its date, and why.
- **A plain question costs no model** (`sage_routing._plants_of_a_place`): one named place, one of the maps (how green, water in the leaves, how wet the soil), and a time that the code reads for certain. Any other word sends the question to the model, and so does a change with no time to compare with.
- **The key leads with the land's name** ("One land at a time", below); where a place lies is said in the menu of lands (286 names of cells are shared). Two places, or a farm and a place, never show at once (`landsBeside`).
- **It moves on with the satellite.** Every night at 02:00 in Kigali each place that is on a map is looked at again, as every farm is, and drawn again when there is something newer (`satellite_ahead.draw_places_again`). When no farm has had a pass for 12 days the night's run fails, so that somebody looks: the maps would only go on saying an older day.
- **Checked** by separate code on the satellites' own files, square by square: a village, a cell, a sector and two districts. Not checked on the ground.

## One land at a time, by its name

Roger, 2027-01-02, after he asked Sage about one parcel, tapped "Leaf water" and got the whole farm's: "there's no messy for Users to confuse Cards on different parcels". Until then a farm's key did not say whose it was, and the parcel's two maps lay under Layers as loose files.

- **One piece of land is spoken of at a time** (`landInFocus` in `lib/landMaps.ts`, `LandChoice.focus`): of those whose map shows, the one a person, or Sage for them, turned to last. So the colours on the map are always of the land that is named. The key, its tabs, its dates and the list under Layers all go by it.
- **The key and the list begin with its name**: "Whole farm", "Parcel 5854", "Kivumu cell"; of two farms the name of each drone map. Where the maps of two farms show side by side the key has a block for each, by its name, the one that is spoken of first, and a phone's one line is that one's. Where the map has more than one, the name is a button that leads to the others (`LandPicker`); the same kind of map shows there where it has that, and the map goes to it.
- **An open field or parcel of a farm is read by its own name**: its own figure, word, level and drawing (`ownReading`, `levels[].word`, `fields_at`), on the day that is drawn. Where it has no figure of its own (too small, hidden by clouds that day, or leaf water, whose squares are for a whole farm) the key goes back to the farm's figure, and to the farm's name with it. A farm's figure never stands under a field's name.
- **A parcel's card leads to its own maps at one press** (`ParcelMaps`, `POST /api/maps/{map}/land-maps` with `place`), for who may change the map. Why a parcel has none is said on its card.
- **The maps of a place are in the list of its land**, no longer among the files, and leave the map together ("Take Parcel 5854 off this map").
- **The five maps of the open parcel, or of the place that shows, stand in Sage's panel, over the question box** (`LandInChat`; Roger, 2027-01-02: "that button should be right there in Sage Panel so that it would be easy to spot for users and continue talking with Sage in that regard"): its name, its size, and a button for each map with its figure. One tap shows that map, and the next question is about that land, as the box says ("Ask about Parcel 1552…"). × leaves the land, and the next question is about the whole map. The three questions Sage offers are about it too (`landStarters`), and she answers them, and "how steep is it?", "is it greener than a year ago?" and the like, without a model (`sage_routing._open_land`).
- **What was turned to last wins** (`useOneLand`): opening a parcel or a field takes other land's map off the map, and shows its own in that place where it has one (a field that of its farm); going to other land from the key, the list or a chat closes the card that was open. The map of a farm, a cell or a district stays while a parcel is open: the parcel lies in it.
- **"Whole farm" on the map turns everything back to the farm** (`home`): the view, the key, its tabs, the list and the question box; the open parcel or field is closed, and a parcel's map goes. Every farm whose map had given way to it is back, and none that a person had put away. On a map without a farm the button reads "Whole map" and takes no map off.
- **The map of a farm whose drone photo was taken off** waits to be asked for while there is other land, and is called by its photo's name, never "Whole farm".
- **What a person chose is kept for that project** (`ingabe.landShown`), not for the land wherever it comes up.
- **What shows stays until the next one is there** (`coming` in `useHiddenLayers`): a map that was just made takes the place of the one before when the map's list of layers has it, and not at all when something else was asked for meanwhile.
- **A farm's map opens with the farm**: the map of a parcel or a place that lies on it shows there only to who asked for it (`landShown`).
- **Home's picture of a map** shows the land and the one map that open first, framed on them (`satellite_layers.not_seen_first`, the same rule as the page's `landShown`).
- **All orders of taps and answers were tried** with a TLA+ model of these rules (2027-01-02: one or two farms or none, a field, two parcels and a cell, two maps of each; 387,415 situations): the name, the figure, the colours, the open card and the question are always of one land, and each of eight rules taken away breaks that. A model is not the code, so the real page of a project goes through the same orders, and through 270 random taps, over a made-up server and map (`frontendts/src/test/oneLandAtATime.test.tsx`); each of 17 rules taken out of the page's code fails it.
- **A tap on a satellite map opens the square that was tapped**, and its card leads to the parcel under it ("On Parcel 1553").
- **No layer is drawn before the map's list of layers is there** but the drone map and the ground under it (`lib/layerVisibility.ts`): which maps give way is not known until then, and five of them once lay on top of one another with a key each.

## How they are drawn

H3 hexagons in up to three sizes that take over from one another as the map is zoomed in (Roger, 2026-11-23: 10 m squares under outlined 100 m squares could not be read). None is finer than the data, and all are cut to the photo's own shape, not to its frame. An older look is grey: in colour a month-old look read as a sick crop beside the fresh part.

The colours are calm and go one way, from sand to deep green for plants (Roger, 2026-12-23, on the ones before: "too much bright stupid colors"). Each class of `ndvi_classes` holds whole shades, so a colour never contradicts a word. Growth's middle colour, "about the same", is twice as wide a step as its others.

## The figure and the purpose must be read in a few seconds

Roger, 2026-12-23, on the colours alone on a phone: "you can't see numbers and know what's the purpose in few seconds", and then "you need check that again in computers". So:

- Each of the smallest hexagons has its figure written on it from the zoom at which a hexagon is 26 pixels wide (`FIGURE_PIXELS_ACROSS`): a farm of 3 ha held whole on a phone.
- The map's key leads with the map's name, one large figure for the whole farm, what that figure means ("Thick plants") and what the map measures ("How green and thick the plants are.": not a share of the ground, for 0.70 is no 70%). It is never behind a button, on a phone or a computer. On a phone it is one line while a tool's sheet or the card of a thing on the map is open (on a phone held sideways it steps aside for them), and gone while one field is open.
- While Fields is open each field carries its own figure and the hexagons' figures step aside (`useSpotFigures.ts`). While one field is open the rest of the map is dark, and the key reads that field by its name ("One land at a time", above).
- Every figure is the same number everywhere: the map, the key, the card and Sage read one reading.

## How a figure is counted

Roger, 2026-12-23: "make sure numbers are very accurate in all accounts". Every figure was then worked out again by code that shares nothing with the app's. Every square matched the original files and so did every small field; the hexagons, the farm's large figure and large fields under broken cloud did not. Since then:

- **By its exact share.** A satellite square counts for a hexagon, a field or the farm by the ground they share (`_placed`, `field_shares`). Before, a square counted whole for the hexagon its middle fell in, and figures on the map were up to 0.11 NDVI and 7 points of slope off.
- **On the ground the photo shows.** What is said of "this photo" or the farm is counted over the photo's own shape, not the box around it (`on_land`, `Shown`). The box held 39% other land at one farm. The shape is read before the first figure is said, so none changes afterwards.
- **A picture that could not be downloaded is not one that was seen** (`looked_until`): the next night tries it again.
- **Nothing is said of a hexagon mostly over ground no pass saw** (`HEX_MEASURED`), and a day gives a field a figure only when it saw at least 70% of it (`FIELD_MOST`, below).
- **Rounded once, from the exact value.** Soil moisture kept to a tenth was 87% on the map and 86% on a question card; the year kept in thousandths put one field's growth 0.01 off. What is kept is finer than what is said (`satellite_season.STEPS`), and what is said is kept as it is said.
- **The words say what was measured.** Pale is "least green", not "fewest plants": NDVI did not follow the number of plants (below).

The tests hold each of these against figures worked out one square at a time. Change how a figure is counted only together with such a check.

## The map key

The key (`MapLegends.tsx`) is one quiet card, and more than a list of colours: a strip of the shades with the land's own typical place marked on it (Roger, 2026-11-23, on two lists of thirteen swatches: everything must be professional and minimal, and say what it has to say in a creative way).

**The strip grows into a drawing of what is measured** (`LandScene.tsx`; Roger, 2026-12-24: "it capture the whole story out of infos that you can teach even child ... we wanna see it everywhere"): plants from bare ground to thick, a leaf that fills with water, drops that soak the ground, a hill that gets steeper. The same drawing, small, stands for the map in the key's row of maps, in Layers and beside a field's own figure, always with that land's own reading in it. Rules of the same day:

- **The level steps forward.** "emphasize to show the stage or level that data is at": the land's own reading is drawn larger and nearer, its part of the strip keeps its full colour while the rest steps back, and the levels stand under the strip by name with its own in bold (Bare, Thin, Green, Thick). A level begins exactly where a word of the map begins (`satellite_layers.MEASURES`), so drawing, word and colour cannot disagree.
- **The line under the figure says what is measured** ("How much water the leaves hold."), never what to do about it ("we don't like line like: Pale and brown places grow least: look there first"). On an earlier day it says what the newest reads.
- **It looks like the land, not like a poster**: "blends in with natural ... color doesn't shine too bright but get attention". Earth colours, no glow, no frame. One movement when the reading changes, none for who asked for less motion.
- **An index is never drawn as an amount.** Leaf water is a level from little to much, not "28% full"; soil moisture is a percentage of what the soil can hold, and says so.
- **The chosen day is drawn everywhere in the key**, in the small drawing of the map that shows as well.
- **The land is seen with its key.** On a phone the map is placed under it, also when a map is switched on after the page has opened (`MapDrawer.useRoomForKey`; a reader who has zoomed in is left where they are); a phone too short for both gets the key as one line and the row of maps (`MapDrawer.shortPhone`). The strip gives each colour the same room, so a mark is placed by its colour and not by its value (`_along`). A layer that only lists colours keeps a short list. `DRAWING` is part of each layer's stamp: change the drawing, a key's words or the hexagons' and give it its next name.

## What opens when the map is tapped, and Sage's answer

The same evening, for the same reason: what is tapped on the map opens one quiet card (`FeaturePanel.tsx`), not a table headed "Attribute | Value": a hexagon of the satellite view leads with its reading (`featureReading`: the figure, what it means, the day it is for) and keeps the rest small under it, anything else is a short list; the close-look marks (`CloseLookBubbles.tsx`, styles in `index.css`) are small numbered dots whose picture shows while a pointer rests on them and in the card a tap opens (they were round pictures 46 px wide, each with a badge and a tail, and hid the ground they were pinned to); and Sage's answer for the satellite view (`tools/satellite_view.reply`) is one bold line that says the finding, three short points (plants, soil moisture, what to read with care) and the sources, about half the words of the first answer, which said every sentence the view holds. The points are the view's own numbers in one line each (`plants_facts`/`soil_facts` "short") and its own cautions ("care": ground no pass saw, a look weeks older or newer, haze, and that soil moisture is the season's level); every sentence is still said by the satellite question card. The map's click handler keeps only what is drawn at its zoom (`drawnAtZoom`): MapLibre also answers a tap with layers outside their zoom range.

## The sentences

The sentences (`satellite_view.words`) are measured facts; "together" is said only when greenness has a direction and the soil a place in its year. What was measured first, and what was not (WaPOR follows seasons but failed the rain test; the haze rule was judged by eye at one place), is in the module's docstring.

## Speed and the nightly run

**Saving a drawn map** (`h3_layer_persistence.save_analysis_layer`, 2026-12-24): each hexagon goes only into the tiles of the zooms its size is drawn at, and one zoom on either side, because the map shows the tile above or below until the right one has come. Before, every size lay in every tile: twice the bytes for the same picture (a sector, zooms 9 to 14: no hexagon missing before or after). The tiles are made straight from our own drawing, beside the table for analysis.

A first view took 30 s to 2 minutes in the local containers (2026-11-23: the search for passes 8 s, their cloud maps 5 to 10 s, their bands 17 s, soil moisture 22 s the first time, our own maths under 0.3 s; not yet timed on the server) and a repeat ask under half a second. So views are made ahead: each night at midnight UTC the pipelines' `nightly_satellite_views` goes through the drone photos on maps of farm projects (`src/services/satellite_ahead.py`) and `satellite_view.refresh` keeps a fresh view of each, reading the satellites again only when one search shows a pass newer than the kept view knew of, and soil moisture only when FAO can hold something newer. A view is used for 26 hours (memory and `SATELLITE_VIEW_CACHE_DIR`), to the next night's run and a little over; the app drops its copy in memory when the night has written a newer file. A photo the night has not reached is still started in the background when its question cards are opened (`_warm_satellite_view`; a view with a part missing fails that job, and the deck leaves a failed making alone for 15 minutes so that its 15-second refresh cannot read the satellites over and over). The night also reads the photo's year and slope, and draws the photo's satellite layers again on the maps that have them when the satellite has seen the land since (`draw_again`, 2026-12-23); a map nobody asked for is not put on a photo. A first reading of a year took 121 s (4.6 ha, 2026-12-23), later ones 1 to 6 s; a farm's year takes about 40 KB.

## A village, a cell, a sector or a district

A question about a place nobody had asked about took 20 s to 2 minutes, most of it spent looking which days were clear: the cloud map and the haze of some thirty passes, in archives in America, for each place anew (2026-12-24). That is one small answer a square (seen sharply, through haze, or not) and the same for every place, so it is worked out once for the whole country and kept on the cache volume (`src/services/clear_days.py`), with Rwanda's part of the yearly land map, which says where the lakes are (`worldcover.keep`). The pictures themselves are not kept: the two bands of the day that is shown are read when somebody asks.

- **A place's other maps are read behind its list**: opening the list starts one job per place (`place_land.start_reading_others`), from the route itself, never from a thread: there is no event loop there, and a job written down as running with nothing behind it says "making" for ever. Why a map did not come (the archive was away, or no clear day in 13 months) is noted for 15 minutes (`place_land.why_not`), so the open list, which asks every 2 seconds, says it and leaves it alone. A month's picture that lacks an unreadable day is kept by the days that are in it: its own layer finds it, and the next question reads the whole month again.
- **A night in which one measure cannot be read** draws the others and still names the place as failed (`place_land.newest`, `draw_places_again`): the alarm says so, and the map keeps its day.
- **A picture that was taken back is not shown** (`withdrawn_pictures`, 2027-01-01): each night ESA's public list of the last 90 days is set beside ours, and a picture that is gone there is left out of every search of ours. Only the country's box is sent. On 1 January it had taken back five pictures of 20 October 2026, none of them on a map of ours. A picture of the last 3 days is late, not withdrawn; when more than a tenth of ours are missing the list is what is wrong and nothing is left out; 14 days without an answer fail the night's job.
- **"new" beside the date** is for somebody who comes back after a newer picture (`frontendts/src/lib/lastSeen.ts`): the browser keeps, for itself, the newest day it has shown of each land. The word stays until they leave, and the first visit says nothing.
- **Kept up every night**: `nightly_clear_days` (23:40 UTC, 01:40 in Kigali) adds the passes since, newest first, then what is still missing of the 13 months. The last 4 days are asked of the archives with every question as well, so an answer never waits for the night to know a new pass. The run fails, and the alarm says so, when an archive has not answered for longer than those days or when most passes could not be read.
- **Two archives, one set of numbers** (`src/services/sentinel_passes.py`): Earth Search in America and the Planetary Computer in the Netherlands hold the same passes. The near one writes its reflectances 1,000 higher and has no averages of its own that match, so its 10 m squares are averaged here. Compared on 22 files over a cell, a sector and a district: every square the same. A file one of them cannot give is read from the other.
- **Haze is judged in squares of 20 m for every place**, so one map of a pass serves them all. A square of 40 m counts when no part of it was under cloud and half of it or more was free of haze. That gives a cell the NDVI the 40 m rule gave, to 0.0003 typically and 0.0017 for 95 of 100 (197 cells, 3 days); asking it of all four parts read 0.003 greener, for bare ground looks like haze. In a village (10 m squares) the figure moves by 0.0002 to 0.0006 typically, 0.004 for 95 of 100.
- **What is kept carries the name of the rule that made it** (`clear_days.RULE`): give it another name with every change to how haze or cloud is judged, and the nights make it anew. A file is read back before it counts, for on a full disk one is cut off without an error and then says that nothing was seen.
- **The copy of the land map is as large as the archive's file**, empty outside Rwanda: a reader lays its grid over the whole file, and over a smaller one 2% to 60% of the squares of a drawn map were others.
- **A slow place is said, not handed on**: after `place_view.WAIT_S` the reader is told that the reading goes on. Before, the question went to the paid model after 120 s, which read the same place again.

## The same view in the card, the field panel and Sage

**One body (2026-11-23):** the same kept view is read by three more surfaces, none of which reads a satellite (`satellite_view.ready`): the question card `satellite` ("How are my plants and the soil doing, seen from the satellite?", `drone_cards._satellite`) says `satellite_view.words`' own sentences, and its first question for Sage, "Show it on the map", is worded so the fast path puts the map on the photo with no model (naming NDVI in it would send it to the model; a test holds the wording); each field's facts (`field_facts.FieldFacts.satellite_said`, `satellite_note`) carry the field's own NDVI, the middle of the 10 m squares lying wholly inside its outline on the newest day that saw at least 70% of them, or for a smaller field a mixed figure (below), with the soil moisture of the 100 m square under the field's middle said as the season's level; the field panel shows those sentences and Sage's `get_drone_photo_findings` gives `from_satellite` per field.

## How passes are searched

The pass search is one plain HTTP request (`STACService(use_pystac=False)`): about 1 s against about 4.5 s through the catalogue client, with the same passes, days and addresses (measured three times on the Cyampirita box, 2026-11-23).

Where two of the satellite's tiles cover a photo, it starts with the one of its own map zone, as a place's picture does, and keeps the one it started with (`Plants.tile`, `Season.tile`, 2026-12-23). Both tiles get every pass, but their values were about 0.01 apart at Huye, and at the seam of two map zones their squares do not line up: chosen anew from one night's passes, a photo's figures could change with no change on the land, and its year stop growing with no error. A year is searched in parts of 80 days, because one search gives at most 250 passes.

## What was tested

Tested the same day with bars written first (`reports/satellite_open_items_PREREG_2026-11-23.md`): at 11 other farming places (boxes of 108 ha, three also at 9 ha, both satellite zones) a whole view was made every time, every square had a clear look, the kept NDVI equalled a separate read of the same files on every square, and the hexagons covered the box; a first view took 85 s to 4 minutes there in the local container (11 to 74 s for the small boxes). At 5 of those 11 places the main look was the older one and a newer look covered 6% to 40% of the box in the same colours, so the sentences now say so (`parts["newer"]`).

## One moment in colour

How to draw it was decided the same evening (Roger: work on it): one moment is in colour, the day most of the photo was seen with looks within two weeks of it, and a look two weeks or more from it is grey whichever side it lies on, with the legend's note saying which ("an older look", "a newer look", "seen on another day"), the hexagon's note and a field's own figure saying it too. The day in colour stays the one most of the photo shares and is not swapped for the newest: the coloured part is then never less than the largest day's share (45% to 97% at the 11 places, read from their "Seen" sentences) and no share of the photo decides by a point or two which day is the picture. The cost: where clouds let the newest pass see only a part (5% to 40% of the box at 7 of the 11 places), that fresher part is the grey one. Not seen by eye on a real photo: Cyampirita, the one photo there is, has only an older look.

## Which fields get an NDVI of their own

A field with at least 4 whole squares inside its line (`FIELD_SQUARES`) has a figure of its own, on a day that saw at least 70% of those squares sharply (`FIELD_MOST`). A smaller one, from 100 m², has a mixed figure: every square it touches, counted by the part of the field in it, said as "mixed with its neighbours", and none where more than 60% of it is other land (`MIXED_MOST_NEIGHBOURS`). Tested with bars written first (`reports/satellite_accuracy_2026-12-23`): 379 real plot shapes laid 12,953 times at 14 places against the sharp figure of the same ground, bar 0.03 typical and 0.06 for 90%. Fields of 100 to 150 m² are typically 0.018 off (90% within 0.054), of 300 to 500 m² 0.009 (0.026); up to 60% other land passes, 60 to 70% fails. Growth uses the same rule on both days.

Registered parcels are counted by the same rule since 2027-01-02. Round Murambi, where the middle parcel has 667 m², 33 in 100 had a figure before and 93 in 100 have one now. Tested with bars written first, on 1,671 real parcel outlines at 13 places in 13 districts: growth over 9,597 tries is typically 0.001 to 0.004 off (90% within 0.014), and leaf water, counted on the satellite's own 20 m squares (`LEAF_M`), typically 0.003 to 0.010 over 13,346 tries (90% within 0.030); the word on the card was another one in 1 to 4 of 100. Then the five figures of 28 parcels were worked out again by code that shares nothing with the app's: 123 figures, none different by more than the rounding of its last digit, and the same word every time. Such a parcel has one figure, so its map is one colour and no hexagon divides it (`land_maps.one_figure`).

The 70% (2026-12-23): until then any 4 squares gave a day a figure, whatever the field's size, so under broken cloud one field read 0.08 on its card and 0.53 in its own year line, each from another corner. Tested with the same bar (`PREREG_3_partly_clouded_fields.md` there) with real cloud edges over 27,957 fields at 5 places: with 60 to 70% of the squares seen 90% were within 0.080 (fails), with 70 to 80% within 0.057, with 90% or more within 0.013. The figure a field gives is the newest of its year (`land_maps.words_of_fields`, the one way to a field's words), or the view's when that is newer, so the card, the map and the year line say the same.

On the Cyampirita photo 87 of 445 plots hold 4 whole squares and get an NDVI of their own, 46% of the plots' land (196 hold none): the first rule tried, a square's middle 7 m inside the line, failed its own test by dropping squares that lie wholly inside along a straight edge, and was replaced by exact geometry (`_whole_squares`).

## What the figures do and do not say (2026-12-23, bars written first)

- An outline drawn 5 m off moves a field's NDVI by 0.022 to 0.035: passes.
- Landsat 8/9 puts places in the same order (0.95 and 0.96) but reads bare soil 0.07 higher; one place failed the bar of 0.05 by 0.006. Never set a Landsat figure beside a Sentinel-2 one.
- NDVI does not say how many plants there are (0.15 against the plant counter, not related). Only the counter counts.
- Leaf water puts the squares in nearly the order NDVI does (0.84). Where it differs has not been checked against leaves.
- Nothing here was checked on the ground.

## Routing tests

Through the model with no shortcut (`--model-only`, 30 drone and satellite cases, 3 repeats, $0.32): the six satellite questions 6 of 6, the 22 drone, weather and history questions 21 of 22 with none sent to the satellite view by mistake; `p-grvi-2` and `p-grvi-3` (greenness of an orthophoto) went to `describe_user_raster` first. The full routing eval was then rerun on this branch (9a45d7dc, 2026-11-23, the baseline's settings, 3 repeats, 1,116 model calls, $3.64, no errored case), with bars written first (`reports/sage_full_routing_PREREG_2026-11-23.md`): 97.4% (332/341, 95% interval 95.1-98.6), right first tool with valid arguments 96.7% (263/272), plain words when no tool fits 100% (69/69), chains finished 93.8% (45/48), 8 cases unstable, drone and satellite cases 27 of 28 (`ds-03` reads the photo's findings where it should count the plot). On the 316 cases unchanged since the baseline run it is 97.2% → 97.5% (+0.3 pp, 95% interval -1.0 to +1.7; 3 fixed, 2 broke on 2 of 3 tries: `mt-capabilities-then-ask`, `obs-weather-03`): the satellite work did not change Sage's routing. The rise in the headline figure since the baseline (93.1%) is 16 corrected cases and 9 new ones, not Sage. Weakest: coordinates (2/4).
