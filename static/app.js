"use strict";

const app = document.querySelector("#app");
const dialog = document.querySelector("#dialog");
const notice = document.querySelector("#notice");
const connection = document.querySelector("#connection");
const soundToggle = document.querySelector("#sound-toggle");
const formatDollars = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const defaultBuyIn = 2000;
const defaultTurnSeconds = 30;
const maxTurnSeconds = 300;
const maxAmount = 1000000000;
const seatCount = 10;
const formatTime = new Intl.DateTimeFormat(undefined, { dateStyle: "short", timeStyle: "short" });
const suits = { c: "♣", d: "♦", h: "♥", s: "♠" };
const streets = ["Preflop", "Flop", "Turn", "River"];
const soundFiles = ["deal", "chip", "check", "fold", "turn", "payout"];
const actionSounds = {
  "small blind": "chip", "big blind": "chip", straddle: "chip", call: "chip", bet: "chip", raise: "chip",
  check: "check", fold: "fold",
};
const BrowserAudioContext = globalThis.AudioContext || globalThis.webkitAudioContext;

const page = new URL(location.href);
let invite = page.searchParams.get("invite");
let tableId = page.searchParams.get("table");
let table = null;
let revision;
let lastScene = "";
let lastDialogRender;
let latestRequest = 0;
let timeOffset = 0;
let busy = false;
let polling = false;
let pollTimer;
let noticeTimer;
let dialogMode;
let lobbyError = "";
let roomUnavailable = false;
let soundContext;
let soundOutput;
let soundClips;
let soundMuted = false;
let resyncSounds = true;
try {
  soundMuted = globalThis.localStorage?.getItem("poker-sound") === "off";
} catch {
  // Sound still works when browser storage is unavailable.
}

async function loadSound(cue) {
  try {
    const response = await fetch(`sounds/${cue}.wav`);
    if (response.ok) return await soundContext.decodeAudioData(await response.arrayBuffer());
  } catch {
    // A missing or unsupported clip should never interrupt the table.
  }
}

function unlockSounds() {
  if (soundMuted || !BrowserAudioContext) return;
  try {
    if (!soundContext) {
      soundContext = new BrowserAudioContext();
      soundOutput = soundContext.createGain();
      soundOutput.connect(soundContext.destination);
      soundClips = Object.fromEntries(soundFiles.map(cue => [cue, loadSound(cue)]));
    }
    if (soundContext.state !== "running") soundContext.resume().catch(() => {});
  } catch {
    // Browsers can restrict audio even after a gesture.
  }
}

function scheduleSound(cue, index) {
  if (soundMuted || document.hidden || soundContext?.state !== "running" || !soundClips?.[cue]) return;
  const expires = Date.now() + 600;
  soundClips[cue].then(buffer => {
    if (!buffer || soundMuted || document.hidden || Date.now() > expires) return;
    const source = soundContext.createBufferSource();
    source.buffer = buffer;
    source.connect(soundOutput);
    source.start(soundContext.currentTime + index * 0.10);
  }).catch(() => {});
}

function updateSoundToggle() {
  if (!soundToggle) return;
  const hidden = !table || !BrowserAudioContext;
  const label = soundMuted ? "Sound off" : "Sound on";
  if (soundToggle.hidden !== hidden) soundToggle.hidden = hidden;
  if (soundToggle.textContent !== label) {
    soundToggle.setAttribute("aria-pressed", String(!soundMuted));
    soundToggle.textContent = label;
  }
}

function toggleSounds() {
  soundMuted = !soundMuted;
  try {
    globalThis.localStorage?.setItem("poker-sound", soundMuted ? "off" : "on");
  } catch {
    // The current tab still remembers the choice.
  }
  if (!soundMuted) unlockSounds();
  if (soundOutput) soundOutput.gain.value = soundMuted ? 0 : 1;
  updateSoundToggle();
}

function tableSounds(previous, next) {
  if (!previous || !next || previous.id !== next.id) return [];
  const cues = [];
  const oldHand = previous.hand;
  const hand = next.hand;
  const latestResult = next.history?.[0];
  const result = !hand && latestResult?.number !== previous.history?.[0]?.number ? latestResult : null;
  const current = hand || result;
  if (current) {
    const sameHand = current.number === oldHand?.number && Boolean(oldHand);
    const before = sameHand ? oldHand.action_count ?? 0 : 0;
    const recent = hand?.recent_actions ?? [];
    const newActions = hand
      ? recent.slice(Math.max(0, recent.length - ((hand.action_count ?? 0) - before)))
      : (result.actions ?? []).slice(before);
    const showedBlinds = previous.offer?.pot > 0 && current.number === previous.count + 1;
    const latestAction = newActions.reverse().find(([, action]) =>
      actionSounds[action] && !(showedBlinds && (action === "small blind" || action === "big blind")));
    if (!sameHand) cues.push("deal");
    if (latestAction) cues.push(actionSounds[latestAction[1]]);
    if (sameHand && current.board.length > oldHand.board.length) cues.push("deal");
    if (result) cues.push("payout");
  }

  const newTurn = hand?.legal && (!oldHand?.legal || hand.number !== oldHand.number || hand.turn !== oldHand.turn);
  const newOffer = next.offer && next.offer.id !== previous.offer?.id;
  if (newOffer && next.offer.pot > 0) cues.push("chip");
  if (newTurn || (newOffer && next.offer.eligible === next.self?.seat)) cues.push("turn");
  return cues;
}

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

function dollars(cents) {
  return formatDollars.format((cents ?? 0) / 100);
}

function decimalAmount(cents) {
  return (cents / 100).toFixed(2);
}

function amountInCents(value) {
  if (typeof value !== "string" || !/^(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/.test(value)) return null;
  const [whole, fraction = ""] = value.split(".");
  return Number(whole) * 100 + Number(fraction.padEnd(2, "0"));
}

function dollarField(name, label, { id = name, min = 1, max = maxAmount, value } = {}) {
  return `<label for="${id}">${label}</label>
    <input id="${id}" name="${name}" type="number" inputmode="decimal" step="0.01" min="${decimalAmount(min)}"
      max="${decimalAmount(max)}"${value === undefined ? "" : ` value="${decimalAmount(value)}"`} required>`;
}

function showNotice(message) {
  clearTimeout(noticeTimer);
  const target = dialog.open ? document.querySelector("#dialog-notice") : notice;
  notice.hidden = true;
  target.textContent = message;
  target.hidden = false;
  noticeTimer = setTimeout(() => { target.hidden = true; }, 5500);
}

async function fetchJson(path, body, timeout = 5000) {
  const signal = AbortSignal.timeout(timeout);
  const response = await fetch(path, body ? {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body), signal,
  } : { signal });
  if (!response.ok) {
    const failure = await response.json().catch(() => null);
    const error = new Error(failure?.error || `Request failed (${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return response.json();
}

function adopt(result) {
  revision = result.revision;
  timeOffset = Date.now() - result.now * 1000;
  if (!result.unchanged) {
    const previous = table;
    const wasGuest = !previous?.self;
    table = result.table;
    if (!resyncSounds) tableSounds(previous, table).forEach(scheduleSound);
    updateSoundToggle();
    if (table?.self && tableId !== table.id) {
      tableId = table.id;
      invite = null;
      const url = new URL(location.href);
      url.search = "";
      url.searchParams.set("table", tableId);
      history.replaceState(null, "", url);
    }
    if (dialog.open && dialogMode === "seat" && wasGuest && table?.self && (table.request !== null || table.self.seat)) {
      dialog.close();
    }
    render(result.active);
    if (dialog.open && ["requests", "ledger", "log"].includes(dialogMode)) {
      renderLiveDialog();
    }
  }
  resyncSounds = false;
  setConnection(table ? "Connected" : "Ready");
  updateClock();
}

function setConnection(label, offline = false) {
  if (connection.textContent !== label) connection.textContent = label;
  connection.classList.toggle("offline", offline);
}

function canPoll() {
  return !document.hidden && !roomUnavailable && table?.status !== "ended";
}

async function refresh() {
  clearTimeout(pollTimer);
  if (busy || polling || !canPoll()) return;
  polling = true;
  const sequence = ++latestRequest;
  const query = new URLSearchParams();
  if (tableId) query.set("table", tableId);
  if (invite) query.set("invite", invite);
  if (revision) query.set("revision", revision);
  try {
    const result = await fetchJson("api/state?" + query);
    if (latestRequest === sequence) {
      lobbyError = "";
      adopt(result);
    }
  } catch (error) {
    if (latestRequest !== sequence) return;
    resyncSounds = true;
    roomUnavailable = error.status === 403 || error.status === 404;
    if (roomUnavailable || (!table && error.status)) {
      table = null;
      updateSoundToggle();
      lobbyError = error.message;
      if (dialog.open) dialog.close();
      render(false);
    } else if (!table && !app.children.length) {
      renderScene('<p class="empty-state">Connecting to the table…</p>');
    }
    setConnection(error.status ? "Unavailable" : "Reconnecting…", true);
  } finally {
    polling = false;
    if (canPoll()) pollTimer = setTimeout(refresh, 750);
  }
}

async function submit(path, body) {
  if (busy) return;
  busy = true;
  latestRequest += 1;
  try {
    const result = await fetchJson("api/" + path, body);
    const completedDialog = path === "join" ? "seat" : body.type;
    if (dialog.open && dialogMode === completedDialog && ["seat", "chips", "settings"].includes(completedDialog)) {
      dialog.close();
    }
    adopt(result);
  } catch (error) {
    if (!error.status || error.status >= 500) resyncSounds = true;
    showNotice(error.status ? error.message : "Connection interrupted. Checking the table state.");
  } finally {
    busy = false;
    refresh();
  }
}

function command(type, fields = {}) {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  const id = Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
  return submit("command", { type, table: table.id, id, ...fields });
}

function iconCard(card) {
  if (card === "?") return '<span class="card card-back" aria-label="Face-down card"><span>◆</span></span>';
  const rank = card[0] === "T" ? "10" : card[0];
  const suit = suits[card[1]];
  const color = ["d", "h"].includes(card[1]) ? " red-card" : "";
  return `<span class="card${color}" aria-label="${rank} ${suit}"><b>${rank}</b><span>${suit}</span></span>`;
}

function seatMarkup(position, visualPosition) {
  const player = table.players[position];
  if (!player) {
    const selectable = table.status !== "ended" && !table.self?.seat && table.request === null;
    return `<div class="seat seat-${visualPosition}" data-seat="${position}">${selectable
      ? `<button class="empty-seat" data-op="seat" data-seat="${position}" aria-label="Sit at seat ${position}"><span>+</span> Sit</button>`
      : `<span class="empty-seat vacant">Seat ${position}</span>`}</div>`;
  }
  const own = table.self?.seat === position;
  const straddleActor = table.offer?.eligible === position;
  const actor = table.hand?.actor === position || straddleActor;
  const dealer = (table.hand?.dealer ?? table.offer?.dealer) === position;
  const blind = table.offer?.small === position ? "SB" : table.offer?.big === position ? "BB" : "";
  const status = player.away ? "Sitting out" : player.folded ? "Folded" : "";
  return `<div class="seat seat-${visualPosition}" data-seat="${position}">
    <div class="player ${actor ? "actor" : ""} ${own ? "own-seat" : ""} ${player.folded ? "folded" : ""}">
      <span class="seat-name" title="${esc(player.name)}">${esc(player.name)}${own ? ' <small>YOU</small>' : ""}</span>
      <strong>${dollars(player.stack)}</strong>
      ${status ? `<small class="seat-status">${status}</small>` : ""}
      ${actor ? `<div class="seat-turn"><span>${straddleActor ? "Straddle" : "Acting"}</span><span id="seat-clock" role="timer"></span></div>` : ""}
      ${dealer ? '<span class="dealer" title="Dealer">D</span>' : ""}
    </div>
    ${player.cards.length ? `<div class="hole-cards">${player.cards.map(iconCard).join("")}</div>` : ""}
    ${player.bet ? `<span class="bet-marker">${blind ? `<span class="blind-label" title="${blind === "SB" ? "Small blind" : "Big blind"}">${blind}</span> ` : ""}${dollars(player.bet)}</span>` : ""}
  </div>`;
}

function renderScene(markup) {
  if (markup === lastScene) return;
  const oldBet = document.querySelector("#bet-amount");
  const oldTurn = oldBet?.form.dataset.turn;
  const oldValue = oldBet?.value;
  const betFocused = document.activeElement === oldBet;
  app.innerHTML = markup;
  lastScene = markup;
  const newBet = document.querySelector("#bet-amount");
  if (newBet && oldTurn === newBet.form.dataset.turn) {
    newBet.value = oldValue;
    if (betFocused) newBet.focus();
  }
}

function render(active) {
  if (!table) {
    renderScene(lobbyError ? `<section class="landing"><h1>Table unavailable</h1><p>${esc(lobbyError)}</p>
        <a class="button primary" href="./">Poker Room</a></section>` :
      `<section class="landing"><div class="room-symbol" aria-hidden="true">♠</div>
        <h1>${active ? "Open host controls" : "Start a private game"}</h1>
        <p>No-limit Texas Hold’em for 2–10 players.</p>
        <form id="host-form">
          ${active ? "" : '<label>Nickname<input name="name" maxlength="24" autocomplete="nickname" required></label>'}
          <label>Host key<input name="key" type="password" autocomplete="current-password" required></label>
          <button class="primary" type="submit">${active ? "Open table" : "Create table"}</button>
        </form></section>`);
    return;
  }
  const current = table.hand;
  const last = table.history[0];
  const result = !current && !table.offer ? last : null;
  const board = current?.board || result?.board || [];
  const requestCount = table.requests?.filter(request => !request.approved).length || 0;
  const stateLabel = table.status === "ended" ? "Session ended" :
    table.status === "paused" ? "Paused" :
    current ? streets[current.street] :
    table.offer ? "UTG straddle" :
    table.status === "lobby" ? "Waiting for players" :
    table.next ? "Between hands" : "Waiting for players";
  const pot = current?.pot ?? table.offer?.pot;
  const boardLabel = Number.isFinite(pot) ? `<span>Pot</span><strong>${dollars(pot)}</strong>` :
    result && table.status !== "ended" ?
      `<span>${Object.entries(result.payouts).map(([seat, amount]) =>
        `${esc(result.names[seat])} won ${dollars(amount)}`).join(" · ")}</span>` : "";
  const lobby = table.status === "lobby";
  const handNumber = table.offer ? table.count + 1 : table.count;
  const readyToStart = Object.values(table.players).filter(player => player.stack > 0 && !player.away).length >= 2;
  const firstSeat = table.self?.seat ?? 1;
  renderScene(`<section class="table-shell">
    <div class="room-bar">
      <div class="room-title"><h1>Texas Hold’em</h1><span>${dollars(table.settings.small)} / ${dollars(table.settings.big)} blinds</span></div>
      <nav class="tools" aria-label="Table tools">
        ${table.host && table.status !== "ended" ? `<button data-op="invite">Invite</button>
          <button data-op="requests">Requests${requestCount ? ` <b class="count">${requestCount}</b>` : ""}</button>
          <button data-op="settings">Settings</button>` : ""}
        <button data-op="log">Hand log</button>
        ${table.ledger ? '<button data-op="ledger">Ledger</button>' : ""}
      </nav>
    </div>
    <div class="table-area">
      <div class="felt">
        ${lobby ? `<div class="felt-inner table-lobby">
          <h2>${readyToStart ? "Table ready" : "Waiting for players"}</h2>
          ${table.host ? `<div class="lobby-actions">
            <button data-op="invite">Copy invite link</button>
            ${readyToStart ? '<button class="primary" data-op="start">Start game</button>' : ""}</div>` : ""}
        </div>` : `<div class="felt-inner">
          <div class="hand-label">${esc(stateLabel)}${handNumber ? ` · Hand ${handNumber}` : ""}</div>
          ${boardLabel ? `<div class="pot">${boardLabel}</div>` : ""}
          <div class="board" aria-label="Community cards">${Array.from({ length: 5 }, (_, index) =>
            board[index] ? iconCard(board[index]) : '<span class="card placeholder" aria-hidden="true"></span>').join("")}</div>
        </div>`}
      </div>
      ${Array.from({ length: seatCount }, (_, index) =>
        seatMarkup((firstSeat - 1 + index) % seatCount + 1, index + 1)).join("")}
    </div>
    <div class="controls">
      <div class="playing-controls">${playerControls()}</div>
      <div class="session-controls">${sessionControls()}</div>
    </div>
  </section>`);
}

function playerControls() {
  const hand = table.hand;
  if (table.status === "ended") return "<p>Session complete. Open the ledger for final results.</p>";
  const requestStatus = table.request === null ? "" :
    `<p role="status">${table.request ? "Approved. Waiting for the next hand." : "Waiting for host approval."}</p>`;
  if (table.offer) {
    if (table.offer.eligible === table.self?.seat) {
      return `<span class="turn-label">Your straddle option <span id="clock"></span></span>
        <button class="primary" data-op="straddle">Straddle ${dollars(table.offer.amount)}</button>
        <button data-op="pass">Pass</button>${requestStatus}`;
    }
    return `<p>${esc(table.players[table.offer.eligible]?.name || "Player")} has the UTG straddle option <span id="clock"></span></p>${requestStatus}`;
  }
  if (hand?.legal) {
    const { call, min, max, price } = hand.legal;
    const label = price ? "Raise to" : "Bet";
    return `<span class="turn-label">Your turn <span id="clock"></span></span>
      <button class="primary" data-op="${call ? "call" : "check"}">${call ? `Call ${dollars(call)}` : "Check"}</button>
      <button class="danger" data-op="fold">Fold</button>
      ${min !== null ? `<form id="bet-form" data-turn="${hand.number}:${hand.turn}">
        <span class="bet-input"><span class="bet-prefix" aria-hidden="true">$</span>${dollarField("amount", `${label} ($)`, { id: "bet-amount", min, max, value: min })}</span>
        <button type="submit" aria-label="Submit ${label.toLowerCase()} amount">${label}</button>
        ${min !== max ? '<button type="button" data-op="all-in">All-in</button>' : ""}
      </form>` : ""}${requestStatus}`;
  }
  if (hand) {
    return `<p>${esc(table.players[hand.actor]?.name || "Player")} is acting <span id="clock"></span></p>${requestStatus}`;
  }
  if (requestStatus) return requestStatus;
  if (!table.self?.seat) return "<p>Choose an open seat to join.</p>";
  if (table.status === "lobby") return "<p>Waiting for the host to start.</p>";
  return `<p>${table.self.stack ? "Waiting for the next hand." : "Out of chips. Request a rebuy to keep playing."}</p>`;
}

function sessionControls() {
  if (table.status === "ended") {
    return table.host ? '<a class="button" href="./">New session</a>' : "";
  }
  let controls = "";
  if (table.request === false) controls += '<button data-op="cancel">Cancel request</button>';
  if (table.self?.seat) {
    if (table.settings.rebuy && table.request === null && !table.self.leave) {
      controls += `<button data-op="chips">${table.self.stack ? "Add chips" : "Rebuy"}</button>`;
    }
    const away = table.self.pending_away ?? table.self.away;
    controls += `<button data-op="away">${away ? "Return" : "Sit out"}</button>
      <button data-op="leave-confirm" ${table.self.leave ? "disabled" : ""}>${table.self.leave ? "Leaving after hand" : "Leave seat"}</button>`;
  }
  if (table.host) {
    if (table.status === "running") controls += `<button data-op="pause" ${table.pause || table.end ? "disabled" : ""}>${table.pause ? "Pauses after hand" : "Pause"}</button>`;
    if (table.status === "paused") controls += '<button class="primary" data-op="resume">Resume</button>';
    controls += `<button class="danger" data-op="end-confirm" ${table.end ? "disabled" : ""}>${table.end ? "Ends after hand" : "End session"}</button>`;
  }
  return controls;
}

function updateClock() {
  if (document.hidden) return;
  const deadline = table?.hand?.deadline ?? table?.offer?.deadline;
  const remaining = Number.isFinite(deadline) ? Math.max(0, Math.ceil((deadline * 1000 + timeOffset - Date.now()) / 1000)) : null;
  const value = remaining === null ? "" : `${remaining}s`;
  for (const selector of ["#clock", "#seat-clock"]) {
    const clock = document.querySelector(selector);
    if (clock && clock.textContent !== value) clock.textContent = value;
  }
}

function openDialog(mode, title, body = "") {
  dialogMode = mode;
  document.querySelector("#dialog-notice").hidden = true;
  document.querySelector("#dialog-title").textContent = title;
  document.querySelector("#dialog-body").innerHTML = body;
  lastDialogRender = undefined;
  if (["requests", "ledger", "log"].includes(mode)) renderLiveDialog();
  if (!dialog.open) dialog.showModal();
}

async function copyInvite() {
  const url = new URL("./", location.href);
  url.searchParams.set("invite", table.invite);
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(url.href);
      showNotice("Invite link copied.");
      return;
    } catch {
      // The browser may require a manual copy outside a secure context.
    }
  }
  openDialog("invite", "Copy invite link", `<label>Private link<input id="invite-url" readonly value="${esc(url.href)}"></label>`);
  document.querySelector("#invite-url").select();
}

function renderLiveDialog() {
  const data = dialogMode === "ledger" ? [Boolean(table.hand), table.ledger] :
    dialogMode === "requests" ? table.requests : table.history;
  const key = JSON.stringify(data);
  if (key === lastDialogRender) return;
  lastDialogRender = key;
  const body = document.querySelector("#dialog-body");
  const expanded = new Set(Array.from(body.querySelectorAll("details[open]"), el => el.dataset.row));
  let markup = "";
  if (dialogMode === "requests") {
    markup = table.requests.map(request => `<div class="request-row"><div>
      <b>${esc(request.name)}</b><span>${esc(request.kind)} · ${dollars(request.amount)}${request.seat ? ` · Seat ${request.seat}` : ""}</span>
    </div><div>${request.approved ? "Queued" : `<button class="primary" data-op="approve" data-id="${esc(request.id)}">Approve</button>
      <button data-op="deny" data-id="${esc(request.id)}">Decline</button>`}</div></div>`).join("") || "<p>No pending requests.</p>";
  } else if (dialogMode === "ledger") {
    markup = `<p class="muted">${table.hand ? "Net as of the last settled hand." : "Totals for this session."} Select a player for chip transactions.</p>
      ${table.ledger.map((row, index) => `<details data-row="${index}" ${expanded.has(String(index)) ? "open" : ""}>
        <summary><b>${esc(row.name)}</b><span class="${row.net >= 0 ? "positive" : "negative"}">${row.net > 0 ? "+" : ""}${dollars(row.net)} net</span></summary>
        <p>Buy-ins ${dollars(row.in)} · Cash-outs ${dollars(row.out)} · Stack ${dollars(row.stack)}</p>
        <div class="scroll">
          <table><thead><tr><th>Time</th><th>Transaction</th><th>Amount</th><th>Total in</th><th>Total out</th></tr></thead>
          <tbody>${row.entries.map(entry => `<tr><td>${formatTime.format(entry.time * 1000)}</td><td>${esc(entry.kind)}</td>
            <td>${dollars(entry.amount)}</td><td>${dollars(entry.in)}</td><td>${dollars(entry.out)}</td></tr>`).join("")}</tbody>
          </table>
        </div>
      </details>`).join("") || "<p>No chip transactions yet.</p>"}`;
  } else if (dialogMode === "log") {
    markup = table.history.map(hand => `<details data-row="${hand.number}" ${expanded.has(String(hand.number)) ? "open" : ""}>
      <summary><b>Hand ${hand.number}</b><span>${Object.entries(hand.payouts).map(([seat, amount]) =>
        `${esc(hand.names[seat])} +${dollars(amount)}`).join(" · ")}</span></summary>
      <div class="log-board">${hand.board.map(iconCard).join("")}</div>
      <ol>${hand.actions.map(([seat, action, amount]) =>
        `<li>${seat ? esc(hand.names[seat]) + " · " : ""}${esc(action)}${amount ? ` ${dollars(amount)}` : ""}</li>`).join("")}</ol>
    </details>`).join("") || "<p>Completed hands will appear here.</p>";
  }
  body.innerHTML = markup;
}

function renderSettings() {
  const settings = table.settings;
  return `<form id="settings-form">
    <div class="two-column">
      <div class="field">${dollarField("small", "Small blind ($)", { value: settings.small })}</div>
      <div class="field">${dollarField("big", "Big blind ($)", { value: settings.big })}</div>
    </div>
    <label>Action timer (seconds)<input name="turn_seconds" type="number" inputmode="numeric" min="1" max="${maxTurnSeconds}" step="1" value="${esc(settings.turn_seconds ?? defaultTurnSeconds)}" required>
      <small>Per betting decision. Changes apply next hand.</small></label>
    <label class="checkbox"><input name="straddle_on" type="checkbox" ${settings.straddle_on ? "checked" : ""}> Allow UTG straddle</label>
    <label>Straddle multiplier (× big blind)<input name="straddle" type="number" inputmode="decimal" min="2" step="any" value="${esc(settings.straddle)}" required></label>
    <label class="checkbox"><input name="rebuy" type="checkbox" ${settings.rebuy ? "checked" : ""}> Allow rebuys and top-ups</label>
    <button class="primary" type="submit">Save settings</button>
  </form>`;
}

document.addEventListener("click", event => {
  const button = event.target.closest("button[data-op]");
  if (button?.dataset.op === "sound") return toggleSounds();
  unlockSounds();
  if (!button) return;
  const op = button.dataset.op;
  if (op === "close") return dialog.close();
  if (!table) return;
  if (op === "seat") {
    openDialog("seat", `Take seat ${button.dataset.seat}`, `<form id="seat-form" data-seat="${button.dataset.seat}">
      ${table.self ? "" : '<label>Nickname<input name="name" maxlength="24" autocomplete="nickname" required></label>'}
      <div class="field">${dollarField("amount", "Buy-in ($)", { value: defaultBuyIn })}</div>
      <button class="primary" type="submit">${table.host ? "Take seat" : "Request seat"}</button></form>`);
  } else if (op === "invite") {
    return copyInvite();
  } else if (op === "settings") {
    openDialog("settings", "Table settings", renderSettings());
  } else if (op === "requests") {
    openDialog("requests", "Player requests");
  } else if (op === "ledger") {
    openDialog("ledger", "Session ledger");
  } else if (op === "log") {
    openDialog("log", "Recent hands");
  } else if (op === "chips") {
    openDialog("chips", table.self.stack ? "Add chips" : "Rebuy", `<form id="chips-form">
      <div class="field">${dollarField("amount", "Amount ($)")}</div>
      <button class="primary" type="submit">Submit chip request</button></form>`);
  } else if (op === "leave-confirm" || op === "end-confirm") {
    const ending = op === "end-confirm";
    openDialog("confirm", ending ? "End this session?" : "Leave your seat?",
      `<p>${ending ? "The session ends after the current hand and the remaining stacks move to the ledger." :
        "Your stack moves to the ledger after the current hand."}</p>
      <button class="danger" data-op="${ending ? "end" : "leave"}">${ending ? "End session" : "Leave seat"}</button>`);
  } else if (op === "approve" || op === "deny") {
    command("review", { request: button.dataset.id, approve: op === "approve" });
  } else if (op === "straddle" || op === "pass") {
    command("straddle", { accept: op === "straddle", number: table.count + 1, offer: table.offer.id });
  } else if (["call", "check", "fold", "all-in"].includes(op)) {
    const allIn = op === "all-in";
    command("act", { action: allIn ? "raise" : op, amount: allIn ? table.hand.legal.max : null,
      number: table.hand.number, turn: table.hand.turn });
  } else {
    if (dialogMode === "confirm" && dialog.open) dialog.close();
    command(op);
  }
});

document.addEventListener("submit", event => {
  const form = event.target;
  event.preventDefault();
  const data = new FormData(form);
  const amount = amountInCents(data.get("amount"));
  if (data.has("amount") && amount === null) {
    showNotice("Enter an amount with up to two decimal places.");
    return;
  }
  if (form.id === "host-form") submit("host", Object.fromEntries(data));
  if (form.id === "seat-form") {
    const seat = Number(form.dataset.seat);
    if (table.self) command("seat", { amount, seat });
    else submit("join", { invite, name: data.get("name"), amount, seat });
  }
  if (form.id === "chips-form") command("chips", { amount });
  if (form.id === "bet-form") command("act", { action: "raise", amount,
    number: table.hand.number, turn: table.hand.turn });
  if (form.id === "settings-form") {
    const small = amountInCents(data.get("small"));
    const big = amountInCents(data.get("big"));
    const turnSeconds = Number(data.get("turn_seconds"));
    if (small === null || big === null) {
      showNotice("Enter blinds with up to two decimal places.");
      return;
    }
    if (!Number.isInteger(turnSeconds) || turnSeconds < 1 || turnSeconds > maxTurnSeconds) {
      showNotice(`Enter an action timer from 1 to ${maxTurnSeconds} seconds.`);
      return;
    }
    command("settings", { small, big, straddle: data.get("straddle"), straddle_on: data.has("straddle_on"),
      rebuy: data.has("rebuy"), turn_seconds: turnSeconds });
  }
});

document.addEventListener("keydown", unlockSounds);
document.addEventListener("visibilitychange", () => {
  resyncSounds = true;
  return refresh();
});
refresh();
setInterval(updateClock, 150);
