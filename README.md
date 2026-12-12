<p align="center">
  <img src="assets/altdock-mark.svg" alt="altdock logo" width="96">
</p>

<h1 align="center">altdock</h1>

<p align="center">
  A local, security-first account manager for Roblox alt accounts on Windows.<br>
  Log in once, launch several accounts together, keep them online, and get a Discord ping when one drops.
</p>

<p align="center">
  <a href="https://github.com/Carl-Miralpis/altdock/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/Carl-Miralpis/altdock/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://github.com/Carl-Miralpis/altdock/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/Carl-Miralpis/altdock"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-blue"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-blue">
  <img alt="Windows" src="https://img.shields.io/badge/platform-Windows-lightgrey">
</p>

<p align="center">
  <a href="https://altdock-site.vercel.app">Website</a> ·
  <a href="https://github.com/Carl-Miralpis/altdock/releases/latest">Download</a> ·
  <a href="docs/TROUBLESHOOTING.md">Troubleshooting</a> ·
  <a href="CHANGELOG.md">Changelog</a>
</p>

<!-- Add a screenshot: save it as docs/images/accounts.png, then uncomment the next line.
![The altdock Accounts screen](docs/images/accounts.png)
-->

> Unofficial and unaffiliated with Roblox Corporation. Use it only with accounts you own, and
> prefer alt accounts. Automation can break the rules of individual experiences or Roblox's
> Terms of Use; you are responsible for how you use it.

## Download

Get the latest build from the [Releases page](https://github.com/Carl-Miralpis/altdock/releases/latest).
The app is not code-signed, so Windows SmartScreen may warn you. Only continue if you downloaded
it from this repository, and compare the file with its `.sha256` checksum if you want to be sure.

## Features

- **Safe logins.** Sign in through a throw-away Edge/Chrome profile. Session cookies and passwords are
  encrypted with Windows DPAPI before they touch the database, wrapped in a type that cannot be printed
  or pickled, and scrubbed from every log.
- **Several accounts at once.** Holds Roblox's singleton lock so each account gets its own client.
- **Updates first.** When Roblox has a new version, the first account installs it and the rest start only
  afterwards. Every account starts on Roblox's production channel, so a test-channel account doesn't make
  Roblox switch builds and close the others.
- **Stays up.** Relaunches a client that exits (backoff, restart limit), notices disconnect screens from
  Roblox's own logs, and sends each client a keep-alive key press so none is kicked for idling.
- **Discord alerts.** A message in your own Discord channel when a session expires, an account stops or
  gives up, or the internet was down for a few minutes. Free, no server needed.
- **Server choice.** Join any server, rejoin the *same* server after a drop, or join a *private* server
  from its link (the new roblox.com/share links work too).
- **Window actions and hotkeys.** Tile, cascade, gather, minimize, restore or cycle through your clients
  from buttons or global hotkeys.
- **Light on your PC.** An FPS cap and simpler graphics for background clients.
- **A desktop UI** with dark and light themes and a privacy mode, plus a full command line.
- **Zero runtime dependencies.** Python's standard library only.

## Quick start

Requires Windows, Python 3.12+, and Microsoft Edge or Google Chrome. (Or use the download above and skip to step 1 of the window.)

```bash
python -m venv .venv
.venv\Scripts\activate
python -m pip install -e ".[dev]"
python -m altdock doctor        # confirms DPAPI works on this machine
python -m altdock ui            # opens altdock in its own window
```

Or double-click `start-altdock.bat`. In the window:

1. **Add account...** and log in to a Roblox account in the window that opens (repeat per account).
2. Enter a **Place ID** (the number in `roblox.com/games/<PLACE_ID>/...`), tick your accounts and
   press **Start selected**.
3. **Keep altdock open.** Roblox only allows several clients while altdock holds its lock, and it
   closes the extras when altdock stops. **Stop all** and **Quit** (top right) close the clients altdock started.

Running `altdock ui` again while it is already open brings the existing window to the front.

### No console window, shortcuts and an .exe

- **Shortcut (no build needed):** double-click `create-shortcut.bat`. It puts an **altdock** shortcut
  (with the icon) on your Desktop and in the Start menu and starts altdock without a console window.
- **A single `altdock.exe`:** double-click `build-exe.bat`. It builds `dist\altdock.exe` (windowed, with
  the icon) plus a `.sha256` file, and points the shortcuts at it.
- **Stopping a silent altdock:** use **Quit** in the window, or `python -m altdock quit`. Closing only
  the window leaves altdock (and your clients) running.

## Staying online

Roblox kicks a client after 20 minutes without input. altdock tackles it in two layers:

1. **Prevent it:** every 8 minutes it focuses each client and taps **Space** (a tiny jump), then puts
   your window back. It waits while you are typing. In the UI you can pick 1-5, or type any single
   letter or digit as a custom key.
2. **Recover from it:** if a client is disconnected anyway, altdock reads Roblox's own log, closes
   the stuck window and rejoins (5 s, then 10, 20, 40...). Following the Astro Account Manager, it
   does *not* rejoin after being kicked by the game, signing in from another device, or a
   security/restricted-place disconnect, so it never fights you or the game.

Neither the Astro Account Manager nor the original Roblox Account Manager prevents idle kicks; both
rely on fast rejoining, and altdock does the same. Like the original, it also checks that the
internet is up before relaunching, so a Wi-Fi drop doesn't use up a client's restarts.

## Window actions and hotkeys

The **Windows** card (and `python -m altdock windows ...`) arranges the clients altdock started:
**Tile**, **Minimize all**, **Restore all** (also tiles) and **Next client**. The same actions
have global hotkeys that work from any program: Ctrl+Alt+T (tile), C (cascade), G (gather), M (minimize), R (restore) and N (next) by default. Change them
or switch them off in the UI. If another program already owns a combination, altdock tells you.


## Where things are stored

`%APPDATA%\altdock\` holds `altdock.db` (accounts; secrets encrypted), `logs\altdock.log`
(redacted, rotating 4 x 1 MB) and `ui.lock`. Override the folder with the `ALTDOCK_HOME`
environment variable.

## Command line

| Command | What it does |
| --- | --- |
| `ui` | Open the desktop UI (also the default with no arguments) |
| `quit` | Stop a running altdock; it closes the clients it started |
| `autostart on\|off\|status` | Start altdock when you sign in to Windows |
| `windows tile\|minimize\|restore\|next` | Arrange all running Roblox windows (the UI only touches its own) |
| `login` | Add or refresh an account through a temporary browser |
| `accounts` / `check ID` / `remove ID` | List accounts, test a session, delete an account |
| `run IDS --place P` | Launch accounts and keep them running (`--all`, `--no-relaunch`, `--keepalive-minutes N`, `--leave-running`, `--remove-old-versions`, `--channel`, `--no-direct`) |
| `launch IDS --place P` | Launch and hold until Ctrl+C (`--no-hold`, `--ticket-only`) |
| `running` | List running Roblox clients |
| `nudge` | Send one keep-alive input to every running client (to test it) |
| `lowres --fps N [--potato]` | Cap FPS / simplify graphics; `--restore` undoes it |
| `logs` | Show recent Roblox logs and any disconnects |
| `probe-ticket ID` | Explain what Roblox answers when launching (prints no secrets) |
| `doctor` / `diagnose` | Environment check / session timeline experiment |

## How it works

Launching exchanges the stored session for a single-use ticket and hands a validated
`roblox-player:` link to Windows. Multiple clients work because altdock owns Roblox's named
singleton mutex for as long as it runs. A supervisor loop then watches the clients. See
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Security

altdock handles session cookies, so it is conservative: encrypted storage, redacted logs, exactly
three allow-listed Roblox endpoints, redirects disabled, a locked-down loopback UI server, and tests that
enforce each rule. The details, and what it does *not* protect against, are in
[docs/THREAT_MODEL.md](docs/THREAT_MODEL.md).

## Troubleshooting

See [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

## Project layout

| Path | What is in it |
| --- | --- |
| `src/altdock/` | The application: launcher, supervisor, Roblox auth, storage, security, window manager |
| `src/altdock/web/` | The desktop UI (HTML, CSS and JavaScript served on loopback) |
| `tests/` | Unit and integration tests |
| `docs/` | Architecture, threat model and troubleshooting |
| `scripts/` | Build, icon and shortcut scripts |
| `packaging/` | Installer build: PyInstaller spec and Inno Setup scripts |
| `assets/` | Logo and icon |

## Development

Double-click `check.bat` to create the venv, install, format, lint, type-check and run the smoke
tests in one go, printing one short line per step (`check-full.bat` runs every test). Or by hand:

```bash
ruff format . && ruff check . && mypy && pytest
```

CI runs the same on Windows and Linux. Roblox changes its endpoints now and then; the code that talks
to Roblox is isolated in `src/altdock/auth/roblox_api.py` and `tickets.py`, with a `probe-ticket`
command to diagnose changes quickly. See [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull
request, and [SECURITY.md](SECURITY.md) to report a vulnerability.

## License

MIT. See [LICENSE](LICENSE).
