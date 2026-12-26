"""StoryStudio engine: Premiere project in, sound effects (synced, levelled) out.

    st = open_project(path)            # read the timeline, find the story
    analyze(st, settings, progress)    # preview, levels, speech, stills, Claude's plan
    make_sounds(st, settings, progress)  # make / find every planned sound
    finish(st, settings, progress)     # mix, preview movie, project copy, sound list

`st` is a JSON-able dict saved in the work folder after each step, so a run can be reopened.
"""
import hashlib
import json
import math
import os
import re
import shutil
import time
from pathlib import Path

import numpy as np

from ss_core import (APP_DATA, StoryError, find_story, fmt_time, log, log_error, probe,
                     read_story, safe_name, run, ffmpeg)
import ss_safe
import ss_premiere as P
import ss_media as M
import ss_sounds as S

WORK = APP_DATA / "work"
BEDS = {"ambience", "music"}        # long background layers (looped, ducked, snapped to cuts)


def gpu_free_gb():
    """Free graphics memory right now (0 if unknown). Premiere and other apps share it."""
    import subprocess
    from ss_core import NOWIN
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.free",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True,
                           timeout=5, **NOWIN)
        return float(r.stdout.strip().splitlines()[0]) / 1024
    except Exception:
        return 0.0


def estimate(st, settings, n_cues=None, gpu_gb=None):
    """Rough seconds for each step: {"prepare", "plan", "sounds", "finish"} plus a flag for
    a busy graphics card. Shown before starting and used for the time-left display."""
    d = st["duration"]
    only = _only_shots(settings)
    if only:
        return _estimate_new(st, settings, only, gpu_gb)
    shots = st.get("info", {}).get("shots", 30)
    prepare = (0 if st.get("export") else 8 + shots * 0.5) + 15 + d * 0.15
    sheets = math.ceil(d / (1.0 if d <= 420 else 2.0) / 20)
    plan = 90 + math.ceil(sheets / 10) * 60
    n_look = len([s for s in st.get("shots") or [] if s.get("name") != "black"]) or \
        max(4, round(d / 5))
    plan += 30 + n_look * 0.6 + math.ceil(math.ceil(n_look / 6) / 3) * 40   # close look
    per_min = {"light": 7, "normal": 13, "lots": 24, "cartoon": 34}.get(
        settings.get("busy", "normal"), 13)
    n = n_cues if n_cues is not None else max(4, round(d / 60 * per_min))
    beds = max(1, round(n * 0.3))
    takes = max(1, int(settings.get("best_of", 3)))
    gpu = gpu_free_gb() if gpu_gb is None else gpu_gb
    slow = 1.0 if gpu >= 7.0 else (2.0 if gpu >= 3.8 else 6.0)
    sounds = 0.0
    finish = 15 + d * 0.2
    if uses_fal(settings):                   # made by Fal, one sound per shot
        import ss_fal
        shots = [s for s in st.get("shots") or [] if s.get("name") != "black"]
        if shots:
            seconds = sum(s["end"] - s["start"] for s in shots) * 0.75   # stills are skipped
            n_shots = max(1, round(len(shots) * 0.75))
        else:
            seconds, n_shots = d * 0.7, max(4, round(d / 6))
        versions = 2 if int(settings.get("best_of", 3)) > 1 else 1
        cost = ss_fal.estimate(seconds, beds * min(ss_fal.TEXT_MAX, 15.0), samples=versions,
                               shots=True)
        try:
            limit = max(0.0, float(settings.get("fal_limit") or 0))
        except (TypeError, ValueError):
            limit = 0.0
        share = min(1.0, limit / cost) if limit and cost else 1.0
        return {"prepare": prepare, "plan": plan, "sounds": 60 + n_shots * share * 9.0,
                "finish": finish, "busy_gpu": False, "n": n_shots + beds, "shots": n_shots,
                "cost": min(cost, limit) if limit else cost, "full_cost": cost,
                "limit": limit, "share": share}
    if settings.get("use_local", True):
        spots = n - (beds if settings.get("hf_key") else 0)
        sounds = 45 + spots * 8.0 * takes * slow
        if settings.get("hf_key"):
            sounds += 60 + beds * 12.0 * takes * slow
        if takes > 1:
            sounds += 25 + n * 0.6
    else:
        sounds = n * 3.0
    return {"prepare": prepare, "plan": plan, "sounds": sounds, "finish": finish,
            "busy_gpu": slow > 1.0, "n": n}


def _estimate_new(st, settings, only, gpu_gb=None):
    """The estimate for sounds for a few new shots."""
    d, dn, k = st["duration"], sum(b - a for a, b in only), len(only)
    prepare = (0 if st.get("export") else 8 + st.get("info", {}).get("shots", 30) * 0.5) + \
        15 + d * 0.15
    plan = 90 + 30 + k * 0.6 + 40 + (60 if settings.get("busy") == "cartoon" else 0)
    per_min = {"light": 7, "normal": 13, "lots": 24, "cartoon": 34}.get(
        settings.get("busy", "normal"), 13)
    n = max(2, round(dn / 60 * per_min))
    finish = 30 + d * 0.25
    if uses_fal(settings):
        import ss_fal
        versions = 2 if int(settings.get("best_of", 3)) > 1 else 1
        cost = ss_fal.estimate(dn, 0, samples=versions, shots=True)
        return {"prepare": prepare, "plan": plan, "sounds": 60 + k * 9.0, "finish": finish,
                "busy_gpu": False, "n": k, "shots": k, "cost": cost, "full_cost": cost,
                "limit": 0.0, "share": 1.0}
    gpu = gpu_free_gb() if gpu_gb is None else gpu_gb
    slow = 1.0 if gpu >= 7.0 else (2.0 if gpu >= 3.8 else 6.0)
    takes = max(1, int(settings.get("best_of", 3)))
    return {"prepare": prepare, "plan": plan, "sounds": 45 + n * 8.0 * takes * slow,
            "finish": finish, "busy_gpu": slow > 1.0, "n": n}


def nice_minutes(sec):
    if sec < 60:
        return "less than a minute"
    m = round(sec / 60)
    return "about 1 minute" if m <= 1 else f"about {m} minutes"


def _say(progress, frac, msg):
    if progress:
        progress(max(0.0, min(1.0, frac)), msg)


def work_dir(project_path, seq_name):
    h = hashlib.md5(f"{Path(project_path).resolve()}|{seq_name}".encode()).hexdigest()[:8]
    d = WORK / f"{safe_name(Path(project_path).stem)[:40]}-{h}"
    d.mkdir(parents=True, exist_ok=True)
    return d


# an earlier run's sounds or edit notes are set aside, not lost, when a different kind of
# job (karaoke, fix the audio, a stopped run, a freshly opened project) saves over them
KEPT_ASIDE = {"cues": "state_sounds.json", "feedback": "state_feedback.json",
              "audit": "state_audit.json"}


def save(st):
    f = Path(st["work"], "state.json")
    try:
        if f.exists():
            old = json.loads(f.read_text(encoding="utf-8-sig"))
            for key, name in KEPT_ASIDE.items():
                if old.get(key) and not st.get(key):
                    shutil.copyfile(f, f.with_name(name))
    except (OSError, ValueError):
        pass
    ss_safe.write_text(f, json.dumps(st, indent=1))      # never half written, after a crash


def load(work, need=None):
    """The saved run in this work folder. need="cues" or "feedback": the latest run that
    has them (it may have been set aside by a later job of another kind)."""
    st = json.loads(Path(work, "state.json").read_text(encoding="utf-8-sig"))
    if need and not st.get(need):
        alt = Path(work, KEPT_ASIDE[need])
        if alt.exists():
            st = json.loads(alt.read_text(encoding="utf-8-sig"))
    return st


def out_dir(st):
    d = Path(st["project"]).parent / "StoryStudio"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------------------
# 1. open the project
# ---------------------------------------------------------------------------
def snapshot(path, work):
    """Save StoryStudio's own copy of the project the moment it is picked, so the storyteller
    can keep working (and saving) in Premiere without changing this run. Premiere may be in
    the middle of saving, so a copy that doesn't open is retried."""
    snaps = Path(work) / "snapshots"
    snaps.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = snaps / f"{safe_name(Path(path).stem)[:50]} {stamp}.prproj"
    for attempt in range(4):
        shutil.copy2(path, dst)
        try:
            P.Project(dst, home=path)
            break
        except StoryError:
            if attempt == 3:
                raise StoryError("StoryStudio couldn't make its copy of that project (Premiere "
                                 "may be saving it right now). Wait a moment and pick it again.")
            time.sleep(2)
    keep = set()                              # the timelines sounds were placed on are
    for sf in Path(work).glob("state*.json"):   # needed to line those sounds up later
        try:
            keep.add(os.path.normcase(json.loads(sf.read_text(encoding="utf-8-sig"))
                                      .get("snapshot") or ""))
        except (OSError, ValueError):
            pass
    old = [f for f in sorted(snaps.glob("*.prproj")) if os.path.normcase(str(f)) not in keep]
    for f in old[:-6]:                        # keep the last few
        try:
            f.unlink()
        except OSError:
            pass
    return str(dst)


def open_project(path, seq_uid=None, snap=None):
    path = str(Path(path).resolve())
    pre_work = work_dir(path, "")             # temporary home for the copy until we know
    if not (snap and Path(snap).exists()):    # the sequence name
        snap = snapshot(path, pre_work)
    pr = P.Project(snap, home=path)
    seqs = pr.sequences()
    if not seqs:
        raise StoryError("That project has no sequence with clips in it.")
    seq = next((s for s in seqs if s["uid"] == seq_uid), None) or pr.main_sequence()
    info = P.summary(seq)
    st = {"project": str(Path(path).resolve()), "seq_uid": seq["uid"], "seq_name": seq["name"],
          "sequences": [{"uid": s["uid"], "name": s["name"], "duration": s["duration"],
                         "shots": P.pictures(s)[0], "picture": round(P.pictures(s)[1], 1)}
                        for s in seqs],
          "seq_guess": pr.main_sequence()["uid"],
          "duration": seq["duration"], "fps": seq["fps"], "width": seq["width"],
          "height": seq["height"], "info": info, "story": find_story(path, seq["name"]),
          "export": P.find_export(path, seq), "cues": [], "stage": "opened",
          "snapshot": snap, "snapshot_time": time.strftime("%I:%M %p").lstrip("0"),
          "snapshot_date": time.strftime("%Y-%m-%d")}
    st["work"] = str(work_dir(path, seq["name"]))
    if Path(snap).parent.parent != Path(st["work"]):     # keep the copy with this run
        dst = Path(st["work"]) / "snapshots" / Path(snap).name
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists():
            shutil.copy2(snap, dst)
        st["snapshot"] = str(dst)
    if Path(st["work"], "state.json").exists():   # same project again: keep the old cues around
        try:
            prev = load(st["work"], "cues")
            st["previous"] = {"cues": len(prev.get("cues", [])), "stage": prev.get("stage"),
                              "feedback": bool(load(st["work"], "feedback").get("feedback")),
                              "audit": bool((load(st["work"], "audit").get("audit") or {})
                                            .get("checked"))}
        except (OSError, ValueError):
            pass
    return st


def _sequence(st):
    pr = P.Project(st.get("snapshot") or st["project"], home=st["project"])
    for el in pr.root:
        if el.tag == "Sequence" and (el.get("ObjectUID") or el.get("ObjectID")) == st["seq_uid"]:
            return pr.read_sequence(el)
    return pr.main_sequence()


# ---------------------------------------------------------------------------
# 2. analyse
# ---------------------------------------------------------------------------
def _only_shots(settings):
    """[[start, end], ...] when only some shots get sounds (her new shots), else None."""
    try:
        spans = [[float(a), float(b)] for a, b in settings.get("only_shots") or [] if b > a]
    except (TypeError, ValueError):
        spans = []
    return spans or None


def _in_spans(t, spans, pad=0.0):
    return any(a - pad <= t < b + pad for a, b in spans)


def _keep_in_spans(cues, spans):
    """Effects that start inside the chosen shots; no backgrounds or music (those run across
    the whole movie and are already there)."""
    return [c for c in cues if c.get("kind") not in BEDS and
            _in_spans(float(c.get("start", 0)), spans, 0.2)]


def forget_listening(st):
    """A new run starts from the project again: what an earlier listening changed (its list,
    and the music level it set) belongs to the old run and is dropped."""
    gain = st.pop("listen_gain", None) or {}
    for c in st.get("clips") or []:
        if str(c.get("id")) in gain and "level_db" in c:
            c["level_db"] = round(c["level_db"] - gain[str(c["id"])], 1)
    st.pop("listen", None)


def analyze(st, settings, progress=None, cancel=None):
    forget_listening(st)
    work = Path(st["work"])
    _keep_made_run(st)
    st.pop("making", None)                    # a new plan: not the run that was cut off
    seq = _sequence(st)
    dur = seq["duration"]

    # picture: the exported movie if it matches, else a quick preview from the shots
    if st.get("export") and Path(st["export"]).exists():
        st["picture"] = st["export"]
        _say(progress, 0.05, "Using your exported movie for the picture.")
    else:
        _say(progress, 0.02, "Building a quick preview of your movie from the timeline…")
        st["picture"] = M.build_picture(seq, work, lambda f: _say(
            progress, 0.02 + 0.18 * f, "Building a quick preview of your movie from the "
                                       "timeline…"))
    if cancel and cancel():
        raise StoryError("Stopped.")

    st["cartoon"] = settings.get("busy") == "cartoon"   # wordless cartoon: effects up front
    only = _only_shots(settings)              # "sounds for my new shots": just these spans
    st["only_shots"] = only
    balance_audio(st, seq, progress, cancel)
    clips = st["clips"]

    # stills for Claude
    _say(progress, 0.46, "Taking pictures of every moment…")
    every = 1.0 if dur <= 900 else 2.0
    frames = M.stills(st["picture"], work, every=0.5 if only else every)
    if only:
        frames = [f for f in frames if _in_spans(f[0], only, 0.25)]
    sheets = M.contact_sheets(frames, work)
    st["shots"] = [{"start": a, "end": b, "name": (it or {}).get("name", "black")}
                   for a, b, it in P.picture_segments(seq)]
    st["cuts"] = P.shot_changes(seq)
    all_shots = st["shots"]
    if only:
        st["shots"] = [x for x in all_shots if any(min(x["end"], b) - max(x["start"], a) > 0.05
                                                   for a, b in only)]

    # Claude plans the sounds
    story = ""
    if st.get("story"):
        try:
            story = read_story(st["story"])
        except StoryError:
            story = ""
    try:                                     # what she turned down in this movie before
        import ss_change
        no = ss_change.dislikes_text(st["seq_uid"])
        if no:
            story = (story + "\n\n" + no).strip()
    except Exception:
        log_error("sound dislikes")
    import ss_claude as C
    seq_info = {"name": st["seq_name"], "duration": dur, "shots": st["shots"],
                "audio": [{"start": c["start"], "end": c["end"], "tag": c["tag"],
                           "name": c["name"]} for c in clips]}
    plan = C.plan_sounds(story, seq_info, st["lines"], sheets, settings.get("busy", "normal"),
                         progress=lambda f, m: _say(progress, 0.5 + 0.43 * f, m),
                         music=bool(settings.get("add_music")) and not only)
    if only:
        plan["cues"] = _keep_in_spans(plan["cues"], only)
    try:                                     # second read: sounds the story still needs
        more = C.check_missing(story, seq_info, st["lines"], plan["cues"],
                               bool(settings.get("add_music")) and not only,
                               lambda f, m: _say(progress, 0.93 + 0.03 * f, m))
        plan["cues"] += _keep_in_spans(more, only) if only else more
    except StoryError:
        log("missing-sounds check skipped")
    st["plan_notes"] = plan.get("notes", "")
    st["look"] = plan.get("look", "")
    if cancel and cancel():
        raise StoryError("Stopped.")
    try:                                     # third: a close look at every shot
        note = close_look(st, plan["cues"], story, settings, cancel,
                          lambda f, m: _say(progress, 0.96 + 0.035 * f, m))
        if note:
            st["plan_notes"] = (st["plan_notes"] + " " + note).strip()
    except StoryError as e:
        log("close look skipped:", e)
    except Exception:
        log_error("close look")
    if cancel and cancel():
        raise StoryError("Stopped.")
    if st.get("cartoon"):                    # fourth: the characters' own wordless voices
        try:
            new, drop, note = voice_pass(
                st, [c for c in plan["cues"] if c["kind"] not in BEDS], story, cancel,
                lambda f, m: _say(progress, 0.995 + 0.004 * f, m))
            plan["cues"] = [c for c in plan["cues"] if not any(c is d for d in drop)] + new
            if note:
                st["plan_notes"] = (st["plan_notes"] + " " + note).strip()
        except StoryError as e:
            log("character voices skipped:", e)
        except Exception:
            log_error("character voices")
        if cancel and cancel():
            raise StoryError("Stopped.")
    if only:                                 # the passes may add sounds; keep them in the spans
        plan["cues"] = _keep_in_spans(plan["cues"], only)
        st["shots"] = all_shots
        st["mode"] = "new shots"
    st["movie_type"] = "cartoon" if st.get("cartoon") else plan.get("movie_type", "")
    st["look"] = plan.get("look", "")
    st["cues"] = tidy_cues(plan["cues"], dur, st["cuts"])
    st["stage"] = "planned"
    save(st)
    _say(progress, 1.0, f"Planned {len(st['cues'])} sounds.")
    return st


def balance_audio(st, seq, progress=None, cancel=None, lo=0.2, hi=0.45):
    """Read every audio clip, find where people speak, then clean up and balance the
    narration, music and sound effects (processed copies with the same timing).
    Fills st["clips"], st["speech"], st["lines"], st["audio_map"], st["reset_items"],
    st["levels"]. Shared by "Find sounds" and "Fix the audio only"."""
    work = Path(st["work"])
    dur = seq["duration"]
    span = hi - lo

    def at(f):
        return lo + span * f
    # your audio: every clip, with its volume; narration levelled to sound even
    _say(progress, at(0.0), "Reading the narration and music…")
    clips = M.build_stems(seq, work, lambda f: _say(progress, at(0.4 * f),
                                                   "Reading the narration and music…"))
    _say(progress, at(0.4), "Listening to what is said…")
    import ss_mix
    ss_mix.guess_tags(clips, dur)            # projects without Essential Sound tags
    dia = [c for c in clips if ss_mix.role_of([c]) == "dialog" or c["tag"].startswith("dialog")]
    speech_src = dia or clips
    words = []
    if speech_src:
        tmpwav = work / "speech.wav"
        M.mix(speech_src, dur, tmpwav)
        try:
            words = M.transcribe_raw(M.wav_mono16k(tmpwav), lambda f: _say(
                progress, at(0.4 + 0.4 * f), "Listening to what is said…"))
        except Exception:
            log_error("transcribe")
            words = []
    st["lines"] = M.lines_from_words(words)
    st["speech"] = [[l["s"], l["e"]] for l in st["lines"]]
    if dia and not st["lines"]:              # narration clips mark speech even if unheard
        st["speech"] = [[c["start"], c["end"]] for c in dia]
    if cancel and cancel():
        raise StoryError("Stopped.")

    # clean up and balance your narration and music (processed copies, same timing)
    song_video = not dia
    originals = {}                           # cleaned copies from earlier runs -> originals
    for sf in WORK.glob("*/state.json"):
        try:
            prev = json.loads(sf.read_text(encoding="utf-8-sig"))
            for o, n in (prev.get("audio_map") or {}).items():
                if not ss_mix.is_storysound_sound(n):
                    originals[os.path.normcase(n)] = o
            for n, o in (prev.get("part_files") or {}).items():   # one clip's own file
                originals[os.path.normcase(n)] = o
        except (OSError, ValueError):
            pass
    video_map = {}                           # lip-sync clips with hum: cleaned copies
    try:
        video_map = ss_mix.clean_video_voices(
            clips, work, out_dir(st) / "audio", originals,
            lambda f, m: _say(progress, at(0.8), m))
    except StoryError:
        raise
    except Exception:
        log_error("lip-sync voice cleanup")
    mapping, report, set_levels, per_clip = ss_mix.process(
        clips, st["speech"] if dia else [], work, out_dir(st) / "audio", song_video,
        music_target=ss_mix.CARTOON_MUSIC if st.get("cartoon") and not dia else None,
        originals=originals, progress=lambda f, m: _say(progress, at(0.8 + 0.2 * f), m))
    reset = {}                               # track item id -> clip volume (dB) in the copy
    for c in clips:                          # the preview now plays the processed copies
        new = mapping.get(c["file"]) or per_clip.get(c.get("id"))
        if new:
            raw = Path(c["raw"]).with_name(Path(c["raw"]).stem + "_p.f32")
            frames = M.decode_raw(new, raw, c["src_in"], c["end"] - c["start"], c["speed"])
            if frames:
                c.update(raw=str(raw), frames=frames, processed=new)
            c["gain_db"] = c.get("track_db", 0.0)        # effects and clip gain removed
            if c.get("id"):
                reset[c["id"]] = 0.0
        elif c.get("id") in set_levels:
            c["gain_db"] = c.get("track_db", 0.0) + set_levels[c["id"]]
            reset[c["id"]] = set_levels[c["id"]]
        c["level_db"] = 0.0
    st["reset_items"] = reset
    st["clips"] = clips
    st["audio_map"] = dict(mapping, **video_map)
    if video_map:
        n = len(video_map)
        report.insert(min(2, len(report)),
                      f"{n} lip-sync clip{'s' if n != 1 else ''} had the same hum: "
                      f"{'each now uses' if n != 1 else 'it now uses'} a copy with the very same "
                      "picture and the cleaned voice. The clips stay where they are on your "
                      "timeline.")
    st["clip_files"] = per_clip              # track item id -> its own balanced file
    st["part_files"] = {per_clip[c["id"]]: c["file"] for c in clips if c.get("id") in per_clip}
    st["levels"] = report
    st["song_video"] = song_video
    if cancel and cancel():
        raise StoryError("Stopped.")

    return st


def volume_only(st, seq, progress=None, cancel=None, lo=0.2, hi=0.45):
    """"Fix the audio" as most people mean it: every clip of hers gets a sensible volume
    (narration even, music and effects under it), by changing only its Audio Gain. No files are
    made or swapped, her effects stay, and StoryStudio's own sounds are left as they are.
    Fills st["clips"], st["levels"], st["gain_changes"]."""
    import ss_mix
    dur = seq["duration"]
    _say(progress, lo, "Reading every sound on your timeline…")
    clips = M.build_stems(seq, Path(st["work"]), lambda f: _say(
        progress, lo + (hi - lo) * 0.8 * f, "Reading every sound on your timeline…"))
    ss_mix.guess_tags(clips, dur)
    talk = any(ss_mix.role_of([c]) == "dialog" or c["tag"].startswith("dialog") for c in clips)
    music_to = ss_mix.CARTOON_MUSIC if st.get("cartoon") or not talk else ss_mix.MUSIC_ALONE
    changes, rows = {}, []
    heard = {(t, s): db for t, s, db in st.get("listened") or []}
    for c in clips:
        c["level_db"] = 0.0
        if not c.get("id") or ss_mix.is_storysound_sound(c["file"]):
            continue
        role = "dialog" if c["tag"].startswith("dialog") else ss_mix.role_of([c])
        target = {"dialog": ss_mix.DIALOGUE_TARGET, "music": music_to}.get(role)
        if target is None:
            bg = any(w in (c.get("name") or "").lower() for w in ss_mix.BG_WORDS)
            target = ss_mix.BG_TARGET if bg else ss_mix.SFX_TARGET
        if (c["end"] - c["start"]) < 0.4:
            continue
        loud = M.raw_loudness(c["raw"]) + c["gain_db"]
        if loud < -60:
            continue
        target += heard.get((c["track"], round(c["start"], 2)), 0.0)   # what listening chose stays
        d = max(-12.0, min(12.0, target - loud))
        if abs(d) < 1.5:                       # close enough: leave it alone
            continue
        d = round(d, 1)
        changes[c["id"]] = d
        c["level_db"] = d
        what = {"dialog": "voice", "music": "music"}.get(role, "sound")
        rows.append(f"{fmt_time(c['start'])} {c.get('name') or Path(c['file']).name} ({what}): "
                    f"{'louder' if d > 0 else 'quieter'} by {abs(d):.0f} dB")
    st["clips"] = clips
    st["gain_changes"] = changes
    st["audio_map"], st["reset_items"], st["clip_files"] = {}, {}, {}
    st["levels"] = (["Your clips only had their volume changed, with Audio Gain (in Premiere: "
                     "right-click the clip > Audio Gain). Your effects and files are as they were."]
                    + (rows or ["Everything was already at a good volume: nothing needed changing."]))
    if talk:                                   # one gain per clip can't even out a song that
        swing = 0.0                            # is soft and loud by itself: say what can
        for c in clips:
            if c.get("tag") == "music" and c["end"] - c["start"] > 15:
                v = M.raw_view(c["raw"])[:S.SR * 180]
                _, g = ss_mix.ride(np.asarray(v), S.SR, M.loudness(np.asarray(v)))
                swing = max(swing, float(np.percentile(g, 95) - np.percentile(g, 5)))
        if swing > 6:
            st["levels"].append(f"Your music gets louder and softer by itself (about {swing:.0f} "
                                "dB), and one volume per clip can't even that out. To fix it, "
                                "run this again with “Also clean up voices and dip the music” "
                                "switched on.")
    if cancel and cancel():
        raise StoryError("Stopped.")
    return st


def level_clips(clips):
    """Even out the narration: every dialogue clip to the same loudness. Other clips move
    with the narration's average change so your music balance stays as you set it."""
    report = []
    dia = [c for c in clips if c["tag"].startswith("dialog")]
    for c in clips:
        c["loud"] = M.raw_loudness(c["raw"]) + c["gain_db"]
    changes = []
    for c in dia:
        if c["loud"] < -60 or (c["end"] - c["start"]) < 1.0:
            c["level_db"] = 0.0
            continue
        g = max(-10.0, min(10.0, S.DIALOGUE_REF - c["loud"]))
        c["level_db"] = round(g, 1)
        changes.append(g)
    typical = float(np.median(changes)) if changes else 0.0
    for c in clips:
        if not c["tag"].startswith("dialog"):
            c["level_db"] = round(typical, 1)
    if changes:
        spread = max(changes) - min(changes)
        report.append(f"Narration clips varied by {spread:.0f} dB; StoryStudio evened them out.")
        for c in dia:
            if abs(c.get("level_db", 0) - typical) >= 3:
                report.append(f"{fmt_time(c['start'])} {c['name']}: "
                              f"{'louder' if c['level_db'] > typical else 'quieter'} by "
                              f"{abs(c['level_db'] - typical):.0f} dB")
    # music fighting the narration?
    music = [c for c in clips if c["tag"] == "music"]
    if dia and music:
        m = max(c["loud"] + c["level_db"] for c in music)
        if m > S.DIALOGUE_REF - 6:
            report.append("The music is nearly as loud as the narration; consider lowering it "
                          f"about {m - (S.DIALOGUE_REF - 10):.0f} dB under the voice.")
    return report


def script_notes(st):
    """What the storyteller's own script says about each clip on this timeline, when the
    clips were placed from a script: ({clip file name: {"title", "action", "sounds"}}, the
    script). Empty when no shot list made from these clips is found."""
    try:
        import ss_script as SB
        names = {(s.get("name") or "").lower() for s in st.get("shots") or []}
        best, text = {}, ""
        lists = sorted(SB.out_dir().glob("* - shot list.json"),
                       key=lambda p: -p.stat().st_mtime)[:40]
        for f in lists:
            r = json.loads(f.read_text(encoding="utf8"))
            if not r.get("placed"):
                continue
            got = {}
            for s in r.get("shots") or []:
                for p in s.get("paths") or []:
                    if Path(p).name.lower() in names:
                        got[Path(p).name.lower()] = {"title": s.get("title", ""),
                                                     "action": s.get("motion", ""),
                                                     "sounds": s.get("words", "")}
            if len(got) > len(best):
                best, text = got, r.get("script") or ""
        if len(best) < max(2, len(names) // 3):
            return {}, ""
        return best, text
    except Exception:
        log_error("script notes")
        return {}, ""


def _no_words(prompt):
    """A character sound's description, with anything written as a thing to SAY taken out
    (quoted syllables like 'whoa' or "ah-HA") and the no-speech rule on the end: the
    characters never speak."""
    p = re.sub(r"[\"“”‘][^\"“”‘’]{1,24}[\"“”’]", "", prompt)
    p = re.sub(r"(?<![A-Za-z])'[^']{1,24}'(?![A-Za-z])", "", p)
    p = re.sub(r"\s{2,}", " ", p).replace(" ,", ",").replace(" .", ".").strip(" ,;:")
    if "no speech" not in p.lower():
        p = p.rstrip(".") + ", no words, no speech"
    return p


def voice_pass(st, planned, story, cancel=None, progress=None):
    """A cartoon's character voices: the wordless sounds (gasps, chitters, grunts, sighs)
    that tell the viewer what a character feels, thinks and means to do. Looks at every shot
    and returns (new cues of kind "voice", planned cues they replace, a short note)."""
    import ss_claude as C
    from concurrent.futures import ThreadPoolExecutor
    work = Path(st["work"])
    shots = [s for s in st.get("shots") or [] if s.get("name") != "black" and
             s["end"] - s["start"] >= LOOK_MIN]
    if not shots or not st.get("picture"):
        return [], [], ""
    notes, script = script_notes(st)
    story = (story or "").strip() or script
    for k, c in enumerate(planned):
        c["look_id"] = f"s{k + 1}"

    def stills(i):
        s = shots[i]
        a, b = float(s["start"]), float(s["end"])
        n = int(max(6, min(16, round((b - a) / 0.3))))
        try:
            frames = M.burst(st["picture"], a, b, n, work, f"voice{i:03d}")
        except Exception:
            log_error("voice stills")
            return None
        if not frames:
            return None
        sheets = M.contact_sheets(frames, work / "close", per_sheet=16, cols=4,
                                  label=f"voice{i:03d}_", fmt=lambda t: f"{t:.2f}s")
        mine = [dict(id=c["look_id"], start=c["start"], end=c["end"], kind=c["kind"],
                     what=c["what"]) for c in planned if a <= c["start"] < b]
        return {"start": a, "end": b, "name": s.get("name") or "", "n": len(frames),
                "sheets": sheets, "sounds": mine,
                "script": notes.get((s.get("name") or "").lower())}
    _say(progress, 0.0, "Looking at every shot for what the characters feel…")
    with ThreadPoolExecutor(max_workers=4) as ex:
        jobs = [j for j in ex.map(stills, range(len(shots))) if j]
    try:
        if not jobs or (cancel and cancel()):
            return [], [], ""
        step = max(1, len(jobs) // 6)
        sample = [(f"A shot at {j['start']:.0f}s:", j["sheets"][0][2]) for j in jobs[::step][:6]]
        try:
            cast = C.cast_voices(st["seq_name"], story, sample)
        except StoryError as e:
            log("voice casting skipped:", e)
            cast = []
        got = C.plan_voices(jobs, st["seq_name"], story, cast,
                            lambda f, m: _say(progress, 0.08 + 0.92 * f, m), cancel)
    finally:
        by_id = {c.pop("look_id", None): c for c in planned}
    new, drop, last_end = [], [], -1.0
    for v in got:
        try:
            a = float(v["start"])
            b = min(float(v["end"]), a + 4.0, float(st["duration"]))
        except (TypeError, ValueError, KeyError):
            continue
        a = max(a, last_end + 0.05)                      # never two voices at once
        if b - a < 0.3:
            b = a + 0.6
        if a >= float(st["duration"]) - 0.2:
            continue
        last_end = b
        new.append({"start": round(a, 3), "end": round(b, 3), "kind": "voice",
                    "what": (v.get("what") or v.get("feeling") or "A little sound").strip(),
                    "sound_prompt": _no_words(v["sound_prompt"]),
                    "search_words": "cartoon " + " ".join((v.get("feeling") or "").split()[:2]),
                    "adobe_prompt": (v.get("adobe_prompt") or v["sound_prompt"]).strip(),
                    "suno_prompt": "", "synced": True,
                    "level": v.get("level") if v.get("level") in ("soft", "medium", "loud")
                    else "medium", "voice_of": (v.get("who") or "").strip(),
                    "feeling": (v.get("feeling") or "").strip()})
        old = by_id.get((v.get("instead_of") or "").strip())
        if old is not None and old not in drop:
            drop.append(old)
    log("character voices:", len(new), "planned for", len(jobs), "shots;", len(drop),
        "planned sounds replaced; cast", [c.get("who") for c in cast])
    if not new:
        return [], [], ""
    return new, drop, (f"{C.ai_name()} gave the characters {len(new)} little sounds of "
                       "their own (gasps, squeaks, grunts, sighs, never words) so you can "
                       "hear what they feel and mean to do.")


def add_voices(st, settings, progress=None, cancel=None):
    """For a cartoon whose sounds are already made: plan the characters' voice sounds, make
    just those, and add them to the list. Nothing else is made again."""
    story = ""
    if st.get("story"):
        try:
            story = read_story(st["story"])
        except StoryError:
            story = ""
    planned = st.get("planned_effects") or [c for c in st["cues"]
                                            if c["kind"] not in BEDS and c["kind"] != "shot"]
    new, _, note = voice_pass(st, planned, story, cancel,
                              lambda f, m: _say(progress, 0.45 * f, m))
    if cancel and cancel():
        raise StoryError("Stopped.")
    if not new:
        raise StoryError("StoryStudio didn't find moments that need a character's own "
                         "sound, or the AI couldn't be reached. Try again in a moment.")
    st["cues"] = [c for c in st["cues"] if c["kind"] != "voice"]      # the earlier ones go
    top = max([int(c["id"][1:]) for c in st["cues"] if c["id"][1:].isdigit()] or [0])
    for i, c in enumerate(new):
        c.update(id=f"c{top + i + 1:03d}", keep=True, source="", file="",
                 place_at=c["start"], note="")
    st["cues"] = sorted(st["cues"] + new, key=lambda c: (c["start"], c["end"]))
    save(st)
    make_sounds(st, settings, lambda f, m: _say(progress, 0.45 + 0.55 * f, m), cancel,
                ids={c["id"] for c in new})
    st["plan_notes"] = (st.get("plan_notes", "") + " " + note).strip()
    save(st)
    return st


# ---------------------------------------------------------------------------
# free sound effects: real recordings from Adobe's free library (no account, no credit)
# ---------------------------------------------------------------------------
FREE_MUSIC = ("There's no free music to use, so make this one in Suno with the wording in the "
              "sound list.")
FREE_NONE = "Nothing in the free library sounded right for this one. Try “Change” with other words."
PICKS = {"type": "object", "properties": {"picks": {"type": "array", "items": {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "choice": {"type": "integer", "description": "the number of the best recording, or "
                   "0 when none of them would sound right"},
        "pitch": {"type": "number", "description": "1.0 normally; for a character's own noise "
                  "made by a person: how much to raise it so it suits the character (about "
                  "1.5 to 1.8 for a small cartoon animal)"},
    },
    "required": ["id", "choice", "pitch"], "additionalProperties": False}}},
    "required": ["picks"], "additionalProperties": False}


def _library_words(c):
    """The words to look the sound up by (a character sound: what is heard, not who)."""
    desc = c.get("sound_prompt", "")
    if c["kind"] == "voice" and ":" in desc:
        desc = desc.split(":", 1)[1]
    return " ".join([c.get("what", ""), c.get("search_words", ""), c.get("feeling", ""), desc])


def pick_library(st, cues, progress=None, cancel=None):
    """{cue id: (library entry, pitch)}: for each sound, the free recording that fits it
    best, chosen by the AI from the closest names (or the closest name without an AI)."""
    import ss_library as L
    from concurrent.futures import ThreadPoolExecutor
    import threading
    lists = {}
    for c in cues:
        found = L.candidates(_library_words(c), n=12, long=c["kind"] in BEDS)
        if found:
            lists[c["id"]] = found
    out = {}
    for c in cues:                                # without an AI: the closest name
        if c["id"] in lists:
            e = lists[c["id"]][0]
            human = e["pack"] == "human_elements" or "Human" in e["name"]
            out[c["id"]] = (e, 1.6 if c["kind"] == "voice" and human else 1.0)
    try:
        import ss_claude as C
        if not C.provider():
            return out
    except Exception:
        return out
    todo = [c for c in cues if c["id"] in lists]
    groups = [todo[i:i + 20] for i in range(0, len(todo), 20)]
    cartoon = bool(st.get("cartoon") or st.get("movie_type") == "cartoon")
    lock, done = threading.Lock(), [0]

    def one(grp):
        if cancel and cancel():
            return
        parts = []
        for c in grp:
            names = "\n".join(f"    {k + 1}. {L.title(e)}  [{e['pack'].replace('_', ' ')}]"
                              for k, e in enumerate(lists[c["id"]]))
            parts.append(f"SOUND {c['id']} ({c['kind']}, about {c['end'] - c['start']:.1f} s): "
                         f"{c['what']}. {_library_words(c)[:260]}\n{names}")
        prompt = (f"Movie: \"{st.get('seq_name', '')}\". Each planned sound below has a list of "
                  "real recorded sound effects from a free library (their names describe them). "
                  "Choose the recording that would sound right placed at that moment, or 0 when "
                  "none of them would: a wrong sound is worse than none."
                  + (" This is a silent slapstick cartoon: classic cartoon sounds (squeaks, "
                     "slide whistles, boings, woodblocks) are often the best choice."
                     if cartoon else "")
                  + "\nA character's own noise (kind \"voice\") must never be talking or words: "
                  "choose a wordless gasp, sniff, grunt, giggle, sigh, squeak or animal noise. "
                  "When it is a person's noise and the character is small (a squirrel, a mouse, "
                  "a bird), give pitch about 1.5 to 1.8 so it sounds like the character; "
                  "otherwise pitch is 1.0.\n\n" + "\n\n".join(parts))
        try:
            res = C.ask(prompt, PICKS, system="You are a sound designer choosing library "
                        "sound effects for a family cartoon. Answer for every sound id.",
                        timeout=600)
        except Exception as ex:
            log("free sounds: choosing skipped for", len(grp), "sounds:", ex)
            res = {}
        with lock:
            for p in res.get("picks", []):
                cid = str(p.get("id", "")).strip()
                if cid not in lists:
                    continue
                k = int(p.get("choice") or 0)
                if k <= 0:
                    out.pop(cid, None)
                elif k <= len(lists[cid]):
                    try:
                        pitch = float(p.get("pitch") or 1.0)
                    except (TypeError, ValueError):
                        pitch = 1.0
                    out[cid] = (lists[cid][k - 1], max(1.0, min(2.0, pitch)))
            done[0] += 1
            _say(progress, done[0] / max(1, len(groups)),
                 f"{C.ai_name()} is choosing free sounds ({done[0]} of {len(groups)})…")
    with ThreadPoolExecutor(max_workers=3) as ex:
        list(ex.map(one, groups))
    return out


def make_free(st, settings, progress=None, cancel=None):
    """Make every sound that isn't made yet from free recordings (Adobe's free sound effects
    library: no account, no credit). Shots that were to be made by watching the picture go
    back to their own planned sounds, each placed on its moment. Music has no free source:
    it keeps its Suno wording."""
    import ss_library as L
    cues = st["cues"]
    holes = [c for c in cues if c["kind"] == "shot" and not c.get("file")]
    if holes and st.get("planned_effects"):
        spans = [(c["start"], c["end"]) for c in holes]
        top = max([int(c["id"][1:]) for c in cues if c["id"][1:].isdigit()] or [0])
        add = []
        for e in st["planned_effects"]:
            if e.get("keep", True) and any(a - 0.05 <= e["start"] < b for a, b in spans):
                top += 1
                add.append(dict(e, id=f"c{top:03d}", keep=True, source="", file="",
                                place_at=e["start"], note=""))
        cues = [c for c in cues if not (c["kind"] == "shot" and not c.get("file"))] + add
        st["cues"] = cues = sorted(cues, key=lambda c: (c["start"], c["end"]))
    todo = [c for c in cues if c.get("keep", True) and not c.get("file") and c["kind"] != "music"]
    for c in cues:
        if c["kind"] == "music" and not c.get("file"):
            c["source"], c["note"] = "adobe", FREE_MUSIC
    if not todo:
        save(st)
        return st
    _say(progress, 0.02, "Opening the free sound library…")
    L.index()
    chosen = pick_library(st, todo, lambda f, m: _say(progress, 0.05 + 0.35 * f, m), cancel)
    if cancel and cancel():
        raise StoryError("Stopped.")
    wanted = {e["name"]: e for e, _ in chosen.values()}
    got = L.fetch_many(list(wanted.values()),
                       lambda f, m: _say(progress, 0.4 + 0.45 * f, m)) if wanted else {}
    if wanted and not got:
        raise StoryError("StoryStudio couldn't reach the free sound library. Check the internet "
                         "and try again.")
    sounds = sounds_dir(st, fresh=not any(c.get("file") for c in cues))
    sounds.mkdir(parents=True, exist_ok=True)
    motion, mfps = M.motion_curve(st["picture"])
    made = 0
    for i, c in enumerate(todo):
        if cancel and cancel():
            raise StoryError("Stopped.")
        _say(progress, 0.85 + 0.15 * i / max(1, len(todo)), "Lining up and levelling sounds…")
        e, pitch = chosen.get(c["id"], (None, 1.0))
        path = got.get(e["name"]) if e else None
        c.pop("match", None)
        if not path:
            c.update(source="adobe", file="", note=FREE_NONE)
            continue
        c.update(source="library", note="", credit=L.CREDIT, library_name=L.title(e))
        c["_fs"] = path
        if pitch > 1.05:
            c["pitch"] = round(pitch, 2)
        else:
            c.pop("pitch", None)
        try:
            _shape(st, c, sounds, motion, mfps)
            made += bool(c.get("file"))
        except Exception:
            log_error(f"free sound {c['id']}")
            c.update(source="adobe", file="", note="Something went wrong with this one.")
        c.pop("_fs", None)
    left = sum(1 for c in cues if c.get("keep", True) and not c.get("file"))
    st.pop("fal_out", None)
    st["notice"] = (f"{made} sounds were made free, from real recordings in Adobe's free sound "
                    "library. They're placed on the right moments but they don't watch the "
                    "picture the way Fal does, so give them a listen."
                    + (f" {left} still aren't made (music, or nothing in the library fit)."
                       if left else ""))
    st["stage"] = "sounds"
    save(st)
    log("free sounds:", made, "made from the library;", left, "not made")
    _say(progress, 1.0, "All sounds are ready to review.")
    return st


def _pitched(a, factor):
    """Higher and quicker, like a smaller creature (a person's gasp becomes a squirrel's)."""
    if factor <= 1.0 or len(a) < 4:
        return a
    n = max(2, int(len(a) / factor))
    x = np.linspace(0, len(a) - 1, n)
    idx = np.arange(len(a))
    return np.stack([np.interp(x, idx, a[:, ch]) for ch in range(a.shape[1])],
                    axis=1).astype(np.float32)


def _keep_made_run(st):
    """Before a new plan replaces a run whose sounds were made (and maybe paid for), keep a
    copy of it beside it, so it can always be brought back."""
    f = Path(st["work"], "state.json")
    try:
        old = json.loads(f.read_text(encoding="utf-8-sig"))
        if old.get("making") or any(c.get("file") for c in old.get("cues", [])):
            shutil.copyfile(f, f.with_name(time.strftime("state_sounds_%Y-%m-%d_%H%M.json")))
    except (OSError, ValueError):
        pass


HOLIDAY_SOUNDS = re.compile(r"\b(glockenspiel|celesta|celeste|sleigh ?bells?|jingle ?bells?|"
                            r"jingles?|chimes?|tubular bells|church bells?|bells?|choir|choral|"
                            r"carol(?:ing)?|festive|christmas|holiday|church organ|organ)\b", re.I)


def no_holiday(c):
    """Music never sounds like a Christmas carol (her rule: no holiday feel): bell-like
    instruments come out of music prompts, and Suno is told so."""
    for k in ("sound_prompt", "suno_prompt", "adobe_prompt"):
        t = c.get(k) or ""
        if not t:
            continue
        w = HOLIDAY_SOUNDS.pattern
        t = re.sub(r",?\s*no bells, no chimes, not festive", "", t)
        t = re.sub(r"\b(?:no|not|without)\s+" + w, "", t, flags=re.I)
        t = re.sub(r"\bwith\s+(?:an?\s+)?" + w + r"\s*(?:,|\band\b)?\s*", "with ", t,
                   flags=re.I)
        t = re.sub(r"(?:\s*,|\s+and)?\s*(?:\b(?:an?|light|soft|gentle)\s+)?" + w, "", t,
                   flags=re.I)
        t = re.sub(r"\s+([,.])", r"\1", t)
        t = re.sub(r",\s*(?:,\s*)+", ", ", t)
        t = re.sub(r"\b(?:and|with)\s*(?=[,.]|$)", "", t)
        t = re.sub(r"\s+([,.])", r"\1", t)
        t = re.sub(r"\s{2,}", " ", t).strip(" ,")
        if k == "suno_prompt" and "no bells" not in t:
            t += ", no bells, no chimes, not festive"
        c[k] = t
    return c


def tidy_cues(cues, dur, cuts):
    out = []
    for c in cues:
        if c.get("kind") == "music":
            no_holiday(c)
        s, e = max(0.0, float(c["start"])), min(dur, float(c["end"]))
        if e - s < 0.15:
            continue
        if c["kind"] in BEDS:
            s, e = _snap(s, cuts, 1.5), _snap(e, cuts, 1.5)
            if e - s < 2.0:
                continue
        c.update(start=round(s, 3), end=round(e, 3))
        out.append(c)
    # merge back-to-back ambience of the same place
    out.sort(key=lambda c: (c["start"], c["end"]))
    merged = []
    for c in out:
        prev = next((m for m in reversed(merged) if m["kind"] == c["kind"]), None)
        if c["kind"] in BEDS and prev and \
                prev["sound_prompt"].lower() == c["sound_prompt"].lower() and \
                c["start"] - prev["end"] < 1.0:
            prev["end"] = max(prev["end"], c["end"])
            continue
        merged.append(c)
    for i, c in enumerate(merged):
        c.update(id=f"c{i + 1:03d}", keep=not c.get("not_seen"), source="", file="",
                 place_at=c["start"], note=NOT_SEEN if c.get("not_seen") else "")
    return merged


LOOK_MIN = 0.6          # shots shorter than this (seconds) aren't looked at closely
LOOK_STEP = 0.15        # seconds between close-up stills (longer shots get fewer per second)
NOT_SEEN = ("The close look didn't find this on screen, so it's switched off. Tick it if you "
            "want it anyway.")


def close_look(st, cues, story, settings, cancel=None, progress=None):
    """Sharp stills of every shot a few tenths of a second apart; the AI times each planned
    sound to the exact moment, corrects what it is, switches off ones that don't happen,
    and adds sounds of visible actions that were missed. Changes cues in place (and appends
    the missed ones); returns a short plain note for the user."""
    import ss_claude as C
    from concurrent.futures import ThreadPoolExecutor
    work = Path(st["work"])
    shots = [s for s in st.get("shots") or [] if s.get("name") != "black" and
             s["end"] - s["start"] >= LOOK_MIN]
    if not shots or not st.get("picture"):
        return ""
    effects = [c for c in cues if c["kind"] not in BEDS]
    for k, c in enumerate(effects):
        c["look_id"] = f"s{k + 1}"

    def stills(i):
        s = shots[i]
        a, b = float(s["start"]), float(s["end"])
        n = int(max(8, min(32, round((b - a) / LOOK_STEP))))
        try:
            frames = M.burst(st["picture"], a, b, n, work, f"shot{i:03d}")
        except Exception:
            log_error("close-look stills")
            return None
        if not frames:
            return None
        sheets = M.contact_sheets(frames, work / "close", per_sheet=16, cols=4,
                                  label=f"shot{i:03d}_", fmt=lambda t: f"{t:.2f}s")
        mine = [dict(id=c["look_id"], start=c["start"], end=c["end"], kind=c["kind"],
                     what=c["what"], sound_prompt=c["sound_prompt"])
                for c in effects if a <= c["start"] < b]
        return {"start": a, "end": b, "name": s.get("name") or "", "n": len(frames),
                "sheets": sheets, "sounds": mine}
    _say(progress, 0.0, "Taking close-up pictures of every shot…")
    with ThreadPoolExecutor(max_workers=4) as ex:
        jobs = [j for j in ex.map(stills, range(len(shots))) if j]
    if not jobs or (cancel and cancel()):
        return ""
    res = C.close_look(jobs, st["seq_name"], story, st.get("look", ""),
                       settings.get("busy", "normal"), progress, cancel)
    moved = fixed = unseen = 0
    by_id = {c["look_id"]: c for c in effects}
    span = {c["id"]: (j["start"], j["end"]) for j in jobs for c in j["sounds"]}
    for i, a in res["sounds"].items():
        c = by_id.get(i)
        if not c:
            continue
        lo, hi = a.get("lo", span[i][0]), a.get("hi", span[i][1])
        try:
            new, new_end = float(a["start"]), float(a["end"])
        except (TypeError, ValueError, KeyError):
            continue
        if lo - 0.3 <= new <= hi and abs(new - c["start"]) <= 2.5:
            d = new - c["start"]
            if not new + 0.15 <= new_end <= max(hi, c["end"] + d) + 3:
                new_end = c["end"] + d
            if abs(d) >= 0.05:
                moved += 1
            c["start"], c["end"] = round(new, 3), round(max(new + 0.15, new_end), 3)
            c["timed_by_look"] = True
        w = (a.get("what") or "").strip()
        if a.get("seen") != "not there" and w and w.lower() != c["what"].strip().lower() and \
                (a.get("sound_prompt") or "").strip():
            c.update(what=w, sound_prompt=a["sound_prompt"].strip(),
                     search_words=(a.get("search_words") or c.get("search_words", "")).strip(),
                     adobe_prompt=(a.get("adobe_prompt") or c.get("adobe_prompt", "")).strip())
            fixed += 1
        if a.get("seen") == "not there" and not c.get("added_by_check"):
            c["not_seen"] = True
            unseen += 1
    for c in effects:
        c.pop("look_id", None)
    missed = res["missed"]
    for c in missed:
        c.setdefault("suno_prompt", "")
    cues.extend(missed)
    log("close look:", len(jobs), "shots;", moved, "moved,", fixed, "corrected,", unseen,
        "not seen,", len(missed), "added")
    if not res["sounds"] and not missed:
        return ""
    bits = [f"{moved} sounds moved to the exact moment"]
    if fixed:
        bits.append(f"{fixed} described better")
    if missed:
        bits.append(f"{len(missed)} more found")
    if unseen:
        bits.append(f"{unseen} not seen on screen (switched off)")
    return f"{C.ai_name()} took a close look at {len(jobs)} shots: " + ", ".join(bits) + "."


# wordless reactions: a laugh or a sigh IS a voice, so only words are kept out of them
REACT_WORDS = ("laugh", "giggle", "chuckle", "sigh", "gasp", "snort", "sniffle", "clears his",
               "clears her", "throat", "groan", "murmur of", "hmm")


def is_reaction(c):
    t = f"{c.get('what', '')} {c.get('sound_prompt', '')}".lower()
    return any(w in t for w in REACT_WORDS)


def _snap(t, cuts, reach):
    near = [x for x in cuts if abs(x - t) <= reach]
    return min(near, key=lambda x: abs(x - t)) if near else t


# ---------------------------------------------------------------------------
# 3. make the sounds
# ---------------------------------------------------------------------------
NOT_RIGHT = ("The sound AI couldn't make this one sound right, so it's switched off. Play it "
             "to check, or use “Try a different one”.")


def _seed(c):
    return int(hashlib.md5((c["sound_prompt"] + c.get("seed_salt", "")).encode())
               .hexdigest()[:6], 16)


def sounds_dir(st, fresh=False):
    """Where this run's sound files go: normally "sounds" (a new run replaces the last run's
    files). But while Premiere has an earlier StoryStudio copy of this project open (it
    leaves a .prlock file beside it), that copy is still playing those files, so a new run
    gets its own folder inside "sounds" instead of changing them underneath it."""
    od = out_dir(st)
    if not fresh:
        return Path(st.get("sounds_dir") or od / "sounds")
    d = od / "sounds"
    proj = Path(st["project"])
    base = re.sub(r" \([^()]*\)$", "", proj.stem)
    try:
        in_use = any(f.name.startswith(base + " (") for f in proj.parent.glob("*.prlock"))
    except OSError:
        in_use = False
    if d.exists() and any(d.glob("*.wav")):     # never over an earlier run's (paid) files
        d = d / time.strftime("run %Y-%m-%d %H%M%S")
    st["sounds_dir"] = str(d)
    return d


# what a run was asked for, so it can be carried on in the same way (never the keys)
RUN_CHOICES = ("best_of", "use_local", "use_freesound", "sound_source", "fal_limit", "add_music",
               "busy", "straight", "astra", "astra_strict", "only_shots")


def cut_off(work):
    """A run in this work folder that a crash or a power cut stopped: {made, total, at}, or
    None. Its made sounds are safe; make_sounds(resume=True) carries on."""
    try:
        m = load(work, "cues").get("making")
    except (OSError, ValueError):
        return None
    if not m:
        return None
    kept = ss_safe.Kept(work)
    total = int(kept.about().get("total") or m.get("total") or 0)
    return {"made": min(kept.made(), total) if total else kept.made(), "total": total,
            "at": m.get("at"), "all": m.get("ids") is None}


def make_sounds(st, settings, progress=None, cancel=None, ids=None, resume=False):
    """Makes the planned sounds (ids: only these). Each one is kept safe the moment it is made
    (ss_safe). resume: carry on with the run that was cut off (st["making"])."""
    had = {}
    try:
        return _make_sounds(st, settings, progress, cancel, ids, resume, had)
    except Exception:                            # cut short: a sound you had stays in the list
        for c in st["cues"]:
            if c["id"] in had and not c.get("file"):
                c["file"], c["source"], c["place_at"] = had[c["id"]]
        save(st)
        raise


def _make_sounds(st, settings, progress, cancel, ids, resume, had):
    cut = (st.get("making") or {}) if resume or ids is not None else {}
    if resume and cut:
        ids = cut.get("ids")
        settings = dict(settings, **(cut.get("choices") or {}))
        if not cut.get("fal"):                   # it was made on this PC, for free: a Fal key
            settings["sound_source"] = "pc"      # added since is never used without asking
    # a smaller job while a cut-off run is still waiting leaves that one as it is
    beside = bool(cut) and not resume and ids is not None and \
        (cut.get("ids") is None or not set(cut["ids"]) <= set(ids))
    work = Path(st["work"])
    gen = work / "generated"
    gen.mkdir(exist_ok=True)
    sounds = sounds_dir(st, fresh=True)      # a remake gets its own new file, always: other
                                             # projects keep playing the sound they had
    sounds.mkdir(parents=True, exist_ok=True)
    cues = [c for c in st["cues"] if ids is None or c["id"] in ids]
    if resume and cut:                           # (made by hand since the crash: stays)
        old = {k: v[0] for k, v in (cut.get("had") or {}).items() if v}
        cues = [c for c in cues if not c.get("file") or c["file"] == old.get(c["id"]) or
                not Path(c["file"]).exists()]
        for c in cues:                           # (switched off as wrong: this is the new one)
            if (c.get("note") or "").startswith(NOT_FIT):
                c["keep"], c["note"] = True, ""
    use_pc = settings.get("use_local", True) and S.local_ready()
    fs_key = settings.get("freesound_key", "").strip() if settings.get("use_freesound") else ""
    # Fal (the storyteller's own account) makes every sound when its key is in Settings:
    # effects by watching the clip, so they land in step; backgrounds from a description
    fal_key = uses_fal(settings)
    use_fal = bool(fal_key)
    make_here = use_pc or use_fal
    if not make_here and not fs_key:
        for c in cues:
            c.update(source="adobe", file="")
        save(st)
        return st
    src = "fal" if use_fal else "pc"
    spent = [0.0]
    halt = []                                # Stop was pressed, or Fal refused to go on: what
    #                                          was made (and paid for) is still finished and
    #                                          saved, and then the run ends with this message

    kept = ss_safe.Kept(work)

    def through(jobs, make):
        """make(jobs still to make, each, their keys) for what isn't kept from before a crash.
        Returns ({index: error}, what the kept ones had cost, whatever else make gave)."""
        keys = [kept.key(j) for j in jobs]
        back = {i: cost for i, j in enumerate(jobs)
                if (cost := kept.give_back(keys[i], j)) is not None}
        todo = [i for i in range(len(jobs)) if i not in back]
        if back:
            log("carrying on:", len(back), "sounds were already made,", len(todo), "to go")
        if not todo:
            return {}, back, None
        errs, more = make([jobs[i] for i in todo],
                          lambda k, cost: kept.keep(keys[todo[k]], jobs[todo[k]], cost),
                          [keys[i] for i in todo], bool(back))
        return {todo[k]: e for k, e in errs.items()}, back, more

    def run_ai(jobs, prog=None):
        def fal(js, each, keys, some):
            import ss_fal
            try:
                errs, used = ss_fal.run_jobs(js, fal_key, prog, cancel, each=each,
                                             ticket=lambda k, part: kept.ticket(keys[k], part))
            except ss_safe.Later:
                raise
            except StoryError as ex:
                made = [(j, f) for j in js for f in j["cands"] if Path(f).exists()]
                if not made and not some:
                    raise
                halt.append(ex)
                spent[0] += sum(j["duration"] * ss_fal.PRICE[
                    ss_fal.SFX_SHOT if j.get("shot") else ss_fal.SFX_VIDEO if j.get("video")
                    else ss_fal.SFX_TEXT] for j, _ in made)
                return {i: "not made yet" for i, j in enumerate(js)
                        if not Path(j["cands"][0]).exists()}, None
            spent[0] += used["cost"]
            if used.get("credit_out"):
                st["fal_out"] = True
            return errs, None
        def here(js, each, keys, some):
            try:
                return S.run_local(js, prog, cancel, each=each), None
            except StoryError as ex:             # Stop: the ones that are finished are used
                if not some and not kept.used & set(keys):
                    raise
                halt.append(ex)
                return {i: "not made yet" for i, k in enumerate(keys) if k not in kept.used}, None
        errs, back, _ = through(jobs, fal if use_fal else here)
        spent[0] += sum(back.values())
        return errs

    if resume and cut:
        pass                                 # planned, and within the limit, before the crash
    elif use_fal and ids is None:            # Fal: one sound per shot, made by watching it
        cues = st["cues"] = shot_cues(st)
        within_limit(st, settings)
    elif ids is not None:                    # "make the missing": the user chose to spend it
        for c in cues:
            c.pop("over_limit", None)
    motion, mfps = M.motion_curve(st["picture"])
    takes = 2 if use_fal else (max(1, int(settings.get("best_of", 3))) if use_pc else 1)
    shot_takes = 2 if int(settings.get("best_of", 3)) > 1 else 1
    hf_key = (settings.get("hf_key") or "").strip() if use_pc and not use_fal else ""
    if ids is None and not (resume and cut):
        st["fal_cost"] = 0.0
        st.pop("astra", None)
    if use_fal:
        st.pop("fal_out", None)
    # from here on a crash loses nothing: what is asked for is written down first, with the
    # sounds it is to replace
    if resume and cut:
        had.update({k: v for k, v in (cut.get("had") or {}).items() if v and v[0] and
                    Path(v[0]).exists() and any(c["id"] == k for c in cues)})
    had.update({c["id"]: (c.get("file"), c.get("source"), c.get("place_at")) for c in cues
                if ids is not None and c.get("file") and Path(c["file"]).exists()})
    if beside:
        kept.dir.mkdir(parents=True, exist_ok=True)
    else:
        if not (resume and cut):
            total = sum(1 for c in cues if not (c.get("over_limit") and c["kind"] == "shot"))
            st["making"] = {"ids": sorted(ids) if ids is not None else None, "total": total,
                            "at": time.time(), "fal": use_fal,
                            "choices": {k: settings[k] for k in RUN_CHOICES if k in settings}}
            kept.start(bool(cut), total=total, step="")
        st["making"]["had"] = dict(had)
        save(st)
    # the computer went down while the PC judge compared versions: it isn't tried again
    no_pick = bool(cut) and kept.about().get("step") == "pick"

    def step(name):
        if not beside:                           # (a smaller job leaves the other run's note)
            kept.note(step=name)

    def done():
        """The run's sounds are in the story's folder and saved: nothing left to carry on."""
        if not beside:
            st.pop("making", None)
        for c in cues:
            if c.get("file") and Path(c["file"]).exists():
                ss_safe.flush(c["file"])
        save(st)
        kept.close(everything=not beside)
    # plan where each sound comes from
    pc_cues, sao_cues = [], []
    for c in cues:
        why_off = c.get("note", "") if not c.get("keep", True) else ""
        if why_off == NOT_RIGHT or why_off.startswith(NOT_FIT):                     # it is about to be made again
            why_off = ""
        c["file"], c["source"], c["note"] = "", "", why_off
        c.pop("text_only", None)
        c.pop("match", None)
        c.pop("astra", None)
        length = c["end"] - c["start"]
        if c["kind"] == "shot":
            if not use_fal:                                # shots are made by Fal only
                c["source"], c["note"] = "adobe", "Add your Fal key in Settings to make this."
                continue
            if c.get("over_limit"):
                c["source"], c["note"] = "adobe", OVER_LIMIT
                continue
            c["source"] = "fal"
            L = c["end"] - c["start"]
            clip = M.cut_clip(st["picture"], c["start"], L, gen / f"{c['id']}_shot.mp4")
            j = _job(c, gen, str(clip), 0, L, c["start"], takes=shot_takes)
            j["shot"] = True
            pc_cues.append((c, [j]))
        elif c["kind"] == "voice" and use_fal:             # a character's voice: made from
            c["source"] = "fal"                            # its description, not the picture
            pc_cues.append((c, [_job(c, gen, None, 0, max(0.6, min(6.0, length + 0.3)),
                                     takes=takes)]))
        elif c.get("no_picture") and use_fal:              # nothing to watch there: made
            import ss_fal                                  # from its description
            c["source"] = "fal"
            pc_cues.append((c, [_job(c, gen, None, 0,
                                     max(0.6, min(ss_fal.TEXT_MAX, length + 0.3)),
                                     takes=takes)]))
        elif c["kind"] in BEDS:
            if use_fal:                                    # one smooth loop, from its words
                c["source"] = "fal"
                pc_cues.append((c, _bed_jobs(c, gen, length, takes, fal=True)))
            elif hf_key:                                   # long natural backgrounds
                c["source"] = "pc"
                sao_cues.append((c, [_job(c, gen, None, 0, min(S.SAO_MAX, max(8, length)),
                                          takes=takes)]))
            elif fs_key:
                c["source"] = "freesound"
            elif use_pc:
                c["source"] = "pc"
                pc_cues.append((c, _bed_jobs(c, gen, length, takes)))
        elif make_here:
            c["source"] = src
            jobs, t, k = [], max(0.0, c["start"] - 0.3), 0
            end = min(st["duration"], c["end"] + 0.4)
            while t < end - 0.2 and k < 6:                # long actions: several pieces
                L = min(S.MAX_GEN, max(1.0, end - t))
                clip = M.cut_clip(st["picture"], t, L, gen / f"{c['id']}_{k}.mp4")
                jobs.append(_job(c, gen, str(clip), k, L, t, takes=takes))
                t += L
                k += 1
            pc_cues.append((c, jobs))
        else:
            c["source"] = "freesound"

    # backgrounds with Stable Audio first; if it can't run, they go to the other AI
    flat_sao = [j for _, js in sao_cues for j in js]
    if flat_sao:
        errs, _, problem = through(flat_sao, lambda js, each, keys, some: S.run_sao(
            js, hf_key, lambda f, m: _say(progress, 0.03 + 0.2 * f, m), cancel, each=each))
        if problem:
            st["notice"] = problem
        bad = {flat_sao[i]["out"] for i in errs}
        for c, js in sao_cues:
            if any(j["out"] in bad for j in js):           # fall back to the video AI
                pc_cues.append((c, _bed_jobs(c, gen, c["end"] - c["start"], takes)))
            else:
                c["_jobs"] = js
                c["engine"] = "stable audio"
    # run the PC jobs in one go (the model loads once)
    flat = [j for _, js in pc_cues for j in js]
    if flat:
        try:
            errs = run_ai(flat, lambda f, m: _say(progress, 0.23 + 0.37 * f, m))
        except ss_safe.Later:
            raise
        except StoryError:                    # nothing was made: the sounds you had stay
            for c in cues:
                if c["id"] in had:
                    c["file"], c["source"], c["place_at"] = had[c["id"]]
            done()
            raise
        bad = {flat[i]["out"] for i in errs}
        for c, js in pc_cues:
            ok = [j for j in js if j["out"] not in bad]
            if not ok or (c["kind"] not in BEDS and len(ok) < len(js)):
                c["source"] = "freesound" if fs_key and not use_fal else "adobe"
                c["note"] = ("Not made: your Fal account ran out of credit."
                             if st.get("fal_out") else "Not made yet." if halt
                             else "Fal couldn't make this one."
                             if use_fal else "The PC sound AI couldn't make this one.")
            else:
                c["_jobs"] = ok                       # a background can do without a piece
                c["engine"] = "fal" if use_fal else "mmaudio"
    # Astra (ChatGPT's hearing model) hears every version beside its picture: it picks the
    # better one, has wrong ones made again, and switches off what still doesn't fit
    many = ids is None or len(ids) > 1 or bool(settings.get("astra_strict"))
    seen = astra_check(st, settings, [c for c, _ in pc_cues + sao_cues if c.get("_jobs")], gen,
                       run_ai if use_fal else None, spent, 2 if many else 1, halt, kept.judge,
                       lambda f, m: _say(progress, 0.6 + 0.27 * f, m), cancel)
    # without it: a judge AI on this PC keeps the take that best matches the description
    groups = [{"prompt": c["sound_prompt"], "cands": j["cands"], "out": j["out"],
               "bed": c["kind"] in BEDS}
              for c, js in pc_cues + sao_cues if c.get("_jobs") and c["id"] not in seen
              for j in c["_jobs"] if len(j.get("cands") or []) > 1]
    static, best = {}, {}
    if groups and no_pick:
        st["notice"] = ("The computer stopped while StoryStudio was choosing between versions, so "
                        f"this time it took the first version of {len(groups)} "
                        f"sound{'s' if len(groups) != 1 else ''} without comparing. Play them to "
                        "check.")
    elif groups and not halt:
        step("pick")
        try:
            static = S.run_pick(groups, lambda f, m: _say(progress, 0.78 + 0.07 * f, m), cancel,
                                scores=best)
        except StoryError as ex:
            halt.append(ex)
        step("")
    # How well each effect matches its description (the judge's score). Effects are never
    # made again from the words alone: without the picture they lose their sync. One that
    # sounds nothing like it is switched off instead, and the list marks the unsure ones.
    # A shot's sound holds many sounds at once, so its score is only kept for the list.
    for c, js in pc_cues:
        if c["kind"] in BEDS or not c.get("_jobs") or c["id"] in seen:
            continue
        got = [best.get(j["out"]) for j in c["_jobs"]]
        if got and all(g is not None for g in got):
            c["match"] = round(float(np.mean(got)), 3)
            if c["kind"] != "shot" and c["match"] < S.DROP_BELOW:
                c["keep"], c["note"] = False, NOT_RIGHT
    # background pieces that came out as static are left out (no background beats hash);
    # a background with no good piece left gets one more try with fresh pieces
    retry = []
    for c, js in pc_cues + sao_cues:
        if c["kind"] in BEDS and c.get("_jobs"):
            good = [j for j in c["_jobs"] if static.get(j["out"], 0.0) <= 0.3]
            if good:
                c["_jobs"] = good
            else:
                c.pop("_jobs", None)
                retry.append(c)
    if retry and make_here:
        _say(progress, 0.86, f"Remaking {len(retry)} background(s) that came out as static…")
        again = [(c, _bed_jobs(c, gen, c["end"] - c["start"], takes, first=20, fal=use_fal))
                 for c in retry]
        flat2 = [j for _, js in again for j in js]
        try:
            errs2 = run_ai(flat2)
        except ss_safe.Later:
            raise
        except StoryError as ex:
            halt.append(ex)
            errs2 = range(len(flat2))
        bad2 = {flat2[i]["out"] for i in errs2}
        groups2 = [{"prompt": c["sound_prompt"], "cands": j["cands"], "out": j["out"],
                    "bed": True} for c, js in again for j in js
                   if j["out"] not in bad2 and len(j["cands"]) > 1]
        static2 = {}
        if groups2 and not halt and not no_pick:
            step("pick")
            try:
                static2 = S.run_pick(groups2, None, cancel)
            except StoryError as ex:
                halt.append(ex)
            step("")
        for c, js in again:
            for j in js:
                if j["out"] not in bad2 and (len(j["cands"]) == 1 or halt or no_pick) and \
                        not Path(j["out"]).exists() and Path(j["cands"][0]).exists():
                    shutil.copyfile(j["cands"][0], j["out"])
            good = [j for j in js if j["out"] not in bad2 and Path(j["out"]).exists()
                    and static2.get(j["out"], 0.0) <= 0.3]
            if good:
                c["_jobs"], c["engine"] = good, ("fal" if use_fal else "mmaudio")
    for c in retry:
        if not c.get("_jobs"):
            c["source"], c["note"] = "adobe", ("Came out sounding like static, so it was left "
                                               "out. Try the Adobe wording if you want it.")
    for c, js in pc_cues + sao_cues:                     # single-take jobs
        for j in c.get("_jobs") or []:
            if (len(j.get("cands") or []) == 1 or
                    ((halt or no_pick) and j.get("cands"))) and \
                    not Path(j["out"]).exists() and Path(j["cands"][0]).exists():
                shutil.copyfile(j["cands"][0], j["out"])
    # Freesound
    used = set()
    fs_cues = [c for c in cues if c["source"] == "freesound"] if not halt else []
    for i, c in enumerate(fs_cues):
        _say(progress, 0.8 + 0.1 * i / max(1, len(fs_cues)),
             f"Finding real recordings on Freesound: {i + 1} of {len(fs_cues)}")
        length = c["end"] - c["start"]
        amb = c["kind"] in BEDS
        hit = S.freesound_search(fs_key, c["search_words"], 10.0 if amb else 0.2,
                                 600.0 if amb else max(3.0, length * 2 + 2), used)
        if not hit and " " in c["search_words"]:
            hit = S.freesound_search(fs_key, " ".join(c["search_words"].split()[:2]),
                                     8.0 if amb else 0.2, 600.0 if amb else 30.0, used)
        if not hit:
            c["source"], c["note"] = "adobe", "No matching recording on Freesound."
            continue
        used.add(hit["id"])
        try:
            p, credit = S.freesound_get(hit, gen / f"{c['id']}_fs.mp3")
            c["_fs"], c["credit"] = str(p), credit
        except Exception:
            log_error("freesound get")
            c["source"], c["note"] = "adobe", "Couldn't download from Freesound."

    # shape, line up, level and save every sound
    for i, c in enumerate(cues):
        _say(progress, 0.9 + 0.1 * i / max(1, len(cues)), "Lining up and levelling sounds…")
        try:
            _shape(st, c, sounds, motion, mfps)
        except Exception:
            log_error(f"shape {c['id']}")
            c["source"], c["file"], c["note"] = "adobe", "", "Something went wrong with this one."
        c.pop("_jobs", None)
        c.pop("_fs", None)
        if not c.get("file") and c["id"] in had:  # the new one failed: the old one stays
            c["file"], c["source"], c["place_at"] = had[c["id"]]
            c["note"] = "A new version couldn't be made this time, so the one you had is kept."
        elif c.get("file") and c["id"] in had and c["file"] != had[c["id"]][0]:
            c["was"] = [*(c.get("was") or []), had[c["id"]][0]][-6:]    # what this one replaces
    st["stage"] = "sounds"
    if use_fal:
        st["fal_cost"] = round(float(st.get("fal_cost") or 0.0) + spent[0], 2)
    if st.get("fal_out"):
        left = sum(1 for c in st["cues"] if c.get("keep", True) and not c.get("file"))
        st["notice"] = ("Your Fal account ran out of credit, so " + (
            f"{left} sounds weren't made. " if left else "some sounds weren't made. ") +
            "You can make them now for free (press “Use free sound effects”), or add credit "
            "at fal.ai (Dashboard, then Billing) and press “Make the missing”.")
    done()
    if halt:
        log("sounds stopped early, what was made is kept:", halt[0])
        raise halt[0]
    _say(progress, 1.0, "All sounds are ready to review.")
    return st


NOT_FIT = "Astra heard this one and it doesn't fit, so it is switched off"


def _described(c):
    """What a sound should be, in words, for the judge."""
    what = "; ".join(c.get("includes") or []) or c["what"]
    return what + (" (a character's wordless sound: never words)" if c["kind"] == "voice" else "")


def _limit(settings):
    """The most a story may cost on Fal ($), or 0 for no limit."""
    try:
        return max(0.0, float(settings.get("fal_limit") or 0))
    except (TypeError, ValueError):
        return 0.0


def _make_cost(c):
    """About what making one sound again costs on Fal, two versions ($)."""
    import ss_fal
    return (c["end"] - c["start"]) * 2 * ss_fal.PRICE[
        ss_fal.SFX_SHOT if c["kind"] == "shot" else ss_fal.SFX_TEXT]


def astra_check(st, settings, cues, gen, run_ai, spent, asked, halt, judge, progress=None,
                cancel=None):
    """Astra hears every version of these sounds beside the picture. The better version is
    kept; a wrong sound is made again (run_ai: Fal, within the spending limit) from Astra's
    own description, and heard again; one that is still wrong is switched off. Fills
    c["astra"] and st["astra"]; returns the ids it judged. asked: how many sounds this run was
    for (one sound the user asked for by hand is never switched off)."""
    import ss_listen as L
    cues = [c for c in cues if len(c["_jobs"]) == 1 and c["kind"] != "music"]
    if not cues or halt or settings.get("astra") is False:
        return set()                         # (halt: Stop was pressed; Fal refused to go on)
    ok = L.ready(fresh=True)
    if not ok["ok"]:
        if asked > 1:
            st["astra"] = {"why": ok["why"]}
        return set()

    def item(c, takes):
        return {"id": c["id"], "what": _described(c), "start": c["start"], "end": c["end"],
                "bed": c["kind"] in BEDS, "takes": takes}
    takes = {c["id"]: [f for f in c["_jobs"][0].get("cands") or [] if Path(f).exists()]
             for c in cues}
    cues = [c for c in cues if takes[c["id"]]]
    try:
        first, why = judge([item(c, takes[c["id"]]) for c in cues], st["picture"],
                             gen / "judge",
                             lambda f, m: progress(0.6 * f, m) if progress else None, cancel)
    except StoryError as ex:
        halt.append(ex)
        return set()
    by_id = {c["id"]: c for c in cues}
    for i, v in first.items():
        c = by_id[i]
        shutil.copyfile(takes[i][v["best"]], c["_jobs"][0]["out"])
        c["astra"] = {k: v[k] for k in ("fits", "hear", "fault")}
    wrong = [by_id[i] for i in by_id if i in first and first[i]["fits"] == "wrong"]
    again = [c for c in wrong if first[c["id"]]["wanted"] or asked == 1]
    remade = []
    if again and run_ai and not why and not st.get("fal_out"):   # (no use paying for sounds
        #                                            nobody can judge: ChatGPT out of credits)
        import ss_fal
        limit = _limit(settings)             # for the whole story, earlier runs included
        room = limit - float(st.get("fal_cost") or 0) - spent[0] if limit else \
            max(1.0, 0.6 * spent[0])
        jobs = []
        for c in sorted(again, key=lambda c: c["kind"] in BEDS):
            j0, long = c["_jobs"][0], c["end"] - c["start"]
            prompt = _no_words(first[c["id"]]["ask_for"] or c["sound_prompt"])
            secs = max(0.6, min(ss_fal.TEXT_MAX, long + (0.3 if c["kind"] != "shot" else 0)))
            bed = c["kind"] in BEDS
            cost = secs * 2 * ss_fal.PRICE[ss_fal.SFX_TEXT] + \
                (long * ss_fal.PRICE[ss_fal.SFX_SHOT] if j0.get("shot") else 0)
            if cost > room:
                continue
            room -= cost
            mine = []
            if j0.get("shot"):                   # watching the shot, with better words
                mine.append(dict(j0, prompt=prompt, cands=[str(gen / f"{c['id']}_a0.wav")],
                                 out=str(gen / f"{c['id']}_a0_.wav")))
            mine.append(dict(j0, video=None, shot=False, loop=bed, prompt=prompt, duration=secs,
                             cands=[str(gen / f"{c['id']}_a{k}.wav") for k in (1, 2)],
                             out=str(gen / f"{c['id']}_a1_.wav")))      # and from words alone
            jobs.append((c, prompt, mine))
        flat = [j for _, _, js in jobs for j in js]
        if flat:
            if progress:
                progress(0.62, f"Making {len(jobs)} sound{'s' if len(jobs) != 1 else ''} again "
                               "that Astra said don't fit…")
            for f in {f for j in flat for f in j["cands"]}:     # never an earlier run's
                Path(f).unlink(missing_ok=True)
            try:
                run_ai(flat, lambda f, m: progress(0.62 + 0.18 * f, m) if progress else None)
            except ss_safe.Later:
                raise
            except StoryError as ex:
                halt.append(ex)
        new = {c["id"]: [f for j in js for f in j["cands"] if Path(f).exists()]
               for c, _, js in jobs}
        jobs = [x for x in jobs if new[x[0]["id"]]]
        # judged against what was asked for this time
        second, why2 = {}, ""
        if jobs and not halt:
            try:
                second, why2 = judge(
                    [dict(item(c, new[c["id"]]), what=f"{_described(c)}. Asked for this time: "
                          f"{p}") for c, p, _ in jobs], st["picture"], gen / "judge",
                    lambda f, m: progress(0.8 + 0.2 * f, m) if progress else None, cancel)
            except StoryError as ex:
                halt.append(ex)
        why = why or why2
        for c, prompt, _ in jobs:
            v = second.get(c["id"])
            if not v:                            # paid for but not heard: better than a sound
                shutil.copyfile(new[c["id"]][0], c["_jobs"][0]["out"])     # known to be wrong
                c.pop("astra", None)
                c["note"] = "Made again; Astra hasn't heard the new one yet. Play it to check."
                remade.append(c["id"])
                continue
            if v["fits"] == "wrong":
                continue
            fits = [t["fits"] for t in v["takes"]]   # as good as the others: the one that
            n = fits.index(v["fits"]) if c["_jobs"][0].get("shot") else v["best"]
            shutil.copyfile(new[c["id"]][n], c["_jobs"][0]["out"])   # watched the picture
            was = c["astra"]["hear"]
            c["astra"] = {"fits": v["fits"], "hear": v["takes"][n]["hear"],
                          "fault": v["takes"][n]["fault"], "was": was, "asked": prompt}
            c["note"] = f"Astra had this one made again (the first sounded like: {was})"[:220]
            remade.append(c["id"])
    out = []
    for c in wrong:
        if c["id"] in remade:
            continue
        if asked == 1:
            c["astra"]["fits"] = "kept"
            c["note"] = f"Astra isn't happy with this one. It hears: {c['astra']['hear']}"[:220]
            continue
        c["keep"] = False
        c["note"] = f"{NOT_FIT}. It hears: {c['astra']['hear']}"[:220]
        out.append(c["id"])
    A = st.get("astra") if asked == 1 else None
    if not (A and "checked" in A):
        A = {"model": ok["model"], "checked": 0, "remade": [], "removed": []}
    A.update(checked=A["checked"] + (len(first) if asked != 1 else 0), why=why,
             missed=len(cues) - len(first) if asked != 1 else A.get("missed", 0),
             remade=[*A["remade"], *remade],
             removed=[i for i in [*A["removed"], *out] if i not in remade])
    st["astra"] = A
    log("astra:", len(first), "of", len(cues), "sounds judged;", len(wrong), "wrong;",
        len(remade), "made again;", len(out), "switched off")
    return set(first)


def her_choice(c):
    """A sound Astra switched off and the user switched on again stays: their ear decides, also
    in a later "Fix the audio"."""
    A = c.get("astra") or {}
    if c.get("keep") and A.get("fits") == "wrong":
        A["fits"] = "kept"
        c["note"] = f"You kept this one. Astra hears: {A.get('hear', '')}"[:220]


def unheard(st):
    """Made sounds that are switched on and that Astra hasn't judged yet."""
    return [c for c in st.get("cues") or [] if c.get("keep") and c.get("file") and
            not (c.get("astra") or {}).get("fits") and c["kind"] != "music" and
            Path(c["file"]).exists()]


def astra_later(st, settings, progress=None, cancel=None):
    """"Have Astra check everything", on the sounds page: the sounds it hasn't heard yet (made
    before, or when ChatGPT was out of credits), then the whole mix."""
    import ss_judge as J
    import ss_listen as L
    ok = L.ready(fresh=True)
    if not ok["ok"]:
        raise StoryError(ok["why"])
    todo = unheard(st)
    got, why = J.judge([{"id": c["id"], "what": _described(c), "start": c["start"],
                         "end": c["end"], "bed": c["kind"] in BEDS, "takes": [c["file"]]}
                        for c in todo], st["picture"], Path(st["work"]) / "judge",
                       lambda f, m: _say(progress, 0.4 * f, m), cancel) if todo else ({}, "")
    if todo and not got:
        raise StoryError(why or "Astra couldn't listen this time. Please try again.")
    wrong = []
    for c in todo:
        v = got.get(c["id"])
        if v:
            c["astra"] = {k: v[k] for k in ("fits", "hear", "fault")}
            if v["fits"] == "wrong":
                c["keep"], c["note"] = False, f"{NOT_FIT}. It hears: {v['hear']}"[:220]
                wrong.append(c)
    again = [c for c in wrong if got[c["id"]]["wanted"] and c.get("source") == "fal"]
    st["astra"] = {"model": ok["model"], "checked": len(got), "missed": len(todo) - len(got),
                   "why": why, "remade": [], "removed": [c["id"] for c in wrong]}
    save(st)
    stopped = None
    if again and uses_fal(settings) and not why:
        verdict = {c["id"]: dict(c["astra"]) for c in again}
        old = {c["id"]: c["file"] for c in again}
        limit = _limit(settings)
        room, pick = (limit - float(st.get("fal_cost") or 0)) if limit else 1e9, []
        for c in again:                          # within the limit, counting what was spent
            if _make_cost(c) <= room:
                room -= _make_cost(c)
                pick.append(c)
        for c in pick:
            c["sound_prompt"] = got[c["id"]]["ask_for"] or c["sound_prompt"]
            c["seed_salt"] = str(int(c.get("seed_salt") or 0) + 1)
            c["keep"] = True
        if pick:
            A = dict(st["astra"])
            try:
                make_sounds(st, dict(settings, astra_strict=True),
                            lambda f, m: _say(progress, 0.4 + 0.35 * f, m), cancel,
                            ids=[c["id"] for c in pick])
            except StoryError as ex:
                stopped = ex
            good = [c["id"] for c in pick if c.get("file") and c.get("keep") and
                    c["file"] != old[c["id"]] and (c.get("astra") or {}).get("fits") != "wrong"]
            for c in pick:
                hear = verdict[c["id"]]["hear"]
                if c["id"] in good and not c.get("note"):
                    c["note"] = f"Astra had this one made again (the first sounded like: " \
                                f"{hear})"[:220]
                elif c["id"] not in good:        # still wrong, or the old one was put back
                    c["keep"] = False
                    if c.get("file") == old[c["id"]]:
                        c["astra"] = verdict[c["id"]]
                        c["note"] = f"{NOT_FIT}. It hears: {hear}"[:220]
            st["astra"] = dict(A, remade=good, removed=[i for i in A["removed"]
                                                        if i not in good])
    save(st)
    if stopped:
        raise stopped
    if not why:
        astra_mix(st, settings, lambda f, m: _say(progress, 0.75 + 0.25 * f, m), cancel)
    save(st)
    return st


def astra_mix(st, settings, progress=None, cancel=None):
    """Astra hears the whole mix and sets the levels it is sure of. Never stops a run: the
    measured levels stand when it can't."""
    import ss_listen as L
    if settings.get("astra") is False or not L.ready(fresh=True)["ok"]:
        return 0
    try:
        L.listen(st, settings, progress, cancel)
        n = L.apply(st, [c["id"] for c in st["listen"]["changes"]
                         if c["on"] and c["type"] != "move"])
        st["listen"]["auto"] = n
        save(st)
        return n
    except StoryError as ex:
        if str(ex) == "Stopped.":
            raise
        log("astra mix skipped:", ex)
        st["notice"] = (st.get("notice", "") + f" Astra couldn't listen to the whole mix ({ex}) "
                        "The levels are set by measuring only.").strip()
        save(st)
    except Exception:
        log_error("astra mix")
    return 0


def _job(c, gen, video, k, length, at=None, takes=1):
    neg = S.NEGATIVE_MUSIC if c["kind"] == "music" else \
        (S.NEGATIVE_REACTION if is_reaction(c) else S.NEGATIVE)
    return {"video": video, "duration": round(length, 3), "prompt": c["sound_prompt"],
            "cands": [str(gen / f"{c['id']}_{k}_t{t}.wav") for t in range(takes)],
            "negative": neg, "out": str(gen / f"{c['id']}_{k}.wav"),
            "seed": _seed(c) + k, "at": at if at is not None else c["start"]}


SHOT_MIN = 1.2                               # a shot shorter than this joins its neighbour


def shot_cues(st):
    """The sound plan as one job per shot: each shot on the timeline whose planned effects
    are sounds gets one sound, made by watching that whole shot (so the sound maker times
    every sound in it itself). The planned effects become the shot's description; shots with
    nothing to hear (a still under the narration) are skipped. Backgrounds stay as they are.
    The plan's own effects are kept in st["planned_effects"]."""
    if any(c["kind"] == "shot" for c in st["cues"]):
        return st["cues"]
    effects = [c for c in st["cues"] if c["kind"] not in BEDS and c["kind"] != "voice"
               and c.get("keep", True)]
    beds = [c for c in st["cues"] if c["kind"] in BEDS or c["kind"] == "voice"]
    st["planned_effects"] = effects
    only = st.get("only_shots")
    spans = []                                   # shots, tiny ones joined to the one before
    for s in st.get("shots") or []:
        a, b = float(s["start"]), float(s["end"])
        if s.get("name") == "black" or b - a < 0.05:
            continue
        if only and not any(min(b, y) - max(a, x) > 0.5 * (b - a) for x, y in only):
            continue                             # "sounds for my new shots": only those
        if spans and (b - a < SHOT_MIN or spans[-1][1] - spans[-1][0] < SHOT_MIN) and \
                abs(spans[-1][1] - a) < 0.05:
            spans[-1][1] = b
        else:
            spans.append([a, b])
    # A planned sound where the timeline has no picture (narration over black) has no shot to
    # be made from: it is kept and made from its description, never dropped.
    dark = [[float(s["start"]), float(s["end"])] for s in st.get("shots") or []
            if s.get("name") == "black"]
    blind = [] if only else [
        c for c in effects
        if sum(max(0.0, min(b, c["end"]) - max(a, c["start"])) for a, b in dark) >=
        0.5 * max(0.05, c["end"] - c["start"])]
    for c in blind:
        c["no_picture"] = True
    effects = [c for c in effects if not c.get("no_picture")]
    out = []
    for a, b in spans:
        mine = [c for c in effects if min(b, c["end"]) - max(a, c["start"]) >
                min(0.3, 0.5 * (c["end"] - c["start"]))]
        if not mine or b - a < 1.0:
            continue
        mine.sort(key=lambda c: c["start"])
        prompt = "; ".join(dict.fromkeys(c["sound_prompt"].strip().rstrip(".") for c in mine))
        what = ", ".join(dict.fromkeys(c["what"] for c in mine))
        out.append({"kind": "shot", "start": round(a, 3), "end": round(b, 3),
                    "what": f"Shot {fmt_time(a)}: {what}"[:140], "sound_prompt": prompt[:500],
                    "search_words": "", "suno_prompt": "", "synced": True,
                    "adobe_prompt": "; ".join(c.get("adobe_prompt", "") for c in mine)[:600],
                    "level": "medium" if any(c.get("level") in ("medium", "loud")
                                             for c in mine) else "soft",
                    "includes": [c["what"] for c in mine]})
    cues = sorted(beds + out + blind, key=lambda c: (c["start"], c["end"]))
    for i, c in enumerate(cues):
        c.update(id=f"c{i + 1:03d}", keep=c.get("keep", True), source="", file="",
                 place_at=c["start"], note="")
    log("sound plan as shots:", len(out), "shots with sounds from", len(effects),
        "planned effects;", len(blind), "effects where there is no picture;", len(beds),
        "backgrounds")
    return cues


OVER_LIMIT = ("Left out to stay within your spending limit (the more important shots went "
              "first). “Make the missing” makes it if you want it after all.")
# how much each kind of planned sound matters to a viewer, for the spending limit: things
# you see and expect to hear first, gentle textures last
WEIGHT = {"impact": 3.0, "footsteps": 3.0, "household": 3.0, "vehicle": 3.0, "animal": 3.0,
          "cartoon": 2.5, "water": 2.5, "action": 2.0, "magic": 2.0, "crowd": 1.5,
          "nature": 1.5, "weather": 1.5, "whoosh": 1.0, "other": 1.0}


def shot_importance(c, effects):
    """How much a shot's sound matters: its most important planned sound counts in full,
    the others a little. Loud/medium sounds count more; wordless voice sounds less."""
    ws = []
    for e in effects:
        if not (min(c["end"], e["end"]) - max(c["start"], e["start"]) > 0):
            continue
        w = WEIGHT.get(e.get("kind"), 1.0)
        if e.get("level") in ("medium", "loud"):
            w *= 1.5
        if is_reaction(e):
            w *= 0.6
        if e.get("added_by_check"):                  # a sound the story itself mentions
            w *= 1.3
        ws.append(w)
    if not ws:
        return 0.0
    ws.sort(reverse=True)
    return ws[0] + 0.3 * sum(ws[1:])


def within_limit(st, settings):
    """With a spending limit, the most important shots are made until the limit is reached
    (backgrounds are counted first: they are cheap); the rest are marked over_limit."""
    try:
        limit = float(settings.get("fal_limit") or 0)
    except (TypeError, ValueError):
        limit = 0.0
    shots = [c for c in st["cues"] if c["kind"] == "shot"]
    for c in shots:
        c.pop("over_limit", None)
    if limit <= 0 or not shots:
        return
    import ss_fal
    versions = 2 if int(settings.get("best_of", 3)) > 1 else 1
    beds = sum(min(ss_fal.TEXT_MAX, max(4.0, c["end"] - c["start"]))
               for c in st["cues"] if c["kind"] in BEDS) + \
        sum(2 * min(ss_fal.TEXT_MAX, c["end"] - c["start"] + 0.3)       # two takes each
            for c in st["cues"] if c.get("no_picture"))
    import ss_listen                         # some is kept for what Astra has made again
    import ss_judge
    keep_back = 0.2 * limit if ss_listen.known()["ok"] and not ss_judge.used_up() and \
        settings.get("astra") is not False else 0.0
    left = limit - keep_back - beds * ss_fal.PRICE[ss_fal.SFX_TEXT]
    effects = st.get("planned_effects") or []
    order = sorted(shots, key=lambda c: (-shot_importance(c, effects), c["end"] - c["start"]))
    spent, made = 0.0, 0
    for c in order:
        cost = (c["end"] - c["start"]) * versions * ss_fal.PRICE[ss_fal.SFX_SHOT]
        if spent + cost <= left:
            spent += cost
            made += 1
        else:
            c["over_limit"] = True
    log("spending limit", limit, "->", made, "of", len(shots), "shots")
    if made == len(shots):                    # the limit was enough for everything
        st.pop("limit_note", None)
        return
    st["limit_note"] = (f"Your spending limit of ${limit:.2f} covered {made} of {len(shots)} "
                        "shots; the most important ones were made first.")
    st["notice"] = st["limit_note"]           # shown at the top of the sound list


def uses_fal(settings):
    """The Fal key, when Fal is to make the sounds (a key is saved and it isn't switched
    off); "" otherwise."""
    if settings.get("sound_source", "auto") == "pc":
        return ""
    return str(settings.get("fal_key") or "").strip()


def _bed_jobs(c, gen, length, takes, first=0, fal=False):
    """A long background is made from several different pieces (different seeds) joined
    with long crossfades, so it doesn't audibly repeat the same few seconds over and over.
    Pieces get fewer takes each to keep the time down. With Fal it is one piece that is
    made to loop smoothly."""
    if fal:
        import ss_fal
        j = _job(c, gen, None, first, min(ss_fal.TEXT_MAX, max(4, length)), takes=1)
        j["loop"] = True
        return [j]
    n = max(1, min(6, math.ceil(length / S.MAX_GEN)))
    t = takes if n == 1 else max(1, min(2, takes))
    return [_job(c, gen, None, first + k, min(S.MAX_GEN, max(4, length)), takes=t)
            for k in range(n)]


def _shape(st, c, sounds, motion, mfps):
    length = c["end"] - c["start"]
    if c["kind"] == "shot" and c.get("_jobs"):
        a = S.load48(c["_jobs"][0]["out"])
        n = int(round(length * S.SR))
        a = a[:n] if len(a) >= n else np.concatenate([a, np.zeros((n - len(a), 2), np.float32)])
        # starts on the cut; lets go over the last moment (rain or birds that stop dead on a
        # cut were heard as the sound jumping)
        a = S.fades(a, 0.004, min(0.35, length / 5))
        place = c["start"]
    elif c["source"] in ("pc", "fal") and c.get("_jobs"):
        bed = c["kind"] in BEDS
        parts = [S.load48(j["out"]) for j in c["_jobs"]]
        parts = [p for p in parts if len(p) > S.SR // 20]   # a piece that didn't come out
        if not parts:
            c["source"], c["file"] = "adobe", ""
            c["note"] = "The PC sound AI couldn't make this one."
            return
        if bed:                              # pieces at the same loudness before joining
            parts = [S.normalise(p, -30.0)[0] if len(p) > S.SR else p for p in parts]
        a = parts[0]
        xf = int((1.5 if bed else 0.05) * S.SR)
        for p in parts[1:]:
            x = min(xf, len(a) // 3, len(p) // 3)
            if x > 8:
                r = np.linspace(0, 1, x, dtype=np.float32)
                if bed:
                    fo, fi = np.cos(r * np.pi / 2)[:, None], np.sin(r * np.pi / 2)[:, None]
                else:
                    fo, fi = (1 - r)[:, None], r[:, None]
                a = np.concatenate([a[:-x], a[-x:] * fo + p[:x] * fi, p[x:]])
            else:
                a = np.concatenate([a, p])
        if c["kind"] in BEDS:
            a, place = _bed(st, c, a)
        else:
            place = c["_jobs"][0]["at"]               # made against the picture: in sync
            if c["kind"] == "voice" or c.get("no_picture"):   # made from words: begin on
                a = a[S.onset(a):]                    # its first sound, on the planned moment
            a = S.fades(S.trim_tail(a), 0.005, 0.12)
    elif c["source"] in ("freesound", "library") and c.get("_fs"):
        a = S.load48(c["_fs"])
        if c.get("pitch"):                       # a person's noise, made small and quick
            a = _pitched(a, float(c["pitch"]))
        if c["kind"] in BEDS:
            start_at = int(min(len(a) * 0.1, 2 * S.SR))  # skip any handling noise at the top
            a, place = _bed(st, c, a[start_at:])
        else:
            a = a[S.onset(a):]
            a = S.trim_tail(a[: int((length + 1.0) * S.SR)])
            a = S.fades(a, 0.003, min(0.3, len(a) / S.SR / 4))
            place = c["start"]
            if c.get("synced") and c["kind"] != "voice":     # a feeling isn't a bump
                hit = S.best_hit_time(motion, mfps, c["start"] - 0.4, c["start"] + 0.8)
                if hit is not None:
                    place = hit
    else:
        c["file"] = ""
        return
    if c["source"] in ("pc", "fal"):         # faults in the made sound, before its level is set
        if c["kind"] == "shot" and not c.get("no_picture"):
            a, popped = S.cut_end_pop(a)
            if popped:
                log("cut a pop off the end of", c["id"], c["what"])
        if c["kind"] != "music":
            a = S.drop_rumble(a, 70.0 if c["kind"] in BEDS else 40.0)
    if c["kind"] in BEDS:
        import ss_mix
        a = _duck(a, place, ss_mix.merge_regions(st.get("speech", []), gap=ss_mix.HOLD_GAP),
                  dip_db=-3.0, ramp=0.6)
    else:                                    # effects step back a little while someone talks
        a = _duck(a, place, st.get("speech", []), dip_db=-2.0, ramp=0.15)
    if len(a) < S.SR // 20:                  # nothing left to place
        c["source"], c["file"], c["note"] = "adobe", "", "This one came out empty."
        return
    lvl = "background" if c["kind"] in BEDS else (c.get("level") or "soft")
    a, g = S.normalise(a, S.target_lufs(lvl, st.get("movie_type", ""), c["kind"]),
                       None if c["kind"] == "music" else lvl)
    name = safe_name(f"{c['id']} - {c['what']}")[:70] + ".wav"
    path = sounds / name
    S.write_wav(a, path)
    c.update(file=str(path), place_at=round(max(0.0, place), 3),
             length=round(len(a) / S.SR, 3))


def _bed(st, c, a):
    """A background (or music) bed that reaches a little past each scene change on both
    sides, with smooth equal-power fades, so one place crossfades into the next instead of
    dipping to silence at the cut."""
    x = S.BED_OVERLAP.get(c["kind"], 0.8)
    t0 = max(0.0, c["start"] - x)
    t1 = min(st["duration"], c["end"] + x)
    a = S.dehash(S.loop_to(a, int((t1 - t0) * S.SR)))
    fin = 2 * (c["start"] - t0) if c["start"] - t0 > 0.05 else 0.4
    fout = 2 * (t1 - c["end"]) if t1 - c["end"] > 0.05 else 1.0
    return S.fades(a, fin, fout, smooth=True), t0


def _duck(a, place, speech, dip_db=-5.0, ramp=0.35):
    """Ambience dips a little whenever someone speaks (baked into the file)."""
    if not speech:
        return a
    t = place + np.arange(len(a)) / S.SR
    g = np.ones(len(a), dtype=np.float32)
    low = 10 ** (dip_db / 20)
    for s, e in speech:
        if e < place or s > place + len(a) / S.SR:
            continue
        w = np.clip(np.minimum((t - (s - ramp)) / ramp, ((e + ramp) - t) / ramp), 0, 1)
        g = np.minimum(g, 1 - (1 - low) * w.astype(np.float32))
    return a * g[:, None]


# ---------------------------------------------------------------------------
# 4. finish: mix, preview movie, Premiere project copy, sound list
# ---------------------------------------------------------------------------
def _listened_before(st, seq):
    """Is this timeline a copy whose levels ChatGPT already set (also when it was saved under
    another name in Premiere)? Then {(track, start): dB it changed that clip by} for every clip
    it judged, so running "Fix the audio" on it again doesn't change them a second time."""
    _, audio = P.flatten(seq)
    now, count = {}, {}
    for a in sorted((a for a in audio if a.get("file")), key=lambda a: (a["start"], a["track"])):
        k = (Path(a["file"]).name.lower(), round(a["src_in"], 1))
        count[k] = count.get(k, 0) + 1
        now[k + (count[k],)] = a
    best = {}
    for sf in WORK.glob("*/state.json"):
        try:
            prev = json.loads(sf.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        recs = prev.get("heard_levels") or []
        moved = [r for r in recs if r["db"]]
        if prev.get("seq_uid") != st["seq_uid"] or not moved:
            continue
        same = [r for r in moved if tuple(r["key"]) in now and
                abs(now[tuple(r["key"])]["gain_db"] - r["gain"]) < 0.3]
        if len(same) >= 0.7 * len(moved) and len(recs) > len(best):
            best = {(now[k]["track"], round(now[k]["start"], 2)): r["db"]
                    for r in recs for k in [tuple(r["key"])] if k in now}
    return best


def _remember_levels(st, judged):
    """Notes down the levels as the copy has them. judged: {(track, start): dB by listening}."""
    count, out = {}, []
    for c in sorted(st["clips"], key=lambda c: (c["start"], c["track"])):
        k = (Path(c.get("processed") or c["file"]).name.lower(), round(c["src_in"], 1))
        count[k] = count.get(k, 0) + 1
        at = (c["track"], round(c["start"], 2))
        if at in judged:
            out.append({"key": [*k, count[k]], "db": round(judged[at], 1),
                        "gain": round(c["gain_db"] + c.get("level_db", 0.0), 2)})
    st["heard_levels"] = out


def tidy_made(st, remap, progress=None):
    """Sounds StoryStudio made before may end in a pop or be mostly deep rumble. Each such
    sound gets a tidied copy beside it (the first file is never changed), at the loudness it
    was meant to have, and the project copy uses that. Adds to remap {file: tidied copy},
    makes st["clips"] play the new files, and returns the names of the tidied sounds."""
    import ss_mix
    names, seen = [], {}
    clips = st["clips"]
    for i, c in enumerate(clips):
        old, f = c["file"], c.get("processed") or c["file"]    # (an old re-levelled copy goes
        if not ss_mix.is_storysound_sound(f):
            continue
        if progress:
            progress(i / max(1, len(clips)), "Checking the made sounds for pops and rumble…")
        if f not in seen:
            seen[f] = remap.get(old, "") or remap.get(f, "")   # back to the sound as made)
            if not seen[f]:
                try:
                    seen[f] = _tidied(f)
                except Exception:
                    log_error("tidy " + f)
                if seen[f]:
                    names.append(f"{fmt_time(c['start'])} {sound_name(f)}")
        new = seen[f]
        if new:
            remap[old] = new
            raw = Path(c["raw"]).with_name(f"{Path(c['raw']).stem}_{i}t.f32")
            frames = M.decode_raw(new, raw, c.get("src_in", 0.0), c["end"] - c["start"],
                                  c.get("speed", 1.0))
            if frames:
                c.update(raw=str(raw), frames=frames, processed=new)
    return names


def _tidied(f):
    """The tidied copy of one made sound, "" when it needs none."""
    src = Path(f)
    out = src.with_name(f"{src.stem} (tidied){src.suffix}")
    if src.stem.endswith("(tidied)"):
        return ""
    a = S.load48(f)
    if not len(a):
        return ""
    b, popped = S.cut_end_pop(a) if re.search(r"\bShot \d", src.stem) else (a, False)
    rumble = S.rumbles(b)
    if not popped and not rumble:
        return ""
    if out.exists() and out.stat().st_mtime >= src.stat().st_mtime:
        return str(out)                          # made by an earlier run
    if rumble:
        b = S.drop_rumble(b, 70.0)
    was, now = ((S.momentary_max(a), S.momentary_max(b)) if popped else
                (M.loudness(a), M.loudness(b)))
    if now > -69:                                # back to the level it was meant to have
        g = max(-6.0, min(14.0 if popped else 6.0, was - now))
        peak = float(np.abs(b).max()) or 1.0
        b = b * 10 ** (min(g, 20 * math.log10(0.89 / peak)) / 20)
    b = b.astype(np.float32)
    if out.suffix.lower() == ".wav":
        S.write_wav(b, out)
    else:                                        # the same kind of file, as Premiere expects
        tmp = out.with_suffix(".tmp.wav")
        S.write_wav(b, tmp)
        run([ffmpeg(), "-y", "-v", "error", "-i", str(tmp), "-b:a", "320k", str(out)])
        tmp.unlink(missing_ok=True)
    return str(out)


def sound_name(f):
    """"c064 - Shot 3-50.9- Distant children playing.wav" -> "Distant children playing"."""
    n = re.sub(r" \((StoryStudio|StorySound|tidied)[^)]*\)", "", Path(f).stem)
    n = re.sub(r"^c\d+\w* - ", "", n)
    return re.sub(r"^Shot [\d.-]+- ", "", n).strip() or Path(f).stem


def fix_audio(st, settings, progress=None, cancel=None):
    """"Fix the audio only": no new sound effects. Cleans and balances the narration,
    music and the sound effects already on the timeline, removes doubled-up Premiere
    effects, double-checks sounds StoryStudio made before (remaking any that came out
    clipped, silent or not matching their description), then writes the project copy and
    a preview."""
    forget_listening(st)
    work = Path(st["work"])
    seq = _sequence(st)
    st["mode"] = "audio"
    st["cues"] = []
    _say(progress, 0.01, "Getting the picture ready for the preview…")
    if st.get("export") and Path(st["export"]).exists():
        st["picture"] = st["export"]
    else:
        st["picture"] = M.build_picture(seq, work, lambda f: _say(
            progress, 0.01 + 0.14 * f, "Getting the picture ready for the preview…"))
    if cancel and cancel():
        raise StoryError("Stopped.")
    st["listened"] = [[*k, db] for k, db in _listened_before(st, seq).items()]
    redone, remap = [], {}
    st.pop("dropped", None)
    st.pop("astra_left_out", None)
    astra = astra_recheck(st, seq, settings, lambda f, m: _say(progress, 0.15 + 0.2 * f, m),
                          cancel)
    if astra and astra[2] is not None:       # (None: it couldn't hear anything this time)
        remap = dict(astra[1])
        st["dropped"] = [str(i) for i in astra[2]]
    elif settings.get("fix_recheck"):        # only when she ticks it (it may spend Fal credit)
        redone, remap = double_check(st, seq, settings,
                                     lambda f, m: _say(progress, 0.15 + 0.2 * f, m), cancel)
    if settings.get("fix_clean"):            # cleaned copies of her audio, music dipped
        st.pop("volume_only", None)
        balance_audio(st, seq, progress, cancel, lo=0.35, hi=0.62)
    else:                                    # just the volumes, with Audio Gain
        st["volume_only"] = True
        volume_only(st, seq, progress, cancel, lo=0.35, hi=0.62)
    if st.get("dropped"):                    # sounds that don't fit: not in the copy
        st["clips"] = [c for c in st["clips"] if str(c.get("id")) not in st["dropped"]]
    tidied = tidy_made(st, remap, lambda f, m: _say(progress, 0.62 + 0.04 * f, m))
    if tidied:
        st["levels"].append(
            f"{len(tidied)} made sound{'s' if len(tidied) != 1 else ''} had a pop at the end or "
            "deep rumble; the copy uses a tidied version (your first files are unchanged): "
            + "; ".join(tidied[:12]) + ("…" if len(tidied) > 12 else ""))
    import ss_listen                         # always: ChatGPT's hearing model has the last say
    st["levels"] += ss_listen.fix_levels(
        st, seq, lambda f, m: _say(progress, 0.66 + 0.2 * f, m), cancel)
    if remap:                                # the copy plays the remade sounds (new files)
        st["audio_map"] = dict(st.get("audio_map") or {}, **remap)
    if astra and astra[0]:
        st["levels"] = astra[0] + st["levels"]
    if redone:
        st["levels"] = [f"Remade {len(redone)} sound effect(s) that didn't come out right "
                        "(each is a new file; your other projects keep the old one): "
                        + "; ".join(redone[:8]) + ("…" if len(redone) > 8 else "")] + \
            st["levels"]
    if M.REFUSED:
        names = sorted({Path(f).name for f in M.REFUSED})
        st["levels"].insert(0, f"{len(names)} file{'s' if len(names) != 1 else ''} couldn't be "
                               "opened, so the volume there wasn't checked: " +
                            "; ".join(names[:5]) + ("…" if len(names) > 5 else "") +
                            ". Close other programs that may be using them and run this again.")
    st["stage"] = "balanced"
    save(st)
    out = finish(st, settings, lambda f, m: _say(progress, 0.86 + 0.14 * f, m), cancel,
                 label="audio fixed")
    if st.get("astra_left_out") and out.get("project"):   # one that is in this copy later on
        name = os.path.normcase(str(Path(out["project"]).with_suffix("")))   # was put back
        for k in st["astra_left_out"]:
            v = st["astra_heard"][k]
            v["left_out_of"] = [*(v.get("left_out_of") or []), name][-6:]
        save(st)
    return out


def sound_key(f):
    """One made sound, whichever copy of it a project plays (tidied, or as an mp3)."""
    p = Path(f)
    return os.path.normcase(str(p.with_name(p.stem.replace(" (tidied)", ""))))


def _place(a):
    """Where a clip's file would start on the timeline: pieces of one cut-up clip share it."""
    return a["start"] - a.get("src_in", 0.0) / (a.get("speed") or 1.0)


def _heard_before(keys):
    """What is already known about these made sounds from every saved run: ({key: (work folder,
    run, cue)}, {key: verdict}, {key: a newer version of it}). The newest run counts, but a sound the user chose to keep
    stays kept, and one they had remade by hand in "Change a sound" is their choice too."""
    owners, known, newer = {}, {}, {}

    def learn(k, v):
        was = known.get(k) or {}
        if was.get("fits") == "kept":
            return
        known[k] = dict({x: was[x] for x in ("new", "left_out_of", "ask_for") if x in was}, **v)
    files = []
    for pat in ("*/state*.json", "*/changes/*/state.json"):
        for f in WORK.glob(pat):
            try:
                files.append((f.stat().st_mtime, f))
            except OSError:
                pass
    for _, sf in sorted(files, key=lambda x: x[0]):
        try:
            prev = json.loads(sf.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        for k, v in (prev.get("astra_heard") or {}).items():
            if k.split("|")[0] in keys:
                learn(k, v)
        by_hand = sf.parent.parent.name == "changes"
        for c in prev.get("cues") or []:
            k = sound_key(c["file"]) if c.get("file") else ""
            if k and c.get("keep") and (c.get("astra") or {}).get("fits") != "wrong":
                for old in c.get("was") or []:
                    if sound_key(old) in keys:
                        newer[sound_key(old)] = c["file"]
            if k in keys:
                owners[k] = (sf.parent, prev, c)
                if by_hand:
                    learn(k, {"fits": "kept"})
                elif (c.get("astra") or {}).get("fits"):
                    learn(k, c["astra"])
    return owners, known, newer


def astra_recheck(st, seq, settings, progress=None, cancel=None):
    """"Fix the audio": Astra hears each StoryStudio sound on the timeline beside its picture.
    A wrong one is made again when the user chose that (it uses Fal credit, within the spending
    limit), otherwise it is left out of the copy. Never touched: the user's own sounds, music,
    sounds inside nested sequences, a copy of a sound the user placed somewhere else, and one
    they kept or put back. A sound judged once keeps its verdict, so a second run doesn't change
    its mind. Returns (notes, {file: new file}, [clip ids to leave out]); the last is None when
    Astra couldn't hear anything, and the whole answer is None when it isn't set up."""
    import ss_judge as J
    import ss_listen as L
    import ss_mix
    ok = L.ready(fresh=True)
    if not ok["ok"]:
        return None
    clips = {}
    for a in seq["audio"]:                       # (not the clips inside nested sequences)
        if not a.get("nested") and a.get("file") and a.get("id") and \
                ss_mix.is_storysound_sound(a["file"]) and a.get("tag") != "music" and \
                Path(a["file"]).exists() and a["end"] - a["start"] > 0.2:
            clips.setdefault(sound_key(a["file"]), []).append(a)
    owners, known, newer = _heard_before(set(clips))
    here = os.path.normcase(str(Path(st["project"]).with_suffix("")))
    ours = {}                                    # key -> the clips that verdict is about
    for k, uses in clips.items():
        c = owners[k][2] if k in owners else None
        if c and c["kind"] == "music":
            continue
        uses.sort(key=lambda a: a["start"])
        moved = False
        if not (c and c["kind"] in BEDS):        # an effect: the one at its own shot
            at = c.get("place_at", c["start"]) if c else _place(uses[0])
            first = min(uses, key=lambda a: abs(_place(a) - at))
            mine = [a for a in uses if abs(_place(a) - _place(first)) < 0.25]
            uses, moved = mine, len(mine) < len(uses)
        a, cut = uses[0], ""
        if a.get("src_in", 0.0) > 0.3:           # the user cut its start off: that is what is
            cut = f"|{a['src_in']:.1f}"          # heard and judged
        ours[k + cut] = {"uses": uses, "cue": c, "base": k, "alone": not moved and not cut}
    if not ours:
        return [], {}, []
    for k in ours:
        v = known.get(k) or {}
        if v.get("fits") == "wrong" and any(here.startswith(x)
                                            for x in v.get("left_out_of") or []):
            v["fits"] = "kept"                   # left out of this copy, and put back since
    items = []
    for n, (k, o) in enumerate(ours.items()):
        if (known.get(k) or {}).get("fits"):
            continue
        c, a = o["cue"], o["uses"][0]
        end = max(x["end"] for x in o["uses"]) if not (c and c["kind"] in BEDS) else a["end"]
        items.append({"id": f"s{n:03d}", "key": k, "takes": [a["file"]], "start": a["start"],
                      "end": end, "from": a.get("src_in", 0.0),
                      "secs": (end - a["start"]) * (a.get("speed") or 1.0),
                      "what": _described(c) if c else sound_name(a["file"]),
                      "bed": c["kind"] in BEDS if c else " - Shot " not in Path(a["file"]).stem
                      and a["end"] - a["start"] >= 8})
    got, why = J.judge(items, st["picture"], Path(st["work"]) / "judge",
                       lambda f, m: progress(0.6 * f, m) if progress else None,
                       cancel) if items else ({}, "")
    for it in items:
        if it["id"] in got:
            v = got[it["id"]]
            known[it["key"]] = dict(known.get(it["key"]) or {}, **{
                x: v[x] for x in ("fits", "hear", "fault", "wanted", "ask_for")})
    wrong = [k for k in ours if (known.get(k) or {}).get("fits") == "wrong"]
    if items and not got and not wrong:          # nothing heard this time
        return ["Astra couldn't check the made sounds this time" +
                (f": {why}" if why else ".")], {}, None
    kept = sum(1 for k in ours if (known.get(k) or {}).get("fits") == "kept")
    remap, notes, spent, skipped = {}, [], 0.0, 0

    def swap(k, new):
        """The copy plays the new sound, as the kind of file Premiere expects."""
        for old in {a["file"] for a in ours[k]["uses"]}:
            f = new
            if Path(old).suffix.lower() != Path(new).suffix.lower():
                f = str(Path(new).with_suffix(Path(old).suffix))
                if not Path(f).exists():
                    run([ffmpeg(), "-y", "-v", "error", "-i", new, "-b:a", "320k", f])
            remap[old] = f
        a = ours[k]["uses"][0]
        name = ours[k]["cue"]["what"] if ours[k]["cue"] else sound_name(a["file"])
        notes.append(f"Made again: {fmt_time(a['start'])} {name} (Astra heard: "
                     f"{known[k].get('hear', '')})")
    for k in wrong:                              # made again (and paid for) by an earlier run
        new = known[k].get("new") or newer.get(ours[k]["base"]) or ""
        if new and ours[k]["alone"] and Path(new).exists():
            swap(k, new)
    todo = [k for k in wrong if ours[k]["uses"][0]["file"] not in remap]
    if todo and settings.get("fix_recheck") and uses_fal(settings):
        by_run = {}
        for k in todo:
            o = ours[k]
            if o["cue"] and o["alone"] and known[k].get("wanted", True) and \
                    Path(owners[k][1].get("picture") or "").exists():
                by_run.setdefault(owners[k][0], []).append(k)
        limit = _limit(settings)
        for w, ks in by_run.items():
            prev = load(w, "cues")
            cues = {sound_key(c["file"]): c for c in prev.get("cues") or [] if c.get("file")}
            before = float(prev.get("fal_cost") or 0.0)
            room, pick = (limit - before) if limit else 1e9, []
            for k in ks:
                cost = _make_cost(cues[k]) if k in cues else 0.0
                if k in cues and cost <= room:
                    room -= cost
                    pick.append(k)
                else:
                    skipped += k in cues
            if not pick:
                continue
            again = set((prev.get("making") or {}).get("ids") or [])
            for k in pick:
                c = cues[k]
                if c["id"] not in again:         # (else: asked for just before a crash)
                    c["sound_prompt"] = known[k].get("ask_for") or c["sound_prompt"]
                    c["seed_salt"] = str(int(c.get("seed_salt") or 0) + 7)
                c["keep"] = True                 # (it may have been switched off since)
            stopped = None
            try:
                make_sounds(prev, dict(settings, astra_strict=True),
                            lambda f, m: progress(0.6 + 0.4 * f, m) if progress else None,
                            cancel, ids=[cues[k]["id"] for k in pick])
            except StoryError as ex:
                stopped = ex
            spent += float(prev.get("fal_cost") or 0.0) - before
            for k in pick:
                c = cues[k]
                if c.get("file") and c.get("keep") and sound_key(c["file"]) != k and \
                        (c.get("astra") or {}).get("fits") != "wrong":
                    known[k]["new"] = c["file"]
                    if (c.get("astra") or {}).get("fits"):
                        known[sound_key(c["file"])] = c["astra"]
                    swap(k, c["file"])
            if stopped:                          # what was paid for is remembered
                st["astra_heard"] = known
                save(st)
                raise stopped
    drop = []
    for k in wrong:
        uses = ours[k]["uses"]
        if uses[0]["file"] in remap:
            continue
        drop += [a["id"] for a in uses]
        name = ours[k]["cue"]["what"] if ours[k]["cue"] else sound_name(uses[0]["file"])
        notes.append(f"Taken out: {fmt_time(uses[0]['start'])} {name} (Astra heard: "
                     f"{known[k].get('hear', '')})")
    st["astra_heard"] = known
    st["astra_left_out"] = [k for k in wrong if ours[k]["uses"][0]["file"] not in remap]
    log("astra recheck:", len(items), "judged,", len(ours) - len(items), "known;", len(wrong),
        "wrong;", len(remap), "made again;", len(drop), "clips left out")
    left = len(items) - len(got)
    head = [f"Astra checked {len(ours) - left} made sounds with their pictures: " + (
        f"{len(wrong)} didn't fit." if wrong else "nothing needed to go." if kept
        else "they all fit.") + (f" {kept} you chose to keep." if kept else "") +
        (f" That used about ${spent:.2f} of Fal credit." if spent else "") +
        (f" {skipped} weren't made again because of your spending limit." if skipped else "") +
        (f" {left} couldn't be checked{' (' + why.rstrip('.') + ')' if why else ''}."
         if left else "") +
        (" If you want one back, copy it into the new project in Premiere: it is then left "
         "alone." if drop else "")]
    return head + sorted(notes, key=lambda n: n.startswith("Taken")), remap, drop


def double_check(st, seq, settings, progress=None, cancel=None):
    """Sounds StoryStudio made earlier that are on this timeline: find the run that made
    them, have the judge listen, and remake the ones that are clipped, silent or don't
    match their description. Returns the names of remade sounds."""
    import ss_mix
    _, audio = P.flatten(seq)
    ours = {os.path.normcase(a["file"]) for a in audio
            if a.get("file") and ss_mix.is_storysound_sound(a["file"])}
    remap = {}
    if not ours or not settings.get("use_local", True) or not S.local_ready():
        return [], remap
    # which earlier run made each file?
    owners = {}
    for sf in WORK.glob("*/state.json"):
        try:
            prev = load(sf.parent, "cues")
        except (OSError, ValueError):
            continue
        for c in prev.get("cues", []):
            f = os.path.normcase(c.get("file") or "")
            if f in ours:
                owners.setdefault(sf.parent, (prev, []))[1].append(c)
    if not owners:
        return [], remap
    if progress:
        progress(0.05, "Double-checking the sound effects StoryStudio made before…")
    work = Path(st["work"]) / "check"
    work.mkdir(parents=True, exist_ok=True)
    groups, index = [], []
    for wdir, (prev, cues) in owners.items():
        for c in cues:
            groups.append({"prompt": c["sound_prompt"], "cands": [c["file"]],
                           "out": str(work / f"{c['id']}_chk.wav")})
            index.append((wdir, c))
    scores = S.run_score(groups, cancel)
    bad = {}
    for (wdir, c), sc in zip(index, scores):
        a = S.load48(c["file"])
        clipped = len(a) and float((np.abs(a) > 0.99).mean()) > 0.001
        silent = not len(a) or float(np.abs(a).max()) < 0.005
        if clipped or silent or (sc is not None and sc < 0.08):
            bad.setdefault(wdir, []).append(c["id"])
    names = []
    for wdir, ids in bad.items():
        prev = owners[wdir][0]
        for c in prev["cues"]:
            if c["id"] in ids and c["id"] not in ((prev.get("making") or {}).get("ids") or []):
                c["seed_salt"] = str(int(c.get("seed_salt") or 0) + 7)
        old = {c["id"]: c.get("file") for c in prev["cues"] if c["id"] in ids}
        make_sounds(prev, settings, lambda f, m: progress(0.3 + 0.7 * f, m) if progress
                    else None, cancel, ids=ids)
        for c in prev["cues"]:
            if c["id"] in ids and c.get("file") and old.get(c["id"]) and \
                    c["file"] != old[c["id"]]:
                at = next((a["start"] for a in audio if os.path.normcase(a.get("file") or "")
                           == os.path.normcase(old[c["id"]])), None)
                names.append((f"at {fmt_time(at)}: " if at is not None else "") + c["what"])
                remap[old[c["id"]]] = c["file"]
    return names, remap


def finish(st, settings, progress=None, cancel=None, label="with sound"):
    work = Path(st["work"])
    od = out_dir(st)
    name = safe_name(st["seq_name"])
    if label == "with sound":                # not an earlier "fix the audio" or karaoke run
        st.pop("mode", None)
    kept = [c for c in st["cues"] if c.get("keep") and c.get("file") and Path(c["file"]).exists()]

    # preview mix
    _say(progress, 0.05, "Mixing your movie's sound with the new effects…")
    places = [dict(c, gain_db=c["gain_db"] + c.get("level_db", 0)) for c in st["clips"]]
    for c in kept:
        raw = work / "generated" / f"{c['id']}_placed.f32"
        M.write_raw(raw, S.load48(c["file"]))
        places.append({"raw": str(raw), "start": c["place_at"], "gain_db": 0.0})
    mixwav = work / "mix.wav"
    M.mix(places, st["duration"], mixwav)
    _say(progress, 0.45, "Setting the final loudness (YouTube level)…")
    final = work / "mix_final.wav"
    M.master(str(mixwav), str(final), settings.get("loudness_target", -14.0))
    preview = od / f"{name} - {label} (preview).mp4"
    _say(progress, 0.6, "Making the preview movie…")
    M.mux(st["picture"], str(final), str(preview))
    outputs = {"preview": str(preview), "folder": str(od)}

    # Premiere project copy with the sounds on new tracks
    _say(progress, 0.75, "Adding the sounds to a copy of your Premiere project…")
    try:
        outputs["project"] = write_premiere(st, kept, label)
    except StoryError as ex:
        outputs["project_error"] = str(ex)
    except Exception:
        log_error("write_premiere")
        outputs["project_error"] = ("StoryStudio couldn't add the sounds to the project copy. "
                                    "The sound files are in the StoryStudio folder.")
    if label == "audio fixed":
        # an audio-only run has no new sounds: its notes go in their own file, so the sound
        # list (with all the prompts) from the run that made the sounds is kept
        outputs["list"] = write_audio_notes(st, od / f"{name} - audio fixed notes.txt")
    else:
        outputs["list"] = write_list(st, kept, od / f"{name} - sound list.txt")
    st["outputs"] = outputs
    st["stage"] = "finished"
    save(st)
    _say(progress, 1.0, "Done!")
    return outputs


def cue_gain(c, db):
    """Turns one made sound up or down in its own file (kept under full scale)."""
    x = S.load48(c["file"])
    if not len(x):                 # unreadable just now (still syncing, open in another
        raise StoryError(          # program): never write an empty file over a made sound
            f"StoryStudio couldn't read the sound “{c['what']}” just now. Try again in a "
            "moment.")
    x = x * (10 ** (float(db) / 20))
    peak = float(np.abs(x).max())
    if peak > 0.97:
        x *= 0.97 / peak
    S.write_wav(x, c["file"])
    c["gain_extra"] = c.get("gain_extra", 0) + float(db)
    c["v"] = c.get("v", 0) + 1                     # makes the window reload the sound


def preview_moment(st, c, pad=2.5):
    """A few seconds of the movie with this one sound mixed in, to check it."""
    work = Path(st["work"])
    t0 = max(0.0, c.get("place_at", c["start"]) - pad)
    t1 = min(st["duration"], c.get("place_at", c["start"]) + c.get("length", 2.0) + pad)
    places = [dict(x, gain_db=x["gain_db"] + x.get("level_db", 0)) for x in st["clips"]]
    if c.get("file") and Path(c["file"]).exists():
        raw = work / "generated" / f"{c['id']}_placed.f32"
        M.write_raw(raw, S.load48(c["file"]))
        places.append({"raw": str(raw), "start": c["place_at"], "gain_db": 0.0})
    wav = work / "moment.wav"
    M.mix(places, t1 - t0, wav, t0=t0)
    out = work / f"moment_{c['id']}.mp4"
    run([ffmpeg(), "-y", "-v", "error", "-ss", f"{t0:.3f}", "-i", st["picture"], "-i", str(wav),
         "-t", f"{t1 - t0:.3f}", "-map", "0:v:0", "-map", "1:a:0", "-c:v", "libx264",
         "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "192k", str(out)])
    return str(out)


def assign_tracks(cues):
    """Ambience tracks and effect tracks, no two clips overlapping on one track."""
    groups = {"StoryStudio ambience": [c for c in cues if c["kind"] == "ambience"],
              "StoryStudio effects": [c for c in cues if c["kind"] not in BEDS],
              "StoryStudio music": [c for c in cues if c["kind"] == "music"]}
    tracks = []
    for gname, items in groups.items():
        lanes = []
        for c in sorted(items, key=lambda c: c["place_at"]):
            end = c["place_at"] + c.get("length", c["end"] - c["start"])
            for lane in lanes:
                if lane["end"] <= c["place_at"] + 0.01:
                    lane["items"].append(c)
                    lane["end"] = end
                    break
            else:
                lanes.append({"end": end, "items": [c]})
        for i, lane in enumerate(lanes):
            tracks.append((f"{gname} {i + 1}", lane["items"]))
    return tracks


COPY_TAGS = ("with sound", "audio fixed", "karaoke", "feedback", "retimed", "story check",
             "linked", "sounds lined up", "sounds changed", "lyrics")


def copy_path(project, tag):
    """Where a StoryStudio copy of this project goes: "<name> (<tags>).prproj". The tags say
    everything done to it, in order, so a copy made from a copy keeps its history:
    "Song (with sound)" + "audio fixed" -> "Song (with sound, audio fixed)". It replaces the
    earlier copy with the same tags only while that copy is still exactly as StoryStudio wrote
    it. A copy she has saved in Premiere since is hers and is never written over, nor one
    Premiere has open right now (it leaves a .prlock file beside it): then a numbered copy."""
    real = Path(project)
    stem, tags = real.stem, []
    m = re.search(r" \(([^()]*)\)$", stem)
    if m:
        parts = [re.sub(r" \d+$", "", p.strip()) for p in m.group(1).split(",")]
        if parts and all(p in COPY_TAGS for p in parts):
            stem, tags = stem[:m.start()], parts
    if tag not in tags:
        tags.append(tag)
    label = ", ".join(tags)
    out = real.with_name(f"{stem} ({label}).prproj")
    n = 2
    from ss_core import copy_is_ours
    while out.with_suffix(".prlock").exists() or \
            os.path.normcase(str(out)) == os.path.normcase(str(real)) or \
            (out.exists() and not copy_is_ours(out)):
        out = real.with_name(f"{stem} ({label} {n}).prproj")
        n += 1
    return out


def write_premiere(st, kept, label="with sound"):
    import ss_prwrite as W
    real = Path(st["project"])
    # built from StoryStudio's own copy (taken when the project was picked), never from the
    # live project you may still be working in
    src = Path(st.get("snapshot") or real)
    out = copy_path(real, label)
    w = W.Writer(src)
    _, ext = w.template_item(".wav")
    if st.get("volume_only") and not kept:   # "fix the audio", volumes only
        w = W.Writer(src)
        n = w.nudge_gain(st.get("gain_changes") or {})
        if st.get("audio_map"):                 # remade sounds (new files)
            w.repoint(st["audio_map"])
        w.leave_out(st["seq_uid"], st.get("dropped"))
        w.save(out)
        log("wrote volume-only project", out, n, "clips")
        return str(out)
    only = bool(st.get("only_shots"))
    tracks = []
    for tname, items in assign_tracks(kept):
        if only:
            tname = tname.replace("StoryStudio effects", "StoryStudio effects, new shots")
        clips = []
        for c in items:
            f = c["file"]
            if ext and ext != ".wav":          # match the kind of file Premiere's copy expects
                f2 = str(Path(f).with_suffix(ext))
                run([ffmpeg(), "-y", "-v", "error", "-i", f, "-b:a", "320k", f2])
                f = f2
            clips.append({"file": f, "start": c["place_at"],
                          "duration": probe(f)["duration"] or c["length"],
                          "name": f"{c['what']}"})
        tracks.append((tname, clips))
    if only:                                 # her sounds stay exactly as they are
        path, _ = W.write_project(src, st["seq_uid"], tracks, out, out_dir(st))
        try:                                 # and the earlier sounds follow moved shots
            import ss_audit as A
            A.line_up({"project": path, "seq_uid": st["seq_uid"], "seq_name": st["seq_name"]},
                      out=path)
        except StoryError as e:
            log("line up after new shots skipped:", e)
        except Exception:
            log_error("line up after new shots")
        return path
    path, _ = W.write_project(src, st["seq_uid"], tracks, out, out_dir(st),
                              repoint=st.get("audio_map") or None,
                              reset=st.get("reset_items") or None,
                              detach=st.get("clip_files") or None,
                              nudge=st.get("listen_gain") or None,
                              leave_out=st.get("dropped") if st.get("mode") == "audio" else None)
    return path


def write_audio_notes(st, path):
    lines = [f"StoryStudio – audio fixed for \"{st['seq_name']}\"", "=" * 60, "",
             f"Made from your project as it was at {st.get('snapshot_time', '?')}.", ""]
    lines += ["What was done:"] + [f"  • {x}" for x in st.get("levels", [])] + [""]
    if any(Path(path).parent.glob("* - sound list.txt")):   # only when sounds were added before
        lines += ["The list of sounds with all their prompts is in the “sound list” file from "
                  "the run that made them."]
    Path(path).write_text("\n".join(lines), encoding="utf8")
    return str(path)


def write_list(st, kept, path):
    lines = [f"StoryStudio – sounds for \"{st['seq_name']}\"", "=" * 60, ""]
    if st.get("plan_notes"):
        lines += [st["plan_notes"], ""]
    if st.get("levels"):
        lines += ["Volume:"] + [f"  • {x}" for x in st["levels"]] + [""]
    if st.get("fal_cost"):
        lines += [f"Sounds made with Fal on your account: about ${st['fal_cost']:.2f} (Fal's "
                  "billing page has the exact amount).", ""]
    if st.get("limit_note"):
        lines += [st["limit_note"], ""]
    lines += ["Each sound: time, what it is, where it came from, and wording you can paste "
              "into Adobe's sound effect generator.", ""]
    for c in st["cues"]:
        mark = "✓" if c in kept else "–"
        src = {"pc": "made on this PC", "fal": "made with Fal", "freesound": "Freesound",
               "library": "free recorded sound", "adobe": "not made yet"}.get(
            c.get("source"), "")
        lines.append(f"{mark} {fmt_time(c.get('place_at', c['start']))}–{fmt_time(c['end'])}  "
                     f"{c['what']}  ({src})")
        if c.get("includes"):
            lines.append("    In this shot: " + "; ".join(c["includes"]))
        if c["kind"] == "music" and c.get("suno_prompt"):
            lines.append(f"    Suno wording: {c['suno_prompt']}  (about "
                         f"{c['end'] - c['start']:.0f} seconds; the version made here is a "
                         "rough stand-in)")
        lines.append(f"    Adobe wording: {c['adobe_prompt']}")
        if c.get("sound_prompt"):
            lines.append(f"    Wording StoryStudio gave its sound AI: {c['sound_prompt']}")
        if c.get("credit"):
            lines.append(f"    Credit: {c['credit']}")
        lines.append("")
    credits = [c["credit"] for c in kept if c.get("credit")]
    if credits:
        lines += ["Credits to put in your video description:"] + [f"  {x}" for x in credits]
    if st.get("listen"):                      # what the hearing AI heard, and what was changed
        import ss_listen
        lines += ss_listen.report(st)
    Path(path).write_text("\n".join(lines), encoding="utf8")
    return str(path)
