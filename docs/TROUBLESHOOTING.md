# Troubleshooting

**"Another Roblox client already owns Roblox's singleton lock"** — a normally started Roblox is
running. Close every Roblox window (check the system tray) once, then start altdock first.

**A launch fails with "HTTP 403" or "CSRF"** — Roblox changed how its launch ticket works. Run
`python -m altdock probe-ticket 1` and read the report (it prints no secrets); the failing step and
Roblox's own message are shown. The code that talks to Roblox is in `auth/roblox_api.py`.

**"Session expired"** — Roblox ended that login. Use **Add account…** (or `login`) again; it
refreshes the existing entry.

**Clients close when altdock stops** — expected: Roblox only keeps extra clients while altdock
holds its lock. altdock closes the clients it started when it stops (`--leave-running` skips that).

**Keep-alive: "could not bring the Roblox window to the front"** — the PC is locked or asleep, or
Roblox runs as administrator while altdock does not. Run `python -m altdock nudge` to test. Failed
nudges are retried every minute.

**How do I know the keep-alive key reaches Roblox?** Run a client, then `python -m altdock nudge`.
It focuses the window and taps Space: **your character should jump.** Try another key with
`nudge --key 3`; pick a key that does something harmless you can see in your game.

**Clients disconnect about 20 minutes after launching** — Roblox's idle timeout: the keep-alive key
did not reach that client. Keep the default **Space**, and make sure the PC is not locked or asleep
(nothing can send input then). A disconnect with a `doTeleport` line before it is the *game* moving
you to another server, not idling; altdock simply rejoins.

**Clients disconnect with "reason 285"** — in practice this is a **teleport**: the game moves the client
to another place, so the client disconnects from the old server and then joins the new one by itself.
altdock does not close the client at that moment any more; it waits (90 seconds after a teleport line in
the log, 45 for a bare 285) to see the client rejoin on its own. If it does, the log says "rejoined on its
own" and nothing happens. If it does not, the teleport failed: the log says "it did not rejoin, so the
teleport failed. Relaunching it." and the account is started again with a fresh login. altdock prints
Roblox's last relevant log lines after a disconnect (`log: …`). If something keeps happening at regular
intervals, send those lines.

**An account says "Teleport failed", and Reconnect only shows the Roblox sign-in screen** — Roblox's
**Reconnect** button reuses the login ticket altdock started the client with, which can only be used once,
so Roblox falls back to its own sign-in screen (it lists the accounts last used on this PC). Do not click
it: altdock relaunches the account itself with a fresh login (see above). If an account is stuck on that
screen and altdock did nothing, look in the activity log for "no Roblox log file found": it means altdock
could not find that client's log yet, so it cannot see the failure (it keeps looking and says "found late"
when it succeeds).

**A client sits on a "Disconnected" screen** — altdock reads Roblox's logs to catch this and
relaunches it. `python -m altdock logs` shows the logs it can see and any disconnect reasons.

**Low-resource settings did not apply** — they only affect clients started afterwards, and each
Roblox update creates a new version folder. Tick "Apply automatically on every start".

**"No internet connection. Not relaunching until it is back."** — altdock checked that it can reach
Roblox before relaunching and could not. It re-checks every 10 seconds, and the outage is not
counted against the client's restarts.

**Discord alerts do not arrive** — press **Send test** in the Discord alerts card; it says why. "Discord
refused the webhook (HTTP 404)" means the webhook was deleted: create a new one (Discord: channel
settings, Integrations, Webhooks, New Webhook, Copy Webhook URL). Also check that **Send alerts to
Discord** is ticked. Alerts are only sent while altdock is running, and an alert about the internet being
down is sent *after* it comes back (nothing can be sent while you are offline).

**My private server link is refused** — paste a private server link in any of these forms: the share
link (`roblox.com/share?code=...&type=Server`), the older link containing `privateServerLinkCode=...`,
or just the link code. A share link is resolved online with one of your accounts, so at least one of
them needs a working session; "Roblox reports this private server link as expired" means the link
itself is no longer valid, so create a new one. Anyone with the link can join that private server:
keep it private.

**It joined a different server instead of the same one** — that is expected when the old server shut
down, filled up, or dropped you over the network (altdock then takes a new server), or after two failed
tries to rejoin it. The activity log says "rejoining the same server (id)" or "joining a new one".

**Start with Windows did nothing visible** — by design: it starts `altdock ui --background`, with no
window. Open the window from the altdock shortcut. To have your accounts start too, tick *Resume this
selection when altdock starts*. You can also turn it off in Task Manager's Startup tab.

**A hotkey says "already used by another program"** — pick a different combination in the Windows
card (Ctrl, Alt, Shift or Win plus a letter, digit or F1-F12). Hotkeys only work while altdock
runs, and *Tile / Minimize / Restore / Next* only affect clients altdock started.

**"Cannot continue installation because another RobloxPlayerInstaller is running"** — two Roblox
installers ran at once (the "Roblox" window with a Cancel button, often with an error window on top).
altdock now avoids this by letting the *first* account install a Roblox update and starting the others
only when it has finished (the activity log says "Roblox is updating to the latest version"). It waits
for a slow download as long as it keeps progressing, and closes an installer only when it has changed
nothing for 4 minutes (or after 20 minutes in all). If you still see it, there is probably a leftover
installer from before: Task Manager (Ctrl+Shift+Esc), **Details** tab, end every
`RobloxPlayerInstaller.exe` and `RobloxPlayerLauncher.exe`, click **OK** on any error windows, then
start altdock again.

**Launching one account closes the others, and Roblox "updates" for a few seconds** — Roblox puts
some accounts in *test channels*, each with its own Roblox build. A client of such an account asks for
its channel's build, so Roblox switches to it and closes every other client. The activity log shows
this: a line *"this client runs Roblox X but its channel wants Y"*, then *"starting this account made
Roblox switch to a different version"* with lines copied from that client's Roblox log, such as
`RobloxChannel has been set to ...`. Keep *Start every account on Roblox's production channel* ticked
(the default): it makes all accounts use the normal build, and after at most one switch they run
together. Accounts of different builds also show as separate Roblox icons in the taskbar. If one
account still switches repeatedly, altdock keeps the client Roblox restarts for it (Roblox restarts
the account on the right build itself, so launching it again would put the same account in the server
twice and Roblox would kick one), relaunches the clients the installer closed one by one, and stops
launching altogether if Roblox switches 8 times in a row. Then look for another launcher fighting over
Roblox's install (Roblox Studio, Bloxstrap) and start the run again.

**A Roblox home screen where a game should be** — that client was kicked because the same account
joined twice, or its game ended. Close it; if it keeps happening, the activity log shows which account
started twice.

**Roblox keeps switching versions in a loop** — look at the "Windows starts Roblox from version-..."
lines and the builds in "this client runs Roblox ...". If Windows' link points at a build that is not
the production one, every launch starts the wrong build and Roblox's installer closes the others. Keep
*Start Roblox from its production folder directly* ticked (the default): altdock then starts the
production build's own launcher and ignores Windows' link. It needs *Start every account on Roblox's
production channel* too, and it will say "Starting clients from it directly" once it has learned the
folder. If the log says it gave up, send me that log.

**It works for a few accounts, then Roblox closes most of them** — the activity log shows *"Windows
starts Roblox from version-..."* changing to a different folder part-way through (a background Roblox
install re-pointed Windows' link at a test build). Read the line *"Not starting Roblox from its
production folder: ..."*: it says why altdock could not start Roblox from the production folder
itself, which is what makes Windows' link irrelevant. If it cannot, altdock keeps your running clients
and holds the remaining launches (*"remaining launches are on hold"*) instead of letting Roblox close
them; start the run again to retry. Send that line to get it fixed.

**A black Roblox window, or a window that is not tiled** — the activity log says *"N Roblox window(s)
are open that altdock is not tracking (pid ...)"*. Those are leftovers (often from a version switch)
or clients started by hand; close them by hand, altdock does not touch them.

**Why are there several `version-...` folders in `%LOCALAPPDATA%\Roblox\Versions`?** Roblox installs
every release, and every test channel's build, into its own folder and only deletes the old one when nothing runs from it. Clients that
stay open for days keep old folders alive, and Roblox Studio keeps its own folders there too (a folder
with `RobloxStudioBeta.exe` is Studio, one with `RobloxPlayerBeta.exe` is the player). Roblox always
runs the latest version and cannot be pinned to an older one; altdock makes sure every account starts
on the latest one, and can delete player folders that nothing is using if you tick *Remove old Roblox versions
before starting* (off by default: each channel's build has its own folder, and deleting one just
makes Roblox download it again). It never deletes Studio.

**Roblox shows an installer window ("Installer encountered a critical error") and my accounts keep
closing** — that is Roblox's own installer failing while it updates or switches versions, not altdock.
altdock now waits for the installer instead of launching on top of it, and treats "every client closed at
once" as an update (waits 30 s, not counted as a crash; after 3 times in 10 minutes it pauses 5 minutes
and sends a Discord alert). To repair Roblox itself:
1. Press **Stop** in altdock, close every Roblox window and click **OK** on any error.
2. Uninstall Roblox (Settings, Apps), then delete the folders `%LOCALAPPDATA%\Roblox` and
   `%TEMP%\Roblox`, and install the latest Roblox from roblox.com.
3. Use only **one** Roblox installer: Bloxstrap, Fishstrap or the Microsoft Store version fight the normal
   one over the version (a log that alternates between two version numbers, such as 0.747 and 0.748,
   is the sign).
4. Check your antivirus (and Windows "Controlled folder access") is not blocking the installer.
5. Start **one** account first; once it is in game, start the others.
6. If it still happens, untick **Apply automatically on every start** for a test (altdock edits a settings
   file inside Roblox's version folders), and tell me what changes.

**`build-exe.bat` fails with "Access is denied" on `dist\altdock.exe`** — the old exe is still running (often
started from the Desktop shortcut). Use **Quit** in the altdock window (or Task Manager > Details > end
`altdock.exe`), then run `build-exe.bat` again. The script now tries to quit it for you; if it cannot, it
says what to close. Antivirus scanning the exe can also hold it for a few seconds: it retries, and you can
add the altdock folder to your antivirus exclusions.

**How do I put every client on my second monitor?** Move the mouse pointer to that monitor and press the
**Gather** hotkey (Ctrl+Alt+G by default). Every client window, minimised ones too, moves there and is
arranged as you last did (Tile or Cascade). Later Tile or Cascade presses keep them on that monitor.
The **Gather on this screen** button does the same for the screen the altdock window is on.

**I want a different number of columns** — set **Tile columns** in the Windows card (0 = automatic). For
eight windows, automatic picks 4 columns x 2 rows because it covers each window least; enter 3 for 3 x 3.

**Tiled windows overlap** — Roblox will not shrink a window below its minimum size (about 800 x 630 px).
When your screen is too small for every client at that size, altdock spreads them evenly across the
screen (same spacing everywhere, fully on screen and above the taskbar) and lets neighbours overlap by
the same amount, with the bottom row in front. For
side-by-side windows, use a larger or second monitor, or fewer clients per screen.

**Tile does nothing or the layout looks off** — it arranges windows on the *main* monitor's work
area, and a fullscreen (F11) Roblox window ignores resizing. Use windowed mode.

**A client was not relaunched after a disconnect** — altdock deliberately does not rejoin after
"kicked by the game", "joined from another device", a security disconnect, or a restricted place
(the activity log says which). Start it again from the UI when you are ready.

**I closed the window and altdock is still running** — it runs silently by design so your clients
stay up. Use **Quit** in the window, or `python -m altdock quit`.

**Windows or antivirus warns about altdock.exe** — it is unsigned, which triggers SmartScreen for
any new PyInstaller program. Compare the file's SHA-256 with the published one, or run from source.

**"altdock is already running"** — only one copy may run (two would fight over Roblox's lock).
Running `altdock ui` again brings the open window to the front (or opens a new one if you closed
it). If you instead see a *second* "altdock UI is running on port…" line, two servers exist: close
both console windows and start once.

**Where is the log?** `%APPDATA%\altdock\logs\altdock.log` (also shown under Activity in the UI).
It is redacted, but look it over before attaching it to a public bug report.
