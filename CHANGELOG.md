# Changelog

## Unreleased

- **New look: graphite and teal.** Neutral graphite surfaces, warm ivory text and one muted teal accent
  replace the navy and cyan palette. Status colors are softer: sage for running, amber for in progress,
  coral for stop and errors. Privacy mode is now a neutral button.
- **Light and dark mode.** A button in the top bar switches themes; the choice is saved as the `theme` setting.
- **Logo colors.** The mark uses a mid-tone teal and graphite that stay visible on dark and light backgrounds.
  The window and shortcut icons are regenerated to match.
- `make_shortcut.ps1` asks Explorer to refresh its icon cache so the new icon shows up.
- Repository: added issue and pull request templates, a security policy,
  contributing guide, Dependabot and editor settings.

## 1.10.1

- **Teleports are no longer treated as crashes, and failed ones are recovered automatically.** Roblox logs
  a teleport as `doTeleport`, then a disconnect (reason 285), then the client joins the new place by
  itself. altdock used to close the client at the disconnect, which could kill a healthy teleport; and when
  a teleport genuinely failed, the "Teleport failed" window's **Reconnect** button reuses a spent login
  ticket, so Roblox dropped to its sign-in screen. Now altdock waits (90 s after a teleport line, 45 s for a
  bare 285) to see the client rejoin on its own; if it does not, it relaunches the account with a fresh
  login. Other disconnects are handled at once, as before.
- **A client whose log file is not found yet is no longer ignored forever.** altdock used to say "no Roblox
  log file found; disconnects won't be detected" and never look again, so that account could fail without
  anyone noticing. It keeps looking (every few seconds) and says "(found late)" when it succeeds.
- The login ticket that Roblox writes into its teleport log line is scrubbed from the log lines altdock
  quotes in the activity log.

## 1.10.0

A new look for the window, plus avatars and a privacy mode.

- **New UI.** Navy and cyan, matching the brand board: a left rail with the sections (Accounts, Windows,
  Performance, Discord alerts and Activity), with the content next to it.
  Settings are toggle switches with their explanations underneath. Keyboard, screen reader,
  contrast and narrow-window (reflow) support were checked.
- **Wide screens are used.** Every tab fills the window: Windows, Performance and Discord alerts show
  their panels side by side, and Accounts puts the launch settings in a panel on the right so they stay
  in view next to the list. The always-visible scrollbar is gone.
- **List or Cards.** A toggle on Accounts switches between the table and a grid of cards with larger
  avatars, status, pid and restart count. The choice is saved. Both support drag-to-reorder.
- **Windows tab:** a small preview shows how Tile will lay out your clients for the chosen column count
  (approximate). **Discord alerts:** the alert triggers are now a short list.
- **Activity tab:** a filter box (works with privacy mode), **Follow newest** (it pauses when you scroll
  up) and **Copy log** (copies the lines shown, with names hidden when privacy mode is on).
- **Arrange your accounts.** Drag the handle at the start of a row (or focus it and press the up/down
  arrow key) to reorder the list. The order is saved, and accounts start and tile in that order, top to
  bottom. In privacy mode the names follow the position, so "Account 01" is always the top row.
- **Select all** next to Add account selects every account that has a stored session, top to bottom
  (it becomes "Clear selection" once they are all selected).
- **Activity is a tab** in the left rail, with the full-height log.
- **No more "Quit altdock" shortcut.** `create-shortcut.bat` makes only the **altdock** shortcut and deletes
  an old **Quit altdock** one. Use **Quit** in the window (closing the window alone leaves altdock running).
- **New logo.** The mark (a cyan A, a slate D and two stacked windows) now matches the brand board in
  the page, the window icon and `assets/altdock.ico`. `python scripts/make_icon.py` regenerates all three,
  and also writes `assets/altdock-mark.svg`.
- **Roblox avatars** next to each account and running client. altdock fetches the public headshot
  (no cookie, no account data, only the public user id) and shows it through its own local page. A
  picture is cached in memory for 6 hours; when Roblox has none, a placeholder is shown.
- **Privacy mode** (button in the top bar, remembered between runs). It shows "Account 01", "Account 02"
  in place of user names and display names, in the table, the client list, the activity log and the
  messages; it stops loading avatars; it masks the private server link; and it hides the log file path
  (which contains your Windows user name). It only changes what is on screen: the log file on disk and
  Discord alerts still use real names.

## 1.9.7

A 12-account log showed it working for a while and then not: about six launches into every cycle a
Roblox installer ran for ~35 seconds (closing nothing) and Windows' Roblox link was left pointing at a
*test-channel* build (`729305...`, later `772d7...`). The next launch started that wrong build, Roblox
switched versions and closed 7 or 8 clients, altdock relaunched everything, and it happened again.
Starting clients from the production folder directly (1.9.6) is what makes the link irrelevant, but
that never switched on in these logs and said nothing about why.

- **altdock now says why it is not starting Roblox from the production folder** ("Not starting Roblox
  from its production folder: ..."), once per reason, at the start of a run and after the folder is
  learned. The Windows link is shown without your user name or the version ids.
- **The link may name Roblox's game client instead of its launcher** (`RobloxPlayerBeta.exe` as well
  as `RobloxPlayerLauncher.exe`); both are mirrored now. This is the most likely reason direct
  starting stayed off.
- **If it still cannot start directly, altdock holds launches instead of destroying running
  clients.** When Windows' link points at a build other than production and other clients are
  running, the remaining accounts wait (with one alert) instead of starting a wrong-build client that
  makes Roblox close all the others. Launching resumes by itself if the link goes back, and an idle
  machine always launches, since a switch then only affects that one account.
- **Fixed again: "no Roblox log file found" for some accounts** on a busy machine. A client's log can
  take a minute to appear when a dozen are open; altdock now looks for 120 seconds, not 30.

## 1.9.6

The log from 1.9.5 showed the loop's engine. Roblox keeps one build per channel on disk, and the
"Windows starts Roblox from ..." lines showed Windows' Roblox link pointing at `6e76...` or `c4470...`
(test-channel builds) and never at production (`2c6fd...`). So every launch started a non-production
client; with the production channel pinned that is a mismatch, so Roblox switched builds, restarted
that one account on production, and its installer closed every other client. The installer then moved
the link to the *other* test build, and the next launch did it again, forever.

- **altdock now starts the production build's own Roblox launcher directly**, instead of leaving it to
  Windows' link (on by default; *Start Roblox from its production folder directly*, or `run
  --no-direct`). The folder's name is read from Roblox's own log (the updater's "version response"
  line; earlier runs' logs already hold it, and otherwise it is learned from the first client). It runs
  the same `RobloxPlayerLauncher.exe` Windows would, with the validated launch link as its only
  argument, no shell, only from a complete `version-...` player folder in the same `Versions` folder
  and only when Windows' link has Roblox's own shape. If two clients started this way still run the
  wrong build, altdock turns it off and goes back to Windows' link. **This changes a documented
  property ("never runs an executable path"); `docs/THREAT_MODEL.md` now says exactly what and why.**
- With it, a client starts on the build its channel wants, so Roblox has no reason to switch and nothing
  is closed.

## 1.9.5

- **Fixed: the "is Roblox's installer making progress?" check was unreliable on Windows.** It read each
  entry's size and time from the directory listing, whose copy NTFS refreshes lazily, so two looks at
  an idle folder could differ (found by the project's own test on Windows), and a file still being
  downloaded could look unchanged. Files are now measured with `os.stat`, and a folder's own timestamp
  is left out of the fingerprint.

## 1.9.4

From a real log: Roblox does not just close a client that starts on the wrong build. Its updater
**restarts that account on the right build by itself**, with the original launch link. altdock did not
know and launched the account a second time, so the same account was in the server twice and Roblox
kicked one of them (the kicked client shows the Roblox home screen, and was the "untracked window" in
the log).

- **The client Roblox restarts after an update is kept, not launched again.** After a switch altdock
  waits up to 20 seconds for that restarted client, adopts it and checks its own log like any other
  client. Only the *other* clients the installer closed are relaunched, one at a time, and they come
  back before any new account starts.
- **Accounts are no longer stopped for causing a switch** (1.9.1 to 1.9.3 stopped an account after two).
  The wrong build is not a property of the account: in the log Roblox started three different accounts
  on different stale builds, five switches in total, before it settled. Instead altdock stops
  *launching* if Roblox switches versions 8 times in a row without one client starting on a current
  build, with an alert, so it cannot close your clients forever. Accounts not yet started are left
  stopped; start the run again after closing whatever is fighting over the install.
- **The activity log says which folder Windows starts Roblox from** ("Windows starts Roblox from
  version-..."), whenever it changes. Compare it with the build in "this client runs Roblox ..." to see
  whether Windows' Roblox link is what keeps picking the wrong build.

## 1.9.3

A log from a real run showed the actual cause. Roblox puts some accounts in **test channels**
(for example `ztest-clone-elision-control` and `zprecisescreenshotlaunchdesktoptestbinary`), each with
its own Roblox build, next to the normal `production` build. A client of such an account asks the
updater for its channel's build, and the installer switches to it and closes every other client.
That is why three `version-...` folders existed and why launching one account closed the others.

- **Every account starts on the production channel again (on by default).** With it, the same log
  shows every account ending on one build and no further switches. The 1.9.2 default was wrong.
- **Removing old Roblox versions is now a separate, off-by-default option** (`remove_old_versions`; the
  old setting is ignored, so an earlier "on" no longer carries over). Each channel's build lives in its
  own folder, so a folder that looks unused is often one Roblox needs next.
- **A client's own log now tells altdock whether a switch is coming.** Roblox logs, a moment after a
  client starts, which build its channel wants. If it matches the client's build, altdock moves on
  immediately (no more 20 second wait per account); if not, it says so before the installer even
  starts, and handles the switch.
- **Closed clients come back first.** After a switch, the clients it closed are relaunched straight
  away (the account that caused it last), before any new account is started, instead of minutes later.
- **Fixed: no disconnect detection for accounts launched late in a long run.** A client's log is now
  found when it launches. Before, only the 30 seconds after launch counted, and starting ten accounts
  takes longer than that, so the later ones showed "no Roblox log file found".
- **Untracked Roblox windows are reported** (pid listed): a black or unresponsive window left over from
  a switch, or one started by hand. altdock does not tile, keep alive or close those.

## 1.9.2

A real log from 1.9.1 showed two of my own changes making things worse, so both are now **off by
default** (each can still be turned on):

- **Starting every account on the production channel** (1.9.1) made *every* launch switch Roblox's
  version, including the very first one, where before only some did. Now opt-in (*Settings >
  Performance*, or `--channel production`).
- **Removing old Roblox versions** (1.9.0) deleted a folder just before a launch, and Roblox then spent
  about 40 seconds downloading it again. Roblox switches between two builds here, so an "old" folder is
  not safely unused. Now opt-in (`--remove-old-versions` on the command line).

What stays: updating first, waiting for a slow installer while it makes progress, and the handling of
a launch that makes Roblox switch builds (the closed clients are relaunched one at a time without being
counted as crashes, and an account that does it twice is stopped).

- **The log now says why.** When a launch makes Roblox switch versions, altdock reads the Roblox build
  and the lines about versions and channels from that client's own Roblox log (lines that could hold a
  credential are skipped) and writes them to the activity log. That shows what the client wanted, for
  example that the game server runs a different Roblox version.
- The watch for a switch after each launch is now 20 seconds, since a private server can take a while
  to answer.

## 1.9.1

Found from a real activity log: the installer was not a slow update. It started 5 to 6 seconds
*after* a particular account's client had started, ran for only a few seconds (far too short to
download Roblox, so it was switching between two builds already on disk, `0.748.0...` and
`0.748.685...`), and closed every client. 1.9.0 held later launches back but could not stop that.

- **Every account now starts on Roblox's production channel** (on by default; untick *Start every
  account on Roblox's normal (production) version*, or use `--channel none` on `launch` / `run`).
  altdock's launch link used to leave the channel out, which roblox.com's own Play button never
  does, so Roblox's launcher chose the build itself and could choose a different one per account.
  This is the most likely cause, but it is a fix by reasoning, not something that could be tested
  without Roblox: if it still happens, the log lines below say which account does it.
- **A launch that makes Roblox switch versions is now recognised and named.** If Roblox's installer
  appears right after an account started and closes clients, altdock waits for it, says which
  account caused it and how many clients were closed, and relaunches the closed clients one at a
  time (the account that caused it last) without counting them as crashes.
- **An account that does this twice in one run is stopped** (with an alert) instead of looping
  forever and closing everyone else each time. Start such an account on its own.
- The 12 second watch after each launch can be changed by the `post_start_watch` policy value.

## 1.9.0

- **Update first, then launch everything.** When Roblox has a new version, the *first* account now
  installs it and altdock waits for that installer to finish (and the installer's helper processes to
  go away) before it starts the next account. Every other account therefore starts on the new version
  instead of launching on top of a running installer, which is what produced "Cannot continue
  installation because another RobloxPlayerInstaller is running" and the pile of stuck installer
  windows. The same one-at-a-time order applies when Roblox updates while you are running and every
  client closes at once: altdock relaunches them one by one, not all together.
- **A slow update is no longer treated as a failed launch.** The 60 second "Roblox did not start"
  timeout used to expire in the middle of a download, which counted a restart and launched again on top
  of the update. While Roblox's installer is running the wait is now extended.
- **A stuck installer is told apart from a slow one.** altdock used to force-close any installer after
  4 minutes, which killed healthy downloads on slower connections and left half-installed versions.
  It now looks at whether the install is actually doing anything (growing downloads, files appearing in
  the new version folder). An installer that keeps progressing is left alone (up to 20 minutes); one
  that has changed nothing for 4 minutes (typically an error window waiting for a click) is closed as
  before.
- **Old Roblox versions are removed before starting** (on by default; untick *Remove old Roblox
  versions before starting*, or use `run --keep-old-versions`). Roblox installs every release into a
  new `Versions\version-...` folder and can only delete the old one when nothing runs from it, so with
  clients open for days they piled up. altdock deletes complete *player* folders other than the
  current one, only when no Roblox client or installer is running. It never touches Roblox Studio's
  folders, a folder it cannot prove is stale, or a third-party launcher's (Bloxstrap, Fishstrap)
  installation.
- **Low-resource settings now reach the new version too.** The FPS cap used to be written only into
  version folders that already existed when you pressed Start, so after an update the new folder had no
  cap until the next start. altdock re-applies it as soon as an update has installed, before the other
  accounts launch. (The one account that ran the update starts before the new folder exists.)
- Low-resource settings no longer write into Roblox Studio's `version-*` folders; *Restore defaults*
  still undoes anything an older altdock wrote there.
- Pressing **Stop** during a long update wait stops straight away.

## 1.8.1

- **`build-exe.bat` no longer fails with "Access is denied" on `dist\altdock.exe`.** That error means the
  old exe is still running (for example from the Desktop shortcut), and Windows will not let a running
  program be replaced. The build now asks a running altdock to quit first (which closes its Roblox
  clients cleanly), retries deleting the old exe in case antivirus is scanning it, and otherwise says
  exactly what to close. Its output is also much shorter (PyInstaller and pip notices are quiet).
- `.gitignore` now also covers `*.spec`, `*.sha256`, `*.lock` and `*.log`.

## 1.8.0

- **Tile now overlaps as little as possible.** For windows that cannot all fit (Roblox's minimum size is
  about 800x630), altdock tries every number of columns and keeps the arrangement where the *most
  covered* window still shows the most, preferring balanced rows and columns on a tie. Eight windows
  used to end up as 2 columns x 4 rows with each window showing only its top fifth; now it is 4 x 2
  (every window at least ~30% visible), and nine windows make a 3 x 3.
- **Tile columns** setting (0 = automatic): force the number of columns, for example 3 for a 3 x 3.
- **Cascade:** a new action that stacks the windows diagonally (32 px steps, shrinking if there are many),
  centred, with the last window in front. Hotkey Ctrl+Alt+C.
- **Gather on this screen:** a new action that moves every window to the monitor your mouse pointer is
  on (minimised ones too) and arranges them the way you last did (tile or cascade). Hotkey Ctrl+Alt+G;
  the button uses the screen the altdock window is on. Use it to send everything to a second monitor.
- Tile and Cascade now arrange the windows on the monitor they are already on, instead of always the
  main one, so a second-monitor layout stays there.

## 1.7.4

- **Tidy tiling when the windows cannot all fit.** Roblox windows have a minimum size (about 800x630), so
  six of them cannot sit side by side on a 1080p screen. Tiling used to place each window in its grid
  cell and only push back the ones sticking out, which gave uneven gaps and a random-looking pile. It
  now measures the real window size and, if the cells are too small, spreads the windows evenly across
  the screen at that size (same spacing everywhere, first column at the left edge, last at the right,
  last row above the taskbar), picking the number of columns that overlaps the least. Windows are in
  account order, row by row, and the last row is in front. When the windows do fit, nothing overlaps.

## 1.7.3

- **A stuck Roblox installer is closed automatically.** The error "Cannot continue installation because
  another RobloxPlayerInstaller is running" means an installer process is stuck (usually behind an error
  window) and holds Roblox's one-installer-at-a-time lock, so every later launch fails the same way and
  leaves another stuck installer. If Roblox's installer has been open for 4 minutes, altdock now closes
  it (only `RobloxPlayerInstaller.exe` / `RobloxPlayerLauncher.exe`, never a game client), says so in the
  activity log, sends a Discord alert, and carries on launching. A normal update that finishes sooner is
  never interrupted.

## 1.7.2

- **Roblox updating mid-run no longer sends altdock into a relaunch loop.** From a real log: Roblox's
  installer ran while clients were open, every client closed at the same instant, altdock relaunched all
  of them within 5 seconds (each starting another installer), and Roblox answered with "Installer
  encountered a critical error".
  - altdock does not start a launch while Roblox's installer (`RobloxPlayerInstaller.exe`) is running; it
    waits, and if the installer is still open after 3 minutes (for example an error window waiting for
    you to click OK) it says so, alerts you on Discord and carries on.
  - Two or more clients closing in the same moment are treated as "Roblox updated", not as crashes: they
    are not counted against the restart limit, altdock waits 30 seconds, and if it happens 3 times in 10
    minutes it pauses for 5 minutes and sends a Discord alert.

## 1.7.1

- **Fix: tiled windows could run off the bottom of the screen, behind the taskbar.** Roblox will not
  shrink a window below its minimum size (about 640 px tall), so on a normal 1080p screen a 2x2 grid
  of four clients did not fit and the bottom row spilled past the edge. Tiling now reads back each
  window's real size after moving it and slides it back inside the visible area (above the taskbar).
  Where windows cannot all fit side by side they overlap, with the bottom row in front.

## 1.7.0

- **Discord alerts.** Paste a Discord webhook URL and altdock posts a short message when an account's
  session expires, an account is stopped (for example signed in on another device) or gives up
  retrying, or the internet was down for 3+ minutes. "Also tell me about every relaunch" is optional
  and off by default. There is a **Send test** button.
  Free and serverless: the message goes from your PC straight to your own Discord channel.
  The webhook URL is stored sealed like a login and never shown again; messages are fixed sentences
  (no cookies, no secrets), cannot ping anyone (`allowed_mentions` is empty), repeat messages are
  suppressed for a minute, and sending happens on a background thread so a slow Discord never slows
  the supervisor or shutdown. Only Discord webhook addresses are accepted; redirects are never followed.

## 1.6.1

- **Share links work for private servers.** Paste `https://www.roblox.com/share?code=...&type=Server`
  as well as the older `privateServerLinkCode=` links. altdock resolves a share link the way Roblox's
  site (and Astro) does: one request, `POST apis.roblox.com/sharelinks/v1/resolve-link`, using one of
  the accounts you start (the next one is tried if a session has expired). The last answer is
  remembered, so a start with no internet (for example right after a reboot) still works.
  That endpoint is the only new entry on the network allow-list, and it is only called when you use a
  share link.

## 1.6.0

- **Rejoin the same server.** altdock reads the server's job id from each client's own log and,
  after a drop where that server is probably still there (idle kick, client-side problem, a process
  that exited), rejoins it with `RequestGame&gameId=...` instead of a random server. After a server
  shutdown, a network drop or a failed join, or after two failed tries, it takes a new server.
- **Private servers.** Paste a private server link (the one containing `privateServerLinkCode=`) or
  just its link code; every launch and relaunch uses `RequestPrivateGame&linkCode=...`. Share links
  (`roblox.com/share?...`) are not supported yet and say so.
- **Start with Windows** (opt-in checkbox, or `altdock autostart on|off|status`): adds a Run entry for
  your own account only. It starts quietly (`ui --background`, no window); tick *Resume this selection
  when altdock starts* to have your accounts start too.
- `run --server-mode any|same|private --private-server LINK` on the command line.

## 1.5.1

- Fix: no more console window flashing when you stop or start accounts. altdock runs `taskkill` to
  close clients, and Windows opens a console for any console program started by an app that has
  none (the shortcut or the .exe). Every process altdock starts now carries `CREATE_NO_WINDOW`, and a
  test fails if a future change starts one without it.
- Added `HookError` to `errors.py`.

## 1.5.0

- **Keep-alive key:** Space is now the only recommended input (it ran 3 accounts for about 7.5
  hours with no idle disconnects). The other inputs (double-tap Esc, mouse wiggle, F15) are gone.
  The UI offers **Space, 1, 2, 3, 4, 5 or Custom key…** where you type any single letter or digit.
  Keys are sent exactly like the Space tap (hardware scan code, same timing and focus handling).
  Anyone still on a removed input is moved back to Space once.
- CLI: `nudge --key 3`, `run --keepalive-key x`.

## 1.4.1

- **Fix: keyboard keep-alive input was probably being ignored by Roblox.** Keys were sent as
  virtual-key codes with no scan code. The Astro Account Manager's input library (pydirectinput)
  sends hardware *scan codes* only, which is what games that read the keyboard directly expect.
  Every key altdock sends (Esc, Space, F15) now goes out as a scan code.
- `altdock nudge --action esc-demo` presses Esc and holds Roblox's menu open for a second, so you
  can see with your own eyes whether the game received the key.

## 1.4.0

- **Keep-alive input is now a double tap of Esc** (the default). altdock focuses the client, presses
  Esc twice 0.12 s apart (Roblox's menu opens then closes, so nothing changes in the game), and puts
  your window back. It is keyboard input, so it does not depend on where your mouse pointer is.
  The earlier mouse/F15/Space inputs stay selectable. Anyone still on the old default is moved to
  Esc once; a deliberate choice is kept.
- Removed the optional "double-tap Esc hotkey" and its keyboard hook (added in 1.3.0 by mistake:
  it was not what was asked for, and a keyboard hook is something antivirus programs dislike).

## 1.3.0

- **Internet check before relaunching** (as in the original Roblox Account Manager). A Wi-Fi drop no
  longer counts against the restart limit: altdock waits (re-checking every 10 s) and relaunches
  when the connection is back, so a long outage cannot leave every account in a failed state.
- **Double-tap Esc** (opt-in, off by default) toggles minimize all / restore all. It uses a
  keyboard hook that looks only at the Esc key, records nothing, never swallows keys, and is
  installed only while the setting is on.
- `check.bat` now runs a ~24-test smoke set with one short line per step (`check-full.bat` runs
  everything), and the pip upgrade notices are gone.

## 1.2.0

- **Window actions:** *Tile* (a tidy grid on the main monitor, in account order), *Minimize all*,
  *Restore all* (brings every window back and tiles them) and *Next client* (cycle to the front),
  from the UI, the command line (`altdock windows tile|minimize|restore|next`) and global hotkeys.
  Only windows of Roblox clients that altdock started are touched.
- **Global hotkeys** (default Ctrl+Alt+T / M / R / N), configurable and switchable in the UI,
  working from any program. A combination another program already owns is reported, not hidden.
- **Staying online, the Astro way.** Astro does not prevent idle kicks at all; it rejoins fast. altdock
  now does the same on top of its keep-alive input: Astro's disconnect catalog decides what is worth
  rejoining (not after "kicked", "joined from another device", a security disconnect, or a restricted
  place), and the retry delay starts at 5 s and doubles (5, 10, 20, 40, 80, 160, 300).

## 1.1.0

- **Fix: clients were kicked for idling despite keep-alive nudges.** The 1-pixel mouse move only
  reaches Roblox while the pointer is over its window, so with several clients only the one under
  the pointer stayed alive (disconnects came exactly 20 minutes after each launch). The nudge now
  moves the pointer into the window (and puts it back), also taps a key (F15), and runs every
  8 minutes by default. The input is selectable in the UI (mouse + key, mouse, key, or Space).
- Fix: a client that ran 20 healthy minutes no longer gets an escalating restart delay after a
  disconnect (10s, 30s, 60s, 120s...); it counts as a fresh start.
- No console window: `create-shortcut.bat` makes Desktop and Start-menu shortcuts that start altdock
  silently; `build-exe.bat` builds a windowed `altdock.exe` (with icon) and shortcuts for it.
- `altdock quit` (and a "Quit altdock" shortcut) stops a running altdock and closes its clients.
- App icon (window, exe and shortcuts); errors are shown in a message box when there is no console.

## 1.0.2

- Running `altdock ui` while it is already open now brings the existing window to the front
  instead of opening a second one (a new window is only opened if the old one was closed).
- `check.bat` / `scripts\check.ps1`: one command for venv, install, format, lint, types, tests.

## 1.0.1

- Fix: with three or more accounts, an early account could claim a later account's Roblox log, so
  a disconnect was blamed on (and the relaunch applied to) the wrong client. Each account now claims
  the earliest log created after its own launch, and the log it watches is named in the activity.
- Disconnects now show Roblox's own last log lines before them (the clue to *why*).
- The activity log shows server-side times (the browser batched them while in the background).

## 1.0.0

First complete release.

- Encrypted account store (Windows DPAPI), `Secret` type, log redaction.
- Login through a throw-away browser profile; session checking with cookie-rotation handling.
- Launching via single-use tickets, including Roblox's client-assertion step (Sept 2026).
- Multi-instance by owning Roblox's singleton mutex; per-account PID tracking.
- Supervisor: relaunch with backoff and a restart cap, expired-session handling, clean stop that
  closes the clients altdock started.
- Keep-alive input (focus, one-pixel wiggle, restore your window) that waits while you type.
- Disconnect detection from Roblox's own logs (crash-handler logs excluded).
- Low-resource settings with backups; optional automatic re-apply after Roblox updates.
- Desktop UI served from a locked-down loopback server; single-instance protection.
- Persistent redacted log file; optional resume on start.
- Diagnostics: `probe-ticket`, `diagnose`, `logs`, `nudge`, `doctor`.
- 400+ tests, strict typing, CI configuration for Windows and Linux.
