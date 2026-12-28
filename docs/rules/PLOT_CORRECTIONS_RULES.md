# Plots put right by a person: rules

Owner: `src/services/plot_corrections.py`. Route: `PATCH /api/layer/{layer_id}/plots/{number}`. Screen: Fields.

Roger, 2026-12-22: a field must be modifiable by a person, "in case there's something they want add or aligned with
what's on field physically". Until then a person could add a field, name it, say its crop and remove it. They could
not move the line of a field once it was kept, and could correct nothing in the plots Ingabe found.

On a photo that goes by registered parcels (`docs/rules/REGISTERED_PARCELS_RULES.md`, "On a drone photo") a person names a parcel, says
its crop or takes it off, as below; its line is the land register's and is not moved, and a field outlined on it takes no land from it.
Rules 3 and 5 to 7 are of plots that Ingabe found.

## Rules

1. **The person's word wins.** Every answer, Sage and the downloads read the plots as people left them
   (`photo_plots.current_plots`). Nothing reads the plots Ingabe found around this.
2. A person can move a plot's line to its true edge, take a plot off that is no field, and give it the farm's own name.
   Its crop is said as before (`field_checks`). Each can be taken back: what Ingabe found is never changed.
3. A plot keeps its number whatever its line, so its crop and name stay with it. What is measured inside a line goes
   with the line: size, greenness, bare ground, fingerprint and plant count are made again for the plots whose outline
   changed, and only for those (`PlotSet.version`, `outlines_id`; counts are kept by outline).
4. A field a person outlined (`field_taps`) is one more plot of the photo, said as "Field 7" everywhere. Inside a plot
   set it goes by `FIELDS_FROM` + its number, which no screen, file or question to Sage ever shows.
5. No land is in two plots. A person's field takes its land out of every plot it lies on; a plot whose line a person
   moved takes it out of the plots nobody touched, and out of those moved before it. What is left stays the plot, in
   pieces when the field was drawn across it (the card says how many), without pieces under a twentieth of it (`PIECE`)
   and land the person's line made narrower than 2 m (`ground_area.SLIVER_M`): that is two lines that do not meet. Land
   that was found or drawn that narrow, a terrace or a path, stays. With under a fifth of it left, or under 100 m2
   (`LEFT_OVER`, `drone_plots.MIN_PLOT_M2`), the person drew that plot: their outline stands for it. Of a plot in pieces
   the line to move is that of the largest; the others stay. A field that is removed gives its land back to the plots
   around it, but a line a person moved while the field was there stays as they drew it, until they take it back.
6. Two lines drawn along one edge never meet exactly. A plot and an outline that share under 5% of the smaller one
   (`NEIGHBOUR`) are neighbours: both keep their lines. Two fields a person outlined never overlap: the line that is
   drawn or moved later is cut where the other field begins (`field_taps._end_where_others_begin`), so they meet
   exactly, and the screen says so when it lost more than 5%. A field is one piece: drawn across another, it keeps its
   largest part. Land that is a field already, with under a fifth outside it, is not kept again.
7. A line moved on the map must still share ground with the outline before, within 500 m of it, and be at most 2 ha,
   or twice the size before (`field_taps.redrawn_line`). No spot has to stay inside: a plot that joins two fields can
   be drawn in to either. Loops the hand made are cut away and never handed back to the person to repair.
8. A name follows the rules of a field's name (`field_taps.clean_name`), and no two pieces of land on the map share one:
   a name in use is refused, whichever kind of land has it. A plot that was off the map while its name was given to
   another (taken off, or under a field) comes back without it.
9. Corrections belong to one photo layer and to one search for plots. A copy of the photo in another project has its
   own; a new search gives new outlines under the old numbers, so nothing carries over to it.
10. If the photo cannot be read just then, the person's outline holds all the same and nothing is said to be measured
    in it; the next reading measures it.
11. Who corrected a plot, and when, is kept with the correction and not sent to the screen.
12. A correction starts no new paid survey (`drone_vision.survey_key`): the looks already paid for stay. What was said or
    seen of a plot counts only while the plot is on the map (`field_checks.of_plots`, `drone_vision.at_these`).
13. In Fields every piece of land, found or outlined, stands in one list in the same kind of row, and opens the same
    card, from the list or from the land, with the same things a person can put right. Taking a found plot off asks nothing first: one tap does it, and the message it
    leaves, or the list under the plots, puts it back. Removing a person's own field cannot be undone, so that asks.

14. With every plot taken off, each question that is answered plot by plot says so, and Fields still puts them back
    (`drone_cards._no_plot`).

The limits in rules 5 to 7 are choices, not measurements.
