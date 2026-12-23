# Eval preregistration: Claude Sonnet 5.6 for looks at phone photos of bean leaves

Written 2026-12-23, before any photo of this test was asked about; frozen when the first call is made. Question: may the
looks at photos move from Claude Opus 5.5 to Claude Sonnet 5.6? Owner: Roger ("yes, test it and switch if it passes",
2026-12-23, about $2.50 of calls, stopping at $3).

The rule, the bars, the scorer, the question and the 130 photos are those of `../ground_look_cause_2026_12_22/`, where Opus 5.5
was right on 64 of the 66 sick leaves on which it named a cause, and named one on 2 of 43 healthy leaves. Only the model changes.

Set: 130 phone photos of the validation part of Makerere AI Lab's ibean set (MIT), labelled by experts of Uganda's National Crops
Resources Research Institute: 43 healthy, 43 angular leaf spot, 44 bean rust.

## Bars
- B1 of the sick leaves on which a cause is shown, the right disease named first: pass at >= 80%.
- B2 of the healthy leaves, those on which any cause is shown: pass at <= 10%.
- Decision: both pass, and looks at photos run on Sonnet 5.6 and the card says Sonnet's own numbers. Either missed, and Opus 5.5 stays.
- Reported beside, no bar: sick leaves on which nothing is named; the same photos answered by Opus 5.5 on 2026-12-22; bean named as
  the crop; the 95% ranges; cost.

## Arms
- claude-sonnet-5-6: Ingabe's close look as it ships (`close_look.look_at_ground_photo`) with `CLOSE_LOOK_MODEL`, $0.019 a photo in the trial.

## Comparison
stack: none
why: one call made by Ingabe's own code with its own question; no agent, skills or tools are loaded.

## Blinding
- The model sees only the photo's pixels and Ingabe's question: no path, file name or label.

## Decoys
- The 9 made-up answers with a known score (`score_cause.py --decoys`). All nine must score as they should before the first call.

## Stop rules
- Spend cap $3.00, the trial's $0.06 not counted. An answer that does not parse or lacks a field, a 400, 401, 403 or credit error stops the
  run; a 429 or 5xx is tried once more after 30 s. After a stop only the photos without an answer are asked about; no photo twice.
- Trial, 2026-12-23: the 3 photos of this part that are not in the set. All three parsed.
- Whatever comes out is reported, and the rule, the bars and the scorer are not changed on it.

## Held-out exposure
| set | prior exposure | this test reads |
|---|---|---|
| ibean validation (133) | 130 asked of Opus 5.5 on 2026-12-22, none of Sonnet; the rule was not found on them. Public since 2020, so it may have been in the model's training, which can only raise the scores | 130 photos, once each |

## Not covered
Close looks at drone maps and at tower photos share the setting. They were not measured with either model.
