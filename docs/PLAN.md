# Plan: Google Health (Fitbit) MCP server in Python

## Context

Develop a maintainable MCP server that lets AI read our Google Health api data that is provided by a wearable. 

The legacy Fitbit Web API is gone: Google ended support on 2026-09-30 and switched the endpoints off on 2026-11-02.
Its replacement is the **Google Health API** (`https://health.googleapis.com/v4`, launched 2026-03-24, Google OAuth
2.0). This server uses that API directly and never `api.fitbit.com`.

This document says why the server is built the way it is, what is left to do, and what could go wrong. How to set it
up is in the [README](../README.md), how the code is organised in [MAINTAINING.md](MAINTAINING.md), what the real
API does differently from its documentation in [RESULTS.md](RESULTS.md), and what was assumed without asking in
[ASSUMPTIONS.md](ASSUMPTIONS.md).

## State on 2026-12-25

Written and tested: the server with its twelve tools, the `auth` command, encrypted storage of the sign-in on
Windows and Linux, the installer and the key script for the Linux machine, the smoke check and the probe.

The server is signed in on the development PC and reads the owner's real data; the tables were corrected to match,
and a night and a day agree with the Google Health app. Claude Code connects to it there. **It has not run on the
Linux machine, and no conversation has used it yet.** The tests use a stand-in for Google that follows its
documentation (API versions v4 and v4beta, both of revision 20261217, and the developer guides) and what the real
API showed, and stand-ins for systemd's encryption and for what the installer downloads. What remains is under [What
is left](#what-is-left).

## Decisions

Made by the owner:

- **Build, not adopt.** Community servers for this API exist, but the server holds a long-lived key to health data.
  For the same reason it uses few libraries: Google's own sign-in library and a dozen plain requests instead of a
  generated client.
- **One person, one Google Account.** More people would change how sign-ins are stored, every tool and the Google
  set-up.
- **All data, read-only.** Every kind of data the API can read, from every source and not only the wearable.
- **All or nothing at sign-in.** `auth` stores a sign-in only when Google granted every permission it asked for.
- **Google set-up with the least friction.** User type Personal: an app that only the account which created it can
  use. It needs no verification, and its sign-ins do not end after 7 days.
- **A Linux machine runs it.** A virtual machine or a home server. The Windows PC is for development only.
- **AI apps on the owner's computers only, for now.** Web, phone and ChatGPT come later, and the design must not
  stand in their way.
- **The name stays** `google-health-mcp`. A package of that name on PyPI belongs to somebody else, so this project
  is never installed by name. Rename it before publishing it there.

Made for the owner, by one rule: the least friction that is still correct and safe.

- **SSH carries the connection.** The AI app starts the server through SSH, so nothing listens for MCP and no web
  address, certificate or second login exists. The price: a connection that breaks does not come back by itself.
- **An account of its own and two kinds of keys.** An app key can start the server and nothing else. The admin key
  can do everything, so it never goes into the SSH agent: an AI app with a shell on the PC could use it there.
- **One Google Cloud project and one client for both machines.** Each machine signs in by itself and sign-ins are
  never copied. Removing the app's access in the Google Account ends all of them at once.
- **The PC's sign-in is temporary.** Every program of the Windows account can use it, so it is deleted when
  development pauses.
- **Beta data types are on**, always marked as beta. Google can change or remove them without notice.
- **Two read permissions are not requested**, `pregnancy` and `sexual_health`: no field of the API carries their
  data yet. The check for API changes reports when that is different.

## Where things run

| | Development PC (Windows) | Linux machine |
|---|---|---|
| Runs | the tests, the probe, a local server for debugging, and the SSH client that AI apps start | one server process per SSH connection; `auth` and the installer, through the admin key |
| Holds | the app key, in the SSH agent; the admin key; while developing also the OAuth client file and a sign-in | the OAuth client file, the sign-in and the list of allowed keys |

| Who has this | Can do this |
|---|---|
| an app key | call the read-only tools: all the data, nothing else |
| the admin key | read the sign-in and change the code of the server |
| the key of root or of the machine's first user | everything the admin key can, read the key that encrypts the sign-in, and change SSH |
| the decrypted sign-in | read all the data from anywhere, until access is removed in the Google Account |
| a full copy of the machine | the same, unless the sign-in is bound to a hardware TPM |

Whoever has an app key can also ask SSH for another command, a terminal or a port forward. SSH ignores the first and
refuses the others, because the key is entered with `restrict` and a fixed command.

## Design rules and their reasons

**Times.** What a caller passes and gets is the owner's local time. The machine's own zone is never used, because
the machine is somewhere else. Google can filter most records by the wearer's local time, so those need no zone at
all; only values within a day and ECG readings are converted. The zone comes from the tool's argument, `config.toml`
or the Google Health settings, in this order. A night belongs to the day the wearer woke up, because Google can
filter sleep only by its end.

**Results.** One JSON text per result, `{"data": [...], "meta": {...}}`. A second, structured copy would double its
size for the model. Clients cut or move aside long results, so one result holds at most 300 rows and 30,000
characters. What does not fit is left out from the old end, never in the middle of a day, and `meta` says what is
complete. The tool for single records has pages of its own: Google leaves records out when it is asked for small
pages, so the server always reads the largest one and hands it on in parts. Its page token names Google's page and
the last record that was returned, so newer records that arrive in between change nothing. No data is `null` and
never 0. Each key carries its unit.

**Every field is accounted for.** A field of Google's is either in a result or in a list of dropped fields with the
reason. A test compares both with a stored copy of Google's API description, so a new field fails a test instead of
going missing in silence.

**Errors.** Every failure the owner can act on reaches the model as an error that names the next step. Three tools
report part of a failure as data instead: `auth_status`, `get_daily_summary` for a single column and `get_profile`
for a single part. One tool call has 45 seconds for all its requests, which is inside the limits of the known
clients.

**Sign-in.** Only `auth` writes the sign-in, and it writes nothing unless the account can really be read and is the
same one as before. The server only reads it, at the time of a call, so a new sign-in works without a restart. On
Windows it is encrypted for the Windows account, on Linux by systemd for the server's account. That protects it from
other accounts and from a copy of the folder, not from root or from a copy of the whole machine. Google's policy
asks for encrypted storage, so an unencrypted file is written only on the explicit flag `--plaintext-token`.

**Private data.** The server writes no health data to disk and none into logs. Text that a person or another app
wrote is cleaned of invisible characters and marked as data in the descriptions of the tools and in `meta`.

**Requests.** Records come without the duplicates of overlapping devices (`reconcile`). The raw ones are available
on request, for kinds without ids one day at a time, because Google leaves some out of longer ranges. There are no
writes, no webhooks and no background work.

## What is left

Write what each step shows into `docs/RESULTS.md`, without user ids, host names or measured values.

1. **Sign in on the PC** (README, steps 1 and 2). *Done on 2026-12-25.*
2. **Probe** (README, step 3), correct the tables, and compare a night and a day with the Google Health app. *Done
   on 2026-12-25.*
3. **The Linux machine** (README, step 4). *Done when* the smoke check passes over SSH and
   - `auth_status` says that the sign-in is stored by systemd;
   - with the app key, `ssh health-mcp id` only starts the server, `ssh -tt health-mcp` gives no terminal, and `scp`
     and a port forward are refused;
   - `ssh -o BatchMode=yes health-admin true` fails, which shows that the admin key is not in the agent;
   - no server process is left on the machine after the client has ended;
   - the sign-in of the PC still works after the one on the machine (a probe on the PC shows whether it lost a
     permission; if it did, the PC gets a Google Cloud project of its own).
4. **AI apps** (README, step 5). *Done when* Claude Desktop itself can start SSH and use the key in the agent, the
   tools appear within 10 seconds, "How did I sleep last night?" gives the right night, and the steps in the README
   bring the tools back after the PC slept and after the machine restarted. If Claude Desktop cannot reach the
   agent, the app key needs a file without a passphrase, which is weaker.
5. **What the app calls things.** A table that puts the names and figures of the Google Health app next to the
   fields of this server. [RESULTS.md](RESULTS.md#compared-with-the-app) has the beginning. Google's [feature
   map](https://support.google.com/product-documentation/answer/17081467) lists what the app shows, and its help
   pages define some of the terms. Every row says when it was checked and with which version of the app, because the
   app can change at any time and nothing reports that. *Done when* each figure in the feature map has its field, or
   a note that the API does not have it.

## What is still open

The probe settled most of what Google's documents leave open; the answers are in [RESULTS.md](RESULTS.md). These
remain:

- **Kinds of data without a record so far.** Their fields and units come from Google's description alone. When such
  data appears, `probe.py --type TYPE` checks it.
- **Can `basal-energy-burned` be read?** Google accepts the request and returned nothing. The server says so.
- **Does the time zone in the settings follow the wearer on a journey?** Unknown. `get_intraday` takes a zone, and
  `config.toml` can fix one.

## Later: web access

Not designed yet. What is known:

- Claude's web and phone apps call from Anthropic's servers and need a public address on port 443. ChatGPT on the
  web needs a public address too, or OpenAI's tunnel, and OpenAI documents own MCP servers only for its Business,
  Enterprise and Edu plans.
- Claude accepts a fixed key or OAuth. ChatGPT accepts OAuth, but no fixed key.
- The SDK serves HTTP from the same server object. `build_server` already takes the SDK's arguments for checking
  callers, no tool depends on running on the caller's machine, and nothing is remembered about a caller.

What that step must add: an HTTP start that refuses to run without a check of the caller and a list of allowed host
names, and that listens on the machine itself only; a check that the caller is the owner; TLS, a rate limit and an
access log in a proxy in front of it; a common limit for requests to Google; tests over real HTTP; and decisions
whether GPS routes and free text may leave through a public address, and whether Google's Limited Use rules allow
it.

## Risks

- **Google leaves records out without saying so.** The server asks only in ways that were found to be complete, but
  Google does not promise that they stay so. The probe compares single records with daily totals and reports a
  difference, so run it when the API changes.
- **The user type Personal cannot be changed.** Only the creator can use the app. If Google ends that kind of app,
  the next to try is a new project with the user type External, published "In production" without verification.
- **Google ends unused access.** A sign-in that goes unused for six months ends, and Google deletes an OAuth client
  that goes unused for six months after a warning by mail. Every tool call counts as use.
- **Daily oxygen can be on the wrong day.** Google dates it by the UTC date the sleep ended, the other nightly
  values by the local one. East of UTC a morning can land on the day before.
- **Short nights have no nightly values.** Google computes none for sleep under three hours.
- **Rate limits.** Google allows 300 requests per minute and user. A 90-day summary takes about 15. A refused
  request is repeated after a pause.
- **systemd's encryption for a single account has not been tried.** It needs systemd 256 or later and may not work
  in a container. Without it, only the unencrypted file is left.
- **The repository is part of the protection.** Whoever can write to its main branch can run code next to the
  sign-in at the next update. The installer of uv is taken from its maker by version, without a checksum.
- **Only the operating system updates itself.** Python, uv and the libraries get security fixes when `uv.lock` and
  `deploy/uv-version` are updated and the installer runs. Look at them every few months.
- **The API changes about monthly.** `auth_status` compares it with the version this server was checked against.
- **The MCP SDK changes in minor versions.** Read its release notes before updating `uv.lock`.
