# Results: the cause Claude thinks of, on 130 phone photos of bean leaves (2026-12-22)

Plan: `preregistration.md` (its fingerprint and those of the rule, the scorer and the script in `frozen.sha256`, taken before
the first call and unchanged after the last). Answers: `answers.jsonl` (130, no error). Score: `score.json`. Cost: $3.80.

| | Result | 95% range | Bar |
|---|---|---|---|
| The right disease named first, of the sick leaves on which a cause is shown | 64 of 66 (97%) | 90% to 99% | at least 80%: met |
| Any cause shown on a healthy leaf | 2 of 43 (5%) | 1% to 16% | at most 10%: met |

Claude was not sure, and Ingabe says so, on 21 of the 87 sick leaves: 5 of 43 with angular leaf spot, 16 of 44 with bean rust.
Bean was named as the crop on 125 of 130.

Decision, as written before: Ingabe shows the sentence as "Claude thinks: ...", for a person to check.

On the 128 photos of 2026-12-19, on which this rule was found, it gives 63 of 73 (86%) and 4 of 42. Both sets together: 127 of
139 (91%) and 6 of 85 (7%).

What this does not show: Rwandan farms, other crops, other diseases, and photos that are not a close view of a leaf. The
photos have been public since 2020 and may have been in the model's training, which can only raise the scores.

`frozen.sha256` names `src/services/close_look.py` as it was during the test; since then only the numbers above were written into
its comments.
