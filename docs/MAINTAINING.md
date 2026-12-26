# Working on the code

The server is a chain with one direction: an MCP client calls a tool, the tool asks Google through one client, and
shaping turns Google's records into short rows. Each fact has one home, so most changes touch one file.

## The parts

| Part of `src/google_health_mcp/` | Its job |
|---|---|
| `catalog.py` | every data type: which operations it has, its permission, its time filter, its limits |
| `shapes.py` | every field of every data type: its name in our rows, its unit, and what is left out on purpose |
| `scopes.py` | the Google permissions, in the words of Google's consent page |
| `config.py` | the limits of a call, the state folder, `config.toml` |
| `client.py`, `google_errors.py` | the only place that sends requests; turns Google's errors into messages that say what to do |
| `filters.py`, `times.py`, `zone.py` | Google's filter syntax; dates and times; the owner's time zone |
| `shaping.py` | the building blocks that `shapes.py` is written with |
| `results.py`, `runtime.py` | the size limit and the form of a result; what one tool call works with |
| `tools/` | what each tool does, without anything that belongs to MCP |
| `server.py` | the MCP side: names, descriptions and arguments of the tools |
| `auth.py`, `store.py` | reading the stored sign-in; storing secrets on Windows and Linux |
| `signin.py`, `loopback.py`, `__main__.py` | the `auth` command; its wait for the browser; the command line |
| `drift.py`, `schema_snapshot.json` | notices when Google changes its API |

`scripts/` has two programs for the real thing: `smoke.py` calls every tool of a running server, `probe.py` compares
the tables with the real API. `deploy/` has what runs on the Linux machine.

## Rules that hold everywhere

- **It only reads.** `client.py` fixes the host, the user and the methods. No permission to write is ever asked for.
- **Say it when something is missing.** A result that was cut, a column that failed, a permission that was left out:
  all of it is written into `meta`. An empty result must mean that there is no data.
- **Errors say what to do.** Code below `server.py` raises a `HealthError` from `errors.py`. Its text is shown to
  the AI model, so it names the next step and never quotes a value, a token or a whole answer.
- **Nothing private in logs.** An unexpected exception is logged with its type and place only, because its message
  can quote health data. Standard output belongs to the protocol.
- **The machine's time zone is never used.** Dates and times are those of the owner; `zone.py` finds the zone.
- **Text from outside is marked.** A field that a person or another app can fill is a `Text` or `Notes` in
  `shapes.py`.
- **`server.py` is the only file that knows MCP.** A web version can use everything else as it is.
- **No real data in the repository.** Test data is made up.

## Checks

```powershell
uv sync
uv run ruff format .
uv run ruff check .
uv run mypy
uv run pytest
```

The tests need no network and no Google Account. `tests/fake_google.py` stands in for Google. It is written from
Google's documentation and from [what the real API showed](RESULTS.md), not from our tables, so it refuses what
Google refuses and leaves out what Google leaves out. When the real API turns out to behave differently, change the
fake first and watch the tests fail.

Windows skips the tests that need Linux accounts and file permissions. GitHub runs all checks on both systems
(`.github/workflows/checks.yml`). To run the Linux part on a Windows PC, use WSL with uv installed, from this same
folder, with an environment of its own:

```sh
UV_PROJECT_ENVIRONMENT=~/.cache/google-health-mcp uv run pytest
```

## After a probe

`uv run python scripts/probe.py` ends with a list of differences. For each kind of line:

| Line | What to change |
|---|---|
| `... unsupported, but it should work` | take the operation out of the row in `catalog.py` |
| `... but it is not in the table` | add the operation to the row, and its rollup fields to `shapes.py` if it is a rollup |
| `... rejected, but it should work` | the time filter or a limit of the row is wrong; Google's message says which |
| `... denied, but it should work` | Google does not let anyone read it: take out all operations and set `unavailable` to the reason |
| `Google sent the unknown field ...` | add the field to `shapes.py`, or to a `Dropped` part with the reason |
| `... cannot be shaped`, `a record has no ...` | compare the output of `probe.py --outline TYPE` with the type in `shapes.py` |
| `the records of a week do not add up ...` | Google leaves records out: find out when, and change how `client.py` asks; [RESULTS.md](RESULTS.md#how-google-hands-out-records) has what is known |
| `get does not accept the id of a reconcile record` | read the types with details through `list_records` in `tools/records.py`, whose ids work |
| `get answers an unknown id with ...` | let `google_errors.py` turn that answer into "Record not found" |
| `Settings cannot be read` and the like | a permission is missing, or Google changed the method; the line has Google's message |
| `API description: ...` | see the next section |

The probe also lists the types that it saw with real data. Set `verified=True` in their rows, and remove notes about
doubts that are settled. Then change `tests/fake_google.py` to match, so that the tests know the real behaviour, and
write what Google's documents do not say into [RESULTS.md](RESULTS.md).

## When Google changes its API

`auth_status` lists it under `google_api`, and the probe among its differences. A new kind of data or a new field
does no harm: the server ignores it until somebody adds it. To accept a change:

1. Read what changed in Google's [release notes](https://developers.google.com/health/release-notes).
2. Add or remove the rows in `catalog.py` and the fields in `shapes.py`.
3. Run `uv run python scripts/probe.py --write-snapshot` and set `CHECKED_REVISION` in `catalog.py` to the revision
   that it prints.
4. Run the tests. They name every field that `shapes.py` does not mention.
5. Probe the types that changed: `uv run python scripts/probe.py --type TYPE`.

## When Google changes the app

Nothing reports that. The descriptions of `get_sleep` and `get_daily_rollup` and
[RESULTS.md](RESULTS.md#compared-with-the-app) say what the Google Health app shows, with the month in which it was
seen. When the app and this server show different figures, compare them again and correct these places; `git grep
"Google Health app"` finds them.

## Adding a tool

Prefer a data type or a column in an existing tool: AI models choose better among few tools. For a new one, write
what it does in `tools/` as a function that takes a `Call` and returns `call.finish(rows)`, and add a method to
`HealthTools` in `server.py` with its description and arguments. Tests call it through a real MCP client with
`ask("tool_name", ...)`; then add it to `scripts/smoke.py` and to the table in the README.

## Dependencies

`uv lock --upgrade`, then all checks, then commit `uv.lock`. The Linux machine installs exactly what is in that
file. Its version of uv is in `deploy/uv-version`; the installer changes uv there when that file changes. That
version must be in the range of `uv_build` in `pyproject.toml`, which a test checks: then uv builds the package
itself. Otherwise it would download a build tool, and `uv.lock` does not say which.

A new major version of `mcp` affects `server.py` alone. The check for unknown arguments in it uses a part of the SDK
that its authors call provisional, so look there first.
