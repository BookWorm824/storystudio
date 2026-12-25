"""The karaoke fix-it page: after the karaoke is made, she plays the song, sees the words light
up, clicks a line that's off and fixes just that line (move it, change its words, line it up
again from where it's sung). Nothing is timed again from scratch: one line is lined up again
in a moment from the letters the speech model heard (saved by ss_karaoke_worker.py), and only
the lyrics video is made again when she saves.
"""
import json
import re
import subprocess
from pathlib import Path

import numpy as np

from ss_core import NOWIN, StoryError, ffmpeg, log, run

_EM = {"path": None, "mtime": 0.0}


def _dir(st):
    return Path(st["work"]) / "karaoke"


def _clip(st):
    return _dir(st) / "edit.mp4"


def _em_path(st):
    return _dir(st) / "emissions.npz"


def ready(st):
    return _clip(st).exists() and _em_path(st).exists()


def _check(st):
    if not st or st.get("mode") != "karaoke" or not (st.get("karaoke") or {}).get("lines"):
        raise StoryError("Make the karaoke first, then you can fix it here.")


# ---------------------------------------------------------------------------
# getting ready (the first time only): a small copy of the video, and the letters heard
# ---------------------------------------------------------------------------
def prepare(st, progress=None, cancel=None):
    _check(st)
    say = progress or (lambda f, m: None)
    work = _dir(st)
    work.mkdir(parents=True, exist_ok=True)
    if not _clip(st).exists():
        say(0.05, "Making a small copy of the video to play while you fix the lyrics…")
        song = work / "song.wav"
        dur = f"{float(st['duration']):.3f}"
        pic = st.get("video") or st.get("picture") or ""
        tmp = work / "edit.tmp.mp4"
        audio = "1:a:0"
        if st.get("video") and Path(pic).exists():   # a video file: its own picture and sound
            ins, audio = ["-i", pic], "0:a:0"
        elif pic and Path(pic).exists():
            ins = ["-i", pic, "-i", str(song)]
        else:                                       # no picture: a black screen with the song
            ins = ["-f", "lavfi", "-i", "color=c=black:s=640x360:r=24", "-i", str(song)]
        run([ffmpeg(), "-y", "-v", "error"] + ins +
            ["-map", "0:v:0", "-map", audio, "-t", dur, "-vf", "scale=-2:360,format=yuv420p",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "27", "-g", "24",
             "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(tmp)])
        tmp.replace(_clip(st))
    if cancel and cancel():
        raise StoryError("Stopped.")
    if not _em_path(st).exists():
        say(0.4, "Listening to the singing again (only this once)…")
        voc = work / "vocals.wav"
        job = {"mode": "emissions", "models_dir": str(_models()), "ffmpeg": ffmpeg(),
               "vocals": str(voc if voc.exists() else work / "song.wav"),
               "words": [], "em_out": str(_em_path(st))}
        (work / "job_em.json").write_text(json.dumps(job), encoding="utf8")
        import ss_sounds as S
        from ss_core import APP_DIR
        with open(work / "worker_em_log.txt", "w", encoding="utf8") as err:
            r = subprocess.run([S.python_exe(), str(APP_DIR / "ss_karaoke_worker.py"),
                                str(work / "job_em.json")], stdout=subprocess.PIPE, stderr=err,
                               text=True, encoding="utf8", errors="replace", **NOWIN)
        if not _em_path(st).exists():
            log("karaoke fix-it: emissions failed", r.stdout[-800:])
            raise StoryError("StoryStudio couldn't get the song ready for fixing. Try making "
                             "the karaoke again.")
    say(1.0, "Ready")


def _models():
    from ss_core import MODELS
    return MODELS


# ---------------------------------------------------------------------------
# what the page shows
# ---------------------------------------------------------------------------
def view(st, settings, media_url):
    _check(st)
    k = st["karaoke"]
    lines = []
    for n, l in enumerate(k["lines"]):
        lines.append({"id": n, "added": bool(l.get("added")), "long_ok": bool(l.get("long_ok")),
                      "words": [
            {"t": w["text"], "n": w.get("norm", ""), "s": round(float(w["start"]), 3),
             "e": round(float(w["end"]), 3), "sc": round(float(w.get("score", 1.0)), 2)}
            for w in l["words"]]})
    texts = [l["text"] for l in k["lines"]] + [t for _, t in k.get("left_rows") or []]
    import ss_karaoke as K
    style, _rows = K.style_of(settings)
    col = lambda c: "#%02x%02x%02x" % tuple(c[:3])
    return {"lines": lines, "left": [t for _, t in k.get("left_rows") or []],
            "extra": [{"s": x["start"], "e": x["end"], "heard": x.get("heard", ""),
                       "guess": suggest(x.get("heard", ""), texts)}
                      for x in k.get("extra") or []],
            "duration": float(st["duration"]), "clip": media_url(str(_clip(st))),
            "can_align": _em_path(st).exists(),
            # a draft of her fixes belongs to one making of the karaoke (the listening can be
            # kept from one making to the next, so its date alone doesn't tell them apart)
            "key": f"{_dir(st)}|{_em_path(st).stat().st_mtime if _em_path(st).exists() else 0}"
                   f"|{_made(st)}",
            "base": col(style["base"]), "fill": col(style["fill"])}


def _letters(text):
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def long_lines(k):
    """The lines that take far longer than the same words do elsewhere in the song (their
    place in k["lines"]): most likely the line is sung twice there, or a line is missing after
    it and this one was stretched over it. Not the ones she has said are right, and not the
    last line of the song (songs often end on a long held line). (The same rule as kLong on
    the page.)"""
    out, lines = [], k.get("lines") or []
    for i, l in enumerate(lines[:-1]):
        me, d = _letters(l["text"]), l["end"] - l["start"]
        if len(me) < 6 or l.get("long_ok"):
            continue
        others = [x["end"] - x["start"] for x in lines if x is not l and _letters(x["text"]) == me]
        others = [x for x in others if x > 1]
        if not others:
            continue
        ref = sorted(others)[(len(others) - 1) // 2]     # the usual one: one squeezed copy of
        if d >= 1.9 * ref and d - ref >= 2:              # the line doesn't make the rest "long"
            out.append(i)
    return out


def _made(st):
    p = _dir(st) / "timing.json"
    return p.stat().st_mtime if p.exists() else 0


def suggest(heard, texts):
    """The rows to offer for a stretch of singing that isn't in the lyrics there: what the
    speech AI heard, a phrase a row, for her to correct. A phrase (or two or three together)
    that sounds like a line of the lyrics becomes that line, spelled her way."""
    import difflib
    rows = [r.strip(" ,.;:!?") for r in re.split(r"(?<=[.!?;,])\s+", str(heard).strip())]
    rows = [r for r in rows if _letters(r)]
    cands = []
    for t in texts:
        if len(_letters(t)) >= 6 and t not in cands:
            cands.append(t)

    def line_like(text):
        best = (0.0, None)
        for t in cands:
            r = difflib.SequenceMatcher(None, _letters(t), _letters(text), autojunk=False).ratio()
            if r > best[0]:
                best = (r, t)
        return best

    out, kinds, i = [], set(), 0
    while i < len(rows):
        for n in (3, 2, 1):                      # "So come little camel," + "brave and true"
            r, t = line_like(" ".join(rows[i:i + n])) if i + n <= len(rows) else (0.0, None)
            if r >= (0.55 if n == 1 else 0.85):
                out.append(t)
                kinds.add("lyrics")
                i += n
                break
        else:
            if out and kinds == {"heard"} and len(out[-1].split()) < 3:
                out[-1] += " " + rows[i]         # no one- or two-word rows by themselves
            else:
                out.append(rows[i][:1].upper() + rows[i][1:])
            kinds.add("heard")
            i += 1
    return {"lines": out[:8], "from": "lyrics" if kinds == {"lyrics"} else
            "heard" if kinds <= {"heard"} else "mixed"}


def heard_between(st, t0, t1):
    """The words the speech AI heard in the song between t0 and t1 (kept from when the karaoke
    was made; none for karaoke made by an older StoryStudio)."""
    try:
        words = json.loads((_dir(st) / "heard.json").read_text(encoding="utf8"))
    except (OSError, ValueError):
        return []
    return [str(w.get("t", "")) for w in words
            if float(t0) <= (float(w["s"]) + float(w["e"])) / 2 <= float(t1)]


def guess(st, t0, t1):
    """The lines that seem to be sung between t0 and t1, for "More lines are sung here": the
    words heard there, matched to the lines of the lyrics word by word (a line sung twice in a
    row is found twice). {lines: [text], from: "lyrics" | "heard" | "mixed" | ""}."""
    import difflib
    _check(st)
    k = st["karaoke"]
    cands = []
    for t in [l["text"] for l in k["lines"]] + [t for _, t in k.get("left_rows") or []]:
        if len(_letters(t)) >= 4 and t not in cands:
            cands.append(t)
    heard = [w for w in heard_between(st, t0, t1) if _letters(w)]
    out, kinds, loose, i = [], set(), [], 0

    def flush():
        if len(loose) == 1:                      # one stray word is more often a mis-hearing
            del loose[:]
        if loose:
            row = " ".join(loose).strip(" ,.;:!?")
            out.append(row[:1].upper() + row[1:])
            kinds.add("heard")
            del loose[:]
    while i < len(heard) and len(out) < 12:
        best = (0.0, None, 0)
        for t in cands:
            n = len(t.split())
            # (near the end of what was heard, a line can be cut short: try what is left)
            for m in sorted({min(m, len(heard) - i) for m in range(max(1, n - 2), n + 3)}):
                r = difflib.SequenceMatcher(None, _letters(t), _letters("".join(heard[i:i + m])),
                                            autojunk=False).ratio()
                if r > best[0]:
                    best = (r, t, m)
        if best[0] >= 0.7:
            flush()
            out.append(best[1])
            kinds.add("lyrics")
            i += best[2]
        else:
            loose.append(heard[i])
            i += 1
    flush()
    return {"lines": out, "from": "" if not out else "lyrics" if kinds == {"lyrics"} else
            "heard" if kinds == {"heard"} else "mixed"}


def place_lines(st, texts, t0, t1, rows=None):
    """Several lines sung one after another between t0 and t1: each line's words with times.
    texts: typed lines; or rows: lines already on the page ([[{t, n}]])."""
    rows = rows if rows else [words_of(t) for t in texts or []]
    rows = [[w for w in r if (w.get("n") or "").strip("- ")] for r in rows]
    rows = [r for r in rows if r]
    if not rows:
        raise StoryError("Type the words that are sung there first.")
    got = align_line(st, [w for r in rows for w in r], t0, t1)
    out, i = [], 0
    for r in rows:
        out.append(got[i:i + len(r)])
        i += len(r)
    return out


# ---------------------------------------------------------------------------
# lining one line up again
# ---------------------------------------------------------------------------
def _load_em(st):
    p = _em_path(st)
    if not p.exists():
        return None
    m = p.stat().st_mtime
    if _EM.get("path") != str(p) or _EM.get("mtime") != m:
        z = np.load(p)
        _EM.update(path=str(p), mtime=m, em=z["em"].astype(np.float32),
                   frame_sec=float(z["frame_sec"]), blank=int(z["blank"]), sep=int(z["sep"]),
                   vocab=json.loads(str(z["vocab"])))
    return _EM


def force_align(em, word_tokens, blank, sep=-1):
    """CTC forced alignment (the same idea as torchaudio's forced_align) of these words over
    em (frames x letters, log chances). Returns [(first frame, end frame, score) or None] for
    each word, or None when there are too few frames for the letters."""
    y, owner = [], []
    for wi, toks in enumerate(word_tokens):
        if not toks:
            continue
        if y and sep >= 0:
            y.append(sep)
            owner.append(-1)
        y += toks
        owner += [wi] * len(toks)
    T, L = len(em), len(y)
    if not L:
        return [None] * len(word_tokens)
    need = L + sum(1 for a, b in zip(y, y[1:]) if a == b)
    if T < need:
        return None
    S = 2 * L + 1
    ext = np.full(S, blank, dtype=np.int64)
    ext[1::2] = y
    skip = np.zeros(S, dtype=bool)
    skip[2:] = (ext[2:] != blank) & (ext[2:] != ext[:-2])
    NEG = -1e30
    alpha = np.full(S, NEG)
    alpha[0] = em[0, ext[0]]
    alpha[1] = em[0, ext[1]]
    back = np.zeros((T, S), dtype=np.int8)
    cols = np.arange(S)
    for t in range(1, T):
        a1 = np.empty(S)
        a1[0], a1[1:] = NEG, alpha[:-1]
        a2 = np.full(S, NEG)
        a2[2:] = alpha[:-2]
        a2[~skip] = NEG
        stack = np.stack([alpha, a1, a2])
        k = stack.argmax(0)
        alpha = stack[k, cols] + em[t, ext]
        back[t] = k
    s = S - 1 if alpha[S - 1] >= alpha[S - 2] else S - 2
    path = np.empty(T, dtype=np.int64)
    for t in range(T - 1, -1, -1):
        path[t] = s
        s -= int(back[t, s])
    spans = {}
    for t in range(T):
        st_ = path[t]
        if st_ % 2 == 1:
            o = owner[(st_ - 1) // 2]
            if o < 0:
                continue
            w = spans.setdefault(o, [t, t + 1, []])
            w[1] = t + 1
            w[2].append(float(np.exp(em[t, ext[st_]])))
    return [(spans[i][0], spans[i][1], sum(spans[i][2]) / len(spans[i][2]))
            if i in spans else None for i in range(len(word_tokens))]


def words_of(text):
    """Typed words -> [{t, n}] the way the lyrics are read (numbers, "(x2)" and notes too)."""
    import ss_karaoke as K
    toks = (text or "").split()
    if not toks:
        return []
    toks = K.case_line(toks, True)                  # God and Jesus keep their capitals
    out = []
    for l in K.parse_lyrics(" ".join(toks))[:1]:
        out += [{"t": w["text"], "n": w["norm"]} for w in l["words"]]
    return out


def align_line(st, words, t0, t1):
    """Times for one line's words, sung between t0 and t1 (seconds). words: [{t, n}]."""
    _check(st)
    t0, t1 = max(0.0, float(t0)), min(float(st["duration"]), float(t1))
    words = [w for w in words if (w.get("n") or "").strip("- ")]
    if not words:
        raise StoryError("Type the words of the line first.")
    E = _load_em(st)
    if E is None or t1 - t0 < 0.3:
        return _spread(words, t0, max(t1, t0 + 0.5 * len(words)))
    fs, vocab = E["frame_sec"], E["vocab"]
    # a hyphenated word ("RING-A-LING") is lined up part by part, and timed as one word
    toks, owner = [], []
    for i, w in enumerate(words):
        parts = [[vocab[c] for c in part if c in vocab and c != "|"]
                 for part in w["n"].upper().split("-")]
        parts = [p for p in parts if p] or [[]]
        toks += parts
        owner += [i] * len(parts)
    f0 = int(t0 / fs)
    f1 = min(len(E["em"]), max(int(t1 / fs) + 1, f0 + 2))
    parts_got = None
    while parts_got is None:
        parts_got = force_align(E["em"][f0:f1], toks, E["blank"], E["sep"])
        if parts_got is None:                       # too little time: give it a bit more
            if f1 >= len(E["em"]):
                return _spread(words, t0, t1)
            f1 = min(len(E["em"]), f1 + int(1.0 / fs))
    got = []
    for i in range(len(words)):
        gs = [g for g, o in zip(parts_got, owner) if o == i and g]
        got.append((gs[0][0], gs[-1][1], sum(g[2] for g in gs) / len(gs)) if gs else None)
    out = []
    for w, g in zip(words, got):
        if g:
            out.append({"t": w["t"], "n": w["n"], "s": round((f0 + g[0]) * fs, 3),
                        "e": round((f0 + g[1]) * fs, 3), "sc": round(g[2], 2)})
        else:
            out.append({"t": w["t"], "n": w["n"]})
    # a word that ran on into the next line's singing (a low match stretches to fill the room):
    # no word lasts more than three times the line's usual word (held notes still fit)
    durs = sorted(w["e"] - w["s"] for w in out if "s" in w)
    if durs:
        cap = max(1.5, 3 * durs[len(durs) // 2])
        for w in out:
            if "s" in w and w["e"] - w["s"] > cap:
                w["e"] = round(w["s"] + cap, 3)
    _fill(out, t0, (f1 * fs))
    return out


def _spread(words, t0, t1):
    n = len(words)
    step = (t1 - t0) / max(1, n)
    return [{"t": w["t"], "n": w["n"], "s": round(t0 + i * step, 3),
             "e": round(t0 + (i + 0.85) * step, 3), "sc": 0.0} for i, w in enumerate(words)]


def _fill(out, t0, t1):
    """Words with no letters the model knows get times between their neighbours."""
    for i, w in enumerate(out):
        if "s" in w:
            continue
        a = next((out[j]["e"] for j in range(i - 1, -1, -1) if "s" in out[j]), t0)
        b = next((out[j]["s"] for j in range(i + 1, len(out)) if "s" in out[j]), t1)
        w.update(s=round(a, 3), e=round(max(a + 0.1, b), 3), sc=0.0)


# ---------------------------------------------------------------------------
# saving what she fixed, and making the lyrics video again
# ---------------------------------------------------------------------------
def save(st, lines, left, extra=None):
    """lines: [{id, words: [{t, n, s, e}]}] in any order; left: the left-out lines still not
    placed (their text); extra: the stretches of singing with no lyrics she hasn't dealt with
    ([{s, e}]; None keeps them all)."""
    _check(st)
    k = st["karaoke"]
    dur = float(st["duration"])
    new = []
    for l in lines or []:
        ws = []
        for w in l.get("words") or []:
            t = str(w.get("t") or "").strip()
            if not t:
                continue
            s = min(max(0.0, float(w["s"])), dur)
            e = min(max(s + 0.05, float(w["e"])), dur + 0.5)
            ws.append({"text": t, "norm": str(w.get("n") or ""), "start": s, "end": e,
                       "score": float(w.get("sc", 1.0))})
        if not ws:
            continue
        for a, b in zip(ws, ws[1:]):                # words in order, never going back
            if b["start"] < a["start"]:
                b["start"] = a["start"]
            b["end"] = max(b["end"], b["start"] + 0.05)
        old = k["lines"][l["id"]] if isinstance(l.get("id"), int) and \
            0 <= l["id"] < len(k["lines"]) else {}
        new.append({"text": " ".join(w["text"] for w in ws), "words": ws,
                    "start": ws[0]["start"], "end": ws[-1]["end"], "src": old.get("src", -1)})
        if l.get("added"):                          # still to be checked
            new[-1]["added"] = True
        if l.get("long_ok"):                        # it takes long, and she said that's right
            new[-1]["long_ok"] = True
    if not new:
        raise StoryError("There are no lyrics left to show.")
    new.sort(key=lambda l: l["start"])
    for a, b in zip(new, new[1:]):                  # a line ends before the next one starts
        limit, a0 = b["start"] - 0.02, a["start"]
        a1 = a["words"][-1]["end"]
        if a1 > limit and limit - a0 > 0.1:         # squeeze the line into the room it has
            f = (limit - a0) / (a1 - a0)
            for w in a["words"]:
                w["start"] = a0 + (w["start"] - a0) * f
                w["end"] = a0 + (w["end"] - a0) * f
        a["end"] = a["words"][-1]["end"]
    # lines not showing: the ones left out when it was made, and the ones she took out
    from collections import Counter
    want = Counter(str(t) for t in left or [])
    rows = []
    for i, t in k.get("left_rows") or []:
        if want[t] > 0:
            rows.append((i, t))
            want[t] -= 1
    rows += [(-1, t) for t, n in want.items() for _ in range(n)]
    k.update(lines=new, total=sum(len(l["words"]) for l in new),
             weak=sum(1 for l in new for w in l["words"] if w.get("score", 1) < 0.15),
             left_rows=rows, left_out=[t for _, t in rows], bad_times=[], repeats=[],
             extra=[x for x in k.get("extra") or []
                    if not any(l["start"] < x["end"] and l["end"] > x["start"] for l in new)
                    and (extra is None or any(abs(float(y.get("s", -9)) - x["start"]) < 0.05
                                              for y in extra))],
             fixed=True)
    import storysound as E
    E.save(st)


def remake(st, settings, progress=None, cancel=None):
    import ss_karaoke as K
    _check(st)
    return K.make_outputs(st, settings, progress, cancel)
