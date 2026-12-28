# What Sage remembers: rules

Owners: `src/dependencies/sage_turn_request.py` (`fit_request`: this chat), `src/services/chat_memory.py` (a person's other
chats), `src/services/brain_context.py` (the packet from Brain) with `src/services/brain_service.py` (`notes_for`: what a person asked
Sage to remember), `src/services/admin_boundaries.py` (what a named place is).

Roger, 2026-12-27: Sage did not know "Gahondo from Nyanza", and to "That's not true" she said "I can't see an earlier answer in this
chat". Roger, 2026-12-28: GBrain is not only for drought reports; use its abilities for this, without breaking privacy.

## Rules, and the test that holds each

1. **What was said in this chat stays before Sage.** When a request is too long, the longest tool results are cut first, then the
   calls of earlier questions go; the words of the person and of Sage go last. `test_sage_turn_request.py`
2. **A chat is its owner's alone.** Not the owner of the map, nor an editor, a viewer or a colleague reads it, and nobody writes into
   it. The program asks whose chat it is, and the database asks again (migration `d7f1b4e8a2c5`). `test_chat_memory.py`
   (`test_the_database_shows_a_chat_to_its_owner_alone`, `test_nobody_writes_into_somebody_elses_chat`)
3. **Sage looks into other chats only when the question asks about a talk** ("what did you tell me yesterday?"), only into the
   asker's, and only on maps of the same industry and company. Without a person she looks nowhere.
   `test_other_questions_open_no_chat`, `test_without_a_person_no_chat_is_opened`, `test_sage_looks_back_into_the_askers_chats_only`
   "What did you say?" without a subject means the chat they are in.
4. **None is sent out for this.** Beside a talk its meaning is kept, as numbers made on our own server. With any other maker of
   embeddings nothing is learned, and the words must do. `test_no_chat_is_sent_out_for_its_meaning`,
   `test_only_a_server_of_our_own_is_ours`
5. **A deleted chat leaves nothing**: neither its meanings nor the notes to Sage that quoted it in the owner's other chats. Such a note
   is a message of its own and names the chats it quotes (`<OtherChats chats="...">`). `test_a_deleted_chat_leaves_nothing`
6. **What is not close is not told.** Below `_CLOSE` Sage is told that she finds nothing close, not that nothing was said. The number
   was chosen on 38 questions and checked on 41 others; change it only with a new set written beforehand. The newest 400 talks are
   looked through.
7. An earlier figure was right on its day: Sage is told to measure again before she repeats one.
8. **A look back never holds up an answer**: it has four seconds, and without our server for meanings the words do.
   `test_when_our_server_is_busy_or_away_the_words_do`, `test_a_look_back_that_fails_holds_up_no_answer`
9. **What a person asks Sage to remember comes back in every later chat of theirs, and to nobody else**: by its name, its words or its
   meaning, the newest first with its day. `test_what_a_person_asked_to_remember_comes_back_in_another_chat`
10. **Reports about places come by the place's name only**, never by a word in them, nor because the map in view is large.
   `test_brain_context_packet.py`
11. The name of a drone map is no place, though it may be called after one. `test_words_that_name_no_place_are_not_told_as_one`

## GBrain 0.60.890 and what Ingabe has of it

Looked at on 2026-12-28. GBrain is a program of its own (TypeScript, MIT) for one person's Markdown notes; ours is a Python port of
0.9.2 inside the app's database, with its rules on who reads what. So we take over what it does, not the program.

| What GBrain does | In Ingabe |
|---|---|
| Remembers what it is told, in every later chat | yes, since 2026-12-28 (rule 9); before, the note was kept and never shown |
| Finds an earlier talk by meaning and words | yes, since 2026-12-28 (rules 3 to 8), in the asker's own chats only |
| Brings a page only when its name is said, three at most, the newest first | yes, since 2026-12-28 (rule 10) |
| Pages that only some people read | yes, by the database's own rules (rule 2) |
| Search by meaning and words over all pages | yes, when Sage calls `search_brain` |
| Links between pages (who farms what, which claim is about which field) | the tables and tools are there; nothing fills them yet, 0 links |
| Values through time, with drops marked | the table and the tool are there, 0 values; the satellite maps through time answer this today |
| Refreshes a pinned answer when its source changes | the question cards do this for the farm |
| Marks a planted false claim, joins double persons and companies | no; GBrain's own tests show no gain with the strongest model, or 18% of the doubles found |
