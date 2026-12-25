"""Karaoke lyrics: paste the song's lyrics; every word lights up as it is sung.

    lines = parse_lyrics(text)
    time_lyrics(st, lines, progress)      # times every word to the singing (on the timeline)
    render_overlay(st, out_mov)           # a see-through video: words fill with colour
    karaoke(st, settings, text, progress) # all of it + preview movie + Premiere project copy
"""
import json
import math
import re
import subprocess
from pathlib import Path

import numpy as np

from ss_core import APP_DIR, MODELS, NOWIN, StoryError, ffmpeg, fmt_time, log, run, safe_name
import ss_media as M

SECTION = re.compile(r"^\s*\[.*\]\s*$")                # [Chorus], [anything]
# a line in round brackets is a label only when it reads like one: "(Verse 2)", "(Chorus x2)".
# Otherwise it is sung: "(Shine, shine)", "(Ooh) I love you (ooh)".
PAREN_LABEL = re.compile(r"^\s*\(\s*(verse|chorus|pre[- ]?chorus|post[- ]?chorus|bridge|intro|"
                         r"outro|hook|refrain|interlude|instrumental|solo|break|tag|ending|"
                         r"spoken|repeat|x\s*\d)(?![a-z])[^()]*\)\s*$", re.I)
# "x2" at the end of a line, on its own or in brackets ("max 2" is not a repeat)
REPEAT = re.compile(r"(?:^|(?<=[\s\[(]))\s*[\[(]?\s*x\s*(\d)\s*[\])]?\s*$", re.I)
ONES = ("ZERO ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINE TEN ELEVEN TWELVE THIRTEEN FOURTEEN "
        "FIFTEEN SIXTEEN SEVENTEEN EIGHTEEN NINETEEN").split()
TENS = "TWENTY THIRTY FORTY FIFTY SIXTY SEVENTY EIGHTY NINETY".split()


def number_words(n):
    """How a number is sung, as letters for lining it up with the singing: 5 -> FIVE."""
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10 - 2] + (ONES[n % 10] if n % 10 else "")
    if n < 1000:
        return ONES[n // 100] + "HUNDRED" + (number_words(n % 100) if n % 100 else "")
    return "".join(ONES[int(d)] for d in str(n))


# a section name on a line of its own, without brackets: "Verse 1", "Final Chorus", "Bridge:"
PLAIN_LABEL = re.compile(
    r"^\s*(?:(?:final|last|first|second|third|fourth|1st|2nd|3rd|4th|repeat|short|end)\s+)?"
    r"(?:verse|chorus|pre[- ]?chorus|post[- ]?chorus|bridge|intro|outro|hook|refrain|"
    r"interlude|instrumental|solo|break|breakdown|tag|ending|coda|vamp|spoken(?:\s+part)?)"
    r"(?:\s+(?:\d+|[ivx]+|one|two|three|four))?(?:\s*[\[(]?\s*x\s*\d\s*[\])]?)?\s*:?\s*$", re.I)
# a note in round brackets, not sung: "(pronounced took)", "(spoken)", "(kids shout)"
NOTE_WORDS = re.compile(
    r"(?<![a-z])(pronounced|pronunciation|say it|says|rhymes with|sounds like|spoken|speak|"
    r"speaking|whisper\w*|shout\w*|yell\w*|softly|slowly|slower|faster|louder|quietly|gently|"
    r"repeat\w*|harmon\w*|backing|backup|background|ad[- ]?lib\w*|instrumental|music|"
    r"pause|beat|clap\w*|stomp\w*|snap\w*|kids|children|everyone|together|girls?|boys?|"
    r"choir|crowd|sound effects?|sfx|optional|note|fade\w*|laugh\w*|giggle\w*|sung by|"
    r"singer|lead|chorus|verse|bridge)(?![a-z])", re.I)
PRONOUNCED = re.compile(r"^\s*(?:pronounced|say(?:\s+it)?(?:\s+like)?|rhymes with|sounds like)"
                        r"\s*:?\s*[\"'\u2018\u2019\u201c\u201d]?\s*([A-Za-z' -]{1,30}?)\s*"
                        r"[\"'\u2018\u2019\u201c\u201d]?\s*$", re.I)
SAYS = "\x01"                    # "toque\x01TOOK": shown as written, lined up as it's sung


def _no_symbols(s):
    """Emoji, music notes and decorations (🎶 ♪ * ~ •) are not shown on the karaoke screen."""
    import unicodedata
    out = []
    for ch in s:
        cat = unicodedata.category(ch)
        if cat in ("So", "Sk", "Cs", "Co", "Mn") and ch not in "'`":
            continue
        if ch in "*~•|_#^=<>\ufe0f\u200d":
            continue
        out.append(ch)
    return "".join(out)


def clean_line(raw):
    """One line of pasted lyrics, ready for the screen: notes in brackets taken out (a
    "(pronounced took)" note is used to line the word up with how it's sung), [anything in
    square brackets] and {curly} taken out, emoji and music notes taken out, and the spacing
    and dashes tidied ("breath\u2014whoa!" -> "breath \u2014 whoa!", "trash ," -> "trash,")."""
    s = _no_symbols(raw)
    s = re.sub(r"\[[^\[\]]*\]|\{[^{}]*\}", " ", s)

    def paren(m):
        inner = m.group(1).strip()
        p = PRONOUNCED.match(inner)
        if p:
            letters = re.sub(r"[^A-Za-z']", "", p.group(1)).upper().strip("'")
            return SAYS + letters if letters else " "
        if PAREN_LABEL.match("(" + inner + ")") or REPEAT.fullmatch("(" + inner + ")") or \
                (NOTE_WORDS.search(inner) and len(inner.split()) <= 8):
            return " "
        return m.group(0)                           # "(ooh)": sung, so it stays
    s = re.sub(r"\s*\(([^()]*)\)", paren, s)
    s = re.sub(r"(?<=[A-Za-z!?,.])\s*[\u2014\u2013]\s*(?=[A-Za-z])", " \u2014 ", s)
    s = re.sub(r"\s+([,.!?;:])", r"\1", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    s = re.sub(r"^[\s,;:\-\u2014\u2013]+", "", s)
    return s


QUOTES = "\"\u201c\u201d\u00ab\u00bb"
EDGE_PUNCT = ",.;:\u2014\u2013\u2026-()[]"


def screen_text(word):
    """A word as it shows on screen: lyrics don't show commas, full stops, semicolons, colons,
    dashes or quotation marks (the line breaks show the pauses). Apostrophes ("You're",
    "singin'") and question and exclamation marks stay. "" for a word that is only punctuation."""
    t = "".join(ch for ch in str(word) if ch not in QUOTES)
    while True:
        u = t.strip(EDGE_PUNCT + " ")
        u = re.sub(r"[,.;:\u2014\u2013\u2026]+(?=[!?]+$)", "", u)   # "now,?" -> "now?"
        if u == t:
            break
        t = u
    return t if any(ch.isalnum() for ch in t) else ""


def for_screen(lines):
    """The timed lines with each word as it shows on screen (punctuation-only words dropped);
    the timing is untouched."""
    out = []
    for l in lines:
        ws = []
        for w in l.get("words") or []:
            t = screen_text(w.get("text", ""))
            if t:
                ws.append(dict(w, text=t))
        if ws:
            out.append(dict(l, words=ws, text=" ".join(w["text"] for w in ws)))
    return out


# ---------------------------------------------------------------------------
# capitals: consistent, and every word for God or Jesus capitalized
# ---------------------------------------------------------------------------
DIVINE = {"god", "god's", "jesus", "jesus'", "jesus's", "christ", "christ's", "lord", "lord's",
          "savior", "saviour", "savior's", "saviour's", "messiah", "emmanuel", "immanuel",
          "jehovah", "yahweh", "almighty", "redeemer", "redeemer's"}
ARCHAIC = {"thee", "thou", "thy", "thine"}          # in a song about God, these mean God
I_WORDS = {"i", "i'm", "i'll", "i've", "i'd"}


def _key(w):
    return re.sub(r"[^a-z']", "", w.lower().replace("\u2019", "'")).strip("'") or ""


def _cap(w):
    """Capital first letter, the rest as they are ("o'er" -> "O'er", "(ooh" -> "(Ooh")."""
    for i, ch in enumerate(w):
        if ch.isalpha():
            return w[:i] + ch.upper() + w[i + 1:]
    return w


def case_line(tokens, sacred):
    """One line's words with consistent capitals (rules only)."""
    letters = [ch for t in tokens for ch in t if ch.isalpha()]
    shouting = len(letters) >= 4 and all(ch.isupper() for ch in letters)
    titled = len(tokens) >= 3 and sum(1 for t in tokens[1:] if t[:1].isupper() or
                                      (t[:1] in "(\"'\u201c" and t[1:2].isupper())) \
        >= 0.8 * (len(tokens) - 1)
    out = []
    for i, t in enumerate(tokens):
        w = t.lower() if (shouting or titled) else t
        k = _key(w)
        prev = _key(tokens[i - 1]) if i else ""
        if i == 0 or k in I_WORDS or k == "o" or k in DIVINE or (sacred and k in ARCHAIC) or \
                (prev == "holy" and k in ("spirit", "ghost")):
            w = _cap(w)
        if k == "holy" and i + 1 < len(tokens) and _key(tokens[i + 1]) in ("spirit", "ghost"):
            w = _cap(w)
        out.append(w)
    return out


CASE_SCHEMA = {"type": "object",
               "properties": {"lines": {"type": "array", "items": {"type": "string"}}},
               "required": ["lines"], "additionalProperties": False}


def _ai_case(texts):
    """The lines with capitals fixed by Claude or ChatGPT (it can tell when "He" or "You" means
    God), or None. Only the capitals may change: any other change and its answer isn't used."""
    try:
        import ss_claude as C
        if not C.provider():
            return None
        numbered = "\n".join(texts)
        res = C.ask(
            "These are song lyrics, one line per row. Give back exactly the same lines, in the "
            "same order, with the same words and punctuation, changing ONLY capital letters so "
            "they are consistent: every line starts with a capital letter; \"I\" is a capital; "
            "names of people and places have capitals; every word that refers to God or Jesus "
            "has a capital, and so does \"O\" as in \"O Lord\": names and titles (God, Jesus, Christ, Lord, Savior, Father, King, "
            "Lamb, Shepherd, Holy Spirit, and Spirit when it means the Holy Spirit) and the "
            "words He, Him, His, You, Your, Yours, Thee, Thou, Thy and Thine when they mean God "
            "or Jesus; every other word is in small letters (no ALL CAPS, no Title Case).\n\n"
            + numbered, CASE_SCHEMA, timeout=180, patient=False)
        lines = [str(x) for x in (res or {}).get("lines") or []]
        return lines if len(lines) == len(texts) else None
    except Exception:
        log("capitals: the AI didn't answer; using the rules")
        return None


def fix_case(lines):
    """Consistent capitals for the lyrics as they show on screen (the timing is untouched)."""
    if not lines:
        return lines
    sacred = any(_key(w["text"]) in DIVINE for l in lines for w in l["words"])
    uniq, seen = [], {}
    for l in lines:
        t = " ".join(w["text"] for w in l["words"])
        if t not in seen:
            seen[t] = len(uniq)
            uniq.append(t)
    ruled = [" ".join(case_line(t.split(), sacred)) for t in uniq]
    ai = _ai_case(ruled)
    final = []
    for i, t in enumerate(ruled):
        a = ai[i] if ai else None
        same = a is not None and a.split() != t.split() and \
            [x.lower() for x in a.split()] == [x.lower() for x in t.split()]
        if same:                                   # the AI may only add capitals for God, or
            fixed = []                             # change pronouns and names: never take one
            for x, y in zip(t.split(), a.split()):  # away from God or Jesus
                k = _key(x)
                if (k in DIVINE or (sacred and k in ARCHAIC)) and not y[:1].isupper():
                    y = x
                fixed.append(y)
            a = " ".join(fixed)
        final.append(a if same else t)
    changed = 0
    for l in lines:
        toks = final[seen[" ".join(w["text"] for w in l["words"])]].split()
        k = 0
        for w in l["words"]:
            n = len(w["text"].split())
            new = " ".join(toks[k:k + n])
            if new and new != w["text"]:
                w["text"] = new
                changed += 1
            k += n
        l["text"] = " ".join(w["text"] for w in l["words"])
    log("capitals:", changed, "words changed", "(rules and AI)" if ai else "(rules)")
    return lines


def is_label(s):
    t = _no_symbols(s).strip()
    return bool(SECTION.match(t) or PAREN_LABEL.match(t) or PLAIN_LABEL.match(t))


def _section_key(label):
    s = re.sub(r"[\[\]()]", " ", label.lower())
    s = REPEAT.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


# a time in front of a line shows where it's sung: "1:47 Jesus, I love You", "0:22.5 ...",
# "[01:05.30] ..." (LRC), "00:01:47:23 ..." (Premiere timecode), "1:02:03 ..." (h:mm:ss)
LINE_TIME = re.compile(r"^\s*[\[(]?\s*(\d{1,2}(?::\d{2}){1,3})(?:[.,](\d{1,3}))?\s*[\])]?"
                       r"(?:\s*[-\u2013\u2014:]?\s+(?=\S)|(?<=[\])])(?=\S))")
SUB_ARROW = re.compile(r"^\s*(\d{1,2}(?::\d{2}){1,2})(?:[.,](\d{1,3}))?\s*-->")
# StoryStudio's own lyrics timing list ends with notes that aren't lyrics
LIST_NOTES = re.compile(r"^\s*(left out \(|singing with no lyrics)", re.I)


def _secs(clock, frac):
    parts = [int(x) for x in clock.split(":")]
    if len(parts) == 4:                                   # h:mm:ss:frames
        h, m, s, f = parts
        return h * 3600 + m * 60 + s + f / 30.0
    if len(parts) == 3:
        h, m, s = parts
    else:
        h, (m, s) = 0, parts
    if s >= 60 or m >= 60:
        return None
    return h * 3600 + m * 60 + s + (float("0." + frac) if frac else 0.0)


def line_time(s):
    """(seconds or None, the line without its time)."""
    q = re.match(r"^\s*\?:\?\?\s+", s)                 # a left-out line in the timing list
    if q:
        return None, s[q.end():]
    m = LINE_TIME.match(s)
    if not m:
        return None, s
    t = _secs(m.group(1), m.group(2))
    return (t, s[m.end():]) if t is not None else (None, s)


def _untime(text):
    """Subtitle files (.srt, .vtt) become "time text" lines; StoryStudio's own timing list loses
    its notes at the end."""
    out, cue, timed = [], None, "-->" in (text or "")
    for raw in (text or "").lstrip("\ufeff").splitlines():
        if LIST_NOTES.match(raw):
            break
        if timed:
            raw = re.sub(r"<[^<>]*>|\{\\[^{}]*\}", "", raw)  # <i>, <c>, <00:01.500>, {\an8}
            if re.match(r"^\s*(Kind|Language|Style|Region)\s*:", raw):
                continue
            m = SUB_ARROW.match(raw)
            if m:
                cue = _secs(m.group(1), m.group(2))
                continue
            s = raw.strip()
            if not s:
                cue = None
                out.append("")
                continue
            if re.fullmatch(r"\d+|WEBVTT.*|NOTE.*", s):
                continue
            if cue is not None:
                raw = f"{int(cue // 60)}:{cue % 60:05.2f} {s}"
                cue = None
        out.append(raw)
    return "\n".join(out)


def _expand_sections(text):
    """Section labels are not sung, but they often stand in for words: a label like [Chorus]
    with nothing under it means "sing the chorus again", and [Chorus x2] means twice. Returns
    the lyric lines in the order they're sung."""
    sections, cur = [], None
    for raw in _untime(text).splitlines():
        s = raw.strip()
        if not s:
            continue
        at, bare = line_time(s)
        if is_label(bare):
            s = _no_symbols(bare).strip().rstrip(":")
            m = REPEAT.search(s.rstrip("]) "))
            cur = {"key": _section_key(s), "times": int(m.group(1)) if m else 1, "lines": [],
                   "at": at}
            sections.append(cur)
        else:
            if cur is None:
                cur = {"key": "", "times": 1, "lines": []}
                sections.append(cur)
            cur["lines"].append(s)
    seen, out = {}, []
    for sec in sections:
        body = sec["lines"]
        if body:
            if sec.get("at") is not None and line_time(body[0])[0] is None:
                body = [f"{int(sec['at'] // 60)}:{sec['at'] % 60:05.2f} "
                        f"{line_time(body[0])[1]}"] + body[1:]
            if sec["key"]:
                seen[sec["key"]] = body
        elif sec["key"]:
            # same label as before, or the same kind ("Chorus" for "Final Chorus")
            body = seen.get(sec["key"])
            if body is None:
                kind = next((w for w in ("chorus", "hook", "refrain", "pre-chorus", "bridge")
                             if w in sec["key"]), None)
                if kind:
                    body = next((b for k, b in reversed(list(seen.items())) if kind in k), None)
            # a repeated section: its lines' times belong to where they were written; a time
            # on the label ("2:10 [Chorus]") belongs to its first line
            body = [line_time(x)[1] for x in body or []]
            if body and sec.get("at") is not None:
                body[0] = f"{int(sec['at'] // 60)}:{sec['at'] % 60:05.2f} {body[0]}"
        for n in range(max(1, min(4, sec["times"]))):
            out += body if n == 0 else [line_time(x)[1] for x in body]
    return out


def sung_as(word):
    """A written word as letters for lining it up with the singing: "Whoooooa" -> "WHOOA",
    "5" -> "FIVE". A word joined with hyphens is sung as several little words, and is lined up
    that way: "Ring-a-ling" -> "RING-A-LING" (it still shows as one word)."""
    parts = []
    for piece in re.split(r"[-\u2010\u2011\u2013\u2014/]+", word):
        n = re.sub(r"[^A-Za-z']", "", piece).upper().strip("'")
        n = re.sub(r"(.)\1{2,}", r"\1\1", n)
        digits = re.sub(r"\D", "", piece)
        if not n and digits:                              # "5 little ducks", "1, 2, 3"
            n = number_words(int(digits[:6]))
        if n:
            parts.append(n)
    return "-".join(parts)


def parse_lyrics(text):
    """Lyrics in the order they are sung -> lines of words. Section labels like [Chorus]
    are not shown, but an empty [Chorus] repeats the chorus and [Chorus x2] repeats it twice;
    a line ending in (x2) is sung twice."""
    lines = []
    for s in _expand_sections(text):
        at, s = line_time(s)                            # "1:47 Jesus, I love You": a hint
        times = 1
        m = REPEAT.search(s)
        if m:
            times = max(1, min(4, int(m.group(1))))
            s = s[:m.start()].strip()
        s = clean_line(s)
        m = REPEAT.search(s)                            # "(x2)" after a note: "toque! (x2)"
        if m:
            times = max(times, min(4, int(m.group(1))))
            s = s[:m.start()].strip()
        if not re.search(r"[A-Za-z0-9]", s):
            continue                                    # only emoji or a note: nothing to sing
        words = []
        for w in s.split():
            says = ""
            if SAYS in w:                               # "toque!\x01TOOK"
                w, says = w.split(SAYS, 1)
            norm = sung_as(says or w)
            if norm:
                words.append({"text": w, "norm": norm})
            elif words:                                    # "-", "&" ... stays with a word
                words[-1]["text"] += " " + w
        text_shown = " ".join(x["text"] for x in words)
        for n in range(times):
            if words:
                lines.append({"text": text_shown, "words": [dict(x) for x in words]})
                if at is not None and n == 0:
                    lines[-1]["at"] = round(at, 2)
    return lines


VIDEO_FILES = "*.mp4 *.mov *.m4v *.mkv *.avi *.webm *.wmv"


def open_video(path):
    """A plain video file (no Premiere project) to put lyrics on."""
    import storysound as E
    from ss_core import probe
    path = str(Path(path).resolve())
    try:
        info = probe(path)
    except Exception:
        info = {}
    if not info.get("has_video") or not info.get("duration"):
        raise StoryError("StoryStudio couldn't read that video. Try an MP4 file.")
    if not info.get("has_audio"):
        raise StoryError("That video has no sound, so there's no singing to line the lyrics "
                         "up with.")
    work = E.work_dir(path, "video")
    thumb = work / "thumb.jpg"
    try:
        run([ffmpeg(), "-y", "-v", "error", "-ss", f"{info['duration'] * 0.4:.2f}", "-i", path,
             "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "4", str(thumb)])
    except Exception:
        thumb = None
    return {"video": path, "project": "", "seq_name": Path(path).stem, "mode": "karaoke",
            "duration": float(info["duration"]), "fps": float(info.get("fps") or 30.0),
            "width": int(info["width"]), "height": int(info["height"]),
            "picture": path, "work": str(work), "stage": "opened", "cues": [],
            "thumb": str(thumb) if thumb and thumb.exists() else ""}


def song_audio(st, work):
    """The movie's sound (the song) on the timeline, as one wav."""
    out = Path(work) / "song.wav"
    if st.get("video"):                      # a plain video file: its own sound
        from ss_core import extract_audio
        extract_audio(st["video"], str(out))
        return str(out)
    import storysound as E
    seq = E._sequence(st)
    clips = st.get("clips") or M.build_stems(seq, work)
    M.mix([dict(c, gain_db=c.get("gain_db", 0.0)) for c in clips], seq["duration"], out)
    return str(out)


def _song_key(path):
    """A fingerprint of the song's sound, to tell when it's the same song as last time."""
    import hashlib
    try:
        h = hashlib.sha1()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        return "2:" + h.hexdigest()                # 2 = how the letters are heard and kept
    except OSError:
        return ""


def time_lyrics(st, lines, progress=None, cancel=None):
    work = Path(st["work"]) / "karaoke"
    work.mkdir(parents=True, exist_ok=True)
    if progress:
        progress(0.05, "Getting the song from your video…" if st.get("video") else
                 "Getting the song from your timeline…")
    song = song_audio(st, work)
    try:                                   # no sound means the song file wasn't found
        import numpy as _np
        if float(_np.abs(M.wav_mono16k(song)).max()) < 0.01:
            raise StoryError("StoryStudio couldn't hear the song on your timeline. The song "
                             "file may have been moved or renamed; open the project in "
                             "Premiere, relink the song, save, and try again.")
    except StoryError:
        raise
    except Exception:
        pass
    words = [w["norm"] for l in lines for w in l["words"]]
    if not words:
        raise StoryError("Please paste the song's lyrics first.")
    job = {"models_dir": str(MODELS), "ffmpeg": ffmpeg(), "audio": song, "words": words,
           "out": str(work / "timing.json"), "vocals_out": str(work / "vocals.wav"),
           "em_out": str(work / "emissions.npz"), "heard_out": str(work / "heard.json"),
           "lines": [len(l["words"]) for l in lines], "hints": [l.get("at") for l in lines]}
    # the same song as the last time (only the lyrics changed): the slow part, separating the
    # singing and hearing its letters, is still good, so only the lining up is done again
    key, key_file = _song_key(song), work / "song.key"
    kept = (work / "emissions.npz", work / "heard.json", work / "vocals.wav")
    same = False
    try:
        same = bool(key) and key_file.read_text(encoding="utf8").strip() == key and \
            all(p.exists() and p.stat().st_size > 0 for p in kept)
    except OSError:
        pass
    if same:
        job["reuse"] = {"em": str(kept[0]), "heard": str(kept[1])}
        log("karaoke: same song as last time; lining the new lyrics up with what was heard")
    for old in ["timing.json", "edit.mp4"] + ([] if same else ["emissions.npz", "heard.json",
                                                                 "song.key"]):
        try:                                                    # never use an earlier run's
            (work / old).unlink()
        except OSError:
            pass
    (work / "job.json").write_text(json.dumps(job), encoding="utf8")
    import ss_sounds as S
    proc = subprocess.Popen([S.python_exe(), str(APP_DIR / "ss_karaoke_worker.py"),
                             str(work / "job.json")], stdout=subprocess.PIPE,
                            stderr=open(work / "worker_log.txt", "w", encoding="utf8"),
                            text=True, encoding="utf8", errors="replace", **NOWIN)
    fatal = ""
    finished = S.stop_watch(proc, cancel)
    for line in proc.stdout:
        if cancel and cancel():
            proc.kill()
            raise StoryError("Stopped.")
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        e = ev.get("event")
        if progress and e == "separating":
            progress(0.2, "Separating the singing from the music…")
        elif progress and e == "aligning":
            progress(0.55, "Lining every word up with the singing…" if not same else
                     "Same song as last time: lining the new lyrics up with the singing…")
        elif e == "fatal":
            fatal = ev.get("text", "")
    proc.wait()
    finished()
    if cancel and cancel():
        raise StoryError("Stopped.")
    if fatal or not (work / "timing.json").exists():
        log("karaoke worker failed", fatal)
        low = fatal.lower()
        if "out of memory" in low:
            raise StoryError("The graphics card ran out of room while lining up the lyrics. "
                             "Close Premiere or other big programs and try again.")
        if any(w in low for w in ("connection", "urlopen", "resolve", "timed out", "download",
                                  "modulenotfound", "no module")):
            raise StoryError("StoryStudio couldn't get the files it needs to line up the "
                             "lyrics. Check the internet connection and try again.")
        raise StoryError("StoryStudio couldn't line the lyrics up with the song. Check that "
                         "the lyrics are in the order they're sung.")
    result = json.loads((work / "timing.json").read_text(encoding="utf8"))
    if key and all(p.exists() for p in kept):          # the next try on this song starts here
        try:
            key_file.write_text(key, encoding="utf8")
        except OSError:
            pass
    # the worker returns the lines in the order they're sung: a section sung more times than
    # it's written (an extra chorus) is repeated, and lines written but not sung there are
    # left out rather than flashed on screen at the wrong time
    import copy
    timed = []
    for item in result["lines"]:
        line = copy.deepcopy(lines[item["line"]])
        line["src"] = item["line"]
        if item.get("copy"):                       # sung again where it isn't written
            line["added"] = True
        for w, t in zip(line["words"], item["words"]):
            if t:
                w.update(start=t["start"], end=max(t["end"], t["start"] + 0.12),
                         score=t["score"])
        timed.append(line)
    left_out = [lines[i]["text"] for i in result.get("dropped_lines") or []]
    lines_written = lines
    put_back = [lines[i]["text"] for i in result.get("put_back") or []]
    if put_back:
        log("karaoke: put back where they're heard:", put_back)
    bad_times = [f"{fmt_time(lines[i]['at'])} {lines[i]['text']}"
                 for i in result.get("bad_hints") or [] if lines[i].get("at") is not None]
    if bad_times:
        log("karaoke: typed times that don't fit:", bad_times)
    extra = result.get("unsung") or []          # singing with no lyrics on it (an extra verse?)
    repeats = [a["lines"] for a in result.get("added") or []]
    lines = timed
    if not lines:
        raise StoryError("StoryStudio couldn't hear these lyrics in the song.")
    _fill_gaps(lines)
    for l in lines:
        l["start"] = l["words"][0]["start"]
        l["end"] = l["words"][-1]["end"]
    weak = sum(1 for l in lines for w in l["words"] if w.get("score", 1) < 0.15)
    total = sum(len(l["words"]) for l in lines)
    st["karaoke"] = {"lines": lines, "weak": weak, "total": total, "left_out": left_out,
                     "repeats": repeats, "extra": extra, "bad_times": bad_times,
                     "left_rows": [(i, lines_written[i]["text"])
                                   for i in result.get("dropped_lines") or []]}
    if extra:
        log("karaoke: singing with no lyrics:", extra)
    if left_out:
        log("karaoke: left out (not sung where written):", left_out)
    if repeats:
        log("karaoke: added repeated sections:", repeats)
    if progress:
        progress(0.75, f"Timed {total} words.")
    return lines


def _fill_gaps(lines):
    """Words the aligner couldn't place get times between their neighbours."""
    flat = [w for l in lines for w in l["words"]]
    known = [i for i, w in enumerate(flat) if "start" in w]
    if not known:
        raise StoryError("StoryStudio couldn't hear the lyrics in the song.")
    for i, w in enumerate(flat):
        if "start" in w:
            continue
        prev = max([j for j in known if j < i], default=None)
        nxt = min([j for j in known if j > i], default=None)
        a = flat[prev]["end"] if prev is not None else flat[nxt]["start"] - 0.5
        b = flat[nxt]["start"] if nxt is not None else a + 0.5
        n = (nxt if nxt is not None else len(flat)) - (prev if prev is not None else -1)
        pos = i - (prev if prev is not None else -1)
        s = a + (b - a) * (pos - 0.5) / n
        w.update(start=s, end=s + max(0.12, (b - a) / n * 0.8), score=0.0)


# ---------------------------------------------------------------------------
# drawing: classic two-row karaoke; each word fills with colour as it is sung
# ---------------------------------------------------------------------------
STYLES = {
    # big, bold and gold, with a strong outline: easy for children to follow
    "kids": {"fonts": ("seguibl.ttf", "segoeuib.ttf", "arialbd.ttf"), "size": 0.085,
             "min": 0.045, "base": (255, 255, 255, 255), "fill": (255, 196, 64, 255),
             "outline": (20, 14, 30, 255), "stroke": 14, "min_stroke": 2, "shadow": (0, 0, 0, 140),
             "blur": 3, "drop": 3, "chars": (24, 16),
             "rows": {2: ((0.745, 0.875), (0.70, 0.78)), 1: ((0.86,), (0.76,))}},
    # finer serif letters, smaller and lower; sung words turn bright with a soft gold glow
    "elegant": {"fonts": ("constan.ttf", "georgia.ttf", "pala.ttf", "times.ttf"),
                "size": 0.062, "min": 0.034, "base": (255, 255, 255, 115),
                "fill": (255, 248, 232, 255), "glow": (255, 196, 90, 235), "outline": (0, 0, 0, 80), "stroke": 45, "min_stroke": 1,
                "shadow": (0, 0, 0, 200), "blur": 6, "drop": 2, "chars": (34, 22),
                "rows": {2: ((0.80, 0.885), (0.74, 0.80)), 1: ((0.885,), (0.79,))}},
}
STYLE = STYLES["kids"]


def _hex(v):
    """'#ffc440' -> (255, 196, 64), or None."""
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(v or "").strip())
    return tuple(int(m.group(1)[i:i + 2], 16) for i in (0, 2, 4)) if m else None


def style_of(settings):
    s = STYLES.get((settings or {}).get("karaoke_style"), STYLES["kids"])
    words, high = _hex((settings or {}).get("karaoke_color")), \
        _hex((settings or {}).get("karaoke_highlight"))
    if words or high:                      # the user's own colours over the look's
        s = dict(s)
        if words:
            s["base"] = words + (s["base"][3],)          # the look's softness before it's sung
            if s.get("glow"):
                s["fill"] = words + (255,)               # elegant: sung words full and bright
            r, g, b = words
            if 0.2126 * r + 0.7152 * g + 0.0722 * b < 90:  # dark words: a light edge to read them
                s["outline"] = (255, 255, 255, 220 if not s.get("glow") else 150)
                s["shadow"] = (255, 255, 255, 120)
        if high:
            if s.get("glow"):
                s["glow"] = high + (s["glow"][3],)       # elegant: the glow around sung words
            else:
                s["fill"] = high + (255,)                # kids: the colour words fill with
    try:
        rows = 1 if int((settings or {}).get("karaoke_rows", 2)) == 1 else 2
    except (TypeError, ValueError):
        rows = 2
    return s, rows


def _font(size, names=STYLE["fonts"]):
    from PIL import ImageFont
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _line_images(line, W, H, style=None):
    """The line drawn twice (before and while it's sung), plus where each word sits."""
    from PIL import Image, ImageDraw, ImageFilter
    S = style or STYLE
    size = int(min(W, H) * S["size"])
    text = " ".join(w["text"] for w in line["words"])
    while True:
        font = _font(size, S["fonts"])
        tw = font.getlength(text)
        if tw <= W * 0.9 or size <= int(min(W, H) * S["min"]):
            break
        size -= 2
    stroke = max(S["min_stroke"], size // S["stroke"])
    asc, desc = font.getmetrics()
    pad = S["blur"] * 2 + (size // 5 if S.get("glow") else 0)
    h = asc + desc + stroke * 2 + 8 + pad
    w_img = int(tw) + stroke * 2 + 8 + pad
    xs, x = [], stroke + 4
    for i, wd in enumerate(line["words"]):
        piece = wd["text"] + (" " if i < len(line["words"]) - 1 else "")
        wl = font.getlength(wd["text"])
        xs.append((x, x + wl))
        x += font.getlength(piece)
    imgs = {}
    for key in ("base", "fill"):
        im = Image.new("RGBA", (w_img, h), (0, 0, 0, 0))
        sh = Image.new("RGBA", (w_img, h), (0, 0, 0, 0))
        ImageDraw.Draw(sh).text((stroke + 4 + S["drop"], stroke + S["drop"]), text,
                                font=font, fill=S["shadow"], stroke_width=stroke,
                                stroke_fill=S["shadow"])
        sh = sh.filter(ImageFilter.GaussianBlur(S["blur"]))
        im.alpha_composite(sh)
        if key == "fill" and S.get("glow"):           # a soft golden glow behind sung words
            gl = Image.new("RGBA", (w_img, h), (0, 0, 0, 0))
            ImageDraw.Draw(gl).text((stroke + 4, stroke), text, font=font, fill=S["glow"],
                                    stroke_width=stroke + max(2, size // 20),
                                    stroke_fill=S["glow"])
            gl = gl.filter(ImageFilter.GaussianBlur(max(4, size // 9)))
            im.alpha_composite(gl)
            im.alpha_composite(gl)
        ImageDraw.Draw(im).text((stroke + 4, stroke), text, font=font, fill=S[key],
                                stroke_width=stroke, stroke_fill=S["outline"])
        imgs[key] = im
    return imgs["base"], imgs["fill"], xs


PUNCT = re.compile(r"[,;:.!?—–-]['\")]*$")
SMALL = {"A", "AN", "THE", "OF", "IN", "TO", "AND", "OR", "BUT", "WHEN", "LIKE", "MY",
         "YOUR", "THAT", "WITH", "FOR", "ON", "AT", "IS", "IF", "SO", "AS", "FROM", "INTO"}


def short_lines(lines, max_chars=24):
    """Long lyric lines split into short ones that are easy for children to follow.
    Breaks go after commas and full stops and where the singer pauses, never leaving one
    little word on its own if it can be helped."""
    target = max_chars * 0.8
    out = []
    for l in lines:
        ws = l["words"]
        n = len(ws)
        if n == 0:
            continue
        if len(" ".join(w["text"] for w in ws)) <= max_chars:
            out.append(l)
            continue

        def cost(i, j):
            c = len(" ".join(w["text"] for w in ws[i:j]))
            if c > max_chars + 2 and j - i > 1:
                return math.inf
            return (c - target) ** 2 / 10 + 25 + (60 if j - i == 1 else 0)

        def brk(i):                                   # breaking just before word i
            p = 0 if PUNCT.search(ws[i - 1]["text"]) else 30
            if ws[i - 1]["norm"] in SMALL:
                p += 25                               # don't end a line on "the", "in", "when"
            if ws[i].get("start", 0) - ws[i - 1].get("end", 0) > 0.8:
                p -= 40                               # the singer takes a breath here
            return p

        best = [0.0] + [math.inf] * n
        back = [0] * (n + 1)
        for j in range(1, n + 1):
            for i in range(j):
                c = best[i] + cost(i, j) + (brk(i) if i else 0)
                if c < best[j]:
                    best[j], back[j] = c, i
        cuts, j = [], n
        while j > 0:
            cuts.append((back[j], j))
            j = back[j]
        for i, j in reversed(cuts):
            part = ws[i:j]
            out.append({"text": " ".join(w["text"] for w in part), "words": part,
                        "start": part[0]["start"], "end": part[-1]["end"]})
    return out


LEAD = 0.5          # seconds each pair of lines shows before its first word is sung


def _visibility(lines, rows=2):
    """When each line appears and disappears, and which row it uses.
    Lines come in pages of two, read top to bottom like a book: the top line is sung, then
    the bottom one, then both change together. A row only ever holds one line, so words
    are never drawn on top of words. With one row, every line is a page of its own."""
    pages, i, n = [], 0, len(lines)
    while i < n:
        if rows == 2 and i + 1 < n and lines[i + 1]["start"] - lines[i]["end"] < 2.5:
            pages.append([i, i + 1])
            i += 2
        else:
            pages.append([i])
            i += 1
    vis = [None] * n
    prev_gone = 0.0
    for p, page in enumerate(pages):
        first, last = lines[page[0]], lines[page[-1]]
        appear = max(prev_gone, first["start"] - LEAD)
        appear = max(0.0, min(appear, first["start"] - 0.05))
        gone = last["end"] + 1.5
        if p + 1 < len(pages):
            nxt = lines[pages[p + 1][0]]["start"]
            gone = min(gone, max(last["end"] + 0.05, nxt - LEAD))
        for row, k in enumerate(page):
            vis[k] = (appear, gone, row)
        prev_gone = gone
    return vis


def _layout(st, settings):
    W, H = int(st.get("width") or 1920), int(st.get("height") or 1080)
    S, n_rows = style_of(settings)
    wide = W >= H
    rows = tuple(H * y for y in S["rows"][n_rows][0 if wide else 1])
    return W, H, S, n_rows, rows, S["chars"][0 if wide else 1]


def sample(st, settings, out):
    """One still showing how the lyrics will look (a frame of the movie if there is one)."""
    from PIL import Image
    W, H, S, n_rows, rows, chars = _layout(st, settings)
    bg = None
    work = Path(st["work"]) if st.get("work") else None
    pic = next((p for p in (st.get("picture"), st.get("export"),
                            work and work / "picture.mp4") if p and Path(p).exists()), None)
    if pic:                                            # a frame of the movie
        try:
            t = float(st.get("duration") or 20) * 0.4
            frame = Path(out).with_suffix(".frame.jpg")
            run([ffmpeg(), "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(pic),
                 "-frames:v", "1", "-vf", f"scale={W}:{H}", str(frame)])
            bg = Image.open(frame).convert("RGBA")
        except Exception:
            bg = None
    if bg is None and st.get("thumb") and Path(st["thumb"]).exists():   # the project card
        try:
            bg = Image.open(st["thumb"]).convert("RGBA").resize((W, H))
        except Exception:
            bg = None
    if bg is None:
        bg = Image.new("RGBA", (W, H), (38, 52, 84, 255))
    if is_film(settings):
        import ss_lyricfilm
        return ss_lyricfilm.sample(st, settings, out, bg)
    words = "Twinkle twinkle little star how I wonder what you are".split()
    lines = []
    for k, chunk in enumerate((words[:4], words[4:])):
        ws = [{"text": w, "start": k * 3 + i * 0.5, "end": k * 3 + i * 0.5 + 0.45}
              for i, w in enumerate(chunk)]
        lines.append({"words": ws})
    for row, line in enumerate(lines[:n_rows]):
        base, fill, xs = _line_images(line, W, H, S)
        layer = base.copy()
        if row == 0:                                   # the first line half sung
            cut = int(xs[1][1])
            layer.paste(fill.crop((0, 0, cut, fill.height)), (0, 0))
        bg.alpha_composite(layer, ((W - layer.width) // 2, int(rows[row] - layer.height / 2)))
    bg.convert("RGB").resize((640, int(640 * H / W))).save(out, quality=85)
    return str(out)


def is_film(settings):
    """The "Elegant" look is a pretty lyric video (ss_lyricfilm), not karaoke."""
    return (settings or {}).get("karaoke_style") == "elegant"


def names(settings):
    """(copy tag, file word) for the outputs: "(karaoke)" or, for the elegant look, "(lyrics)"."""
    return ("lyrics", "lyrics") if is_film(settings) else ("karaoke", "karaoke lyrics")


def render_overlay(st, out_mov, fps=None, progress=None, cancel=None, settings=None):
    """A video the length of the movie with a see-through background and the lyrics."""
    from PIL import Image
    if is_film(settings):
        import ss_lyricfilm
        return ss_lyricfilm.render(st, st["karaoke"]["lines"], out_mov,
                                   fps or float(st.get("fps") or 24.0), settings, progress,
                                   cancel)
    W, H, S, n_rows, rows, chars = _layout(st, settings)
    lines = for_screen(short_lines(st["karaoke"]["lines"], chars))
    st["karaoke"]["shown"] = len(lines)
    fps = fps or float(st.get("fps") or 24.0)
    dur = float(st["duration"])
    imgs = [_line_images(l, W, H, S) for l in lines]
    vis = _visibility(lines, n_rows)
    n = int(math.ceil(dur * fps))
    cmd = [ffmpeg(), "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgba", "-s",
           f"{W}x{H}", "-r", f"{fps:.6f}", "-i", "-", "-c:v", "qtrle", "-pix_fmt", "argb",
           str(out_mov)]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, **NOWIN)
    blank = bytes(W * H * 4)
    last_key, last_bytes = None, blank
    try:
        for f in range(n):
            if cancel and cancel() and f % 50 == 0:
                raise StoryError("Stopped.")
            t = f / fps
            shown = []
            for i, (a, b, row) in enumerate(vis):
                if a <= t < b:
                    shown.append(i)
            if not shown:
                key = None
                data = blank
            else:
                # what changes the picture: which lines, how far the fill is, the fades
                parts = []
                for i in shown:
                    a, b, row = vis[i]
                    fade = min(1.0, (t - a) / 0.25, (b - t) / 0.25)
                    fill_x = _fill_x(lines[i], imgs[i][2], t)
                    parts.append((i, round(fade, 2), int(fill_x)))
                key = tuple(parts)
                if key == last_key:
                    data = last_bytes
                else:
                    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                    for i, fade, fill_x in parts:
                        base, fill, xs = imgs[i]
                        a, b, row = vis[i]
                        layer = base.copy()
                        if fill_x > 0:
                            layer.paste(fill.crop((0, 0, fill_x, fill.height)), (0, 0))
                        if fade < 1:
                            alpha = layer.getchannel("A").point(lambda v: int(v * fade))
                            layer.putalpha(alpha)
                        x0 = (W - layer.width) // 2
                        y0 = int(rows[row] - layer.height / 2)
                        canvas.alpha_composite(layer, (x0, y0))
                    data = canvas.tobytes()
            last_key, last_bytes = key, data
            p.stdin.write(data)
            if progress and f % 120 == 0:
                progress(f / n, f"Drawing the lyrics: {fmt_time(t)} of {fmt_time(dur)}")
    finally:
        p.stdin.close()
        err = p.stderr.read().decode("utf8", "replace")
        p.wait()
    if p.returncode != 0:
        log("overlay encode failed", err[-1500:])
        raise StoryError("StoryStudio couldn't make the lyrics video.")
    return str(out_mov)


def _fill_x(line, xs, t):
    """How far (in pixels) the colour has filled the line at time t."""
    fill = 0.0
    for (x0, x1), w in zip(xs, line["words"]):
        if t >= w["end"]:
            fill = x1
        elif t > w["start"]:
            fill = x0 + (x1 - x0) * (t - w["start"]) / max(0.05, w["end"] - w["start"])
            break
        else:
            break
    return fill


# ---------------------------------------------------------------------------
# all of it
# ---------------------------------------------------------------------------
def free_name(path):
    """path, or "name 2.mp4", "name 3.mp4"... when it is open in another program."""
    p = Path(path)
    for k in range(1, 50):
        q = p if k == 1 else p.with_name(f"{p.stem} {k}{p.suffix}")
        try:
            if q.exists():
                with open(q, "ab"):
                    pass
            return q
        except OSError:
            continue
    return p


def karaoke_video(st, settings, lines, progress=None, cancel=None):
    """Lyrics on a plain video file: a new MP4 with the lyrics in the picture, next to it."""
    say = progress or (lambda f, m: None)
    src = Path(st["video"])
    time_lyrics(st, lines, lambda f, m: say(0.02 + 0.45 * f, m), cancel)
    return _video_outputs(st, settings, lambda f, m: say(0.47 + 0.53 * f, m), cancel)


def _video_outputs(st, settings, progress=None, cancel=None):
    """The lyrics video and the new MP4, from the timed lines in st["karaoke"]."""
    say = progress or (lambda f, m: None)
    src = Path(st["video"])
    od = src.parent / "StoryStudio"
    od.mkdir(parents=True, exist_ok=True)
    name = safe_name(src.stem)
    tag, word = names(settings)
    overlay = free_name(od / f"{name} - {word}.mov")
    render_overlay(st, overlay, st["fps"], lambda f, m: say(0.6 * f, m), cancel, settings)
    if cancel and cancel():
        raise StoryError("Stopped.")
    final = free_name(src.with_name(f"{src.stem} ({tag}).mp4"))
    say(0.6, "Putting the lyrics into your video…")
    proc = subprocess.Popen(
        [ffmpeg(), "-y", "-v", "error", "-progress", "pipe:1", "-nostats", "-i", str(src),
         "-i", str(overlay), "-filter_complex",
         "[0:v][1:v]overlay=0:0:format=auto:eof_action=pass,format=yuv420p[v]",
         "-map", "[v]", "-map", "0:a:0", "-c:v", "libx264", "-preset", "fast", "-crf", "18",
         "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", str(final)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf8",
        errors="replace", **NOWIN)
    for line in proc.stdout:
        if cancel and cancel():
            proc.kill()
            raise StoryError("Stopped.")
        if line.startswith("out_time_us=") and line.strip()[12:].isdigit():
            t = int(line.strip()[12:]) / 1e6
            say(0.6 + 0.38 * min(1.0, t / max(1.0, st["duration"])),
                f"Putting the lyrics into your video: {fmt_time(t)} of "
                f"{fmt_time(st['duration'])}")
    err = proc.stderr.read()
    proc.wait()
    if proc.returncode != 0 or not final.exists():
        log("karaoke video encode failed", err[-1500:])
        raise StoryError("StoryStudio couldn't make the video with lyrics. Check there's room "
                         "on the drive and that the video isn't open in another program.")
    out = {"preview": str(final), "folder": str(src.parent), "overlay": str(overlay),
           "video_out": str(final)}
    return _finish(st, od, name, out, say)


def _finish(st, od, name, out, say):
    """The notes and the timing list after the lyrics are made."""
    import storysound as E
    k = st["karaoke"]
    st["levels"] = [f"Timed {k['total']} words to the singing."]
    if k["weak"]:
        st["levels"].append(f"{k['weak']} word(s) were hard to hear; check them in the preview.")
    for n in k.get("repeats") or []:
        st["levels"].append(f"A section of {n} lines (like the chorus) is sung more times than "
                            "it's written in the lyrics, so StoryStudio added the repeat.")
    again = [l for l in k["lines"] if l.get("added")]
    if again:
        names = []
        for l in again:
            if l["text"] not in names:
                names.append(l["text"])
        st["levels"].append(
            "Sung more times than written, so StoryStudio shows it each time it's sung: "
            + "; ".join(f"“{t}”" for t in names[:3]) + ("…" if len(names) > 3 else "") + ".")
    for x in (k.get("extra") or [])[:3]:
        when = f"{fmt_time(x['start'])}–{fmt_time(x['end'])}"
        st["levels"].append(
            f"At {when} the song sings “{x['heard'][:120]}”, which isn't in your lyrics "
            "there. Press “Fix the lyrics” to put the words in.")
    import ss_kedit
    for i in ss_kedit.long_lines(k)[:3]:
        l = k["lines"][i]
        st["levels"].append(
            f"“{l['text']}” at {fmt_time(l['start'])} takes much longer than the same line does "
            "elsewhere in the song. If it's sung twice there, or a line is missing after it, "
            "press “Fix the lyrics” and then “More lines are sung here…”.")
    bad = k.get("bad_times") or []
    if bad:
        st["levels"].append(
            "These times you typed don't fit the singing (out of order, past the end of the "
            "song, or the lines before them wouldn't have room), so StoryStudio ignored them "
            "and placed the lines itself: "
            + "; ".join(f"“{t}”" for t in bad[:4]) + ("…" if len(bad) > 4 else "")
            + ". Check the times in the lyrics timing list.")
    gone = k.get("left_out") or []
    if gone:
        st["levels"].append(
            f"{len(gone)} line(s) couldn't be found in the singing, so they're left out instead "
            "of showing at the wrong time: " + "; ".join(f"“{t}”" for t in gone[:4])
            + ("…" if len(gone) > 4 else "") + ". If one is sung, press “Fix the lyrics” and "
            "put it where it's sung.")
    lst = od / f"{name} - lyrics timing.txt"
    rows = [(l.get("src", -1), f"{fmt_time(l['start'])}  {l['text']}") for l in k["lines"]]
    for i, t in k.get("left_rows") or []:          # "?:??": type the time it's sung
        at = max([n + 1 for n, (src, _) in enumerate(rows) if 0 <= src < i] or [0])
        rows.insert(at, (i, f"?:??  {t}"))
    text = "\n".join(r for _, r in rows)
    if gone:
        text += ("\n\nLeft out (couldn't be found in the singing; they're marked ?:?? above. "
                 "Type the time each is sung in place of ?:?? and load this list as the "
                 "lyrics):\n" +
                 "\n".join(f"  {t}" for t in gone))
    if k.get("extra"):
        text += ("\n\nSinging with no lyrics on screen (what the speech AI heard, so the "
                 "words may be a little off):\n" + "\n".join(
                     f"  {fmt_time(x['start'])}-{fmt_time(x['end'])}  {x['heard']}"
                     + ("   (sung again, written only once)" if x.get("kind") == "again" else
                        "   (not in the lyrics)") for x in k["extra"]))
    lst.write_text(text, encoding="utf8")
    out["list"] = str(lst)
    st["outputs"] = out
    st["stage"] = "karaoke"
    E.save(st)
    say(1.0, "Done!")
    return out


def karaoke(st, settings, lyrics_text, progress=None, cancel=None):
    import storysound as E
    say = progress or (lambda f, m: None)
    lines = parse_lyrics(lyrics_text)
    if not lines:
        raise StoryError("Please paste the song's lyrics first.")
    say(0.005, "Tidying the capitals…")
    lines = fix_case(lines)
    st["mode"] = "karaoke"
    if st.get("video"):
        return karaoke_video(st, settings, lines, progress, cancel)
    seq = E._sequence(st)
    st.setdefault("width", seq["width"])
    st.setdefault("height", seq["height"])
    if not st.get("picture") or not Path(st["picture"]).exists():
        if st.get("export") and Path(st["export"]).exists():
            st["picture"] = st["export"]
        else:
            say(0.01, "Getting the picture ready for the preview…")
            st["picture"] = M.build_picture(seq, Path(st["work"]), lambda f: say(
                0.01 + 0.1 * f, "Getting the picture ready for the preview…"))
    time_lyrics(st, lines, lambda f, m: say(0.12 + 0.4 * f, m), cancel)
    return _project_outputs(st, settings, lambda f, m: say(0.52 + 0.48 * f, m), cancel)


def make_outputs(st, settings, progress=None, cancel=None):
    """Everything made from the timed lines again (after fixing them), without timing the
    song again."""
    if st.get("video"):
        return _video_outputs(st, settings, progress, cancel)
    return _project_outputs(st, settings, progress, cancel)


def _project_outputs(st, settings, progress=None, cancel=None):
    """The lyrics video, its preview and the Premiere project copy, from st["karaoke"]."""
    import storysound as E
    say = progress or (lambda f, m: None)
    seq = E._sequence(st)
    if not st.get("picture") or not Path(st["picture"]).exists():   # a newer save of the
        if st.get("export") and Path(st["export"]).exists():       # project since it was timed
            st["picture"] = st["export"]
        else:
            say(0.0, "Getting the picture ready for the preview…")
            st["picture"] = M.build_picture(seq, Path(st["work"]), lambda f: None)
    od = E.out_dir(st)
    name = safe_name(st["seq_name"])
    tag, word = names(settings)
    overlay = free_name(od / f"{name} - {word}.mov")
    render_overlay(st, overlay, seq["fps"], lambda f, m: say(0.65 * f, m), cancel, settings)
    if cancel and cancel():
        raise StoryError("Stopped.")
    say(0.66, "Making the preview…")
    preview = free_name(od / f"{name} - {tag} (preview).mp4")
    song = Path(st["work"]) / "karaoke" / "song.wav"
    from ss_core import probe
    pi = probe(st["picture"])
    pw, ph = pi.get("width") or 640, pi.get("height") or 360
    run([ffmpeg(), "-y", "-v", "error", "-i", st["picture"], "-i", overlay, "-i", str(song),
         "-filter_complex", f"[1:v]scale={pw}:{ph}[ov];[0:v][ov]overlay=0:0:format=auto[v]",
         "-map", "[v]", "-map", "2:a", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
         "-c:a", "aac", "-b:a", "256k", "-shortest", str(preview)])
    out = {"preview": str(preview), "folder": str(od), "overlay": str(overlay)}
    say(0.86, "Adding the lyrics to a copy of your Premiere project…")
    import ss_prwrite as W
    real = Path(st["project"])
    import storysound as _E
    proj = _E.copy_path(real, tag)
    try:
        out["project"] = W.add_overlay(st.get("snapshot") or st["project"], st["seq_uid"],
                                       overlay, 0.0, st["duration"], st["width"],
                                       st["height"], seq["fps"], proj)
    except StoryError as ex:
        out["project_error"] = str(ex)
    except Exception:
        from ss_core import log_error
        log_error("karaoke project")
        out["project_error"] = ("StoryStudio couldn't add the lyrics to the project copy. The "
                                "lyrics video is in the StoryStudio folder; drag it onto the "
                                "top video track at the very start.")
    return _finish(st, od, name, out, say)
