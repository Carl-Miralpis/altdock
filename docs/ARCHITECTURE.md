# Architecture

```
            ┌────────────── python -m altdock ──────────────┐
            │  __main__.py (CLI)        webui.py + web/ (UI) │
            └───────────────┬──────────────────┬────────────┘
                            │                  │ JSON over 127.0.0.1
                            ▼                  ▼
                       services.py  ◄───── app.py (AppService)
                            │                  │ owns a background thread
                            ▼                  ▼
   login:   auth/browser, ws, cdp ──► capture ──► save_login ──► storage/ (SQLite + vault)
   launch:  auth/tickets ──► auth/roblox_api (the only module that talks to Roblox)
            launcher.py (roblox-player: URI → Windows)
   running: supervisor.py ── multi_instance (mutex thread)
                          ── processes (snapshot, PIDs, close)
                          ── keepalive + windows (SendInput)
                          ── roblox_logs (disconnects)
   system:  settings.py (lowres), eventlog.py, instance.py
```

## Layers

- **security/** — DPAPI wrapper, the `Vault` (seal/open), the `Secret` type and log redaction.
- **storage/** — SQLite with migrations; repositories for accounts, groups and settings. Secrets
  are only ever stored as vault blobs; the `Account` model has no secret fields.
- **auth/** — everything that talks to a browser or to Roblox. `roblox_api.py` is the single
  network module: an allow-list of exact (method, host, path) endpoints, no redirects, and
  cookie-rotation handling. `probe.py` / `diagnose.py` explain failures without printing secrets.
- **supervisor.py** — a loop that ticks every two seconds: one process snapshot, exit detection,
  restart scheduling with backoff and a cap, log polling, keep-alive scheduling. Time, sleeping,
  Windows and the network are all injected, so it is tested in a simulated clock.
- **app.py** — what the UI sees. Opens a SQLite connection per use (they are not thread-safe) and
  runs the supervisor on its own thread. It never returns a secret.
- **webui.py** — a small `http.server` on 127.0.0.1 with a one-time bootstrap code, an HttpOnly
  session cookie, Host checks and JSON-only mutations. The page is plain HTML/CSS/JS built with
  DOM calls (no `innerHTML`, no inline scripts).

## Threads

1. Main thread: the HTTP server (UI) or the supervisor loop (CLI).
2. Supervisor thread (UI mode): all launching, relaunching, logging and keep-alive.
3. Mutex-holder thread: a Windows mutex belongs to the thread that took it, so one dedicated
   thread acquires it, sleeps in a blocking wait, and releases it.
4. Short-lived thread for a browser login.

## Decisions worth knowing

- **No runtime dependencies.** Fewer supply-chain risks and a tiny executable. The cost is a small
  hand-written WebSocket client (for reading one cookie over DevTools), tested against a fake
  server.
- **Hold the lock for the clients' whole life.** Roblox closes extra clients when nothing holds its
  singleton lock, so altdock stays running and closes its own clients itself, in a predictable
  order, before it releases the lock.
- **Tests are the specification of the security rules.** For example: no module outside a short
  list may import a networking library; logout is unreachable; the UI script may not use
  `innerHTML`; log output never contains a cookie.
- **Roblox-facing code is isolated** so a change on Roblox's side is a small, local fix.
- **Update first, never in parallel.** A launch blocks until its client exists. If Roblox has to
  install a new version meanwhile, the wait is extended while the installer makes progress
  (`versions.install_activity` fingerprints the download and version folders), a stuck installer is
  closed, and the next account only starts once the installer is gone. So the first account performs
  the update and the rest start on the new version. `versions.py` also removes stale player folders,
  but only when no client or installer runs, only complete player folders, and never one it cannot
  prove is not current.
