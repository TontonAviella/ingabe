# Satellite view of a drone photo: rules

Owner: `src/services/satellite_view.py`; layers in `src/services/satellite_layers.py`, the nightly run in `src/services/satellite_ahead.py`. The `reports/` files named below are not in this repository; they are in the parent folder's `reports/`.

**Satellite view of a drone photo** (`show_plants_and_soil_from_satellite`, `src/services/satellite_view.py`, layers in `satellite_layers.py`): in farm projects a question about the crops on a drone photo is answered from the satellite, not from the photo's colours (Roger, 2026-11-22/23; the fast path swaps away from `create_raster_h3_context_layer`, which stays for other screening).

## The two layers

Two saved layers, each with its own switch: NDVI on every 10 m square (each square's newest clear Sentinel-2 look, read back up to 180 days until the photo is covered; haze the scene's cloud map misses is screened by the blue band) and FAO WaPOR soil moisture in 100 m squares for the newest published ten days, placed in the photo centre's own last year.

## How they are drawn

Both are drawn as H3 hexagons in up to three sizes that take over from one another as the map is zoomed in (Roger, 2026-11-23: the first drawing, 10 m squares under outlined 100 m squares, could not be read); none is finer than the data, hexagons are cut to the photo's frame, an older look is drawn in grey (in colour a month-old look read as a sick crop beside the fresh part), and soil moisture is a fine outline in one ink with a small figure and nothing filled, so the plants show through and a tap inside reaches the plants hexagon (Roger, 2026-11-23, on rims 4.5 pixels wide in five blues with bold black figures, and a legend of two lists of thirteen swatches: immature; everything must be professional and minimal, and say what it has to say in a creative way. Across one photo soil moisture spans a point or two of its bands, so the blues said nothing the figure did not).

## The map key

The map's key (`MapLegends.tsx`) is one quiet card with a block for each layer, and a block can be more than a list of colours (`plants_legend`, `soil_legend`): the plants' is one strip of the shades with the photo's own middle square marked on it, soil moisture's is one figure with a gauge of where the photo's readings sit in the range of the year before; both say the sentences' own numbers (`middle_ndvi`, `soil_spread`, `soil_year_place`). A layer that only lists colours keeps a short list. On a phone the key waits behind a "Legend" button. Layers drawn the old way stay as they were until the photo is asked about again (`DRAWING` is part of each layer's stamp).

## What opens when the map is tapped, and Sage's answer

The same evening, for the same reason: what is tapped on the map opens one quiet card (`FeaturePanel.tsx`), not a table headed "Attribute | Value": a hexagon of the satellite view leads with its reading (`featureReading`: the figure, what it means, the day it is for) and keeps the rest small under it, anything else is a short list; the close-look marks (`CloseLookBubbles.tsx`, styles in `index.css`) are small numbered dots whose picture shows while a pointer rests on them and in the card a tap opens (they were round pictures 46 px wide, each with a badge and a tail, and hid the ground they were pinned to); and Sage's answer for the satellite view (`tools/satellite_view.reply`) is one bold line that says the finding, three short points (plants, soil moisture, what to read with care) and the sources, about half the words of the first answer, which said every sentence the view holds. The points are the view's own numbers in one line each (`plants_facts`/`soil_facts` "short") and its own cautions ("care": ground no pass saw, a look weeks older or newer, haze, and that soil moisture is the season's level); every sentence is still said by the satellite question card. The map's click handler keeps only what is drawn at its zoom (`drawnAtZoom`): MapLibre also answers a tap with layers outside their zoom range.

## The sentences

The sentences (`satellite_view.words`) are measured facts; "together" is said only when greenness has a direction and the soil a place in its year. What was measured first, and what was not (WaPOR follows seasons but failed the rain test; the haze rule was judged by eye at one place), is in the module's docstring.

## Speed and the nightly run

A first view took 30 s to 2 minutes in the local containers (2026-11-23: the search for passes 8 s, their cloud maps 5 to 10 s, their bands 17 s, soil moisture 22 s the first time, our own maths under 0.3 s; not yet timed on the server) and a repeat ask under half a second. So views are made ahead: each night at midnight UTC the pipelines' `nightly_satellite_views` goes through the drone photos on maps of farm projects (`src/services/satellite_ahead.py`) and `satellite_view.refresh` keeps a fresh view of each, reading the satellites again only when one search shows a pass newer than the kept view knew of, and soil moisture only when FAO can hold something newer. A view is used for 26 hours (memory and `SATELLITE_VIEW_CACHE_DIR`), to the next night's run and a little over; the app drops its copy in memory when the night has written a newer file. A photo the night has not reached is still started in the background when its question cards are opened (`_warm_satellite_view`; a view with a part missing fails that job, and the deck leaves a failed making alone for 15 minutes so that its 15-second refresh cannot read the satellites over and over). The night draws nothing and touches no map.

## The same view in the card, the field panel and Sage

**One body (2026-11-23):** the same kept view is read by three more surfaces, none of which reads a satellite (`satellite_view.ready`): the question card `satellite` ("How are my plants and the soil doing, seen from the satellite?", `drone_cards._satellite`) says `satellite_view.words`' own sentences, and its first question for Sage, "Show it on the map", is worded so the fast path puts the two layers on the map with no model (naming NDVI in it would send it to the model; a test holds the wording); each field's facts (`field_facts.FieldFacts.satellite_said`, `satellite_note`) carry the field's own NDVI, the middle of the 10 m squares lying wholly inside its outline on the one day most of them were seen, said only when there are at least 4 (`FIELD_SQUARES`; a square on the edge takes in the neighbours), with the soil moisture of the 100 m square under the field's middle said as the season's level; the field panel shows those sentences and Sage's `get_drone_photo_findings` gives `from_satellite` per field.

## How passes are searched

The pass search is one plain HTTP request (`STACService(use_pystac=False)`): about 1 s against about 4.5 s through the catalogue client, with the same passes, days and addresses (measured three times on the Cyampirita box, 2026-11-23).

## What was tested

Tested the same day with bars written first (`reports/satellite_open_items_PREREG_2026-11-23.md`): at 11 other farming places (boxes of 108 ha, three also at 9 ha, both satellite zones) a whole view was made every time, every square had a clear look, the kept NDVI equalled a separate read of the same files on every square, and the hexagons covered the box; a first view took 85 s to 4 minutes there in the local container (11 to 74 s for the small boxes). At 5 of those 11 places the main look was the older one and a newer look covered 6% to 40% of the box in the same colours, so the sentences now say so (`parts["newer"]`).

## One moment in colour

How to draw it was decided the same evening (Roger: work on it): one moment is in colour, the day most of the photo was seen with looks within two weeks of it, and a look two weeks or more from it is grey whichever side it lies on, with the legend's note saying which ("an older look", "a newer look", "seen on another day"), the hexagon's note and a field's own figure saying it too. The day in colour stays the one most of the photo shares and is not swapped for the newest: the coloured part is then never less than the largest day's share (45% to 97% at the 11 places, read from their "Seen" sentences) and no share of the photo decides by a point or two which day is the picture. The cost: where clouds let the newest pass see only a part (5% to 40% of the box at 7 of the 11 places), that fresher part is the grey one. Not seen by eye on a real photo: Cyampirita, the one photo there is, has only an older look.

## Which fields get an NDVI of their own

On the Cyampirita photo 87 of 445 plots hold 4 whole squares and get an NDVI of their own, 46% of the plots' land (196 hold none): the first rule tried, a square's middle 7 m inside the line, failed its own test by dropping squares that lie wholly inside along a straight edge, and was replaced by exact geometry (`_whole_squares`).

## Routing tests

Through the model with no shortcut (`--model-only`, 30 drone and satellite cases, 3 repeats, $0.32): the six satellite questions 6 of 6, the 22 drone, weather and history questions 21 of 22 with none sent to the satellite view by mistake; `p-grvi-2` and `p-grvi-3` (greenness of an orthophoto) went to `describe_user_raster` first. The full routing eval was then rerun on this branch (9a45d7dc, 2026-11-23, the baseline's settings, 3 repeats, 1,116 model calls, $3.64, no errored case), with bars written first (`reports/sage_full_routing_PREREG_2026-11-23.md`): 97.4% (332/341, 95% interval 95.1-98.6), right first tool with valid arguments 96.7% (263/272), plain words when no tool fits 100% (69/69), chains finished 93.8% (45/48), 8 cases unstable, drone and satellite cases 27 of 28 (`ds-03` reads the photo's findings where it should count the plot). On the 316 cases unchanged since the baseline run it is 97.2% → 97.5% (+0.3 pp, 95% interval -1.0 to +1.7; 3 fixed, 2 broke on 2 of 3 tries: `mt-capabilities-then-ask`, `obs-weather-03`): the satellite work did not change Sage's routing. The rise in the headline figure since the baseline (93.1%) is 16 corrected cases and 9 new ones, not Sage. Weakest: coordinates (2/4).
