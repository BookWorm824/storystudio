"""Listening to the mix.

Neither Claude nor the earlier ChatGPT models can hear: until now StoryStudio set every level
by measuring. ChatGPT's hearing models (GPT-6.3 Astra was the first) can listen to a sound
file. Here the finished mix is played to one, a minute at a time, beside stills of the shots,
what is spoken, and the list of sounds that were placed. It says which sounds it can and can't
hear, which are too loud or too quiet, and how the music and the background sit under the
narration.

StoryStudio turns that into a list of changes. Nothing changes until the storyteller applies
the ones that are ticked: StoryStudio's own sounds are turned up or down in their files, and
their music only through the clip's Audio Gain in the copy of the project.

What it is good at (tried on a real story, with the mix made wrong on purpose): effects 12 dB
too quiet, 10 dB too loud and music 10 dB too loud were each called correctly. What it is not
good at: timing. It did not notice effects placed 2 seconds late, so it is never asked to line
sounds up to the frame; it only offers to move a sound made from words (a gasp, a sound where
there is no picture) when it lands on top of a spoken line or away from its moment in the
story, and those are offered unticked.
"""
import math
import re
import shutil
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from ss_core import StoryError, ffmpeg, fmt_time, log, log_error, run
import ss_media as M
import ss_sounds as S

PIECE = 60.0                 # seconds of mix per listening
AT_ONCE = 3                  # listenings running at the same time
STILLS = 10                  # most pictures sent with one piece
LEVELS = ["much too quiet", "a little too quiet", "right", "a little too loud", "much too loud"]
STEP = {"much too quiet": 6.0, "a little too quiet": 3.0, "right": 0.0,
        "a little too loud": -3.0, "much too loud": -6.0}
MOST = 12.0                  # a sound is never turned up or down by more than this in all
WORDS_ONLY = ("voice",)      # sounds made from a description (movable): plus no_picture ones

_LEVEL = {"type": "string", "enum": LEVELS}
HEARD = {"type": "object", "properties": {
    "listened": {"type": "boolean",
                 "description": "true only if you loaded the sound and really heard it"},
    "narration": {"type": "object", "properties": {
        "clear": {"type": "string",
                  "enum": ["always clear", "sometimes hard to hear", "often hard to hear"]},
        "note": {"type": "string", "description": "when and why it is hard to hear, or empty"}}},
    "music": {"type": "object", "properties": {
        "heard": {"type": "boolean"}, "level": _LEVEL, "note": {"type": "string"}}},
    "background": {"type": "object", "properties": {
        "heard": {"type": "boolean"}, "level": _LEVEL, "note": {"type": "string"}}},
    "sounds": {"type": "array", "items": {"type": "object", "properties": {
        "id": {"type": "string"},
        "heard": {"type": "string", "enum": ["clearly", "faintly", "not at all"]},
        "level": _LEVEL,
        "sounds_like": {"type": "string", "description": "what it sounds like to you, short"},
        "fits": {"type": "boolean", "description": "false when it sounds like something else"},
        "move_to": {"type": "number", "description":
                    "only for a sound marked (movable) that lands on top of a spoken line or "
                    "away from its moment: the second it should start instead; otherwise -1"}}}},
    "other": {"type": "array", "description": "anything else a viewer would notice: a glitch, "
              "hiss, a sound that is missing where the story calls for one",
              "items": {"type": "object", "properties": {
                  "at": {"type": "number"}, "what": {"type": "string"}}}},
    "overall": {"type": "string", "description": "one or two plain sentences"}}}

_ready = {"t": 0.0, "v": None, "busy": False}


def ready(fresh=False):
    """Can the sound be listened to on this computer? {"ok", "model", "why", "have"}. Asks
    the ChatGPT program, which can take a while: never call it while a page waits (known())."""
    if _ready["v"] and not fresh and time.time() - _ready["t"] < 60:
        return _ready["v"]
    import ss_gpt as G
    # have: is this worth offering at all (ChatGPT is on this computer and can hear)
    v = {"ok": False, "model": "", "why": "", "have": False}
    try:
        if not G.find():
            v["why"] = ("This needs ChatGPT. Open Settings (the gear at the top) to set it up.")
        elif not G.signed_in():
            v.update(have=True, why="ChatGPT isn't signed in. Open Settings (the gear at the "
                                    "top) and sign in, then try again.")
        else:
            m = G.hearing_model()
            if m:
                v.update(ok=True, have=True, model=G.model_label(m))
            else:
                v["why"] = ("Your ChatGPT account doesn't offer a model that can hear sound "
                            "yet (GPT-6.3 Astra can).")
    except Exception:
        log_error("listen ready")
        v.update(have=True, why="StoryStudio couldn't reach ChatGPT just now.")
    _ready.update(t=time.time(), v=v)
    return v


def known():
    """What is known right now without asking (the page must never wait for ChatGPT's
    program); it is asked in the background, so the next look knows more."""
    v = _ready["v"]
    if (v is None or time.time() - _ready["t"] > 600) and not _ready["busy"]:
        _ready["busy"] = True

        def ask():
            try:
                ready(fresh=True)
            finally:
                _ready["busy"] = False
        threading.Thread(target=ask, daemon=True).start()
    if v is None:                                 # not asked yet: ChatGPT being here is enough
        import ss_gpt as G                        # to offer it (pressing it checks the rest)
        v = {"ok": None, "model": "", "why": "", "have": bool(G.find())}
    return v


def forget():
    """Settings were opened (a sign-in may have changed): ask again at the next look."""
    _ready["t"] = 0.0


def kept(st):
    return [c for c in st.get("cues", []) if c.get("keep") and c.get("file") and
            Path(c["file"]).exists()]


def windows(st):
    """The movie in pieces of about a minute, cut in pauses between spoken lines."""
    d = float(st["duration"])
    if d <= PIECE * 1.25:
        return [(0.0, d)]
    gaps = []
    lines = sorted(st.get("lines") or [], key=lambda l: l["s"])
    for a, b in zip(lines, lines[1:]):
        if b["s"] - a["e"] > 0.25:
            gaps.append((a["e"] + b["s"]) / 2)
    out, t = [], 0.0
    while d - t > PIECE * 1.25:
        want = t + PIECE
        near = [g for g in gaps if abs(g - want) <= 6.0]
        cut = min(near, key=lambda g: abs(g - want)) if near else want
        out.append((round(t, 2), round(cut, 2)))
        t = cut
    out.append((round(t, 2), round(d, 2)))
    return out


def minutes(st):
    """About how long listening to the whole movie takes."""
    n = len(windows(st))
    return max(1, round((30 + 75.0 * n / AT_ONCE) / 60))


def movable(c):
    return c["kind"] in WORDS_ONLY or bool(c.get("no_picture"))


def _length(c):
    return float(c.get("length") or (c["end"] - c["start"]))


def _over(c, a, b):
    """Seconds of this sound inside the piece."""
    s = float(c["place_at"])
    return min(b, s + _length(c)) - max(a, s)


def share(st, wins):
    """Which sounds are judged in which piece: [(effects, backgrounds)] per piece. An effect
    is judged once, in the piece that holds most of it; a background in every piece it
    plays at least 5 seconds of (or most of itself)."""
    out = [([], []) for _ in wins]
    for c in kept(st):
        if c["kind"] == "music":
            continue
        over = [_over(c, a, b) for a, b in wins]
        if c["kind"] == "ambience":
            for k, o in enumerate(over):
                if o >= 5.0 or (o > 0 and o >= 0.5 * _length(c)):
                    out[k][1].append(c)
        elif max(over) > 0:
            out[over.index(max(over))][0].append(c)
    return out


def _places(st, folder):
    """Everything in the mix as the mixer takes it: the storyteller's own clips at their
    levels, and each kept sound from its file as it is now."""
    places = [dict(c, gain_db=c["gain_db"] + c.get("level_db", 0)) for c in st["clips"]]
    for c in [] if st.get("on_timeline") else kept(st):      # (those are clips already)
        raw = folder / f"{c['id']}.f32"
        M.write_raw(raw, S.load48(c["file"]))
        places.append({"raw": str(raw), "start": c["place_at"], "gain_db": 0.0})
    return places


def _whole(st, folder, wins):
    """The whole mix once, as the mixer makes it, and the one gain (dB) that brings the movie
    to a normal listening loudness. The same gain for every piece, so a quiet minute stays
    quiet and the balance between voice, music and sounds is untouched."""
    import soundfile as sf
    wav = folder / "mix.wav"
    M.mix(_places(st, folder), st["duration"], wav)
    power, n, peak = 0.0, 0, 0.0
    with sf.SoundFile(str(wav)) as f:
        for a, b in wins:
            f.seek(int(a * M.SR))
            x = f.read(int((b - a) * M.SR), dtype="float32")
            if not len(x):
                continue
            peak = max(peak, float(np.abs(x).max()))
            loud = M.loudness(x)
            if loud > -60:
                power, n = power + len(x) * 10 ** (loud / 10), n + len(x)
    if not n or peak <= 0:
        return wav, 0.0
    gain = -16.0 - 10 * math.log10(power / n)
    return wav, min(gain, 20 * math.log10(0.97 / peak))


def _sound_file(mix, gain, a, b, folder, k):
    """This piece of the mix as an mp3."""
    import soundfile as sf
    with sf.SoundFile(str(mix)) as f:
        f.seek(int(a * M.SR))
        x = f.read(int((b - a) * M.SR), dtype="float32")
    wav = folder / f"piece{k:03d}.wav"
    S.write_wav((x * 10 ** (gain / 20)).astype(np.float32), wav)
    mp3 = folder / f"piece{k:03d}.mp3"
    run([ffmpeg(), "-y", "-v", "error", "-i", str(wav), "-ac", "2", "-b:a", "128k", str(mp3)])
    wav.unlink(missing_ok=True)
    return mp3


def _stills(st, a, b, folder, k):
    """One small picture from the middle of each shot in the piece: [(from, to, path)]."""
    shots = []
    for s in st.get("shots") or []:
        x, y = max(float(s["start"]), a), min(float(s["end"]), b)
        if y - x >= 0.8 and s.get("name") != "black":
            shots.append((x, y))
    if len(shots) > STILLS:                         # evenly spread through the piece
        pick = sorted({round(i * (len(shots) - 1) / (STILLS - 1)) for i in range(STILLS)})
        shots = [shots[i] for i in pick]
    out = []
    for n, (x, y) in enumerate(shots):
        f = folder / f"piece{k:03d}_{n:02d}.jpg"
        try:
            run([ffmpeg(), "-y", "-v", "error", "-ss", f"{(x + y) / 2:.2f}", "-i", st["picture"],
                 "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "5", str(f)])
        except Exception:
            continue
        if f.exists() and f.stat().st_size > 500:
            out.append((round(x - a, 1), round(y - a, 1), str(f)))
    return out


def _prompt(st, a, b, sounds, beds, stills):
    L = b - a
    kind = {"cartoon": "a cartoon with no narration", "music video": "a music video"}.get(
        st.get("movie_type", ""), "a narrated children's story")
    lines = [l for l in st.get("lines") or [] if l["e"] > a and l["s"] < b]
    voiced = bool(lines) or any(c["start"] < b and c["end"] > a for c in st.get("clips") or []
                                if (c.get("tag") or "").startswith("dialog"))
    p = [f"You are the sound mixer checking the mix of {kind} for a wholesome family channel. "
         f"The sound file is {L:.0f} seconds of the finished mix. Judge it by ear, the way a "
         "viewer hears it on a phone or a TV. Times are seconds from the start of this piece. "
         "It is cut out of a longer movie, so it may begin or end in the middle of a sentence, "
         "a sound or the music: that is not a fault, don't mention it.", ""]
    if stills:
        p += ["The attached pictures are stills of the shots in this piece, in order:"]
        p += [f"  picture {n + 1}: the shot from {x:.1f} to {y:.1f}"
              for n, (x, y, _) in enumerate(stills)]
        p += [""]
    if lines:
        p += ["What is spoken (as a program heard it, so a word may be wrong):"]
        p += [f"  {max(0.0, l['s'] - a):.1f}: {l['text']}" for l in lines]
        p += [""]
    elif voiced:
        p += ["People speak in this piece (their words aren't listed here).", ""]
    if sounds:
        p += ["Sound effects placed in this piece (id, when, what it should be):"]
        for c in sounds:
            s0 = max(0.0, c["place_at"] - a)
            s1 = min(L, c["place_at"] + _length(c) - a)
            what = "; ".join(c.get("includes") or []) or c["what"]
            p += [f"  {c['id']}  {s0:.1f}-{s1:.1f}  {what}" +
                  ("  (movable)" if movable(c) else "")]
        p += [""]
    else:
        p += ["No sound effects were placed in this piece.", ""]
    p += ["Background sound placed here: " + ("; ".join(c["what"] for c in beds) or "none") +
          ".", "There may also be a music track.", "",
          "For every sound effect on the list (use its id, each id once) say whether you hear "
          "it clearly, faintly or not at all, and whether its loudness is right for this kind "
          "of video: " + ("the spoken words must stay easy to follow, and the sounds should "
                          "still be heard and enjoyed. " if voiced else
                          "the sounds should be heard and enjoyed without being harsh. ") +
          "A sound that is hidden behind the music or a voice counts as not heard. Then judge "
          "the music and the background the same way" +
          (", and say whether the spoken words are always clear." if voiced else
           ". Nothing is spoken in this piece: set narration to always clear."),
          "You cannot judge exact timing against the picture, so don't try: leave move_to at "
          "-1 unless a sound marked (movable) clearly lands on top of a spoken line or away "
          "from its moment in the story.",
          "In your notes, say where something happens by what is going on in the story, not "
          "in seconds (the viewer of your notes sees the whole movie, not this piece).",
          "Be honest. If you could not load or hear the sound, set listened to false."]
    return "\n".join(p)


def _hear(st, mix, gain, k, a, b, folder, sounds, beds):
    """One piece: make its sound file and stills, and ask. Returns the piece record."""
    import ss_claude as C
    mp3 = _sound_file(mix, gain, a, b, folder, k)
    stills = _stills(st, a, b, folder, k)
    ans = C.ask(_prompt(st, a, b, sounds, beds, stills), HEARD,
                images=[(f"picture {n + 1}", f) for n, (_, _, f) in enumerate(stills)],
                audio=str(mp3), timeout=900)
    if not ans.get("listened"):
        raise StoryError("ChatGPT said it couldn't hear the sound.")
    return {"a": a, "b": b, "heard": ans, "ids": [c["id"] for c in sounds],
            "beds": [c["id"] for c in beds]}


def listen(st, settings=None, progress=None, cancel=None):
    """Listens to the whole mix and fills st["listen"] with what was heard and the changes it
    suggests. Changes nothing else."""
    import storysound as E
    ok = ready(fresh=True)
    if not ok["ok"]:
        raise StoryError(ok["why"])
    if not kept(st) and not st.get("clips"):
        raise StoryError("There is no sound to listen to yet.")
    folder = Path(st["work"]) / "listen"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        return _listen(st, ok, folder, progress, cancel)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _ears(st, ok, folder, progress, cancel):
    """Plays the mix to the model piece by piece: (pieces heard, number of pieces, failed)."""
    if progress:
        progress(0.02, "Getting the mix ready to listen to…")
    wins = windows(st)
    mix, gain = _whole(st, folder, wins)
    parts = share(st, wins)
    done, lock, pieces, failed, halt = [0], threading.Lock(), [], [], []

    def one(k):
        a, b = wins[k]
        if cancel and cancel():
            return
        try:
            if halt:                             # no use asking again: out of plan, signed out
                raise StoryError(halt[0])
            rec = _hear(st, mix, gain, k, a, b, folder, *parts[k])
        except StoryError as ex:
            if str(ex) == "Stopped.":
                return
            log("listen: part", k + 1, "not heard:", ex)
            rec = None
            failed.append((k, str(ex)))
            if any(w in str(ex) for w in ("usage limit", "signed in", "set up", "can hear")):
                halt.append(str(ex))
        except Exception:
            log_error(f"listen part {k + 1}")
            rec = None
            failed.append((k, "Something went wrong (the details are in StoryStudio's log)."))
        with lock:
            done[0] += 1
            if rec:
                pieces.append(rec)
            if progress:
                progress(0.05 + 0.93 * done[0] / len(wins),
                         f"{ok['model']} is listening to your movie: {done[0]} of "
                         f"{len(wins)} minutes heard…")

    if progress:
        progress(0.05, f"{ok['model']} is listening to your movie…")
    with ThreadPoolExecutor(AT_ONCE) as pool:
        list(pool.map(one, range(len(wins))))
    if cancel and cancel():
        raise StoryError("Stopped.")
    if not pieces:
        raise StoryError(failed[0][1] if failed else "ChatGPT couldn't listen this time. "
                         "Please try again.")
    pieces.sort(key=lambda p: p["a"])
    return pieces, wins, failed


def _listen(st, ok, folder, progress, cancel):
    import storysound as E
    pieces, wins, failed = _ears(st, ok, folder, progress, cancel)
    changes, notes = suggest(st, pieces)
    st["listen"] = {"at": time.time(), "model": ok["model"],
                    "pieces": pieces, "changes": changes, "notes": notes,
                    "parts": len(wins), "missed": len(failed),
                    "missed_why": failed[0][1] if failed else "",
                    "round": int((st.get("listen") or {}).get("round", 0)) + 1}
    log("listen:", len(pieces), "of", len(wins), "parts heard;", len(changes),
        "changes suggested;", len(notes), "notes")
    E.save(st)
    return st["listen"]


def _timeline_sounds(st):
    """The effects and backgrounds already on the timeline, as the listening list wants them."""
    import storysound as E
    import ss_mix
    out = []
    for i, c in enumerate(st["clips"]):
        if not c.get("id") or (c.get("tag") or "").startswith("dialog") or c["tag"] == "music":
            continue
        video = Path(c["file"]).suffix.lower() not in ss_mix.AUDIO_ONLY
        what = E.sound_name(c["file"])
        words = re.findall(r"[^\W\d_]{3,}", what)
        long = c["end"] - c["start"]
        if long < 0.2 or M.raw_loudness(c["raw"]) + c["gain_db"] + c.get("level_db", 0) < -65:
            continue
        name = Path(c["file"]).stem
        bed = " - Shot " not in name and long >= 4.0 and (
            ss_mix.is_storysound_sound(c["file"]) or long >= 8.0 or
            any(w in name.lower() for w in ss_mix.BG_WORDS))
        out.append({"id": f"c{i:03d}", "clip": c["id"], "keep": True, "place_at": c["start"],
                    "file": c.get("processed") or c["file"], "end": c["end"],
                    "start": c["start"], "length": long,
                    "what": "The video clip's own sound" if video else what,
                    # a clip's own hiss, or a name that says nothing: "not heard" means little
                    "no_up": video or len(words) < 2,
                    "kind": "ambience" if bed else "shot"})
    return out


def fix_levels(st, seq, progress=None, cancel=None):
    """Part of "Fix the audio", every time: ChatGPT's hearing model listens to the balanced
    mix, and the changes it is sure of are made with the clips' Audio Gain in the project copy
    (the storyteller asked for the levels to be fixed, so there is nothing to tick; every
    change is in the notes). Returns lines for the notes. When it can't listen, the measured
    levels stand and the notes say so."""
    import ss_premiere as P
    import storysound as E
    place = lambda c: (c["track"], round(c["start"], 2))
    gains = st.setdefault("gain_changes" if st.get("volume_only") else "listen_gain", {})
    before = {(t, s): db for t, s, db in st.get("listened") or []}
    for c in st["clips"]:                        # cleaning started again from the first file:
        db = before.get(place(c))                # put back what an earlier listening chose
        if db and not st.get("volume_only") and c.get("id") in (st.get("reset_items") or {}):
            c["level_db"] = round(float(c.get("level_db", 0.0)) + db, 1)
            gains[c["id"]] = round(float(gains.get(c["id"], 0.0)) + db, 1)
    E._remember_levels(st, before)
    ok = ready(fresh=True)
    if not ok["ok"]:
        return ["ChatGPT did not listen this time, so the levels are set by measuring only. "
                + ok["why"]]
    talk = any((c.get("tag") or "").startswith("dialog") for c in st["clips"])
    sounds, clips = _timeline_sounds(st), []
    songs = {}                                   # one opinion per song, however it is cut up:
    for c in st["clips"]:                        # no jump in volume where two pieces meet
        if c.get("tag") == "music" and c.get("id"):
            key = "song " + E.sound_name(c["file"]).lower()
            songs.setdefault(key, []).append(c)
            c = dict(c, id=key)
        clips.append(c)
    covered = sum(c["end"] - c["start"] for cs in songs.values() for c in cs)
    song = not talk and not st.get("cartoon") and covered > 0.6 * st["duration"] and \
        len(sounds) < 4 * st["duration"] / 60.0
    q = dict(st, cues=sounds, clips=clips, on_timeline=True, only_shots=None, listen_gain={},
             song_video=song, movie_type="" if talk else "music video" if song else "cartoon",
             lines=st.get("lines") if not st.get("volume_only") else [],
             shots=[{"start": a, "end": b, "name": (it or {}).get("name", "black")}
                    for a, b, it in P.picture_segments(seq)])
    folder = Path(st["work"]) / "listen"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        pieces, wins, failed = _ears(q, ok, folder, progress, cancel)
        changes, notes = suggest(q, pieces)
    except StoryError as ex:
        if str(ex) == "Stopped.":
            raise
        return [f"ChatGPT couldn't listen this time ({ex}) The levels are set by measuring "
                "only."]
    except Exception:
        log_error("fix the audio: listening")
        return ["ChatGPT couldn't listen this time, so the levels are set by measuring only."]
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    cue = {c["id"]: c for c in q["cues"]}
    judged = dict(before)                        # every clip that was heard, changed or not
    ids = {cue[i]["clip"] for p in pieces for i in [*p["ids"], *p["beds"]] if i in cue}
    for c in st["clips"]:
        if c.get("id") in ids or (c.get("tag") == "music" and
                                  any(c["start"] < p["b"] and c["end"] > p["a"] for p in pieces)):
            judged.setdefault(place(c), 0.0)
    done, rows, left, kept_as = set(), [], [], 0
    for ch in changes:
        if ch["type"] == "move":
            continue
        if ch["type"] == "sound":
            one = cue.get(ch.get("cue")) or {}
            clips = [c for c in st["clips"] if one and c.get("id") == one["clip"]]
        else:
            one, clips = {}, songs.get(ch["clip"], [])
        clips = [c for c in clips if c["id"] not in done]
        if not clips:
            continue
        if any(place(c) in before for c in clips):
            kept_as += 1                         # running this twice changes nothing
            continue
        if ch["db"] > 0 and (one.get("no_up") or (song and ch["type"] == "sound")):
            if one.get("no_up"):
                continue
            ch["on"] = False
        if not ch["on"]:
            left.append(f"It thought this was {ch['heard']}, but not surely enough to change it: "
                        f"{fmt_time(ch['at'])} {ch['what']}")
            continue
        for c in clips:                          # (a nested clip can be there several times)
            c["level_db"] = round(float(c.get("level_db", 0.0)) + ch["db"], 1)
            judged[place(c)] = ch["db"]
            if c["id"] not in done:
                done.add(c["id"])
                gains[c["id"]] = round(float(gains.get(c["id"], 0.0)) + ch["db"], 1)
        rows.append(f"{fmt_time(ch['at'])} {ch['what']} ({ch['heard']}): "
                    f"{'louder' if ch['db'] > 0 else 'quieter'} by {abs(ch['db']):.0f} dB")
    E._remember_levels(st, judged)
    log("fix the audio:", ok["model"], "heard", len(pieces), "of", len(wins), "parts;",
        len(rows), "levels changed")
    did = (f"changed {len(rows)} level{'s' if len(rows) != 1 else ''}:" if rows else
           "changed no levels." if left or kept_as else "found no levels that need changing.")
    out = [f"{ok['model']} listened to the whole mix and {did}"]
    if failed:
        out[0] = (f"{ok['model']} listened to {len(pieces)} of {len(wins)} parts of the mix "
                  f"(the others couldn't be heard: {failed[0][1]}) and {did}")
    if kept_as:
        rows.append(f"It set the levels in this copy before, so {kept_as} more idea"
                    f"{'s were' if kept_as != 1 else ' was'} left out (running this twice "
                    "changes nothing). For a fresh listen, open the project from before the "
                    "“audio fixed” copy.")
    return out + rows + left[:12] + [f"It also noticed, at {fmt_time(n['at'])}: {n['what']}"
                         for n in notes[:10]]


def _sig(c):
    """Which making of this sound: a sound made again is a new sound."""
    return f"{c.get('seed_salt') or ''}|{c.get('sound_prompt') or ''}|{Path(c['file']).name}"


def _had(c):
    """What listening has already changed on this making of the sound, in dB."""
    return float(c.get("heard_db", 0.0)) if c.get("heard_sig") == _sig(c) else 0.0


def _room(c, db):
    """The change that still fits within MOST for this sound (all rounds together)."""
    had = _had(c)
    return max(-MOST, min(MOST, had + db)) - had


def _median(steps):
    """The middle of several opinions, as a whole step, the smaller one when they disagree."""
    if not steps:
        return 0.0
    return float(3 * int(statistics.median(steps) / 3))


def suggest(st, pieces):
    """What was heard, as changes to tick ([{id, type, at, what, heard, db / move_to, on}])
    and notes ([{at, what}])."""
    by_id = {c["id"]: c for c in st.get("cues", [])}
    changes, notes = [], []
    bed_steps, music_steps, seen = {}, {}, set()
    music = {}                                   # one entry per clip id (a nested or cut-up
    if not st.get("only_shots"):                 # song can appear as several clips)
        for c in st.get("clips") or []:          # "new shots only": her sound stays as it is
            if c.get("tag") == "music" and c.get("id"):
                music.setdefault(str(c["id"]), []).append(c)
    spoken = [(l["s"], l["e"]) for l in st.get("lines") or []] or [
        (c["start"], c["end"]) for c in st.get("clips") or []
        if (c.get("tag") or "").startswith("dialog")]
    for p in pieces:
        h, a, b = p["heard"], p["a"], p["b"]
        for s in h.get("sounds") or []:
            c = by_id.get(s.get("id"))
            if c is None or s.get("id") not in p["ids"] or c["id"] in seen:
                continue
            seen.add(c["id"])
            db = STEP.get(s.get("level"), 0.0)
            if s.get("heard") == "not at all":
                db = max(db, 6.0)
            elif s.get("heard") == "faintly":
                db = max(db, 0.0)                    # faint and "too loud" don't go together
            db = _room(c, db)
            like = (s.get("sounds_like") or "").strip()
            if abs(db) >= 1.0:
                heard = {"not at all": "couldn't be heard", "faintly": "only faintly heard",
                         "clearly": "heard clearly"}.get(s.get("heard"), "")
                if s.get("heard") == "clearly":
                    heard = "too loud" if db < 0 else "too quiet"
                # two listenings of the same mix can differ by one step on a sound that is
                # heard clearly, so those small ones are offered without a tick
                sure = s.get("heard") != "clearly" or abs(db) >= 5
                changes.append({"id": "s_" + c["id"], "type": "sound", "cue": c["id"],
                                "at": c["place_at"], "what": c["what"], "heard": heard,
                                "like": like, "db": db, "on": sure, "sig": _sig(c)})
            if s.get("heard") == "clearly" and s.get("fits") is False and like:
                notes.append({"at": c["place_at"], "what": f"“{c['what']}” sounds more like: "
                              f"{like.rstrip('. ')}. Play it to check."})
            mv = s.get("move_to")
            if movable(c) and isinstance(mv, (int, float)) and mv >= 0 and \
                    abs((a + mv) - c["place_at"]) >= 1.0 and a + mv < st["duration"]:
                changes.append({"id": "t_" + c["id"], "type": "move", "cue": c["id"],
                                "at": c["place_at"], "what": c["what"], "like": like,
                                "move_to": round(a + float(mv), 2), "on": False,
                                "sig": _sig(c)})
        bg = h.get("background") or {}
        for cid in p["beds"]:
            if bg.get("heard") or STEP.get(bg.get("level"), 0) > 0:
                bed_steps.setdefault(cid, []).append(STEP.get(bg.get("level"), 0.0))
        mu = h.get("music") or {}
        for mid, clips in music.items():
            if mu.get("heard") and sum(max(0.0, min(b, c["end"]) - max(a, c["start"]))
                                       for c in clips) >= 5.0:
                music_steps.setdefault(mid, []).append(STEP.get(mu.get("level"), 0.0))
        nar = h.get("narration") or {}
        if nar.get("clear") in ("sometimes hard to hear", "often hard to hear") and \
                any(e > a and s0 < b for s0, e in spoken):
            notes.append({"at": a, "what": "The spoken words were " + nar["clear"] + " here" +
                          (": " + nar["note"].strip() if (nar.get("note") or "").strip()
                           else ".")})
        for o in h.get("other") or []:
            if (o.get("what") or "").strip():
                at = a + max(0.0, float(o.get("at") or 0.0))
                notes.append({"at": min(at, b), "what": o["what"].strip()})
    for cid, steps in bed_steps.items():
        c = by_id.get(cid)
        db = _room(c, _median(steps)) if c else 0.0
        if c and abs(db) >= 1.0:
            changes.append({"id": "s_" + cid, "type": "sound", "cue": cid, "at": c["place_at"],
                            "what": c["what"], "like": "", "db": db, "on": True,
                            "heard": "background, too " + ("loud" if db < 0 else "quiet"),
                            "sig": _sig(c)})
    for mid, clips in music.items():
        db = _median(music_steps.get(mid, []))
        had = float((st.get("listen_gain") or {}).get(mid, 0.0))
        db = max(-MOST, min(MOST, had + db)) - had
        if abs(db) >= 1.0:
            t0, t1 = min(c["start"] for c in clips), max(c["end"] for c in clips)
            # in a music video the song is the star: offered, never ticked for her
            changes.append({"id": "m_" + mid, "type": "music", "clip": mid, "at": t0,
                            "what": f"Your music from {fmt_time(t0)} to {fmt_time(t1)}",
                            "heard": "too loud" if db < 0 else "too quiet", "like": "",
                            "db": db, "on": not (st.get("song_video") or
                                                 st.get("movie_type") == "music video")})
    changes.sort(key=lambda x: (x["at"], x["type"]))
    notes.sort(key=lambda x: x["at"])
    return changes, notes


def _stale(ch, by_id):
    """A suggestion for a sound that has since been made again, switched off or lost."""
    if ch["type"] == "music":
        return False
    c = by_id.get(ch["cue"])
    return (c is None or not c.get("keep") or not c.get("file") or
            not Path(c["file"]).exists() or ch.get("sig") != _sig(c))


def apply(st, ids):
    """Makes the chosen changes (each only once). Returns how many were made."""
    import storysound as E
    L = st.get("listen") or {}
    by_id = {c["id"]: c for c in st.get("cues", [])}
    n = 0
    try:
        for ch in L.get("changes") or []:
            if ch.get("done") or ch["id"] not in ids:
                continue
            try:
                if not _apply_one(st, ch, by_id):
                    continue
            except Exception:                     # one sound that can't be read (still
                log_error("listen: change " + ch["id"])       # syncing, open elsewhere)
                continue                          # doesn't stop the others
            ch["done"] = True
            n += 1
    finally:                                      # what was made is never offered twice
        if n:
            L["applied"] = int(L.get("applied", 0)) + n
            E.save(st)
    return n


def _apply_one(st, ch, by_id):
    import storysound as E
    if ch["type"] in ("sound", "move"):
        if _stale(ch, by_id):
            return False
        c = by_id[ch["cue"]]
        if ch["type"] == "sound":
            had = _had(c)
            E.cue_gain(c, ch["db"])
            c["heard_db"], c["heard_sig"] = round(had + ch["db"], 1), _sig(c)
        else:
            c["place_at"] = round(max(0.0, float(ch["move_to"])), 3)
        return True
    clips = [c for c in st.get("clips") or [] if str(c.get("id")) == str(ch["clip"])]
    if not clips:
        return False
    for c in clips:                               # every piece of that clip, in the preview
        c["level_db"] = round(float(c.get("level_db", 0.0)) + ch["db"], 1)
    g = st.setdefault("listen_gain", {})          # and once on the clip in the project copy
    g[str(ch["clip"])] = round(float(g.get(str(ch["clip"]), 0.0)) + ch["db"], 1)
    return True


def say_db(db):
    """A change in plain words."""
    size = "a lot" if abs(db) >= 5 else "a little"
    return f"turn {'up' if db > 0 else 'down'} {size} ({abs(db):.0f} dB)"


def view(st):
    """What the review page shows."""
    r = known()
    L = (st or {}).get("listen") or {}
    out = {"show": bool(r["have"] or L), "why": r["why"],
           "model": L.get("model") or r["model"], "minutes": minutes(st),
           "when": _when(L), "changes": [], "notes": [], "heard": bool(L),
           "round": f"{st.get('project', '')}|{L.get('at', 0)}",
           "parts": L.get("parts", 0), "missed": L.get("missed", 0),
           "missed_why": L.get("missed_why", ""),
           "spoken": bool((st or {}).get("lines"))}
    by_id = {c["id"]: c for c in (st or {}).get("cues", [])}
    for ch in L.get("changes") or []:
        if _stale(ch, by_id):
            continue
        does = (f"move to {fmt_time(ch['move_to'])}" if ch["type"] == "move"
                else say_db(ch["db"]))
        out["changes"].append({"id": ch["id"], "type": ch["type"], "time": fmt_time(ch["at"]),
                               "what": ch["what"], "heard": ch.get("heard", ""),
                               "like": ch.get("like", ""), "does": does,
                               "on": bool(ch.get("on")), "done": bool(ch.get("done"))})
    out["notes"] = [{"time": fmt_time(n["at"]), "what": n["what"]} for n in L.get("notes") or []]
    return out


def _when(L):
    """When it listened: the time today, the day as well when it was earlier."""
    if not L.get("at"):
        return ""
    t = time.localtime(L["at"])
    clock = time.strftime("%I:%M %p", t).lstrip("0")
    if time.strftime("%Y%j", t) == time.strftime("%Y%j"):
        return "today at " + clock
    return time.strftime("%B ", t) + str(t.tm_mday) + " at " + clock


def report(st):
    """Lines for the sound list file: what was heard and what was changed."""
    L = st.get("listen") or {}
    if not L:
        return []
    out = ["", f"What {L.get('model') or 'ChatGPT'} heard when it listened to the mix "
           f"({_when(L)}):"]
    if L.get("missed"):
        out.append(f"  {L['missed']} of {L['parts']} parts couldn't be listened to.")
    done = [c for c in L.get("changes") or [] if c.get("done")]
    left = [c for c in L.get("changes") or [] if not c.get("done")]
    for title, items in (("Changed", done), ("Suggested, not changed", left)):
        if items:
            out.append(f"  {title}:")
            for ch in items:
                does = (f"moved to {fmt_time(ch['move_to'])}" if ch["type"] == "move"
                        else say_db(ch["db"]))
                out.append(f"    {fmt_time(ch['at'])}  {ch['what']}: "
                           f"{ch.get('heard') or 'out of place'}; {does}")
    for n in L.get("notes") or []:
        out.append(f"  Note at {fmt_time(n['at'])}: {n['what']}")
    return out
