# google-health-mcp

Lets AI apps read your own Google Health data: what a Fitbit, a Pixel Watch or another app has recorded for you. It
is a small server that speaks [MCP](https://modelcontextprotocol.io), runs on a machine you control and only ever
reads. It is made for one person with one Google Account.

> **Status:** works with a real Google Account ([docs/RESULTS.md](docs/RESULTS.md)). Not yet set up on a real Linux
> machine, which is steps 4 and 5 below.

This project is not on PyPI. A package with this name there belongs to somebody else: do not install it.

## What an AI app can ask for

| Tool | What it returns |
|---|---|
| `get_daily_summary` | one row per day: steps, distance, energy, resting heart rate, heart rate variability, oxygen, breathing |
| `get_sleep` | nights and naps with their stages |
| `get_exercises` | workouts |
| `get_intraday` | values within a day, for example the heart rate every 5 minutes |
| `get_daily_rollup` | the daily total or average of any other measure |
| `get_data_points` | the single records of any kind of data |
| `get_record_details` | one record in full, for example an ECG with its waveform |
| `get_exercise_route` | the GPS track of a workout |
| `get_profile`, `list_devices` | your profile and settings; your trackers and scales |
| `list_data_types` | everything that can be read, and with which tool |
| `auth_status` | whether the server is signed in and working |

## Set up

Steps 1 to 3 give you a working server on your own Windows PC. Steps 4 and 5 move it to a Linux machine, which is
where it is meant to run.

### 1. Google, once

You need the Google Account that you use in the Google Health app (formerly the Fitbit app). A Google Workspace
account does not work, and neither does one with Advanced Protection.

1. With that account, open the [page for personal apps](https://console.cloud.google.com/auth/overview/personal) in
   the Google Cloud Console. Nobody else will be able to sign in to the app, and Google does not have to verify it.
2. Choose *Create a new project*, the application type *Desktop app* and the name `google-health-mcp`. Tick *Use
   this client for an AI-powered agent*, agree to the terms and press *Continue*.
3. Press *Download JSON* at once, because Google shows the secret only then. Keep a copy in a password manager.
4. Enable the [Google Health API](https://console.cloud.google.com/apis/library/health.googleapis.com) in the new
   project. It is called `personal-mode-app`; *IAM & Admin*, *Settings* gives it a better name.

### 2. Sign in on your PC

Use an ordinary terminal, not one inside the Claude desktop app: Windows gives that app a private copy of some
folders, and other programs would not find what is installed there.

```powershell
winget install astral-sh.uv
```

Open a new terminal in the folder of this project. Install the server and put Google's file where it belongs:

```powershell
uv sync
mkdir $HOME\.google-health-mcp
move $HOME\Downloads\client_secret*.json $HOME\.google-health-mcp\client_secret.json
```

Sign in. Your browser opens: choose the account from step 1 and tick every box.

```powershell
.venv\Scripts\google-health-mcp auth
```

Then check that every tool works. This prints sizes and never your data:

```powershell
uv run python scripts/smoke.py
```

### 3. Compare with your data, once

```powershell
uv run python scripts/probe.py
```

This asks Google for a little of every kind of data and reports where the server's tables are wrong. That can happen
with kinds of data that nobody has tried yet. It prints no measured values and no ids, so you can hand the output to
whoever maintains the code. What to do with it is in [docs/MAINTAINING.md](docs/MAINTAINING.md#after-a-probe).

### 4. The Linux machine

A virtual machine or a computer at home with Debian 13 or Ubuntu 26.04. Older versions cannot encrypt the sign-in
for a single account. Nothing but SSH has to be reachable, and for a machine at home nothing has to be opened to the
internet.

**Two keys, on your PC.** AI apps use the *app key*, which can start the server and do nothing else. You use the
*admin key*, which can do everything, so it never goes into the SSH agent. Give both a passphrase. In a terminal
that you opened as administrator:

```powershell
Set-Service ssh-agent -StartupType Automatic; Start-Service ssh-agent
```

In an ordinary terminal:

```powershell
C:\Windows\System32\OpenSSH\ssh-keygen.exe -t ed25519 -f $HOME\.ssh\health-app -C "AI apps on this computer"
C:\Windows\System32\OpenSSH\ssh-add.exe $HOME\.ssh\health-app
C:\Windows\System32\OpenSSH\ssh-keygen.exe -t ed25519 -f $HOME\.ssh\health-admin -C "health admin"
```

(The commands below say only `ssh` and `scp`. If Git's own versions of them come first on your PC, use the ones in
`C:\Windows\System32\OpenSSH`: only they know the SSH agent of Windows.)

Add this to the file `.ssh\config` in your user folder:

```
Host health-mcp
  HostName <address of the machine>
  User healthmcp
  IdentityFile ~/.ssh/health-app.pub
  IdentitiesOnly yes
  BatchMode yes
  RequestTTY no
  StrictHostKeyChecking yes
  ServerAliveInterval 15
  ServerAliveCountMax 3
  ConnectTimeout 10
  LogLevel ERROR

Host health-admin
  HostName <address of the machine>
  User healthmcp
  IdentityFile ~/.ssh/health-admin
  IdentitiesOnly yes
  IdentityAgent none
```

**The account, on the machine, as root.** Put the content of `health-admin.pub` into the last command:

```sh
apt-get update && apt-get install -y git curl procps
adduser --disabled-password --comment "" healthmcp
install -d -m 700 -o healthmcp -g healthmcp /home/healthmcp/.ssh
echo '<content of health-admin.pub>' |
  install -m 600 -o healthmcp -g healthmcp /dev/stdin /home/healthmcp/.ssh/authorized_keys
```

Allow logins with keys only. First make sure that you can log in with a key yourself:

```sh
cat >/etc/ssh/sshd_config.d/10-keys-only.conf <<'END'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
ClientAliveInterval 30
ClientAliveCountMax 3
END
sshd -t && systemctl reload ssh
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

Also turn on automatic security updates and, for a machine in the cloud, limit port 22 in the provider's firewall to
your own address.

**The server.** The machine installs what is on the main branch of the repository, so push first. Log in with `ssh
health-admin`. The first time, SSH shows a fingerprint: accept it only if it is the one that the last command above
printed. Then:

```sh
git clone <address of the repository> google-health-mcp
sh google-health-mcp/deploy/install.sh
exit
```

(A private repository needs a read-only deploy key: run `ssh-keygen` on the machine, without a passphrase because
updates run unattended, and add the public key in the settings of the repository.)

**The app key, Google's file and the sign-in, from your PC:**

```powershell
scp $HOME\.ssh\health-app.pub health-admin:
ssh health-admin sh google-health-mcp/deploy/add-app-key.sh health-app.pub
scp $HOME\.google-health-mcp\client_secret.json health-admin:.google-health-mcp/
```

```powershell
ssh -t -o ExitOnForwardFailure=yes -L 8765:127.0.0.1:8765 health-admin google-health-mcp/.venv/bin/google-health-mcp auth
```

Check it the way AI apps use it:

```powershell
uv run python scripts/smoke.py C:\Windows\System32\OpenSSH\ssh.exe -T health-mcp
```

When you no longer develop on the PC, delete `token.bin` in its `.google-health-mcp` folder. Every program that runs
under your Windows account can use it.

### 5. Connect AI apps

**Claude Desktop.** Settings, Developer, *Edit Config* opens a file. Add this entry under `mcpServers` and keep what
is there already. Then quit Claude from the icon next to the clock (closing the window is not enough) and start it
again.

```json
"google-health": {
  "command": "C:\\Windows\\System32\\OpenSSH\\ssh.exe",
  "args": ["-T", "health-mcp"]
}
```

**Claude Code:**

```powershell
claude mcp add --scope user google-health -- C:\Windows\System32\OpenSSH\ssh.exe -T health-mcp
```

Other apps that start local MCP servers use the same command. To use the server on the PC itself instead, the
command is the full path of `.venv\Scripts\google-health-mcp.exe`, without arguments.

Another computer needs an app key of its own, the `health-mcp` part of the SSH file, and one connection by hand to
accept the machine's fingerprint: `ssh -o BatchMode=no -o StrictHostKeyChecking=ask health-mcp`, then Ctrl+C.

## Everyday use

**After sleep, a network change or a restart of the machine** the connection is gone and does not come back by
itself. In Claude Code choose *Reconnect* under `/mcp`. Quit Claude Desktop from the icon next to the clock and
start it again.

**Update:** push the change, quit the AI apps, run this and start the apps again. A branch, tag or commit at the end
of the line installs that one, which is also the way back to an older version.

```powershell
ssh health-admin sh google-health-mcp/deploy/install.sh
```

**Settings** are optional. They go into `config.toml` in the folder `.google-health-mcp` and take effect at once:

| Key | Meaning | Default |
|---|---|---|
| `timezone` | your time zone, for example `"Europe/Berlin"` | the one in your Google Health settings |
| `max_rows` | the most rows in one result, 300 to 1000 | 300 |
| `max_chars` | the most characters in one result, 30000 to 100000 | 30000 |

## When something does not work

Ask the AI app to call `auth_status`: it says what is wrong and gives the line that fixes it. When the tools do not
even appear, the connection failed before the server started. Try it by hand:

```powershell
ssh -v -T health-mcp
```

| What you see | Reason |
|---|---|
| it waits, and Ctrl+C ends it | the connection works; look into the log of the app |
| a time-out after 10 seconds | the machine is off, or its address or firewall is wrong |
| *Permission denied* | the app key is not in the SSH agent (`ssh-add -l`) or was not added on the machine |
| *Host key verification failed* | the machine is new to this computer or was set up again; see step 5. If neither is true, do not connect |
| any other text first | a start-up file of the account prints something, which breaks the connection |

Claude Desktop writes what SSH says to `mcp-server-google-health.log`, in `Claude\logs` under `%APPDATA%` or
`%LOCALAPPDATA%`. Claude Code writes it to `~/.claude/debug` when started with `--debug=mcp`.

**Every tool asks for a new sign-in after a week:** the app at Google has the user type *External* and the status
*Testing*. Create a personal one as in step 1.

**`systemd-creds` does not work** when signing in on the machine: `auth` says why. With `--plaintext-token` the
sign-in is stored unencrypted, readable for that account only.

## If something is lost or exposed

- **An app key, or a computer that only has an app key:** delete the line of that key in `~/.ssh/authorized_keys` on
  the machine and restart the machine, because a connection that is already open would stay open. Then make a new
  key. As root, `journalctl -u ssh` shows when the old one was used.
- **The admin key, the machine, a backup of it, or the PC while it was signed in:** first [remove the access of the
  app](https://myaccount.google.com/connections) in your Google Account. That ends every sign-in everywhere at once,
  without access to the machine. Then replace the client secret in the Cloud Console and the SSH keys, set the
  machine up again and sign in again.
- **Shutting down for good:** remove the access of the app, then delete the machine with its backups, the project in
  the Cloud Console, the keys, and the `.google-health-mcp` folder on the PC.

## Privacy

- What the tools return goes to the company that runs the AI model you use, and into the history of that app. That
  includes GPS routes, which show where you live, as well as notes and names.
- The sign-in is a key to all of your health data until you remove it at Google. It is encrypted on disk, but
  whoever has the whole machine or a backup of it can use it. Take no backups of the machine that you do not need.
- The server stores no health data and writes none into logs.
- Notes and names can come from other apps that are allowed to write to Google Health. The server marks such text as
  data, but it cannot stop an AI app from following a sentence somebody planted there. Keep that in mind for AI apps
  that can also act, for example send mail.

## Working on the code

[docs/MAINTAINING.md](docs/MAINTAINING.md) explains the parts and the checks, [docs/PLAN.md](docs/PLAN.md) why it is
built this way and what comes next.
