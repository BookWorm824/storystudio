"""ChatGPT's hearing model (GPT-6.3 Astra) as the judge of every made sound: it hears each
version by itself, beside pictures of the shot it is for, says what it really hears, picks the
better version, and says which sounds are wrong and how to ask for them again."""
import math
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from ss_core import StoryError, ffmpeg, log, log_error, run
import ss_sounds as S

BATCH = 4                    # sounds (each with its versions) per question
BEDS = 8                     # backgrounds have one version and one picture: more fit in one
AT_ONCE = 4                  # questions running at the same time
LONGEST = 12.0               # seconds of a sound that are played to the judge
_used_up = [0.0]             # when ChatGPT last said the plan's limit is reached


def used_up():
    """Has ChatGPT said, in the last hour, that the plan's limit is reached?"""
    return time.time() - _used_up[0] < 3600

VERSION = {"type": "object", "properties": {
    "file": {"type": "string", "description": "the file name"},
    "hear": {"type": "string",
             "description": "what you really hear in it, as if you had not read the list; short"},
    "fits": {"type": "string", "enum": ["right", "passable", "wrong"]},
    "fault": {"type": "string",
              "description": "static, a glitch, words, singing, music, harshness; or empty"}}}
VERDICTS = {"type": "object", "properties": {
    "listened": {"type": "boolean",
                 "description": "true only if you loaded the sounds and really heard them"},
    "sounds": {"type": "array", "items": {"type": "object", "properties": {
        "id": {"type": "string"},
        "versions": {"type": "array", "items": VERSION},
        "best": {"type": "string", "description": "file name of the better version"},
        "wanted": {"type": "boolean", "description":
                   "false when this moment is better with no sound of its own at all"},
        "ask_for": {"type": "string", "description":
                    "if every version is wrong: one short plain description of the real, "
                    "everyday sound to make instead; otherwise empty"}}}}}}


def _mp3(src, dst, start=0.0, secs=None):
    """One version, at a normal listening loudness, so that a quiet one is judged fairly.
    start, secs: the part of the file that the timeline plays."""
    a = S.load48(src)[int(start * S.SR):]
    if secs:
        a = a[:int(secs * S.SR)]
    if not len(a) or float(np.abs(a).max()) < 1e-4:
        return False
    a = a[:int(LONGEST * S.SR)]
    g = min(-20.0 - S.momentary_max(a), 20 * math.log10(0.9 / float(np.abs(a).max())))
    wav = Path(dst).with_suffix(".wav")
    S.write_wav((a * 10 ** (g / 20)).astype(np.float32), wav)
    run([ffmpeg(), "-y", "-v", "error", "-i", str(wav), "-b:a", "128k", str(dst)])
    wav.unlink(missing_ok=True)
    return True


def _pictures(picture, it, folder):
    a, b = float(it["start"]), float(it["end"])
    at = [a + (b - a) * x for x in ((0.5,) if it.get("bed") else (0.12, 0.5, 0.88))]
    out = []
    for k, t in enumerate(at):
        f = folder / f"{it['id']}_{k}.jpg"
        run([ffmpeg(), "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(picture), "-frames:v",
             "1", "-vf", "scale=480:-2", "-q:v", "5", str(f)], check=False)
        if f.exists() and f.stat().st_size > 500:
            out.append((f"{it['id']} ({'beginning middle end'.split()[k] if len(at) > 1 else 'the scene'})",
                        str(f)))
    return out


def _prompt(group, names):
    p = ["You are the sound editor of a narrated story for a wholesome family channel. A sound "
         "maker made the sounds below by itself, and it often gets them wrong. You can hear and "
         "see, so you decide. The attached pictures show the moment each sound is for. Listen "
         "to every file and judge each version by ear:",
         "- right: a viewer watching this moment would accept it as the sound of what happens.",
         "- passable: not quite it, but it would not bother anyone.",
         "- wrong: it sounds like something else (water where there is no water, traffic, a "
         "machine), or it has static, a glitch, words, singing or music, or it would pull a "
         "viewer out of the story.",
         "First write what you really hear, then compare it with what it should be. A soft, "
         "magical moment (a glow, a wink, a smile) may have a soft airy shimmer. When "
         "several things are listed for one sound, it is enough that what is heard belongs to "
         "the moment.", ""]
    for it in group:
        p += [f"{it['id']} ({it['end'] - it['start']:.1f} seconds"
              f"{', a steady background' if it.get('bed') else ''}): {it['what']}",
              f"   versions: {', '.join(names[it['id']])}"]
    p += ["", "When you ask for another sound, describe a real, concrete sound in everyday words. "
          "Never ask for bells, chimes, music, singing or spoken words.",
          "Give every sound once, with every version. Be honest: if you could not load or "
          "hear the files, set listened to false."]
    return "\n".join(p)


def _group(k, group, picture, folder):
    import ss_claude as C
    files, names, stills = {}, {}, []
    for it in group:
        for n, src in enumerate(it["takes"]):
            name = f"{it['id']}{'abcd'[n]}.mp3"
            if _mp3(src, folder / name, it.get("from") or 0.0, it.get("secs")):
                files[name] = str(folder / name)
                names.setdefault(it["id"], []).append(name)
        if it["id"] in names:
            stills += _pictures(picture, it, folder)
    group = [it for it in group if it["id"] in names]
    if not group:
        return {}
    ans = C.ask(_prompt(group, names), VERDICTS, images=stills, audio=files, timeout=600)
    if not ans.get("listened"):
        raise StoryError("ChatGPT said it couldn't hear the sounds.")
    out = {}
    for it in group:
        r = next((x for x in ans.get("sounds") or [] if x.get("id") == it["id"]), None)
        if not r:
            continue
        got = {v.get("file"): v for v in r.get("versions") or []}
        rank = {"right": 2, "passable": 1, "wrong": 0}
        takes = []
        for n in range(len(it["takes"])):
            v = got.get(f"{it['id']}{'abcd'[n]}.mp3") or {}
            fits = v.get("fits") if v.get("fits") in rank else ""
            takes.append({"fits": fits, "hear": (v.get("hear") or "").strip(),
                          "fault": (v.get("fault") or "").strip()})
        known = [n for n, t in enumerate(takes) if t["fits"]]
        if not known:
            continue
        like = r.get("best")
        best = max(known, key=lambda n: (rank[takes[n]["fits"]],
                                         like == f"{it['id']}{'abcd'[n]}.mp3", -n))
        out[it["id"]] = {"takes": takes, "best": best, "fits": takes[best]["fits"],
                         "hear": takes[best]["hear"], "fault": takes[best]["fault"],
                         "wanted": r.get("wanted") is not False,
                         "ask_for": (r.get("ask_for") or "").strip()}
    return out


def judge(items, picture, folder, progress=None, cancel=None, batch=BATCH, each=None):
    """items: [{id, what, start, end, bed, takes: [files]}]. Returns ({id: verdict}, why some
    couldn't be judged or ""). A sound that couldn't be judged is simply not in the answer."""
    folder = Path(folder)
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True, exist_ok=True)
    beds = [it for it in items if it.get("bed")]        # as few questions as possible: they
    rest = [it for it in items if not it.get("bed")]    # count against the ChatGPT plan
    groups = [rest[i:i + batch] for i in range(0, len(rest), batch)] + \
        [beds[i:i + BEDS] for i in range(0, len(beds), BEDS)]
    out, lock, done, halt = {}, threading.Lock(), [0], []

    def one(k):
        if halt or (cancel and cancel()):
            return
        got = {}
        try:
            got = _group(k, groups[k], picture, folder)
        except StoryError as ex:
            if str(ex) == "Stopped.":
                return
            log("judge: group", k + 1, "not heard:", ex)
            if any(w in str(ex) for w in ("usage limit", "signed in", "set up", "can hear")):
                halt.append(str(ex))
                if "usage limit" in str(ex):
                    _used_up[0] = time.time()
        except Exception:
            log_error(f"judge group {k + 1}")
        with lock:
            out.update(got)
            if each and got:                     # (kept safe as they come in)
                each(got)
            done[0] += len(groups[k])
            if progress:
                progress(done[0] / max(1, len(items)),
                         f"Astra is checking each sound with its picture: {done[0]} of "
                         f"{len(items)}")
    try:
        with ThreadPoolExecutor(AT_ONCE) as pool:
            list(pool.map(one, range(len(groups))))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if cancel and cancel():
        raise StoryError("Stopped.")
    return out, halt[0] if halt else ""
