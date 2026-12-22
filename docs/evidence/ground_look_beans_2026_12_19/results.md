# Results: Claude's close look at phone photos of bean leaves (2026-12-19)

Preregistration: `prereg.md` (fingerprints in `frozen.sha256`, taken before the pilot's first call). Answers:
`/Users/macbook/Ingabe/data/external/beans_ibean_eval/test.jsonl` (128 rows, 0 errors), scored by
`scripts/ground_look_eval/score.py`.

| arm | M1 right disease (diseased, n=86) | M2 wrong disease or both (n=86) | M3 a disease named on healthy (n=42) | M4 crop named bean (n=128) | decision | spend |
|---|---|---|---|---|---|---|
| claude-opus-5-5 | 41/86 = 47.7% (95% CI 37.4-58.1%), bar >= 75%: miss | 45/86 = 52.3% (41.9-62.6%), bar <= 10%: miss | 24/42 = 57.1% (42.2-70.9%), bar <= 10%: miss | 122/128 = 95.3% (90.2-97.8%), bar >= 90%: pass | disease names not shown; crop note shown | $3.7552 test + $0.0823 pilot = $3.8375 |

Confusion (true -> scored): angular_leaf_spot -> angular_leaf_spot 34, -> bean_rust 3, -> both 6; bean_rust ->
bean_rust 7, -> angular_leaf_spot 3, -> both 33; healthy -> healthy 2, -> other 16, -> both 18, -> bean_rust 3,
-> angular_leaf_spot 3. Healthy photos with any problem listed: 40/42. Output tokens per call 771-1,720 (median
1,192); no call near the 8,096 cap. Crop misses: 3 named soybean (medium confidence), 3 "a plant not named yet".

Decision under the preregistration: M1, M2 and M3 miss, so Ingabe shows the signs Claude describes, never a disease
name; M4 passes, so Claude's crop note is shown (as a note a person checks).

Exploratory, not preregistered (seen after the test answers; may not be used without a new preregistration on
fresh photos): of the 33 bean rust photos scored "both", rust is named first in 30; of the 6 angular leaf spot photos
scored "both", angular leaf spot first in 4. On healthy photos, a problem naming a bean disease carried low
confidence (21) or none was named (18), medium in 3, never high; on diseased photos it was medium in 70 of 86.
