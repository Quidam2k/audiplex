"""#8345 Build the spoken-word import list: which files make which book, its author and title.

    python scripts/build_spoken_word_list.py lengths   # step 0: measure the files whose listed length is wrong
    python scripts/build_spoken_word_list.py units     # step 1: group files into books, write names_todo.tsv
    python scripts/build_spoken_word_list.py list      # step 2: names in, duplicates out -> import_list.json

Input is the October inventory (every file with its length) and triage CSV (author/title per top-level
entry). Nothing on the library drive is moved or changed; only step 0 opens files. Everything it reads and writes is
local and gitignored; the folder locations come from local_paths.json (AUDIPLEX_SPOKEN_DATA overrides).

Grouping: disc folders fold into their book; loose files that are numbered parts of one title become
one book; a folder holding several books is split. What isn't clearly one book in one order stays
separate and is flagged. Names nobody can read from the data stay "Unknown".
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
OUT = SERVER / "data" / "spoken_word"
PLAYABLE = {".mp3", ".m4a", ".m4b", ".flac", ".ogg"}  # audiobook_misc.AUDIO_EXTENSIONS: what the app can play
MULTI_STATUS = {"collection_review"}

_DISC = re.compile(r"[\(\[\-_,\s]*\b(?:dis[ck]s?|cds?|tapes?|sides?|d)[\s_#.\-]*\d+[ab]?(?:\s*(?:of|_)\s*\d+)?\b[\)\]]?", re.I)
_PART = re.compile(r"\d+(?:[ab](?![a-z]))?", re.I)


def natural(name: str) -> list:
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", name.lower()) if p]


def squash(text: str) -> str:
    text = unicodedata.normalize("NFKD", re.sub(r"['\u2019`]", "", text or "")).encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


_FIRST = re.compile(r"^\W*(prologue|preface|foreword|intro(duction)?|opening)\b", re.I)
_LAST = re.compile(r"^\W*(epilogue|afterword|after ?word|appendix|(end |closing )?credits|outro)\b", re.I)


def in_order(files: list[list]) -> list[list]:
    """Playing order. Folders go by disc number; inside one, by the numbers in the names when they say it
    plainly, so a misspelled "Disk 2" or "(Roadl Dahl) Part 1" can't jump the queue; else by name, with an
    unnumbered prologue first and an epilogue last."""
    parts = {p for f in files for p in os.path.dirname(f[0]).split("\\")}
    first_discs = {squash(_DISC.sub(" ", p)) for p in parts if _DISC.search(p)}  # "Tale" beside "Tale disc 2" is disc 1

    def folder(rel: str) -> list:
        out = []
        for part in os.path.dirname(rel).split("\\"):
            disc, base = _DISC.search(part), squash(_DISC.sub(" ", part))
            if disc or (base and base in first_discs):  # volume or book number first, then the disc
                number = int(re.findall(r"\d+", disc.group(0))[0]) if disc else 1
                out.append([(0, int(n), "") for n in re.findall(r"\d+", base)] + [(0, number, "")])
            else:
                out.append(natural(squash(part)))
        return out

    dirs: dict[str, list] = collections.defaultdict(list)
    for f in files:
        dirs[os.path.dirname(f[0])].append(f)
    done: list[list] = []
    for name in sorted(dirs, key=lambda d: folder(d + "\\x")):
        group = dirs[name]
        stems = {f[0]: os.path.splitext(os.path.basename(f[0]))[0] for f in group}
        numbered = [f for f in group if re.search(r"\d", stems[f[0]])]
        ends = [f for f in group if f not in numbered]
        front = [f for f in ends if _FIRST.search(stems[f[0]])]
        back = [f for f in ends if _LAST.search(stems[f[0]])]
        readers = (lambda t: (m := re.match(r"\W*(\d+(?:[-._ ]+\d+)*)(?![a-z])", t, re.I)) and re.findall(r"\d+", m[1]),
                   lambda t: re.findall(r"\d+", t))
        keys = None
        rest = [f for f in ends if f not in front and f not in back]
        if len(numbered) >= 0.8 * (len(group) - len(front) - len(back)) and numbered:  # a stray unnumbered extra goes last
            for n, read in enumerate(readers):
                got = [read(stems[f[0]]) for f in numbered]
                same_shape = n == 0 or len({len(g) for g in got if g}) == 1
                if all(got) and same_shape and len({tuple(map(int, g)) for g in got}) == len(got):
                    keys = {f[0]: tuple(map(int, g)) for f, g in zip(numbered, got)}
                    break
        if keys:
            done += sorted(front, key=lambda f: natural(f[0])) + sorted(numbered, key=lambda f: keys[f[0]]) \
                + sorted(rest, key=lambda f: natural(f[0])) + sorted(back, key=lambda f: natural(f[0]))
        else:
            done += sorted(group, key=lambda f: (0 if _FIRST.search(stems[f[0]]) else 2 if _LAST.search(stems[f[0]]) else 1,
                                                 natural(f[0])))
    return done


def equal_runs(files: list[list]) -> list[list[list]]:
    """Two complete copies in one folder under two naming patterns ("x 01".. and "x part 1"..): [copy, copy]."""
    runs: dict[str, list] = collections.defaultdict(list)
    for f in files:
        runs[part_pattern(os.path.basename(f[0]))].append(f)
    if len(runs) != 2:
        return [files]
    (p1, a), (p2, b) = sorted(runs.items(), key=lambda kv: -len(kv[1]))
    if re.sub(r"\b[a-z]\b", "", p1) == re.sub(r"\b[a-z]\b", "", p2):  # "chapter 1 - a" and "chapter 1 - b": halves, not copies
        return [files]
    names = [[os.path.basename(f[0]) for f in run] for run in (a, b)]
    if min(len(a), len(b)) < 3 or not all(map(one_order, names)):
        return [files]
    starts = [{int(n) for name in run for n in re.findall(r"\d+", name)} for run in names]
    x, y = duration(a), duration(b)
    if min(x, y) < 0.9 * max(x, y) or not all(1 in s for s in starts):
        return [files]
    return [a, b]


def narrator_of(files: list[list]) -> str:
    """"(read by Dick Hill)" in the folder or file name. Only what is written there."""
    m = re.search(r"\b(?:read|narrated) by ([^()\[\]\\]+)", files[0][0], re.I)
    return re.sub(r"\s+", " ", re.sub(r"\.\w{3}$|\s*\b(?:part|pt|cd|dis[ck])\s*\d+.*$", "", m[1], flags=re.I)).strip(" -_,") if m else ""


def folder_key(rel_dir: str, split_numbers: bool) -> tuple[str, ...]:
    """The folder path of a file with its disc folders removed: files with one key are one book."""
    out: list[str] = []
    for part in [p for p in rel_dir.split("\\") if p]:
        base = _DISC.sub(" ", part)
        changed = base != part
        key = squash(base)
        if changed:
            key = re.sub(r"^\d+ | \d+$", "", key)
        elif not split_numbers and not re.search(r"\b(book|bk|vol|volume|season|part)\b", key):
            key = re.sub(r" ?\d{1,2}$", "", key)  # "Title 1", "Title 2": discs of one title
        if key.isdigit() and changed:
            key = ""
        if key and (not out or out[-1] != key):
            out.append(key)
    return tuple(out)


def part_pattern(name: str) -> str:
    stem = os.path.splitext(name)[0]
    stem = re.sub(r"['\u2019`]", "", stem.lower())
    return re.sub(r"[\s_]+", " ", _PART.sub("#", stem)).strip()


def one_order(names: list[str]) -> bool:
    """True when some number in the names (a trailing a/b included) runs without repeats."""
    rows = [_PART.findall(os.path.splitext(n)[0].lower()) for n in names]
    width = min(map(len, rows))
    if not width:
        return False
    columns = [tuple(r[i] for r in rows) for i in range(width)]
    varying = [c for c in columns if len(set(c)) > 1]
    if not varying:
        return False
    combos = list(zip(*varying))
    return len(set(combos)) == len(names)


def missing_parts(names: list[str]) -> tuple[list[int], int]:
    """(absent part numbers, parts there should be) for a run like "x - 03 of 85" or "x 3"; ([], 0) if it can't tell."""
    of = [re.search(r"(\d+)\s*(?:of|_)\s*(\d+)", os.path.splitext(n)[0], re.I) for n in names]
    if all(of) and len({m.group(2) for m in of}) == 1 and len({m.group(1) for m in of}) == len(names):
        total = int(of[0].group(2))
        return sorted(set(range(1, total + 1)) - {int(m.group(1)) for m in of}), total
    rows = [re.findall(r"\d+", os.path.splitext(n)[0]) for n in names]
    for i in range(min(map(len, rows)) - 1, -1, -1):  # the last number that runs without repeats is the part
        col = [int(r[i]) for r in rows]
        if len(set(col)) >= 0.9 * len(col) and max(col) < 400:  # one number twice doesn't hide a gap
            return sorted(set(range(1, max(col) + 1)) - set(col)), max(col)
    return [], 0


def drop_numbered_twins(files: list[list]) -> tuple[list[list], int]:
    """A re-download leaves "x (2).mp3" beside "x.mp3": the numbered twin goes when the length is the same."""
    have = {rel.lower(): length for rel, length in files}
    kept = [f for f in files
            if not ((m := re.fullmatch(r"(.*?) ?\(\d\)(\.\w+)", f[0].lower()))
                    and abs(have.get(m[1] + m[2], -99.0) - f[1]) < 2)]
    return kept, len(files) - len(kept)


def split_by_book_number(files: list[list]) -> list[list[list]]:
    """"Dark Tower 2 disk 01 ... Dark Tower 3 disk 01": the disc count restarts, so the first number is the book."""
    rows = [re.findall(r"\d+", os.path.splitext(os.path.basename(f[0]))[0]) for f in files]
    if min(map(len, rows)) < 2 or len({r[-1] for r in rows}) == len(rows) or not 2 <= len({r[0] for r in rows}) <= 20:
        return [files]
    books: dict[str, list] = collections.defaultdict(list)
    for r, f in zip(rows, files):
        books[r[0]].append(f)
    if min(map(len, books.values())) < 3:
        return [files]
    return [books[k] for k in sorted(books, key=int)]


def flag_gaps(u: dict) -> None:
    """A book whose own file names say "3 of 23" and don't add up is incomplete; plain numbering that skips is noted."""
    if any(f.startswith("incomplete") for f in u["flags"]):
        return
    names = [os.path.splitext(os.path.basename(f[0]))[0] for f in u["files"]]
    if len(names) == 1 and (m := re.search(r"\b(?:side|dis[ck]|cd|tape) ?(?:\d+|[ab]|i+)\b", names[0], re.I)) and not re.search(r"\d\s*of\s*1\b", names[0], re.I):
        u["flags"].append(f"incomplete: only {m[0].lower()}")
        return
    of = [re.search(r"(\d+)\s*(?:of|_of_)\s*(\d+)", n, re.I) or re.search(r"\b(\d\d)-(\d\d)$" if len(names) > 1 else r"\b(\d\d)-([0-3]\d)$", n)  # one lone "10-97" is a date
          for n in names]
    if all(of) and len({m.group(2) for m in of}) == 1 and len({m.group(1) for m in of}) == len(names):
        total, have = int(of[0].group(2)), {int(m.group(1)) for m in of}
        gone = len(set(range(1, total + 1)) - have)
        if 1 < total < 400 and gone and max(have) <= total:
            u["flags"].append(f"incomplete: {gone} of {total} parts missing")
    elif len(names) >= 5:
        gone, total = missing_parts(names)
        if gone and len(gone) <= 0.3 * total:
            u["flags"].append(f"track numbers skip {len(gone)} of {total}")
    if len(names) >= 2 and u["group"] not in ("Radio", "Other") and not any(f.startswith("incomplete") for f in u["flags"]):
        lasts = sorted(int(m[-1]) if (m := re.findall(r"(?<!\d)\d{1,3}(?!\d)", n)) else 0 for n in names)
        if 1 < lasts[0] < 100 and lasts == list(range(lasts[0], lasts[0] + len(lasts))):  # only the tail of a longer book
            u["flags"].append(f"incomplete: the files start at number {lasts[0]}")


def split_files(files: list[list], row: dict) -> list[dict]:
    """The books inside one top-level entry: [{files, key, loose}]."""
    top = row["name"]
    multi = row["status"] in MULTI_STATUS
    groups: dict[tuple, list] = collections.defaultdict(list)
    loose: list[list] = []
    for rel, length in files:
        folder = os.path.dirname(rel)
        inner = folder[len(top):].strip("\\") if folder.lower().startswith(top.lower()) else folder
        if not inner and folder:
            loose.append([rel, length])
        else:
            groups[folder_key(inner, multi)].append([rel, length])
    if () in groups:  # only disc folders under the top: they belong with the loose files
        loose += groups.pop(())
    units = [{"key": "/".join(k), "files": v, "loose": False} for k, v in groups.items()]
    for u in list(units):  # "Ulysses" beside "Ulysses Disc 01..40" is another copy, not disc 41
        plain = [f for f in u["files"] if not _DISC.search(os.path.basename(os.path.dirname(f[0])))]
        numbers = {n for f in u["files"] for n in re.findall(r"\d+", " ".join(_DISC.findall(os.path.basename(os.path.dirname(f[0])))))}
        if plain and len(plain) < len(u["files"]) and {1, 2} <= {int(n) for n in numbers}:
            u["files"] = [f for f in u["files"] if f not in plain]
            units.append({"key": u["key"] + " (other copy)", "files": plain, "loose": False})
    if loose and (multi or units) and len(loose) > 1:
        by_pattern: dict[str, list] = collections.defaultdict(list)
        for f in loose:
            by_pattern[part_pattern(os.path.basename(f[0]))].append(f)
        rest: list[list] = []
        if len(by_pattern) == 1:
            books = split_by_book_number(loose) if multi else [loose]
            units += [{"key": f"book {n}" if len(books) > 1 else "", "files": b, "loose": len(books) > 1}
                      for n, b in enumerate(books, 1)]
        else:
            for pattern, group in by_pattern.items():
                if len(group) > 1 and one_order([os.path.basename(f[0]) for f in group]) and multi:
                    units += [{"key": pattern, "files": b, "loose": True} for b in split_by_book_number(group)]
                elif multi and all(f[1] >= 1500 for f in group):
                    units += [{"key": os.path.basename(f[0]), "files": [f], "loose": True} for f in group]
                else:
                    rest += group
            if rest:
                units.append({"key": "", "files": rest, "loose": False})
    elif loose:
        units.append({"key": "", "files": loose, "loose": False})
    for u in units:
        u["files"] = in_order(u["files"])
    return units


def common_folder(files: list[list]) -> str:
    return os.path.commonpath([os.path.dirname(f[0]) for f in files]) if files else ""


def duration(files: list[list]) -> float:
    return sum(f[1] for f in files)


def drop_inner_copy(units: list[dict]) -> None:
    """One recording twice in one entry: loose files AND a single subfolder of the same length."""
    if len(units) == 2 and "" in (units[0]["key"], units[1]["key"]):
        x, y = duration(units[0]["files"]), duration(units[1]["files"])
        if min(x, y) > 1800 and abs(x - y) < 0.03 * max(x, y):
            units[units[0]["key"] != ""]["copy"] = True  # keep the subfolder, drop the loose files


def load_inputs(data: Path) -> tuple[list[dict], dict[int, dict], str]:
    inv = json.loads((data / "spoken_word_inventory.json").read_text(encoding="utf-8"))
    with open(data / "spoken_word_triage.csv", encoding="utf-8-sig") as f:
        rows = {int(r["index"]): r for r in csv.DictReader(f)}
    return inv["titles"], rows, inv["root"]


def build_units(titles: list[dict], rows: dict[int, dict], skip: tuple[str, ...] = (),
                stray: frozenset[str] = frozenset(), split: frozenset[str] = frozenset()) -> tuple[list[dict], list[dict]]:
    """(units, left_out). A unit: id, row fields, files, flags, and whether its name still needs reading."""
    units: list[dict] = []
    left: list[dict] = []
    singles: dict[tuple, list] = collections.defaultdict(list)

    def out(row, reason, detail="", hours=None):
        left.append({"author": row["author"], "title": row["title"], "path": row["name"], "reason": reason,
                     "detail": detail, "hours": round(float(row["hours"]) if hours is None else hours, 2)})

    for i, item in enumerate(titles):
        row = rows[i]
        if item["name"] in skip:
            out(row, "already in Audiplex")
            continue
        good = [f for f in item["files"] if f[1] > 0 and f[0].lower() not in stray and os.path.splitext(f[0])[1].lower() in PLAYABLE]
        for f in item["files"]:
            if f[0].lower() in stray:
                out(row, "set aside by hand: a stray file, or a copy of a listed recording", f[0], f[1] / 3600)
        unread = [f for f in item["files"] if f[1] <= 0 and f[0].lower() not in stray and os.path.splitext(f[0])[1].lower() in PLAYABLE]
        bad = [f for f in item["files"] if os.path.splitext(f[0])[1].lower() not in PLAYABLE]
        if not good and item["files"] and all(f[0].lower() in stray for f in item["files"]):
            continue
        if not good:
            reason = ("wma or wav, the app can't play it" if bad else
                      "archive (.rar), not unpacked" if int(row["archives"] or 0) else "no readable audio")
            out(row, reason, f"{len(bad)} files" if bad else "")
            continue
        if bad:
            out(row, "wma or wav, the app can't play it", f"{len(bad)} of {len(item['files'])} files", duration(bad) / 3600)
        for f in unread:
            out(row, "damaged file, nothing can read it", f[0], 0)
        if len(item["files"]) == 1 and "\\" not in good[0][0]:
            singles[(row["author"], squash(row["title"]), part_pattern(row["name"]))].append((i, good[0]))
            continue
        good, twins = drop_numbered_twins(good)
        if twins:
            out(row, "second copy of a file in the same folder", f"{twins} files", 0)
        parts = split_files(good, row)
        if row["status"] not in MULTI_STATUS:
            drop_inner_copy(parts)
        for n, u in enumerate(parts):
            folders = {os.path.dirname(f[0]) for f in u["files"]}
            damaged = sum(len(parts) == 1 or os.path.dirname(f[0]) in folders for f in unread)
            if u.get("copy"):
                out(row, "second copy in the same folder", u["key"] or "(loose files)", duration(u["files"]) / 3600)
                continue
            whole = sum(1 for p in parts if not p.get("copy")) == 1
            copies = equal_runs(u["files"])
            if item["name"].lower() in split:  # by hand: every naming pattern is its own book
                by_name: dict[str, list] = collections.defaultdict(list)
                for f in u["files"]:
                    by_name[part_pattern(os.path.basename(f[0]))].append(f)
                copies = list(by_name.values())
            for c, files in enumerate(copies):
                units.append({"id": f"{i}.{n}" + "abcdefgh"[c - 1] * (c > 0), "row": i, "author": row["author"],
                              "title": row["title"], "series": row["series"], "kind": row["kind"], "files": in_order(files),
                              "flags": (["one of two copies in one folder"] if len(copies) > 1 else [])
                              + ([f"incomplete: {damaged} damaged file{'s' * (damaged > 1)} left out"] if damaged else []),
                              "path_key": in_order(files)[0][0] if u["loose"] or len(copies) > 1 else common_folder(files),
                              "needs_name": not whole or row["status"] in MULTI_STATUS, "hint": u["key"]})

    # numbered loose files of one title and one naming pattern become one book, in number order
    spellings = collections.Counter((author, title) for author, title, _ in singles)
    for (author, title, _pattern), group in singles.items():
        joined = len(group) > 1 and title and one_order([f[0] for _, f in group])
        for part in [group] if joined else [[one] for one in group]:
            place = {f[0]: n for n, f in enumerate(in_order([g[1] for g in part]))}
            part.sort(key=lambda g: place[g[1][0]])
            row = rows[part[0][0]]
            flags = []
            if len(part) > 1:
                flags.append(f"joined from {len(part)} loose files")
                gone, total = missing_parts([f[0] for _, f in part])
                if gone:
                    flags.append(f"incomplete: {len(gone)} of {total} parts missing")
            elif len(group) > 1 or spellings[(author, title)] > 1:
                flags.append("not joined: order unclear")
            units.append({"id": f"{part[0][0]}.s", "row": part[0][0], "author": row["author"], "title": row["title"],
                          "series": row["series"], "kind": row["kind"], "files": [f for _, f in part], "flags": flags,
                          "path_key": part[0][1][0], "needs_name": False, "hint": ""})
    taken = collections.Counter(u["path_key"] for u in units)
    for u in units:  # two books straight in one folder: each is known by its first file
        if taken[u["path_key"]] > 1:
            u["path_key"] = u["files"][0][0]
    return units, left


KIND_GROUPS = {"fiction": "Books", "nonfiction": "Books", "collection": "Books", "poetry": "Poetry", "comedy": "Comedy",
               "radio": "Radio", "otr": "Radio", "lecture": "Talks and courses", "language": "Talks and courses"}
GENERIC = re.compile(r"\b(collect(ed|ion)|poems and|short (stories|recordings|pieces)|recordings|excerpts|selections|quotes)\b", re.I)


def surnames(author: str) -> set[str]:
    """Every credited name, so "Gaiman; Pratchett" and "Pratchett; Gaiman" are the same pair."""
    return {surname(a) for a in re.split(r"[;,&]| and ", author or "")} - {""}


def surname(author: str) -> str:
    words = squash(re.split(r"[;,&]| and ", author or "")[0]).split()
    while len(words) > 1 and words[-1] in ("jr", "sr", "ii", "iii", "phd"):
        words.pop()
    return words[-1] if words else ""


def title_key(title: str) -> str:
    return re.sub(r"^(the|a|an) | incomplete$", "", squash(title))  # a hand-marked "(incomplete)" is the same title


def load_names(path: Path) -> dict[str, dict]:
    """A file of the unit -> name fields, from the reviewed names.tsv (7 tab-separated fields a line).
    Keyed by path, not by position: a file more or less must never hand a book its neighbour's name."""
    names = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) >= 3 and parts[0]:
            parts += [""] * (7 - len(parts))
            names[parts[0]] = dict(zip(("author", "title", "series", "seq", "part", "kind"), parts[1:7]))
    return names


def merge_parts(units: list[dict]) -> list[dict]:
    """Units of one top-level entry named as parts of one book become that book, in part order."""
    out: list[dict] = []
    groups: dict[tuple, list] = collections.defaultdict(list)
    for u in units:
        place = "loose" if u["id"].endswith(".s") else u["row"]  # loose files are separate entries of one folder
        groups[(place, u["author"], title_key(u["title"])) if u.get("part") else ("", u["id"], "")].append(u)
    for group in groups.values():
        shelves: dict[str, list] = collections.defaultdict(list)
        for u in group:
            shelves[os.path.dirname(u["path_key"])].append(u)
        sets = [group] if len({u.get("part") for u in group}) == len(group) else list(shelves.values())
        for part in sets:
            seen: dict[str, dict] = {}
            for u in list(part):  # the same part twice in one place, same length: one is enough
                other = seen.setdefault(u["part"], u) if u.get("part") else u
                if other is not u and abs(duration(other["files"]) - duration(u["files"])) < 0.02 * duration(u["files"]):
                    part = [x for x in part if x is not u]
            if len(part) == 1:
                out += part
            elif len({u["part"] for u in part}) < len(part):  # two of the same part in one folder
                for u in part:
                    u["flags"].append("not joined: order unclear")
                out += part
            else:
                part.sort(key=lambda u: (float(re.sub(r"[^\d.]", "", u["part"]) or 0), natural(u["path_key"])))
                out.append({**part[0], "files": [f for u in part for f in u["files"]],
                            "path_key": part[0]["files"][0][0],
                            "flags": [f"joined from {len(part)} folders"]
                            + [x for u in part for x in u["flags"] if not x.startswith(("incomplete", "not joined"))]})
    return out


def true_lengths(u: dict, size_of) -> None:
    """A split book whose first file still carries the whole book's header claims the whole book's length.
    When one file is as long as all the rest, its size at the others' rate decides: a false length is
    corrected; a real whole-book file beside its own parts is a second copy and goes."""
    files = u["files"]
    if len(files) < 4:
        return
    top = max(files, key=lambda f: f[1])
    rest = duration(files) - top[1]
    if rest < 1800 or top[1] < 0.75 * rest:
        return
    sizes = {f[0]: size_of(f[0]) for f in files}
    if not all(sizes.values()):
        u["flags"].append("one file's length looks wrong; not re-measured")
        return
    guess = sizes[top[0]] / (sum(sizes.values()) - sizes[top[0]]) * rest
    if guess < 0.6 * top[1]:
        if abs(guess - (top[1] - rest)) > 0.25 * max(guess, top[1] - rest):  # not whole book minus the rest: maybe just a lower bitrate
            u["flags"].append("one file is as long as the rest; left as listed")
            return
        u["files"] = [[f[0], round(guess, 2)] if f is top else f for f in files]
        u["flags"].append(f"one file's length corrected from {top[1] / 3600:.2f} h to {guess / 3600:.2f} h")
    elif len(files) >= 8 and abs(top[1] - rest) < 0.03 * rest:
        u["files"] = [f for f in files if f is not top]
        u["flags"].append("whole-book copy beside its parts left out")


def looks_doubled(files: list[list]) -> bool:
    """A folder that holds the same recording twice: nearly every length appears an even number of times."""
    long = [round(f[1], 1) for f in files if f[1] > 60]
    counts = collections.Counter(long)
    return (len(long) >= 8 and len(counts) >= 0.4 * len(long)  # not just equal half-hour chunks
            and sum(n for n in counts.values() if n % 2 == 0) >= 0.9 * len(long))


def incomplete(u: dict) -> bool:
    return any(f.startswith("incomplete") for f in u["flags"])


def gappy(u: dict) -> bool:
    """A tenth or more of the numbered tracks are absent."""
    m = next((m for f in u["flags"] if (m := re.match(r"track numbers skip (\d+) of (\d+)", f))), None)
    return bool(m) and int(m[1]) >= 0.1 * int(m[2])


def same_recording(a: dict, b: dict) -> bool:
    """Two copies of one reading: the lengths agree, to 3% when both name the same reader. When a reader
    is not named the lengths must be nearly equal, since two readers often land within a few minutes."""
    if a["narrator"] and b["narrator"] and a["narrator"] != b["narrator"]:
        return False
    slack = 0.03 if a["narrator"] and a["narrator"] == b["narrator"] else 0.008
    return abs(duration(a["files"]) / max(duration(b["files"]), 1) - 1) <= slack


def drop_duplicates(units: list[dict], library: list[dict], bitrate) -> tuple[list[dict], list[tuple[dict, str, str]]]:
    """(kept, [(unit, reason, the copy kept instead)]). When two copies are both plausible, both stay, flagged."""
    kept, gone = [], []
    owned: dict[tuple, list] = collections.defaultdict(list)
    for b in library:
        full = title_key(b["title"])
        short = title_key(re.split(r"[:\(\[]", b["title"])[0])
        for name in surnames(b["author"]):
            owned[(name, full)].append((b, True))
            if short and short != full:
                owned[(name, short)].append((b, False))
    clusters: dict[tuple, list[tuple[set, list]]] = collections.defaultdict(list)
    for u in units:
        who, key, hours = surnames(u["author"]) or {u["author"]}, title_key(u["title"]), duration(u["files"])
        match = None
        for b, exact in [x for name in sorted(who) for x in owned.get((name, key), [])] if u["group"] != "Radio" else []:
            ratio = hours / b["duration"] if b["duration"] else 1.0
            if (ratio <= 1.15 or 1.9 <= ratio <= 2.1) and (exact or ratio >= 0.8):  # twice = the folder holds it twice
                match = b
                break
            u["flags"].append(f"kept beside Audible's '{b['title'][:60]}' ({ratio:.0%} of its length)")
        if match:
            gone.append((u, "already on Audible", f"{match['id']} {match['title']}"))
        else:
            same_title = clusters[(key, u["group"] == "Radio")]
            for names, group in same_title:
                if names & who:
                    names |= who
                    group.append(u)
                    break
            else:
                same_title.append((set(who), [u]))
    for key, group in [(key, group) for (key, _radio), found in clusters.items() for _names, group in found]:
        if len(group) == 1:
            kept += group
            continue
        group.sort(key=lambda u: (incomplete(u), gappy(u), looks_doubled(u["files"]), -duration(u["files"])))
        keepers = [group[0]]
        for u in group[1:]:
            best = group[0]
            hours = duration(u["files"])
            small = duration(best["files"]) < 1500 or GENERIC.search(u["title"]) or not key
            other_reader = u["narrator"] and all(k["narrator"] and k["narrator"] != u["narrator"] for k in keepers)
            twin = next((k for k in keepers if same_recording(u, k)), None)
            ratio = hours / max(duration(best["files"]), 1)
            holes = (incomplete(u) and not incomplete(best)) or (gappy(u) and not gappy(best) and not incomplete(best))
            unlike = u["narrator"] and u["narrator"] != best["narrator"]  # a reader the full copy doesn't name
            if holes and not small and not unlike and duration(best["files"]) >= hours:  # never a shorter "complete" one for a longer partial
                gone.append((u, "incomplete copy", best["path_key"]))
            elif twin and incomplete(twin) == incomplete(u):
                if bitrate(u) > 1.2 * bitrate(twin):
                    u["flags"] += [f for f in twin["flags"] if f.startswith("kept beside another")]
                    keepers[keepers.index(twin)] = u
                    gone.append((twin, "same recording, lower quality", u["path_key"]))
                else:
                    gone.append((u, "same recording twice", twin["path_key"]))
            elif ratio < 0.7 and not other_reader and not small and u["group"] != "Talks and courses":
                gone.append((u, "shorter (abridged or partial) copy", best["path_key"]))
            else:
                u["flags"].append(f"kept beside another copy ({ratio:.0%} of its length)")
                keepers.append(u)
        kept += keepers
    return kept, gone


def make_list(units: list[dict], names: dict[str, dict], library: list[dict], bitrate,
              size_of=lambda rel: 0) -> tuple[list[dict], list[dict]]:
    for u in units:
        n = next((names[f[0]] for f in u["files"] if f[0] in names), None)
        u["seq"] = ""
        if n:
            u.update(author=n["author"] or ("" if n["kind"] in ("radio", "other", "lecture") else u["author"]),
                     title=n["title"] or u["title"], series=n["series"], seq=n["seq"], part=n["part"], kind=n["kind"] or u["kind"])
        elif u["needs_name"]:
            u["flags"].append("name not read")
        u["group"] = KIND_GROUPS.get(u["kind"], "Other")
    units = merge_parts(units)
    beside = []
    for u in units:
        before = u["files"]
        true_lengths(u, size_of)
        if len(u["files"]) < len(before):
            beside += [(u, f) for f in before if f not in u["files"]]
        u["narrator"] = narrator_of(u["files"])
        flag_gaps(u)
    for u in units:
        if not u["author"].strip():
            u["author"] = u["series"].strip() or "Unknown"
            u["flags"].append("author unknown" if u["author"] == "Unknown" else "author is the show's name")
        if looks_doubled(u["files"]):
            u["flags"].append("may hold the same recording twice")
    kept, gone = drop_duplicates(units, library, bitrate)
    left = [{"author": u["author"], "title": u["title"], "path": u["path_key"], "reason": why, "detail": other,
             "hours": round(duration(u["files"]) / 3600, 2)} for u, why, other in gone]
    left += [{"author": u["author"], "title": u["title"], "path": f[0], "reason": "whole book in one file beside its parts",
              "detail": u["path_key"], "hours": round(f[1] / 3600, 2)} for u, f in beside]
    books = []
    for u in sorted(kept, key=lambda u: (squash(u["author"]), title_key(u["title"]))):
        title = u["title"].strip() + (" (incomplete)" if incomplete(u) else "")
        books.append({"key": u["path_key"], "title": title, "author": u["author"].strip(), "series": u["series"].strip() or None,
                      "series_sequence": u["seq"] or None, "narrator": u["narrator"] or None, "collection": u["group"], "files": u["files"], "flags": u["flags"]})
    keys = collections.Counter(b["key"].lower() for b in books)
    for b in books:
        if keys[b["key"].lower()] > 1:
            b["key"] = b["files"][0][0]
    return books, left


_KBPS = {3: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),  # MPEG 1 layer 3
         2: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)}  # MPEG 2 and 2.5
_HZ = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def frame_kbps(data: bytes) -> int:
    """The bit rate of the first mp3 frame in `data` that is followed by another one; 0 = none."""
    def frame(at: int) -> tuple[int, int]:
        if at + 4 > len(data) or data[at] != 0xFF or data[at + 1] & 0xE6 != 0xE2:  # sync, layer 3
            return 0, 0
        version, rate, hz = data[at + 1] >> 3 & 3, data[at + 2] >> 4, data[at + 2] >> 2 & 3
        if version == 1 or not 0 < rate < 15 or hz == 3:
            return 0, 0
        kbps = _KBPS[3 if version == 3 else 2][rate]
        return kbps, (144 if version == 3 else 72) * kbps * 1000 // _HZ[version][hz] + (data[at + 2] >> 1 & 1)

    at = data.find(b"\xff")
    while at >= 0:
        kbps, size = frame(at)
        if kbps and frame(at + size)[0]:
            return kbps
        at = data.find(b"\xff", at + 1)
    return 0


def sampled_kbps(path: str) -> set[int]:
    """The bit rates at five places in an mp3. One = constant rate, so size over rate is its true length."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        return {k for part in (0.1, 0.3, 0.5, 0.7, 0.9) if f.seek(int(size * part)) and (k := frame_kbps(f.read(8192)))}


def doubtful_lengths(files: list[list], size_of, sample) -> list[str]:
    """The files whose listed length can't be trusted. A length read from a damaged header, or worked out
    from the first frame of an mp3 whose rate then changes, can be hours out. Sets are encoded alike, so
    the two largest files of a naming pattern in a folder speak for the rest."""
    sets: dict[tuple, list] = collections.defaultdict(list)
    for rel, length in files:
        size = size_of(rel)
        if size > 50_000:
            folder = os.path.dirname(rel)
            sets[(folder, part_pattern(os.path.basename(rel)) if folder else rel)].append(
                (size, rel, size * 8 / length / 1000 if length > 0 else 0.0))
    doubt = []
    for group in sets.values():
        usual = sorted(k for _, _, k in group)[len(group) // 2]
        mp3 = [g for g in sorted(group, reverse=True) if g[1].lower().endswith(".mp3") and 7 <= g[2] <= 340]
        varies = False
        for _, rel, k in mp3[:2]:
            rates = sample(rel)
            if rates and any(abs(k - c) < 0.015 * c + 0.6 for c in {*_KBPS[3], *_KBPS[2]} - {0}):  # looks like size over first frame
                varies = varies or any(abs(k - rate) > 0.03 * rate + 1 for rate in rates)
            elif rates:  # an average from a header: it has to lie among the rates really found
                varies = varies or not 0.85 * min(rates) <= k <= 1.15 * max(rates)
        for size, rel, k in group:
            wild = k < 7 or (k > 340 and not rel.lower().endswith(".flac"))
            if wild or varies or (len(group) >= 3 and size > 1_000_000 and not 0.6 < k / max(usual, 1) < 1.7):
                doubt.append(rel)
    return doubt


def measured_length(path: str, read_slowly=None) -> float:
    """Seconds, counted over the whole file by ffmpeg without decoding; 0 when it can't be read.
    `read_slowly(path)` yields the bytes at a kind pace; an mp4 needs its end first, so it is opened directly."""
    piped = read_slowly is not None and path.lower().endswith((".mp3", ".ogg", ".flac"))
    with tempfile.TemporaryFile() as said:
        run = subprocess.Popen(["ffmpeg", "-hide_banner", "-i", "pipe:0" if piped else path, "-map", "0:a:0", "-c", "copy",
                                "-f", "null", "-"], stdin=subprocess.PIPE if piped else subprocess.DEVNULL, stderr=said)
        try:
            for block in read_slowly(path) if piped else ():
                run.stdin.write(block)
        except OSError:  # ffmpeg gave up on it
            pass
        run.communicate()
        said.seek(0)
        found = re.findall(r"time=(\d+):(\d+):([\d.]+)", said.read().decode("utf-8", "replace"))
    return int(found[-1][0]) * 3600 + int(found[-1][1]) * 60 + float(found[-1][2]) if found else 0.0


def fix_lengths(titles: list[dict], root: str, size_of) -> int:
    """Step 0. Appends to lengths_fixed.tsv, so it can stop when the owner sits down and carry on later."""
    from import_spoken_word import owner_present
    owner_present()  # puts Pantheon's src on the path
    import io_throttle

    def busy() -> tuple[bool, str]:  # a PAUSE file holds it for another job on the same drive
        why = "PAUSE file" if (OUT / "PAUSE").exists() else owner_present()
        return bool(why), why

    pace = io_throttle.RateLimiter(io_throttle.DEFAULT_RATE_MB * io_throttle.MB)
    gate = io_throttle.Gate(presence=busy, limiter=pace, log=lambda m: print(m, flush=True))

    def read_slowly(path: str):
        with open(path, "rb") as f:
            while block := f.read(io_throttle.MB):
                gate.checkpoint()
                pace.consume(len(block))
                yield block

    done = load_lengths()
    files = [f for t in titles for f in t["files"] if os.path.splitext(f[0])[1].lower() in PLAYABLE]
    looked = [0]

    def sample(rel: str) -> set[int]:
        looked[0] += 1
        gate.checkpoint()
        try:
            return sampled_kbps(os.path.join(root, rel))
        except OSError:
            return set()

    doubt = [rel for rel in doubtful_lengths(files, size_of, sample) if rel not in done]
    print(f"{looked[0]} files sampled, {len(doubt)} to measure, {sum(map(size_of, doubt)) / 1e9:.1f} GB", flush=True)
    with open(OUT / "lengths_fixed.tsv", "a", encoding="utf-8", newline="\n") as out:
        for n, rel in enumerate(doubt, 1):
            gate.checkpoint()
            out.write(f"{rel}\t{measured_length(os.path.join(root, rel), read_slowly):.2f}\n")
            out.flush()
            if n % 200 == 0:
                print(f"{n} of {len(doubt)} measured", flush=True)
    print("lengths done", flush=True)
    return 0


def load_lengths() -> dict[str, float]:
    path = OUT / "lengths_fixed.tsv"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return {rel: float(sec) for rel, sec in (x.split("\t") for x in lines)}


def load_library(db: str, root: str) -> list[dict]:
    """His Audible books, the ones split into a file per chapter included; not what already came from this folder."""
    con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    try:
        return [dict(id=i, title=t or "", author=a or "", duration=d or 0.0) for i, t, a, d, p in con.execute(
            "SELECT id, title, author, duration_seconds, file_path FROM books "
            "WHERE category IN ('audiobook_clean', 'audiobook_misc') AND shelf IS NULL")
            if not (p or "").lower().startswith(root.lower())]
    finally:
        con.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("step", choices=["lengths", "units", "list"])
    ap.add_argument("--data", type=Path, default=os.environ.get("AUDIPLEX_SPOKEN_DATA"),
                    help="folder with the inventory and triage CSV (default: from local_paths.json)")
    ap.add_argument("--skip", nargs="*", default=["Alan Watts"], help="top-level folders already in Audiplex")
    ap.add_argument("--db", default=str(SERVER / "audiplex.db"), help="read-only: the Audible books to compare with")
    args = ap.parse_args(argv)
    def listed(name: str) -> frozenset[str]:  # decisions made by hand, one path a line
        path = OUT / name
        return frozenset(x.strip().lower() for x in path.read_text(encoding="utf-8").splitlines() if x.strip()) \
            if path.exists() else frozenset()

    if args.data is None:
        sys.path.insert(0, str(SERVER.parent))
        import audiplex_paths
        args.data = Path(audiplex_paths.pantheon("data", "audiobook_whisper"))
    titles, rows, root = load_inputs(args.data)
    OUT.mkdir(parents=True, exist_ok=True)
    sizes: dict[str, dict] = {}

    def size_of(rel: str) -> int:
        folder = os.path.join(root, os.path.dirname(rel))
        if folder not in sizes:
            try:
                with os.scandir(folder) as entries:
                    sizes[folder] = {e.name.lower(): e.stat().st_size for e in entries}
            except OSError:
                sizes[folder] = {}
        return sizes[folder].get(os.path.basename(rel).lower(), 0)

    if args.step == "lengths":
        return fix_lengths(titles, root, size_of)
    fixed = load_lengths()
    for t in titles:
        for f in t["files"]:
            f[1] = fixed.get(f[0], f[1])
    units, left = build_units(titles, rows, tuple(args.skip), listed("stray_files.txt"), listed("split_by_pattern.txt"))
    if args.step == "list":
        def bitrate(u: dict) -> float:  # one stat, only for copies of equal length
            try:
                rel, length = max(u["files"], key=lambda f: f[1])
                return os.path.getsize(os.path.join(root, rel)) / max(length, 1)
            except OSError:
                return 0.0

        names = load_names(OUT / "names.tsv")
        if (OUT / "names_fixed.tsv").exists():  # corrections made by hand win
            names.update(load_names(OUT / "names_fixed.tsv"))
        books, more = make_list(units, names, load_library(args.db, root), bitrate, size_of)
        left += more
        (OUT / "import_list.json").write_text(json.dumps({"root": root, "books": books, "left_out": left},
                                                         ensure_ascii=False, indent=0), encoding="utf-8")
        with open(OUT / "left_out.tsv", "w", encoding="utf-8", newline="\n") as f:
            for x in sorted(left, key=lambda x: (x["reason"], x["author"], x["title"])):
                f.write("\t".join(str(x[k]) for k in ("reason", "author", "title", "hours", "path", "detail")) + "\n")
        print(f"{len(books)} books, {len({b['author'] for b in books})} authors, "
              f"{sum(duration(b['files']) for b in books) / 3600:.0f} h, {sum(len(b['files']) for b in books)} files")
        for reason, n in collections.Counter(x["reason"] for x in left).most_common():
            print(f"  left out: {n:4} {reason}")
        return 0
    todo = [u for u in units if u["needs_name"]]
    (OUT / "units.json").write_text(json.dumps({"units": units, "left_out": left}, ensure_ascii=False), encoding="utf-8")
    with open(OUT / "names_todo.tsv", "w", encoding="utf-8", newline="\n") as f:
        for u in todo:
            f.write("\t".join([u["files"][0][0], rows[u["row"]]["author"], u["path_key"],
                               str(len(u["files"])), f"{duration(u['files']) / 3600:.1f}h"]) + "\n")
    print(f"{len(units)} units ({len(todo)} need a name), {len(left)} left-out rows, "
          f"{sum(len(u['files']) for u in units)} files, {sum(duration(u['files']) for u in units) / 3600:.0f} h")
    return 0


if __name__ == "__main__":
    sys.exit(main())
