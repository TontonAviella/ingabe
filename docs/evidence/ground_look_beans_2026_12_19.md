# Claude's close look at phone photos of bean leaves (measured 19 December 2026)

Ingabe lets a person ask Claude (Opus 5.5, Anthropic's model) to look at a photo taken on the ground, with a phone
for example, and say which crop it sees and what signs of trouble it sees on the plants. Before any of it is shown to
a farmer, we measured how often Claude is right on photos whose answers experts know.

## The photos

128 phone photos of bean leaves in Ugandan fields: the test part of Makerere University AI Lab's ibean set (MIT
licence), each labelled by experts of Uganda's National Crops Resources Research Institute. 42 are healthy, 43 have
angular leaf spot and 43 have bean rust. Each is 500 by 500 pixels: close views of bean plants, often a leaf held up
in a hand (57 of the 128, by Claude's own descriptions).

## How we measured

Ingabe's own code asked about each photo exactly as the app asks (`close_look.look_at_ground_photo`: the same
question, answer form and model settings), saying only that the photo was taken at a farm in Uganda. The question
names no bean disease (`ground_look_beans_2026_12_19/question.txt`). We wrote the bars and the scoring rules down
before the first paid question (`preregistration.md`), tried everything on three photos from another part of the set,
and changed nothing after that. A program scored each answer, from the cause Claude gave for each sign it saw: naming
rust, angular leaf spot, both, neither, or no problem at all. Answering "rust, or maybe angular leaf spot" names both,
and counts as a wrong name.

## What we found

| | Result | 95% range | Bar |
|---|---|---|---|
| The crop named bean | 122 of 128 (95%) | 90% to 98% | at least 90%: met |
| The right disease named, on diseased leaves | 41 of 86 (48%) | 37% to 58% | at least 75%: not met |
| A wrong disease, or both, named on diseased leaves | 45 of 86 (52%) | 42% to 63% | at most 10%: not met |
| A disease named on healthy leaves | 24 of 42 (57%) | 42% to 71% | at most 10%: not met |

Of the 6 photos where Claude did not name bean, it called 3 soybean and left 3 as "a plant not named yet". It listed
some sign to check on 40 of the 42 healthy leaves.

## What Ingabe does with it

(Until 22 December 2026: then what Claude is fairly sure of was measured on fresh photos, and it is shown since:
`ground_look_cause_2026_12_22/results.md`.)

Ingabe shows the crop Claude names and the signs it describes, with where they are, for a person to check. It never
shows the disease or cause Claude names: not the cause it gives for each sign, and not its lists of checks and doubts,
which name a disease or a kind of cause in 395 of their 1,341 lines. The signs are Claude's own words; none of the 282
in these answers named a disease ("rust" came only as a colour, "mosaic" only as a pattern). Under the photo it says
how far this was measured. A person asks for each look, for one photo, and is told the photo goes to Claude; nothing
is sent from background work, and nothing Claude says changes a field's crop: a person does that.

## What this does not show

- Rwanda. These are Ugandan beans. Photos of our own farms, other crops and other diseases are not measured yet.
- Fresh photos. The set has been public since 2020, so Claude may have seen it while it was trained, which can only
  raise these scores.
- Signs. A sign is shown as something to look at, not as a problem found: Claude saw some on almost every healthy
  leaf.

## Seen after the results (not a measurement)

In 4 of the 122 photos counted as bean, Claude named bean only as a possibility, after soybean or "a plant not named
yet". Counting only answers that name bean as the crop gives 118 of 128 (92%, 86% to 96%), still over the bar; Ingabe
quotes this lower figure.

On 30 of the 33 bean rust photos where Claude named both diseases, it named rust first. On healthy leaves it named a
bean disease with low confidence on 21 photos and medium on 3, and named none on 18; on diseased leaves its
confidence was medium on 70 of 86. A rule built on either pattern would be chosen after seeing these answers, so it
would have to be measured on photos it was not fitted to, such as the 133 photos of the same set's validation part,
before Ingabe relied on it.

## Files

In `ground_look_beans_2026_12_19/`: the plan written before the first paid question (`preregistration.md`, with
`frozen.sha256` taken then), the three-photo trial (`pilot.md`, `answers_pilot.jsonl`), every answer
(`answers_test.jsonl`) and the scores (`results.md`). The scripts are in `scripts/ground_look_eval/`. The 131
questions cost $3.84.

`frozen.sha256` and `results.md` name the files where they lay on our computer when they were made: `prereg.md` is
`preregistration.md` here, `retry-prompt.txt` is `question.txt`, and the test answers file is `answers_test.jsonl`.
Each copy here has the SHA-256 recorded for it. `src/services/close_look.py` has changed since then: the code that
keeps a look and chooses what is shown was added after `look_at_ground_photo`, the file's opening description gained a
sentence, and the picture is now prepared off the app's main loop (giving the same bytes). The question it sends has
not changed: `question.txt` is, byte for byte, what it sends.
