# Registered parcels: rules

Owner: `src/services/registered_parcels.py`. Switch: `REGISTERED_PARCELS` (off by default). Routes: `src/routes/parcel_routes.py`.
Sage: `src/tools/registered_parcel.py`, and `place_view.py` for a parcel's plants, leaf water and soil.

Roger, 28 December 2026: the Land Authority's map is open data, so no permission is asked for, and the parcels belong in Ingabe
everywhere in the country, as districts, sectors, cells and villages do. The Fields panel goes by them.

## What it does

The registered parcel is the smallest level of places: province, district, sector, cell, village, **parcel**. In every farm project:

- **On the map** the parcels are drawn from zoom 15.5, wherever in the country the reader is, farm land told apart by a quiet
  green. Their numbers and sizes are written while Fields is open, while a parcel is open (not over an answer, which has
  numbers of its own), or on a map without a drone photo; over a farm's own photo they stay away otherwise. Layers has the switch "Parcels" (on until somebody turns it off).
- **A tap, or its number** (`3/01/11/04/1554`; `3/1/11/4/1554` is read too) opens its card: size first, then the number with a button
  that copies it, village, cell, sector, district, land use plan, centre, and the day the map was read. The line at the top of the map
  ends with it, and the question box asks about it. The land around the open one is dark.
- **On a phone** (Roger, 2026-12-28: "we can't see parcel right") the land comes first: a tap brings the parcel up as large as the
  room lets it, with a little of its neighbours, and what is known of it is one low strip (number, size, village and cell); a tap on
  the strip shows the rest. Closing it leads back to where the reader was, unless they or Sage moved the map since; and a sheet that
  closes does not bring the map back to the parcel then. The box with the name of a village stays away while a card is open, and lines
  and numbers are larger than on a computer (`ParcelStrip.tsx`, `ParcelLines.tsx`).
- **Fields** starts from the land: how many farm parcels are in view and how much that is together, then each parcel with its fields
  under it. A field stands under the parcel that has most of it; the card of a parcel lists every field that lies on it, with how much
  of one that lies on several. Without a drone photo the largest parcels in view are listed.
- **A field's card** says which parcel it lies on.
- **What is not known is said.** "No field on it yet" is said only once it is known which parcels every listed field lies on; until
  then the card says that it is looking, or that it cannot look just now, and the fields stand in their own list. A count of a view
  that is not all there begins with "At least". The page asks a map that is away again by itself, every minute.
- **Sage** opens a parcel by its number and says how green it is, how much water its leaves hold and how wet its soil is, as for a
  cell. A question that asks no more than that is answered without a model. While a parcel is open, a question is about it; one that
  names a place itself ("where is Gahondo cell?") is about that place, and one that names another level or compares with other land
  ("how green is the village?", "than parcel 2?") goes to the model: it was answered with the open parcel's figure until 2027-01-02.
  With a photo's facts she is told which parcels its fields
  lie on, from what is kept only.

## Rules

1. **The land of a drone photo is its registered parcels** (Roger, 28 December 2026: "Cards should work on valid parcel as well
   instead of working on invalid plots"). Every card, list, download and answer of Sage goes by them; see "On a drone photo" below.
   A field that a person outlined is a different thing: one parcel can hold several and one can lie on several parcels, so a field
   never takes a parcel's size, and a parcel is never counted beside the fields on it.
2. The two maps can lie 2 m apart (`LINES_M`, measured below). A field is said to lie on a parcel when 5% of it (`MIN_SHARE`) is on
   it and stays on it wherever within 2 m the photo may lie. A strip that can vanish with that is no part of the field: the card
   says "Close to the line with 1558". The parcel with most of the field is always named; one that 2 m can take away as well is
   "Too close to its line to be sure".
3. The source is the National Land Authority's public map (geodata.rw), one layer a district and one for Kigali, whose layer does not
   say what land is for. Only a square of the map (a hundredth of a degree, about 1.1 km) or a parcel's number is sent there: never a
   field's outline, a name or who asks. What is not a number as the register writes it (`numbers_in`) is not sent at all: it would
   stand in the register's own question.
4. The public map does not say who owns, rents or insures the land, and Ingabe does not guess it. Sage says so when asked.
5. A map that could not be read whole is said to be away. It is never "no parcels here", and nothing is kept of it.
6. A square is read when somebody first looks there, once for everyone, and kept for 30 days on the cache volume, then read again;
   while the map is away the kept one holds. A parcel in a kept square is found by its number without asking. One that nobody has
   looked at for 180 days is cleared, and so are the oldest beyond 5,000.
7. Go easy on the service: at most two questions at once, whoever asks. A question ends after 60 seconds, and nobody waits longer than
   25 for it; one whose turn comes later than that is not asked any more. After a failure nothing is asked for a minute: of the whole
   service when it is not there, of one district's map when that map fails or one square is too heavy for it. A view asks for at most 16 squares (`MOST_SQUARES`), a drone photo for at most 40 (`MAX_SQUARES`). On 28 December 2026 it answered
   nothing but errors after ten large counting questions sent together by a test of ours. Never count or read a whole layer from it.
8. Shares are said to the nearest 5% ("about 20% of the field"): 2 m moves them by up to 20 points on a field of 200 m².
9. The register's lines are never moved to fit a photo, nor a photo to fit them.
10. A satellite figure of a parcel is made of the 10 m squares that lie wholly inside it, on land, where there are at least four
    (`FIELD_SQUARES` in `satellite_view.py`). A smaller parcel is counted as a small field is (`satellite_view.counts`, since 2 January
    2027): by every square it touches, each for the part of the parcel in it, and its card says "mixed with its neighbours" and Sage how
    much of the figure is theirs. It has none, and both say why, where more than 60% of that would be other land, where less than
    100 m² of it is land, and its leaf water where that is so of the 20 m squares the satellite sees it in. What was measured:
    `SATELLITE_VIEW_RULES.md`, "Which fields get an NDVI of their own". The server alone knows that limit: it is sent with the parcels
    (`told`, `too_small`), and the page has none of its own. A parcel has the same figure on a farm's card, on its own maps and in Sage's
    answer ("One parcel, one figure" there).
11. A parcel's number names its district by itself (`_DISTRICTS`, the statistics office's numbering). Checked on 28 December 2026 with
    one parcel read from each of the 30 districts: all 30 agree.

## On a drone photo (`src/services/photo_parcels.py`)

Until 28 December 2026 Ingabe looked for plots on the photo and numbered them itself. Nobody else knew "Plot 5", and an insurer
insures parcel 3/01/11/04/1554.

1. The photo's parcels are the registered ones with at least half of their land on it (`ON_PHOTO`), roads left out. Those that reach
   on by less are counted and said ("15 more reach onto its edge by less than half and are left out"), never half answered. The register
   can hold a parcel beside the ones it was divided into. That land is the smaller ones' (`_beside_smaller`): the old parcel is left out
   when nearly all of it is theirs, and otherwise has what is left, which is said. Over the 47,841 parcels looked at on 28 December 2026
   land in two parcels at once fell from 51 ha to 2.4 ha, and no land was lost.
2. A parcel's size is the register's own figure, the one on its card everywhere. What is measured on the photo is of the part the photo
   shows, and that share is said wherever the size or a count is said, when it is not all of it ("About 60% of it is on the photo",
   `field_facts.part_said`); a total adds up what is on the photo. The satellite sees the parcel whole, so
   its figure is of the whole parcel (`field_facts.from_above`), the same one that Sage gives for it; where the parcel goes on beyond the
   satellite's picture of the photo the card says "the part on the photo".
3. A parcel goes by its short number ("Parcel 1554"), and by its whole one where two parcels of a photo share the short one. Sage takes
   either; a whole number from another cell is never this photo's parcel of the same short number.
4. Its line is the register's: nobody moves it here. A person names a parcel, says what grows on it, or says that it is no farm land,
   and that is kept under the parcel's whole number: it stays when the register or the photo's edge changes, or a second parcel of the
   same short number comes onto the photo. What was measured is measured again then. What a page sends says which kind of land it
   shows (`/parcels/{number}`, `/plots/{number}`): a page that still shows Plot 3 is refused, and reads the list again.
5. A field that a person outlined stands under its parcel, with its own size, and takes no land from it. It is not a parcel's part in
   any total. A row of the farm's documents that was linked to such a field stays with the field (`record_links.on_fields_first`), and no
   parcel takes the name of a field.
6. Where the register cannot be read, and in places it does not cover, the plots Ingabe found stand in as before, and are called plots.
   They are never mixed with parcels on one photo. A photo that cannot be measured just now keeps its parcels, without figures.
7. The words are changed in one place (`parcel_words.of_parcels`): a card is written once, for plots, and read out for parcels. What a
   person wrote is never changed.

## How well the maps fit (measured 28 December 2026, one farm: Murambi)

The test and its pass marks were written before anything was measured. Witnesses: the parcels, our drone map (no fixed station),
four satellite pictures from Esri's archive (0.6 m squares), Sentinel-2 (10 m), and 3,445 open house outlines (OpenStreetMap,
Google, Microsoft) in an area of 4 km.

| Question | Answer | Pass mark |
|---|---|---|
| The register's coordinates (TM Rwanda, ITRF 2005) turned into longitude and latitude by its service, against our own conversion | at most 6 mm apart on 215,022 corners | 5 cm: passed |
| Registered size against the area inside the drawn line | the same on 8,147 parcels: the register's size is its line's, so it proves nothing about the ground | 1%: passed |
| Do parcel lines cut houses? 1,203 houses drawn on the national aerial photo of 2009 | 3.2% are cut as the maps lie; moving them any way makes it worse, up to 26%. The parcels follow that national photo | none was set |
| Parcels against Sentinel-2, through two satellite pictures | within about 1 m, five days | none was set |
| Parcels against the drone map | the best fit is 0.6 to 1.2 m east and 0.7 to 1.2 m north, each with a range that includes no shift in at least one direction; through the satellites -1.4 to 0.4 m and 0.8 to 1.5 m | two witnesses within 1 m on a shift: failed, so nothing is moved |
| Satellite pictures against each other | up to 2.7 m apart: the weakest witness, and the background of the map | none was set |
| The parcel with most of each of the 21 fields | the same wherever within 4 m the photo lies, for every field | 2 m: passed |

`LINES_M` is 2 m because none of these ways of measuring puts the parcels more than about 2 m from the drone map. Matching single roofs did not work
(too few clear edges) and is not used. Nothing was measured on the ground, and another farm's photo can lie further off: measure it
again there before saying the same. The lines themselves are visible boundaries drawn on the photo of 2009; a path or a hedge
that has moved since is not in them until its owner has it corrected.

## Against the Land Authority's own 1:1,000 map (28 December 2026, Kigali)

The same service holds buildings and roads surveyed at 1:1,000, in greater Kigali only (30.02 to 30.26 E, 2.06 to 1.88 S). None of our
drone maps lies there, so this tests the parcels and the satellite background, not a drone map. Pass marks were written first. Four
squares of 440 m with 1,104 houses; two more squares were left out, as written before, for having fewer than 60 houses.

| Question | Answer | Pass mark |
|---|---|---|
| Parcels against houses: which shift cuts the fewest? | 0.5 m; 25% of the houses are cut as the maps lie, 52% with the parcels 3 m off, 67% at 6 m | within 2 m: passed |
| Parcels against roads: which shift covers the least road? | 0.7 m for all four together (one square alone 2.1 m) | within 2 m: passed |
| The satellite background Ingabe shows (Esri) against the houses' outlines | 0.5 m | within 3 m: passed |
| OpenStreetMap's houses against the official ones, 589 matched | typically 1.5 m apart, no common direction | none was set |

A quarter of the city's houses are cut wherever the parcels lie: walls shared between plots, and houses built across a line. The
parcels and this map can both follow the same national photo, so their agreement is no proof about the ground.

## Villages: the borders in our database are rougher than the official ones

The village is written on each parcel. It is the one of the official borders (`basemap/Villages`, the statistics office's of 2012) for
99.5% of 2,606 parcels at Murambi and 99.3% of 2,077 at Nyamata, and the one of the borders in our database for 93.7% and 96.6%. Our
lines run typically 8 to 24 m beside the official ones, 10% of them more than 32 to 67 m. So a parcel's card and the line at the top
of the map say the village that the register has written on it, never the one our borders give.
