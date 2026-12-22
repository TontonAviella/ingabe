# Field outlines from taps: rules

Owner: `src/services/field_taps.py`. Switch: `FIELD_TAPS` (off by default). Prepare: `src/services/field_prepare.py`, by itself.

## What it does

On a drone photo of a farm project, a person taps a field. They get up to three outlines, pick one, may correct it
with up to six more taps ("this part too" / "not this part"), and keep it with its area in hectares.

## Rules

1. The heavy half of the model (Segment Anything ViT-H) never runs inside a request. It runs once per photo, by itself
   after the upload or when Fields is first opened, in a low-priority process of its own, one photo at a time
   (`scripts/prepare_field_taps.py` does the same on another machine). It reads a fixed grid: windows 120 m wide read at 1024 px, centres every 60 m from the photo's top-left
   corner. Until then the panel says how far it is, and a tap answers "not prepared"; nothing is guessed. Photos of more than
   `MAX_WINDOWS` windows (about 2 km2) are not prepared on the server.
2. A manifest prepared with another grid or model is refused. Outlines from other settings were never measured.
3. The first tap picks the nearest window centre. Later taps must fall inside that window.
4. One tap gives three outlines; each keeps only the connected part under the first tap (read at the nearest
   pixel, as measured), with holes filled.
5. A correction needs a picked outline. At most six corrections: the most that were tested (Test 83; four did all
   the work there). A correction can make the outline worse before the next repairs it, so Back is always there and
   the screen says so after a correcting tap. Each correction runs the tap model once more per tap so far (seven
   runs at the limit, about 0.2 s each on the server as measured for one run; the seven together are not measured).
4a. Of the three outlines, one that covers nearly the same ground as an earlier one (overlap 0.9 or more) is
   dropped. None is dropped for being small: fields drawn by hand on Cyampirita go down to 0.008 ha.
6. A kept outline is computed again on the server from the taps. The one shape a browser may send is a line the
   reader moved or drew by hand (rule 9); the model's outline, when there is one, stays beside it.
7. Areas are hectares on the ellipsoid (`ground_area.area_ha`): map area, as seen from above. On a slope the ground
   surface is larger (6% at 20 degrees); the caveat text says so.
8. The text about what was measured comes from `field_taps.MEASURED`; screens do not write their own.
9. The reader may move the line of the picked outline by its corners ("Move the line"): the outline shows a dot
   on each corner (`useLineMove.handles`: points within 1 m of a straight side are not corners; at most 24). A press
   on a dot (within 28 px, a finger's width) takes hold of that corner, the drag moves it by as far as the finger
   goes, and letting go anywhere ends the drag; the two sides that meet there stay straight. A press on a side away
   from the dots makes a corner there and drags it. A corner let go on its neighbour (within 12 px) is removed.
   Every other corner stays exactly where it was. A drag that would leave the first tap outside the outline
   changes nothing. "Undo last" takes back one drag, "Undo all" every one. If the view changes under a drag (a
   wheel or pinch zoom, a rotated phone) the drag is dropped and the outline is as it was. A press away from the
   line, or with two fingers, moves the map as usual (`lib/cornerEdit.ts`). Before the first drag the outline is
   the model's, to the last point; from the first drag it is its corners. Two earlier ways were removed: freehand
   drawing of the edge on 2026-11-14 (Roger found it hard on the live site: start on the line, trace, end on the
   line), and pulling a stretch of line like rubber on 2026-11-19 (a straight side bulged where it was pulled;
   one field took 34 pulls on the live site). The
   server measures the moved line. A drag can take the line a hair past its neighbour at a tight bend and make a
   loop too small to see; that is the tool's doing, so the server cuts such loops away, keeps the piece around the
   first tap as the field, and sends the tidied line back for the screen to draw (`moved_line`, `tidied`). The
   reader is never told a line "crosses itself" or asked to repair one (Roger hit exactly that on the live site,
   2026-11-14, with an outline that looked right). The only refusals left are a line that no longer covers the
   first tap ("Use Undo last"), one over 2 ha, and one further than 500 m from the tap. Kept, it is
   marked `by_hand`, with the model's outline, the model's area and the overlap of the two on the same record.
   A hand-moved outline is the reader's, not the model's: it is never counted in a test of the model.
9a. A kept field's line can be moved too, at any time (`move_line`, 2026-12-22): fields change, and a line kept in a
   hurry is not lost work. The field keeps its number, name and crop. What was measured inside the old line goes: green
   cover is measured again in the background (never written if the line moves meanwhile), and the plants are counted
   again. Here no first tap has to stay inside; the limits are those of `redrawn_line`
   (`PLOT_CORRECTIONS_RULES.md`, rule 7). A line kept or moved over another field ends where that field begins
   (rule 6 there): no land is in two fields.
9b. Where the model gives no outline, or none that is right, the person draws the field: a square opens around their
   tap in the same tool, and they pull it to the edges. Kept with no pick, it is `by_hand` and has no model outline.
   Its tap counts as one the model did not serve (rule 10: `none_of_these`, or `no_outline`); leaving the drawing is
   not a second refusal of that tap.
10. Every answered tap that ends without a kept outline is recorded with its reason (`none_of_these`,
   `started_again`, `closed`, `no_outline`), so the share of taps that are kept can be counted. Kept outlines
   that were later removed are not turned-down taps.

11. A kept field gets a number that never changes and is never given to another field on that photo, even after
   the field is removed. A click on a kept field shows its number and size; a question typed there goes to Sage
   with the field's number, size and centre.
12. Kept fields are a source of the photo's plots (`photo_plots`), chosen by the reader: "Your outlined fields"
   in the "Plots from" choice, which is on the list of questions and in every plot card. Each field is then a plot
   under its own number (Field 7 is plot 7). With nothing chosen the plots are the ones Ingabe found, also when
   fields are kept (Roger, 2026-11-19: one outlined field must not empty the analysis of a whole photo; from
   2026-11-13 until then a kept field made the fields the plots). So Field 7 and Plot 7 can be two pieces of land
   on one photo: Sage's `count_plants_in_plot` must be told which (`outlined_field`), and says so when the same number
   exists in both. Since 2026-12-22 the kept fields are also among the plots Ingabe found, with their land taken out
   of them (`PLOT_CORRECTIONS_RULES.md`, rules 4 and 5): before, a field was in its own list alone and its land was in
   no answer, or in two. A person's crop checks stay with their field whatever its line: its number is never reused
   (`field_checks.checks_set_id`). A photo holds at most 500 kept fields.

13. A hand-moved corner must be a real place within 500 m of the first tap; anything else is refused in plain
   words. Kept and turned-down records are read, changed and written as one step per photo, so two keeps at the
   same moment are both kept, each with its own number. This guard is in the app's one process
   (`UVICORN_WORKERS=1`); more workers would need a guard in storage itself.
14. At most two outlines are computed at once, and the tap model is fetched, checked and loaded off the event loop,
   one caller at a time. Turned-down taps are counted for good; the latest 2,000 are kept in full.
15. A manifest prepared with other settings, or a window missing from storage, reads as "not prepared", never as
   a server error. Who kept a field stays in the record and is not sent to the screen.
16. A first-tap choice with 120 m or more of itself on the border of its window (`EDGE_CHOICE_M`) is left out:
   there the window cut it, not the ground. The answer says how many were left out (`left_out`) and the screen says
   so. Nothing is left out when no other choice remains, so a field larger than a window can still be outlined.
   A rule for plots smaller than a window; a choice that was left out can be neither corrected nor kept.
17. Each kept field carries its green cover: the share of its ground under living green plants of any kind, crop
   and weeds alike, from the photo's colour by the rule Tests 77 and 78 measured, unchanged (excess green 2g - r - b
   of the 3 x 3 pixel mean above 0.15, counted 0.5 m in from the line; `green_cover`). It is only given where it
   was measured: on a photo marked as checked (`scripts/mark_cover_checked.py`, run only after a pre-registered
   test of the rule on that photo passed; the mark names the test and the threshold, and a mark for another
   threshold counts as none), for fields of 0.007 to 0.7 ha no wider than 150 m, on photos in metres with 2.5 to
   4.5 cm pixels. Elsewhere there is no figure: a field too large, too small or too narrow says so on its card; on a
   photo that was not checked no field does, and the panel says why once (`cover_measured`). Shown in whole per cent.
   Cyampirita is the one photo checked (Tests 77 and 78). What it means is said by the server (`COVER_MEASURED`).
18. Opening a photo only reads. A field's cover is measured when it is kept (one read at a time); fields still
   without a figure are measured in the background, one job per photo layer, 20 fields between two writes, the
   photo opened once a batch with the network timeouts every photo read uses. The state says `cover_filling` while
   a job runs and the screen asks again every 3 s until it is done. A photo that cannot be read stops the job and
   is not tried again for 5 minutes. Every limit is checked before a pixel is read: the box around a field decides
   how much is read, not its area. A stored figure carries the threshold that made it and is measured again when
   the threshold changes. On a photo that is not marked, nothing is stored: each field is shown as not measured.
19. Kept fields and turned-down taps belong to one photo layer, the thing whose access the routes check
   (`_fields_prefix`). The prepared windows and the cover mark belong to the stored image, which copies of a layer
   share. A field kept on one copy of a photo never appears on another copy, in the cards or to Sage; a person's
   checks on outlined fields are kept per layer too (`field_checks.checks_set_id`).
20. A hand-moved outline may be at most 2 ha. The answers to keeping a field, moving its line and turning taps down
   leave out who did it, as the state does.
21. Only my crop (`src/services/my_crop.py`, route `POST .../kept/{id}/my-crop`): in a kept field the reader taps 3
   to 10 plants of their crop and 3 to 10 green things that are not; of the plants the plant finder boxed, one is
   "their crop" when its look (DINOv2-small, the square read at 784 px, the 3 x 3 patches around the plant) lies
   nearer the crop taps than the other taps. The count is an estimate and every screen says "about": it passed the
   client bar only where one crop grows (Test 81), and taps on one square sorting the plants of another, a person's
   own taps and tree crops were not measured. The words about this come from `my_crop.MEASURED`. A tap outside the
   field, or on ground the picture check refused, is refused in plain words. Other plants and other green are
   drawn apart, never dropped. Photos with other pixels than about 3 cm and fields over 0.5 ha are refused, as
   the plant finder refuses them.
22. The look model is slow (about 6 s a square on an M1 directly, about 32 s in the local amd64 container; the
   server is not measured). So a field's squares are read once in the background, one field at a time in the
   whole app, and kept by photo and square; the screen is told how many parts are done and asks again with the
   same taps. New taps on a field already read answer at once. The job lives in the app's memory: a restart loses
   the progress shown, not the squares already kept.
23. Counting a crop is for people who may edit the layer (`edit_layer`): the first ask of a field starts minutes of
   work and writes to storage, so a viewer cannot start it. At most 5 fields are read or wait at once
   (`my_crop.MAX_WAITING`); a sixth is told to come back (503). A reading that fails leaves only its reason in
   words, says it once, and the next ask starts again. Kept squares are not removed when a photo is deleted, and
   the queue lives in one process: with more than one app worker each would read on its own.
24. Check a square (`src/services/count_check.py`, routes `.../kept/{id}/count-check` and `.../count-check/square`):
    a person checks the plant count on their own field. The app chooses the part (a 12.5 m square of the photo's
    grid) in an order fixed by the field's line: squares mostly inside the field first, a square the picture check
    refuses never. A part cannot be passed over and cannot be chosen: the next one comes only when this one's
    check is kept, and the server keeps a check only for the part that is next and only against the list of plants
    it showed (Pre-Landing Review 2026-11-15: with "Another part" a reader could skip to the easy parts, and the
    sentence then read as a fair sample when it was a chosen one). The plants shown are the count's own (the same
    finder, centre inside the field). The person taps a ring that is not a plant and the middle of a plant with no
    ring; a plant added within 15 cm of a ring left standing, or of another added plant, is counted once. What is
    said is those parts alone, in the third person ("in the 2 of 9 parts checked by hand, the app counted 48 and
    the person checking counted 51"), because others read it too. Nothing is scaled up to the field: how well a
    few parts stand for a field was not measured, and a figure scaled from them would be a new number that needs
    its own test. A check belongs to the field's line as it is and to the finder's method; change either and it no
    longer counts. Running the finder and keeping a check are for people who may edit the layer; anyone who may
    see the layer reads what was checked. Sage's plant count gives it as `checked_by_a_person`.
    Limits: it is a judgement from the photo, not a count on the ground; a kept check cannot be redone; each part
    is checked by itself, so a plant ringed in two neighbouring parts does not show; a slightly different outline
    of the same field is dealt a new order; one read of the photo at a time and at most 4 waiting (503 past it);
    the lock that orders two keeps on one field lives in one process, like rule 22's queue.
25. One field, one set of facts (`src/services/field_facts.py`; Roger 2026-11-15: the cards, Sage, the field panel
    and the uploaded documents are one body). A field's name ("Field 7" when the reader outlined it, "Plot 7" when
    Ingabe found it, "Maize A · plot 3" from the reader's own map), its size ("0.18 ha", "390 m²", "132 ha") and a
    plant count ("about 700 plants", and when only part of the field could be counted, never without that part:
    "about 280 plants in the 40% of it that can be counted") are worded in that module and nowhere else. It
    gathers per field what is already kept: green cover (only on a photo the rule was checked on, only a figure
    made by today's rule), the plant finder's count, and a person's check of that count. On a photo of about 3 cm a
    pixel a count is made when someone asks for it. On a sharp one (about 0.3 cm, `src/services/sharp_plants.py`;
    Roger 2026-12-17: no count button, no cost per plot) every plot and kept field is counted by itself, in a
    process of its own at the lowest priority (`plant_finder.ensure_counted`), so "Count my crop" and "Check the
    count", which read photos of about 3 cm only, are not offered there.
    The question cards (every label and size, the stand count card), Sage (`get_drone_photo_findings` lists every
    field; `count_plants_in_plot`) and the field panel read it.
    - A plot is a kept field when it has the field's number and its outline (shared area over joined area at
      least 0.999: a plot set stores outlines after a trip to the photo's coordinates and back, so the two are
      never equal to the last bit; found 2026-11-15 when Sage never reported a check that had been kept). So a
      count, cover or check never moves onto other land when the reader switches to another map of plots.
    - It reads only: the kept fields, the cover mark and one record of the photo's counts
      (`plant_finder.counted`, written with every count), whatever the number of plots. The field panel's route
      builds no plot set. A count kept before that record existed joins it the next time Sage is asked for it.
    - One unreadable record loses that fact, not the deck, the findings or the panel.
    - A count or a check made on one surface makes the others ask again (the field's row, the cards).
    Not joined yet: "only my crop" is not kept, so no other surface can show it; the green of
    the "least green" card (relative) and green cover (absolute) are two measures; sentences inside some card
    answers still say "plots 7 and 9" of fields the reader outlined; the panel's list of fields shows cover but
    not the count (the picked field shows both); a field kept again with the same outline keeps its count but not
    its checks.
26. A row of an uploaded document (a lab sample, a harvest) is joined to a field by place, never by a matching
    name or number (`src/services/record_links.py`; Roger 2026-11-15: a field may carry one number here and
    another in the document). Until this rule a sample the lab labelled "7" was attached to the photo's Field 7,
    whose "7" only means the seventh field someone outlined. A row is linked in two ways only:
    - the document prints a position for the row (decimal degrees or degrees-minutes-seconds; the vision model
      copies it as printed, code reads it) and that position lies inside exactly one field, at least 5 m
      (`EDGE_M`) from any field's edge and at least as far as the position is good to as printed ("-1.95, 30.06"
      is good to about 550 m, four decimals to about 6 m, whole seconds of arc to about 15 m). Otherwise it is a
      suggestion to confirm, with the reason. A position printed for two or more rows of one document is likely
      the farm's, not each row's, and is a suggestion too. Without N/S/E/W letters both orders are tried; only
      one can lie on the photo. A grid reference (UTM) is not read: the row says so and stays unlinked;
    - a person says so on the field panel ("This is Field N"). What is kept is the field's outline, not its
      number: the link holds for the field that is that land (shared area over joined area 0.5 or more,
      `SAME_LAND`), so it follows the land when fields are numbered differently or outlined again a little
      differently. A different field drawn later over part of that ground is offered, not linked. "Not this
      field" says the row is not that land: it sets aside a position the document prints inside it, there only.
    A matching name or number is offered on the panel as "may be this field", with the reason, and is never
    applied. A row not linked stays in the farm's records and is shown as "not linked to a field yet" on the
    cards, counted for Sage (`records_not_linked_to_a_field`) and offered on the panel; it is never dropped. A
    row placed on land with no field on this photo (another photo of the farm, a removed field) says so and is
    not counted as waiting. The cards say a document's own plot name as the document's ("Plot 3" in your lab
    report), with the photo's field beside it once linked, and the questions they hand Sage do the same.
    When a harvest record's own area and the field's measured size differ by a factor of two or more, the row
    says so; tonnes per hectare still use the record's own area and say that. A linked row is one of the field's
    facts (`FieldFacts.records_said`), worded once (`record_links.row_said`) for the cards, Sage and the panel.
    The soil and harvest cards join a low harvest to a soil result only when both rows are linked to the same
    field. Each person's word is its own small object (the server runs several workers; one shared file would
    lose a link when two people link at once). The cards place rows on the plots they show and the panel on the
    kept fields; they are the same fields when the cards show the outlined fields.
    Not tested: how well the vision model copies printed positions (no document with positions has been
    uploaded yet; the first one must be checked against the page by eye; a wrongly copied digit can put a row
    on a neighbouring field, which is why a linked row always shows the position it was linked by). Not built:
    reading a grid reference, linking from the cards or by Sage; rows
    of plots that are not the reader's kept fields can be linked by a printed position only. As before this
    rule, the farm's records are those of the project whose map with this photo was edited last.

    An uploaded document can be removed for good from the soil and harvest cards ("Your documents", "Remove",
    asked once; `DELETE /api/layer/{id}/records/{document_id}`, owner or editor of the records' project only).
    Its rows leave the cards, Sage's findings and the fields they were linked to, the kept file is deleted and
    what people said about its rows is dropped. A document that was neither a soil report nor harvest records
    feeds no card and is listed on both so it can be taken out. The list (file names are the farm's own) and
    Remove are given only to someone who may remove; a viewer gets neither. A removal is its own small mark
    (`farm_records/v1/<project>/removed/<id>`) and never rewrites the list of documents, so an upload on another
    worker at that moment is not lost and a removed document cannot come back. Not covered: figures from a
    removed document that Sage already quoted earlier in the same conversation stay in that conversation.
27. A kept field can carry the farm's own name ("Block A"; `field_taps.name_field`, "Name" on the picked field).
    The field keeps its number: the name is said with it ("Block A · field 7", `field_facts.name`) on the panel,
    the cards' labels and to Sage, and the number stays the label on the photo and in the cards' sentences. A name
    may not read as a field's number once the words for a field are taken off ("Field 8", "Block 3"), read like
    a measurement (ha, m², %, plants, cover), repeat the name of another field or plot on the map, or hold marks other than
    letters, numbers, spaces and hyphens (so it cannot start a spreadsheet formula, hide a character, or close a
    quote in a question for Sage); it is at most 40 letters; an empty name takes it off. The panel's "Ask Sage"
    sends the field's number only: Sage reads the name from its own findings, as data. A document
    that uses the same name is offered for the field (rule 26), never linked by the name. Names are laid over
    the measured plots when they are read (`photo_plots._with_field_names`, `properties.field_name`) and are no
    part of them: naming a field measures nothing again, so fingerprints, looks, counts, cover and checks stay.
28. The day a photo was flown is a fact of the photo, not of a field: it is asked, said and changed under the photo's
    name in Layers (`PhotoDay.tsx`, `GET`/`PUT .../field-taps/flown-on`), and a field's card only sets the field's
    flights side by side by it. Until a person gives a day, the one its file holds, the drone's own photos of the
    place agree on (`field_flights.day_of_photos`: a set with 10 or more photos taken straight down over the map, all
    of one day) or its name says is offered as a question with where it comes from, and is taken only by a "Yes":
    a camera's clock can be wrong. Two days among the photos offer nothing. A layer that is no farm photo says nothing.

## What was measured (plans/PLAN_RWANDA_CROPS.md, 2026-11-12)

| Test | What | Result |
|---|---|---|
| 68 | One tap, best of three, 26 exam fields (Cyampirita) | usable outline (IoU >= 0.5) on 20 |
| 70 | One tap + up to two corrections, same fields | 22 after one, 25 after two; area error 4.7% (median); none made worse |
| Server timing | Light half in a throw-away container on the server, one thread | the model alone 0.18 s a tap (median); a whole first tap with this module's code (model, cleaning three outlines, shapes) 0.4 to 0.6 s on six fields |
| 74 | Area of a first-tap outline (best of three, no correction) against a hand drawing, 20 exam fields | median area error 7.6%; within 5% on 9 of 20. A band of 2.17 m x perimeter / area holds 18 of 20 but is too wide to print (a third of the area at the median) |
| 75 | Area of an outline after up to two correcting taps, through the app's own code, 26 exam fields | median area error 5.9%; within 5% on 11 of 26. A band of 1.44 m x perimeter / area holds 23 of 26 but is a fifth of the area at the median: still too wide to print |
| 76 | Rule 16 on the three choices of a first tap, 26 exam fields (70 choices) | 12 choices left out; all 12 were unusable (IoU < 0.5) and 2 to 35 times the drawn field; no field lost its best choice. It catches 12 of 21 over-large choices; the rest took in a neighbour away from the border. On the 31 tuning fields: 15 left out, 14 unusable, one 0.6 ha field lost its best choice |
| 77 | Green cover from colour, threshold set on 31 tuning fields, against two blind readers of 40 random points in each of 26 exam fields | threshold 0.15; point accuracy 88%, median field error 0.06, 16 of 26 within 0.10: good enough to build on, not for clients. Colour read high on sparse ground (median error 0.16 on 9 fields under half cover; 0.03 on 16 fields of 0.7 or more) |
| 78 | Tiebreak on the 103 points where readers and colour disagreed, by two readers of another model with an 8 m view, and Test 77 scored again | the tiebreak sided with colour on 42% (split); 25 points stayed undecidable. Scored again: point accuracy 94.5%, median field error 0.03, 20 of 24 within 0.10: passes the client bar, narrowly (counting the 25 undecidable points against colour gives 18 of 26) |
| 79 | The same rule on a second photo (Kabarama, 4.56 cm, muted colour), 24 random 20 m squares; stopped before any reader | the rule called 21 of 24 squares 0 to 1% green although the photo shows plants; a colour threshold does not carry from one camera and day to another, so green cover is given only on photos it was checked on |
| 81 | Only my crop: plant-finder boxes sorted by 3 + 3 taps drawn from two markers' dots, 16 fully counted exam squares, 44 cases | all: 80% of highlights right, 88% of the crop found (56% right with no taps): good enough to build on. One crop in the square: 89% and 91%: passes the client bar. Two or more: 74% and 86%: fails, narrowly. The app's ONNX look model gives the tested looks (lowest patch cosine 1.000 on 12 squares) |
| 82 | More than two correcting taps, limit chosen on the 31 tuning fields by a rule fixed beforehand | the rule said keep two (at exactly three taps two fields were briefly spoiled) and the exam was not run. The rule was wrong for a limit that is a maximum; tuning showed good outlines 21 -> 27 and usable 29 -> 30 by six taps, none lost at five or six |
| 83 | Up to six correcting taps, 26 exam fields, the app's own code, scripted reader, outline as it stands after the last tap | usable 26 (26 at two), close outlines (IoU 0.8) 25 (18 at two), none lost, none worse than its first outline, median area error 4.9% (7.0% at two): raise the limit. One field dipped under usable on the way. No field gained from a fifth or sixth tap |

Rows 70, 75 and 83 give different figures for the same 26 fields at two corrections (25 / 25 / 26 usable; area error 4.7% / 5.9% / 7.0%). They are different runs: Test 70 used the test script's own outline code, Test 75 the app's, and Test 83 the app's after rule 16 stopped offering first choices that run along the window border, which changes which outline is picked on some fields. The text shown to readers (`field_taps.MEASURED`) quotes Test 83's run for both two and six corrections, so its figures compare like with like.

Not measured: green cover on any photo but Cyampirita, or against the ground itself (the readers read the same photo); taps by a real person (the test placed them with a script from hand-drawn outlines), corners, ground
that is not a field, any photo other than Cyampirita. The first correction made the outline worse on 6 of 26 fields
before the second repaired it, so the screen keeps a "back" step.

## How it shows (design rules, plans/PLAN_RWANDA_CROPS.md review part 2, G and H)

- An area under 0.05 ha is shown in square metres (to 10 m2 from 100 m2 up); never "0.00 ha" for a real field. No plus-or-minus is printed: Tests 74 and 75 found no band that is both safe and narrow.
- "This part too" and "Not this part" taps carry a plus and a minus, not colour alone. Every outline has a dark edge.
- An answer slower than about a second says what is happening and how long it can take.
- Removing a kept field asks once. The list of kept fields only selects; removal is on the selected field.
- The photo is the object: while a field is being outlined the layer list, the cards, the legends and the Sage box
  and Sage's answer step aside and come back when the panel closes; "Hide panels" on the map does the same at any time and is
  remembered on the device. The tap panel folds to its line of buttons (the arrow at its corner), also remembered.
- While nothing is being outlined and no field is picked, the tap panel sits at the bottom left, clear of the bottom
  centre where Sage's answer shows: an answer on screen never covers "Outline a field". Once a field is being outlined
  or is picked, the panel takes the bottom centre (Sage's answer has stepped aside by then).
- "Count my crop" is on a picked field. It asks for the crop taps first, then the not-my-crop taps (marked + and ×,
  not by colour alone), each can be taken back, and the other cards step aside as they do while outlining. While
  the field is read it says how many parts are done and that the first count takes minutes. The answer leads with
  "About N plants of your crop", then other plants, other green, the share of the field counted when not all of it
  was, and "How sure is this" in the server's words. Plants are drawn as rings so each shows inside its ring; your crop is the largest ring.
- A plant count, wherever it is drawn (Sage's count of a plot, "Count my crop"), is a ring around each plant
  counted, with the plant showing inside its ring, so the count can be checked against the photo by eye. Solid
  dots are not used: they hide what they mark. Sage's count draws the plants alone; other green is drawn only
  when the person asks where the weeds or grass are (`show_other_green`), since unasked it buries the plants.
  The number is said to two figures ("about 700", never "702"): the test put the total within 18%. Roger,
  2026-11-14, on the live site: "nobody would know what that is by looking at it".
- Small text actions have a 36 px tap height.
