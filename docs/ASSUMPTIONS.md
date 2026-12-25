# Assumptions

Choices that were made without asking, so that the build could go on. Each has a number, so that "change A4" is
enough. All of them can still be changed, and none costs more than a few hours.

## Worth a look

These touch what you get, what it costs or who sees it.

- **A1. One result holds at most 300 rows and 30,000 characters.** For a longer range the AI app has to ask in
  parts. More would cost more tokens, and apps start to cut long results. `max_rows` and `max_chars` in
  `config.toml` raise it.
- **A2. Daily totals are one row per day.** There are no weekly or monthly totals: the AI adds them up. Google
  offers longer windows, but the last one of a request can be shorter than the others.
- **A3. There is no sign-out command.** To sign out, remove the app's access in your Google Account.
- **A4. Sensitive data is served like everything else.** GPS routes, ECG readings and notes go to the company behind
  the AI app whenever a tool returns them. To keep one kind out, sign in again and leave its permission out, for
  example `auth --skip-scope location`.
- **A5. All twelve read permissions are asked for,** and Google granted them. Two of them, `logged_symptoms` and
  `reproductive_health`, read nothing so far, because Google lets nobody read those kinds of data. They are in the
  list for the day that changes. Leaving them out means deleting two lines in `scopes.py`.
- **A6. One Google Cloud project serves the PC and the Linux machine.** Removing access signs out both.
- **A7. Names on the Linux machine:** the account `healthmcp`, the SSH names `health-mcp` and `health-admin`, port
  8765 for the sign-in. The name `health-admin` is also in the code (`auth.py`), because error messages contain the
  sign-in line.
- **A8. The Linux machine runs Debian 13 or Ubuntu 26.04.** Older ones cannot encrypt the sign-in for one account,
  and the sign-in would have to be stored in plain text.
- **A9. GitHub runs the checks** on Windows and Linux for each push to `main` and each pull request. In a private
  repository this uses some of the free minutes. Delete `.github/workflows/checks.yml` if you do not want it.
- **A10. The plan was cut to a third.** What the code says itself is no longer repeated there.

## What the tools return

- **A11.** Results are one compact JSON text. A copy in the structured form of MCP is left out, because the model
  would get everything twice.
- **A12.** Numbers are rounded to what a person can use: converted values to 3 decimals, minutes to 2, others to 6
  significant digits.
- **A13.** A value that Google leaves out stays out, with two exceptions, because Google's format leaves out zeros
  and "no". A count or sum that is missing inside an existing record is 0. A missing `processed`, `has_gps`,
  `positive`, `onboarded` or `enrolled` is `false`. Other yes/no values, such as `nap`, appear only when they are
  true.
- **A14.** Names of categories, such as `RUNNING` or `DEEP`, stay as Google writes them.
- **A15.** `efficiency_pct` for sleep is calculated here, by the formula in Google's guide: time asleep divided by
  the sleep period.
- **A16.** Limits appear in `meta` only when something was cut. `meta.range` has `to` for a last day that is
  included and `until` for a time that is not.
- **A17.** `get_intraday` leaves out windows without data and counts them, ends at the present moment, and refuses a
  range in the future. A last window that the range cuts short is marked `partial`. The daily tools leave out future
  days.
- **A18.** Route points have UTC times and 6 decimals (about 10 cm). The distance is the sum of the laps.
- **A19.** Any long list in one record is returned in slices when it does not fit, not only the ECG waveform.
- **A20.** `list_data_types` returns type, meaning, tools and status for all types. Everything else about a type
  comes when it is asked for alone.
- **A21.** Joined emoji in names and notes are kept; other invisible characters are removed.
- **A22.** The tools with explicit dates also work when the owner's time zone cannot be found; `meta` says why it is
  missing.
- **A23.** Google writes "0 minutes to fall asleep" for every night that a device detected by itself. Such a 0 is
  left out, because it does not mean "at once". The same goes for the minutes after waking up.
- **A24.** Google gives an ECG the time offset 0 when it does not know the offset. Such a reading is shown in the
  owner's time zone.
- **A25.** An irregular rhythm alert lists each heartbeat once, with the numbers of the windows it belongs to,
  because Google's windows overlap.
- **A26.** Averages, lowest and highest values start with `avg_`, `min_` and `max_` in every tool. A key that ends
  in `_min` is a number of minutes; one that ends in `_per_min` is a rate.

## How it is built

- **A27.** An argument that a tool does not have is refused, so that a misspelt date does not return the default
  range. The MCP SDK has no setting for that; the code uses a hook that its authors call provisional.
- **A28.** No redirect is followed, so the credential only ever goes to Google's fixed address.
- **A29.** Each tool call opens its own connection; the short-lived access is shared in memory. That costs a
  fraction of a second and avoids dead connections.
- **A30.** An answer that takes too long counts as the failure of that one request, a lost network as the failure of
  the whole call.
- **A31.** The code renews the short-lived access itself, with Google's library but without its ready-made session.
  That one gives every request of a series the same time limit, so a call could take minutes instead of 45 seconds.
- **A32.** At sign-in a small listener of our own (`loopback.py`) waits for the browser. The one in Google's library
  takes the first connection for the answer, which can be a request for an icon, and Ctrl+C does not end it on
  Windows.
- **A33.** GPS files are read with Python's own XML parser, which refuses files with a DOCTYPE. The usual extra
  library for this (`defusedxml`) was not added.
- **A34.** `auth` fails only for missing permissions. Additional ones are reported and ignored.
- **A35.** The probe saves nothing. Instead of raw records it prints their structure (`--outline`), so no health
  data lies around on the PC.
- **A36.** The comparison with Google's API description runs at most once per server process, when `auth_status` is
  called.
- **A37.** Development needs uv 0.12 or later. The Linux machine gets exactly the version in `deploy/uv-version`.
  That uv also builds the package, so no other build tool is downloaded.
- **A38.** `ruff` and `mypy` (strict) check the code besides the tests. `anyio`, `pydantic` and `oauthlib` are named
  as dependencies because the code imports them; they were already installed through the others.

## What only a real account can show

- **A39.** The names and units of all fields come from Google's API description. 31 of the 51 kinds of data were
  seen with real records so far; `list_data_types` reports it for each type.
- **A40.** Everything under "What is still open" in the [plan](PLAN.md#what-is-still-open).
- **A41.** What the README says about the menus of AI apps comes from their documentation.

## Added after the test with a real account

What Google did there is in [RESULTS.md](RESULTS.md). These are the choices that followed.

- **A42.** The Google app has the user type *Personal*. Only the account that created it can use it, and that cannot
  be changed later. For more people a new project would be needed.
- **A43.** The box *Use this client for an AI-powered agent* is ticked. Google asks for it when a client serves MCP.
- **A44.** `get_data_points` has pages of its own, cut from Google's largest ones. Each call reads Google's page
  again, which can take a second or two for records by the second.
- **A45.** Uploaded records (`raw`) of steps, heart rate and other kinds without ids can be read for one day at a
  time, because Google leaves some out of longer ranges.
- **A46.** `verified` in `catalog.py` shows which kinds of data the owner has. Remove the marks before making the
  repository public if that says too much.
