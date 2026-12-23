# Results: Claude Sonnet 5.6 on the 130 phone photos of bean leaves (2026-12-23)

Plan: `preregistration.md` (fingerprints in `frozen.sha256`, taken before the first call, unchanged after the last). Answers:
`answers.jsonl` (130, no error). Score: `score.json`. Cost: $2.42, and $0.06 for the trial.

| | Sonnet 5.6 | Opus 5.5, same photos, 2026-12-22 | Bar |
|---|---|---|---|
| The right disease named first, of the sick leaves on which a cause is shown | 70 of 72 (97%, 95% range 90% to 99%) | 64 of 66 (97%) | at least 80%: met |
| Any cause shown on a healthy leaf | 1 of 43 (2%, 0% to 12%) | 2 of 43 (5%) | at most 10%: met |
| Nothing named on a sick leaf | 15 of 87 | 21 of 87 | none |
| Cost of a photo | $0.019 | $0.029 | none |

Both bars are met, so looks at photos run on Sonnet 5.6 and the card says its numbers. The differences between the two models are
small and may be chance.

Not shown by this: Rwandan farms, other crops, other diseases, close looks at drone maps and at tower photos.

`frozen.sha256` names `src/services/close_look.py` as it was during the test; since then only the default model and the numbers above
were written into it.
