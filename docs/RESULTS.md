# What the real API showed

On 2026-12-25 the server was signed in to a real Google Account on a Windows PC. `scripts/smoke.py` passed for all
twelve tools, and `scripts/probe.py` ended without differences after the corrections described here. This page has
what Google's documents leave out or say differently. It is written without ids, host names and measured values, and
later steps of the [plan](PLAN.md#what-is-left) add to it.

Claude Code on the PC connects to the server, and the server's figures agree with those [in the
app](#compared-with-the-app). Not tried yet: a conversation that uses it, and the Linux machine.

## Sign-in

- An app of the user type *Personal* with a client of the type *Desktop app* works for the Google Health API. Google
  granted all twelve permissions and reported no end of the sign-in.
- The permission `nutrition` exists, although Google's API description does not have it.

## Which data can be read

- `symptoms`, `moods`, `menstrual-period` and `ovulation-test` cannot be read by anyone. Google's answer names
  create, update and delete as the only actions. The permissions `logged_symptoms` and `reproductive_health`
  therefore read nothing.
- `floors` can be reconciled and rolled up, but not listed. `activity-level`, `daily-resting-heart-rate` and
  `daily-heart-rate-variability` cannot be rolled up. `skin-temperature-sensors` can be reconciled. All of this is
  in `catalog.py`.
- `basal-energy-burned` is accepted and was empty, so it stays marked as uncertain.
- 31 of the 51 kinds of data were seen with real records; `verified` marks them in `catalog.py`. Of the others there
  was no record to check, so their fields and units still come from Google's description alone.

## How Google hands out records

This is the part with consequences: **Google leaves records out of some answers and does not say so.** Each finding
comes from comparing one long answer with many short ones.

- **Page size.** With pages of 100, up to a third of the reconciled records was missing, also from the first page.
  With the largest size, reconciled records were complete for all 18 kinds of data that were compared, over ranges
  from a day to a year and also over several pages. So `client.py` always asks for the largest page, and
  `get_data_points` hands it on in parts of its own.
- **Largest page.** Google accepts a `pageSize` of 10,000 and returns at most 5,000 records, for `sleep`,
  `exercise`, `food` and `food-measurement-unit` at most 25.
- **Uploaded records (`list`) of kinds without ids,** such as steps and distance, are complete for one day. Over two
  days, minutes with the value 0 were missing; over three days or more, real values too, sometimes without any sign
  of a further page. So `raw` is limited to one day for them. Kinds with ids, such as sleep, workouts and weight,
  were complete over months.
- **Empty pages.** A page can be empty and still have a token for the next one.
- **Order.** Reconciled records come newest first, only those of `swim-lengths-data` oldest first.
- **Page tokens.** When uploaded `exercise` records are asked for in pages of fewer than 10, the token for the next
  page is refused.

`probe.py` keeps an eye on this: it compares the sum of a week of single records with Google's daily totals, for
steps and distance. Daily totals, hourly totals and the sum of the single records were equal for steps, distance,
floors and active energy.

## Days

The nightly values (resting heart rate, heart rate variability, breathing, oxygen) were on the day of waking up, as
`get_sleep` counts it. That was one account in one time zone: for oxygen it can be different [east of
UTC](PLAN.md#risks).

## Compared with the app

One night and one day were compared with the Google Health app for iOS in December 2026. The app can change at any
time without a change of the API, so this is a snapshot. These were equal:

- for the night, the begin and the end, the time in bed, the minutes asleep, awake and in each stage, and the
  efficiency, which this server calculates itself;
- for the day, the steps, the limits of the heart rate zones and the minutes in each zone. The resting heart rate
  equals a mark without a name on the app's heart rate chart.

Two figures need an explanation, which the descriptions of the tools give:

- **Restlessness** in the app is `short_awakenings` in `get_sleep` with `include_details`: as many of them, at the
  same times, with the same sum of minutes. Google's [help page on the sleep
  score](https://support.google.com/googlehealth/answer/14236513) explains the word in the same way.
- **The heart rate range of a day** in the app goes from the lowest to the highest average over 5 minutes. `min_bpm`
  and `max_bpm` of `get_daily_rollup` are single measurements, so their range is wider. `get_intraday` with windows
  of 5 minutes has the averages. Google's help page on heart rate does not say this; it was found by comparing six
  points of the app's chart.

The app's sleep score is not part of the API.

## Ids and errors

- Records from `list` have a `name`, reconciled ones a `dataPointName`. Kinds that cannot be read one by one have
  neither. Ids of both forms are accepted for a single record.
- For an id that does not exist, Google answers 404, or 400 with `INVALID_ARGUMENT` or `INVALID_DATA_POINT_NAME`.
  The server says "Record not found" for all three.
- The route of a workout without GPS is a short file without positions, not an error.

## Limits

The project's quota page shows 300 requests per minute and user, 120,000 per minute and 86.4 million per day. The
probe sends about two per second and was never slowed down.

Daily heart rate is slow at Google: about half a second for each day, so 90 days take most of the 45 seconds that
one tool call has. When the time is up, `get_daily_rollup` returns the newest days and says so. The other daily
values take a few seconds for 90 days.
