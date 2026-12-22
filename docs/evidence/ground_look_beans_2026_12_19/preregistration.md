# Eval preregistration: Claude's close look at phone photos of bean leaves

Written 2026-12-19 before any priced call of this eval; frozen when the pilot's first call is made. Question: can
Ingabe show the disease Claude names on a phone photo, or only the signs it describes? Owner: Roger (approved about
$5 of calls, 2026-12-19).

Candidate: `close_look.look_at_ground_photo` on branch feat/phone-photo-look (worktree
/Users/macbook/Ingabe/mundi.ai/.claude/worktrees/phone-photo-look), called exactly as Ingabe calls it: the product
prompt and GROUND_SCHEMA unchanged, place "Uganda" (true for the set), facts "no date recorded" (the photos carry no
EXIF date). The prompt text is frozen with this file (`retry-prompt.txt` beside it, sha256 prefix 4da3aff39359b527,
1,013 characters; it names no bean disease); it is never changed on what the test set shows.

Set: Makerere AI Lab's ibean (MIT, AI-Lab-Makerere/beans on Hugging Face, data/test.zip, 17,708,541 bytes, sha256
prefix ca67b15d960d1e2f): smartphone photos of bean leaves in Ugandan fields, 500 x 500 px, labelled by experts of
Uganda's National Crops Resources Research Institute. Test split: 128 photos, 42 healthy, 43 angular leaf spot, 43
bean rust.

Scorer (deterministic, `scripts/ground_look_eval/score.py`): each answer gets one label from
`problems[].likely_cause` only (never the sign text): a cause naming rust or Uromyces is bean_rust ("rust-coloured",
"rust brown" and "rust-like" are colours, not rust); a cause naming angular leaf spot (or Pseudocercospora,
Phaeoisariopsis, Isariopsis) is angular_leaf_spot; a mention preceded within three words by "not", "no", "unlikely",
"unlike", "rather than" or "instead of" does not count. Both diseases named: both. No problem listed: healthy.
Problems listed but neither disease named (another disease, a pest, "cannot tell"): other. A crop is "bean" when any
`crops[].crop` names bean or Phaseolus. One row per photo: a rerun after an error keeps the photo's answer.

## Bars
- M1 disease named right on diseased photos (bean rust photos labelled bean_rust, angular leaf spot photos labelled angular_leaf_spot; n=86): pass at >= 75% with the 95% Wilson lower bound >= 65%; higher is better. A miss: Ingabe shows the signs Claude describes, never a disease name.
- M2 wrong disease named on diseased photos (the other of the two diseases, or both; n=86): pass at <= 10%; lower is better. A miss: same as M1 (a wrong name is worse than no name).
- M3 a disease named on healthy photos (bean_rust, angular_leaf_spot or both on photos labelled healthy; n=42): pass at <= 10%; lower is better. A miss: same as M1 (false alarms would send farmers after a disease that is not there).
- M4 crop named bean (all 128): pass at >= 90%; higher is better. A miss: Claude's crop note is not shown on phone photos until it is measured on our own photos.
- Decision: M1, M2 and M3 all pass, and Ingabe may name these two bean diseases as a note for a person to check ("Claude sees signs of bean rust: check"); any other cause it names stays a description of signs until measured. Reported beside: healthy photos with any problem listed (informational), "other" and "cannot tell" counts, output tokens per call, cost per photo.

## Arms
- claude-opus-5-5: Ingabe's close look as shipped on this branch (OpenAI-compatible endpoint at api.anthropic.com, thinking enabled with budget_tokens 4000 = close_look.EFFORT medium, max_tokens 8096, strict JSON schema, one picture at most 1568 px; these photos go at 500 x 500). Per item at the 4,000 in / 2,000 out estimate: $0.0560; expected nearer $0.03-0.05 (about 1,000 input tokens with the picture).

## Comparison
stack: none
why: the candidate is a single API call made by Ingabe's own code with its own prompt; no agent, skill stack or tools are loaded, so there is no stack to compare against.

## Blinding
- Fixture root: /Users/macbook/Ingabe/data/external/beans_ibean_test (outside the repo); the candidate never sees a path, a file name or a label: only the photo's pixels and Ingabe's product prompt, which holds no eval word.
- No judge: the scorer is deterministic and reads only the candidate's structured answer.

## Decoys
- 11 synthetic answers run through `score.py --decoys` before the pilot, each with its expected label: no problem listed (healthy); "Bean rust (Uromyces appendiculatus)" (bean_rust); "Angular leaf spot (Pseudocercospora griseola)" (angular_leaf_spot); both causes in two problems (both); "cannot tell" (other); "common bacterial blight" (other); "not rust; angular leaf spot" (angular_leaf_spot); a sign text saying "rust-coloured spots" with cause "cannot tell" (other); cause "cannot tell; rust-coloured lesions" (other); cause "rust-brown spots, most likely angular leaf spot" (angular_leaf_spot); cause "angular leaf spot, unlike rust" (angular_leaf_spot). All 11 must score as expected (11/11 on 2026-12-19 before the pilot); a pass proves the scorer gives no credit for a word in the sign text, for a colour word or for a negated mention.

## Dry run
- `gstack-eval-plan dry-run` (stub model, $0) on the 3 pilot rows: price table ok, reservation fits the cap ok ($0.1629 for one call), retry prompt ok, model rules ok; output budget FAILS its 8,192-token floor because Ingabe's call allows 8,096 tokens (4,000 of thinking plus 4,096 of answer). The run keeps 8,096: it measures the product as shipped. A cut-off answer cannot parse and stops the run (stop rules); every call's output tokens are recorded, and any call at or above 7,500 output tokens is reported.
- Because the dry run did not pass, gstack's pilot ledger refuses to start. The ledger is instead the `cost` of each row in `pilot.jsonl` and `test.jsonl`, priced from the provider's token counts at $4 / $20 per million (Ingabe's `llm_cache.price`); each run starts with `--cap-usd` set to $6.50 minus what earlier runs spent, and Ingabe's own budget check refuses a call once the run's spend reaches it (with 4 photos at once, at most 3 calls already started can pass it).

## Stop rules
- Spend cap $6.50 for the pilot and the test together (the ledger above). If the pilot projects the 128-photo run above $5.50, stop and ask Roger before the test run.
- The pilot (3 validation photos, one per label: angular_leaf_spot_val.0.jpg, bean_rust_val.0.jpg, healthy_val.0.jpg) stops the eval when an answer does not parse, when the scorer's label disagrees with a reading of the answer by eye, or when no pilot photo is labelled right.
- A decoy scored wrong stops the eval until the scorer is fixed (then the decoys run again).
- An answer that does not parse or lacks a field stops the run. A 400, 401, 403 or credit error stops it at once; a 429 or 5xx is retried once after 30 s, then stops it. The cap reached (`OverBudget`) stops it.

## Held-out exposure
| set | prior exposure (which runs, which models) | reservation (what this run may read) |
|---|---|---|
| ibean test (128) | Never sent to a model by Ingabe. The run agent (Claude in this session) viewed 2 of its photos (bean_rust_test.0.jpg, angular_leaf_spot_test.0.jpg) to check the files before this plan and before the product prompt was written; the prompt names no bean disease. The set is public since 2020 and may be in the candidate's training data, which can raise its score. | the 128 photos, each once, through the candidate only; their labels only in the scorer |
| ibean validation (133) | none | 3 photos (one per label) for the pilot |
| ibean train (1,034) | none | not read |
