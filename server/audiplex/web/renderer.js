// #7650 "This browser": the /web tab can be the speaker.
//
// Choosing "This browser" in Play on makes this tab a playback-bus renderer,
// the same protocol the Solace tray client speaks (windows_client bus.py): it
// long-polls GET /api/playback/command/next with its own device id, acks every
// command, and posts its state. Music only in this phase: DJ talk-over clips,
// beds and the sleep fade are acked "unknown_type" (#8291: audiobooks play here, see books.js), so the tray
// client stays for those.
//
// It never takes over on its own: the tab joins the bus only when Todd picks it,
// or after a reload when the server still has this very tab as the speaker.
// Each tab gets its own id (sessionStorage), so two open tabs never fight.
//
// #2021 "Name this computer": a tab on a computer Todd has named (say "Athena",
// kept in localStorage) is that computer's speaker. It takes the stable id
// web-<name>, shows up in dj_devices under the name, and joins the bus IDLE on
// every load, so the agents can dj_transfer("Athena") to it. Idle is safe: the
// bus only sends to the active device. After a hand-off away it stays on the
// bus, idle, instead of leaving. A second tab with the same name keeps a
// per-tab id and does not join on its own.
"use strict";

const RD_KEY = "audiplex.renderer";
const RD_NAME_KEY = "audiplex.renderer.name";  // #2021 this computer's name (localStorage)
const RD_NAME_OPTION = "__rd_name__";             // #2021 the Play on entry that names it
const RD_STATE_CHANGING = new Set([
  "play_now", "queue", "play_next", "replace_upcoming", "activate", "reorder",
  "skip", "previous", "pause", "resume", "seek", "volume",
  "play_book",  // #8291
]);
const RD_LATER = "the browser player does music and audiobooks only for now; the Solace tray player does this (#7650, #8291)";
const RD_TIP = "Plays music right here in this tab, on this computer's speakers. " +
  "It stops when you close the tab. Audiobooks play here from the Books tab (#8154). Not here yet: DJ talk-over " +
  "and beds, the sleep fade, and ducking under Talk (Pantheon can still pause it). The Solace tray player does those.";

const RD = {
  id: null,
  name: null,
  running: false,  // polling the bus
  active: false,   // #2021 the server has this tab as the speaker
  named: false,    // #2021 this tab is the named computer's speaker
  run: 0,          // bumps on every start/stop so an old poll loop exits
  queue: [],       // [{id, title, artist}]
  index: -1,
  ended: false,
  playing: false,  // what we mean to be doing; the audio element can lag it
  needsClick: false,
  trouble: null,   // why a start during the command being handled made no sound
  volume: 1,
  gen: 0,          // bumps on every track start so a slow download can't land late
  blobs: new Map(), // track id -> {promise, url}
  audio: null,
  loaded: null,    // the queue item whose blob is in the audio element
  done: new Map(), // command id -> [status, detail], for redeliveries (oldest first)
  abort: null,     // the in-flight poll, so leaving the bus hangs it up
  idCheck: null,   // resolves once no other tab claims this id
  lastSig: "",
  lastPost: 0,
  timer: null,
  program: null,   // #8291 "book" or "music": what the tab last started, so bus commands and reports follow it
  bookClaimAt: 0,  // #8291 a Play press on a book here: a handoff activate arriving soon after must not replace the book
  leaving: false,  // #8291 a deactivate is saving the book's place; a Play press now would play off the bus
};

// #8291 the book player in books.js is what this tab is doing.
const rdBookOn = () => RD.program === "book" && typeof BK !== "undefined" && Boolean(BK.book);

function rdSlug(name) {
  return String(name).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40);
}

function rdSavedName() {
  let n = "";
  try { n = localStorage.getItem(RD_NAME_KEY) || ""; } catch { /* storage blocked */ }
  n = n.trim().slice(0, 40);
  return rdSlug(n) ? n : "";
}

(function rdIdentity() {
  const unnamed = () => {
    let id = null;
    try { id = sessionStorage.getItem(RD_KEY); } catch { /* storage blocked */ }
    if (!id) {
      id = `web-${location.hostname || "browser"}-${Math.random().toString(36).slice(2, 8)}`;
      try { sessionStorage.setItem(RD_KEY, id); } catch { /* this load only */ }
    }
    RD.id = id;
    RD.name = `Web page (${location.hostname || "browser"})`;
    RD.named = false;
  };
  const saved = rdSavedName();
  if (saved) {
    RD.id = `web-${rdSlug(saved)}`;
    RD.name = saved;
    RD.named = true;
  } else {
    unnamed();
  }
  // "Duplicate tab" copies sessionStorage: a tab already using this id says so,
  // and the newcomer takes a fresh one. #2021: only the OLDER tab answers, so two
  // tabs that say hello at once never both give the id up.
  let settle;
  RD.idCheck = new Promise((ok) => { settle = ok; setTimeout(ok, 300); });
  if (typeof BroadcastChannel !== "function") return settle();
  const age = [performance.timeOrigin, Math.random()];
  const older = (m) => age[0] < m.at || (age[0] === m.at && age[1] < m.tie);
  const ch = new BroadcastChannel("audiplex.renderer");
  const hello = () => ch.postMessage({ hello: RD.id, at: age[0], tie: age[1] });
  ch.onmessage = (ev) => {
    const m = ev.data || {};
    if (m.hello === RD.id && older(m)) ch.postMessage({ taken: RD.id });
    else if (m.taken === RD.id) {
      if (RD.running) rdStopLoop();  // a late answer: never poll under an id we no longer hold
      RD.active = false;
      if (RD.named) {
        unnamed();  // #2021 another tab speaks for this computer: this one is a plain tab (its own id)
        hello();    // ... unless that id was copied by "Duplicate tab" too
      } else {
        try { sessionStorage.removeItem(RD_KEY); } catch { /* storage blocked */ }
        unnamed();
      }
      if (typeof token === "function" && token() && typeof loadDevices === "function") loadDevices();
      settle();
    }
  };
  hello();
  // #2021 named or renamed in another tab: an idle named tab picks the new name up.
  window.addEventListener("storage", (e) => {
    if (e.key === RD_NAME_KEY && RD.named && !RD.active) location.reload();
  });
})();

const rdSleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
const rdCurrent = () => (RD.index >= 0 && RD.index < RD.queue.length ? RD.queue[RD.index] : null);

// ---- the Play on dropdown asks these -------------------------------------------

// The option app.js adds for this tab.
function rdHere() {
  return { id: RD.id, label: RD.named ? `This browser (${RD.name})` : "This browser", title: RD_TIP };
}

// #2021 the entry under it that names (or renames) this computer.
function rdNameOption() {
  const saved = rdSavedName();
  return {
    value: RD_NAME_OPTION,
    label: saved ? `Rename this computer (${saved})...` : "Name this computer...",
    title: "Give this computer a name (say Athena) and leave this tab open: " +
      "the DJ can then play music here (\"play it on Athena\"). Clear the name to stop.",
  };
}

// #2021 Todd picked "Name this computer": save the name, then reload so the tab
// comes back under its new id (an empty name goes back to a plain tab).
function rdNameThis() {
  if (RD.active) {  // the server targets this id: renaming would strand the music
    toast("Move the music to another device first, then rename this computer.");
    return false;
  }
  const saved = rdSavedName();
  const raw = window.prompt(
    "What is this computer called? (for example Athena)\n" +
    "Leave this tab open and the DJ can play music here. Clear the box to stop.", saved);
  if (raw === null) return false;
  const name = raw.trim().slice(0, 40);
  if (name === saved) return false;
  if (name && !rdSlug(name)) { toast("Use letters or numbers in the name."); return false; }
  if (RD.running) rdStopLoop();
  try {
    if (name) localStorage.setItem(RD_NAME_KEY, name);
    else localStorage.removeItem(RD_NAME_KEY);
  } catch { toast("This browser won't save the name."); return false; }
  location.reload();
  return true;
}

// Todd picked "This browser": join the bus, then move playback here.
async function rdChoose() {
  rdAudio();  // made inside his click, so the tab may play sound
  await RD.idCheck;
  rdStartLoop();
  // The server only knows a device once its first poll lands.
  for (let i = 0; i < 20; i++) {
    const d = await guard(() => get("/api/playback/devices"));
    if (d && d.devices.some((x) => x.id === RD.id)) break;
    await rdSleep(150);
  }
  const ok = await guard(() => api("POST", `/api/playback/devices/${q(RD.id)}/activate`),
    "Playback moved to this browser");
  if (ok === undefined) { if (!RD.named) rdStopLoop(); }
  else RD.active = true;
  rdPaint();
}

// Every device refresh: a reloaded tab that the server still names as the
// speaker picks the bus back up (it was already active; nothing is taken over).
// #2021 a named computer's tab joins idle on every load (after sign-in, since
// loadDevices only runs then).
async function rdSync(data) {
  await RD.idCheck;
  if (!data) return;
  const was = RD.active;
  if (data.active_device_id === RD.id) RD.active = true;
  else if (!RD.playing && !(typeof BK !== "undefined" && BK.playing)) RD.active = false;  // still playing (music or #8291 a book): the deactivate (and its report) is on its way
  if ((RD.active || RD.named) && !RD.running) rdStartLoop();
  else if (was !== RD.active) rdPaint();
}

// ---- the bus -----------------------------------------------------------------

function rdStartLoop() {
  if (RD.running) return;
  RD.running = true;
  const run = ++RD.run;
  rdLoop(run);
  if (!RD.timer) RD.timer = setInterval(rdTick, 5000);
  rdPaint();
}

function rdStopLoop() {
  RD.running = false;
  RD.run++;
  if (RD.abort) RD.abort.abort();  // a claimed-but-unread command goes straight back (bus.unclaim)
  clearInterval(RD.timer);
  RD.timer = null;
  rdPaint();
}

async function rdLoop(run) {
  let backoff = 2000;
  const url = `/api/playback/command/next?device_id=${q(RD.id)}&device_name=${q(RD.name)}&device_type=web`;
  while (RD.running && run === RD.run) {
    let r;
    try {
      RD.abort = new AbortController();
      r = await fetch(url, { headers: { Authorization: `Bearer ${token()}` }, signal: RD.abort.signal });
    } catch {
      if (run !== RD.run) return;  // we left the bus and hung up
      await rdSleep(backoff);
      backoff = Math.min(backoff * 2, 30000);
      continue;
    }
    if (run !== RD.run) return;
    if (r.status === 401) {
      rdStopLoop();
      signOut("Your sign-in expired. Please sign in again.");
      return;
    }
    if (r.status === 204) { backoff = 2000; continue; }
    if (!r.ok) {
      await rdSleep(backoff);
      backoff = Math.min(backoff * 2, 30000);
      continue;
    }
    backoff = 2000;
    let cmd;
    try { cmd = await r.json(); } catch { continue; }
    const id = Number(cmd.id);
    if (RD.done.has(id)) { rdAck(id, ...RD.done.get(id)); continue; }  // a lost ack: say it again
    RD.done.set(id, ["error", "still running"]);
    if (RD.done.size > 200) RD.done.delete(RD.done.keys().next().value);
    let status, detail;
    RD.trouble = null;
    try {
      [status, detail] = await rdDispatch(cmd);
    } catch (e) {
      status = "error";
      detail = String(e && e.message || e).slice(0, 300);
    }
    RD.done.set(id, [status, detail || ""]);
    await rdAck(id, status, detail);
    if (cmd.type === "deactivate") {
      RD.active = false;
      if (!RD.named) rdStopLoop();  // #2021 a named computer stays on the bus, idle
      else rdPaint();
      loadDevices();
      continue;
    }
    if (status !== "error" && RD_STATE_CHANGING.has(cmd.type)) rdReport(true);
  }
}

async function rdAck(id, status, detail) {
  try {
    await api("POST", `/api/playback/command/${id}/ack`, { status, detail: detail || "" });
  } catch { /* the server redelivers; we dedupe */ }
}

async function rdDispatch(cmd) {
  const type = String(cmd.type || "");
  const p = cmd.payload || {};

  if (["play_now", "queue", "play_next", "replace_upcoming"].includes(type)) {
    const ids = p.track_ids || [];
    const items = await rdResolve(ids);
    if (type === "replace_upcoming") {
      if (ids.length && !items.length) return ["no_tracks", `none of ${JSON.stringify(ids)} resolved`];
      await rdReplaceUpcoming(items);
    } else {
      if (!items.length) return ["no_tracks", `none of ${JSON.stringify(ids)} resolved`];
      if (type === "play_now") { RD.queue = items; await rdStart(0); }
      else if (type === "queue") await rdEnqueue(items);
      else await rdPlayNext(items);
    }
    if (rdTrouble()) return rdTrouble();
    if (items.length < ids.length) return ["partial", `${items.length}/${ids.length} resolved`];
    return ["ok", ""];
  }

  if (type === "activate") {
    RD.active = true;  // #2021 the server picked us, whatever the start does
    if (RD.bookClaimAt && Date.now() - RD.bookClaimAt < 60000) {  // #8291 his Play press on a book here took the bus
      RD.bookClaimAt = 0;
      return ["ok", "a book was started in this tab; the other device's playback was not resumed"];
    }
    const ids = p.track_ids || [];
    if (!ids.length) {
      if (p.book_id != null) return bkCommandPlay(p.book_id, p.position_ms, p.playing === false);  // #8291 the book follows (#2680)
      return ["ok", ""];  // nothing was playing; we are simply the speaker now
    }
    const items = await rdResolve(ids);
    if (!items.length) return ["no_tracks", `none of ${JSON.stringify(ids)} resolved`];
    const resumes = items[0].id === Number(ids[0]);
    RD.queue = items;
    await rdStart(0, resumes ? Number(p.position_ms) || 0 : 0, p.playing === false);
    if (rdTrouble()) return rdTrouble();
    return ["ok", ""];
  }

  if (type === "play_book") {  // #8291
    if (p.book_id == null) return ["bad_payload", "book_id"];
    return bkCommandPlay(p.book_id, p.position_ms, false);
  }

  if (type === "sleep_timer" || type === "cancel_sleep_timer") {  // #8291 the book's sleep timer (music has none here yet)
    if (!rdBookOn()) return ["unknown_type", `${type}: ${RD_LATER}`];
    if (type === "cancel_sleep_timer") { bkSleepCancel(); return ["ok", ""]; }
    if (p.minutes == null) return ["bad_payload", "minutes"];
    bkSleepStart({ seconds: Number(p.minutes) * 60, fade: p.fade_seconds ?? BK_SLEEP_FADE });
    return ["ok", ""];
  }

  if (type === "deactivate") {
    rdPause();
    RD.leaving = true;  // #8291
    RD.bookClaimAt = 0;  // #8291 moved away: a later hand-back here resumes what it carries
    try {
      if (typeof BK !== "undefined" && BK.book) {
        bkSleepCancel();  // #8291 the timer must not rewind a place the next device moves on from
        await bkPause();  // #8291 the book's place is saved before the next device reads it
      }
      await rdReport(true);  // the handoff reads this exact spot
    } finally {
      RD.leaving = false;
    }
    return ["ok", ""];
  }

  if (type === "reorder") {
    if (p.from_index == null) return ["bad_payload", "from_index"];
    if (p.to_index == null) return ["bad_payload", "to_index"];
    return rdMove(Number(p.from_index), Number(p.to_index));
  }

  // #8291 transport commands act on whatever this tab last started: a book here or the music.
  const book = rdBookOn();
  if (type === "skip") {
    if (book) { bkStep(1); return ["ok", "next chapter"]; }
    await rdSkip(); return rdTrouble() || ["ok", ""];
  }
  if (type === "previous") {
    if (book) { bkStep(-1); return ["ok", "chapter start"]; }
    await rdPrevious(); return rdTrouble() || ["ok", ""];
  }
  if (type === "pause") {
    if (book) await bkPause();
    else rdPause();
    return ["ok", ""];
  }
  if (type === "resume") {
    if (book) { bkResume(); return ["ok", ""]; }
    await rdResume();
    return rdTrouble() || ["ok", ""];
  }
  if (type === "seek") {
    if (p.position_ms == null) return ["bad_payload", "position_ms"];
    if (book) bkSeek(Number(p.position_ms) / 1000);
    else rdSeek(Number(p.position_ms));
    return ["ok", ""];
  }
  if (type === "volume") {
    if (p.volume == null) return ["bad_payload", "volume"];
    RD.volume = Math.max(0, Math.min(1, Number(p.volume)));
    rdAudio().volume = RD.volume;
    if (typeof BK !== "undefined" && BK.audio) BK.audio.volume = RD.volume;  // #8291
    return ["ok", ""];
  }

  // play_stream, announce, overlay_clip, bed_*, sleep timer, crossfade ...
  return ["unknown_type", `${type}: ${RD_LATER}`];
}

// A start that did not make sound is an error ack, never a silent "ok".
// RD.trouble is cleared before each command, so only a start this command made counts.
function rdTrouble() {
  return RD.trouble ? ["error", RD.trouble.slice(0, 300)] : null;
}

async function rdResolve(ids) {
  const out = [];
  for (const raw of ids) {
    const id = Number(raw);
    try {
      const t = await api("GET", `/api/music/tracks/${id}`);
      out.push({ id, title: t.title, artist: t.artist_name || null });
    } catch { /* unresolvable ids are dropped, as on the tray client */ }
  }
  return out;
}

// ---- the player ----------------------------------------------------------------

function rdAudio() {
  if (RD.audio) return RD.audio;
  const a = new Audio();
  a.preload = "auto";
  a.volume = RD.volume;
  a.addEventListener("ended", () => {
    if (RD.index + 1 < RD.queue.length) rdStart(RD.index + 1).then(() => rdReport(true));
    else { RD.ended = true; RD.playing = false; rdPaint(); rdReport(true); }
  });
  // Media keys and the browser's own controls act on the element directly.
  a.addEventListener("play", () => {
    if (!RD.running || !RD.active) { a.pause(); return; }  // another device has the music (#2021 idle named tab too)
    RD.playing = true;
    rdPaint();
    rdReport(true);
  });
  a.addEventListener("pause", () => {
    RD.playing = false;
    rdPaint();
    rdReport(true);
  });
  RD.audio = a;
  return a;
}

// The stream needs the Bearer header, so each track comes down as a blob
// (the review page does the same, #7167). The next one is fetched ahead.
function rdBlob(id) {
  let entry = RD.blobs.get(id);
  if (!entry) {
    entry = { url: null, promise: null };
    entry.promise = (async () => {
      const r = await fetch(`/api/music/stream/track/${id}`, { headers: { Authorization: `Bearer ${token()}` } });
      if (r.status === 401) { signOut("Your sign-in expired. Please sign in again."); throw new Error("unauthorized"); }
      if (!r.ok) throw new Error(`track ${id}: ${r.status}`);
      const blob = await r.blob();
      if (RD.blobs.get(id) !== entry) throw new Error("superseded");  // trimmed while downloading
      entry.url = URL.createObjectURL(blob);
      return entry.url;
    })();
    entry.promise.catch(() => { if (RD.blobs.get(id) === entry) RD.blobs.delete(id); });
    RD.blobs.set(id, entry);
  }
  return entry.promise;
}

// Keep only the current and next track's blobs.
function rdTrimBlobs() {
  const keep = new Set([rdCurrent(), RD.queue[RD.index + 1]].filter(Boolean).map((t) => t.id));
  for (const [id, entry] of RD.blobs) {
    if (keep.has(id)) continue;
    if (entry.url) URL.revokeObjectURL(entry.url);
    RD.blobs.delete(id);
  }
}

async function rdPlay() {
  if (typeof bkPauseForMusic === "function") bkPauseForMusic();  // #8154 music here stops a book playing here
  RD.program = "music";  // #8291
  try {
    await rdAudio().play();
    RD.needsClick = false;
    RD.playing = true;
  } catch (e) {
    RD.playing = false;
    if (e && e.name === "NotAllowedError") {
      RD.needsClick = true;
      RD.trouble = "the browser blocked sound until someone clicks the page";
    } else if (!(e && e.name === "AbortError")) {  // Abort = we moved on
      RD.trouble = `this browser can't play ${(rdCurrent() || {}).title}: ${e && (e.message || e.name)}`;
    }
  }
  rdPaint();
}

async function rdStart(i, startMs = 0, paused = false) {
  const gen = ++RD.gen;
  if (typeof bkPauseForMusic === "function") bkPauseForMusic();  // #8291 music here (even loaded paused) takes over from a book
  RD.program = "music";  // #8291
  const a = rdAudio();
  a.pause();
  RD.index = i;
  RD.ended = false;
  RD.playing = !paused;
  const item = rdCurrent();
  rdPaint();
  if (!item) return;
  let url;
  try {
    url = await rdBlob(item.id);
  } catch (e) {
    if (gen !== RD.gen) return;
    toast(`This browser couldn't load ${item.title}`);
    if (RD.index + 1 < RD.queue.length) return rdStart(RD.index + 1, 0, paused);
    RD.trouble = `this browser couldn't load ${item.title}: ${e && e.message}`;
    RD.ended = true;
    RD.playing = false;
    rdPaint();
    return;
  }
  if (gen !== RD.gen) return;
  a.src = url;
  RD.loaded = item;
  if (startMs > 0) {
    await new Promise((ok) => {
      if (a.readyState >= 1) return ok();
      a.addEventListener("loadedmetadata", ok, { once: true });
      a.addEventListener("error", ok, { once: true });
    });
    if (gen !== RD.gen) return;
    a.currentTime = startMs / 1000;
  }
  if (!paused) await rdPlay();
  rdTrimBlobs();
  const next = RD.queue[RD.index + 1];
  if (next) rdBlob(next.id).catch(() => {});
  rdPaint();
}

const rdEndedAtTail = () => RD.ended && RD.index === RD.queue.length - 1;

async function rdEnqueue(items) {
  if (!RD.queue.length) { RD.queue = items; return rdStart(0); }
  const first = RD.queue.length;
  const atTail = rdEndedAtTail();
  RD.queue.push(...items);
  if (atTail) return rdStart(first);
  if (first === RD.index + 1) rdBlob(items[0].id).catch(() => {});
}

async function rdPlayNext(items) {
  if (!RD.queue.length) { RD.queue = items; return rdStart(0); }
  RD.queue.splice(RD.index + 1, 0, ...items);
  rdBlob(items[0].id).catch(() => {});
}

async function rdReplaceUpcoming(items) {
  if (!RD.queue.length) {
    if (items.length) { RD.queue = items; return rdStart(0); }
    return;
  }
  const atTail = rdEndedAtTail();
  RD.queue.splice(RD.index + 1, RD.queue.length, ...items);
  rdTrimBlobs();
  if (atTail && items.length) return rdStart(RD.index + 1);
  if (items.length) rdBlob(items[0].id).catch(() => {});
}

function rdMove(from, to) {
  const n = RD.queue.length;
  if (!(from >= 0 && from < n)) return ["bad_payload", "from_index out of range"];
  if (!(to >= 0 && to < n)) return ["bad_payload", "to_index out of range"];
  if (from === to) return ["ok", ""];
  const cur = RD.index;
  const [item] = RD.queue.splice(from, 1);
  RD.queue.splice(to, 0, item);
  if (cur >= 0) {
    if (from === cur) RD.index = to;
    else if (from < cur && cur <= to) RD.index -= 1;
    else if (to <= cur && cur < from) RD.index += 1;
  }
  return ["ok", ""];
}

async function rdSkip() {
  if (RD.index + 1 < RD.queue.length) return rdStart(RD.index + 1);
  RD.gen++;
  rdAudio().pause();
  RD.ended = true;
  RD.playing = false;
  rdPaint();
}

async function rdPrevious() {
  if (!RD.queue.length || RD.index < 0) return;
  const a = rdAudio();
  if (RD.loaded === rdCurrent() && a.currentTime > 3) { a.currentTime = 0; return; }
  return rdStart(Math.max(RD.index - 1, 0));
}

function rdPause() {
  if (!rdCurrent() || RD.ended) return;
  RD.gen++;  // a track still downloading must not start playing after this
  rdAudio().pause();
  RD.playing = false;
  rdPaint();
}

async function rdResume() {
  if (!RD.queue.length || RD.index < 0) return;
  const a = rdAudio();
  if (RD.ended || RD.loaded !== rdCurrent()) return rdStart(RD.index);
  await rdPlay();
}

function rdSeek(ms) {
  const a = rdAudio();
  if (RD.loaded !== rdCurrent()) return;
  a.currentTime = Math.max(0, ms) / 1000;
}

// ---- state reports ---------------------------------------------------------------

// #8291 a book playing here reports like the PC tray's (#2680): book-global position, no track and
// no queue, so a handoff carries the book (playback_bus._handoff_book) and /pause-book (#4052) sees it.
function rdState() {
  if (!rdBookOn()) return rdMusicState();
  const book = BK.book;
  const pos = bkPosition();
  return {
    playing: BK.playing,
    track: null,
    book: { id: book.id, title: book.title, chapter_index: book.chapters[bkChapter(book, pos)]?.index ?? null },
    position_ms: Math.round(pos * 1000),
    duration_ms: Math.round((book.duration_seconds || 0) * 1000),
    queue_length: 0,
    queue_index: 0,
    queue: [],
    volume: RD.volume,
    app_version_name: "web",
  };
}

function rdMusicState() {
  const a = RD.audio;
  const item = rdCurrent();
  const start = Math.max(RD.index, 0);
  const finite = (x) => (Number.isFinite(x) ? x : 0);
  const live = Boolean(item) && a && RD.loaded === item;  // else the element still holds the last track
  return {
    playing: live && !RD.ended && RD.playing && !a.paused,
    track: item ? { id: item.id, title: item.title, artist: item.artist } : null,
    book: null,
    position_ms: live ? Math.round(finite(a.currentTime) * 1000) : 0,
    duration_ms: live ? Math.round(finite(a.duration) * 1000) : 0,
    queue_length: RD.queue.length,
    queue_index: start,
    queue: RD.queue.slice(start, start + 200).map((t, k) => ({
      index: start + k, id: t.id, title: t.title, artist: t.artist,
    })),
    volume: RD.volume,
    app_version_name: "web",
  };
}

async function rdReport(force) {
  if (!RD.running || !RD.active) return;  // #2021 an idle named tab has nothing to report
  const s = rdState();
  const sig = JSON.stringify({ ...s, position_ms: Math.round(s.position_ms / 5000) });
  const now = Date.now();
  if (!force && sig === RD.lastSig && now - RD.lastPost < 20000) return;
  try {
    await api("POST", `/api/playback/state?device_id=${q(RD.id)}`, s);
    RD.lastSig = sig;
    RD.lastPost = now;
  } catch { /* the next tick retries */ }
}

function rdTick() {
  rdReport(false);
  rdPaint();
}

// ---- the "Playing here" strip ------------------------------------------------------

function rdPaint() {
  const strip = $("rd-strip");
  if (!strip) return;
  strip.hidden = !(RD.running && RD.active);  // #2021 idle on the bus shows nothing
  if (strip.hidden) return;
  const item = rdCurrent();
  $("rd-title").textContent = item && !RD.ended
    ? `${item.title}${item.artist ? ` · ${item.artist}` : ""}`
    : "Nothing yet: press play in the library, or ask the DJ";
  const playing = rdMusicState().playing;  // #8291 the strip is the music
  const btn = $("rd-play");
  btn.textContent = playing ? "Pause" : "Play";
  btn.disabled = !item;
  btn.title = item ? (playing ? "Pause the music in this tab" : "Play the music in this tab")
    : "Nothing is queued here yet";
  $("rd-unlock").hidden = !RD.needsClick;
}

$("rd-play").addEventListener("click", async () => {
  if (rdMusicState().playing) rdPause();
  else await rdResume();
  rdReport(true);
});

// The browser refuses sound until the page has had a click (after a reload,
// say). This button is that click.
$("rd-unlock").addEventListener("click", async () => {
  if (rdCurrent()) await rdResume();
  else RD.needsClick = false;
  rdPaint();
  rdReport(true);
});
