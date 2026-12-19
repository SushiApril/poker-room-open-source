const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const appSource = readFileSync(path.join(__dirname, "static/app.js"), "utf8");

function createElement() {
  return {
    open: false,
    children: [],
    htmlWrites: 0,
    attributes: {},
    classList: { toggle() {} },
    setAttribute(name, value) { this.attributes[name] = value; },
    querySelectorAll() { return []; },
    showModal() { this.open = true; },
    close() { this.open = false; },
    set innerHTML(value) {
      this.markup = value;
      this.htmlWrites += 1;
    },
    get innerHTML() { return this.markup; },
  };
}

function browser({ audio = false } = {}) {
  const elements = Object.fromEntries([
    "#app", "#dialog", "#notice", "#connection", "#dialog-body", "#dialog-notice", "#dialog-title",
    "#sound-toggle", "#clock", "#seat-clock",
  ].map(id => [id, createElement()]));
  const listeners = {};
  const document = {
    hidden: true,
    querySelector(selector) { return elements[selector] ?? null; },
    addEventListener(event, listener) { listeners[event] = listener; },
  };
  const requests = [];
  const replies = [];
  const sounds = [];
  const storage = new Map();
  class MockAudioContext {
    state = "suspended";
    currentTime = 0;
    async resume() { this.state = "running"; }
    async decodeAudioData(buffer) { return buffer; }
    createGain() { return { gain: { value: 1 }, connect() {} }; }
    createBufferSource() {
      return { connect() {}, start() { sounds.push(this.buffer); } };
    }
  }
  const context = vm.createContext({
    document,
    location: { href: "http://192.0.2.1/poker/?invite=test" },
    history: { replaceState() {} },
    URL,
    URLSearchParams,
    AbortSignal,
    FormData: class extends Map {
      constructor(form) { super(Object.entries(form.fields)); }
    },
    crypto: { getRandomValues(bytes) { return bytes.fill(171); } },
    setTimeout() {},
    clearTimeout() {},
    setInterval() {},
    ...(audio ? { AudioContext: MockAudioContext, localStorage: {
      getItem(key) { return storage.get(key); }, setItem(key, value) { storage.set(key, value); },
    } } : {}),
    async fetch(request, options) {
      if (request.startsWith("sounds/")) return { ok: true, async arrayBuffer() { return request; } };
      requests.push({ request, options });
      const [status, result] = replies.shift();
      return { ok: status === 200, status, async json() {
        if (result instanceof Error) throw result;
        return result;
      } };
    },
  });
  vm.runInContext(appSource, context);
  return {
    elements, document, listeners, replies, requests, sounds, storage,
    run(code) { return vm.runInContext(code, context); },
  };
}

function view({ table = {}, revision = "first-state" } = {}) {
  return {
    table: {
      id: "table-one", status: "running", host: false, self: null, request: null, count: 1,
      history: [], settings: { small: 10, big: 20 },
      hand: { street: 0, actor: 2, board: [], pot: 30 },
      players: { 2: { name: "Host", stack: 2000, cards: [] } },
      ...table,
    },
    now: 123,
    revision,
  };
}

function renderedSeat(markup, visualPosition) {
  const content = markup.split(`<div class="seat seat-${visualPosition}" `)[1] ?? "";
  return content.split(/<div class="(?:seat seat-|controls")/, 1)[0];
}

test("polls on visibility, reuses revisions, and stops after an expired invite", async () => {
  const page = browser();
  const { elements, document, listeners, replies, requests } = page;
  assert.equal(requests.length, 0);

  document.hidden = false;
  replies.push([200, view()]);
  await listeners.visibilitychange();
  assert.ok(requests[0].request.includes("invite=test"));
  assert.match(elements["#app"].innerHTML, /Texas Hold’em/);

  replies.push([200, { unchanged: true, now: 124, revision: "first-state" }]);
  await page.run("refresh()");
  assert.ok(requests[1].request.includes("revision=first-state"));
  assert.equal(elements["#app"].htmlWrites, 1);
  assert.equal(page.run("table.id"), "table-one");

  replies.push([404, { error: "This invite is invalid or the session has ended." }]);
  await page.run("refresh()");
  assert.match(elements["#app"].innerHTML, /Table unavailable/);
  assert.doesNotMatch(elements["#app"].innerHTML, /data-op="seat"/);
  await page.run("refresh()");
  assert.equal(requests.length, 3);
});

test("shows request progress during an active hand and preserves unchanged controls", async () => {
  const page = browser();
  page.document.hidden = false;
  page.replies.push([200, view({ table: { request: false } })]);
  await page.run("refresh()");
  const app = page.elements["#app"];
  assert.match(app.innerHTML, /Host is acting/);
  assert.match(app.innerHTML, /Waiting for host approval/);

  page.replies.push([200, view({ table: { request: false, ledger: null }, revision: "unseen-change" })]);
  await page.run("refresh()");
  assert.equal(app.htmlWrites, 1);

  page.replies.push([200, view({ table: { request: true }, revision: "approved" })]);
  await page.run("refresh()");
  assert.match(app.innerHTML, /Approved. Waiting for the next hand/);
});

test("highlights only the acting seat and updates the countdown for all viewers", async () => {
  const page = browser();
  page.document.hidden = false;
  const players = {
    1: { name: "Guest", stack: 2000, cards: [] },
    2: { name: "Host", stack: 2000, cards: [] },
  };
  const hand = { street: 0, actor: 2, board: [], pot: 30, deadline: 153 };
  page.replies.push([200, view({ table: { players, hand } })]);
  await page.run("refresh()");
  let markup = page.elements["#app"].innerHTML;
  assert.match(markup, /seat-2" data-seat="2">\s*<div class="player actor\b/);
  assert.doesNotMatch(markup, /seat-1" data-seat="1">\s*<div class="player actor\b/);
  assert.match(markup, /class="seat-turn"><span>Acting<\/span><span id="seat-clock" role="timer"/);
  assert.equal(page.elements["#seat-clock"].textContent, "30s");
  assert.equal(page.elements["#clock"].textContent, "30s");

  page.run("timeOffset = Date.now() - 141_000; updateClock()");
  assert.equal(page.elements["#seat-clock"].textContent, "12s");
  assert.equal(page.elements["#clock"].textContent, "12s");

  page.replies.push([200, view({ table: { players, hand: { ...hand, actor: 1, deadline: 168 } } })]);
  await page.run("refresh()");
  markup = page.elements["#app"].innerHTML;
  assert.match(markup, /seat-1" data-seat="1">\s*<div class="player actor\b/);
  assert.doesNotMatch(markup, /seat-2" data-seat="2">\s*<div class="player actor\b/);
  assert.equal(page.elements["#seat-clock"].textContent, "45s");
});

test("seated viewers use the bottom position and the table wraps in seat order", async () => {
  const players = {
    1: { name: "First", stack: 2000, cards: ["?", "?"] },
    7: { name: "Middle", stack: 2000, cards: ["?", "?"] },
    10: { name: "Last", stack: 2000, cards: ["?", "?"] },
  };
  const hand = { number: 1, street: 0, actor: 1, dealer: 10, board: [], pot: 30 };
  const seatOrder = markup => [...markup.matchAll(/class="seat seat-(\d+)" data-seat="(\d+)"/g)]
    .map(([, visualPosition, seat], index) => {
      assert.equal(Number(visualPosition), index + 1);
      return Number(seat);
    });
  async function load(self, visiblePlayers = players) {
    const page = browser();
    page.document.hidden = false;
    page.replies.push([200, view({ table: { self, players: visiblePlayers, hand } })]);
    await page.run("refresh()");
    return page.elements["#app"].innerHTML;
  }

  const observer = await load(null);
  assert.deepEqual(seatOrder(observer), [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]);
  assert.match(observer, /seat-2" data-seat="2"><button[^>]+data-op="seat" data-seat="2"/);
  assert.doesNotMatch(observer, /own-seat|aria-label="A ♠"/);

  const middle = await load({ seat: 7 }, { ...players, 7: { ...players[7], cards: ["As", "Kh"] } });
  assert.deepEqual(seatOrder(middle), [7, 8, 9, 10, 1, 2, 3, 4, 5, 6]);
  assert.match(middle, /seat-1" data-seat="7">\s*<div class="player\s+own-seat/);
  assert.match(renderedSeat(middle, 1), /aria-label="A ♠"/);
  assert.match(middle, /seat-5" data-seat="1">\s*<div class="player actor\b/);
  assert.match(renderedSeat(middle, 4), /class="dealer"/);
  assert.equal([...middle.matchAll(/aria-label="Face-down card"/g)].length, 4);
  assert.doesNotMatch(middle, /data-op="seat"/);

  const last = await load({ seat: 10 });
  assert.deepEqual(seatOrder(last), [10, 1, 2, 3, 4, 5, 6, 7, 8, 9]);
  assert.match(last, /seat-1" data-seat="10">\s*<div class="player\s+own-seat/);
  assert.match(last, /seat-2" data-seat="1">\s*<div class="player actor\b/);
});

test("shows both blinds and the UTG decision to everyone, with controls only for UTG", async () => {
  const page = browser();
  page.document.hidden = false;
  const players = {
    1: { name: "Small", stack: 1990, bet: 10, cards: [] },
    2: { name: "Big", stack: 1980, bet: 20, cards: [] },
    3: { name: "Guest <3", stack: 2000, cards: [] },
  };
  const offer = { id: "next-hand", small: 1, big: 2, dealer: 3, eligible: 3, pot: 30, amount: 40, deadline: 128 };
  const predeal = { count: 0, hand: null, offer, players };
  page.replies.push([200, view({ table: predeal })]);
  await page.run("refresh()");
  let markup = page.elements["#app"].innerHTML;
  assert.match(markup, /UTG straddle · Hand 1/);
  assert.match(markup, /<span>Pot<\/span><strong>\$0\.30<\/strong>/);
  assert.match(markup, /title="Small blind">SB<\/span> \$0\.10/);
  assert.match(markup, /title="Big blind">BB<\/span> \$0\.20/);
  assert.match(markup, /seat-3" data-seat="3">\s*<div class="player actor\b/);
  assert.match(markup, /<div class="seat-turn"><span>Straddle<\/span>/);
  assert.match(markup, /Guest &lt;3 has the UTG straddle option/);
  assert.doesNotMatch(markup, /data-op="(?:straddle|pass)"|class="hole-cards"/);
  assert.equal(page.elements["#seat-clock"].textContent, "5s");
  assert.equal(page.elements["#clock"].textContent, "5s");

  page.replies.push([200, view({ table: { ...predeal, self: { seat: 3 } } })]);
  await page.run("refresh()");
  markup = page.elements["#app"].innerHTML;
  assert.match(markup, /seat-1" data-seat="3">\s*<div class="player actor own-seat\b/);
  assert.match(renderedSeat(markup, 9), /title="Small blind">SB<\/span> \$0\.10/);
  assert.match(renderedSeat(markup, 10), /title="Big blind">BB<\/span> \$0\.20/);
  assert.match(markup, /data-op="straddle">Straddle \$0\.40/);
  assert.match(markup, /data-op="pass">Pass/);

  const hand = { number: 1, street: 0, actor: 1, board: [], pot: 70, deadline: 153 };
  page.replies.push([200, view({ table: { players, hand, self: { seat: 3 } } })]);
  await page.run("refresh()");
  markup = page.elements["#app"].innerHTML;
  assert.match(markup, /seat-9" data-seat="1">\s*<div class="player actor\b/);
  assert.doesNotMatch(markup, /seat-1" data-seat="3">\s*<div class="player actor\b|data-op="straddle"/);
  assert.equal(page.elements["#seat-clock"].textContent, "30s");
});

test("sounds each predeal blind preview once and still sounds an accepted straddle", () => {
  const page = browser();
  const offer = { id: "next-hand", eligible: 3, pot: 30 };
  const waiting = { id: "table-one", count: 0, self: { seat: 3 } };
  const offered = { ...waiting, offer };
  const preflop = {
    number: 1, board: [], action_count: 2, recent_actions: [[1, "small blind", 10], [2, "big blind", 20]],
  };
  const accepted = { ...preflop, action_count: 3, recent_actions: [[2, "big blind", 20], [3, "straddle", 40]] };
  const cues = (previous, next) => page.run(`tableSounds(${JSON.stringify(previous)}, ${JSON.stringify(next)}).join(",")`);
  assert.equal(cues(waiting, offered), "chip,turn");
  assert.equal(cues(offered, offered), "");
  assert.equal(cues(offered, { ...waiting, count: 1, hand: preflop }), "deal");
  assert.equal(cues(offered, { ...waiting, count: 1, hand: accepted }), "deal,chip");
  assert.equal(cues({ ...offered, offer: { id: "legacy", eligible: 3 } }, { ...waiting, count: 1, hand: preflop }), "deal,chip");
});

test("host sees the default timer and can save a new duration", async () => {
  const page = browser();
  page.document.hidden = false;
  const host = view({ table: { host: true } });
  page.replies.push([200, host]);
  await page.run("refresh()");
  page.run('openDialog("settings", "Table settings", renderSettings())');
  assert.match(page.elements["#dialog-body"].innerHTML, /name="turn_seconds"[^>]*value="30"/);
  const fields = { small: "0.10", big: "0.20", straddle: "2", turn_seconds: "45" };
  const saved = view({ table: { host: true, settings: { ...host.table.settings, turn_seconds: 45 } } });
  page.replies.push([200, saved], [200, saved]);
  page.listeners.submit({ preventDefault() {}, target: { id: "settings-form", fields } });
  const body = JSON.parse(page.requests[1].options.body);
  assert.equal(body.type, "settings");
  assert.equal(body.turn_seconds, 45);
  await new Promise(resolve => setImmediate(resolve));
  assert.match(page.run("renderSettings()"), /name="turn_seconds"[^>]*value="45"/);
});

function actingPlayer(legal) {
  return view({ table: {
    self: { seat: 2, stack: 1999 },
    count: 7,
    players: { 2: { name: "Host", stack: 1999, cards: ["Ac", "Kd"] } },
    hand: { number: 7, turn: 11, street: 1, actor: 2, board: ["6s", "8c", "Th"], pot: 60, legal },
  } });
}

test("a short stack can call its remaining cents and sees no unavailable raise controls", async () => {
  const page = browser();
  page.document.hidden = false;
  const state = actingPlayer({ call: 7, min: null, max: null, price: 200 });
  page.replies.push([200, state], [200, state], [200, state]);
  await page.run("refresh()");
  const markup = page.elements["#app"].innerHTML;
  assert.match(markup, /data-op="call">Call \$0\.07/);
  assert.doesNotMatch(markup, /data-op="(?:check|all-in)"|id="bet-form"/);
  page.listeners.click({ target: { closest() { return { dataset: { op: "call" } }; } } });
  const { action, amount, number, turn } = JSON.parse(page.requests[1].options.body);
  assert.deepEqual({ action, amount, number, turn }, { action: "call", amount: null, number: 7, turn: 11 });
  await new Promise(resolve => setImmediate(resolve));
});

test("all-in sends the authoritative raise-to maximum, including chips already committed", async () => {
  const page = browser();
  page.document.hidden = false;
  const state = actingPlayer({ call: 40, min: 100, max: 2029, price: 70 });
  page.replies.push([200, state], [200, state], [200, state]);
  await page.run("refresh()");
  assert.match(page.elements["#app"].innerHTML, /id="bet-amount"[^>]*max="20\.29"/);
  page.listeners.click({ target: { closest() { return { dataset: { op: "all-in" } }; } } });
  const { action, amount, number, turn } = JSON.parse(page.requests[1].options.body);
  assert.deepEqual({ action, amount, number, turn }, { action: "raise", amount: 2029, number: 7, turn: 11 });
  await new Promise(resolve => setImmediate(resolve));
});

test("a custom wager rejects fractional cents and submits valid dollars as integer cents", async () => {
  const page = browser();
  page.document.hidden = false;
  const state = actingPlayer({ call: 0, min: 20, max: 1999, price: 0 });
  page.replies.push([200, state], [200, state], [200, state]);
  await page.run("refresh()");
  const submit = amount => page.listeners.submit({ preventDefault() {}, target: { id: "bet-form", fields: { amount } } });
  submit("0.291");
  assert.equal(page.requests.length, 1);
  assert.match(page.elements["#notice"].textContent, /two decimal places/);
  submit("0.29");
  const { action, amount } = JSON.parse(page.requests[1].options.body);
  assert.deepEqual({ action, amount }, { action: "raise", amount: 29 });
  await new Promise(resolve => setImmediate(resolve));
});

test("straddle and pass each send the upcoming hand number and exact offer ID", async () => {
  for (const op of ["straddle", "pass"]) {
    const page = browser();
    page.document.hidden = false;
    const state = view({ table: {
      self: { seat: 2, stack: 2000 }, count: 4, hand: null,
      offer: { id: "hand-five-offer", eligible: 2, amount: 40, deadline: 128 },
    } });
    page.replies.push([200, state], [200, state], [200, state]);
    await page.run("refresh()");
    page.listeners.click({ target: { closest() { return { dataset: { op } }; } } });
    const { type, accept, number, offer } = JSON.parse(page.requests[1].options.body);
    assert.deepEqual({ type, accept, number, offer },
      { type: "straddle", accept: op === "straddle", number: 5, offer: "hand-five-offer" });
    await new Promise(resolve => setImmediate(resolve));
  }
});

test("sends commands where the browser provides random bytes without randomUUID", async () => {
  const page = browser();
  page.document.hidden = false;
  page.replies.push([200, view()], [200, view()], [200, view()]);
  await page.run("refresh()");
  await page.run('command("cancel")');
  const body = JSON.parse(page.requests[1].options.body);
  assert.equal(body.type, "cancel");
  assert.match(body.id, /^[a-f0-9]{32}$/);
});

test("does not poll an archived session", async () => {
  const page = browser();
  page.document.hidden = false;
  page.replies.push([200, view({ table: { status: "ended", hand: null } })]);
  await page.run("refresh()");
  assert.match(page.elements["#app"].innerHTML, /Session ended/);
  await page.run("refresh()");
  assert.equal(page.requests.length, 1);
});

test("does not rebuild an open ledger for an unrelated turn", async () => {
  const page = browser();
  page.document.hidden = false;
  const ledger = [{ name: "Host", in: 2000, out: 0, stack: 2000, net: 0, entries: [] }];
  page.replies.push([200, view({ table: { ledger } })]);
  await page.run("refresh()");
  page.run('openDialog("ledger", "Session ledger")');
  const body = page.elements["#dialog-body"];
  const writesAfterOpening = body.htmlWrites;
  assert.match(body.innerHTML, /Buy-ins \$20\.00/);

  const hand = { street: 1, actor: 2, board: ["Ac", "7h", "Td"], pot: 130 };
  page.replies.push([200, view({ table: { ledger, hand }, revision: "new-turn" })]);
  await page.run("refresh()");
  assert.equal(body.htmlWrites, writesAfterOpening);

  page.replies.push([404, new SyntaxError("Non-JSON proxy error")]);
  await page.run("refresh()");
  assert.equal(page.elements["#dialog"].open, false);
  assert.match(page.elements["#app"].innerHTML, /Table unavailable/);
});

test("sounds follow new actions, stay quiet after reconnect, and remember mute", async () => {
  const page = browser({ audio: true });
  page.document.hidden = false;
  page.listeners.keydown();
  const seated = hand => view({ table: { self: { seat: 2 }, hand } });
  const started = {
    number: 1, turn: 1, street: 0, actor: 1, board: [], pot: 30, action_count: 2,
    recent_actions: [[1, "small blind", 10], [2, "big blind", 20]],
  };
  page.replies.push([200, seated(started)]);
  await page.run("refresh()");
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(page.sounds, []);
  assert.equal(page.elements["#sound-toggle"].hidden, false);

  const yourTurn = {
    ...started, turn: 2, actor: 2, action_count: 3, pot: 40,
    legal: {call: 0, min: 40, max: 2000, price: 20},
    recent_actions: [[2, "big blind", 20], [1, "call", 10]],
  };
  page.replies.push([200, seated(yourTurn)], [200, { unchanged: true, now: 124 }]);
  await page.run("refresh()");
  await page.run("refresh()");
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(page.sounds, ["sounds/chip.wav", "sounds/turn.wav"]);

  const flop = {
    ...started, turn: 3, street: 1, action_count: 5, board: ["Ac", "7h", "Td"],
    recent_actions: [[2, "check", 0], [null, "flop", null]],
  };
  page.replies.push([503, { error: "Temporarily unavailable" }], [200, seated(flop)]);
  await page.run("refresh()");
  await page.run("refresh()");
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(page.sounds.length, 2);

  page.listeners.click({ target: { closest: () => ({ dataset: { op: "sound" } }) } });
  assert.equal(page.storage.get("poker-sound"), "off");
  assert.equal(page.elements["#sound-toggle"].attributes["aria-pressed"], "false");
  const turn = { ...flop, turn: 4, street: 2, action_count: 8, board: [...flop.board, "As"] };
  page.replies.push([200, seated(turn)]);
  await page.run("refresh()");
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(page.sounds.length, 2);
});
