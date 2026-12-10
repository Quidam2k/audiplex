// Mix review mode (#7167). Loaded after app.js and uses its helpers
// (el, $, token, get, api, guard, toast, fmtDuration, scrubStep, signOut).
//
// /web/#review=<track_id> plays that mix IN THIS TAB, not on the phone: the
// bus remote waits for the phone's poll on every seek, and a voice note needs
// the exact position. The mix is fetched once with the Bearer header into a
// blob: URL, so no new auth path exists (Jarvis R2).
//
// Voice notes: the Note button (or pressing the wheel anywhere in review)
// stamps the position and records. A press shorter than HOLD_MS toggles (the
// next press stops); a longer press records only while held. The mic is
// opened only on that press and closed when the note ends, and a banner shows
// while it is open (Karen R7). Notes are the owner's own audio: they go only
// to this server (/api/mix-notes).
"use strict";

const HOLD_MS = 300;          // shorter = click (toggle), longer = hold-to-talk
const MIN_NOTE_MS = 500;      // anything shorter is an accidental press
const MAX_NOTE_MS = 5 * 60 * 1000;
const DUCK = 0.25;            // mix volume while recording
const JUMP_LEAD_MS = 3000;    // a note's time button starts the mix this much earlier
const RV = {
  trackId: null, title: "", audio: null, url: null, dur: 0, gen: 0,
  notes: [], unsent: [], pollTimer: null, seeking: false,
  scrub: { timer: null, last: 0, acc: 0, from: 0 },
  notePlayer: null, noteUrl: null, resumeAfterNote: false,
  regions: [], selRegion: null,  // #7332 spots for more spoken word
  wps: [], wpCur: -2,             // #7344 jump markers from the mix's sidecar; -2 = not painted yet
};
const REC = {
  state: "idle",  // idle | starting | recording | stopping
  mode: null,     // null (undecided) | toggle | hold
  downAt: 0, pos: 0, trackId: null, stream: null, recorder: null, chunks: [],
  startedAt: 0, durMs: 0, maxTimer: null, prevVol: null, stopWanted: false,
};

function rvHashId() {
  const m = /^#review=(\d+)$/.exec(location.hash || "");
  return m ? Number(m[1]) : null;
}

// #7631 every control says what it does on hover; a greyed-out one says why first.
const RV_WAIT = "Not yet: the mix is still loading";
const RV_NO_MIC = "Not here: voice notes only work at the localhost address on Solace";
function rvAble(b, on, why) {
  if (typeof b === "string") b = $(b);
  if (b.dataset.tip === undefined) b.dataset.tip = b.title || "";
  b.disabled = !on;
  b.title = on ? b.dataset.tip : [why, b.dataset.tip].filter(Boolean).join("\n");
}

// The mix won't load: say so on the page and on every greyed-out control.
function rvLoadFailed(msg) {
  $("rv-load").textContent = msg;
  for (const b of ["rv-mark", "rv-seek", "rv-play", "rv-note"]) rvAble(b, false, `Can't: ${msg}`);
}

function rvCanRecord() {
  return Boolean(window.isSecureContext && navigator.mediaDevices
    && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
}

// Called at load, on hashchange, and by app.js start() after sign-in.
function reviewBoot() {
  const id = rvHashId();
  if (id === null) {
    if (RV.trackId !== null) closeReview(false);
    return;
  }
  if (!token() || RV.trackId === id) return;  // signed out: app.js shows sign-in, then calls us again
  openReview(id);
}

// ---- open / close ------------------------------------------------------------

async function openReview(id) {
  rvTeardown();
  const gen = ++RV.gen;
  RV.trackId = id;
  document.body.classList.add("reviewing");
  $("review-view").hidden = false;
  $("rv-title").textContent = "Review";
  $("rv-notes").replaceChildren();
  $("rv-ticks").replaceChildren();
  $("rv-regions").replaceChildren();
  $("rv-spans").replaceChildren();
  $("rv-spots").replaceChildren();
  rvPaintWaypoints();
  for (const b of ["rv-mark", "rv-seek", "rv-play", "rv-note"]) rvAble(b, false, RV_WAIT);
  rvPaintTime();

  const secure = rvCanRecord();
  $("rv-insecure").hidden = secure;
  if (!secure) {
    const port = location.port ? `:${location.port}` : "";
    $("rv-local-link").href = `${location.protocol}//localhost${port}/web/#review=${id}`;
  }

  const t = await guard(() => get(`/api/music/tracks/${id}`));
  if (gen !== RV.gen) return;
  if (!t) { rvLoadFailed("That mix isn't in the library."); return; }
  RV.title = t.title;
  $("rv-title").textContent = `Review: ${t.title}`;
  document.title = `Review: ${t.title}`;
  rvLoadNotes();
  rvLoadRegions();
  rvLoadWaypoints();
  RV.pollTimer = setInterval(() => {
    if (!document.hidden && RV.notes.some((n) => n.transcript_status === "pending")) rvLoadNotes();
  }, 20000);
  await rvLoadAudio(id, gen);
}

function rvTeardown() {
  if (REC.state !== "idle") rvStopNote();
  clearInterval(RV.pollTimer);
  RV.pollTimer = null;
  rvStopNotePlayer();
  if (RV.audio) { RV.audio.pause(); RV.audio.removeAttribute("src"); RV.audio.load(); }
  if (RV.url) URL.revokeObjectURL(RV.url);
  RV.audio = null; RV.url = null; RV.dur = 0; RV.notes = [];
  RV.regions = []; RV.selRegion = null;
  RV.wps = []; RV.wpCur = -2;
  rvSetMarking(false);
  RV.gen++;  // any load still running for the old track stops
}

function closeReview(clearHash) {
  rvTeardown();
  RV.trackId = null;
  document.body.classList.remove("reviewing");
  $("review-view").hidden = true;
  document.title = "Audiplex";
  if (clearHash && rvHashId() !== null) history.replaceState(history.state, "", location.pathname + location.search);  // #7649 keep the view id
}

$("rv-close").addEventListener("click", () => closeReview(true));
window.addEventListener("hashchange", reviewBoot);

// ---- the mix -----------------------------------------------------------------

async function rvLoadAudio(id, gen) {
  const load = $("rv-load");
  load.textContent = "Loading the mix…";
  let r;
  try {
    r = await fetch(`/api/music/stream/track/${id}`, { headers: { Authorization: `Bearer ${token()}` } });
  } catch {
    if (gen === RV.gen) rvLoadFailed("Can't reach the server.");
    return;
  }
  if (r.status === 401) { signOut("Your sign-in expired. Please sign in again."); return; }
  if (!r.ok) { if (gen === RV.gen) rvLoadFailed(`Couldn't load the mix (${r.status}).`); return; }
  const total = Number(r.headers.get("Content-Length")) || 0;
  const reader = r.body.getReader();
  const parts = [];
  let got = 0, painted = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (gen !== RV.gen) { reader.cancel().catch(() => {}); return; }
    if (done) break;
    parts.push(value);
    got += value.length;
    if (got - painted > 4e6) {
      painted = got;
      load.textContent = total
        ? `Loading the mix… ${Math.round(got / 1e6)} of ${Math.round(total / 1e6)} MB`
        : `Loading the mix… ${Math.round(got / 1e6)} MB`;
    }
  }
  const blob = new Blob(parts, { type: (r.headers.get("Content-Type") || "audio/mpeg").split(";")[0] });
  parts.length = 0;
  RV.url = URL.createObjectURL(blob);
  const a = new Audio();
  a.preload = "auto";
  a.volume = rvVol();  // #7644
  a.addEventListener("loadedmetadata", () => {
    if (a !== RV.audio) return;
    RV.dur = a.duration || 0;
    const seek = $("rv-seek");
    seek.max = String(Math.round(RV.dur * 1000));
    rvAble(seek, true);
    rvAble("rv-play", true);
    rvAble("rv-note", rvCanRecord(), RV_NO_MIC);
    rvAble("rv-mark", true);
    load.textContent = "";
    rvPaintTime();
    rvPaintTicks();
    rvPaintRegions();
    rvPaintWaypoints();
  });
  a.addEventListener("timeupdate", () => { if (a === RV.audio) { rvPaintTime(); rvPaintWpCur(); } });
  a.addEventListener("play", rvPaintPlay);
  a.addEventListener("pause", rvPaintPlay);
  a.addEventListener("error", () => { if (a === RV.audio) rvLoadFailed("This browser can't play the mix file."); });
  RV.audio = a;
  a.src = RV.url;
}

function rvPos() { return RV.audio ? RV.audio.currentTime : 0; }

function rvSeekTo(ms) {
  if (!RV.audio || !RV.dur) return;
  RV.audio.currentTime = Math.min(RV.dur, Math.max(0, ms / 1000));
  rvPaintTime();
  rvPaintWpCur();
}

function rvPaintTime() {
  const seek = $("rv-seek");
  if (!RV.seeking) seek.value = String(Math.round(rvPos() * 1000));
  $("rv-time").textContent = `${fmtDuration(rvPos())} / ${fmtDuration(RV.dur)}`;
}

function rvPaintPlay() {
  const playing = RV.audio && !RV.audio.paused;
  $("rv-play").textContent = playing ? "⏸" : "▶";
  $("rv-play").setAttribute("aria-label", playing ? "Pause" : "Play");
}

function rvTogglePlay() {
  if (!RV.audio || !RV.dur) return;
  if (RV.audio.paused) { rvStopNotePlayer(); RV.audio.play().catch(() => toast("The browser blocked playback: click Play.")); }
  else RV.audio.pause();
}

$("rv-play").addEventListener("click", rvTogglePlay);
$("rv-back").addEventListener("click", () => rvSeekTo(rvPos() * 1000 - 10000));
$("rv-fwd").addEventListener("click", () => rvSeekTo(rvPos() * 1000 + 10000));

$("rv-seek").addEventListener("input", () => {
  RV.seeking = true;
  $("rv-time").textContent = `${fmtDuration(Number($("rv-seek").value) / 1000)} / ${fmtDuration(RV.dur)}`;
});
$("rv-seek").addEventListener("change", () => {
  RV.seeking = false;
  rvSeekTo(Number($("rv-seek").value));
});

// #7141's wheel scrub, pointed at this tab's player: preview while rolling,
// one seek 200 ms after the last notch (seeking a blob is instant).
function rvCommitScrub() {
  $("rv-scrub").hidden = true;
  RV.seeking = false;
  rvSeekTo(Number($("rv-seek").value));
}

// #7644 the whole timeline block (bar, marking layer, ticks, spots, markers)
// takes the wheel, and the page never scrolls under it, loaded or not.
$("rv-timeline").addEventListener("wheel", (e) => {
  e.preventDefault();
  const seek = $("rv-seek");
  if (seek.disabled || !Number(seek.max)) return;
  const sc = RV.scrub;
  sc.acc += e.deltaY * (e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1);
  if (Math.abs(sc.acc) < 50) return;  // a touchpad's tiny deltas add up to a notch
  const dir = Math.sign(sc.acc);
  sc.acc = 0;
  const now = performance.now();
  const step = scrubStep(e, sc.last ? now - sc.last : Infinity);
  sc.last = now;
  if (!RV.seeking) sc.from = Number(seek.value);
  RV.seeking = true;
  seek.value = String(Math.min(Number(seek.max), Math.max(0, Number(seek.value) + dir * step * 1000)));
  const at = Number(seek.value), moved = at - sc.from;
  $("rv-time").textContent = `${fmtDuration(at / 1000)} / ${fmtDuration(RV.dur)}`;
  const label = $("rv-scrub");
  label.textContent = `${fmtDuration(at / 1000)}  (${moved < 0 ? "−" : "+"}${fmtDuration(Math.abs(moved) / 1000)})`;
  label.hidden = false;
  clearTimeout(sc.timer);
  sc.timer = setTimeout(rvCommitScrub, 200);
}, { passive: false });

$("rv-seek").addEventListener("mousemove", (e) => {
  const seek = $("rv-seek");
  if (RV.seeking || seek.disabled || !Number(seek.max)) return;
  const r = seek.getBoundingClientRect();
  const frac = Math.min(1, Math.max(0, (e.clientX - r.left) / (r.width || 1)));
  const label = $("rv-scrub");
  label.textContent = fmtDuration(frac * Number(seek.max) / 1000);
  label.hidden = false;
});
$("rv-seek").addEventListener("mouseleave", () => { if (!RV.seeking) $("rv-scrub").hidden = true; });

// ---- #7644 this page's own volume ------------------------------------------
// 0..1, kept in this browser. It sets only the mix's <audio> volume; Windows'
// volume is untouched. While a note records, the mix stays ducked under it.
const RV_VOL_KEY = "audiplex.review.volume";
let rvVolNow = 1;  // the slider's level; localStorage only remembers it
let rvVolAcc = 0;  // wheel deltas add up to a notch (touchpads send tiny ones)
try {
  const s = localStorage.getItem(RV_VOL_KEY);
  if (s !== null && s !== "" && Number.isFinite(Number(s))) rvVolNow = Math.min(1, Math.max(0, Number(s)));
} catch { /* storage blocked: start at full */ }
function rvVol() { return rvVolNow; }
function rvSetVol(v) {
  rvVolNow = Math.min(1, Math.max(0, v));
  try { localStorage.setItem(RV_VOL_KEY, String(rvVolNow)); } catch { /* this tab only */ }
  const pct = Math.round(rvVolNow * 100);
  $("rv-vol").value = String(pct);
  $("rv-vol-val").textContent = `${pct}%`;
  // the mix stays ducked under a note until the recorder has written its last chunk
  const ducked = REC.state === "recording" || REC.state === "stopping";
  if (RV.audio) RV.audio.volume = ducked ? Math.min(rvVolNow, DUCK) : rvVolNow;
}
$("rv-vol").addEventListener("input", (e) => rvSetVol(Number(e.target.value) / 100));
$("rv-vol").closest(".rv-vol").addEventListener("wheel", (e) => {
  e.preventDefault();
  rvVolAcc += e.deltaY * (e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1);
  if (Math.abs(rvVolAcc) < 50) return;
  const dir = Math.sign(rvVolAcc);
  rvVolAcc = 0;
  rvSetVol(Math.round((rvVolNow - dir * 0.05) * 100) / 100);
}, { passive: false });
rvSetVol(rvVolNow);

// ---- notes list ----------------------------------------------------------------

async function rvLoadNotes() {
  const id = RV.trackId;
  const r = await guard(() => get(`/api/mix-notes?track_id=${id}`));
  if (!r || id !== RV.trackId) return;
  RV.notes = r.notes;
  rvPaintNotes();
}

function rvNoteText(n) {
  if (n.transcript_status === "done") return n.transcript || "(nothing heard)";
  if (n.transcript_status === "failed") return "(couldn't transcribe; play it)";
  return "transcribing…";
}

function rvPaintNotes() {
  const rows = RV.notes.map((n) => el("li", {},
    el("button", { class: "link", title: "Play the mix from just before this note",
      onclick: () => { rvSeekTo(n.position_ms - JUMP_LEAD_MS); if (RV.audio && RV.audio.paused) rvTogglePlay(); } },
      n.timecode),
    el("button", { class: "icon", title: "Hear this note", "aria-label": "Hear this note", onclick: () => rvPlayNote(n) }, "🔊"),
    el("span", { class: n.transcript_status === "done" ? "rv-text" : "rv-text muted" }, rvNoteText(n)),
    el("button", { class: "icon danger", title: "Delete this note", "aria-label": "Delete this note",
      onclick: () => rvDeleteNote(n) }, "✕")));
  const unsent = RV.unsent.filter((u) => u.trackId === RV.trackId).map((u) => el("li", {},
    el("span", {}, fmtDuration(u.pos / 1000)),
    el("span", { class: "rv-text rv-unsent" }, "Not saved yet"),
    el("button", { title: "Try saving this note to the server again", onclick: () => rvRetry(u) }, "Retry")));
  $("rv-notes").replaceChildren(...unsent, ...rows);
  if (!rows.length && !unsent.length) $("rv-notes").append(el("li", { class: "muted" }, "No notes yet."));
  rvPaintTicks();
}

function rvPaintTicks() {
  const box = $("rv-ticks");
  box.replaceChildren();
  if (!RV.dur) return;
  for (const n of RV.notes) {
    const pct = Math.min(100, Math.max(0, (n.position_ms / 1000 / RV.dur) * 100));
    const tip = n.transcript_status === "done" ? `${n.timecode}: ${n.transcript}` : n.timecode;
    box.append(el("button", { style: null, title: tip, "aria-label": `Note at ${n.timecode}`,
      onclick: () => rvSeekTo(n.position_ms - JUMP_LEAD_MS) }));
    box.lastChild.style.left = `${pct}%`;
  }
}

async function rvDeleteNote(n) {
  if (!confirm(`Delete the note at ${n.timecode}?`)) return;
  const ok = await guard(() => api("DELETE", `/api/mix-notes/${n.id}`), "Note deleted");
  if (ok !== undefined) rvLoadNotes();
}

function rvStopNotePlayer() {
  if (RV.notePlayer) { RV.notePlayer.pause(); RV.notePlayer = null; }
  if (RV.noteUrl) { URL.revokeObjectURL(RV.noteUrl); RV.noteUrl = null; }
}

async function rvPlayNote(n) {
  rvStopNotePlayer();
  const r = await fetch(`/api/mix-notes/${n.id}/audio`, { headers: { Authorization: `Bearer ${token()}` } }).catch(() => null);
  if (!r || !r.ok) { toast(`Couldn't load that note${r ? ` (${r.status})` : ""}.`); return; }
  RV.noteUrl = URL.createObjectURL(await r.blob());
  const p = new Audio(RV.noteUrl);
  RV.notePlayer = p;
  RV.resumeAfterNote = Boolean(RV.audio && !RV.audio.paused);
  if (RV.audio) RV.audio.pause();
  p.addEventListener("ended", () => {
    if (p !== RV.notePlayer) return;
    rvStopNotePlayer();
    if (RV.resumeAfterNote && RV.audio) RV.audio.play().catch(() => {});
  });
  p.play().catch(() => toast("The browser blocked playback."));
}

// ---- recording -------------------------------------------------------------------

function rvPaintRec() {
  const box = $("rv-rec"), btn = $("rv-note");
  const on = REC.state === "starting" || REC.state === "recording";
  btn.classList.toggle("on", on);
  btn.textContent = on ? "■ Stop" : "● Note";
  box.hidden = !on;
  if (!on) return;
  const at = fmtDuration(REC.pos / 1000);
  if (REC.state === "starting") box.textContent = `Opening the mic for a note at ${at}…`;
  else if (REC.mode === "hold") box.textContent = `Recording a note at ${at}. Let go to stop.`;
  else if (REC.mode === "toggle") box.textContent = `Recording a note at ${at}. Press again to stop.`;
  else if (performance.now() - REC.downAt >= HOLD_MS) box.textContent = `Recording a note at ${at}. Let go to stop.`;
  else box.textContent = `Recording a note at ${at}…`;
}

function notePress() {
  if (REC.state === "idle") {
    REC.downAt = performance.now();
    REC.mode = null;
    rvStartNote();
    setTimeout(rvPaintRec, HOLD_MS + 20);  // still held: say "let go to stop"
  } else if (REC.mode === "toggle") {
    rvStopNote();
  }
}

function noteRelease() {
  if (REC.state === "idle" || REC.state === "stopping" || REC.mode !== null) return;
  if (performance.now() - REC.downAt < HOLD_MS) {
    REC.mode = "toggle";
    rvPaintRec();
  } else {
    REC.mode = "hold";
    rvStopNote();
  }
}

async function rvStartNote() {
  if (!rvCanRecord()) { toast("Voice notes only work at the localhost address."); return; }
  if (!RV.audio || !RV.dur) { toast("The mix is still loading."); return; }
  REC.state = "starting";
  REC.pos = Math.round(rvPos() * 1000);
  REC.trackId = RV.trackId;
  REC.stopWanted = false;
  REC.chunks = [];
  REC.prevVol = null;
  rvPaintRec();
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  } catch (e) {
    REC.state = "idle"; REC.mode = null;
    rvPaintRec();
    toast(`The microphone is blocked (${e.name}).`);
    return;
  }
  if (REC.trackId !== RV.trackId) {  // review closed while the mic was opening
    stream.getTracks().forEach((t) => t.stop());
    REC.state = "idle"; REC.mode = null;
    rvPaintRec();
    return;
  }
  const mime = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"]
    .find((t) => MediaRecorder.isTypeSupported(t)) || "";
  let rec;
  try {
    rec = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
  } catch (e) {
    stream.getTracks().forEach((t) => t.stop());
    REC.state = "idle"; REC.mode = null;
    rvPaintRec();
    toast(`Can't record here (${e.name}).`);
    return;
  }
  REC.stream = stream;
  REC.recorder = rec;
  rec.ondataavailable = (ev) => { if (ev.data && ev.data.size) REC.chunks.push(ev.data); };
  rec.onstop = rvFinishNote;
  rec.start(1000);
  REC.startedAt = performance.now();
  REC.state = "recording";
  if (RV.audio) { REC.prevVol = rvVol(); RV.audio.volume = Math.min(REC.prevVol, DUCK); }
  REC.maxTimer = setTimeout(rvStopNote, MAX_NOTE_MS);
  rvPaintRec();
  if (REC.stopWanted) rvStopNote();
}

function rvStopNote() {
  clearTimeout(REC.maxTimer);
  if (REC.state === "starting") { REC.stopWanted = true; return; }
  if (REC.state !== "recording") return;
  REC.state = "stopping";
  REC.durMs = Math.round(performance.now() - REC.startedAt);
  try { REC.recorder.stop(); } catch { rvFinishNote(); }
}

async function rvFinishNote() {
  if (REC.stream) REC.stream.getTracks().forEach((t) => t.stop());  // the mic closes with the note
  if (RV.audio && REC.prevVol !== null) RV.audio.volume = rvVol();  // #7644 the slider may have moved
  const type = ((REC.recorder && REC.recorder.mimeType) || "audio/webm").split(";")[0];
  const note = { trackId: REC.trackId, pos: REC.pos, dur: REC.durMs, blob: new Blob(REC.chunks, { type }) };
  REC.state = "idle"; REC.mode = null; REC.stream = null; REC.recorder = null; REC.chunks = []; REC.prevVol = null;
  rvPaintRec();
  if (note.dur < MIN_NOTE_MS || !note.blob.size) { toast("Too short, not saved."); return; }
  await rvUpload(note);
}

async function rvUpload(note) {
  const ext = note.blob.type.includes("ogg") ? "ogg" : note.blob.type.includes("mp4") ? "m4a" : "webm";
  const fd = new FormData();
  fd.append("track_id", String(note.trackId));
  fd.append("position_ms", String(note.pos));
  fd.append("duration_ms", String(note.dur));
  fd.append("audio", note.blob, `note.${ext}`);
  const r = await fetch("/api/mix-notes", { method: "POST", headers: { Authorization: `Bearer ${token()}` }, body: fd })
    .catch(() => null);
  const i = RV.unsent.indexOf(note);
  if (r && r.ok) {
    if (i >= 0) RV.unsent.splice(i, 1);
    toast(`Note saved at ${fmtDuration(note.pos / 1000)}`);
    if (note.trackId === RV.trackId) rvLoadNotes();
    return;
  }
  // Never drop his words on a failed save: keep the recording here with a Retry.
  if (i < 0) RV.unsent.push(note);
  toast(`Note at ${fmtDuration(note.pos / 1000)} NOT saved${r ? ` (${r.status})` : ""}. Retry is in the list.`);
  if (note.trackId === RV.trackId) rvPaintNotes();
}

function rvRetry(note) { rvUpload(note); }

const noteBtn = $("rv-note");
noteBtn.addEventListener("pointerdown", (e) => {
  if (e.button !== 0 || noteBtn.disabled) return;
  e.preventDefault();
  noteBtn.setPointerCapture(e.pointerId);
  notePress();
});
noteBtn.addEventListener("pointerup", (e) => { if (e.button === 0) noteRelease(); });
noteBtn.addEventListener("pointercancel", noteRelease);

// Pressing the wheel anywhere on the page while reviewing = the Note button
// (one hand on the trackball).
document.addEventListener("mousedown", (e) => {
  if (e.button !== 1 || RV.trackId === null) return;
  e.preventDefault();  // no autoscroll
  if (!$("rv-note").disabled) notePress();
});
window.addEventListener("mouseup", (e) => { if (e.button === 1 && RV.trackId !== null) noteRelease(); });
document.addEventListener("auxclick", (e) => { if (e.button === 1 && RV.trackId !== null) e.preventDefault(); });

// ---- spots for more spoken word (#7332) -------------------------------------------
// R (or Mark spot) arms ONE drag over the bar; the span is saved on release.
// Spans are shaded over the bar but handled in the strip under it, so outside
// mark mode the bar seeks and scrubs exactly as before, and a drag on a span
// never seeks.
const MIN_SPAN_MS = 2000;  // shorter = a stray click: draws nothing (the server agrees)
const SPAN_DRAG_PX = 4;    // less movement than this on a span = a click (jump)

function rvMsAt(box, clientX) {
  const r = box.getBoundingClientRect();
  const frac = Math.min(1, Math.max(0, (clientX - r.left) / (r.width || 1)));
  return Math.round(frac * RV.dur * 1000);
}

function rvPct(ms) { return RV.dur ? Math.min(100, Math.max(0, (ms / 1000 / RV.dur) * 100)) : 0; }

function rvPlace(node, s, e) {
  node.style.left = `${rvPct(s)}%`;
  node.style.width = `${rvPct(e) - rvPct(s)}%`;
}

function rvMarking() { return document.body.classList.contains("rv-marking"); }

function rvSetMarking(on) {
  on = Boolean(on && RV.dur);
  document.body.classList.toggle("rv-marking", on);
  $("rv-mark").setAttribute("aria-pressed", on ? "true" : "false");
}

async function rvLoadRegions() {
  const id = RV.trackId;
  const r = await guard(() => get(`/api/mix-regions?track_id=${id}`));
  if (!r || id !== RV.trackId) return;
  RV.regions = r.regions;
  if (!RV.regions.some((g) => g.id === RV.selRegion)) RV.selRegion = null;
  rvPaintRegions();
}

function rvPaintRegions() {
  const shades = $("rv-regions"), strip = $("rv-spans");
  shades.replaceChildren();
  strip.replaceChildren();
  rvPaintSpots();
  if (!RV.dur) return;
  for (const g of RV.regions) {
    const shade = el("div", { class: "rv-shade" });
    const span = el("div", { class: g.id === RV.selRegion ? "rv-span sel" : "rv-span", role: "button",
      title: `${g.start} to ${g.end}: room for more spoken word. Drag an edge to resize, the middle to move; click to jump.`,
      "aria-label": `Spot ${g.start} to ${g.end}` },
      el("span", { class: "grip l" }), el("span", { class: "grip r" }));
    rvPlace(shade, g.start_ms, g.end_ms);
    rvPlace(span, g.start_ms, g.end_ms);
    span.addEventListener("pointerdown", (e) => rvSpanDown(e, g, span, shade));
    shades.append(shade);
    strip.append(span);
  }
}

function rvPaintSpots() {
  const rows = RV.regions.map((g) => el("li", { class: g.id === RV.selRegion ? "sel" : null },
    el("button", { class: "link", title: "Play the mix from just before this spot", onclick: () => rvJumpRegion(g, true) },
      `${g.start} – ${g.end}`),
    el("span", { class: "rv-text muted" }, `${fmtDuration((g.end_ms - g.start_ms) / 1000)} of room`),
    el("button", { class: "icon danger", title: "Delete this spot", "aria-label": "Delete this spot",
      onclick: () => rvDeleteRegion(g) }, "✕")));
  $("rv-spots").replaceChildren(...rows);
  if (!rows.length) $("rv-spots").append(el("li", { class: "muted" }, "No spots marked yet."));
}

function rvJumpRegion(g, play) {
  RV.selRegion = g.id;
  rvSeekTo(g.start_ms - JUMP_LEAD_MS);
  if (play && RV.audio && RV.audio.paused) rvTogglePlay();
  rvPaintRegions();
}

function rvStepRegion(dir) {
  const gs = RV.regions;
  if (!gs.length) { toast("No spots marked yet."); return; }
  let i = gs.findIndex((g) => g.id === RV.selRegion);
  if (i >= 0) i += dir;
  else {
    const now = rvPos() * 1000;
    i = dir > 0 ? gs.findIndex((g) => g.start_ms > now) : gs.map((g) => g.start_ms < now).lastIndexOf(true);
  }
  if (i < 0 || i >= gs.length) { toast(dir > 0 ? "No more spots after this." : "No spots before this."); return; }
  rvJumpRegion(gs[i], false);
}

async function rvDeleteRegion(g) {
  if (!confirm(`Delete the spot ${g.start} – ${g.end}?`)) return;
  const ok = await guard(() => api("DELETE", `/api/mix-regions/${g.id}`), "Spot deleted");
  if (ok === undefined) return;
  if (RV.selRegion === g.id) RV.selRegion = null;
  rvLoadRegions();
}

// Resize (edge) or move (middle) a span in the strip; a click jumps to it.
function rvSpanDown(e, g, span, shade) {
  if (e.button !== 0 || !RV.dur) return;
  e.preventDefault();
  const strip = $("rv-spans");
  const grip = e.target.closest(".grip");
  const mode = grip ? (grip.classList.contains("l") ? "start" : "end") : "move";
  const x0 = e.clientX, ms0 = rvMsAt(strip, e.clientX), durMs = Math.round(RV.dur * 1000);
  const len = g.end_ms - g.start_ms;
  let s = g.start_ms, en = g.end_ms, moved = false;
  span.setPointerCapture(e.pointerId);
  const move = (ev) => {
    if (!moved && Math.abs(ev.clientX - x0) < SPAN_DRAG_PX) return;
    moved = true;
    const d = rvMsAt(strip, ev.clientX) - ms0;
    if (mode === "move") { s = Math.min(Math.max(0, g.start_ms + d), Math.max(0, durMs - len)); en = s + len; }
    else if (mode === "start") s = Math.min(Math.max(0, g.start_ms + d), g.end_ms - MIN_SPAN_MS);
    else en = Math.max(Math.min(durMs, g.end_ms + d), g.start_ms + MIN_SPAN_MS);
    rvPlace(span, s, en);
    rvPlace(shade, s, en);
    $("rv-scrub").textContent = `${fmtDuration(s / 1000)} – ${fmtDuration(en / 1000)}`;
    $("rv-scrub").hidden = false;
  };
  const end = async (ev) => {
    span.removeEventListener("pointermove", move);
    span.removeEventListener("pointerup", end);
    span.removeEventListener("pointercancel", end);
    $("rv-scrub").hidden = true;
    if (ev.type === "pointercancel") { rvPaintRegions(); return; }  // put it back
    if (!moved) { rvJumpRegion(g, false); return; }
    RV.selRegion = g.id;
    await guard(() => api("PUT", `/api/mix-regions/${g.id}`, { start_ms: s, end_ms: en }));
    rvLoadRegions();  // from the server either way: a refused edit snaps back
  };
  span.addEventListener("pointermove", move);
  span.addEventListener("pointerup", end);
  span.addEventListener("pointercancel", end);
}

// Mark mode: the shade layer over the bar takes the drag (the bar does not seek).
const regionLayer = $("rv-regions");
regionLayer.addEventListener("pointerdown", (e) => {
  if (e.button !== 0 || !rvMarking() || !RV.dur) return;
  e.preventDefault();
  regionLayer.setPointerCapture(e.pointerId);
  const a = rvMsAt(regionLayer, e.clientX);
  let b = a;
  const draft = el("div", { class: "rv-shade draft" });
  regionLayer.append(draft);
  const paint = () => {
    const s = Math.min(a, b), en = Math.max(a, b);
    rvPlace(draft, s, en);
    $("rv-scrub").textContent = `${fmtDuration(s / 1000)} – ${fmtDuration(en / 1000)}`;
    $("rv-scrub").hidden = false;
  };
  paint();
  const move = (ev) => { b = rvMsAt(regionLayer, ev.clientX); paint(); };
  const end = async (ev) => {
    regionLayer.removeEventListener("pointermove", move);
    regionLayer.removeEventListener("pointerup", end);
    regionLayer.removeEventListener("pointercancel", end);
    draft.remove();
    $("rv-scrub").hidden = true;
    const s = Math.min(a, b), en = Math.max(a, b);
    if (ev.type === "pointercancel" || en - s < MIN_SPAN_MS) return;  // a stray click draws nothing
    rvSetMarking(false);
    const r = await guard(() => api("POST", "/api/mix-regions", { track_id: RV.trackId, start_ms: s, end_ms: en }),
      `Spot marked ${fmtDuration(s / 1000)} – ${fmtDuration(en / 1000)}`);
    if (r === undefined) return;
    RV.selRegion = r.id;
    rvLoadRegions();
  };
  regionLayer.addEventListener("pointermove", move);
  regionLayer.addEventListener("pointerup", end);
  regionLayer.addEventListener("pointercancel", end);
});

$("rv-mark").addEventListener("click", () => rvSetMarking(!rvMarking()));

// ---- jump markers (#7344) --------------------------------------------------------
// The mixtape renderer writes <mix>.waypoints.json beside the mix (#7246); the
// server hands it over read-only. A marker's t_s is where to jump (1 s before a
// spoken clip, 5 s before a song change); at_s is the moment itself. Prev / Next
// are big buttons first (one hand on the trackball); [ and ] are a bonus.
const WP_PREV_GRACE_S = 2;   // Prev within 2 s after a marker goes to the one before it
const WP_ON_S = 0.1;         // the play head counts as "on" a marker this close after a jump
const WP_ICON = { clip: "🗣", handoff: "🎵", other: "•" };
const WP_KIND = { clip: "Spoken clip", handoff: "Song change", other: "Marker" };

async function rvLoadWaypoints() {
  const id = RV.trackId, gen = RV.gen;
  let r;
  try { r = await get(`/api/mix-waypoints?track_id=${id}`); }
  catch { r = null; }  // no markers (or a server without the route): the page works as before
  if (!r || id !== RV.trackId || gen !== RV.gen) return;  // an A -> B -> A switch: only the newest load paints
  RV.wps = Array.isArray(r.waypoints) ? r.waypoints : [];
  RV.wpCur = -2;
  rvPaintWaypoints();
}

function rvWpIndexAt(sec) {
  let i = -1;
  for (let k = 0; k < RV.wps.length && RV.wps[k].t_s <= sec + WP_ON_S; k++) i = k;
  return i;
}

// A marker past the playable end (an end-trimmed stream) can't be jumped to.
function rvWpPlayable(i) { return i >= 0 && i < RV.wps.length && RV.wps[i].t_s < RV.dur; }

function rvWpText(w, i) {  // i given: with the marker's length (pins); the Prev/Next line stays short for phones
  const len = i == null ? "" : ` · ${rvWpLen(i)}`;
  return `${fmtDuration(w.t_s)}${len} ${WP_ICON[w.kind] || "•"} ${w.label || WP_KIND[w.kind] || ""}`;
}

// #7639 how long a marker's moment lasts: the sidecar's own dur_s (a clip's length, or the incoming
// song's for a hand-off). An older sidecar without it: a hand-off runs to the next hand-off (the song),
// the last to the end of the mix; a clip gets the gap to the next event of any kind, an upper bound
// shown with ≤. Events go by at_s, not by jump time (a hand-off jumps 5 s early, a clip 1 s).
function rvWpLenS(i) {
  const w = RV.wps[i];
  if (w.dur_s > 0) return { s: w.dur_s, exact: true };
  let next = RV.dur || Infinity;
  for (const o of RV.wps) {
    if (o !== w && o.at_s > w.at_s && o.at_s < next && (w.kind !== "handoff" || o.kind === "handoff")) next = o.at_s;
  }
  if (!isFinite(next) || next <= w.at_s) return null;
  return { s: next - w.at_s, exact: w.kind === "handoff" };
}
function rvWpLen(i) {
  const d = rvWpLenS(i);
  return d ? `${d.exact ? "" : "≤ "}${fmtDuration(d.s)}` : "–";
}

function rvPaintWaypoints() {
  const wps = RV.wps, has = wps.length > 0;
  $("rv-wpsec").hidden = !has;
  $("rv-wpnav").hidden = !has;
  $("rv-wps").hidden = !has;
  const lines = $("rv-wplines"), pins = $("rv-wps"), list = $("rv-wplist");
  lines.replaceChildren();
  pins.replaceChildren();
  const ready = Boolean(RV.dur);
  const canNote = ready && rvCanRecord();
  list.replaceChildren(...wps.map((w, i) => el("li", { "data-i": i },
    el("button", { class: "rv-wprow", title: (ready ? "" : RV_WAIT + "\n") + `Play from ${fmtDuration(w.t_s)} (${WP_KIND[w.kind] || "Marker"} at ${fmtDuration(w.at_s)}, lasts ${rvWpLen(i)})`,
      disabled: !ready, onclick: () => rvJumpWaypoint(i, true) },
      el("span", { class: "tc" }, fmtDuration(w.t_s)),
      el("span", { class: "dur", title: w.kind === "handoff" ? "How long the next song plays" : "How long this clip lasts" }, `· ${rvWpLen(i)}`),  // #7639
      el("span", { "aria-hidden": "true" }, WP_ICON[w.kind] || "•"),
      el("span", { class: "lbl" }, w.label || WP_KIND[w.kind] || "")),
    el("button", { class: "rv-wpnote", disabled: !canNote,
      title: (canNote ? "" : (rvCanRecord() ? RV_WAIT : RV_NO_MIC) + "\n") + `Jump to ${fmtDuration(w.at_s)} and start a voice note there`,
      onclick: () => rvNoteAtWaypoint(i) }, "● Note"))));
  rvAble("rv-wp-prev", ready, RV_WAIT);
  rvAble("rv-wp-next", ready, RV_WAIT);
  if (ready) {
    for (let i = 0; i < wps.length; i++) {
      const w = wps[i], kind = w.kind === "handoff" ? "handoff" : "clip";
      const line = el("i", { class: kind });
      line.style.left = `${rvPct(w.t_s * 1000)}%`;
      lines.append(line);
      const pin = el("button", { class: kind, "data-i": i, title: rvWpText(w, i), "aria-label": rvWpText(w, i),
        onclick: () => rvJumpWaypoint(i, false) });
      pin.style.left = `${rvPct(w.t_s * 1000)}%`;
      pins.append(pin);
    }
  }
  RV.wpCur = -2;
  rvPaintWpCur();
}

// Highlight the marker the play head is in, and keep its row in view inside the list.
function rvPaintWpCur() {
  if (!RV.wps.length) return;
  const i = rvWpIndexAt(rvPos());
  if (i === RV.wpCur) return;
  RV.wpCur = i;
  for (const n of $("rv-wps").children) n.classList.toggle("cur", Number(n.dataset.i) === i);
  const list = $("rv-wplist");
  for (const li of list.children) li.classList.toggle("cur", Number(li.dataset.i) === i);
  $("rv-wp-now").textContent = i < 0
    ? `Before the first marker (${RV.wps.length} in this mix)`
    : `${i + 1} of ${RV.wps.length}: ${rvWpText(RV.wps[i])}`;
  const row = list.children[i];
  if (row) {
    const top = row.offsetTop;  // the list is position: relative
    if (top < list.scrollTop || top + row.offsetHeight > list.scrollTop + list.clientHeight) {
      list.scrollTop = Math.max(0, top - list.clientHeight / 3);
    }
  }
}

function rvJumpWaypoint(i, play) {
  const w = RV.wps[i];
  if (!w || !RV.dur) return;
  if (!rvWpPlayable(i)) { toast("That marker is past the end of this mix."); return; }
  rvSeekTo(w.t_s * 1000);
  if (play && RV.audio && RV.audio.paused) rvTogglePlay();
}

// By index from the marker the play head is in, so markers close together are
// never skipped. Prev goes back to the start of the current marker when the
// play head is more than WP_PREV_GRACE_S past it, else to the one before.
function rvStepWaypoint(dir) {
  if (!RV.wps.length || !RV.dur) return;
  const now = rvPos(), cur = rvWpIndexAt(now);
  let i;
  if (dir > 0) i = cur + 1;
  else i = cur >= 0 && now - RV.wps[cur].t_s > WP_PREV_GRACE_S ? cur : cur - 1;
  if (!rvWpPlayable(i)) { toast(dir > 0 ? "No more markers after this." : "No markers before this."); return; }
  rvJumpWaypoint(i, false);
}

// A row's Note: jump to the moment itself (at_s) and record there, click-to-stop.
function rvNoteAtWaypoint(i) {
  const w = RV.wps[i];
  if (!w) return;
  if (REC.state !== "idle") {  // a second press finishes the note
    if (REC.trackId === RV.trackId) rvStopNote();
    else toast("The mic is still closing from the last mix; try again in a moment.");
    return;
  }
  if (!rvCanRecord()) { toast("Voice notes only work at the localhost address."); return; }
  if (w.at_s >= RV.dur) { toast("That moment is past the end of this mix."); return; }
  rvSeekTo(w.at_s * 1000);
  notePress();
  if (REC.state !== "idle") { REC.mode = "toggle"; rvPaintRec(); }
}

$("rv-wp-prev").addEventListener("click", () => rvStepWaypoint(-1));
$("rv-wp-next").addEventListener("click", () => rvStepWaypoint(1));

document.addEventListener("keydown", (e) => {
  if (RV.trackId === null || e.repeat) return;
  const t = e.target;
  if (t && ((t.tagName === "INPUT" && t.type !== "range") || t.tagName === "TEXTAREA" || t.isContentEditable)) return;
  if (e.code === "Space") { e.preventDefault(); rvTogglePlay(); return; }
  if (e.ctrlKey || e.metaKey || e.altKey) return;  // Ctrl+R still reloads the page
  if (e.code === "KeyR") { e.preventDefault(); rvSetMarking(!rvMarking()); }
  else if (e.code === "Escape") rvSetMarking(false);
  else if (e.code === "KeyN") { e.preventDefault(); rvStepRegion(1); }
  else if (e.code === "KeyP") { e.preventDefault(); rvStepRegion(-1); }
  else if (e.code === "BracketRight") { e.preventDefault(); rvStepWaypoint(1); }
  else if (e.code === "BracketLeft") { e.preventDefault(); rvStepWaypoint(-1); }
  else if ((e.code === "Delete" || e.code === "Backspace") && RV.selRegion !== null) {
    e.preventDefault();
    const g = RV.regions.find((x) => x.id === RV.selRegion);
    if (g) rvDeleteRegion(g);
  }
});

reviewBoot();
