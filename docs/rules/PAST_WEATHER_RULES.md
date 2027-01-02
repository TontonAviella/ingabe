# The weather of past days: what Ingabe says about it

Owner: `src/services/weather_service.py` (`past_weather`, `in_all`, `lately`). Sage's tool `get_weather_stats` only hands it on. The forecast is another matter
(`forecast_service.py`), and so is the insurance season, whose rain and usual rain both come from the satellites' rain (CHIRPS, `insurance_engine.py`).
Tests: `src/services/test_past_weather.py`, and with the real database `test_weather_accuracy.py`, `TestWeatherOfCertainDays`.

**1. One answer, one source.** Our record (AgERA5, Copernicus; one figure for a whole district) ends about nine days ago. The weather service (weather models at the middle
of the district) gives the last 92 days. When all days asked for are on record, they come from the record. Else, when the service reaches back to the first of them, all of
them come from the service. Else both are used: the answer names the days that come from the service and says that the two are not to be compared.

*Why:* the two read the same day differently, on half of the days by more than 1 °C and 2 mm. Until 2027-01-02 the newest days came from the one and the older from the
other, in every answer. Proved for a model of it: a source's constant error falls out of a comparison inside that source and stands whole in one across two (Lean 4); in
every order of days arriving no answer compares two sources, leaves out a day that one of them knows, or counts today as measured (TLA+, 6,242 situations). The same rules
are tried on the real code with 400 records drawn by chance.

**2. Words for a change.** Measured on the 30 districts. The limits were chosen on 2 October to 24 December 2026 and tried once on 1 January to 27 September 2026, which had
not been looked at. "The other way" means that another record of the same days goes the opposite direction.

| compared | word | from | the other way in | mark set before | until 2027-01-02, across two sources |
|---|---|---|---|---|---|
| highest temperature, a day and the day before | warmer, colder | 3 °C | 2.0 of 100 | 5 | 18.3 |
| | perhaps warmer, perhaps colder | 1 °C | 16.2 of 100 | 25 | 37.2 |
| highest temperature, mean of 7 days and the 7 before | warmer, colder | 1 °C | 4.7 of 100 | 7.5 | 29.4 |
| rain, 7 days and the 7 before | **none** | | 29.2 of 100 (from 20 mm) | 25: failed | 32.3 |

Rain gets its figures and the sentence that which of two weeks had more rain is not sure. Even months disagree, in 20 of 100 cases where 100 mm lie between: in January and
February 2026 the satellites saw 154 and then 92 mm (mean of the districts), the weather models 126 and then 200. Only rain gauges could say which is right, and we have none.

**3. Sage adds up nothing.** Sums and averages stand in the answer: of all days asked for in each district (`in_all`), of each month (`by_month`), of the last two weeks
(`lately`). They come before the single days, because a later turn of a talk reads only the beginning of an earlier answer. A day without a figure is counted as not known,
never as 0 mm.

**4. Today is a forecast.** The service gives a figure for the whole of today. It stands apart, is in no sum and never among the measured days.

**5. A day is a day in Rwanda.** The server runs on UTC; the days of the record and of the service, and the date Sage is told, are Kigali's.
