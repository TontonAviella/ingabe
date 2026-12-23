# Sage routing eval: scores so far

Newest full run: 97.4% (332/341, 95% interval 95.1-98.6), Haiku 5.5, 2026-11-23, commit 9a45d7dc. Where the text below says "current baseline", it means the run of 2026-11-19.

## GPT-6 Luna, the abdication guard

The abdication guard (`SAGE_ABDICATION_GUARD=1`) was measured with Luna: routing eval 78.1% → 81.7% (+3.6 pp, CI −0.4..+7.7), prose-instead-of-tool 14.4% → 2.8%, NDVI 40% → 81%, but unsupported requests 71% → 49%.

## Haiku 5.5, first baseline

With Haiku (`claude-haiku-5-5`, guard on, the server's switches, main 43999575, 2026-11-19, 3 repeats, 1,035 model calls, no errored case) the routing eval's first baseline is 87.7% (291/332, 95% interval 83.7-90.8): right first tool with valid arguments 89.3% (233/261), plain words when no tool fits 81.7% (58/71), chains finished 88.2% (30/34), wrong tool 9.2%, prose-instead-of-tool 1.5%; weakest are saving a note (7/11: `search_brain` called to write one), styling a layer (map_ops 9/14), unsupported requests (31/42) and farm questions in a Telecom project (0/2). It is a first measurement on a larger corpus than Luna's, not a comparison with it; 12 cases were unstable across their repeats.

## Haiku 5.5, second run the same day

Current baseline (main 0af6ac36, same day and settings, no errored case): 93.1% (309/332, 95% interval 89.8-95.3): right first tool with valid arguments 96.2% (250/260), plain words when no tool fits 81.9% (59/72), chains finished 91.7% (44/48), wrong tool 2.7%, prose-instead-of-tool 1.2%; 11 cases unstable. On the 327 cases whose wording did not change it is 89.0% → 93.0% (+4.0 pp, 95% interval +0.6 to +7.9; 16 fixed, 3 broke: `p-flood-3`, `obs-coord-03`, `obs-weather-01`). Most of that gain is the score, not Sage: a place lookup or `describe_user_raster` before the expected tool now counts as right when the tool follows within 3 steps (about 12 cases), and 4 cases were corrected; Sage itself changed for saving a note (now 11/11) and for comparing two flights with `compare_rasters`. Weakest now: requests that fit no tool (unsupported 31/42, decline 0/2) and coordinates (2/4).

## What was not measured

The guard on against the guard off was not measured with Haiku. These runs had a guard the live app did not: Anthropic refused the live retry until it and the eval's were made one (`guard_request`, 2026-12-22). None of this was measured with Opus.
