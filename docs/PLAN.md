# Plan: Google Health (Fitbit) MCP server in Python

## Context

Develop a maintainable MCP server that lets AI read our Google Health api data that is provided by a wearable. 

The legacy Fitbit Web API is gone: Google ended support on 2026-09-30 and switched the endpoints off on 2026-11-02 (they now return HTTP 410). Its replacement is the **Google Health API** (`https://health.googleapis.com/v4`, launched 2026-03-24, Google OAuth 2.0). This server targets the Google Health API directly and never touches `api.fitbit.com`.

**API baseline.** The API facts below were checked on 2026-12-24 against Google's v4 discovery document (revision 20261217) and developer guides. Nothing has been run against the live API yet, and where Google's documents are silent or disagree the plan says so. Google changes this API roughly monthly, so re-run the probe (Build order, M2) before relying on a detail after that date.

## Decisions

Made:
- **Runtime:** Python, managed by `uv`, with `requires-python = ">=3.12"` (the `mcp` v2 SDK needs 3.11 or later).
- **Data scope (read-only):** Activity & fitness, Health metrics, Sleep. No nutrition, profile, settings, or write scopes.

Assumed. Confirm or change these before implementation:
- **Users:** one person reading their own data with one Google Account. More than one person would change token storage, the tool signatures and the OAuth setup.
- **Clients and transport:** local stdio only. Any MCP client that can launch a local command works; setup and verification use Claude Desktop, whose config also serves Claude Code sessions inside the desktop app.
- **Platform:** built and verified on Windows. Paths are resolved from the home directory, so only token encryption is OS-specific.
- **Data sources:** everything Google Health holds for the account (the API default, `all-sources`), not only wearable-recorded data.
- **Build, not adopt:** community MCP servers for this API exist (none from Google, which publishes only a documentation server). They are not adopted here because the server holds a long-lived credential for health data. Google's own Python clients are not used either: `google-api-python-client` (discovery-based REST, the one Google's client-libraries page lists; it adds `httplib2` as a second HTTP stack) and `google-devicesandservices-health` (generated gRPC client, 0.x). Five REST calls through google-auth's `AuthorizedSession` do not justify either.
- **Name:** `google-health-mcp` stays the repo, package and command name. This project is not published to PyPI, where a different, third-party Google Health MCP server already owns that name, so never install it by name with `pip` or `uvx`. Rename before publishing.

"Maintainable" means three checkable things: which operations, shape, scope, filter field and range limit each type has live in one catalog table that a probe script can re-validate against the live API (value fields and units live in `shaping.py` and are pinned by fixtures); tests exercise the server through the SDK's own client; `uv.lock` is committed.

## Prerequisites for the account owner

These need a browser sign-in and cannot be automated.

1. A personal Google Account that is linked to Google Health: sign in to the Google Health mobile app (the former Fitbit app) with it and confirm the wearable's data is there. Legacy Fitbit-only accounts and Google Workspace accounts cannot use the API.
2. Install `uv`: `winget install astral-sh.uv` (or the PowerShell installer from astral.sh), then open a new terminal so `uv` is on PATH.
3. In Google Cloud Console:
   - Create a new project used only for this server and enable **Google Health API** (`health.googleapis.com`). Publishing the app, and later removing its access, apply to the whole project, so do not reuse one that serves anything else.
   - Google Auth Platform, **Audience** page: user type **External**.
   - **Data Access** page: add the three read-only scopes below.
   - **Audience** page: press **Publish app** so the publishing status is **In production**. Do not submit the app for verification.
4. Create an OAuth client of type **Desktop app**, download its JSON when it is created, and save it as `client_secret.json` in the secrets folder (`~/.google-health-mcp/`, which is `%USERPROFILE%\.google-health-mcp\` on Windows).
5. Be available at milestone M1 to run the `auth` command. It is a browser sign-in that nobody else can do, and it is repeated whenever the scopes or the publishing status change.

Why "In production" and not "Testing": for an app in Testing status Google expires the refresh token 7 days after consent, so every tool would stop working weekly until `auth` is re-run. Google lets an unverified app with fewer than 100 users stay in production; the consent screen then shows an "unverified app" warning, which you continue past. Testing status is fine for a short experiment (add yourself as a test user and expect the 7-day expiry).

Scopes requested (all `https://www.googleapis.com/auth/googlehealth.` prefixed):
`activity_and_fitness.readonly`, `health_metrics_and_measurements.readonly`, `sleep.readonly`. Google classifies all three as restricted.

## Conventions

These apply to every tool. They exist because each one, left unstated, produces wrong or missing data.

### Dates and times
- **Inputs** are local wall-clock values with no offset. `start_date` / `end_date` take a date (`YYYY-MM-DD`). `start` / `end` (on `get_intraday` and `get_data_points`) take either two dates or two date-times (`YYYY-MM-DDTHH:MM[:SS]`); the server always sends seconds, which the API's literal format requires, and for daily-shaped types only the date part is used and both dates are included.
- **Defaults.** Every range parameter is optional. A range defaults to today and the six days before it, except in `get_intraday`, where it defaults to today from local midnight. If only the start is given, the range ends today; if only the end is given, the call is rejected with a message asking for the start.
- **Date ranges include both end dates.** The API's ranges are closed-open, so the server sends `>= start` and `< end + 1 day`. **Date-time ranges are closed-open as given** (`>= start`, `< end`, nothing added). The tool descriptions say so.
- **Record tools filter on the API's civil-time fields** (see the catalog), which mean "the wearer's own clock", so no time zone is needed.
- **A sleep session belongs to the date it ends** (the wake-up date). The API can filter sleep only by end time; a start-time filter is rejected.
- **Returned times are local ISO 8601 with their UTC offset.** Records carry their own offset (`startUtcOffset` / `endUtcOffset`, or `utcOffset` on samples); daily types return a `date`.
- **`rollUp` (intraday) takes and returns UTC instants only.** The server converts local input to UTC and results back to local using the operating system's zone (`datetime.astimezone()`, which needs no `tzdata`). This is right while the wearer and the machine share a time zone, and the result says which offset was used.
- **Daylight-saving changes.** A local date-time that does not exist, or that occurs twice, on the day the clocks change is rejected with a message asking for a nearby time. Whole dates are always accepted.
- Every result's `meta` includes `today` (the server's local date) so the model does not have to guess it. In the daily tools the row for today is marked `partial: true`: the day is not over and the wearable may not have synced.

### Output, pagination and budget
- **Results are text-only JSON.** Every tool returns one envelope, `{"data": [...], "meta": {...}}`, and is registered with `structured_output=False`: structured output would send the same JSON twice (a text block and `structured_content`), and the model reads the text block.
- **One budget per call**, set in `config.py`: at most **300 rows** and **30,000 characters** of JSON, whichever is reached first. For scale, Claude Code warns above 10,000 tokens of tool output and moves results over 25,000 tokens or 50,000 characters into a file.
- **Range caps per call:** 90 days for `get_daily_summary` and `get_daily_rollup`; 12 days for `get_intraday`. `get_sleep`, `get_exercises` and `get_data_points` have no day cap and are limited by the budget (roughly 100 nights of sleep summaries, or about 8 nights with stages).
- **Order.** `list`, `rollUp` and `dailyRollUp` are documented to return newest first. `reconcile`, which the record tools use by default, documents no order: newest first is assumed until the probe (M2) records it. Whatever the order, the server sorts what it returns oldest to newest.
- **`get_sleep` and `get_exercises` follow `nextPageToken` themselves** (the API gives at most 25 sessions per page) until the range is covered or the budget is reached. A cut drops the oldest part and never splits a date: sleep is cut between wake-up dates and exercise between start dates, so every date inside `covered` is complete. `meta` then says `truncated: true`, gives `covered: {from, to}` and says how to narrow the request. `get_daily_summary`, `get_daily_rollup` and `get_intraday` also follow `nextPageToken` to the end; their ranges are capped, so this is bounded.
- **`get_data_points` returns exactly one API page per call** and never cuts it, because the API's token resumes after the whole page and cut records would be skipped for good. It exposes `page_size` (default 100, maximum 300; for `sleep` and `exercise` the server lowers it to 25, the API's maximum, and says so in `meta`) and `page_token`, and returns the next token as `meta.next_page_token`. If the shaped page is over the character budget the call raises `ToolError` asking for a smaller `page_size`. A token is valid only when every other argument is unchanged.
- **`get_intraday` accepts `window_minutes` of 1, 5, 15, 30 or 60.** It picks the smallest of those, never below the requested one, whose row count fits, and always sends `pageSize`. If the shaped result is still over the character limit, it fetches again at the next larger window. Within the 12-day cap 60-minute windows always fit the row limit; if they still exceed the character limit, the oldest rows are dropped with `truncated: true` and `covered`. Rows carry the window's start only, and `meta` reports `window_minutes_used`.
- **Rollup range limits** belong to `rollUp` and `dailyRollUp` only: 14 days for `heart-rate`, `total-calories`, `active-minutes` and `calories-in-heart-rate-zone`, 90 days for other types. `list` and `reconcile` have no range limit. With the caps above, the only request that must be split is `dailyRollUp` on those four types, which the client sends as consecutive 14-day requests. Daily windows are always one day. Multi-day windows are deliberately left out: the API shortens the last window of every request and limits `windowSizeDays` times `pageSize` to the type's maximum, so they cannot be chunked safely, and the model can add up days itself.

### Errors
- **Every failure the user can act on reaches the model as `ToolError`** (`mcp.server.mcpserver.exceptions.ToolError`), raised at the tool boundary in `server.py`. From `mcp` 2.1 on, any other exception is replaced by the bare text "Error executing tool <name>". A `ToolError`'s own text arrives prefixed with "Error executing tool <name>: ".
- `client.py` and `auth.py` stay free of MCP imports and raise their own exception types; one decorator in `server.py` converts them. It uses `functools.wraps` and sits beneath `@mcp.tool(...)`, so the SDK still reads the real signature.
- Tools never return an error as a normal result, with two deliberate exceptions that their descriptions state: `auth_status` reports auth states as data and never raises, and `get_daily_summary` can blank single columns (see the tools table).

| Condition | How it is detected | What the model is told |
|---|---|---|
| No token, or token unreadable | token store | run the auth command (exact command given) |
| Refresh token expired or revoked, or OAuth client no longer valid | `google.auth.exceptions.RefreshError` with `retryable` false; Google's error body (`invalid_grant`, ...) is its second argument. Raised inside the request call, before the API request is sent | same |
| Google's token endpoint unavailable | any other `RefreshError` (`retryable` true, or no error body) | could not reach Google, try again |
| Network failure | `google.auth.exceptions.TransportError`, `requests.RequestException` | same |
| Account not linked to Google Health | HTTP 400 with reason `ACCOUNT_NOT_LINKED` | sign in to the Google Health app with this account |
| Other 400 (bad filter, bad range, unsupported operation) | HTTP 400 | Google's `error.message` plus the reason codes in `error.details[]` (`reason`, `metadata.detailedReasons`) |
| 401 after google-auth's own refresh-and-retry | HTTP 401 | run the auth command |
| Scope missing | HTTP 403 naming `MISSING_OAUTH_SCOPE` | run the auth command and tick every box |
| Other 403 | HTTP 403 | Google's message and reason codes, plus a hint that a Fitbit account not yet moved to a Google Account causes this |
| 429, 503, 504 | retried up to 3 times | rate limited or unavailable, wait and retry |
| Any other status | HTTP status | the status code and Google's `error.message`, or the first 200 characters of a body that is not JSON |

- Error bodies are `google.rpc.Status` JSON (`error.code`, `error.status`, `error.message`, `error.details[]`). Parse defensively and map on the reason, not only the HTTP code.
- **One deadline of about 45 s per tool call**, checked before every request, retry and backoff sleep. A request's timeout is `(5, min(30, time left))` (google-auth's default is 120 s). Retries wait about 1, 2 and 4 s plus jitter and are skipped when they would pass the deadline. At the deadline the call returns what it has with `truncated: true`, or raises a try-again `ToolError` if it has nothing. A request already in flight can overrun it. 45 s is a cautious choice: Claude Desktop documents no tool-call timeout.
- **Cancellation.** Sync handlers are not interrupted when a call is cancelled, so a cancelled call would keep fetching. Before each request the client calls a checkpoint that `server.py` supplies (`anyio.from_thread.check_cancelled()`), which keeps `client.py` independent of the server layer.
- The auth command quoted in errors is built from the running launcher's own path, so it works from any directory.

### Credentials
- **Location:** `~/.google-health-mcp/`, resolved with `Path.home()`. There is no override, because MCP clients start the server with their own reduced environment and a variable set in one place would split the store. Nothing lives under AppData: Claude Desktop for Windows is an MSIX package, and Windows redirects new folders that such an app's child processes create under `%APPDATA%` or `%LOCALAPPDATA%` into a per-package private store, so the server and a terminal-run `auth` could end up with different token files.
- **Files:** `client_secret.json`, plus the token. On Windows the token is `token.bin`, encrypted with DPAPI (`win32crypt.CryptProtectData`; `pywin32` is already installed with `mcp` on Windows, and is declared explicitly). The token file holds the refresh token, the client secret and the `healthUserId`; the first two make it a complete credential, and Google's Health API user data policy lists keeping OAuth tokens encrypted at rest among its required security measures. The short-lived access token is not stored. Elsewhere there is no encrypted store yet: the token is `token.json` with mode 0600, and `auth` warns that it is plaintext.
- **Only the `auth` command writes the token**, atomically (temp file in the same folder, then `os.replace`). The server never writes it: a Google refresh returns no new refresh token, so there is nothing to persist.
- **The server touches neither the network nor the token at import or startup.** Each tool call gets its client from `get_client()`, which stats the token file and, under a lock, rebuilds `Credentials` and the `AuthorizedSession` when the file changed or after a `RefreshError`. A re-auth therefore takes effect without restarting the MCP client.
- **All three scopes are required.** Google's consent screen lets the user untick individual scopes. `auth` sets `OAUTHLIB_RELAX_TOKEN_SCOPE=1` before the flow (otherwise oauthlib raises on a partial grant), then compares `granted_scopes` on the returned credentials with `SCOPES`. It saves the token only if all three were granted; otherwise it names the missing ones, asks for `auth` to be run again with every box ticked, and exits non-zero.
- **Identity check.** After the token exchange `auth` calls `GET /v4/users/me/identity`. On `ACCOUNT_NOT_LINKED` it prints the fix and exits non-zero without saving, so a successful `auth` means the account can actually be read. `auth` stores the returned `healthUserId` inside the token file and refuses a later sign-in that returns a different one unless it is run as `auth --switch-account`, so a re-auth in a browser signed in to another Google Account cannot silently change whose data the server reads. With no readable token there is nothing to compare, and the account is accepted.
- **Disclosure.** Before opening the browser, `auth` prints the scopes it will request and that tool results go to the model provider of whichever MCP client calls the server.
- **Removing access** needs no command: delete the token file and remove the app's access in the Google Account. The README says how.

### Logging and privacy
- Logs go to stderr only (stdout is the JSON-RPC stream), at WARNING, and never contain tokens, headers or response bodies. The SDK logs an unexpected exception with its traceback, so exceptions raised by `client.py` and `auth.py` never carry a response body or a token in their message.
- Tool results are health data. They go to whichever model provider the MCP client uses and into that client's transcripts. The README says so.

## Project layout

```
pyproject.toml            # start from `uv init --package --python 3.12`, then edit as below
uv.lock                   # committed
.python-version           # 3.12
.gitignore                # .venv/, __pycache__/, .pytest_cache/, dist/, captures/, token.bin, token.json, client_secret*.json
README.md                 # setup, client config, privacy note, troubleshooting
src/google_health_mcp/
  __init__.py
  __main__.py             # main(): `serve` (default, stdio MCP) | `auth [--switch-account]`
  config.py               # secrets folder, SCOPES, BASE_URL, budget, timeouts
  auth.py                 # token store, OAuth flow, identity check
  catalog.py              # per-type table (below) and the filter builder
  client.py               # HealthClient: REST calls, paging, chunking, retry, error mapping
  shaping.py              # compact the verbose API JSON for the model
  server.py               # module-level `mcp = MCPServer(...)`, tools, error boundary
scripts/
  probe.py                # one minimal live request per (type, operation)
  smoke.py                # launches the real command over stdio and calls every tool
tests/
  conftest.py, test_catalog.py, test_filters.py, test_client.py,
  test_shaping.py, test_auth.py, test_server.py
  fixtures/               # reduced, made-up API responses
```

`uv init --package --python 3.12` writes the `[build-system]` table that uv needs before it will install the project and create the console script; without `--python`, `.python-version` and `requires-python` follow whichever interpreter uv finds first. Then edit `pyproject.toml` to contain:

```toml
[project]
requires-python = ">=3.12"
dependencies = [
  "mcp>=2.4,<3",
  "google-auth",
  "google-auth-oauthlib",
  "requests",
  "pywin32>=311; sys_platform == 'win32'",
]

[project.scripts]
google-health-mcp = "google_health_mcp.__main__:main"
```

`uv init` writes the script entry as `google_health_mcp:main`, which must be changed as shown. `uv add --dev pytest responses` creates the dev group. `uv init` does not write `uv.lock`: the first `uv add` or `uv lock` does, and it is committed straight away, because `uv sync --locked` fails without it. `requests` is used because google-auth's `AuthorizedSession` is a `requests.Session`; `mcp>=2.4` because earlier 2.x releases differ in error and output behaviour.

## Key modules

### `catalog.py`
One table is the single source of per-type facts about operations, filters and limits. Each row has: the type id (kebab-case, used in the URL), its shape, its scope, which operations it supports, its rollup range limit, a one-line description naming the value and its unit, and whether the probe has verified its response shape. `list_data_types` returns all of these. Two names are derived from the id: the **filter prefix** (snake_case, `daily-resting-heart-rate` becomes `daily_resting_heart_rate`) and the **response key** (camelCase, `dailyRestingHeartRate`). Operations follow Google's data-types table as of the API baseline.

| Type | Shape | list | reconcile | rollUp | dailyRollUp |
|---|---|---|---|---|---|
| *Scope `activity_and_fitness.readonly`* | | | | | |
| `steps`, `distance`, `active-energy-burned`, `active-zone-minutes`, `time-in-heart-rate-zone`, `sedentary-period` | interval | yes | yes | yes | yes |
| `active-minutes` | interval | yes | yes | yes, 14 d | yes, 14 d |
| `floors` | interval | no | yes | yes | yes |
| `total-calories`, `calories-in-heart-rate-zone` | interval | no | no | yes, 14 d | yes, 14 d |
| `exercise` | session | yes | yes | no | no |
| `daily-vo2-max` | daily | yes | yes | no | no |
| `vo2-max` | sample | yes | yes | no | no |
| *Scope `health_metrics_and_measurements.readonly`* | | | | | |
| `heart-rate` | sample | yes | yes | yes, 14 d | yes, 14 d |
| `core-body-temperature`, `weight`, `body-fat` | sample | yes | yes | yes | yes |
| `heart-rate-variability`, `oxygen-saturation`, `height` | sample | yes | yes | no | no |
| `daily-resting-heart-rate`, `daily-heart-rate-variability`, `daily-oxygen-saturation`, `daily-respiratory-rate`, `daily-sleep-temperature-derivations` | daily | yes | yes | no | no |
| *Scope `sleep.readonly`* | | | | | |
| `sleep` | session | yes | yes | no | no |

"14 d" marks the types whose rollup range is limited to 14 days; all other rollups allow 90.

The catalog is a deliberate subset of what the three scopes can read. These stable v4 types are left out for now: `activity-level`, `altitude`, `run-vo2-max`, `swim-lengths-data`, `blood-glucose`, `daily-heart-rate-zones`, `respiratory-rate-sleep-summary`. Adding one is a catalog row plus a probe run. `v4beta` types are out of scope.

The filter builder emits only `field >= "a" AND field < "b"`. `>=` and `<` are the only comparison operators the API accepts, and the builder never uses `OR`. The field is chosen by shape:

| Shape | Filter field | Literal |
|---|---|---|
| interval | `<prefix>.interval.civil_start_time` | `YYYY-MM-DD` or `YYYY-MM-DDTHH:mm:ss` |
| sample | `<prefix>.sample_time.civil_time` | same |
| daily | `<prefix>.date` | `YYYY-MM-DD` |
| session, `exercise` | `exercise.interval.civil_start_time` | `YYYY-MM-DD` or `YYYY-MM-DDTHH:mm:ss` |
| session, `sleep` | `sleep.interval.civil_end_time` | same |

Each tool checks the catalog before calling the API and rejects an unsupported combination with a message naming the tool that does serve the type.

### `client.py`
`HealthClient` wraps `google.auth.transport.requests.AuthorizedSession` (automatic access-token refresh). All paths are under `https://health.googleapis.com/v4/users/me`.
- `get_identity()` -> `GET /identity`
- `reconcile(data_type, filter, page_size, page_token)` -> `GET /dataTypes/{t}/dataPoints:reconcile`. De-duplicated across sources and sync sessions. Per the discovery schema these records have no `dataSource` and their id field is `dataPointName`; one example in Google's guides shows `name` and `dataSource` instead, so shaping reads the id from either field until the probe settles it.
- `list(data_type, filter, page_size, page_token)` -> `GET /dataTypes/{t}/dataPoints`. Raw records as uploaded, with `dataSource`; overlapping records are all returned.
- `daily_roll_up(data_type, start_date, end_date)` -> `POST /dataTypes/{t}/dataPoints:dailyRollUp` with body `{"range": {"start": {"date": {"year": Y, "month": M, "day": D}}, "end": {"date": {...}}}, "windowSizeDays": 1}`. `end` is exclusive, so it is the day after `end_date`.
- `roll_up(data_type, start_utc, end_utc, window_seconds)` -> `POST /dataTypes/{t}/dataPoints:rollUp` with body `{"range": {"startTime": "...Z", "endTime": "...Z"}, "windowSize": "300s", "pageSize": N}`. `windowSize` is a duration in seconds with an `s` suffix.
- Both rollup responses are `{"rollupDataPoints": [...], "nextPageToken": ...}`; list and reconcile return `{"dataPoints": [...], "nextPageToken": ...}`.
- Paging, chunking, retry, the deadline and the error mapping all live here, in one `_request` path.
- No `dataSourceFamily` is sent, so every call uses the API default (`all-sources`) and rollup and record tools agree.

### `auth.py`
- `run_auth_flow()` -> `InstalledAppFlow.from_client_secrets_file(...).run_local_server(port=0, timeout_seconds=300)`, then the scope and identity checks, then the atomic save. Invoked only by the `auth` CLI command, **never** from inside the MCP server (a stdio server must not open browsers or print to stdout). A Desktop client always receives a refresh token, so no `prompt` parameter is needed.
- `load()` returns a status (`ok`, `missing`, `unreadable`) with the credentials, and never raises for auth-state problems.

### `shaping.py`
The API returns verbose protobuf-JSON (int64s as strings, nested intervals, values in base units). Compact it:
- int64 strings become ints; times follow the conventions above.
- **Keys carry their unit:** `distance_m` (API: millimetres), `kcal`, `bpm`, `hrv_ms`, `spo2_pct`, `breaths_per_min`, `weight_kg` (API: grams), durations in minutes (API: strings such as `"1800s"`).
- **Missing is not zero.** A rollup window that comes back without its value object is reported as `null` (no data recorded), and an explicit 0 stays 0. Inside a value object that is present, an absent sum or count field counts as 0, because protobuf-JSON omits zero-valued fields; the same holds for count fields in list and reconcile records.
- `sleep` and `exercise` return summaries by default, with stages and splits only when `include_details=True`.
- Sleep summary: local start and end, wake-up date, `minutes_asleep`, `minutes_awake`, `minutes_in_sleep_period`, per-stage minutes, `main_sleep`, `nap`, `processed`, `stages_status` and `efficiency_pct`. Google can return a session before its stages are processed, so `processed` and `stages_status` say whether the stage figures are final. The API has no efficiency field, so it is **derived** (`100 * minutesAsleep / minutesInSleepPeriod`, rounded) and labelled as derived.
- Exercise summary: `exerciseType`, `displayName`, local start, active minutes, `distance_m`, `kcal`, average heart rate.
- Shaping is an allow-list: only named fields are emitted, so free-text fields such as an exercise's `notes` never reach the model.

### `server.py` — tools

`server.py` defines one module-level `mcp = MCPServer("google-health", version=..., instructions=..., log_level="WARNING")` (`from mcp.server.mcpserver import MCPServer`) and registers every tool on it.
- Handlers are plain `def` functions annotated `-> dict[str, Any]`. v2 runs them on worker threads and clients may call read-only tools in parallel, which is why `get_client()` takes a lock.
- Each is registered with `structured_output=False` (see Conventions) and `annotations=ToolAnnotations(read_only_hint=True)` (from `mcp.types`). Note that v2 decides structured output from the return annotation, and a bare `dict` or no annotation also yields text only.
- Tool descriptions and the server `instructions` (kept under about 4,000 characters) are the only place the model learns the units, the wake-up-date rule, the range rules and the limits, so they are written as part of the work, not afterwards.

| Tool | Purpose | API call |
|---|---|---|
| `auth_status` | Token present, a live check (ok / re-auth needed / not linked / offline / other, with Google's message), token file location relative to `~` and its modified time, today's date, how to fix | local, plus `getIdentity` |
| `list_data_types` | The catalog: type, scope, shape, description with unit, whether its shape is verified, and which tools serve it | local only |
| `get_daily_summary(start_date=None, end_date=None, metrics=None)` | One row per day with the nine columns below; null where there is no value | `dailyRollUp` and `reconcile`, merged by date |
| `get_daily_rollup(data_type, start_date=None, end_date=None)` | One row per day for a type the catalog marks dailyRollUp-capable | `dailyRollUp` |
| `get_intraday(data_type, start=None, end=None, window_minutes=5)` | Series within days for a rollUp-capable type (heart rate every 5 minutes as average, minimum and maximum; steps per hour) | `rollUp` |
| `get_data_points(data_type, start=None, end=None, raw=False, page_size=100, page_token=None)` | Records for any type with record operations. De-duplicated by default; `raw=True` returns the individual records before de-duplication, each with its source, shaped by the same allow-list. `sleep` and `exercise` come back as summaries | `reconcile`, or `list` when `raw=True` |
| `get_sleep(start_date=None, end_date=None, include_details=False)` | Sleep sessions by wake-up date | `reconcile` on `sleep` |
| `get_exercises(start_date=None, end_date=None, include_details=False)` | Workouts by local start date | `reconcile` on `exercise` |

`get_daily_summary` takes `metrics` as an optional list of column names; omitted means all nine, an empty list is rejected, and only the sources for the listed columns are requested.

| Column | Source | Field |
|---|---|---|
| `steps` | `dailyRollUp` on `steps` | `steps.countSum` |
| `distance_m` | `dailyRollUp` on `distance` | `distance.millimetersSum` / 1000 |
| `floors` | `dailyRollUp` on `floors` | `floors.countSum` |
| `total_kcal` | `dailyRollUp` on `total-calories`, in 14-day chunks | `totalCalories.kcalSum` |
| `active_zone_minutes` | `dailyRollUp` on `active-zone-minutes` | `sumInFatBurnHeartZone` + `sumInCardioHeartZone` + `sumInPeakHeartZone` |
| `resting_hr_bpm` | `reconcile` on `daily-resting-heart-rate` | `dailyRestingHeartRate.beatsPerMinute` |
| `hrv_ms` | `reconcile` on `daily-heart-rate-variability` | `dailyHeartRateVariability.averageHeartRateVariabilityMilliseconds` |
| `spo2_pct` | `reconcile` on `daily-oxygen-saturation` | `dailyOxygenSaturation.averagePercentage` |
| `breaths_per_min` | `reconcile` on `daily-respiratory-rate` | `dailyRespiratoryRate.breathsPerMinute` |

The four `reconcile` sources are filtered on `<prefix>.date` and merged with the rollups by date. A failure that belongs to one source only (400 or 403 for that one type, a 429 or 5xx that outlasts its retries, or the deadline passing before that source was fully fetched) leaves that whole column null and is listed in `meta.errors`, so a null caused by a failure is never mistaken for missing data. Anything that would fail every source (no token, a refresh failure, 401, a network failure, an unlinked account) raises `ToolError` as in the error table, and so does a call in which every requested source failed, so an all-null result never hides an auth problem. Daily SpO2 keeps the date the API gives it; see the risks. `hrv_ms` is Google's daily figure: for Fitbit and Pixel Watch it is the median RMSSD over the main sleep rather than a mean, and the tool description says so.

Input validation: dates and date-times in the formats above, a data type that exists in the catalog and supports the operation, an allowed `window_minutes`, ranges within the per-call caps. Problems are raised as `ToolError` with a message that states the rule.

### `__main__.py`
`main()` parses `serve` (the default when no argument is given) and `auth`, which takes one flag, `--switch-account` (see Credentials). Only the `serve` branch imports `server.mcp` and calls `mcp.run()` (stdio), so `auth` never constructs the server or configures its logging.

## Build order

The unknowns come first. Each milestone has an exit check. Everything from M1 on that touches the live API or a real client (M1 to M3, the M2 captures used in M4, and verification steps 2 to 6) runs on the account owner's machine, as the OS user who ran `auth`.

- **M0. Decisions.** The "Assumed" list above is confirmed or changed; prerequisites 1 to 4 are done.
- **M1. Auth.** The environment (see Client configuration), the `auth` command, the token store and `get_identity`. The account owner then runs `.venv\Scripts\google-health-mcp auth` from the project folder in an ordinary terminal (`.venv/bin/google-health-mcp auth` on macOS and Linux). Exit: `auth` reports the identity check as OK and all three scopes as granted, the token file is at the reported path, and the Cloud Console shows the publishing status as In production. If the token response carries `refresh_token_expires_in`, `auth` prints it: Google documents that field for time-limited grants, so a value near 604,800 seconds means this token will expire in 7 days.
- **M2. Probe.** `scripts/probe.py` makes one request per catalog row and supported operation, at least 0.4 s apart. Each `list` and `reconcile` request sends the filter that the filter builder produces for that type over the last 30 days, with `pageSize=2`, so the filter field is exercised even when the account has no data and the order of two records can be read. Each rollup request covers one day. It prints the HTTP status, the error reason, how many records came back and which of two came first. Only when run with `--save` does it write raw responses under `captures/` (git-ignored). It also tries the combinations the catalog marks unsupported. Run it once with `--save`, because M4 needs the captures. Exit: every supported combination returns 200, and the catalog is corrected where Google's documents disagree with the API. This settles the filter fields, the order of `reconcile` results and the documented conflicts for every type, and the response shapes of the types the account has data for. A type with no data keeps a shape taken from the discovery schema and is marked unverified in `list_data_types`.
- **M3. Walking skeleton.** A server with `auth_status` only, registered in the real client. Exit: `scripts/smoke.py` passes and the client lists the tool.
- **M4. Tools**, in the order `get_sleep`, `get_daily_summary`, then the rest. Shaping is written against the M2 captures. Committed fixtures are hand-reduced copies in which every measured value, timestamp, device name and identifier (including the user id inside `name` / `dataPointName`) is replaced with made-up data. Delete `captures/` once the fixtures are committed: it is raw health data stored unencrypted.
- **M5. Verification** (below).

## Client configuration (goes in README)

Create and update the environment with every MCP client quit: `uv sync --locked`. Run it from an ordinary terminal, never from a shell that the Claude desktop app started (its Code tab included). This applies to the first `uv add` as well, because it creates `.venv`. uv keeps the Python it downloads under `%APPDATA%\uv`, and the AppData redirection described under Credentials applies to it too, so an environment first created from inside the app can point at an interpreter that a terminal-run `auth` and other MCP clients cannot find. Check: `.venv\Scripts\python.exe --version` works in an ordinary terminal. Repair: delete `.venv` and sync again from an ordinary terminal.

Clients launch the script inside the project's environment directly. Compared with `uv run`, this does not lock and sync on every start, does not need `uv` on the client's PATH, and cannot fail because uv is updating files that a running server holds open. uv installs the project in editable mode, so the server runs whatever is checked out in the working tree. For a server that changes only when deliberately updated, sync a second environment with `--no-editable --no-dev` (set `UV_PROJECT_ENVIRONMENT` to its folder) and point the client at that one.

Claude Desktop: open Settings, Developer, Edit Config and add one entry under the top-level `mcpServers` key, keeping whatever the file already contains:
```json
"google-health": {
  "command": "C:\\path\\to\\google-health-mcp\\.venv\\Scripts\\google-health-mcp.exe",
  "args": []
}
```
Then quit Claude Desktop from the system tray (closing the window is not enough) and reopen it. This one entry also serves Claude Code sessions inside the desktop app.

Standalone Claude Code CLI, if installed:
```
claude mcp add --scope user google-health -- C:\path\to\google-health-mcp\.venv\Scripts\google-health-mcp.exe
```
Without `--scope user` the server is registered only for the folder the command was run in. With it, the health tools are available in every project's sessions.

On macOS and Linux the script is `.venv/bin/google-health-mcp`.

## Verification

1. `uv sync --locked`, then `uv run pytest`. The tests cover:
   - the catalog: every id's derived filter prefix and response key, the 14-day set, and the tool-for-type lookup used in rejection messages;
   - the filter builder, against the example strings in Google's filter documentation;
   - ranges and budget: the default range, inclusive end dates, date-time ends, the wake-up date, local-to-UTC conversion across a DST change, rejection of a local time that does not exist or occurs twice, the 12- and 90-day caps, window selection, and a cut that lands on a date boundary with the right `covered`;
   - the client: exact URLs and request bodies, paging, 14-day chunking, the deadline, two overlapping calls with an expired access token, and each row of the error table, using `responses`;
   - shaping, against the reduced fixtures, including null versus 0;
   - the token store: round trip, a partial grant being refused, a different `healthUserId` being refused and then accepted with `--switch-account`, and path resolution with the home directory patched;
   - the server, through the SDK's in-memory client (`from mcp import Client`, `async with Client(mcp) as c`): the tool list and input schemas, each error arriving with `is_error` set and containing the expected text, the daily-summary merge with missing days and with one failing source, and `metrics=["steps"]` requesting only steps. These tests are async: mark them `@pytest.mark.anyio` and add an `anyio_backend` fixture that returns `"asyncio"`.
2. `auth` has been run by the account owner (M1), and `auth_status` reports the live check as ok.
3. `uv run python scripts/probe.py`: every catalog row passes (the M2 exit).
4. `uv run python scripts/smoke.py`: it launches the real executable over stdio through the SDK client (`from mcp import Client, StdioServerParameters`; `Client(StdioServerParameters(command=...))`), lists the tools, calls each one over a two-day range, asserts that none returns an error, and prints result sizes, not values.
5. In the real client, in a chat and in a Claude Code session:
   - `auth_status` reports the same token modified time that the file shows on disk;
   - "How did I sleep last night?" returns the session whose wake-up date is today, and its duration and stage totals match the Google Health app;
   - a 7-day daily summary matches the app for steps and resting heart rate on two chosen days.
6. Failure path: move the token file away. The next tool call tells the model the exact auth command. Restore the file, and the next call works without restarting the client.
7. `git status` shows no token, client secret or `captures/` content.

## Assumptions / open risks

- **Publishing without verification.** Google documents that an unverified app with under 100 users may stay In production and that production refresh tokens do not expire after 7 days. The Health setup guide itself keeps apps in Testing with test users, so this is Google's general rule, untried for the restricted Health scopes. If publishing or the consent screen refuses, next try Google's "Personal" user type: it is documented for an app whose only user is its creator, with no verification, no unverified-app warning and no 7-day expiry. It can only be chosen when a project is first configured (an External project cannot be switched), and only the Google Account that created the project can authorize, so it needs a new Cloud project created by the account that holds the health data, with a Desktop app client. Nothing documents Personal for the Health scopes either. Only if both fail, fall back to Testing status with a weekly `auth`. A token issued while the app was in Testing may keep its 7-day expiry, so run `auth` again after publishing.
- **Google's documents disagree in three places, and the plan follows the discovery document and the data-types table until the probe (M2) settles them:** whether `floors` can be listed (the table says no, the schema has a `floors` record); whether `dailyRollUp` accepts `daily-resting-heart-rate` and `daily-heart-rate-variability` (the table says no; the schema has a "personal range" value, which is the wearer's baseline band, not the day's reading); and whether reconcile records carry `name` and `dataSource` or `dataPointName` only.
- **Order of `reconcile` results** is undocumented. If the probe shows it is not newest first, `get_sleep` and `get_exercises` fetch the range in sub-ranges from the newest backwards, so that a cut still drops the oldest part.
- **Daily SpO2 dating.** `daily-oxygen-saturation` is dated by the UTC date of the sleep's end, while the other nightly metrics use the local wake-up date. East of UTC, a morning wake-up can therefore put SpO2 on the previous day's row, and a one-day query can miss it. It is also taken from the longest eligible sleep, while HRV and respiratory rate come from the main sleep. The tool description says so; re-key from the sleep session's end time if this matters.
- **Nightly metrics can be absent.** Sleeps under 3 hours produce no daily sleep metrics, so those columns are null for that day.
- **Rate limits.** 300 requests per minute per user is the standard figure; Google's table also shows 2.5 requests per second per user for unverified applications. A 90-day `get_daily_summary` is about 15 requests, far below the per-minute figure, but a burst can pass 2.5 per second. If Google enforces that figure the 429 retry absorbs it, and M2 shows whether pacing is needed; the probe spaces its own requests.
- **Time zone while travelling.** Intraday times use the machine's zone, so they are off by the difference when the wearer was elsewhere. Record tools are unaffected because each record carries its own offset.
- **DPAPI.** The token is encrypted for the Windows user who ran `auth`. Verification step 5 confirms that a server started by the MCP client can read it.
- **API drift.** Re-run the probe when Google's release notes show a change.
- **SDK drift.** `mcp` minor releases have changed behaviour (2.1 hid unexpected exception text; 2.4 switched to compact JSON and dropped Python 3.10). Read the release notes before updating `uv.lock`.
