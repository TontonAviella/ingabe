# Question cards asked in Sage's chat

Owner: `src/services/card_questions.py`. The answers belong to `drone_cards.py`, the facts of one plot to `field_facts.py`.

Roger, 2026-12-24: "Sage Chat has to be connected to the Card as well so that it will bring it up quickly when asked in Chat instead of burning tokens looking for the same things on map of drone". On that day every wording of the cards' own questions (50), typed in the chat, went to the model, at 12 to 15 cents a question.

- **A card answers only a question it answers whole.** `asked` wants the card's subject and beside it nothing but plain words. Another word can change what is asked ("which plot has the most plants", "how many plants last month", "count the maize"): the model reads those. When in doubt, the model: a wrong quick answer costs more than a call.
- **No number is made here.** Every figure and word is the card's, or the field's own card's; the reply is shorter, never different. The first sentence is the answer, then how sure it is and where it comes from (the shape of `AnswerStyle` in `system_prompt.py`).
- **What is, not what was, what is right or what to do.** The card says what stood there on the day of the photo: "which crops were grown here", "what crop do I plant now", "what pH is right" and "what do we do about weak crops" go to the model, and so does a question with a second one behind a comma.
- **A card without a result is not said** (`drone_cards.has_result`). "Partly ready" means two things: soil and water have a reading then or have none, and any other card in that state only says what it waits for or how to ask. Such a question goes to the model, which can look elsewhere or have a plot counted.
- **One plot is asked for by its number.** Plot 5 (found by Ingabe) and Field 5 (outlined by a person) are two pieces of land. "This plot" with no number goes to the model. A parcel is the land register's, never a plot of the photo.
- **A question can lean on the one before it** (`may_mean_what_came_before`): "how many plants are there?" after an answer about Plot 5 or Kivumu cell may be about those, and the model has read the conversation. What Sage last answered decides, not how it was asked: after a card of the whole photo, or the satellite's map of it, the next question is read from its card too; after one plot, a place, or any reply of the model's it is not, unless it says "farm" or "photo" itself.
- **The card names what is asked for.** "Which plot is bare?" wants a plot and "which crop is weak?" a crop: the cards of bare and weak places name neither. "Which crop for my field?" asks what to plant, "what is pH?" what a word means.
- **Which photo**: the one the page names, letter for letter, or the only one on the map; between two nobody guesses. (A card question holds plain words only, so a photo called "Plants" is never named by one.)
- **A card that cannot be read leaves the question to the model**, after 20 seconds at most.
- **A chat that only the code has answered is called by its question**: no model is paid for a name.
- **The satellite's card is a map**, so its questions put the map on the photo (`show_plants_and_soil_from_satellite`).
- **The card comes up with the reply.** The saved reply carries `card` (`AnswerCard`: photo, card, plot); the page opens that card once (closed by the reader it stays closed), draws it on the photo while the chat stays open, and goes to the plot. After a reload nothing opens by itself: "See the whole answer" does. No model is ever sent `card`.
- **What people asked is counted without a model** where the words name a card (`asked_questions.learn`).
- A new card needs its subject in `_SUBJECTS` only when people ask for it in other words than its own: its own wordings are known by themselves (`drone_cards.wordings`), and a test holds that every one of them is.
