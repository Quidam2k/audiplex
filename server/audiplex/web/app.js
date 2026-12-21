// Audiplex browser UI (#2806). Vanilla JS, no build step, no external code.
//
// SECURITY: library metadata (titles, names, paths) is untrusted. Every piece
// of it reaches the DOM through el()/textContent, never through HTML parsing.
// The owner's token lives in localStorage, and "Sign out" clears it.
"use strict";

const TOKEN_KEY = "audiplex.token";
const $ = (id) => document.getElementById(id);

const state = {
  tab: "library",
  view: null,          // function that re-renders the current view
  crumbs: [],          // [{label, go}]
  favorites: new Set(), // "type:key"
  ratings: new Map(),  // track id -> stars
  playlists: [],
  buckets: [],         // #11055 DJ buckets
  mixIds: new Set(),   // #7649 tracks that are mixes (they get a Review button)
};

// ---- DOM helpers ----------------------------------------------------------

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (k === "class") node.className = v;
    else node.setAttribute(k, v === true ? "" : String(v));
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

function toast(msg) {
  const t = $("toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.remove("show"), 2500);
}

// #5656: "N tracks · total length", the same line on the bucket and the playlist page
function trackTotals(tracks) {
  return `${tracks.length} tracks · ${fmtDuration(tracks.reduce((s, t) => s + (t.duration_seconds || 0), 0))}`;
}

function fmtDuration(seconds) {
  const s = Math.max(0, Math.round(seconds || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}`
           : `${m}:${String(sec).padStart(2, "0")}`;
}

// ---- API ------------------------------------------------------------------

function token() {
  try { return localStorage.getItem(TOKEN_KEY); } catch { return null; }
}

async function api(method, path, body) {
  const headers = { Authorization: `Bearer ${token()}` };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const r = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  if (r.status === 401) {
    signOut("Your sign-in expired. Please sign in again.");
    throw new Error("unauthorized");
  }
  if (!r.ok) {
    let detail = r.statusText;
    try { detail = (await r.json()).detail || detail; } catch { /* not JSON */ }
    throw new Error(`${r.status}: ${detail}`);
  }
  return r.status === 204 ? null : r.json();
}

const get = (p) => api("GET", p);
const q = encodeURIComponent;

async function guard(fn, okMsg) {
  try {
    const out = await fn();
    if (okMsg) toast(okMsg);
    return out;
  } catch (e) {
    if (e.message !== "unauthorized") toast(`Failed: ${e.message}`);
    return undefined;
  }
}

// ---- sign in / out ---------------------------------------------------------

function showLogin(msg) {
  $("app-view").hidden = true;
  $("device-box").hidden = true;
  $("signout").hidden = true;
  $("np").hidden = true;
  $("login-view").hidden = false;
  $("login-error").textContent = msg || "";
  $("username").focus();
}

function signOut(msg) {
  try { localStorage.removeItem(TOKEN_KEY); } catch { /* storage blocked */ }
  showLogin(msg);
}

$("login-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  $("login-error").textContent = "";
  const r = await fetch("/api/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: $("username").value.trim(), password: $("password").value }),
  }).catch(() => null);
  if (!r || !r.ok) {
    $("login-error").textContent = r && r.status === 401 ? "Wrong username or password." : "Can't reach the server.";
    return;
  }
  const { token: t } = await r.json();
  try { localStorage.setItem(TOKEN_KEY, t); } catch { /* storage blocked: this tab only */ }
  $("password").value = "";
  start();
});

$("signout").addEventListener("click", () => signOut("Signed out."));

// ---- devices (a remote, unless "This browser" is picked: renderer.js, #7650) ----

async function loadDevices() {
  const data = await guard(() => get("/api/playback/devices"));
  if (!data) return;
  const sel = $("device");
  const active = data.active_device_id;
  // #7650: this tab is offered as "This browser"; other tabs that closed are left out.
  const here = typeof rdHere === "function" ? rdHere() : null;
  const others = data.devices.filter((d) => (!here || d.id !== here.id) &&
    !(d.type === "web" && !d.connected && d.id !== active));
  sel.replaceChildren(
    el("option", { value: "", disabled: true, selected: !active }, "Choose a device"),
    ...others.map((d) =>
      el("option", { value: d.id, selected: d.id === active },
        `${d.name || d.id}${d.connected ? "" : " (offline)"}`)),
    here && el("option", { value: here.id, selected: here.id === active, title: here.title }, here.label),
    ...(typeof rdNameOption === "function" ? [rdNameOption()] : []).map((o) =>  // #2021
      el("option", { value: o.value, title: o.title }, o.label)),
  );
  sel.title = here && here.id === active ? here.title :
    "Which device plays when you press play in the library (the review page always plays here, in this tab)";
  $("device-box").hidden = false;
  if (typeof rdSync === "function") rdSync(data);  // #7650
}

$("device").addEventListener("change", async (ev) => {
  const id = ev.target.value;
  if (typeof rdNameOption === "function" && id === rdNameOption().value) {  // #2021
    if (!rdNameThis()) loadDevices();  // cancelled: put the selection back
    return;
  }
  if (typeof rdHere === "function" && id === rdHere().id) {  // #7650
    await rdChoose();
    return loadDevices();
  }
  await guard(() => api("POST", `/api/playback/devices/${q(id)}/activate`),
    `Playback moved to ${ev.target.selectedOptions[0].textContent}`);
  loadDevices();
});

async function sendPlay(type, trackIds) {
  if (!trackIds.length) return toast("Nothing to play.");
  const label = type === "play_now" ? "Playing" : "Queued";
  await guard(() => api("POST", "/api/playback/command", { type, payload: { track_ids: trackIds } }),
    `${label} ${trackIds.length} track${trackIds.length === 1 ? "" : "s"}`);
}

// ---- favorites, ratings, playlists caches ----------------------------------

async function loadCaches() {
  const [favs, ratings, playlists] = await Promise.all([
    guard(() => get("/api/music/favorites")),
    guard(() => get("/api/music/ratings")),
    guard(() => get("/api/music/playlists")),
  ]);
  state.favorites = new Set((favs || []).map((f) => `${f.entity_type}:${f.entity_key}`));
  state.ratings = new Map((ratings || []).map((r) => [r.track_id, r.rating]));
  state.playlists = playlists || [];
  loadMixIds();  // #7649 in the background: rows get their Review button on the next paint
}

// ---- #7649 Mixes: the way into review without a link --------------------------

async function loadMixes() {
  try {
    const r = await get("/api/mix-waypoints/mixes");
    state.mixIds = new Set(r.mixes.map((m) => m.track_id));
    return r.mixes;
  } catch (e) {
    return e.message === "unauthorized" ? undefined : { error: e.message };
  }
}

async function loadMixIds() { await loadMixes(); }

function openReviewOf(id) {
  // The entry carries this view's id, so Back after closing review lands on the list it came from.
  history.pushState({ v: nav.cur }, "", `#review=${id}`);
  reviewBoot();
}

function reviewButton(id, size) {
  return el("button", {
    class: size === "small" ? "review-btn small" : "review-btn",
    title: "Open this mix in review: it plays here in this tab, and you can leave voice notes and mark spots",
    onclick: () => openReviewOf(id),
  }, size === "small" ? "Review" : "▶ Review");
}

async function showMixes() {
  const mixes = await loadMixes();
  if (mixes === undefined || state.view !== showMixes) return;
  setCrumbs([{ label: "Mixes" }]);
  if (mixes.error) {
    return render(el("p", { class: "error" },
      `Can't load the mixes (${mixes.error}). If this just shipped, the server needs a restart first.`));
  }
  if (!mixes.length) {
    return render(el("p", { class: "muted" },
      "No mixes yet: a mix shows here once it's in a Mixtapes folder in the library, or once you've left a note on it."));
  }
  const ago = (iso) => (iso ? new Date(iso.endsWith("Z") || iso.includes("+") ? iso : `${iso}Z`).toLocaleDateString() : "");
  render([
    el("p", { class: "muted" }, "Newest first. Review plays the mix here in this tab (not on the phone). Voice notes work at the localhost address on Solace."),
    el("ul", { class: "list mixes" }, mixes.map((m) => el("li", { class: "mix", "data-filter": m.title.toLowerCase() },
      el("div", { class: "meta" },
        el("span", { class: "title" }, m.title),
        el("span", { class: "sub" }, [
          `added ${ago(m.added_at)}`,
          fmtDuration(m.duration_seconds),
          `${m.note_count} note${m.note_count === 1 ? "" : "s"}`,
          m.region_count ? `${m.region_count} spot${m.region_count === 1 ? "" : "s"}` : null,
          m.has_waypoints ? "markers" : null,
        ].filter(Boolean).join(" · "))),
      reviewButton(m.track_id)))),
  ]);
}

function favButton(type, key) {
  const id = `${type}:${key}`;
  const btn = el("button", { class: "icon fav", "aria-label": "Favorite", title: "Favorite" });
  const paint = () => {
    const on = state.favorites.has(id);
    btn.textContent = on ? "★" : "☆";
    btn.setAttribute("aria-pressed", on ? "true" : "false");
  };
  btn.addEventListener("click", async () => {
    const on = state.favorites.has(id);
    const ok = await guard(() => on
      ? api("DELETE", `/api/music/favorites/${q(type)}/${q(key)}`)
      : api("POST", "/api/music/favorites", { entity_type: type, entity_key: String(key) }));
    if (ok === undefined) return;
    if (on) state.favorites.delete(id); else state.favorites.add(id);
    paint();
  });
  paint();
  return btn;
}

function ratingSelect(trackId) {
  const sel = el("select", { class: "rating", "aria-label": "Rating" },
    el("option", { value: "0" }, "–"),
    [1, 2, 3, 4, 5].map((n) => el("option", { value: n }, `${n}★`)));
  sel.value = String(state.ratings.get(trackId) || 0);
  sel.addEventListener("change", async () => {
    const n = Number(sel.value);
    const ok = await guard(() => n
      ? api("PUT", `/api/music/tracks/${trackId}/rating`, { rating: n })
      : api("DELETE", `/api/music/tracks/${trackId}/rating`));
    if (ok === undefined) { sel.value = String(state.ratings.get(trackId) || 0); return; }
    if (n) state.ratings.set(trackId, n); else state.ratings.delete(trackId);
  });
  return sel;
}

// Add-to-playlist dialog
let pickIds = [];
async function pickPlaylist(trackIds, exceptId) {
  pickIds = trackIds;
  const list = $("pick-list");
  list.replaceChildren(...state.playlists.filter((p) => p.id !== exceptId).map((p) =>  // #7096 not into itself
    el("button", {
      type: "button", class: "pick",
      onclick: async () => {
        $("pick-playlist").close();
        const ok = await guard(() => api("POST", `/api/music/playlists/${p.id}/tracks`, { track_ids: pickIds }),
          `Added to ${p.name}`);
        if (ok) await refreshPlaylists();
      },
    }, `${p.name} (${p.track_count})`)));
  if (!state.playlists.length) list.append(el("p", { class: "muted" }, "No playlists yet."));
  $("pick-new").value = "";
  openDialog($("pick-playlist"));  // #3696
}

$("pick-create").addEventListener("click", async (ev) => {
  ev.preventDefault();
  const name = $("pick-new").value.trim();
  if (!name) return toast("Give the playlist a name.");
  $("pick-playlist").close();
  const ok = await guard(() => api("POST", "/api/music/playlists", { name, track_ids: pickIds }),
    `Created ${name}`);
  if (ok) await refreshPlaylists();
});

async function refreshPlaylists() {
  state.playlists = (await guard(() => get("/api/music/playlists"))) || state.playlists;
}

// ---- DJ buckets (#11055) ----------------------------------------------------
// Same store the DJ tools and the ride lanes read (audiplex_mcp/buckets.py).

let pickBucketIds = [];
async function pickBucket(trackIds, exceptName) {
  pickBucketIds = trackIds;
  await refreshBuckets();
  const list = $("pick-bucket-list");
  list.replaceChildren(...state.buckets.filter((b) => b.name !== exceptName).map((b) =>  // #7096 not into itself
    el("button", {
      type: "button", class: "pick",
      onclick: async () => {
        $("pick-bucket").close();
        await addToBucket(b.name, pickBucketIds);
      },
    }, `${b.name} (${b.track_count})`)));
  if (!state.buckets.length) list.append(el("p", { class: "muted" }, "No buckets yet."));
  $("pick-bucket-new").value = "";
  openDialog($("pick-bucket"));
}

async function addToBucket(name, trackIds) {
  const r = await guard(() => api("POST", `/api/dj/buckets/${q(name)}/tracks`, { track_ids: trackIds }));
  if (!r) return null;
  const dup = r.skipped_duplicates ? `, ${r.skipped_duplicates} already in it` : "";
  toast(`Added ${r.added} to ${r.name}${dup}`);
  await refreshBuckets();
  return r;
}

$("pick-bucket-create").addEventListener("click", async (ev) => {
  ev.preventDefault();
  const name = $("pick-bucket-new").value.trim();
  if (!name) return toast("Give the bucket a name.");
  $("pick-bucket").close();
  const b = await guard(() => api("POST", "/api/dj/buckets", { name, description: "" }));
  if (b) await addToBucket(b.name, pickBucketIds);
});

async function refreshBuckets() {
  state.buckets = (await guard(() => get("/api/dj/buckets"))) || state.buckets;
}

async function showBuckets() {
  await refreshBuckets();
  setCrumbs([{ label: "Buckets" }]);
  const name = el("input", { placeholder: "New bucket name", "aria-label": "New bucket name", id: "new-bucket" });
  const desc = el("input", { placeholder: "What it's for (optional)", "aria-label": "Bucket description", id: "new-bucket-desc" });
  render([
    el("p", { class: "muted" }, "Buckets are the DJ's themed song pools. Add songs or whole folders from Folders, an album, or search."),
    el("form", {
      class: "actions",
      onsubmit: async (ev) => {
        ev.preventDefault();
        const n = name.value.trim();
        if (!n) return;
        const b = await guard(() => api("POST", "/api/dj/buckets", { name: n, description: desc.value.trim() }), `Created ${n}`);
        if (b) withView(() => showBucket(b.name));
      },
    }, name, desc, el("button", { type: "submit" }, "Create")),
    el("ul", { class: "list" }, state.buckets.map((b) =>
      linkRow(b.name, [`${b.track_count} tracks`, b.description].filter(Boolean).join(" · "),
        () => withView(() => showBucket(b.name))))),
  ]);
}

async function showBucket(name) {
  const b = await guard(() => get(`/api/dj/buckets/${q(name)}`));
  if (!b) return;
  setCrumbs([{ label: "Buckets", go: () => withView(showBuckets) }, { label: b.name }]);
  const tracks = b.tracks.map((t) => ({ ...t, id: t.track_id }));
  const ids = tracks.filter((t) => !t.missing).map((t) => t.id);
  const again = () => withView(() => showBucket(b.name), { replace: true });
  state.renderTarget = { kind: "bucket", name: b.name, label: b.name };  // #7096 a drop target
  render([
    b.description ? el("p", { class: "sub" }, b.description) : null,
    el("p", { class: "muted" }, trackTotals(tracks)),  // #5656
    actionBar(ids, [
      el("button", {
        onclick: async () => {
          const d = prompt("What this bucket is for", b.description || "");
          if (d && d.trim()) {
            const ok = await guard(() => api("PUT", `/api/dj/buckets/${q(b.name)}`, { description: d.trim() }), "Saved");
            if (ok) again();
          }
        },
      }, "Describe"),
      el("button", {
        class: "danger",
        onclick: async () => {
          if (!confirm(`Delete the bucket "${b.name}"? The songs stay in your library.`)) return;
          const ok = await guard(() => api("DELETE", `/api/dj/buckets/${q(b.name)}`), "Bucket deleted");
          if (ok) withView(showBuckets, { replace: true });
        },
      }, "Delete bucket"),
    ], { bucketName: b.name }),
    addSongsBox(`bucket:${b.name}`, b.name, new Set(tracks.map((t) => t.id)), (add) => addToBucket(b.name, add), again),
    trackList(tracks, (t) => [
      t.missing ? el("span", { class: "muted" }, "not in library") : null,
      el("button", {
        class: "icon", title: "Remove from bucket", "aria-label": "Remove from bucket",
        onclick: async () => {
          const ok = await guard(() => api("DELETE", `/api/dj/buckets/${q(b.name)}/tracks`, { track_ids: [t.id] }), "Removed");
          if (ok) again();
        },
      }, "✕"),
    ]),
  ]);
}

// ---- DJ sets (#6730) ----
function setLastSeg(query) {
  const qy = String(query || "").replace(/[\/\\]+$/, "");
  return qy.replace(/\\/g, "/").split("/").pop() || qy;
}

function laneLabel(s) {
  const qy = String(s.query || "").replace(/[\/\\]+$/, "");
  return String(s.label || qy.replace(/\\/g, "/").split("/").pop() || s.kind || "source");
}

function laneWhat(s) {
  if (s.kind === "bucket") {
    const b = (state.buckets || []).find((x) => x.name === s.query);
    return b ? `bucket · ${b.track_count} songs` : "bucket";
  }
  if (s.kind === "folder") return `folder · ${setLastSeg(s.query)}`;
  if (s.kind === "folder_match") return `folders matching "${s.query}"`;
  if (s.kind === "tracks") {
    const n = (s.ids || []).length || String(s.query || "").split(",").filter(Boolean).length;
    return `${n} picked songs`;
  }
  return s.kind;
}

async function showSets() {
  await refreshBuckets();
  state.sets = (await guard(() => get("/api/playback/mix-specs"))) || state.sets || [];
  setCrumbs([{ label: "Sets" }]);
  const buckets = state.buckets || [];
  const nameInput = el("input", { type: "text", placeholder: "New set name", "aria-label": "New set name" });
  const boxes = buckets.map((b) => ({ b, box: el("input", { type: "checkbox" }) }));

  const create = async (ev) => {
    ev.preventDefault();
    const name = nameInput.value.trim();
    if (!name) return toast("Give the set a name.");
    const picked = boxes.filter((x) => x.box.checked).map((x) => x.b);
    if (!picked.length) return toast("Tick at least one bucket.");
    const taken = (state.sets || []).some((x) => String(x.name).trim().toLowerCase() === name.toLowerCase());
    if (taken) return toast(`A set called ${name} already exists.`);
    const sources = picked.map((b) => ({ kind: "bucket", query: b.name, label: `bucket: ${b.name}` }));
    const res = await guard(() => api("POST", "/api/playback/mix-specs", { name, request_text: "", sources }), "Set created");
    if (res) withView(() => showSet(name));
  };

  render([
    el("p", { class: "muted" }, "A set is what the DJ plays from: a few lanes (mostly buckets), taking turns. Open one to change how many turns each lane gets."),
    el("ul", { class: "list" }, (state.sets || []).map((set) => {
      const names = (set.sources || []).filter((s) => s.kind === "bucket").map((s) => s.query);
      const sub = `${(set.sources || []).length} lanes` + (names.length ? ` · ${names.join(", ")}` : "");
      return linkRow(set.name, sub, () => withView(() => showSet(set.name)));
    })),
    el("h3", {}, "New set from buckets"),
    buckets.length
      ? el("form", { onsubmit: create },
          el("div", { class: "actions" }, nameInput, el("button", { type: "submit" }, "Create set")),
          el("fieldset", {},
            el("legend", {}, "Buckets to include"),
            boxes.map(({ b, box }) => el("div", {}, el("label", {}, box, ` ${b.name} (${b.track_count})`)))))
      : el("p", { class: "muted" }, "No buckets yet. Make one on the Buckets tab."),
  ]);
}

async function showSet(name) {
  await refreshBuckets();
  const s = await guard(() => get(`/api/playback/mix-specs/${q(name)}`));
  if (!s) return;
  setCrumbs([{ label: "Sets", go: () => withView(showSets) }, { label: s.name }]);
  const again = () => withView(() => showSet(s.name), { replace: true });
  const path = `/api/playback/mix-specs/${q(s.name)}`;
  const sources = s.sources || [];

  const laneRow = (src) => {
    const label = laneLabel(src);
    const text = [el("span", { class: "title" }, label), el("span", { class: "sub" }, laneWhat(src))];
    const left = src.kind === "bucket"
      ? el("button", { class: "row-link", type: "button", onclick: () => withView(() => showBucket(src.query)) }, text)
      : el("span", { class: "row-link" }, text);
    const turns = Math.min(5, Math.max(1, Number(src.turns) || 1));
    const sel = el("select", { "aria-label": `Turns for ${label}`,
      onchange: async (ev) => {
        const n = Number(ev.target.value);
        const r = await guard(() => api("PATCH", path, { lane_turns: { [label]: n } }));
        if (!r) return;
        // #6730 a server from before turns existed answers 200 but drops them: say so, don't claim "Saved"
        const kept = (r.sources || []).find((x) => laneLabel(x) === label);
        toast(kept && (Number(kept.turns) || 1) === n ? "Saved" : "Not saved: the server needs a restart for turns.");
      } },
      [1, 2, 3, 4, 5].map((n) => el("option", { value: String(n), selected: n === turns }, `${n} ${n === 1 ? "turn" : "turns"}`)));
    const remove = el("button", { class: "icon danger", type: "button", title: "Remove this lane", "aria-label": "Remove this lane",
      onclick: async () => {
        if (!confirm(`Remove "${label}" from ${s.name}? The songs stay in your library.`)) return;
        const r = await guard(() => api("PATCH", path, { remove_sources: [src.label || src.query || label] }), "Removed");
        if (r !== undefined) again();
      } }, "✕");
    return el("li", { class: "link-row lane-row" }, left, el("div", { class: "row-actions" }, sel, remove));
  };

  const inSet = new Set(sources.filter((x) => x.kind === "bucket").map((x) => x.query));
  const free = (state.buckets || []).filter((b) => !inSet.has(b.name));
  const pick = el("select", { "aria-label": "Bucket to add" },
    el("option", { value: "" }, "Add a bucket…"),
    free.map((b) => el("option", { value: b.name }, b.name)));
  const addLane = async () => {
    const bn = pick.value;
    if (!bn) return toast("Pick a bucket to add.");
    const src = { kind: "bucket", query: bn, label: `bucket: ${bn}` };
    const r = await guard(() => api("PATCH", path, { add_sources: [src] }), "Added");
    if (r !== undefined) again();
  };

  render([
    el("p", { class: "muted" }, "Turns: how many songs a lane gets each time round. 1 everywhere means plain rotation. Changes reach the set right away if it is playing."),
    sources.length ? el("ul", { class: "list" }, sources.map(laneRow)) : el("p", { class: "muted" }, "No lanes yet."),
    free.length
      ? el("div", { class: "actions" }, pick, el("button", { type: "button", onclick: addLane }, "Add lane"))
      : el("p", { class: "muted" }, "Every bucket is already in this set."),
  ]);
}

// ---- rendering --------------------------------------------------------------

function setCrumbs(crumbs) {
  state.crumbs = crumbs;
  $("crumbs").replaceChildren(...crumbs.map((c, i) =>
    i === crumbs.length - 1
      ? el("span", { class: "crumb current" }, c.label)
      : el("button", { class: "crumb link", onclick: c.go }, c.label)));
}

function render(nodes) {
  state.leftTarget = state.renderTarget || null;  // #7096 set just before render() by showBucket/showPlaylist
  state.renderTarget = null;
  $("content").replaceChildren(...[nodes].flat().filter((n) => n != null));  // #11055 a null child printed "null"
}

function actionBar(trackIds, extra, opts = {}) {
  // #7096 the labels say a picker opens; inside a bucket the bucket button copies elsewhere
  return el("div", { class: "actions" },
    el("button", { onclick: () => sendPlay("play_now", trackIds) }, "Play all"),
    el("button", { onclick: () => sendPlay("queue", trackIds) }, "Queue all"),
    el("button", { onclick: () => pickPlaylist(trackIds, opts.playlistId) }, opts.playlistId != null ? "Copy to another playlist…" : "Add to a playlist…"),
    el("button", { onclick: () => pickBucket(trackIds, opts.bucketName) }, opts.bucketName != null ? "Copy to another bucket…" : "Add to a bucket…"),  // #11055
    extra || []);
}

function trackRow(t, extra) {
  return el("li", { class: "track", "data-filter": `${t.title} ${t.artist_name || ""}`.toLowerCase(), "data-track-id": t.id,
    draggable: isSide() ? "true" : null },  // #7096 slice B
    el("input", { type: "checkbox", class: "sel", "aria-label": `Select ${t.title}` }),  // shown side by side only
    el("div", { class: "meta" },
      el("span", { class: "title" }, t.title),
      el("span", { class: "sub" }, `${t.artist_name || ""} · ${fmtDuration(t.duration_seconds)}`)),
    el("div", { class: "row-actions" },
      favButton("track", t.id),
      ratingSelect(t.id),
      el("button", { class: "icon", title: "Play", "aria-label": "Play", onclick: () => sendPlay("play_now", [t.id]) }, "▶"),
      el("button", { class: "icon", title: "Queue", "aria-label": "Queue", onclick: () => sendPlay("queue", [t.id]) }, "+"),
      el("button", { class: "icon", title: "Add to a playlist…", "aria-label": "Add to a playlist", onclick: () => pickPlaylist([t.id]) }, "≡"),
      el("button", { class: "icon", title: "Add to a bucket…", "aria-label": "Add to a bucket", onclick: () => pickBucket([t.id]) }, "🪣"),  // #11055, #7096
      el("button", { class: "icon", title: "Music video", "aria-label": "Music video", onclick: () => openMusicVideo(t) }, "🎬"),
      state.mixIds.has(t.id) ? reviewButton(t.id, "small") : null,  // #7649
      extra || []));
}

function trackList(tracks, extraFor) {
  if (!tracks.length) return el("p", { class: "muted" }, "No tracks.");
  return el("ol", { class: "tracks" }, tracks.map((t, i) => trackRow(t, extraFor && extraFor(t, i))));
}

// ---- #7096 "Add songs" inside an open bucket or playlist -----------------------
// Its own search box over /api/music/search; songs already in the target show a
// tick instead of +. Adding re-renders the view in place (no new history entry)
// and the box comes back open on the same search, so he can keep adding.
// add(ids) resolves truthy on success; refresh() re-renders the view, and runs
// only if he is still on the view that started the add.

const addSongs = { key: null, text: "" };

function addSongsBox(key, label, have, add, refresh) {
  const reopen = addSongs.key === key;
  const box = el("input", {
    type: "search", class: "filter add-songs-q", autocomplete: "off",
    placeholder: `Search for songs to add to ${label}`, "aria-label": `Search for songs to add to ${label}`,
  });
  const results = el("div", { class: "add-songs-results" });
  let seq = 0;
  let timer = null;
  let busy = false;
  const doAdd = async (trackIds) => {
    if (busy) return;  // one add at a time: a double-click must not add twice
    busy = true;
    results.classList.add("busy");
    for (const btn of results.querySelectorAll("button")) btn.disabled = true;
    const at = nav.cur;
    const ok = await add(trackIds);
    if (ok && nav.cur === at && document.body.contains(details)) refresh();
    else {
      busy = false;
      results.classList.remove("busy");
      run();
    }
  };
  const run = async () => {
    const text = box.value.trim();
    const mine = ++seq;
    if (text.length < 2) { results.replaceChildren(); return; }
    const r = await guard(() => get(`/api/music/search?q=${q(text)}&limit=50`));
    if (!r || mine !== seq || busy) return;
    const fresh = r.tracks.filter((t) => !have.has(t.id));
    const row = (t) => el("li", { class: "track" },
      el("div", { class: "meta" },
        el("span", { class: "title" }, t.title),
        el("span", { class: "sub" }, `${t.artist_name || ""} · ${fmtDuration(t.duration_seconds)}`)),
      el("div", { class: "row-actions" }, have.has(t.id)
        ? el("span", { class: "muted", title: `Already in ${label}` }, "✓ in it")
        : el("button", { class: "icon", title: `Add to ${label}`, "aria-label": `Add ${t.title} to ${label}`, onclick: () => doAdd([t.id]) }, "+")));
    results.replaceChildren(...(r.tracks.length
      ? [el("div", { class: "actions" },
        el("button", { disabled: !fresh.length, onclick: () => doAdd(fresh.map((t) => t.id)) },
          fresh.length ? `Add all ${fresh.length}` : "All already in it")),
      el("ol", { class: "tracks" }, r.tracks.map(row))]
      : [el("p", { class: "muted" }, `No songs match "${text}".`)]));
  };
  box.addEventListener("input", () => {
    ++seq;  // a response for the old text must not land
    results.replaceChildren();  // and nothing from the old text stays clickable
    if (addSongs.key === key) addSongs.text = box.value;
    clearTimeout(timer);
    timer = setTimeout(run, 300);
  });
  const details = el("details", { class: "add-songs" },
    el("summary", {}, "Add songs"), box, results);
  details.addEventListener("toggle", () => {
    if (details.open) {
      addSongs.key = key;
      addSongs.text = box.value;
      box.focus({ preventScroll: true });
    } else if (addSongs.key === key) addSongs.key = null;
  });
  if (reopen) {
    details.open = true;
    box.value = addSongs.text;
    run();
  }
  return details;
}

function linkRow(label, sub, go, fav) {
  return el("li", { class: "link-row", "data-filter": `${label} ${sub || ""}`.toLowerCase() },
    el("button", { class: "row-link", onclick: go },
      el("span", { class: "title" }, label), sub ? el("span", { class: "sub" }, sub) : null),
    fav || null);
}

// ---- history (#3696): browser Back steps through the app's own views ----------
//
// Every view change goes through withView(), which pushes one history entry and
// remembers the view's render function in memory (views are closures, so there
// is no URL routing; after a reload Back leaves the page as before). An open
// dialog owns one extra entry: Back closes it, and closing it any other way
// pops that entry. history.back() is async, so withView() waits for that pop
// before pushing, which keeps the stack from losing or doubling an entry.

const nav = { views: new Map(), seq: 0, cur: 0, pendingBack: null, resolveBack: null };

function navRecord(fn, replace) {
  const first = !nav.cur;
  const id = replace && !first ? nav.cur : ++nav.seq;
  nav.views.set(id, { fn, tab: state.tab });
  history[replace || first ? "replaceState" : "pushState"]({ v: id }, "");
  nav.cur = id;
}

async function withView(fn, opts = {}) {
  if (nav.pendingBack) await nav.pendingBack;
  if (!opts.replace) addSongs.key = null;  // #7096 a new view starts with its Add songs box shut
  if (!opts.fromHistory) navRecord(fn, opts.replace);
  state.view = fn;
  state.leftTarget = null;  // #7096 showBucket/showPlaylist set it again
  selAnchor.left = null;
  clearInterval(state.videoTimer);
  $("content").replaceChildren(el("p", { class: "muted" }, "Loading…"));
  await fn();
  paintSelBar("left");
  paintSelBar("right");  // its "← Add to …" names the left
  // the left just re-rendered the bucket or playlist the right pane shows: keep them in step
  if (opts.replace && state.view === fn && sameTarget(state.leftTarget, side.target)) loadPane();
}

function openDialog(dlg) {
  dlg.showModal();
  history.pushState({ v: nav.cur, modal: true }, "");
  dlg.ownsHistory = true;
}

for (const dlg of document.querySelectorAll("dialog")) {
  dlg.addEventListener("close", () => {
    if (!dlg.ownsHistory) return;  // closed by Back: its entry is already gone
    dlg.ownsHistory = false;
    nav.pendingBack = new Promise((res) => { nav.resolveBack = res; });
    history.back();
  });
}

window.addEventListener("popstate", (ev) => {
  if (nav.resolveBack) {  // the pop we asked for when a dialog closed
    nav.resolveBack();
    nav.resolveBack = nav.pendingBack = null;
    return;
  }
  const open = document.querySelector("dialog[open]");
  if (open) {
    open.ownsHistory = false;
    open.close();
  }
  const id = ev.state && ev.state.v;
  if (ev.state && ev.state.modal) return;  // Forward onto a closed dialog's entry
  const entry = nav.views.get(id);
  if (!entry || id === nav.cur) return;
  nav.cur = id;
  setTabUI(entry.tab);
  withView(entry.fn, { fromHistory: true });
});

// Library: artists -> artist -> album
async function showArtists() {
  const artists = await guard(() => get("/api/music/artists"));
  if (!artists) return;
  setCrumbs([{ label: "Artists" }]);
  render(el("ul", { class: "list" }, artists.map((a) =>
    linkRow(a.name, null, () => withView(() => showArtist(a.id)), favButton("artist", a.id)))));
}

async function showArtist(id) {
  const a = await guard(() => get(`/api/music/artists/${id}`));
  if (!a) return;
  setCrumbs([{ label: "Artists", go: () => withView(showArtists) }, { label: a.name }]);
  const tracks = (await guard(() => get(`/api/music/artists/${id}/tracks`))) || [];
  render([
    actionBar(tracks.map((t) => t.id)),
    el("ul", { class: "list" }, a.albums.map((al) =>
      linkRow(al.title, [al.year, `${al.track_count} tracks`].filter(Boolean).join(" · "),
        () => withView(() => showAlbum(al.id, [{ label: "Artists", go: () => withView(showArtists) },
          { label: a.name, go: () => withView(() => showArtist(id)) }])),
        favButton("album", al.id)))),
  ]);
}

async function showAlbum(id, trail) {
  const al = await guard(() => get(`/api/music/albums/${id}`));
  if (!al) return;
  setCrumbs([...trail, { label: al.title }]);
  render([
    el("p", { class: "sub" }, [al.artist_name, al.year, fmtDuration(al.duration_seconds)].filter(Boolean).join(" · ")),
    actionBar(al.tracks.map((t) => t.id), favButton("album", al.id)),
    trackList(al.tracks),
  ]);
}

// Folders
async function showFolder(path) {
  const data = await guard(() => get(path ? `/api/music/folders?path=${q(path)}` : "/api/music/folders"));
  if (!data) return;
  const trail = [{ label: "Folders", go: () => withView(() => showFolder(null)) }];
  if (path) {
    if (data.parent) trail.push({ label: "…", go: () => withView(() => showFolder(data.parent)) });
    trail.push({ label: path.split(/[\\/]/).filter(Boolean).pop() || path });
  }
  setCrumbs(trail);
  const here = trail.slice(0, -1).concat({ label: trail[trail.length - 1].label, go: () => withView(() => showFolder(path)) });
  const loadAll = async () => (await guard(() => get(`/api/music/folders/tracks?path=${q(path)}`))) || [];
  render([
    path ? el("div", { class: "actions" },
      el("button", { onclick: async () => sendPlay("play_now", shuffle((await loadAll()).map((t) => t.id))) }, "Shuffle folder"),
      el("button", { onclick: async () => sendPlay("queue", (await loadAll()).map((t) => t.id)) }, "Queue folder"),
      el("button", { onclick: async () => pickPlaylist((await loadAll()).map((t) => t.id)) }, "Add folder to a playlist…"),
      el("button", { onclick: async () => pickBucket((await loadAll()).map((t) => t.id)) }, "Add folder to a bucket…"))  // #11055, #7096
      : null,
    el("ul", { class: "list" },
      data.folders.map((f) => linkRow(f.name, `${f.album_count} albums · ${f.track_count} tracks`,
        () => withView(() => showFolder(f.path)))),
      data.albums.map((al) => linkRow(al.title, al.artist_name,
        () => withView(() => showAlbum(al.id, here)), favButton("album", al.id)))),
  ]);
}

function shuffle(ids) {
  const a = ids.slice();
  for (let i = a.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [a[i], a[j]] = [a[j], a[i]];
  }
  return a;
}

// Playlists
async function showPlaylists() {
  await refreshPlaylists();
  setCrumbs([{ label: "Playlists" }]);
  const name = el("input", { placeholder: "New playlist name", "aria-label": "New playlist name", id: "new-playlist" });
  render([
    el("form", {
      class: "actions",
      onsubmit: async (ev) => {
        ev.preventDefault();
        const n = name.value.trim();
        if (!n) return;
        const p = await guard(() => api("POST", "/api/music/playlists", { name: n, track_ids: [] }), `Created ${n}`);
        if (p) withView(() => showPlaylist(p.id));
      },
    }, name, el("button", { type: "submit" }, "Create")),
    el("ul", { class: "list" }, state.playlists.map((p) =>
      linkRow(p.name, `${p.track_count} tracks`, () => withView(() => showPlaylist(p.id))))),
  ]);
}

async function showPlaylist(id) {
  const p = await guard(() => get(`/api/music/playlists/${id}`));
  if (!p) return;
  setCrumbs([{ label: "Playlists", go: () => withView(showPlaylists) }, { label: p.name }]);
  const ids = p.tracks.map((t) => t.id);
  const save = async (trackIds, msg) => {
    const ok = await guard(() => api("PUT", `/api/music/playlists/${id}`, { track_ids: trackIds }), msg);
    if (ok) withView(() => showPlaylist(id), { replace: true });  // #3696 same view
  };
  const move = (i, d) => {
    const next = ids.slice();
    [next[i], next[i + d]] = [next[i + d], next[i]];
    save(next);
  };
  state.renderTarget = { kind: "playlist", id: p.id, label: p.name };  // #7096 a drop target
  render([
    el("p", { class: "muted" }, trackTotals(p.tracks)),  // #5656 total length, as the bucket page shows
    actionBar(ids, [
      el("button", {
        onclick: async () => {
          const n = prompt("Rename playlist", p.name);
          if (n && n.trim()) {
            const ok = await guard(() => api("PUT", `/api/music/playlists/${id}`, { name: n.trim() }), "Renamed");
            if (ok) withView(() => showPlaylist(id), { replace: true });  // #3696 same view
          }
        },
      }, "Rename"),
      el("button", {
        class: "danger",
        onclick: async () => {
          if (!confirm(`Delete the playlist "${p.name}"? The songs stay in your library.`)) return;
          const ok = await guard(() => api("DELETE", `/api/music/playlists/${id}`), "Playlist deleted");
          if (ok) withView(showPlaylists, { replace: true });  // #3696 deleted: no way back
        },
      }, "Delete"),
    ], { playlistId: id }),
    addSongsBox(`playlist:${id}`, p.name, new Set(ids), async (add) => {
      const ok = await guard(() => api("POST", `/api/music/playlists/${id}/tracks`, { track_ids: add }),
        `Added ${add.length} to ${p.name}`);
      if (ok) await refreshPlaylists();
      return ok;
    }, () => withView(() => showPlaylist(id), { replace: true })),
    trackList(p.tracks, (t, i) => [
      el("button", { class: "icon", title: "Move up", "aria-label": "Move up", disabled: i === 0, onclick: () => move(i, -1) }, "↑"),
      el("button", { class: "icon", title: "Move down", "aria-label": "Move down", disabled: i === ids.length - 1, onclick: () => move(i, 1) }, "↓"),
      el("button", {
        class: "icon", title: "Remove from playlist", "aria-label": "Remove from playlist",
        onclick: () => save(ids.filter((_, j) => j !== i), "Removed"),
      }, "✕"),
    ]),
  ]);
}

// Favorites
async function showFavorites() {
  const favs = (await guard(() => get("/api/music/favorites"))) || [];
  state.favorites = new Set(favs.map((f) => `${f.entity_type}:${f.entity_key}`));
  setCrumbs([{ label: "Favorites" }]);
  const byType = (t) => favs.filter((f) => f.entity_type === t).map((f) => f.entity_key);
  const tracks = (await Promise.all(byType("track").map((k) => guard(() => get(`/api/music/tracks/${q(k)}`))))).filter(Boolean);
  const albums = (await Promise.all(byType("album").map((k) => guard(() => get(`/api/music/albums/${q(k)}`))))).filter(Boolean);
  const artistIds = new Set(byType("artist").map(Number));
  const artists = artistIds.size ? ((await guard(() => get("/api/music/artists"))) || []).filter((a) => artistIds.has(a.id)) : [];
  const favTrail = [{ label: "Favorites", go: () => withView(showFavorites) }];
  render([
    el("h2", {}, "Songs"),
    tracks.length ? actionBar(tracks.map((t) => t.id)) : null,
    trackList(tracks),
    el("h2", {}, "Albums"),
    albums.length ? el("ul", { class: "list" }, albums.map((al) =>
      linkRow(al.title, al.artist_name, () => withView(() => showAlbum(al.id, favTrail)), favButton("album", al.id))))
      : el("p", { class: "muted" }, "None yet."),
    el("h2", {}, "Artists"),
    artists.length ? el("ul", { class: "list" }, artists.map((a) =>
      linkRow(a.name, null, () => withView(() => showArtist(a.id)), favButton("artist", a.id))))
      : el("p", { class: "muted" }, "None yet."),
  ]);
}

// ---- music video (#6172) ------------------------------------------------------

const MV = { track: null, est: null, plan: null, planGen: 0, folder: "", selected: [], urls: [], gen: 0, badges: new Map(), items: [] };
const ACTIVE_JOB = ["queued", "analyzing", "rendering", "stitching"];

function lsGet(k) { try { return localStorage.getItem(k) || ""; } catch { return ""; } }
function lsSet(k, v) { try { localStorage.setItem(k, v); } catch { /* storage blocked */ } }

function mvResetThumbs() {
  MV.gen++;
  for (const u of MV.urls) URL.revokeObjectURL(u);
  MV.urls = [];
}

// #6867: the image count comes from the song analysis (clips 5-15 s, cut between lyric lines)
const mvNeed = () => (MV.plan && MV.plan.status === "ready" ? MV.plan.n_images : 0);
const fmtMins = (s) => (s < 90 ? `${Math.round(s)} s` : `${Math.round(s / 60)} min`);

// MV.selected: [{name, sing, prompt, singSet}] in clip order. sing = lip sync that clip
// to the song; prompt = Direction for that clip only ("" = the overall one). Until Todd
// touches the box (singSet), sing follows whether that clip's slot has vocals in it.
const mvIndex = (name) => MV.selected.findIndex((c) => c.name === name);

function mvPaint() {
  const n = mvNeed(), segs = n ? MV.plan.segments : [];
  MV.selected.forEach((c, i) => { if (!c.singSet && segs[i]) c.sing = segs[i].sings; });
  const k = MV.selected.length, sings = MV.selected.filter((c) => c.sing).length;
  for (const [name, { btn, badge, controls, sing, hint, promptBtn, prompt }] of MV.badges) {
    const i = mvIndex(name), on = i >= 0;
    btn.classList.toggle("selected", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
    badge.hidden = !on;
    badge.textContent = String(i + 1);
    controls.hidden = !on;
    if (on) {
      sing.checked = MV.selected[i].sing;
      hint.textContent = segs[i] && !segs[i].sings ? "no vocals" : "";
      promptBtn.classList.toggle("on", !!MV.selected[i].prompt);
    } else {
      prompt.hidden = true;
    }
  }
  $("mv-fill").max = Math.max(n, 1);
  $("mv-fill").value = k;
  const sung = sings ? ` · ${sings} sing` : "";
  $("mv-count").textContent = n ? `${k} / ${n} images${sung}` : `${k} images picked (count comes after the analysis)${sung}`;
  $("mv-go").disabled = !n || k !== n;
}

async function mvLoadEstimate() {
  const est = await guard(() => get(`/api/music-video/estimate/${MV.track.id}?quality=${q($("mv-quality").value)}`));
  if (!est) return null;
  MV.est = est;
  return est;
}

// Analysis runs on the server (~1-2 min the first time per song); poll until the plan is ready.
async function mvLoadPlan(retry = false) {
  const gen = ++MV.planGen;
  const need = $("mv-need");
  for (let first = true; gen === MV.planGen && $("music-video").open; first = false) {
    const url = `/api/music-video/plan/${MV.track.id}?quality=${q($("mv-quality").value)}` + (retry && first ? "&retry=1" : "");
    const p = await guard(() => get(url));
    if (!p || gen !== MV.planGen) return;
    MV.plan = p;
    if (p.status === "ready") {
      need.replaceChildren(
        `You need ${p.n_images} images: clips of ${p.clip_min}–${p.clip_max} s, cut between lyric lines` +
        (p.forced_cuts ? ` (${p.forced_cuts} cut${p.forced_cuts > 1 ? "s" : ""} had to land mid-line)` : "") + ". " +
        `${p.vocal_clips} of the ${p.n_images} have singing; the others (intro, instrumental breaks) start with 🎤 Sings off. ` +
        `Estimated render: ~${fmtMins(p.est_render_seconds)} total, ${fmtMins(p.clip_render_min)}–${fmtMins(p.clip_render_max)} per clip.`);
      break;
    }
    if (p.status === "failed") {
      need.replaceChildren(`Couldn't analyze the song: ${p.detail} `,
        el("button", { type: "button", class: "link", onclick: () => mvLoadPlan(true) }, "Try again"));
      break;
    }
    need.replaceChildren(`Analyzing the song to fit the clips to the lyrics (about ${fmtMins(p.est_analysis_seconds)} the first time)… ` +
      "You can start picking images now.");
    mvPaint();
    await new Promise((r) => setTimeout(r, 4000));
  }
  mvPaint();
}

// <img> can't send the auth header: fetch -> blob -> object URL, ~6 at a time.
// Aspect ratio: thumbs are cropped to it and the grid is sorted by how well each
// picture already fits it (|ln(ratio / target)|), so the least-cropped come first.
const mvAspect = () => $("mv-aspect").value;

function mvSortGrid() {
  const [aw, ah] = mvAspect().split(":").map(Number);
  const target = aw / ah;
  const miss = (i) => (i.width && i.height ? Math.abs(Math.log(i.width / i.height / target)) : Infinity);
  MV.items.sort((a, b) => miss(a) - miss(b) || a.name.localeCompare(b.name));
  if (MV.items.length) $("mv-grid").replaceChildren(...MV.items.map((i) => i.wrap));
  $("mv-sort-note").textContent = MV.items.length ? `Sorted by fit to ${mvAspect()}` : "";
}

// Tag filter (WD14 sidecars from comfy_workflows' batch_wd14_tag.py): every plain tag
// must be present, no "-tag" may be; untagged images are hidden while it's on.
function mvFilterTerms() {
  const terms = $("mv-tags").value.toLowerCase().split(/[\s,]+/).filter((t) => t && t !== "-");
  return { want: terms.filter((t) => !t.startsWith("-")), not: terms.filter((t) => t.startsWith("-")).map((t) => t.slice(1)) };
}

function mvShown(item, f) {
  if (!f.want.length && !f.not.length) return true;
  return !!item.tags && f.want.every((t) => item.tags.has(t)) && !f.not.some((t) => item.tags.has(t));
}

function mvApplyFilter() {
  const f = mvFilterTerms();
  let n = 0;
  for (const i of MV.items) { i.wrap.hidden = !mvShown(i, f); if (!i.wrap.hidden) n++; }
  const on = f.want.length || f.not.length;
  $("mv-match").textContent = MV.items.length && on ? `${n.toLocaleString()} of ${MV.items.length.toLocaleString()} match` : "";
  lsSet("audiplex.mv.tags", $("mv-tags").value);
  mvLoadVisibleThumbs();
}

// Autocomplete the last word from this folder's tags, most common first.
function mvTagSuggest() {
  const v = $("mv-tags").value, m = v.match(/^(.*?)(-?)([^\s,-][^\s,]*)$/);
  const opts = [];
  if (m && MV.tagVocab) {
    const part = m[3].toLowerCase();
    for (const t of MV.tagVocab) {
      if (t !== part && t.startsWith(part)) opts.push(el("option", { value: `${m[1]}${m[2]}${t} ` }));
      if (opts.length >= 30) break;
    }
  }
  $("mv-tag-list").replaceChildren(...opts);
}

// Thumbs load only for images the filter shows; already-loaded ones are kept.
function mvLoadVisibleThumbs() {
  if (!MV.folder) return;
  const gen = ++MV.gen;
  mvLoadThumbs(MV.folder, MV.items.filter((i) => !i.wrap.hidden && !i.img.getAttribute("src")), gen);
}

function mvSetAspect() {
  $("mv-grid").style.setProperty("--mv-aspect", mvAspect().replace(":", " / "));
  lsSet("audiplex.mv.aspect", mvAspect());
  if (!MV.folder) return;
  mvResetThumbs();
  for (const i of MV.items) i.img.removeAttribute("src");
  mvSortGrid();
  mvLoadVisibleThumbs();
}

async function mvLoadThumbs(folder, items, gen) {
  let next = 0;
  const worker = async () => {
    while (next < items.length && gen === MV.gen) {
      const { name, img } = items[next++];
      try {
        const r = await fetch(`/api/music-video/thumb?folder=${q(folder)}&name=${q(name)}&aspect=${q(mvAspect())}`,
          { headers: { Authorization: `Bearer ${token()}` } });
        if (!r.ok) continue;
        const url = URL.createObjectURL(await r.blob());
        if (gen !== MV.gen) { URL.revokeObjectURL(url); return; }
        MV.urls.push(url);
        img.src = url;
      } catch { /* leave the thumb blank */ }
    }
  };
  await Promise.all(Array.from({ length: 6 }, worker));
}

async function mvOpenFolder(path) {
  path = path.trim();
  if (!path) return toast("Enter a folder path.");
  if (MV.selected.length && path !== MV.folder && !confirm("Changing folder clears your selected images. Continue?")) return;
  const data = await guard(() => get(`/api/music-video/images?folder=${q(path)}`));
  if (!data) return;
  mvResetThumbs();
  MV.folder = data.folder;
  MV.selected = [];
  MV.badges = new Map();
  $("mv-folder").value = data.folder;
  $("mv-up").hidden = !data.parent;
  $("mv-up").onclick = () => mvOpenFolder(data.parent);
  const sep = data.folder.includes("\\") ? "\\" : "/";
  $("mv-subs").replaceChildren(...data.subfolders.map((s) =>
    el("button", { type: "button", onclick: () => mvOpenFolder(data.folder.replace(/[\\/]+$/, "") + sep + s) }, `📁 ${s}`)));
  MV.tagVocab = data.tags || [];
  const items = data.images.map(({ name, width, height, tags }) => {
    const img = el("img", { alt: name });
    const badge = el("span", { class: "badge", hidden: true });
    const btn = el("button", {
      type: "button", class: "thumb", title: width ? `${name} · ${width}×${height}` : name, "aria-pressed": "false",
      onclick: () => {
        const i = mvIndex(name);
        if (i >= 0) MV.selected.splice(i, 1);
        else if (mvNeed() && MV.selected.length >= mvNeed()) return toast("That's enough images — deselect one to swap");
        else { MV.selected.push({ name, sing: true, prompt: "", singSet: false }); MV.badges.get(name).prompt.value = ""; }
        mvPaint();
      },
    }, img, badge);
    const sing = el("input", { type: "checkbox", title: "Lip sync this clip to the song",
      onchange: () => { const i = mvIndex(name); if (i >= 0) { Object.assign(MV.selected[i], { sing: sing.checked, singSet: true }); mvPaint(); } } });
    const prompt = el("textarea", { class: "clip-prompt", rows: 2, maxlength: 1000, hidden: true,
      placeholder: "Direction for this clip (blank = use the overall; <lora:name:0.8> adds a LoRA for this clip)",
      oninput: () => { const i = mvIndex(name); if (i >= 0) { MV.selected[i].prompt = prompt.value.trim(); mvPaint(); } } });
    const promptBtn = el("button", { type: "button", title: "Direction for this clip only",
      onclick: () => { prompt.hidden = !prompt.hidden; if (!prompt.hidden) prompt.focus(); } }, "✎");
    const hint = el("span", { class: "hint", title: "No singing in this clip's part of the song (intro, bridge…)" });
    const controls = el("div", { class: "controls", hidden: true }, el("label", {}, sing, "🎤 Sings"), hint, promptBtn);
    const wrap = el("div", { class: "thumb-wrap" }, btn, controls, prompt);
    MV.badges.set(name, { btn, badge, controls, sing, hint, promptBtn, prompt });
    return { name, width, height, img, wrap, tags: tags && new Set(tags.map((t) => data.tags[t])) };
  });
  MV.items = items;
  if (!items.length) $("mv-grid").replaceChildren(el("p", { class: "muted" }, "No images in this folder."));
  mvSortGrid();
  mvPaint();
  mvApplyFilter();
}

async function openMusicVideo(track) {
  // Moved 2026-10-01: music videos are made in comfy_workflows' label_tool (Music Video tab).
  const where = await guard(() => get(`/api/music-video/open/${track.id}`));
  if (where) {
    const qs = `tab=musicvideo&song=${encodeURIComponent(where.song)}&title=${encodeURIComponent(where.title)}`;
    window.open(`${location.protocol}//${location.hostname}:${where.port}/?${qs}`, "_blank");
    return;
  }
  return openMusicVideoLegacy(track);
}

async function openMusicVideoLegacy(track) {
  Object.assign(MV, { track, est: null, plan: null, folder: "", selected: [], badges: new Map(), items: [] });
  mvResetThumbs();
  $("mv-title").textContent = `Music video: ${track.title} (${fmtDuration(track.duration_seconds)})`;
  $("mv-quality").value = "draft";
  $("mv-need").textContent = "";
  $("mv-grid").replaceChildren();
  $("mv-sort-note").textContent = "";
  $("mv-match").textContent = "";
  $("mv-subs").replaceChildren();
  $("mv-up").hidden = true;
  mvPaint();
  openDialog($("music-video"));  // #3696
  const est = await mvLoadEstimate();
  if (!est) return;
  mvLoadPlan();
  $("mv-direction").value = lsGet("audiplex.mv.direction") || est.last_direction || "";
  $("mv-prompt").value = lsGet("audiplex.mv.prompt") || est.last_prompt_template || est.default_prompt_template;
  const aspect = lsGet("audiplex.mv.aspect") || est.last_aspect || "16:9";
  $("mv-aspect").value = (est.aspects || []).includes(aspect) ? aspect : "16:9";
  mvSetAspect();
  const folder = lsGet("audiplex.mv.folder") || est.last_folder || "";
  $("mv-folder").value = folder;
  if (folder) mvOpenFolder(folder);
}

$("mv-quality").addEventListener("change", () => mvLoadPlan());
$("mv-aspect").addEventListener("change", mvSetAspect);
$("mv-tags").value = lsGet("audiplex.mv.tags");
$("mv-tags").addEventListener("input", () => { mvTagSuggest(); clearTimeout(MV.filterTimer); MV.filterTimer = setTimeout(mvApplyFilter, 250); });
$("mv-prompt-reset").addEventListener("click", () => { if (MV.est) $("mv-prompt").value = MV.est.default_prompt_template; });
// Thumbnail size (#6867), remembered per browser.
function mvThumbSize(px) { $("mv-grid").style.setProperty("--mv-thumb", `${px}px`); }
$("mv-size").value = lsGet("audiplex.mv.thumb") || "140";
mvThumbSize($("mv-size").value);
$("mv-size").addEventListener("input", () => { mvThumbSize($("mv-size").value); lsSet("audiplex.mv.thumb", $("mv-size").value); });
$("mv-open").addEventListener("click", () => mvOpenFolder($("mv-folder").value));
$("mv-folder").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter") { ev.preventDefault(); mvOpenFolder($("mv-folder").value); }
});
$("mv-cancel").addEventListener("click", () => $("music-video").close());
$("music-video").addEventListener("close", mvResetThumbs);
$("mv-go").addEventListener("click", async () => {
  const direction = $("mv-direction").value.trim();
  const promptTemplate = $("mv-prompt").value.trim();
  const job = await guard(() => api("POST", "/api/music-video/jobs", {
    track_id: MV.track.id, quality: $("mv-quality").value, aspect: mvAspect(), folder: MV.folder,
    images: MV.selected.map((c) => ({ name: c.name, sing: c.sing, prompt: c.prompt })), direction, prompt_template: promptTemplate,
  }));
  if (!job) return;
  lsSet("audiplex.mv.folder", MV.folder);
  lsSet("audiplex.mv.direction", direction);
  lsSet("audiplex.mv.prompt", promptTemplate);
  $("music-video").close();
  toast("Music video queued");
  selectTab("videos");
});

// Videos tab: list jobs; auto-refresh every 10 s while any job is active.
async function renderVideosView() {
  clearInterval(state.videoTimer);
  const jobs = await guard(() => get("/api/music-video/jobs"));
  if (!jobs || state.view !== renderVideosView) return;
  setCrumbs([{ label: "Videos" }]);
  jobs.sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)) || b.id - a.id);
  const act = (path, msg) => async () => {
    if (await guard(() => api("POST", path), msg) !== undefined) renderVideosView();
  };
  render(jobs.length ? el("div", {}, jobs.map((j) => {
    const slot = el("div", {});
    return el("div", { class: "job", "data-filter": `${j.title} ${j.status}`.toLowerCase() },
      el("div", { class: "head" },
        el("span", { class: "title" }, j.title),
        el("span", { class: "sub" }, `${j.quality} · ${j.aspect || "16:9"} · ${j.clips_total} clips${j.sing_count ? ` · ${j.sing_count} lip-synced` : ""} · ${j.status}${j.detail ? ` · ${j.detail}` : ""}`)),
      el("progress", { max: Math.max(j.clips_total, 1), value: j.clips_done }),
      el("div", { class: "actions" },
        ACTIVE_JOB.includes(j.status) ? el("button", { class: "danger", onclick: act(`/api/music-video/jobs/${j.id}/cancel`, "Cancelled") }, "Cancel") : null,
        ["failed", "cancelled"].includes(j.status) ? el("button", { onclick: act(`/api/music-video/jobs/${j.id}/retry`, "Retrying") }, "Retry") : null,
        j.quality === "draft" ? el("button", { title: "Same images, Sings ticks, directions, aspect and cuts, at Final quality; queues behind any render in progress",
          onclick: act(`/api/music-video/jobs/${j.id}/rerender?quality=final`, "Final render queued") }, "Render as Final") : null,
        j.has_video ? el("button", {
          onclick: async (ev) => {
            const v = await guard(() => get(`/api/music-video/jobs/${j.id}/video-url`));
            if (!v) return;
            ev.target.hidden = true;
            slot.replaceChildren(
              el("video", { controls: true, preload: "metadata", src: v.url }),
              el("a", { href: v.url, download: "" }, "Download"));
          },
        }, "Play") : null),
      slot);
  })) : el("p", { class: "muted" }, "No music videos yet. Use 🎬 on a song."));
  if (jobs.some((j) => ACTIVE_JOB.includes(j.status))) {
    state.videoTimer = setInterval(() => {
      // Don't rebuild the list under a video that is on screen.
      if (state.view === renderVideosView && !document.hidden && !$("content").querySelector("video")) renderVideosView();
    }, 10000);
  }
}

// ---- now playing + queue (#3602): transport and queue edits on the active device ----
//
// The page only reads state on load and on its 2 s poll; every command comes
// from a click, so opening the page never touches what is playing.

const np = { state: null, timer: null, seeking: false, volDragging: false };
let queueSignature = null;

// Poll quietly; playback changes only through handlers.
async function pollNowPlaying() {
  if (!token() || document.hidden) return;
  try {
    const s = await get("/api/playback/state");
    np.state = s;
    paintNowPlaying();
    if (state.view === renderQueueView) paintQueue();
    paintRailQueue();  // #7638
  } catch (_) {
    // A later poll will retry.
  }
}

function startNowPlaying() {
  if (!np.timer) np.timer = setInterval(pollNowPlaying, 2000);
  pollNowPlaying();
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) pollNowPlaying();
});

function paintNowPlaying() {
  const s = np.state;
  if (!s) return;

  const duration = Math.max(0, Number(s.duration_ms) || 0);
  let position = Math.max(0, Number(s.position_ms) || 0);
  if (s.playing && s.updated_at != null) {
    position += Math.max(0, Date.now() / 1000 - s.updated_at) * 1000;
  }
  position = Math.min(duration, position);

  $("np").hidden = false;
  $("np-title").textContent = (s.track && s.track.title) ||
    (s.book && s.book.title) || "Nothing playing";
  $("np-sub").textContent = s.track ? (s.track.artist || "") :
    (s.book ? "Audiobook" : "");

  const play = $("np-play");
  play.textContent = s.playing ? "⏸" : "▶";
  play.setAttribute("aria-label", s.playing ? "Pause" : "Play");

  const seek = $("np-seek");
  seek.max = duration;
  if (!np.seeking) seek.value = position;
  $("np-pos").textContent = fmtDuration(
    (np.seeking ? Number(seek.value) : position) / 1000
  );
  $("np-dur").textContent = fmtDuration(duration / 1000);

  const volume = $("np-vol");
  volume.disabled = s.volume == null;
  if (s.volume != null && !np.volDragging) {
    volume.value = Math.round(s.volume * 100);
  }

  const armed = s.stop && (s.stop.active || s.stop.latched);
  $("np-stop").textContent = armed ? "Cancel stop" : "Stop after this song";
  const idle = !s.track && !s.book;
  $("np-prev").disabled = idle;
  $("np-next").disabled = idle;
  seek.disabled = idle;
}

async function send(type, payload, okMsg) {
  const result = await guard(() => api("POST", "/api/playback/command", {
    type, payload: payload || {}
  }), okMsg);
  setTimeout(async () => {
    await pollNowPlaying();
    if (state.view === renderQueueView &&
        (type === "reorder" || type === "replace_upcoming")) {
      paintQueue(true);
    }
    if (type === "reorder" || type === "replace_upcoming") paintRailQueue(true);  // #7638
  }, 600);
  return result;
}

// Footer controls.
$("np-play").addEventListener("click", () => {
  send(np.state && np.state.playing ? "pause" : "resume");
});
$("np-prev").addEventListener("click", () => send("previous"));
$("np-next").addEventListener("click", () => send("skip"));

$("np-seek").addEventListener("input", () => {
  np.seeking = true;
  $("np-pos").textContent = fmtDuration(Number($("np-seek").value) / 1000);
});
$("np-seek").addEventListener("change", () => {
  np.seeking = false;
  send("seek", { position_ms: Math.round(Number($("np-seek").value)) });
});

// #7141 wheel scrub: roll the wheel over the time bar to move through a long
// mix. The wheel alone does fine AND coarse (Todd drives Solace one-handed on a
// trackball): slow notches move 1 s, a faster spin ramps to 60 s a notch.
// Shift x6, Alt pins 1 s. One seek goes to the phone 350 ms after the last notch.
const scrub = { timer: null, last: 0, acc: 0, from: 0 };

function scrubStep(e, gapMs) {
  if (e.altKey) return 1;
  const step = gapMs > 300 ? 1 : gapMs > 150 ? 5 : gapMs > 70 ? 15 : gapMs > 35 ? 30 : 60;
  return e.shiftKey ? step * 6 : step;
}

function commitScrub() {
  $("np-scrub").hidden = true;
  np.seeking = false;
  send("seek", { position_ms: Math.round(Number($("np-seek").value)) });
}

$("np-seek").addEventListener("wheel", (e) => {
  const seek = $("np-seek");
  if (seek.disabled || !Number(seek.max)) return;
  e.preventDefault();
  scrub.acc += e.deltaY * (e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1);
  if (Math.abs(scrub.acc) < 50) return;  // a touchpad's tiny deltas add up to a notch
  const dir = Math.sign(scrub.acc);
  scrub.acc = 0;
  const now = performance.now();
  const step = scrubStep(e, scrub.last ? now - scrub.last : Infinity);  // first notch is always fine
  scrub.last = now;
  if (!np.seeking) scrub.from = Number(seek.value);
  np.seeking = true;
  seek.value = Math.min(Number(seek.max), Math.max(0, Number(seek.value) + dir * step * 1000));
  const at = Number(seek.value), moved = at - scrub.from;
  $("np-pos").textContent = fmtDuration(at / 1000);
  const label = $("np-scrub");
  label.textContent = `${fmtDuration(at / 1000)}  (${moved < 0 ? "−" : "+"}${fmtDuration(Math.abs(moved) / 1000)})`;
  label.hidden = false;
  clearTimeout(scrub.timer);
  scrub.timer = setTimeout(commitScrub, 350);
}, { passive: false });

// #7141: the time under the cursor, so he can see where a click would land.
$("np-seek").addEventListener("mousemove", (e) => {
  const seek = $("np-seek");
  if (np.seeking || seek.disabled || !Number(seek.max)) return;
  const r = seek.getBoundingClientRect();
  const frac = Math.min(1, Math.max(0, (e.clientX - r.left) / (r.width || 1)));
  const label = $("np-scrub");
  label.textContent = fmtDuration(frac * Number(seek.max) / 1000);
  label.hidden = false;
});
$("np-seek").addEventListener("mouseleave", () => {
  if (!np.seeking) $("np-scrub").hidden = true;
});

$("np-vol").addEventListener("input", () => {
  np.volDragging = true;
});
$("np-vol").addEventListener("change", () => {
  np.volDragging = false;
  send("volume", { volume: Number($("np-vol").value) / 100 });
});

$("np-stop").addEventListener("click", async () => {
  const stop = np.state && np.state.stop;
  const armed = stop && (stop.active || stop.latched);
  if (armed) {
    await guard(() => api("DELETE", "/api/playback/scheduled-stop"),
      "Stop cancelled");
  } else {
    await guard(() => api("POST", "/api/playback/scheduled-stop", {
      mode: "after_current"
    }), "Will stop after this song");
  }
  await pollNowPlaying();
});

async function renderQueueView() {
  setCrumbs([{ label: "Queue" }]);
  const s = await guard(() => get("/api/playback/state"));
  if (s) {
    np.state = s;
    paintNowPlaying();
  }
  if (state.view === renderQueueView) paintQueue(true);
  paintRailQueue();  // #7638 one snapshot for both, so a rail button never sends a stale index
}

// Set disabled only when needed; el uses attributes.
function queueButton(label, glyph, disabled, onclick, danger) {
  const attrs = {
    type: "button",
    class: danger ? "icon danger" : "icon",
    title: label,
    "aria-label": label,
    onclick
  };
  if (disabled) attrs.disabled = "";
  return el("button", attrs, glyph);
}

function queueSig(s) {
  const queue = s && Array.isArray(s.queue) ? s.queue : [];
  // index, title and artist too: the PC reports id -1 for every clip and stream (Codex, #7638)
  return queue.map(item => JSON.stringify([item.index, item.id, item.title, item.artist])).join("|") +
    ":" + (s ? s.queue_index : -1) + ":" + (s && s.queue_length) + ":" + Boolean(s && s.book);
}

// The queue as nodes, for the Queue tab or (#7638) the wide-screen rail, which
// leaves out what already played so the current song stays at the top.
function queueNodes(s, railMode) {
  const queue = s && Array.isArray(s.queue) ? s.queue : [];
  const current = s ? s.queue_index : -1;
  if (s && s.book) {
    return [el("p", { class: "muted" }, "An audiobook is playing. The queue is for music.")];
  }
  if (!queue.length) {
    return [el("p", { class: "muted" },
      "The queue is empty. Play or queue something from the library.")];
  }

  const upcoming = queue.filter(item => item.index > current);
  // The PC reports at most 200 items from the current one. Remove rewrites the
  // whole upcoming list, so it is only safe when we can see all of it.
  const last = (Number(s.queue_length) || queue.length) - 1;
  const hidden = last - queue[queue.length - 1].index;
  const rows = queue.filter(item => !railMode || item.index >= current).map(item => {
    const index = item.index;
    const rowClass = "track" + (index === current ? " current" :
      (index < current ? " played" : ""));
    const row = el("li", { class: rowClass, "data-queue-index": index },
      el("div", { class: "meta" },
        el("span", { class: "title" }, item.title || ""),
        el("span", { class: "sub" }, item.artist || "")));

    if (index > current) {
      row.appendChild(el("div", { class: "row-actions" },
        queueButton("Move up", "↑", index === current + 1, () =>
          send("reorder", { from_index: index, to_index: index - 1 })),
        queueButton("Move down", "↓", index === last, () =>
          send("reorder", { from_index: index, to_index: index + 1 })),
        queueButton("Play next", "⤒", index === current + 1, () =>
          send("reorder", { from_index: index, to_index: current + 1 })),
        queueButton(hidden ? "Remove (queue too long to edit safely)" : "Remove", "✕", hidden > 0, () =>
          send("replace_upcoming", {
            track_ids: upcoming.filter(entry => entry.index !== index)
              .map(entry => entry.id)
          }), true)));
    }
    return row;
  });

  return [
    el("p", { class: "muted" }, `${upcoming.length + Math.max(0, hidden)} upcoming`),
    el("ol", { class: "tracks queue" }, ...rows),
    ...(hidden > 0 ? [el("p", { class: "muted" }, `…and ${hidden} more not shown`)] : [])
  ];
}

function paintQueue(force) {
  const signature = queueSig(np.state);
  if (!force && signature === queueSignature) return;
  queueSignature = signature;
  render(queueNodes(np.state, false));
}

// ---- #7638 wide screens: the now-playing bar becomes a right-hand rail -------
// At 1100 px and wider the footer docks on the right, full height, with the
// queue under it; with Side by side on it needs 1600 px, or the two #7096 panes
// keep the room and the footer stays at the bottom. Phones never see any of it.
const RAIL_WIDE = window.matchMedia("(min-width: 1600px)");
let railSignature = null;
const isRail = () => document.body.classList.contains("rail");

function paintRailQueue(force) {
  if (!isRail()) return;
  const signature = queueSig(np.state);
  if (!force && signature === railSignature) return;
  railSignature = signature;
  $("np-queue-list").replaceChildren(...queueNodes(np.state, true));
}

function applyRail() {
  const on = window.matchMedia("(min-width: 1100px)").matches && (!isSide() || RAIL_WIDE.matches);
  document.body.classList.toggle("rail", on);
  $("np-queue").hidden = !on;
  const bar = document.querySelector("header.bar");
  document.documentElement.style.setProperty("--bar-h", `${bar ? bar.offsetHeight : 0}px`);
  if (on) paintRailQueue(true);
}
RAIL_WIDE.addEventListener("change", applyRail);

// ---- #7096 slice B: side by side (screens 1100 px and wider) -------------------
// The left is any view; the right is a TARGET pane holding one bucket or playlist.
// Rows in either pane select with their checkbox (keyboard: Tab, then Space),
// Ctrl-click (toggle) or Shift-click (range). A modified click is caught before it
// reaches the row's buttons, so it can never start playback. Selected rows, or the
// row under the pointer, drag onto the other pane, and every drag has a button too.
// Adds copy. Move adds, re-reads the destination to check it holds every song, and
// only then removes them from the source: a failed or partial add removes nothing.

const WIDE = window.matchMedia("(min-width: 1100px)");
const side = { want: lsGet("audiplex.side") === "1", target: null, gen: 0 };
const selAnchor = { left: null, right: null };  // the row a Shift-click ranges from
let selShift = false;  // a Shift-click on a checkbox ranges too
let dragFrom = null;   // { pane, ids } while a drag is in flight

const isSide = () => document.body.classList.contains("side");
const paneOf = (node) => (node.closest("#side-pane") ? "right" : node.closest("#content") ? "left" : null);
const targetOf = (pane) => (pane === "right" ? side.target : state.leftTarget);
const sameTarget = (a, b) => Boolean(a && b && a.kind === b.kind && (a.kind === "bucket" ? a.name === b.name : a.id === b.id));
const selRows = (pane) => [...(pane === "right" ? $("side-pane") : $("content")).querySelectorAll("li.track[data-track-id]")];
const isSel = (li) => li.querySelector("input.sel").checked;
const selIds = (pane) => selRows(pane).filter(isSel).map((li) => Number(li.dataset.trackId));
const songs = (n) => (n === 1 ? "1 song" : `${n} songs`);

function setSel(li, on) {
  li.querySelector("input.sel").checked = on;
  li.classList.toggle("selected", on);
}

function selectRow(li, pane, range) {
  const rows = selRows(pane);
  const from = rows.indexOf(selAnchor[pane]);
  if (range && from >= 0) {
    const to = rows.indexOf(li);
    rows.slice(Math.min(from, to), Math.max(from, to) + 1).forEach((r) => setSel(r, true));
  } else {
    setSel(li, !isSel(li));
    selAnchor[pane] = li;
  }
  paintSelBar(pane);
}

function clearSel(pane) {
  selRows(pane).forEach((li) => setSel(li, false));
  selAnchor[pane] = null;
  paintSelBar(pane);
}

const rowFor = (e) => {
  const li = isSide() && e.target.closest && e.target.closest("li.track[data-track-id]");
  return li && paneOf(li) ? li : null;
};

// Capture phase: runs before any row button's own click handler.
document.addEventListener("click", (e) => {
  const li = rowFor(e);
  if (!li) return;
  if (e.target.matches("input.sel")) { selShift = e.shiftKey; return; }  // the change handler does it
  if (!(e.ctrlKey || e.metaKey || e.shiftKey)) return;
  e.preventDefault();
  e.stopPropagation();  // Jarvis (1): Ctrl/Shift-click never plays
  selectRow(li, paneOf(li), e.shiftKey);
}, true);

document.addEventListener("mousedown", (e) => {  // no text selection, no rating dropdown
  if ((e.ctrlKey || e.metaKey || e.shiftKey) && rowFor(e) && !e.target.matches("input.sel")) e.preventDefault();
}, true);

document.addEventListener("change", (e) => {
  if (!e.target.matches("input.sel")) return;
  const li = rowFor(e);
  if (!li) return;
  const pane = paneOf(li);
  const on = e.target.checked;
  if (selShift && selAnchor[pane] !== li && selRows(pane).includes(selAnchor[pane])) {
    setSel(li, false);  // selectRow's range sets it back, with the rows between
    selectRow(li, pane, true);
  } else {
    setSel(li, on);
    selAnchor[pane] = li;
    paintSelBar(pane);
  }
  selShift = false;
});

function paintSelBar(pane) {
  const bar = $(pane === "right" ? "sel-right" : "sel-left");
  if (!bar) return;
  const n = isSide() ? selIds(pane).length : 0;
  bar.hidden = !n;
  if (!n) return bar.replaceChildren();
  const otherPane = pane === "left" ? "right" : "left";
  const dest = targetOf(otherPane);
  const src = targetOf(pane);
  const into = dest && !sameTarget(src, dest);
  const arrow = (verb) => (pane === "left" ? `${verb} to ${dest.label} →` : `← ${verb} to ${dest.label}`);
  bar.replaceChildren(
    el("span", { class: "sel-count" }, `${n} selected`),
    into ? el("button", { onclick: () => copyTo(dest, selIds(pane), otherPane) }, arrow("Add")) : null,
    into && src ? el("button", { onclick: () => moveTo(src, dest, selIds(pane)) }, arrow("Move")) : null,
    el("button", { onclick: () => pickBucket(selIds(pane)) }, "Add to a bucket…"),
    el("button", { onclick: () => pickPlaylist(selIds(pane)) }, "Add to a playlist…"),
    el("button", { onclick: () => { selRows(pane).forEach((li) => setSel(li, true)); paintSelBar(pane); } }, "Select all"),
    el("button", { onclick: () => clearSel(pane) }, "Clear"));
}

async function targetIds(t) {
  if (t.kind === "bucket") {
    const b = await guard(() => get(`/api/dj/buckets/${q(t.name)}`));
    return b && new Set(b.tracks.map((x) => x.track_id));
  }
  const p = await guard(() => get(`/api/music/playlists/${t.id}`));
  return p && new Set(p.tracks.map((x) => x.id));
}

// Resolves true once the songs are in t, null if the add failed. A playlist takes
// duplicates, so songs already in it are asked about (or skipped: skipDupes).
async function addToTarget(t, ids, opts = {}) {
  if (t.kind === "bucket") {  // buckets dedupe server-side
    const r = await addToBucket(t.name, ids);
    return r && !(r.unknown_ids && r.unknown_ids.length) ? true : null;  // any id refused = not all in
  }
  const have = await targetIds(t);
  if (!have) return null;
  const fresh = ids.filter((i) => !have.has(i));
  let add = fresh;
  if (fresh.length < ids.length && !opts.skipDupes) {
    const dup = ids.length - fresh.length;
    if (confirm(`${dup} of these ${dup === 1 ? "is" : "are"} already in ${t.label}. Add ${dup === 1 ? "it" : "them"} anyway?\n\n`
      + `OK adds all ${ids.length}. Cancel adds only the ${fresh.length} new.`)) add = ids;
  }
  if (!add.length) { toast(`Already in ${t.label}`); return true; }
  const ok = await guard(() => api("POST", `/api/music/playlists/${t.id}/tracks`, { track_ids: add }),
    `Added ${add.length} to ${t.label}`);
  if (!ok) return null;
  await refreshPlaylists();
  return true;
}

function refreshLeftIf(t) {
  if (sameTarget(state.leftTarget, t)) withView(state.view, { replace: true });
}

function refreshSide(t) {
  if (t && sameTarget(side.target, t)) loadPane();
}

async function copyTo(dest, ids, destPane) {
  if (!ids.length || !(await addToTarget(dest, ids))) return;
  const src = destPane === "right" ? "left" : "right";
  if (selIds(src).join() === ids.join()) clearSel(src);  // done with them, unless he picked others meanwhile
  if (destPane === "right") refreshSide(dest);
  else refreshLeftIf(dest);
}

let moving = false;
async function moveTo(src, dest, ids) {
  if (!ids.length || moving) return;
  moving = true;
  try { await moveOnce(src, dest, ids); } finally { moving = false; }
}

async function moveOnce(src, dest, ids) {
  const n = songs(ids.length);
  // Jarvis (2): Move always confirms and names the count
  if (!confirm(`Move ${n} from ${src.label} to ${dest.label}?\n\n${ids.length === 1 ? "It" : "They"} will be taken out of ${src.label}.`)) return;
  const added = await addToTarget(dest, ids, { skipDupes: true });
  const have = added && (await targetIds(dest));
  const missing = have ? ids.filter((i) => !have.has(i)).length : ids.length;
  if (missing) {  // Karen (a): a failed or partial add removes nothing
    toast(`Nothing moved: ${songs(missing)} didn't reach ${dest.label}, so ${src.label} is unchanged.`);
  } else {
    let ok;
    if (src.kind === "bucket") {
      ok = await guard(() => api("DELETE", `/api/dj/buckets/${q(src.name)}/tracks`, { track_ids: [...new Set(ids)] }));
    } else {
      const p = await guard(() => get(`/api/music/playlists/${src.id}`));
      const left = new Map();  // id -> copies still to take out
      for (const i of ids) left.set(i, (left.get(i) || 0) + 1);
      const keep = p && p.tracks.map((x) => x.id).filter((i) => {
        if (!left.get(i)) return true;
        left.set(i, left.get(i) - 1);
        return false;
      });
      ok = p && (await guard(() => api("PUT", `/api/music/playlists/${src.id}`, { track_ids: keep })));
    }
    toast(ok ? `Moved ${n} to ${dest.label}` : `Copied ${n} to ${dest.label}, but taking them out of ${src.label} failed`);
  }
  refreshSide(src);
  refreshSide(dest);
  if (sameTarget(state.leftTarget, src) || sameTarget(state.leftTarget, dest)) withView(state.view, { replace: true });
}

async function loadPane() {
  const gen = ++side.gen;
  const pane = $("side-pane");
  side.target = null;  // until the new one is on screen
  await Promise.all([refreshBuckets(), refreshPlaylists()]);
  if (gen !== side.gen) return;
  const pick = el("select", { id: "side-target", "aria-label": "Bucket or playlist on the right" },
    el("option", { value: "" }, "Choose a bucket or playlist…"),
    el("optgroup", { label: "Buckets" }, state.buckets.map((b) => el("option", { value: `bucket:${b.name}` }, `${b.name} (${b.track_count})`))),
    el("optgroup", { label: "Playlists" }, state.playlists.map((p) => el("option", { value: `playlist:${p.id}` }, `${p.name} (${p.track_count})`))));
  const key = lsGet("audiplex.sideTarget");
  pick.value = key;
  if (pick.value !== key) pick.value = "";  // deleted since
  pick.addEventListener("change", () => { lsSet("audiplex.sideTarget", pick.value); loadPane(); });
  const head = el("div", { class: "side-head" }, pick, el("button", { type: "button", onclick: () => setSide(false) }, "Close"));
  let t = null;
  let tracks = [];
  if (pick.value.startsWith("bucket:")) {
    const b = await guard(() => get(`/api/dj/buckets/${q(pick.value.slice(7))}`));
    if (b) { t = { kind: "bucket", name: b.name, label: b.name }; tracks = b.tracks.map((x) => ({ ...x, id: x.track_id })); }
  } else if (pick.value.startsWith("playlist:")) {
    const p = await guard(() => get(`/api/music/playlists/${Number(pick.value.slice(9))}`));
    if (p) { t = { kind: "playlist", id: p.id, label: p.name }; tracks = p.tracks; }
  }
  if (gen !== side.gen) return;
  side.target = t;
  selAnchor.right = null;
  if (!t) {
    pane.replaceChildren(head, el("p", { class: "muted" },
      "Pick a bucket or playlist to fill. Drag songs onto it, or tick them on the left and use the buttons."));
    paintSelBar("left");
    return;
  }
  const ids = tracks.map((x) => x.id);
  const remove = async (i) => {
    const ok = t.kind === "bucket"
      ? await guard(() => api("DELETE", `/api/dj/buckets/${q(t.name)}/tracks`, { track_ids: [ids[i]] }), "Removed")
      : await guard(() => api("PUT", `/api/music/playlists/${t.id}`, { track_ids: ids.filter((_, j) => j !== i) }), "Removed");
    if (ok) { loadPane(); refreshLeftIf(t); }
  };
  pane.replaceChildren(head,
    el("p", { class: "muted" }, `${tracks.length} tracks · ${fmtDuration(tracks.reduce((s, x) => s + (x.duration_seconds || 0), 0))}`),
    el("div", { id: "sel-right", class: "sel-bar", hidden: true }),
    addSongsBox(`side:${pick.value}`, t.label, new Set(ids), (add) => addToTarget(t, add, { skipDupes: true }),
      () => { loadPane(); refreshLeftIf(t); }),
    trackList(tracks, (x, i) => [
      x.missing ? el("span", { class: "muted" }, "not in library") : null,
      el("button", { class: "icon", title: `Remove from ${t.label}`, "aria-label": `Remove from ${t.label}`, onclick: () => remove(i) }, "✕"),
    ]));
  paintSelBar("left");  // its "Add to … →" names the new target
}

// Drag: rows are draggable only side by side; a drop copies into that pane's target.
document.addEventListener("dragstart", (e) => {
  const li = rowFor(e);
  if (!li) return;
  const pane = paneOf(li);
  const ids = isSel(li) ? selIds(pane) : [Number(li.dataset.trackId)];
  dragFrom = { pane, ids };
  e.dataTransfer.effectAllowed = "copy";
  e.dataTransfer.setData("text/plain", songs(ids.length));
});
document.addEventListener("dragend", () => {
  dragFrom = null;
  for (const z of document.querySelectorAll(".drop-here")) z.classList.remove("drop-here");
});
for (const [zoneId, pane] of [["content", "left"], ["side-pane", "right"]]) {
  const zone = $(zoneId);
  zone.addEventListener("dragover", (e) => {
    if (!dragFrom || dragFrom.pane === pane) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
    zone.classList.add("drop-here");
  });
  zone.addEventListener("dragleave", (e) => { if (!zone.contains(e.relatedTarget)) zone.classList.remove("drop-here"); });
  zone.addEventListener("drop", (e) => {
    zone.classList.remove("drop-here");
    if (!dragFrom || dragFrom.pane === pane) return;
    e.preventDefault();
    const { ids } = dragFrom;
    dragFrom = null;
    const t = targetOf(pane);
    if (!t) {
      toast(pane === "left" ? "Open a bucket or playlist on the left to drop songs there." : "Pick a bucket or playlist on the right first.");
      return;
    }
    copyTo(t, ids, pane);
  });
}

function applySide() {
  const on = side.want && WIDE.matches;
  const was = isSide();
  document.body.classList.toggle("side", on);
  $("side-toggle").hidden = !WIDE.matches;  // narrow: no toggle, layout unchanged
  $("side-toggle").setAttribute("aria-pressed", on ? "true" : "false");
  $("side-pane").hidden = !on;
  for (const li of document.querySelectorAll("#content li.track[data-track-id]")) li.draggable = on;
  if (on && !was) loadPane();
  if (!on) {
    side.gen++;
    side.target = null;
    clearSel("left");
  }
  paintSelBar("left");
  applyRail();  // #7638 the rail gives way to the side pane below 1600 px
}

function setSide(on) {
  side.want = on;
  lsSet("audiplex.side", on ? "1" : "");
  applySide();
}

$("side-toggle").addEventListener("click", () => setSide(!side.want));
WIDE.addEventListener("change", applySide);

// ---- tabs + boot -------------------------------------------------------------

const TABS = {
  library: showArtists,
  folders: () => showFolder(null),
  playlists: showPlaylists,
  buckets: showBuckets,  // #11055
  sets: showSets,  // #6730
  mixes: showMixes,  // #7649
  favorites: showFavorites,
  videos: renderVideosView,
  queue: renderQueueView,
};

function setTabUI(tab) {
  state.tab = tab;
  for (const b of document.querySelectorAll(".tab")) {
    b.setAttribute("aria-selected", b.dataset.tab === tab ? "true" : "false");
  }
}

function selectTab(tab) {
  setTabUI(tab);
  $("filter").value = "";
  withView(TABS[tab]);
}

// ---- search (#3696): the box searches the whole library ---------------------

let searchTimer = null;
let searchSeq = 0;

$("filter").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(runSearch, 300);
});

function runSearch() {
  const text = $("filter").value.trim();
  const inSearch = Boolean(state.view && state.view.isSearch);
  if (text.length < 2) {
    if (inSearch && !text) history.back();  // cleared: back to where he was
    return;
  }
  const fn = () => showSearch(text);
  fn.isSearch = true;
  // one history entry per search: later keystrokes refine it in place
  withView(fn, { replace: inSearch });
}

async function showSearch(text) {
  if ($("filter").value.trim() !== text) $("filter").value = text;
  if (state.tab === "books" && typeof showBookSearch === "function") return showBookSearch(text);  // #8154
  const seq = ++searchSeq;
  const r = await guard(() => get(`/api/music/search?q=${q(text)}&limit=50`));
  if (!r || seq !== searchSeq) return;  // a newer search superseded this one
  const trail = [{ label: `Search: ${text}`, go: () => withView(() => showSearch(text)) }];
  setCrumbs([{ label: `Search: ${text}` }]);
  const section = (title, rows) => (rows.length ? [el("h3", {}, title), el("ul", { class: "list" }, rows)] : []);
  const out = [
    ...section("Artists", r.artists.map((a) =>
      linkRow(a.name, null, () => withView(() => showArtist(a.id)), favButton("artist", a.id)))),
    ...section("Albums", r.albums.map((al) =>
      linkRow(al.title, al.artist_name, () => withView(() => showAlbum(al.id, trail)), favButton("album", al.id)))),
    ...(r.tracks.length ? [el("h3", {}, "Songs"), trackList(r.tracks)] : []),
  ];
  render(out.length ? out : el("p", { class: "muted" }, `Nothing in the library matches "${text}".`));
}

for (const b of document.querySelectorAll(".tab")) {
  b.addEventListener("click", () => selectTab(b.dataset.tab));
}

// #7637: on the server's own machine the server hands out Todd's token with
// no password; anywhere else this answers 403 and the login form shows.
async function localSignIn() {
  const r = await fetch("/api/auth/local", { method: "POST" }).catch(() => null);
  if (!r || !r.ok) return false;
  const { token: t } = await r.json();
  try { localStorage.setItem(TOKEN_KEY, t); } catch { return false; }
  return true;
}

async function start() {
  if (!token() && !(await localSignIn())) return showLogin();
  $("login-view").hidden = true;
  $("app-view").hidden = false;
  $("signout").hidden = false;
  await loadCaches();
  if (!token()) return;  // a 401 during load already sent us to sign-in
  loadDevices();
  startNowPlaying();
  applySide();  // #7096 side by side, if he left it on
  if (!start.timer) start.timer = setInterval(() => { if (token() && !document.hidden) loadDevices(); }, 15000);
  selectTab(state.tab);
  if (typeof reviewBoot === "function") reviewBoot();  // #7167: a #review= link opens after sign-in
}

start();
