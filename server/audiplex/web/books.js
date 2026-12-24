// Audiplex browser UI: the Books tab (#8154). Shelves Books / Pantheon / Spoken Word / Podcasts, a book page
// with its chapters, and an in-tab book player. Loaded after app.js (helpers, views),
// review.js and renderer.js (the tab's music player, RD).
//
// Where a book plays follows "Play on": a phone or the tray player gets a play_book command;
// "This browser" plays it here through a short-lived signed stream URL (POST /api/stream/{id}/url),
// because an <audio> tag can't send the Bearer header and a whole book is too big for a blob.
// The place is saved to /api/progress only while playing (every 15 s) or after a real move
// (> 2 s) on pause/stop/pagehide, stamped with client_updated_at; a 409 means another app saved
// a newer place, and the tab jumps there instead of overwriting it (the #8158 rule).
"use strict";

TABS.books = showBooks;

const bkCovers = new Map();
const bkWaiting = new Map();
const bkQueue = [];
let bkFetching = 0;
let bkScrape = null;
let bkScrapeToken = null;
let bkSpoken = null;  // #8345 the Spoken Word shelf, kept like the Scrape list (thousands of titles)
const bkOpenAuthors = new Set();  // #8345 stay open when he comes back from a book
let bkView = 0;

// #8154 Covers need a bearer header, even when the browser loads them lazily.
const bkObserver = new IntersectionObserver(entries => {
    for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        const img = entry.target;
        bkObserver.unobserve(img);
        const id = img.dataset.bookId;
        if (bkCovers.has(id)) {
            img.src = bkCovers.get(id);
            continue;
        }
        if (!bkWaiting.has(id)) {
            bkWaiting.set(id, []);
            bkQueue.push(id);
        }
        bkWaiting.get(id).push(img);
    }
    bkPumpCovers();
}, {rootMargin: "200px"});

function bkPumpCovers() {
    while (bkFetching < 4 && bkQueue.length) {
        const id = bkQueue.shift();
        if (!bkWaiting.get(id).some(img => img.isConnected)) {
            bkWaiting.delete(id);
            continue;
        }
        bkFetching++;
        bkFetchCover(id).finally(() => {
            bkWaiting.delete(id);
            bkFetching--;
            bkPumpCovers();
        });
    }
}

async function bkFetchCover(id) {
    try {
        const r = await fetch(`/api/library/books/${q(id)}/cover`, {
            headers: {Authorization: `Bearer ${token()}`}
        });
        if (!r.ok) return;
        const url = URL.createObjectURL(await r.blob());
        bkCovers.set(id, url);
        for (const img of bkWaiting.get(id)) img.src = url;
    } catch {
        // A missing cover shouldn't prevent opening the book.
    }
}

function bkCover(book) {
    if (!book.has_cover)
        return el("div", {class: "book-ph"}, Array.from(book.title || "?")[0]);
    const id = String(book.id);
    const img = el("img", {alt: "", "data-book-id": id});
    if (bkCovers.has(id)) img.src = bkCovers.get(id);
    else bkObserver.observe(img);
    return img;
}

// The Scrape list is big and only grows by scan, so it is fetched once per sign-in; the Books and
// Pantheon shelves are small and fetched fresh so a new book shows up without a reload.
async function bkLibrary() {
    if (!bkScrape || bkScrapeToken !== token()) {
        bkScrapeToken = token();
        bkSpoken = get("/api/library/books?shelf=spoken_word").catch(() => { bkSpoken = null; return []; });
        bkScrape = get("/api/library/books?shelf=scrape").catch(err => {
            bkScrape = null;
            throw err;
        });
    }
    if (!bkSpoken)  // #8345 it failed last time: ask again, and never let it block the other shelves
        bkSpoken = get("/api/library/books?shelf=spoken_word").catch(() => { bkSpoken = null; return []; });
    const [books, pantheon, scrape, spoken, rows] = await Promise.all([
        get("/api/library/books?shelf=books"),
        get("/api/library/books?shelf=pantheon"),
        bkScrape, bkSpoken, get("/api/progress")
    ]);
    const all = new Map([...spoken, ...books, ...pantheon, ...scrape].map(b => [b.id, b]));
    const progress = new Map(rows.map(p => [p.book_id, p]));
    return {books, pantheon, scrape, spoken, all, progress};
}

// #8345 "7 h 12 min": two readings of one book sit side by side, and only the length or the reader tells them apart.
function bkLength(book) {
    const min = Math.max(1, Math.round(book.duration_seconds / 60));
    const length = min < 60 ? `${min} min` : `${Math.floor(min / 60)} h ${min % 60} min`;
    return book.narrator ? `${length}, read by ${book.narrator}` : length;
}

// #8345 the owner's own recordings, by author then title. Each author opens on a tap and draws its
// covers only then: two thousand cards at once would be slow and useless to scroll.
function bkSpokenShelf(books, progress) {
    const authors = new Map();
    for (const b of books) {
        const name = b.author || "Unknown";
        if (!authors.has(name)) authors.set(name, []);
        authors.get(name).push(b);
    }
    const names = [...authors.keys()].sort((a, b) =>
        (a === "Unknown") - (b === "Unknown") || a.localeCompare(b));
    const letter = name => {
        const c = name.normalize("NFD")[0].toUpperCase();
        return c >= "A" && c <= "Z" ? c : "#";
    };
    const first = new Map();
    const rows = names.map(name => {
        const list = authors.get(name).sort((a, b) => a.title.localeCompare(b.title));
        const row = el("details", {class: "book-author"},
            el("summary", {}, name, el("span", {class: "sub"}, String(list.length))));
        const fill = () => { if (row.children.length === 1) row.append(bkGrid(list, progress, false, bkLength)); };
        if (bkOpenAuthors.has(name)) {
            row.open = true;
            fill();
        }
        row.addEventListener("toggle", () => {
            if (row.open) {
                bkOpenAuthors.add(name);
                fill();
            } else bkOpenAuthors.delete(name);
        });
        if (!first.has(letter(name))) first.set(letter(name), row);
        return row;
    });
    return [
        el("p", {class: "sub"}, `${books.length} recordings by ${names.length} authors and shows. ` +
            "Search finds any of them by title or author."),
        el("div", {class: "book-letters"}, ...[...first].map(([c, row]) =>
            el("button", {class: "chip", "aria-label": `Authors under ${c}`,
                onclick: () => row.scrollIntoView({block: "start"})}, c))),
        ...rows
    ];
}

function bkCard(book, progress, sub = b => b.author === b.title ? "" : b.author || "") {  // #8345 sub: the second line
    const card = el("button", {
        class: "book-card",
        onclick: () => withView(() => showBook(book.id))
    }, bkCover(book), el("span", {class: "title"}, book.title),
    el("span", {class: "sub"}, sub(book)));
    const p = progress.get(book.id);
    if (p && p.is_finished) card.append(el("span", {class: "sub"}, "Finished"));
    else if (p) card.append(el("progress", {
        class: "book-prog", max: book.duration_seconds || 1,
        value: p.position_seconds, "aria-label": "Listening progress"
    }));
    return card;
}

function bkGrid(books, progress, strip = false, sub = undefined) {  // #8345
    return el("div", {class: strip ? "book-grid book-continue" : "book-grid"},
        ...books.map(b => bkCard(b, progress, sub)));
}

function bkNewest(a, b) {
    return new Date(b.added_at) - new Date(a.added_at);
}

async function showBooks() {
    const view = ++bkView;
    setCrumbs([{label: "Books"}]);
    const [lib, collections] = await Promise.all([
        bkLibrary(),
        get("/api/library/collections?shelf=pantheon").catch(() => null)
    ]);
    if (view !== bkView || state.tab !== "books") return;
    const shelves = {books: "Books", pantheon: "Pantheon"};
    if (lib.spoken.length) shelves.spoken_word = "Spoken Word";  // #8345
    if (lib.scrape.length) shelves.scrape = "Podcasts";  // #8513 Todd's word, msg 82317
    let shelf = localStorage.getItem("audiplex.bookShelf");
    if (!Object.hasOwn(shelves, shelf)) shelf = "books";
    const recent = [...lib.progress.keys()].map(id => lib.all.get(id)).filter(Boolean).slice(0, 8);

    function draw() {
        bkObserver.disconnect();
        const nodes = [el("div", {class: "book-shelves"},
            ...Object.entries(shelves).map(([key, label]) => el("button", {
                class: "chip", "aria-pressed": String(shelf === key),
                onclick: () => {
                    shelf = key;
                    localStorage.setItem("audiplex.bookShelf", key);
                    draw();
                }
            }, label)))];
        if (recent.length)
            nodes.push(el("h3", {}, "Continue listening"), bkGrid(recent, lib.progress, true));

        if (shelf === "books") {
            const sorts = {
                title: (a, b) => a.title.localeCompare(b.title),
                author: (a, b) => (a.author || "").localeCompare(b.author || "") ||
                    a.title.localeCompare(b.title),
                added: bkNewest
            };
            const sort = el("select", {
                "aria-label": "Sort books",
                onchange: () => {
                    localStorage.setItem("audiplex.bookSort", sort.value);
                    draw();
                }
            }, el("option", {value: "title"}, "Title"),
            el("option", {value: "author"}, "Author"),
            el("option", {value: "added"}, "Recently added"));
            const saved = localStorage.getItem("audiplex.bookSort");
            sort.value = Object.hasOwn(sorts, saved) ? saved : "title";
            nodes.push(sort, bkGrid([...lib.books].sort(sorts[sort.value]), lib.progress));
        } else if (shelf === "pantheon") {
            const groups = new Map();
            if (Array.isArray(collections))  // server order for the headings
                for (const c of collections) groups.set(c.name, []);
            for (const book of lib.pantheon) {
                const name = book.collection || "Other";
                if (!groups.has(name)) groups.set(name, []);
                groups.get(name).push(book);
            }
            for (const [name, books] of groups)
                if (books.length) nodes.push(el("h3", {}, name), bkGrid(books.sort(bkNewest), lib.progress));
        } else if (shelf === "spoken_word") {
            nodes.push(...bkSpokenShelf(lib.spoken, lib.progress));
        } else {
            nodes.push(bkGrid([...lib.scrape].sort(bkNewest), lib.progress));
        }
        render(nodes);
    }
    draw();
}

async function showBookSearch(text) {
    const view = ++bkView;
    setCrumbs([{label: `Search: ${text}`}]);
    const {all, progress} = await bkLibrary();
    if (view !== bkView || state.tab !== "books") return;
    const words = text.toLowerCase().trim().split(/\s+/);
    const matches = [...all.values()].filter(b => {
        const haystack = [b.title, b.author, b.narrator, b.series, b.collection].join(" ").toLowerCase();
        return words.every(word => haystack.includes(word));
    });
    bkObserver.disconnect();
    render(matches.length ? bkGrid(matches, progress) : el("p", {}, "No books match"));
}

function bkChapter(book, pos) {
    const chapters = book.chapters;
    for (let i = chapters.length - 1; i >= 0; i--)
        if (chapters[i].start_seconds <= pos) return i;
    return 0;
}

async function bkProgress(id) {
    try {
        return await get(`/api/progress/${q(id)}`);
    } catch (err) {
        if (!err.message.startsWith("404")) throw err;
        return {position_seconds: 0, is_finished: false};
    }
}

async function showBook(id) {
    const view = ++bkView;
    const [book, p] = await Promise.all([
        get(`/api/library/books/${q(id)}`), bkProgress(id)
    ]);
    if (view !== bkView || state.tab !== "books") return;
    setCrumbs([{label: "Books", go: () => withView(showBooks)}, {label: book.title}]);
    bkObserver.disconnect();
    const pos = book.savedPosition = p.position_seconds || 0;
    const duration = book.duration_seconds;
    const started = pos > 0 || p.is_finished;
    const meta = el("div", {}, el("h2", {}, book.title));
    if (book.author && book.shelf !== "scrape") meta.append(el("div", {}, `by ${book.author}`));  // #8513 a show is its own author
    if (book.narrator) meta.append(el("div", {}, `read by ${book.narrator}`));
    if (book.series) meta.append(el("div", {}, book.series +
        (book.series_sequence != null ? ` #${book.series_sequence}` : "")));
    const percent = duration ? Math.min(100, Math.round(100 * pos / duration)) : 0;
    meta.append(el("p", {}, fmtDuration(duration)),
        el("p", {class: "sub"}, p.is_finished ? "Finished" : !started ? "Not started" :
            `${fmtDuration(pos)} of ${fmtDuration(duration)} · ${percent}%`));
    meta.append(el("button", {onclick: () => bookPlay(book, p.is_finished ? 0 : null)},
        p.is_finished ? "Play again" : started ? "Continue" : "Play"));
    if (started) meta.append(el("button", {onclick: () => bookPlay(book, 0)}, "Start over"));
    const downloads = el("div", {class: "bk-downloads"});
    meta.append(el("div", {class: "bk-flags"},  // #8291 the phone's star and Want to read, and a Download
        favButton("book", book.id),
        bkFlag("to_read", book.id, "Want to read"),
        el("button", {onclick: () => bkDownload(book, downloads)}, "Download")), downloads);

    const current = bkChapter(book, pos);
    const list = el("ol", {class: "tracks book-chapters"});
    book.chapters.forEach((ch, i) => {
        const end = ch.end_seconds ?? book.chapters[i + 1]?.start_seconds ?? duration;
        const title = ch.title || `Chapter ${i + 1}`;
        list.append(el("li", {class: i === current ? "track current" : "track"},
            el("button", {"aria-label": `Play ${title}`,
                onclick: () => bookPlay(book, ch.start_seconds)}, "▶"),
            el("span", {class: "title"}, title),
            el("span", {class: "sub"},
                `${fmtDuration(ch.start_seconds)} · ${fmtDuration(Math.max(0, end - ch.start_seconds))}`)));
    });
    render([el("div", {class: "book-head"}, bkCover(book), meta), list]);
}

// #8291 a labelled on/off over /api/music/favorites, sharing app.js's cache with the stars.
function bkFlag(type, key, label) {
    const id = `${type}:${key}`;
    const btn = el("button", {class: "bk-flag"});
    const paint = () => {
        const on = state.favorites.has(id);
        btn.textContent = on ? `✓ ${label}` : label;
        btn.setAttribute("aria-pressed", on ? "true" : "false");
    };
    btn.addEventListener("click", async () => {
        const on = state.favorites.has(id);
        const ok = await guard(() => on
            ? api("DELETE", `/api/music/favorites/${q(type)}/${q(key)}`)
            : api("POST", "/api/music/favorites", {entity_type: type, entity_key: String(key)}));
        if (ok === undefined) return;
        if (on) state.favorites.delete(id); else state.favorites.add(id);
        paint();
    });
    paint();
    return btn;
}

// #8291 Download: the same signed stream with dl=1 (the server adds Content-Disposition). A book in
// several files gets one link per file; nothing is zipped.
async function bkDownload(book, box) {
    const urls = await guard(() => api("POST", `/api/stream/${q(book.id)}/url`));
    if (!urls) return;
    const save = url => url + "&dl=1";
    if (urls.url) {
        const a = el("a", {href: save(urls.url), download: ""});
        document.body.append(a);
        a.click();
        a.remove();
        return toast(`Downloading ${book.title}`);
    }
    box.replaceChildren(el("p", {class: "sub"}, "This book is in several files. Save each one:"),
        el("ol", {}, urls.track_urls.map((url, i) => el("li", {},
            el("a", {href: save(url), download: ""}, book.chapters[i]?.title || `Part ${i + 1}`)))));
}

async function bookPlay(book, startSeconds) {
    const device = $("device");
    if (!device.value) return toast("Pick a device in Play on first.");
    if (typeof rdHere === "function" && device.value === rdHere().id) {
        if (!bkTakeBus()) return;  // #8291 his press here
        if (startSeconds == null && BK.book?.id === book.id) return bkResume();
        return bkPlayHere(book, startSeconds ?? book.savedPosition ?? 0);
    }
    const payload = {book_id: book.id};
    if (startSeconds != null) payload.position_ms = Math.round(startSeconds * 1000);
    const name = device.selectedOptions[0].textContent;
    await guard(() => api("POST", "/api/playback/command", {type: "play_book", payload}),
        `Playing ${book.title} on ${name}`);
}

const BK = {
    audio: null, book: null, urls: null, track: 0, pos: 0, playing: false,
    ready: false, blocked: false, retried: false, run: 0, drag: null,
    lastSavedPos: 0, lastSaveAt: 0, saveTimer: null, paintTimer: null,
    media: false, mediaChapter: -1, req: 0, inflight: null
};

function bkPosition() {
    const a = BK.audio;
    if (BK.ready && !a.seeking && !a.error) {
        const offset = BK.urls.track_urls?.length ? BK.book.chapters[BK.track].start_seconds : 0;
        BK.pos = offset + a.currentTime;
    }
    return BK.pos;
}

// #8291 the sleep save waits for any save already on the wire, so an older write can't land after it.
function bkSave(reason) {
    const before = BK.inflight;
    const run = reason === "sleep" ? Promise.resolve(before).then(() => bkSaveNow(reason)) : bkSaveNow(reason);
    BK.inflight = run.catch(() => {});
    return run;
}

// #8158 Sample the position and its timestamp together, before any await.
async function bkSaveNow(reason) {
    if (!BK.book || !BK.ready || BK.blocked || BK.audio.seeking) return;
    if (reason === "timer" && (!BK.playing || BK.audio.paused)) return;
    const pos = bkPosition();
    const finished = reason === "ended";
    if (!finished && reason !== "timer" && reason !== "sleep" && Math.abs(pos - BK.lastSavedPos) <= 2) return;  // #8291 the rewind is always saved
    const book = BK.book, run = BK.run, previous = BK.lastSavedPos;
    const stamp = BK.lastSaveAt = Date.now();
    BK.lastSavedPos = pos;
    const chapter = book.chapters[bkChapter(book, pos)];
    try {
        const r = await fetch(`/api/progress/${q(book.id)}`, {
            method: "PUT", keepalive: reason === "pagehide",
            headers: {Authorization: `Bearer ${token()}`, "Content-Type": "application/json"},
            body: JSON.stringify({
                position_seconds: pos, chapter_index: chapter?.index ?? 0,
                is_finished: finished, finish_confirmed: finished,  // #8630 the tab's own "ended", book loaded
                client_updated_at: new Date(stamp).toISOString()
            })
        });
        if (r.status === 409) {
            const {detail} = await r.json();
            if (BK.run !== run || BK.lastSaveAt !== stamp) return;
            BK.blocked = true;
            bkPause();
            BK.lastSavedPos = book.savedPosition = detail.position_seconds;
            bkSeek(detail.position_seconds);
            toast("Your place moved on another device; jumped there.");
        } else if (!r.ok) throw new Error(`Progress: ${r.status}`);
        else if (BK.run === run && BK.lastSaveAt === stamp) book.savedPosition = pos;
    } catch {
        if (BK.run === run && BK.lastSaveAt === stamp) {
            BK.lastSavedPos = previous;
            if (reason !== "pagehide") toast("Couldn't save your place.");
        }
    }
}

function bkStartAudio() {
    const run = BK.run;
    BK.audio.play().catch(err => {
        if (run !== BK.run || !BK.playing || err.name === "AbortError" || BK.audio.error) return;
        bkPause();
        toast("Can't play this book here");
    });
}

function bkSeek(seconds, reload = false) {
    const {book, audio: a, urls} = BK;
    if (!book) return;
    BK.pos = Math.max(0, Math.min(seconds, book.duration_seconds));
    BK.drag = null;
    BK.ready = false;
    if (!urls) return;
    const misc = urls.track_urls?.length > 0;
    const i = misc ? bkChapter(book, BK.pos) : 0;
    const change = reload || i !== BK.track || !a.readyState;
    BK.track = i;
    a.onseeked = null;
    function seek() {
        a.onloadedmetadata = null;
        // #8158 Ignore the initial zero and all intermediate seek positions.
        a.onseeked = () => {
            if (a.seeking) return;
            a.onseeked = null;
            BK.ready = true;
            if (BK.playing && a.paused) bkStartAudio();
        };
        a.currentTime = BK.pos - (misc ? book.chapters[i].start_seconds : 0);
        if (!a.seeking) a.onseeked();
    }
    if (change) {
        a.onloadedmetadata = seek;
        a.src = misc ? urls.track_urls[i] : urls.url;
        a.load();
    } else seek();
    bkPaint();
    bkReport();  // #8291
}

async function bkMint() {
    const run = BK.run;
    BK.ready = false;
    BK.urls = null;
    BK.audio.onloadedmetadata = BK.audio.onseeked = null;
    try {
        const urls = await api("POST", `/api/stream/${q(BK.book.id)}/url`);
        if (run !== BK.run) return false;
        BK.urls = urls;
        bkSeek(BK.pos, true);
        return true;
    } catch {
        if (run === BK.run) {
            toast("Can't play this book here");
            bkStop();
        }
        return false;
    }
}

async function bkEnded() {
    if (!BK.book || !BK.audio.ended || !BK.ready) return;
    if (BK.urls.track_urls?.length > BK.track + 1)
        return bkSeek(BK.book.chapters[BK.track + 1].start_seconds);
    const run = BK.run;
    BK.playing = false;
    clearInterval(BK.saveTimer);
    await bkSave("ended");
    if (BK.run === run && !BK.blocked && !BK.playing) bkStop(false);
}

// #8291 A Play press on a book in this tab makes the tab the speaker, as picking "This browser" does.
// Only a press: a page load or a re-armed bar never takes the bus from his phone.
// False while a hand-off away is saving this book's place: playing now would be off the bus.
function bkTakeBus() {
    if (typeof RD === "undefined") return true;
    if (RD.leaving) {
        toast("Moving playback to the other device. Press Play again in a moment.");
        return false;
    }
    RD.bookClaimAt = Date.now();  // a handoff still on its way (Play on picked just now) must not replace the book
    if (!(RD.running && RD.active)) rdChoose();
    return true;
}

// #8291 play_book, or an activate carrying a book (#2680), from the bus. No position: his saved place.
async function bkCommandPlay(bookId, positionMs, paused) {
    const req = ++BK.req;
    let book, p;
    try {
        [book, p] = await Promise.all([get(`/api/library/books/${q(bookId)}`), bkProgress(bookId)]);
    } catch (err) {
        return ["error", `book ${bookId}: ${err.message}`.slice(0, 300)];
    }
    if (req !== BK.req) return ["superseded", "another book was started in this tab meanwhile"];
    book.savedPosition = p.position_seconds || 0;
    const start = positionMs != null ? Number(positionMs) / 1000 : p.is_finished ? 0 : book.savedPosition;
    if (!await bkPlayHere(book, start, paused)) return ["error", `this browser couldn't open book ${bookId}'s stream`];
    return ["ok", paused ? "loaded paused" : ""];
}

// Resolves true once the stream link is in hand, false if the book can't play here.
// claim false (#8291 re-arm): load it into the bar without making it what this tab's bus commands act on.
function bkPlayHere(book, startSeconds, paused = false, claim = true) {
    if (claim) BK.req++;  // #8291 a bus command still fetching an older book must not replace this one
    bkStop(true, false);  // #8291 no in-between "nothing playing" report
    if (!BK.audio) {
        const a = BK.audio = new Audio();
        a.preload = "auto";
        if (typeof RD !== "undefined") a.volume = RD.volume;  // #8291 the DJ's volume command reaches the book too
        a.ontimeupdate = () => { if (BK.book) bkPosition(); };
        a.onended = bkEnded;
        a.onpause = () => {
            if (BK.playing && BK.ready && a.paused && !a.ended && !a.error) bkPause();
        };
        a.onerror = () => {
            if (!BK.book || !BK.urls || !a.error) return;
            if (BK.retried) {
                toast("Can't play this book here");
                bkStop();
            } else {
                BK.retried = true;
                bkMint();
            }
        };
    }
    Object.assign(BK, {book, pos: startSeconds, track: 0, retried: false,
        lastSavedPos: book.savedPosition ?? startSeconds, lastSaveAt: 0, drag: null});
    bkBar.hidden = false;
    bkRange.max = book.duration_seconds;
    bkTitle.textContent = book.title;
    BK.paintTimer = setInterval(bkPaint, 500);
    if (!paused) bkResume();  // sets the program and reports
    else {
        bkPaint();
        if (claim && typeof RD !== "undefined") {  // #8291
            RD.program = "book";
            bkReport();
        }
    }
    return bkMint();
}

// #8291 tell the bus (only when this tab is on it; rdReport checks).
function bkReport() {
    if (typeof rdReport === "function") rdReport(true);
}

function bkResume() {
    if (!BK.book) return;
    if (typeof RD !== "undefined" && RD.playing) {
        rdPause();
        rdReport(true);
    }
    if (typeof RD !== "undefined") RD.program = "book";  // #8291
    bkRearmClear();  // #8291 he's awake
    BK.blocked = false;
    BK.playing = true;
    clearInterval(BK.saveTimer);
    BK.saveTimer = setInterval(() => bkSave("timer"), 15000);
    bkMedia(true);
    if (BK.ready) bkStartAudio();
    bkPaint();
    bkReport();
}

// #8291 Resolves once the place is saved, so a handoff (deactivate) reads the saved spot.
function bkPause() {
    if (!BK.book) return Promise.resolve();
    BK.playing = false;
    clearInterval(BK.saveTimer);
    BK.audio.pause();
    const saved = bkSave("pause");
    bkPaint();
    bkReport();
    return saved;
}

function bkPauseForMusic() {
    if (!BK.book) return;
    bkSleepCancel();  // #8291 the timer was for the book
    bkPause();
    bkMedia(false);
}

function bkStop(save = true, report = true) {
    if (!BK.book) return;
    bkSleepCancel();  // #8291
    if (save) bkSave("stop");
    BK.run++;
    clearInterval(BK.saveTimer);
    clearInterval(BK.paintTimer);
    bkMedia(false);
    Object.assign(BK, {book: null, urls: null, ready: false, playing: false, blocked: false});
    BK.audio.onloadedmetadata = BK.audio.onseeked = null;
    BK.audio.pause();
    BK.audio.removeAttribute("src");
    BK.audio.load();
    bkBar.hidden = true;
    if (typeof RD !== "undefined" && RD.program === "book") RD.program = null;  // #8291
    if (report) bkReport();
}

window.addEventListener("pagehide", () => bkSave("pagehide"));

function bkStep(direction) {
    if (!BK.book) return;
    const pos = bkPosition(), chapters = BK.book.chapters;
    const i = bkChapter(BK.book, pos);
    if (direction < 0) {
        const previous = pos - (chapters[i]?.start_seconds ?? 0) > 3 ? i : i - 1;
        bkSeek(chapters[previous]?.start_seconds ?? 0);
    } else if (chapters[i + 1]) bkSeek(chapters[i + 1].start_seconds);
}

function bkMedia(active) {
    if (!navigator.mediaSession || (!active && !BK.media)) return;
    BK.media = active;
    BK.mediaChapter = -1;
    const actions = {
        play: () => { if (bkTakeBus()) bkResume(); }, pause: bkPause,  // #8291 a media key is his press
        seekbackward: () => bkSeek(bkPosition() - 30),
        seekforward: () => bkSeek(bkPosition() + 30),
        previoustrack: () => bkStep(-1), nexttrack: () => bkStep(1)
    };
    for (const [action, fn] of Object.entries(actions)) {
        try { navigator.mediaSession.setActionHandler(action, active ? fn : null); }
        catch { /* Some browsers support only a subset of the actions. */ }
    }
    if (!active) navigator.mediaSession.metadata = null;
}

function bkButton(label, text, onclick) {
    return el("button", {"aria-label": label, onclick}, text);
}

const bkTitle = el("span", {class: "title"});
const bkChapterTitle = el("span", {class: "sub"});
const bkTime = el("span", {"aria-live": "off"});
const bkToggle = bkButton("Play", "▶", () => {
    if (BK.playing) return bkPause();
    if (bkTakeBus()) bkResume();  // #8291 his press
});
const bkRange = el("input", {
    type: "range", min: 0, step: "any", "aria-label": "Book position",
    oninput: () => { BK.drag = Number(bkRange.value); bkPaint(); },
    onchange: () => bkSeek(Number(bkRange.value))
});

// ---- #8291 sleep timer ------------------------------------------------------------------
// Runs off an absolute deadline checked on every tick, so a background tab whose timers the
// browser slows down still stops on time (late, it skips straight to the end of the fade).
// The phone's numbers (SleepFade.kt): a 5 s eased fade, then pause and go back by the fade + 5 s.
const BK_SLEEP_FADE = 5, BK_SLEEP_BACK = 5;
const BK_REARM_KEY = "audiplex.book.rearm";
BK.sleep = null;  // {deadline (ms) | chapterEnd (book seconds), fade, timer}
const bkBaseVolume = () => (typeof RD !== "undefined" ? RD.volume : 1);  // a DJ volume command moves this

const bkSleepLeft = el("span", {class: "sub bk-sleep-left", "aria-live": "off"});
const bkSleepSel = el("select", {"aria-label": "Sleep timer", title: "Sleep timer: fade the book out and pause it",
    onchange: () => {
        const v = bkSleepSel.value;
        if (v === "off") bkSleepCancel();
        else if (v === "chapter") bkSleepStart({chapterEnd: true});
        else bkSleepStart({seconds: Number(v) * 60});
    }},
    el("option", {value: "off"}, "Sleep: off"),
    [15, 30, 45, 60].map(m => el("option", {value: String(m)}, `Sleep: ${m} min`)),
    el("option", {value: "chapter"}, "Sleep: end of chapter"),
    el("option", {value: "set", hidden: true}, "Sleep: on"));  // set by the DJ

function bkSleepStart({seconds = null, chapterEnd = false, fade = BK_SLEEP_FADE} = {}) {
    if (!BK.book) return false;
    bkSleepCancel(false);
    const pos = bkPosition(), chapters = BK.book.chapters, i = bkChapter(BK.book, pos);
    const sleep = {fade: Math.max(0, Number(fade) || 0), timer: null};
    if (bkSleepSel.value === "off") bkSleepSel.value = "set";
    if (chapterEnd) sleep.chapterEnd = chapters[i]?.end_seconds ?? chapters[i + 1]?.start_seconds ?? BK.book.duration_seconds;
    else sleep.deadline = Date.now() + Math.max(0, Number(seconds) || 0) * 1000;
    BK.sleep = sleep;
    sleep.timer = setInterval(bkSleepTick, 250);
    bkSleepTick();
    return true;
}

function bkSleepCancel(resetChoice = true) {
    const sleep = BK.sleep;
    if (!sleep) return;
    clearInterval(sleep.timer);
    if (BK.audio) BK.audio.volume = bkBaseVolume();
    BK.sleep = null;
    if (resetChoice) bkSleepSel.value = "off";
    bkSleepLeft.textContent = "";
}

// Seconds of listening left before the pause.
function bkSleepRemaining(sleep) {
    return sleep.chapterEnd != null ? sleep.chapterEnd - bkPosition() : (sleep.deadline - Date.now()) / 1000;
}

function bkSleepTick() {
    const sleep = BK.sleep;
    if (!sleep || !BK.book) return;
    const left = bkSleepRemaining(sleep);
    bkSleepLeft.textContent = left > 0 ? fmtDuration(Math.ceil(left)) : "";
    if (left <= 0) return bkSleepFire();
    if (!BK.audio) return;
    if (left <= sleep.fade) {
        const t = 1 - left / sleep.fade;
        const eased = t * t * (3 - 2 * t);  // smoothstep, as SleepFade.ease
        BK.audio.volume = bkBaseVolume() * (1 - eased);
    } else BK.audio.volume = bkBaseVolume();  // he sought back out of the fade
}

// The timer ran out: pause, go back by what he couldn't hear, save that place, and keep the book
// in the bar so one Play press (or a reload, then Play) brings it back.
function bkSleepFire() {
    const sleep = BK.sleep, book = BK.book;
    BK.audio?.pause();  // before the volume comes back up
    BK.playing = false;
    bkSleepCancel();
    if (!book) return;
    const back = Math.max(0, bkPosition() - (sleep.fade + BK_SLEEP_BACK));
    clearInterval(BK.saveTimer);
    bkSeek(back);
    const run = BK.run;
    bkWhenReady(() => { if (BK.run === run) bkSave("sleep"); });
    try { localStorage.setItem(BK_REARM_KEY, JSON.stringify({id: book.id, at: Date.now()})); } catch { /* storage blocked */ }
    bkPaint();
    bkReport();
}

function bkWhenReady(fn, tries = 50) {
    if (BK.ready) return fn();
    if (tries > 0) setTimeout(() => bkWhenReady(fn, tries - 1), 200);
}

function bkRearmClear() {
    try { localStorage.removeItem(BK_REARM_KEY); } catch { /* storage blocked */ }
}

// #5975 for the browser: a book the sleep timer stopped comes back in the bar, PAUSED, on the next
// load. It never plays and never takes the bus from his phone until he presses Play.
async function bkRearm() {
    let saved;
    try { saved = JSON.parse(localStorage.getItem(BK_REARM_KEY) || "null"); } catch { return; }
    if (!saved || !saved.id || BK.book || Date.now() - saved.at > 24 * 3600 * 1000) return;
    const req = BK.req;
    try {
        const [book, p] = await Promise.all([get(`/api/library/books/${q(saved.id)}`), bkProgress(saved.id)]);
        if (BK.book || BK.req !== req) return;  // a command or his press got there first
        book.savedPosition = p.position_seconds || 0;
        bkPlayHere(book, book.savedPosition, true, false);
    } catch { /* gone or signed out: leave the note for next time */ }
}

const bkBar = el("div", {id: "bk-bar", class: "bk-bar", hidden: true, "aria-live": "polite"},
    el("span", {title: "This book is playing in this browser tab. Your place is saved to the server as you listen."},
        "Book here"),
    bkTitle, bkChapterTitle, bkRange, bkTime,
    bkButton("Previous chapter", "⏮", () => bkStep(-1)),
    bkButton("Back 30 seconds", "−30", () => bkSeek(bkPosition() - 30)),
    bkToggle,
    bkButton("Forward 30 seconds", "+30", () => bkSeek(bkPosition() + 30)),
    bkButton("Next chapter", "⏭", () => bkStep(1)),
    bkSleepSel, bkSleepLeft,  // #8291
    bkButton("Stop book", "✕", () => { bkRearmClear(); bkStop(); }));

$("rd-strip").after(bkBar);

function bkPaint() {
    const book = BK.book;
    if (!book) return;
    const actual = bkPosition(), pos = BK.drag ?? actual;
    const i = bkChapter(book, actual);
    const title = book.chapters[i]?.title || book.title;
    if (BK.drag == null) bkRange.value = pos;
    bkTime.textContent = `${fmtDuration(pos)} / ${fmtDuration(book.duration_seconds)}`;
    if (bkChapterTitle.textContent !== title) bkChapterTitle.textContent = title;
    const icon = BK.playing ? "⏸" : "▶";
    if (bkToggle.textContent !== icon) {
        bkToggle.textContent = icon;
        bkToggle.setAttribute("aria-label", BK.playing ? "Pause" : "Play");
    }
    if (BK.media && BK.mediaChapter !== i && typeof MediaMetadata !== "undefined") {
        BK.mediaChapter = i;
        navigator.mediaSession.metadata = new MediaMetadata({
            title, artist: book.author || "", album: book.title
        });
    }
}

if (typeof token === "function" && token()) bkRearm();  // #8291
