"use strict";

const $ = (id) => document.getElementById(id);
const selected = new Set();
let state = null;
let lastEvent = 0;
let stopped = false;
let toastTimer = null;
let theme = "dark";  // mirrors the saved "theme" setting
let privacy = false;  // mirrors the saved "privacy_mode" setting
let accountView = "list";  // mirrors the saved "account_view" setting: list or cards
let dragId = null;  // the account being dragged; the list is not redrawn meanwhile
let dropped = false;
let pendingFocus = null;  // after a keyboard move, the handle that gets focus back
const rawLog = [];  // activity lines as received; redacted only when drawn

async function api(method, path, body) {
  const options = { method, credentials: "same-origin", headers: {} };
  if (method === "POST") {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body || {});
  }
  const response = await fetch(path, options);
  let data = {};
  try { data = await response.json(); } catch (_) { /* not JSON */ }
  if (!response.ok) throw new Error(data.error || "Request failed (" + response.status + ")");
  return data;
}

// ---- privacy mode: show "Account 01" instead of names, hide avatars and file paths ----------

function accountLabel(account) {
  if (!privacy) return account.username;
  const index = state ? state.accounts.findIndex((a) => a.id === account.id) : 0;
  return "Account " + String(index + 1).padStart(2, "0");
}

function redact(text) {
  if (!privacy || !state) return text;
  const names = [];
  state.accounts.forEach((account, index) => {
    const alias = "Account " + String(index + 1).padStart(2, "0");
    names.push([account.username, alias]);
    if (account.display_name && account.display_name.length >= 3) names.push([account.display_name, alias]);
  });
  names.sort((a, b) => b[0].length - a[0].length);
  let result = text;
  for (const [name, alias] of names) {
    const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    result = result.replace(new RegExp("(?<![A-Za-z0-9_])" + escaped + "(?![A-Za-z0-9_])", "gi"), alias);
  }
  return result;
}

const SVG_NS = "http://www.w3.org/2000/svg";
const ICON_PERSON = [["path", { d: "M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2" }], ["circle", { cx: "12", cy: "7", r: "4" }]];
const ICON_GRIP = [6, 12, 18].flatMap((cy) =>
  [9, 15].map((cx) => ["circle", { cx: String(cx), cy: String(cy), r: "1.6" }]));
const ICON_HIDDEN = [
  ["path", { d: "M9.88 9.88a3 3 0 1 0 4.24 4.24" }],
  ["path", { d: "M10.73 5.08A10.43 10.43 0 0 1 12 5c7 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68" }],
  ["path", { d: "M6.61 6.61A13.526 13.526 0 0 0 2 12s3 7 10 7a9.74 9.74 0 0 0 5.39-1.61" }],
  ["path", { d: "M2 2l20 20" }],
];

function icon(shapes) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  for (const [tag, attributes] of shapes) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
    svg.append(node);
  }
  return svg;
}

function avatar(account, large) {
  const box = el("span", "avatar" + (large ? " large" : ""));
  box.setAttribute("aria-hidden", "true");
  const placeholder = () => box.replaceChildren(icon(privacy ? ICON_HIDDEN : ICON_PERSON));
  if (privacy || !account.has_avatar) {
    placeholder();  // in privacy mode the picture is not even requested
    return box;
  }
  const image = document.createElement("img");
  image.alt = "";
  image.src = "/api/avatars/" + account.id;
  image.addEventListener("error", placeholder);  // no picture available (yet)
  box.append(image);
  return box;
}

function renderLog() {
  const log = $("log");
  const keep = log.scrollTop;
  const needle = $("log-filter").value.trim().toLowerCase();
  const all = rawLog.map((l) => l.t + "  " + redact(l.text));
  const lines = needle ? all.filter((line) => line.toLowerCase().includes(needle)) : all;
  log.textContent = lines.join("\n") + (lines.length ? "\n" : "");
  log.scrollTop = $("log-follow").checked ? log.scrollHeight : keep;
  $("logcount").textContent = needle ? "Showing " + lines.length + " of " + all.length + " lines." : "";
  return lines;
}

// Scrolling up pauses "Follow newest"; scrolling back to the bottom resumes it.
$("log").addEventListener("scroll", () => {
  const log = $("log");
  if (log.clientHeight === 0) return;  // the Activity tab is not showing
  $("log-follow").checked = log.scrollTop + log.clientHeight >= log.scrollHeight - 8;
});
$("log-follow").addEventListener("change", renderLog);
$("log-filter").addEventListener("input", renderLog);
$("log-copy").addEventListener("click", async () => {
  const lines = renderLog();
  const text = lines.join("\n");
  let copied = false;
  try {
    await navigator.clipboard.writeText(text);
    copied = true;
  } catch (error) {
    const scratch = document.createElement("textarea");  // older / non-secure pages
    scratch.value = text;
    scratch.setAttribute("aria-hidden", "true");
    document.body.append(scratch);
    scratch.select();
    copied = document.execCommand("copy");
    scratch.remove();
  }
  if (copied) toast("Copied " + lines.length + (lines.length === 1 ? " line." : " lines."));
  else toast("Could not copy. Select the text and press Ctrl+C instead.", true);
});

function applyTheme() {
  const light = theme === "light";
  document.documentElement.dataset.theme = light ? "light" : "dark";
  $("theme-label").textContent = light ? "Dark mode" : "Light mode";
}

function applyPrivacy() {
  $("privacy").setAttribute("aria-pressed", String(privacy));
  $("private-server").type = privacy ? "password" : "text";  // a private server link is a secret
  $("logpath").textContent = !state || !state.log_path ? "" :
    privacy ? "Log file path hidden in privacy mode." : "Full log file: " + state.log_path;
}

function toast(message, bad) {
  const el = $("toast");
  el.textContent = redact(message);
  el.className = "toast" + (bad ? " bad" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 4500);
}

async function act(promise, okMessage) {
  try {
    const result = await promise;
    if (okMessage) toast(okMessage);
    await refresh();
    return result;
  } catch (error) {
    toast(error.message, true);
    return null;
  }
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(label, onClick, className, accessibleName) {
  const node = el("button", "btn small" + (className ? " " + className : ""), label);
  node.type = "button";
  if (accessibleName) node.setAttribute("aria-label", accessibleName);
  node.addEventListener("click", onClick);
  return node;
}

function sentence(text) {
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : text;
}

function setPill(kind, text, detail) {
  $("pill").className = "pill " + kind;
  $("pill-text").textContent = text;
  $("pill-detail").textContent = detail || "";
  $("pill").title = detail ? text + ": " + detail : text;
}

function selectableIds() {
  if (!state || state.runner.running) return [];
  return state.accounts.filter((a) => a.has_session).map((a) => a.id);  // top to bottom
}

function updateStartLabel() {
  $("start").textContent = selected.size ? "Start selected (" + selected.size + ")" : "Start selected";
  const ids = selectableIds();
  const all = ids.length > 0 && ids.every((id) => selected.has(id));
  $("select-all").textContent = all ? "Clear selection" : "Select all";
  $("select-all").disabled = ids.length === 0;
  renderTilePreview();
}

async function saveOrder(ids, focusId) {
  try {
    await api("POST", "/api/accounts/order", { ids });
  } catch (error) {
    toast(error.message, true);
  }
  pendingFocus = focusId === undefined ? null : focusId;
  await refresh();
}

async function moveAccount(id, step) {
  const order = state.accounts.map((a) => a.id);
  const from = order.indexOf(id);
  const to = from + step;
  if (from < 0 || to < 0 || to >= order.length) return;
  order.splice(to, 0, ...order.splice(from, 1));
  await saveOrder(order, id);
  const moved = state.accounts.find((a) => a.id === id);
  if (moved) $("sr-live").textContent = accountLabel(moved) + " is now number " + (to + 1) + " of " + order.length + ".";
}

function attachDrag(grip, row, account) {
  grip.draggable = true;
  grip.addEventListener("dragstart", (event) => {
    dragId = account.id;
    dropped = false;
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", String(account.id));
    event.dataTransfer.setDragImage(row, 16, 16);
    requestAnimationFrame(() => row.classList.add("is-dragging"));
  });
  grip.addEventListener("dragend", async () => {
    row.classList.remove("is-dragging");
    const completed = dropped;
    dragId = null;
    if (!completed) {  // dropped outside the list or cancelled: put the list back
      if (state) render();
      return;
    }
    const ids = [...accountList().children].map((r) => Number(r.dataset.id));
    const same = state && ids.every((id, i) => id === state.accounts[i].id);
    if (same) { render(); return; }
    await saveOrder(ids);
  });
  grip.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    event.preventDefault();
    moveAccount(account.id, event.key === "ArrowUp" ? -1 : 1);
  });
}

function runtimeMeta(runtime) {
  const parts = [];
  if (runtime.pid) parts.push("pid " + runtime.pid);
  if (runtime.restarts) parts.push("restarted " + runtime.restarts + "×");
  return parts.join(", ");
}

function makeGrip(account, label, draggable) {
  const grip = el("button", "grip");
  grip.type = "button";
  grip.dataset.grip = String(account.id);
  grip.title = "Drag to reorder";
  grip.setAttribute("aria-label", "Reorder " + label + ". Press the up or down arrow key to move it.");
  grip.append(icon(ICON_GRIP));
  attachDrag(grip, draggable, account);
  return grip;
}

function makeCheckbox(account, label, running, host) {
  const box = el("input");
  box.type = "checkbox";
  box.checked = selected.has(account.id);
  box.disabled = running || !account.has_session;
  box.setAttribute("aria-label", "Select " + label);
  box.addEventListener("change", () => {
    if (box.checked) selected.add(account.id); else selected.delete(account.id);
    host.classList.toggle("is-selected", box.checked);
    updateStartLabel();
  });
  return box;
}

function makeIdentity(account, label, large) {
  const text = el("div", "who-text");
  text.append(el("div", "who", label));
  if (!privacy && account.display_name && account.display_name !== account.username) {
    text.append(el("div", "sub", account.display_name));
  }
  return [avatar(account, large), text];
}

function makeStatus(account) {
  const runtime = account.runtime;
  const nodes = [];
  if (runtime) {
    nodes.push(el("span", "badge " + runtime.status, sentence(runtime.status)));
    const meta = runtimeMeta(runtime);
    if (meta) nodes.push(el("span", "runmeta", meta));
  } else {
    nodes.push(el("span", "sub", "Not running"));
  }
  return nodes;
}

function makeActions(account, label, running) {
  const buttons = [
    button("Check", () => act(api("POST", "/api/accounts/" + account.id + "/check"))
      .then((r) => r && toast(r.message, !r.ok)), "", "Check " + label),
    button("Remove", () => {
      if (confirm("Remove " + label + " from altdock?")) {
        act(api("POST", "/api/accounts/" + account.id + "/remove"), "Removed " + label);
      }
    }, "ghost remove", "Remove " + label),
  ];
  buttons.forEach((b) => { b.disabled = running; });
  return buttons;
}

function sessionBadge(account) {
  const stored = account.has_session ? "stored" : "none";
  return el("span", "badge " + stored, sentence(stored));
}

function accountList() {
  return accountView === "cards" ? $("cards") : $("accounts");
}

function renderAccounts(accounts, running) {
  const cards = accountView === "cards";
  $("accounts").closest(".table-wrap").classList.toggle("hidden", cards);
  $("cards").classList.toggle("hidden", !cards);
  $("view-list").setAttribute("aria-pressed", String(!cards));
  $("view-cards").setAttribute("aria-pressed", String(cards));
  $("accounts").replaceChildren();
  $("cards").replaceChildren();  // only the layout in use is drawn
  const host = accountList();
  $("empty").classList.toggle("hidden", accounts.length > 0);
  const ids = new Set(accounts.map((a) => a.id));
  for (const id of [...selected]) if (!ids.has(id)) selected.delete(id);

  for (const account of accounts) {
    const label = accountLabel(account);
    const chosen = selected.has(account.id) ? "is-selected" : "";
    if (cards) {
      const card = el("div", "card " + chosen);
      card.setAttribute("role", "listitem");
      card.dataset.id = String(account.id);
      const top = el("div", "card-top");
      top.append(makeGrip(account, label, card), makeCheckbox(account, label, running, card));
      const identity = el("div", "card-id");
      const [picture, text] = makeIdentity(account, label, true);
      identity.append(picture, text);
      if (account.group) identity.append(el("div", "sub", account.group));
      const status = el("div", "card-status");
      status.append(sessionBadge(account), ...makeStatus(account));
      const actions = el("div", "card-actions");
      actions.append(...makeActions(account, label, running));
      card.append(top, identity, status, actions);
      host.append(card);
      continue;
    }
    const row = el("tr", chosen);
    row.dataset.id = String(account.id);
    const handle = el("td");
    handle.append(makeGrip(account, label, row));
    const pick = el("td", "col-pick");
    pick.append(makeCheckbox(account, label, running, row));
    const name = el("td");
    const identity = el("div", "who-cell");
    identity.append(...makeIdentity(account, label, false));
    name.append(identity);
    const session = el("td");
    session.append(sessionBadge(account));
    const status = el("td");
    status.append(...makeStatus(account));
    const actions = el("td", "actions");
    actions.append(...makeActions(account, label, running));
    row.append(handle, pick, name, el("td", "", account.group || "—"), session, status, actions);
    host.append(row);
  }
  updateStartLabel();
  if (pendingFocus !== null) {
    const target = [...host.querySelectorAll(".grip")].find((g) => g.dataset.grip === String(pendingFocus));
    if (target) target.focus();
    pendingFocus = null;
  }
  $("nav-count").textContent = accounts.length ? String(accounts.length) : "";
}

function renderRunner(runner, login) {
  if (runner.running) {
    if (runner.stopping) setPill("stopping", "Stopping…", "");
    else setPill("running", "Running", "place " + runner.place_id);
  } else if (runner.error) {
    setPill("error", "Stopped", runner.error);
  } else {
    setPill("idle", "Idle", "");
  }
  $("start").disabled = runner.running;
  $("stop").disabled = !runner.running || runner.stopping;
  $("add").disabled = runner.running || login.state === "waiting";
  $("loginmsg").textContent = login.state === "idle" ? "" : login.message;
}

function fillSettingsOnce(settings) {
  if (fillSettingsOnce.done) return;
  fillSettingsOnce.done = true;
  $("place").value = settings.place_id === null ? "" : String(settings.place_id);
  $("ka").value = String(settings.keepalive_minutes);
  showKeepAliveKey(settings.keepalive_action);
  $("tile-columns").value = String(settings.tile_columns);
  $("alerts-enabled").checked = settings.alerts_enabled;
  $("alerts-relaunch").checked = settings.alerts_relaunch;
  $("server-mode").value = settings.server_mode;
  $("private-server").value = settings.private_server;
  $("private-label").classList.toggle("hidden", settings.server_mode !== "private");
  $("fps").value = String(settings.fps);
  $("resume").checked = settings.resume;
  $("potato").checked = settings.potato;
  $("lowres_auto").checked = settings.lowres_auto;
  $("remove_old_versions").checked = settings.remove_old_versions;
  $("pin_production").checked = settings.pin_production;
  $("direct_launch").checked = settings.direct_launch;
  settings.selected_ids.forEach((id) => selected.add(id));
  $("hk-enabled").checked = settings.hotkeys_enabled;
  for (const action of HOTKEY_ACTIONS) $("hk-" + action).value = settings.hotkeys[action];
}

const HOTKEY_ACTIONS = ["tile", "cascade", "minimize", "restore", "next", "gather"];

const KEY_PRESETS = ["space", "1", "2", "3", "4", "5"];

function keepAliveKey() {
  return $("kaaction").value === "custom" ? $("kacustom").value.trim() : $("kaaction").value;
}

function showKeepAliveKey(key) {
  const preset = KEY_PRESETS.includes(key);
  $("kaaction").value = preset ? key : "custom";
  $("kacustom").value = preset ? "" : key;
  $("kacustom-label").classList.toggle("hidden", preset);
}

function renderAlerts(alerts) {
  const status = $("alerts-status");
  status.textContent = (alerts.has_webhook ? "Webhook saved." : "No webhook saved yet.")
    + (alerts.error ? " Last problem: " + alerts.error : "");
  status.className = "note" + (alerts.error ? " bad" : "");
  $("alerts-test").disabled = !alerts.has_webhook;
  $("alerts-remove").disabled = !alerts.has_webhook;
}

function renderAutostart(autostart) {
  $("autostart").checked = autostart.enabled;
  $("autostart").disabled = Boolean(autostart.error);
  $("autostart-note").textContent = autostart.error
    ? autostart.error
    : autostart.stale
      ? "Start with Windows points at a different copy of altdock. Untick and tick it again to fix."
      : "";
}

function renderHotkeys(hotkeys) {
  const problems = [];
  if (hotkeys.error) problems.push(hotkeys.error);
  for (const action of HOTKEY_ACTIONS) {
    const entry = hotkeys.bindings[action];
    if (hotkeys.enabled && entry.error) problems.push(entry.error);
  }
  const status = $("hk-status");
  status.textContent = problems.join(" ");
  status.className = "note" + (problems.length ? " bad" : "");
}

function render() {
  fillSettingsOnce(state.settings);
  renderHotkeys(state.hotkeys);
  renderAutostart(state.autostart);
  renderAlerts(state.alerts);
  if (state.settings.privacy_mode !== privacy) {
    privacy = state.settings.privacy_mode;
    renderLog();
  }
  if (state.settings.theme === "light" || state.settings.theme === "dark") theme = state.settings.theme;
  applyTheme();
  applyPrivacy();
  renderRunner(state.runner, state.login);
  accountView = state.settings.account_view === "cards" ? "cards" : "list";
  if (dragId === null) renderAccounts(state.accounts, state.runner.running);  // not mid-drag
  renderTilePreview();
}

async function refresh() {
  state = await api("GET", "/api/state");
  render();
}

async function pollEvents() {
  const data = await api("GET", "/api/events?since=" + lastEvent);
  lastEvent = data.next;
  if (!data.lines.length) return;
  rawLog.push(...data.lines.map((l) => ({ t: l.t, text: l.text })));
  if (rawLog.length > 600) rawLog.splice(0, rawLog.length - 500);
  renderLog();
}

async function loop() {
  if (stopped) return;
  try {
    await refresh();
    await pollEvents();
  } catch (error) {
    setPill("error", "Lost connection to altdock", "");
  }
  const running = state && state.runner.running;
  setTimeout(loop, running ? 2000 : 4000);
}

function parsePlace() {
  const text = $("place").value.trim();
  return /^\d{1,16}$/.test(text) ? Number(text) : null;
}

async function saveSettings() {
  const place = parsePlace();
  const values = {
    place_id: place,
    keepalive_minutes: Number($("ka").value),
    fps: Number($("fps").value),
    resume: $("resume").checked,
    potato: $("potato").checked,
    lowres_auto: $("lowres_auto").checked,
    remove_old_versions: $("remove_old_versions").checked,
    pin_production: $("pin_production").checked,
    direct_launch: $("direct_launch").checked,
    hotkeys_enabled: $("hk-enabled").checked,
    hotkeys: Object.fromEntries(HOTKEY_ACTIONS.map((a) => [a, $("hk-" + a).value])),
  };
  if (keepAliveKey() !== "") values.keepalive_action = keepAliveKey();  // wait until a custom key is typed
  values.server_mode = $("server-mode").value;
  values.private_server = $("private-server").value.trim();
  values.tile_columns = Number($("tile-columns").value) || 0;
  values.alerts_enabled = $("alerts-enabled").checked;
  values.alerts_relaunch = $("alerts-relaunch").checked;
  try { await api("POST", "/api/settings", values); } catch (error) { toast(error.message, true); }
}

$("start").addEventListener("click", () => {
  const place = parsePlace();
  if (place === null) return toast("Enter a numeric Place ID.", true);
  if (selected.size === 0) return toast("Tick at least one account.", true);
  if (keepAliveKey() === "") return toast("Type the key to use for the keep-alive.", true);
  if ($("server-mode").value === "private" && $("private-server").value.trim() === "") {
    return toast("Paste the private server link first.", true);
  }
  act(api("POST", "/api/run/start", {
    account_ids: [...selected],
    place_id: place,
    keepalive_minutes: Number($("ka").value),
    keepalive_action: keepAliveKey(),
    server_mode: $("server-mode").value,
    private_server: $("private-server").value.trim(),
    leave_running: $("leave").checked,
  }), "Starting…");
});
$("stop").addEventListener("click", () => act(api("POST", "/api/run/stop"), "Stopping…"));
$("add").addEventListener("click", () => act(api("POST", "/api/login/start")));
$("lowres").addEventListener("click", () => act(
  api("POST", "/api/lowres", { fps: Number($("fps").value), potato: $("potato").checked }),
  "Applied. Takes effect for clients started from now on."));
$("restore").addEventListener("click", () => act(
  api("POST", "/api/lowres", { restore: true }), "Restored Roblox's settings."));
["place", "ka", "kaaction", "kacustom", "server-mode", "private-server", "alerts-enabled", "alerts-relaunch", "tile-columns", "fps", "resume", "potato", "lowres_auto", "remove_old_versions", "pin_production", "direct_launch", "hk-enabled",
  ...HOTKEY_ACTIONS.map((a) => "hk-" + a)].forEach((id) => $(id).addEventListener("change", saveSettings));
for (const action of HOTKEY_ACTIONS) {
  $("w-" + action).addEventListener("click", async () => {
    const result = await act(api("POST", "/api/windows/" + action));
    if (result) toast(result.message, !result.ok);
  });
}
$("kaaction").addEventListener("change", () => {
  $("kacustom-label").classList.toggle("hidden", $("kaaction").value !== "custom");
});
$("server-mode").addEventListener("change", () => {
  $("private-label").classList.toggle("hidden", $("server-mode").value !== "private");
});
$("autostart").addEventListener("change", async () => {
  const wanted = $("autostart").checked;
  try {
    await api("POST", "/api/autostart", { enabled: wanted });
    toast(wanted ? "altdock will start with Windows." : "altdock will no longer start with Windows.");
  } catch (error) {
    toast(error.message, true);
  }
  await refresh();
});
$("alerts-save").addEventListener("click", async () => {
  const url = $("alerts-webhook").value.trim();
  if (url === "") return toast("Paste the webhook URL first.", true);
  try {
    await api("POST", "/api/alerts", { webhook: url });
    $("alerts-webhook").value = "";
    toast("Webhook saved.");
  } catch (error) {
    toast(error.message, true);
  }
  await refresh();
});
$("alerts-remove").addEventListener("click", async () => {
  try {
    await api("POST", "/api/alerts", { webhook: "" });
    toast("Webhook removed.");
  } catch (error) {
    toast(error.message, true);
  }
  await refresh();
});
$("alerts-test").addEventListener("click", async () => {
  try {
    const result = await api("POST", "/api/alerts/test", {});
    toast(result.message, !result.ok);
  } catch (error) {
    toast(error.message, true);
  }
  await refresh();
});
$("quit").addEventListener("click", async () => {
  if (!confirm("Quit altdock? Running clients will be closed.")) return;
  try { await api("POST", "/api/shutdown"); } catch (_) { /* server is going away */ }
  stopped = true;
  setPill("idle", "altdock has stopped. You can close this window.", "");
});

const listArea = $("account-area");
listArea.addEventListener("dragover", (event) => {
  if (dragId === null) return;
  event.preventDefault();  // this is a valid place to drop
  event.dataTransfer.dropEffect = "move";
  const list = accountList();
  const dragged = [...list.children].find((r) => Number(r.dataset.id) === dragId);
  const over = event.target.closest ? event.target.closest("tr[data-id], .card[data-id]") : null;
  if (!dragged || !over || over === dragged) return;
  const box = over.getBoundingClientRect();
  const after = accountView === "cards"
    ? event.clientX > box.left + box.width / 2  // cards sit side by side
    : event.clientY > box.top + box.height / 2;
  list.insertBefore(dragged, after ? over.nextSibling : over);
});
listArea.addEventListener("drop", (event) => {
  if (dragId === null) return;
  event.preventDefault();
  dropped = true;
});

["list", "cards"].forEach((mode) => $("view-" + mode).addEventListener("click", async () => {
  if (accountView === mode) return;
  try {
    await api("POST", "/api/settings", { account_view: mode });
  } catch (error) {
    toast(error.message, true);
    return;
  }
  await refresh();
}));

$("select-all").addEventListener("click", () => {
  const ids = selectableIds();
  const all = ids.length > 0 && ids.every((id) => selected.has(id));
  selected.clear();
  if (!all) ids.forEach((id) => selected.add(id));  // top to bottom
  renderAccounts(state.accounts, state.runner.running);
});

$("theme").addEventListener("click", async () => {
  const previous = theme;
  theme = theme === "light" ? "dark" : "light";
  applyTheme();  // switch at once; the saved setting follows
  try {
    await api("POST", "/api/settings", { theme });
  } catch (error) {
    theme = previous;
    applyTheme();
    toast(error.message, true);
  }
});

$("privacy").addEventListener("click", async () => {
  const next = !privacy;
  try {
    await api("POST", "/api/settings", { privacy_mode: next });
  } catch (error) {
    toast(error.message, true);
    return;
  }
  await refresh();  // the saved setting is the source of truth; render() applies it
});

function renderTilePreview() {
  const svg = $("tile-preview");
  const clients = state ? state.accounts.filter((a) => a.runtime).length : 0;
  const chosen = selected.size;
  const withSession = state ? state.accounts.filter((a) => a.has_session).length : 0;
  const count = Math.max(1, clients || chosen || withSession || 4);
  const asked = Math.floor(Number($("tile-columns").value));
  const columns = asked > 0 ? Math.min(asked, 12) : Math.max(1, Math.ceil(Math.sqrt((count * 16) / 9)));
  const rows = Math.ceil(count / columns);
  const gap = 6;
  const width = (320 - gap * (columns + 1)) / columns;
  const height = (180 - gap * (rows + 1)) / rows;
  const shape = (tag, attributes) => {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, String(value));
    return node;
  };
  svg.replaceChildren(shape("rect", { class: "tp-screen", x: 0.75, y: 0.75, width: 318.5, height: 178.5, rx: 6 }));
  for (let i = 0; i < count; i++) {
    const x = gap + (i % columns) * (width + gap);
    const y = gap + Math.floor(i / columns) * (height + gap);
    svg.append(shape("rect", { class: "tp-cell", x, y, width, height, rx: 3 }));
    if (width > 18 && height > 14) {
      const number = shape("text", { class: "tp-num", x: x + width / 2, y: y + height / 2 });
      number.textContent = String(i + 1);
      svg.append(number);
    }
  }
  $("tile-caption").textContent = "Approximate preview: " + count + (count === 1 ? " client" : " clients") +
    ", " + columns + (columns === 1 ? " column" : " columns") + " by " + rows + (rows === 1 ? " row." : " rows.");
}
$("tile-columns").addEventListener("input", renderTilePreview);

const VIEWS = ["accounts", "windows", "performance", "alerts", "activity"];

function showView(name, moveFocus) {
  if (!VIEWS.includes(name)) name = "accounts";
  for (const view of VIEWS) {
    $("view-" + view).classList.toggle("hidden", view !== name);
    const link = $("nav-" + view);
    if (view === name) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
  }
  if (name === "activity" && $("log-follow").checked) $("log").scrollTop = $("log").scrollHeight;
  if (moveFocus) $("h-" + name).focus();
}

let focusAfterNav = false;
VIEWS.forEach((view) => $("nav-" + view).addEventListener("click", () => {
  focusAfterNav = true;  // moved to the new heading once the hash change shows the view
  setTimeout(() => { focusAfterNav = false; }, 100);
}));
window.addEventListener("hashchange", () => {
  showView(location.hash.slice(1), focusAfterNav);
  focusAfterNav = false;
});
showView(location.hash.slice(1), false);

loop();
