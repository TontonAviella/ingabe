# Eval preregistration: the cause Claude thinks of, on phone photos of bean leaves

Written 2026-12-22, before any photo of this test was asked about; frozen when the first call is made. Question: may
Ingabe show, as Claude's own opinion for a person to check, the cause it thinks is behind the signs it sees? Owner: Roger
(asked for it, and approved about $4 of calls, 2026-12-22).

Why again: on 2026-12-19 an answer that named rust first and angular leaf spot as a possibility counted as wrong. The rule
below was found by reading those 128 answers (it gives 63 right of 73 shown, and a cause on 4 of 42 healthy leaves there), so
it has to hold on photos it was not found on.

What is shown (`close_look.likely_cause`): the cause of the sign Claude is surest of, in its own sentence, the first of them
when several are alike; nothing named when its confidence is "low" everywhere or it says it cannot tell. The question sent is
the one of 2026-12-19, byte for byte (SHA-256 4da3aff3...); model claude-opus-5-5, place "Uganda", no date.

Set: the validation part of Makerere AI Lab's ibean set (MIT), 133 phone photos labelled by experts of Uganda's National
Crops Resources Research Institute, without the 3 that were the trial of 2026-12-19: 130 photos, 43 healthy, 43 angular leaf
spot, 44 bean rust.

Scorer (`scripts/ground_look_eval/score_cause.py`, no judge): a shown cause counts for the disease it names first; another
disease or cause is "other", which is wrong on these photos.

## Bars
- B1 of the sick leaves on which a cause is shown, the right disease named first: pass at >= 80%.
- B2 of the healthy leaves, those on which any cause is shown: pass at <= 10%.
- Decision: both pass, and Ingabe shows the sentence as "Claude thinks: ..." with how often it was right, for a person to check. Either missed, and it goes on showing the crop and the signs only.
- Reported beside, no bar: sick leaves on which nothing is named; bean named as the crop; the 95% ranges; cost.

## Arms
- claude-opus-5-5: Ingabe's close look as it ships (`close_look.look_at_ground_photo`), $0.029 a photo on 2026-12-19.

## Comparison
stack: none
why: one call made by Ingabe's own code with its own question; no agent, skills or tools are loaded.

## Blinding
- The model sees only the photo's pixels and Ingabe's question: no path, file name or label.

## Decoys
- 9 made-up answers with a known score (`score_cause.py --decoys`): no sign; rust first; angular first; low confidence; "cannot tell"; a surer second sign; a negated name; another disease; "rust-coloured". All nine must score as they should before the first call.

## Stop rules
- Spend cap $5.00. An answer that does not parse or lacks a field, a 400, 401, 403 or credit error stops the run; a 429 or 5xx is tried once more after 30 s. After a stop only the photos without an answer are asked about; no photo is asked about twice.
- No trial: the question, the model and the code that asks are those of 2026-12-19, tried then on 3 photos of this same part.
- Whatever comes out is reported, and the rule, the bars and the scorer are not changed on it.

## Held-out exposure
| set | prior exposure | this test reads |
|---|---|---|
| ibean validation (133) | 3 asked about on 2026-12-19 (left out here); the rest none by us. The set is public since 2020 and may have been in the model's training, which can only raise the scores | 130 photos, once each |
| ibean train (1,034) | none | not read |
