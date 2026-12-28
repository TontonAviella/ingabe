# What Sage remembers: rules

Owners: `src/dependencies/sage_turn_request.py` (`fit_request`: this chat), `src/services/chat_memory.py` (a person's other
chats), `src/services/gbrain.py` (the real GBrain, which finds talks and notes), `src/services/brain_context.py` (the packet from Brain) with `src/services/brain_service.py` (`notes_for`: what a person asked
Sage to remember), `src/services/admin_boundaries.py` (what a named place is).

Roger, 2026-12-27: Sage did not know "Gahondo from Nyanza", and to "That's not true" she said "I can't see an earlier answer in this
chat". Roger, 2026-12-28: GBrain is not only for drought reports; use its abilities for this, without breaking privacy; and "bring it
new version of GBrain and make it work", the program itself and not a copy of what it does.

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
4. **Nothing is sent out for this.** GBrain runs on our own server, can look up no name but those of our own containers, and has no key
   of any AI provider; its meanings are made by our own Ollama. At another address than one of ours it is not used, and the words must
   do. `test_nothing_is_sent_to_somebody_elses_server` (`test_gbrain.py`)
5. **GBrain finds, our own tables tell.** Every page there names its one reader, a made-up name that says not who it is: one person in
   one industry and one company. From an answer only the number of a talk or note is taken; the words come from our tables, which ask
   again whose they are. The health check asks every ten minutes whether a page reaches somebody else, and raises an alarm if so.
   `test_a_page_names_its_one_reader_whatever_its_words_say`, `test_only_numbers_come_back_and_only_the_askers`,
   `test_a_talk_gbrain_gives_that_is_not_the_persons_is_never_told`, `test_the_health_check_fails_when_a_page_reaches_somebody_else`
6. **A deleted chat leaves nothing**: neither its pages at GBrain, which are taken back at once and removed for good within the hour
   (`deploy/gbrain/start.sh`), nor the notes to Sage that quoted it in the owner's other chats. Such a note is a message of its
   own and names the chats it quotes (`<OtherChats chats="...">`). What cannot be taken back now stays marked and is tried again;
   a page that GBrain was taking while its chat was deleted is taken back too.
   `test_a_deleted_chat_leaves_nothing`, `test_what_cannot_be_taken_back_stays_marked`,
   `test_a_chat_deleted_while_gbrain_takes_it_is_taken_back_all_the_same`
   **What is not close is not told.** Below `_CLOSE` Sage is told that she finds nothing close, not that nothing was said. The number
   was chosen on 38 questions and checked on 41 others; change it only with a new set written beforehand.
7. An earlier figure was right on its day: Sage is told to measure again before she repeats one.
8. **A look back never holds up an answer**: it has four seconds, and without GBrain the words do.
   `test_when_gbrain_is_away_the_words_do`, `test_a_look_back_that_fails_holds_up_no_answer`
9. **What a person asks Sage to remember comes back in every later chat of theirs, and to nobody else**: by its name, its words or its
   meaning, the newest first with its day. `test_what_a_person_asked_to_remember_comes_back_in_another_chat`
10. **Reports about places come by the place's name only**, never by a word in them, nor because the map in view is large.
   `test_brain_context_packet.py`
11. The name of a drone map is no place, though it may be called after one. `test_words_that_name_no_place_are_not_told_as_one`

## GBrain itself

`gbrain` in `docker-compose.yml`: release 0.60.891.0, pinned by its commit, built from source in `deploy/gbrain/`, set up and started by
`scripts/gbrain.sh`, which every release runs. It has its own database, `gbrain`, in our PostgreSQL. All it knows can be made again from
our tables, so it is not in the backup; to begin anew, drop that database and run the script.

Measured on 2026-12-28 through this code, with the 140 talks of the live site under made-up names, on questions written beforehand:

| | The real GBrain | Our copy before it | Words alone (GBrain away) |
|---|---|---|---|
| 38 questions about a talk, on which `_CLOSE` was chosen | 34 right | 33 | 29 |
| 41 others | 35 right (9 of the 10 never said) | 35 | 30 |
| 21 questions about a note | right note for 14 | 12 | not measured |
| 40 questions about something else | a note with 2 of them | | |

Other languages are the weak part: 3 of 5 in the first set. A look back takes 0.8 s, 3 s at most, then the words do. 68 searches
as two people, without any filter of ours, gave 676 pages, none of somebody else. The first learning of all talks took 5 minutes, during
which the words do. After a deletion no word of the page was left in any of its tables.

Its traps, found on the same day: it searches pages by whose they are only when each page names its reader; it refuses to remove
deleted pages for good when they are more than half of all (`--allow-bulk-purge`); a page is found by meaning a few seconds after it
is given; `where` and `explain` need `--surface full`.

**A new release of GBrain**: change the version in `deploy/gbrain/Dockerfile` and `docker-compose.yml`, read its notes on who may read a
page, ask these questions again beside the live one, and compare. It never updates itself.

Still in our own tables, a port of GBrain 0.9.2 (`src/services/brain_service.py`): the pages about places, sources and fields that
`search_brain` reads, and the notes themselves, whose words GBrain only finds.
