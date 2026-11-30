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
  $("rv-seek").disabled = true;
  $("rv-play").disabled = true;
  $("rv-note").disabled = true;
  rvPaintTime();

  const secure = rvCanRecord();
  $("rv-insecure").hidden = secure;
  if (!secure) {
    const port = location.port ? `:${location.port}` : "";
    $("rv-local-link").href = `${location.protocol}//localhost${port}/web/#review=${id}`;
  }

  const t = await guard(() => get(`/api/music/tracks/${id}`));
  if (gen !== RV.gen) return;
  if (!t) { $("rv-load").textContent = "That mix isn't in the library."; return; }
  RV.title = t.title;
  $("rv-title").textContent = `Review: ${t.title}`;
  document.title = `Review: ${t.title}`;
  rvLoadNotes();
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
  RV.gen++;  // any load still running for the old track stops
}

function closeReview(clearHash) {
  rvTeardown();
  RV.trackId = null;
  document.body.classList.remove("reviewing");
  $("review-view").hidden = true;
  document.title = "Audiplex";
  if (clearHash && rvHashId() !== null) history.replaceState(null, "", location.pathname + location.search);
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
    if (gen === RV.gen) load.textContent = "Can't reach the server.";
    return;
  }
  if (r.status === 401) { signOut("Your sign-in expired. Please sign in again."); return; }
  if (!r.ok) { if (gen === RV.gen) load.textContent = `Couldn't load the mix (${r.status}).`; return; }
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
  a.addEventListener("loadedmetadata", () => {
    if (a !== RV.audio) return;
    RV.dur = a.duration || 0;
    const seek = $("rv-seek");
    seek.max = String(Math.round(RV.dur * 1000));
    seek.disabled = false;
    $("rv-play").disabled = false;
    $("rv-note").disabled = !rvCanRecord();
    load.textContent = "";
    rvPaintTime();
    rvPaintTicks();
  });
  a.addEventListener("timeupdate", () => { if (a === RV.audio) rvPaintTime(); });
  a.addEventListener("play", rvPaintPlay);
  a.addEventListener("pause", rvPaintPlay);
  a.addEventListener("error", () => { if (a === RV.audio) load.textContent = "This browser can't play the mix file."; });
  RV.audio = a;
  a.src = RV.url;
}

function rvPos() { return RV.audio ? RV.audio.currentTime : 0; }

function rvSeekTo(ms) {
  if (!RV.audio || !RV.dur) return;
  RV.audio.currentTime = Math.min(RV.dur, Math.max(0, ms / 1000));
  rvPaintTime();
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

$("rv-seek").addEventListener("wheel", (e) => {
  const seek = $("rv-seek");
  if (seek.disabled || !Number(seek.max)) return;
  e.preventDefault();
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
    el("button", { onclick: () => rvRetry(u) }, "Retry")));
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
  if (RV.audio) { REC.prevVol = RV.audio.volume; RV.audio.volume = Math.min(REC.prevVol, DUCK); }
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
  if (RV.audio && REC.prevVol !== null) RV.audio.volume = REC.prevVol;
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

document.addEventListener("keydown", (e) => {
  if (RV.trackId === null || e.repeat) return;
  if (e.target && (e.target.tagName === "INPUT" && e.target.type !== "range")) return;
  if (e.code === "Space") { e.preventDefault(); rvTogglePlay(); }
});

reviewBoot();
