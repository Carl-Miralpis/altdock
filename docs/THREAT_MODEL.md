# Threat model

altdock stores Roblox session cookies and, optionally, passwords. This document says what it
defends against and, just as importantly, what it does not.

## Assets

| Asset | Why it matters |
| --- | --- |
| `.ROBLOSECURITY` session cookie | Anyone holding it is logged in as the account, with no password or 2FA prompt. |
| Account passwords (optional) | Allow a fresh login and potentially reuse elsewhere. |
| Account list and notes | Lower sensitivity, but private. |

## What altdock protects against

| Threat | Mitigation |
| --- | --- |
| Someone copies the database file (backup leak, shared drive, repo commit) | Secrets are sealed with Windows DPAPI (current-user scope) with app-specific entropy. The file is undecryptable on another user account or machine. `*.db` is git-ignored. |
| Secrets leaking into logs, tracebacks or error dialogs | `Secret` hides itself in `repr`/`str`/f-strings; account models carry no secrets; the logging formatter redacts cookies and `password=`/`token=` patterns, including exception text. |
| Secrets pickled, serialized or dumped by accident | `Secret` refuses pickling and hashing. Plaintext is only reachable via an explicit `.reveal()` call, which is easy to audit with a grep. |
| Silent data exfiltration by the app itself | No runtime dependencies. The only outbound traffic is HTTPS to an allow-list of exact (method, host, path) Roblox endpoints (`auth/roblox_api.py`): currently "who am I", "launch ticket" and the "client assertion" Roblox's own site sends with it. Redirects are disabled so a cookie header can never be forwarded elsewhere, and tests prove that logout and every other endpoint is blocked. A test fails if any other module imports a networking library, and another if the source hard-codes a non-Roblox URL. |
| Reading your real browser profile or saved passwords | Login uses a brand-new temporary profile (`--user-data-dir`) that is deleted when the browser closes. altdock never opens the default profile. |
| Cookie ends up on disk | The cookie is read from the browser over DevTools into memory and sealed straight into the vault. The temporary profile holding the browser's own copy is deleted, with retries for Windows file locks and a forced process-tree kill if needed. |
| Supply-chain compromise via dependencies | The core uses only the standard library. Dev tools are pinned by version range and used only in CI. |

## Login capture: the DevTools window

During `login`, the browser exposes the Chrome DevTools endpoint so altdock can read the
session cookie. This is the same mechanism browser-automation tools use.

- The port is random, bound to `127.0.0.1` only (altdock never passes
  `--remote-debugging-address`), and open only until the cookie is captured, when the browser is
  closed. altdock also never passes `--remote-allow-origins`, so Chromium keeps rejecting
  cross-origin web pages that try to connect.
- **Residual risk:** another process running as your user could connect to that port during
  those seconds and read the cookies of the temporary profile. Malware with that level of access
  could also read your stored vault, so this does not widen the attack surface in practice.
- The cookie is checked against Roblox (`/v1/users/authenticated`) before it is stored, so a
  wrong or expired cookie is never saved, and the username comes from Roblox, not from typing.

## Launching Roblox

Launching exchanges the stored session cookie for a single-use, short-lived launch ticket
(`/v1/authentication-ticket`), then asks Windows to open a `roblox-player:` URI that contains
it. Roblox's own registered launcher does the rest.

- The ticket and the URI are wrapped in `Secret` and never printed or logged (the log
  redactor also scrubs `roblox-player:` URIs and `ticket=`/`gameinfo:` values).
- altdock never builds a shell command. The URI must match a strict pattern
  (`roblox-player:1+launchmode:play+...`, no whitespace or shell characters) or it is refused before
  anything is started.
- **One exception, on by default, switchable off** (*Start Roblox from its production folder
  directly*, or `run --no-direct`): altdock starts Roblox's own `RobloxPlayerLauncher.exe`, the
  program Windows' registered link runs, from the version folder of Roblox's *production* build
  instead of the folder Windows' link points at (which is often a test-channel build, so every
  client starts on the wrong build and Roblox's updater closes all the others). It is a plain
  process start with the validated URI as the only argument, no shell, and only when: Windows' link
  has exactly Roblox's own shape (same file name, same `Versions` folder, so Bloxstrap and other
  launchers are left alone); the target is a complete `version-<alphanumerics>` player folder in that
  same `Versions` folder; and none of the folder, the file or `Versions` is a link. The folder name
  comes from Roblox's own log. Anything else falls back to the normal Windows launch, and it turns
  itself off if clients started this way still run the wrong build. It adds no new trust: whatever
  can write into `%LOCALAPPDATA%\Roblox\Versions` can already change what Windows' own link runs.
- Roblox changed the ticket request in Sept 2026: the site now fetches a *client assertion* and
  posts it with the request. altdock does the same (a fresh one per attempt, passed through
  unchanged and never logged), and falls back to the old empty body if the endpoint is absent.
  Failure messages include only Roblox's status and error text, sanitised and credential-redacted.
- The CSRF handshake uses the ticket endpoint's own 403 response, so altdock never calls the
  logout endpoint (which could sign the account out).
- Residual risk: the URI is briefly visible to the Windows protocol handler and Roblox's
  launcher (and, when started directly, on the launcher's command line), as it is for any Roblox
  launch.

## Multi-instance

Roblox allows one client because every client checks a named Windows mutex. altdock lets
several run by creating and owning that mutex (`ROBLOX_singletonMutex`) on a dedicated thread
while it launches accounts, plus a short settle period afterwards.

- altdock only holds its own handle to a named kernel object. It never opens, inspects,
  injects into, or modifies any Roblox process or memory.
- To match each account to its client, it reads the list of running process names and PIDs
  (a process snapshot) before and after each launch. No process is opened.
- The holder thread sleeps in a blocking wait, so it uses no CPU while holding.
- If a normal Roblox client already owns the mutex, altdock stops and asks you to close Roblox
  once, rather than guessing or interfering with it.
- Roblox closes the extra clients when nothing holds the lock any more, so altdock must keep
  running while clients should stay open (`launch` and `run` hold it until Ctrl+C).
- When altdock stops, it closes the clients it started, while it still holds the lock, so the
  result is predictable rather than Roblox choosing which extras to close. It only ever closes
  PIDs that altdock itself launched *and* that are Roblox game clients at that moment (a reused
  PID is never touched), asks politely first (`taskkill /PID n`, like clicking the X), and
  force-closes (`/F`) only a client that ignores the request for four seconds. The command has a
  numeric PID and nothing else; there is no shell. `--leave-running` skips all of this.
- `run` relaunches a client that exits, with exponential backoff, at most five restarts per
  30 minutes, one launch at a time, and no retries when a session has expired.
- Limits: this relies on how Roblox's singleton check works today. Roblox can change it, in
  which case extra clients would simply fail to start (altdock reports this).

## The desktop UI server

`python -m altdock ui` starts a small web server that can launch and stop clients, so it is
locked down:

- It binds to `127.0.0.1` only (any other host is refused at construction), on a random port.
- The window is opened with a **one-time bootstrap code** (valid once, for five minutes). The
  server answers it with an **HttpOnly, SameSite=Strict session cookie**, so the real token is
  never in a URL or command line and page scripts can't read it.
- Every request needs the correct `Host` header (blocks DNS rebinding); every request except the
  bootstrap page needs the cookie; every POST must be `application/json` and under 64 KB.
- No CORS headers, a strict Content-Security-Policy (no inline scripts or styles), and the page
  is built with DOM calls only (a test fails if `innerHTML` appears), so an account name can't
  inject markup.
- No endpoint returns a cookie, password, ticket or launch URI; account data comes from a model
  that has no secret fields. Errors never include tracebacks.
- Residual risk: another program running as your user can still read your files or talk to the
  port while altdock runs, which is the same exposure as the vault itself.

## Discord alerts

- A webhook URL is a credential: anyone holding it can post to that channel. altdock stores it sealed
  (DPAPI, like logins), never returns it to the UI, and redacts any Discord webhook address from logs.
- The alert module is separate from the Roblox network code, so it can never receive a cookie. It only
  accepts `https://discord.com|discordapp.com|ptb.discord.com|canary.discord.com/api/webhooks/<id>/<token>`
  (no other host, port, query or credentials), follows no redirects, and sends fixed short sentences
  with `allowed_mentions` empty so an alert can never ping `@everyone`.
- Text from outside (Roblox error messages) is scrubbed (control characters, `@`, anything cookie-like)
  and truncated before it is sent.

## Private server links and Start with Windows

- Pasting a **share link** makes altdock send one request, `POST apis.roblox.com/sharelinks/v1/resolve-link`,
  with the share code and one of your accounts' session (the same call Roblox's site makes). It goes
  through the same exact-endpoint allow-list as everything else: no redirects, no query strings, no other
  path on that host. Nothing is sent unless you use a share link.

- A private server **link code** lets anyone who has it join that private server. It is stored in the
  local settings database (not in the vault, because it is not an account credential), is never shown
  in the activity log (launch URIs are redacted), and is not sent anywhere except inside the Roblox launch
  URI. Typing it into `--private-server` puts it in your shell history and the process list; prefer the UI.
- Start with Windows writes one value to your own `HKEY_CURRENT_USER\...\Run` key (no administrator
  rights, nothing else is changed) and removes it when switched off.

## Window actions and global hotkeys

- Window actions use ordinary Windows calls (`ShowWindowAsync`, `SetWindowPos`) on windows of
  processes altdock started *and* that are still Roblox game clients; nothing else is touched.
- Global hotkeys use `RegisterHotKey`: Windows delivers only the exact combinations altdock
  registered. This is not keyboard hooking and altdock never sees other keystrokes. A combination
  must include Ctrl, Alt, Shift or Win, so plain keys can never be hijacked.

## Keep-alive, logs and settings

- **Keep-alive** briefly focuses a client and taps one key (Space by default, or a letter/digit you
  choose) with the standard `SendInput` call, then puts your previous window back. altdock installs
  no keyboard or mouse hook anywhere. The `/quit`
  endpoint, like `/reopen`, needs the random secret in the per-user lock file. It waits while you are
  typing, sends at most one nudge at a time, and never reads or writes Roblox memory.
- **Disconnect detection** only *reads* Roblox's own log files (a bounded tail, every few
  seconds) for `Sending disconnect with reason: N`, then closes and relaunches that client.
- **`lowres`** edits Roblox's own settings files with a one-time backup, atomically, and leaves
  invalid or oversized files untouched; `lowres --restore` undoes it.
- Polite close requests are waited on for only four seconds (Roblox ignores them in practice).

## Cookie rotation and session binding

Roblox rotates `.ROBLOSECURITY` cookies: an API response may carry a `Set-Cookie` header with a
replacement value, and the old value eventually stops working (Roblox Developer Forum,
"Upcoming .ROBLOSECURITY Cookie Format Changes"). altdock honors this: every session check
returns the newest cookie and the new value is sealed into the vault, replacing the old one.

Roblox also offers *Account Session Protection*, which can bind a session to the browser that
created it (requests signed with a key kept in that browser). Enforcement for non-browser
clients has been reported as off, but it can change without notice. If it is enforced, a cookie
captured from a throw-away profile will not work outside that browser, and altdock will report
the session as expired rather than try to defeat the protection.

## Files altdock writes

| File | Contents | Protection |
| --- | --- | --- |
| `%APPDATA%\altdock\altdock.db` | accounts, preferences | secrets stored only as DPAPI-sealed blobs |
| `logs\altdock.log` | activity events | credential-redacted, 4 x 1 MB rotation |
| `ui.lock` | UI port and a random "reopen" secret | per-user folder; the secret only yields a one-time link |
| `ui-profile\` | the UI window's browser profile | holds no Roblox credentials |
| Roblox `*.altdock-backup.*` | your original Roblox settings | created once, removed by `lowres --restore` |

## What altdock does NOT protect against

- **Malware running as your Windows user.** DPAPI binds data to your user profile; any process
  running as you can ask Windows to decrypt it. If your machine is compromised, so are your
  stored sessions. (This is true of every DPAPI-based tool, including browsers.)
- **A stolen, unlocked, signed-in PC.**
- **Roblox-side account action.** Using automation can violate Roblox's or an individual
  experience's rules. That is a policy risk, not a technical one. Use alts.
- **Physical memory inspection** while a secret is in use. Secrets exist in memory as Python
  strings while being used; altdock minimizes the window but cannot guarantee zeroing.

## Design rules for future milestones

1. The cookie captured at login goes straight into the vault; it is never written to a file,
   a log, or the UI.
2. Outbound network access stays in `auth/roblox_api.py` with a fixed list of allowed hosts,
   covered by tests. New hosts are added to that list deliberately, one feature at a time.
3. No auto-updater and no telemetry.
4. Any local server (for example a script bridge) is disabled by default, binds to
   `127.0.0.1`, and requires a per-session token.
5. Exports and support bundles never include secrets.
