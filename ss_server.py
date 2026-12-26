"""StoryStudio's window: a small local web server that the app window (Microsoft Edge in app
mode) talks to. All the real work is done by the engine (storysound.py and friends); this
file only turns button presses into engine calls and reports progress back.

Only listens on 127.0.0.1, on a random port, and only serves media files from folders
StoryStudio itself uses.
"""
import json
import mimetypes
import os
import re
import secrets
import subprocess
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import sys as _sys
# The starter (StoryStudio.pyw) loads the updater, installs a new version, and only then loads
# this file. Python would keep using the OLD updater (and anything it loaded) for the rest of the
# run, so the new version's update button crashed on its first run. Forget them: the next import
# reads the new files.
for _m in ("ss_update", "ss_core"):
    _sys.modules.pop(_m, None)

import ss_core as core
from ss_core import APP_DATA, APP_DIR, StoryError, fmt_time, log, log_error

UI_FILE = APP_DIR / "ss_ui.html"
UI_HTML = UI_FILE.read_text(encoding="utf8")    # read once: an update installed by a second
                                                # launch mustn't show buttons this copy lacks


def _version_here():
    try:
        import ss_update
        return ss_update.local_version()
    except Exception:
        return "0"


RUN_VERSION = _version_here()                    # the version this copy is running
TOKEN = secrets.token_hex(16)            # the window must send this (blocks other web pages)

KIND_NAMES = {"ambience": "Background", "footsteps": "Footsteps", "action": "Action",
              "impact": "Bump / hit", "whoosh": "Whoosh", "animal": "Animal",
              "nature": "Nature", "weather": "Weather", "water": "Water",
              "vehicle": "Vehicle", "household": "Household", "magic": "Magic",
              "cartoon": "Cartoon", "crowd": "Crowd", "music": "Music", "other": "Other",
              "shot": "Shot sounds", "voice": "Character sound"}


# ---------------------------------------------------------------------------
# app state
# ---------------------------------------------------------------------------
class State:
    def __init__(self):
        self.settings = core.load_settings()
        self.st = None                  # the engine's run state (dict)
        self.job = None                 # current background job
        self.sb = None                  # the last shot list from the script builder
        self.yt = None                  # the YouTube upload helper on screen
        self.asking = 0                 # slow AI questions being answered right now
        self.restart = False            # set after an update: start the new version
        self.last_ping = time.time()
        self.lock = threading.Lock()


S = State()
SLOW_ASKS = {"sb_redo", "sb_brainstorm", "sb_cast", "sb_talk", "sb_end", "yt_thumb"}
PICK_LOCK = threading.Lock()            # one Windows file window at a time
# never wait behind other actions: quick status calls, and file pickers (a Windows file window
# left open must not freeze the rest of StoryStudio)
NO_LOCK = {"job", "ping", "stop", "sb_clips_pick", "guide", "place_folder", "place_sound",
           "place_voices", "client_error", "update_check", "problem_report",
           "sb_pick_text", "sb_pick_song",
           "pick_lyrics", "sb_open", "sb_result", "sb_styles", "sb_style_pics",
           "yt_thumb_pick", "yt_result"}


def recent_add(path):
    rec = [p for p in S.settings.get("recent", []) if p != path]
    S.settings["recent"] = ([path] + rec)[:8]
    core.save_settings(S.settings)


def media_url(path):
    if not path:
        return ""
    return f"/media?t={TOKEN}&p={quote(str(path))}"


def allowed_media(path):
    """Only files StoryStudio made or works with: its own folders, and files of the open
    project (its folder and the StoryStudio/StorySound output folders)."""
    p = Path(path).resolve()
    roots = [APP_DATA]
    if S.st and S.st.get("video"):
        roots.append(Path(S.st["video"]).parent)
    elif S.st:
        proj = Path(S.st["project"]).parent
        roots += [proj / "StoryStudio", proj / "StorySound", proj.parent]
    return any(str(p).lower().startswith(str(r.resolve()).lower()) for r in roots)


PREMIERE_PICK = core.APP_DATA / "premiere.txt"


def premiere_exe():
    """The Premiere to open projects in: the one running now (the one with a project open
    first), else the one she used last, else the newest installed that isn't a Beta. Windows'
    own choice for .prproj files can be a Beta or an old version she doesn't use."""
    running = []
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-Process -Name 'Adobe Premiere Pro*' -ErrorAction SilentlyContinue | "
             "ForEach-Object { $_.Path + '|' + $_.MainWindowTitle }"],
            capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        for line in out.splitlines():
            path, _, title = line.partition("|")
            if path.strip() and os.path.exists(path.strip()):
                running.append((" - " in title, path.strip()))
    except (OSError, subprocess.SubprocessError):
        pass
    if running:
        running.sort(key=lambda x: (not x[0], "Beta" in x[1]))
        exe = running[0][1]
        try:
            PREMIERE_PICK.write_text(exe, encoding="utf8")
        except OSError:
            pass
        return exe
    try:
        last = PREMIERE_PICK.read_text(encoding="utf8").strip()
        if last and os.path.exists(last):
            return last
    except OSError:
        pass
    found = []
    for root in (os.environ.get("ProgramFiles", r"C:\Program Files"),):
        for d in Path(root, "Adobe").glob("Adobe Premiere Pro*"):
            exe = next(iter(d.glob("Adobe Premiere Pro*.exe")), None)
            if exe and "Beta" not in d.name:
                m = re.search(r"(\d{4})", d.name)
                found.append((int(m.group(1)) if m else 0, str(exe)))
    return max(found)[1] if found else None


def fresh_copy(st):
    """Tools that work on her edits (line up, new shots, fix the audio) must see the project
    as she last SAVED it, not as it was when she opened it in StoryStudio: take a new copy
    when the project has been saved since."""
    import storysound as E
    if not st or st.get("video") or not st.get("project"):
        return False
    try:
        p, snap = Path(st["project"]), Path(st.get("snapshot") or "")
        if snap.exists() and p.stat().st_mtime <= snap.stat().st_mtime + 0.5:
            return False
        st["snapshot"] = E.snapshot(str(p), Path(st["work"]))
        st["snapshot_time"] = time.strftime("%I:%M %p").lstrip("0")
        seq = E._sequence(st)
        st["duration"] = seq["duration"]
        if st.get("picture") and st.get("picture") != st.get("export"):
            st.pop("picture", None)              # the preview was of the older timeline
        if isinstance(st.get("audit"), dict):
            st["audit"]["shots"] = []            # the story check looks at the timeline again
        log("took a new copy of the project as last saved:", p.name)
        return True
    except StoryError:
        raise
    except Exception:
        log_error("fresh copy")
        return False


_SOUNDS_SEEN = {}


def has_sounds(st):
    """Does this timeline have StoryStudio's sound effects on it?"""
    p = st.get("snapshot") or st.get("project") or ""
    try:
        key = (p, os.path.getmtime(p))
    except OSError:
        return False
    if key not in _SOUNDS_SEEN:
        try:
            import ss_premiere as PR
            x = PR.read_xml(Path(p))
            _SOUNDS_SEEN[key] = (b"StoryStudio effects" if isinstance(x, bytes)
                                 else "StoryStudio effects") in x
        except Exception:
            _SOUNDS_SEEN[key] = False
    return _SOUNDS_SEEN[key]


def project_view():
    st = S.st
    if not st or st.get("video"):
        return None
    i = st["info"]
    # the sequence that is open here has hardly any picture, and another one has the shots:
    # say so, since sounds made for the wrong one never reach the movie
    me = next((s for s in st["sequences"] if s["uid"] == st["seq_uid"]), {})
    other = next((s for s in st["sequences"] if s["uid"] == st.get("seq_guess")), None)
    if not other or other["uid"] == st["seq_uid"] or "picture" not in me or \
            me["picture"] >= 0.5 * max(0.1, me["duration"]):
        other = None
    return {"name": Path(st["project"]).stem, "file": st["project"],
            "seq_other": {"uid": other["uid"], "name": other["name"],
                          "shots": other.get("shots", 0),
                          "picture": fmt_time(me["picture"]).split(".")[0]} if other else None,
            "seq": st["seq_name"], "duration": fmt_time(st["duration"]),
            "seconds": st["duration"], "shots": i["shots"],
            "narration": i["dialogue_clips"], "missing": i["missing"],
            "export": Path(st["export"]).name if st.get("export") else "",
            "story": st.get("story") or "", "snapshot_time": st.get("snapshot_time", ""),
            "sequences": [{"uid": s["uid"], "name": s["name"], "shots": s.get("shots"),
                           "duration": fmt_time(s["duration"])} for s in st["sequences"]],
            "seq_uid": st["seq_uid"], "thumb": media_url(st.get("thumb")),
            "previous": st.get("previous", {}).get("stage") in ("sounds", "finished",
                                                                  "balanced") or
            # ("planned": a run that was stopped while its sounds were being made)
            (st.get("previous", {}).get("cues", 0) > 0 and
             st.get("previous", {}).get("stage") in ("karaoke", "feedback", "planned")),
            "previous_feedback": bool(st.get("previous", {}).get("feedback")),
            "previous_audit": bool(st.get("previous", {}).get("audit")),
            "with_sound": has_sounds(st), "previous_karaoke": had_karaoke(st),
            "cut_off": cut_off_view(st)}


def had_karaoke(st):
    """The last thing made from this project or video was karaoke: it can be fixed."""
    try:
        p = Path(st["work"]) / "state.json"
        prev = json.loads(p.read_text(encoding="utf-8-sig")) if p.exists() else {}
        return prev.get("mode") == "karaoke" and bool((prev.get("karaoke") or {}).get("lines"))
    except Exception:
        return False


def shot_lists():
    try:
        import ss_script as SB
        return SB.recent(5)
    except Exception:
        log_error("shot lists")
        return []


def missing_tools():
    """Free tools StoryStudio downloads for itself the first time (no other app needed)."""
    import ss_media as M
    need = []
    if not core._find_tool("ffmpeg"):
        need.append("ffmpeg")
    if not M.speech_model_dir():
        need.append("speech")
    return need


def ai_view():
    import ss_claude as C
    import ss_gpt as G
    p = C.provider()
    return {"name": {"claude": "Claude", "chatgpt": "ChatGPT"}.get(p, ""), "provider": p or "",
            "claude": bool(C.find_claude()), "codex": bool(G.find()),
            "choice": S.settings.get("ai", "auto"),
            "claude_model": C.chosen_model(), "chatgpt_model": G.chosen_model(),
            "claude_models": [{"id": i, "name": n, "note": t} for i, n, t in C.CLAUDE_MODELS],
            "model_name": {"claude": C.model_label, "chatgpt": G.model_label}[p]() if p else "",
            "claude_last": ", ".join(C.nice_model(m.strip())
                                     for m in C.last_model().split(",") if m.strip())}


FB_LABEL = {"fix": "Please fix", "suggest": "Idea", "beat": "Beat", "good": "Nicely done"}


def note_view(n):
    return {"id": n["id"], "t": n["time"], "time": fmt_time(n["time"]),
            "end": n.get("end"), "severity": n["severity"],
            "label": FB_LABEL.get(n["severity"], ""), "kind": n.get("kind", ""),
            "title": n["title"], "note": n["note"], "how": n.get("how", ""),
            "keep": bool(n.get("keep", True)), "ai": n.get("source") in ("ai", "claude"),
            "can_do": bool(n.get("edit")),
            "fixes": [fix_view(f, f"f{n['id']}", i) for i, f in enumerate(n.get("fixes") or [])]}


def feedback_view():
    import ss_claude as C
    st = S.st
    fb = (st or {}).get("feedback")
    if not fb:
        return None
    out = st.get("outputs") or {}
    return {"title": st["seq_name"], "kind": fb["kind"], "summary": fb["summary"],
            "focus": fb.get("focus", "all"),
            "by": fb.get("by") or C.ai_name(),
            "stats": fb["stats"], "notes": [note_view(n) for n in fb["notes"]],
            "video": media_url(st.get("feedback_preview") or st.get("picture")),
            "project": out.get("project", ""), "project_error": out.get("project_error", ""),
            "folder": out.get("folder", ""), "list": out.get("list", ""),
            "dirty": bool(st.get("feedback_dirty")),
            "can_retime": fb["kind"] == "cartoon" and any(n.get("edit") for n in fb["notes"]),
            "retimed": out.get("retimed", ""),
            "shot_list": fb.get("shot_list", ""), "redo_written": fb.get("redo_written", ""),
            "looks": fb.get("looks", ""),
            "source": st["project"], "seq_uid": st["seq_uid"],
            "snapshot_time": st.get("snapshot_time", "")}


def fix_view(f, ref, k):
    import ss_audit as A
    return {"ref": ref, "k": k, "type": f["type"], "name": A.FIX_NAMES.get(f["type"], ""),
            "title": f["title"], "what": f["what"], "shot": f.get("shot", ""),
            "at": f.get("at", 0), "time": fmt_time(f.get("at", 0)), "sound": f.get("sound", ""),
            "character": f.get("sound_kind") == "character",
            "picture": f.get("picture", ""),
            "motion": (f["motion"] + f" [{f['camera']}]") if f.get("motion") else "",
            "added": f.get("added", ""), "saved": f.get("saved", "")}


def audit_view():
    st = S.st
    a = (st or {}).get("audit")
    if not a or not a.get("shots"):
        return None
    out = a.get("outputs") or {}
    return {"title": st["seq_name"], "kind": a.get("kind", "story"),
            "checked": bool(a.get("checked")), "by": a.get("by", ""),
            "made": a.get("made", ""), "summary": a.get("summary") or {},
            "viewer_story": a.get("viewer_story", ""),
            "moments": [{"t": m["time"], "time": fmt_time(m["time"]), "happens": m["happens"],
                         "clear": m["clear"], "wondering": m["wondering"]}
                        for m in a.get("moments", [])],
            "notes": [{"id": n["id"], "t": n["time"], "time": fmt_time(n["time"]),
                       "severity": n["severity"], "title": n["title"], "problem": n["problem"],
                       "fixes": [fix_view(f, f"n{n['id']}", i) for i, f in enumerate(n["fixes"])]}
                      for n in a.get("notes", [])],
            "asks": [{"id": x["id"], "text": x["text"], "at": x.get("at"),
                      "time": fmt_time(x["at"]) if x.get("at") is not None else "",
                      "reply": x.get("reply", ""), "question": x.get("question", ""),
                      "fixes": [fix_view(f, f"a{x['id']}", i) for i, f in enumerate(x["fixes"])]}
                     for x in a.get("asks", [])],
            "video": media_url(a.get("preview") or st.get("picture")),
            "shot_list": a.get("shot_list", ""),
            "shots": len(a.get("shots", [])), "matched": len(a.get("mapping") or {}),
            "seconds": a.get("duration") or st["duration"],
            "project": out.get("project", ""), "project_error": out.get("project_error", ""),
            "folder": out.get("folder", ""), "list": out.get("list", ""),
            "source": st["project"], "seq_uid": st["seq_uid"]}


def cue_view(c):
    return {"id": c["id"], "time": fmt_time(c.get("place_at", c["start"])),
            "end": fmt_time(c["end"]), "what": c["what"],
            "kind": KIND_NAMES.get(c["kind"], c["kind"]), "kind_id": c["kind"],
            "keep": bool(c.get("keep")), "made": bool(c.get("file")),
            "source": {"pc": "Made on this PC", "fal": "Made with Fal", "freesound": "Freesound",
                       "library": "Free recorded sound", "adobe": "Not made"}.get(
                c.get("source", ""), ""),
            "audio": media_url(c.get("file")), "prompt": c.get("sound_prompt", ""),
            "adobe": c.get("adobe_prompt", ""), "suno": c.get("suno_prompt", ""),
            "note": c.get("note", ""), "credit": c.get("credit", ""),
            "volume": c.get("gain_extra", 0), "added": bool(c.get("added_by_check")),
            # the judge wasn't sure this one sounds like its description: worth a listen
            "unsure": c.get("kind") != "shot" and bool(c.get("file")) and
            c.get("match") is not None and c["match"] < 0.16,
            "frame": round(1.0 / float((S.st or {}).get("fps") or 24.0), 4)}


def review_view():
    st = S.st
    if not st:
        return None
    return {"title": st["seq_name"], "notes": st.get("plan_notes", ""),
            "notice": st.get("notice", ""), "levels": st.get("levels", []),
            "can_voice": bool(st.get("cartoon") or st.get("movie_type") == "cartoon"),
            "fal_out": bool(st.get("fal_out")),
            "voices": sum(1 for c in st.get("cues", []) if c["kind"] == "voice"),
            "listen": listen_view(st), "astra": astra_view(st), "cut_off": cut_off_view(st),
            "cues": [cue_view(c) for c in st.get("cues", [])]}


def listen_view(st):
    """The "listen to the mix" card on the review page (never stops the page from showing)."""
    try:
        import ss_listen as L
        return L.view(st)
    except Exception:
        log_error("listen view")
        return None


# --- a run that a crash or a power cut stopped -------------------------------------
def _making_note():
    return core.APP_DATA / "making.json"


def note_making(st, whole=False):
    """Written while sounds are being made and gone when the job ends: still there at the next
    start, it means the job was cut off."""
    import ss_safe
    try:
        ss_safe.write_text(_making_note(), json.dumps({
            "project": st.get("project", ""), "seq_uid": st.get("seq_uid", ""),
            "seq_name": st.get("seq_name", ""), "work": st["work"], "whole": whole,
            "at": time.time()}))
    except (OSError, KeyError):
        log_error("note about the sounds job")


def forget_making():
    try:
        _making_note().unlink()
    except OSError:
        pass


def safe_job(st, work, whole=False):
    """work, with a note on the disk for as long as it runs."""
    def go(*args):
        note_making(st, whole)
        try:
            return work(*args)
        finally:
            if not st.get("making"):             # (still there: it can be carried on)
                forget_making()
    return go


def cut_off_view(st=None):
    """What can be carried on: for the open project (st), or for the last job on this computer
    that was cut off. None when there is nothing."""
    import storysound as E
    if S.job is not None and not S.job.done:
        return None
    try:
        note = json.loads(_making_note().read_text(encoding="utf8"))
    except (OSError, ValueError):
        note = {}
    if not st and note.get("later"):             # "Not now": only its own project offers it
        return None
    work = st["work"] if st else note.get("work")
    if not work or not os.path.isdir(work):
        return None
    if note.get("work") != work:
        note = {}
    cut = E.cut_off(work)
    if not cut and note.get("whole"):            # the sounds are made; the levels and the
        try:                                     # Premiere copy were still to come
            prev = E.load(work, "cues")
            n = sum(1 for c in prev.get("cues") or [] if c.get("file"))
            if n and prev.get("stage") == "sounds":
                cut = {"made": n, "total": n, "at": note.get("at"), "all": True}
        except (OSError, ValueError):
            pass
    if not cut:
        if note and not st:
            forget_making()
        return None
    proj = (st or note).get("project") or ""
    return {"name": Path(proj).stem, "made": cut["made"], "total": cut["total"],
            "all_made": bool(cut["total"]) and cut["made"] >= cut["total"],
            "here": bool(st)}


def rest_of_run(st, s, progress, cancel, phase):
    """After the sounds are made: Astra hears it all together and sets the levels, and then,
    when "Go straight to my movie" is on, the Premiere copy is made."""
    import storysound as E
    if (st.get("listen") or {}).get("auto") is None:
        E.astra_mix(st, s, progress, cancel)
    A = st.get("astra") or {}                    # only when Astra really checked them
    if s.get("straight", True) and A.get("checked") and not A.get("why") and \
            not st.get("fal_out") and any(c.get("keep") and c.get("file") for c in st["cues"]):
        phase(3)                                 # no stop on the way: into the Premiere copy
        E.finish(st, s, progress, cancel)
        S.job.then = "done"


def carry_on(here=False):
    """Picks up the run that was cut off: what was made is used, the rest is made."""
    import storysound as E
    import ss_listen
    if S.job and not S.job.done:
        raise StoryError("StoryStudio is already working on something.")
    try:
        note = json.loads(_making_note().read_text(encoding="utf8"))
    except (OSError, ValueError):
        note = {}
    work = S.st["work"] if here and S.st else note.get("work")
    if not work or not Path(work, "state.json").exists():
        raise StoryError("There is nothing to carry on with.")
    st = E.load(work, "cues")
    making, s = st.get("making"), choices()
    if making and making.get("fal") and not E.uses_fal(dict(s, **(making.get("choices") or {}))):
        raise StoryError("These sounds were being made with Fal, and its key isn't in Settings "
                         "now. Add it there (the gear at the top), then press “Carry on”.")
    if not making and note.get("work") != work:
        raise StoryError("There is nothing to carry on with.")
    if making:
        s.update(making.get("choices") or {})
    whole = making.get("ids") is None if making else True
    if not (S.st and S.st.get("work") == work):  # from the start page: open its project too
        if not os.path.exists(st["project"]):
            raise StoryError("The project isn't where it was: " + st["project"] + ". Put it "
                             "back there, then press “Carry on”.")
        S.st = E.open_project(st["project"], st["seq_uid"])
        S.st["thumb"] = make_thumb(S.st)
    st["story"] = S.st.get("story") or st.get("story")
    st["thumb"] = S.st.get("thumb")
    view = project_view()
    view["cut_off"] = None
    cut = E.cut_off(work) or {"made": 0, "total": 0}
    S.st = st

    def go(progress, cancel, phase):
        phase(1)
        if making:
            if not st.get("picture") or not Path(st["picture"]).exists():
                progress(0.0, "Building the preview of your movie again…")
                import ss_media as M
                st["picture"] = M.build_picture(E._sequence(st), Path(st["work"]), lambda f: None)
            E.make_sounds(st, s, progress, cancel, resume=True)
        if whole:
            phase(2)
            rest_of_run(st, s, progress, cancel, phase)
    left = max(0, cut["total"] - cut["made"])
    secs = (E.estimate(st, s, n_cues=left)["sounds"] if left else 20) if making else 1
    return {"project": view, "job": run_job(
        "Carrying on with your sounds", safe_job(st, go, whole), "review",
        [1, secs + (astra_time(st) if making else 0), 60 * ss_listen.minutes(st),
         E.estimate(st, s, n_cues=0)["finish"]])}


def astra_time(st):
    """About how long Astra takes to check every sound and make some again, in seconds."""
    import ss_listen
    if ss_listen.known()["ok"] is False:
        return 0
    n = len(st.get("cues") or []) or max(8, st["duration"] / 5)
    return 60 + n * 5


def astra_view(st):
    """What Astra did with the sounds, for the top of the sounds page."""
    import storysound as E
    import ss_listen
    A = (st or {}).get("astra") or {}
    left = len(E.unheard(st)) if st else 0
    if not A and not (left and ss_listen.known()["have"]):
        return None
    by_id = {c["id"]: c for c in st.get("cues", [])}
    return {"model": A.get("model", ""), "why": A.get("why", ""), "left": left,
            "can": ss_listen.known()["have"], "checked": A.get("checked", 0),
            "missed": A.get("missed", 0), "levels": (st.get("listen") or {}).get("auto"),
            "remade": sum(1 for i in A.get("remade", []) if i in by_id),
            "removed": sum(1 for i in A.get("removed", []) if i in by_id and
                           not by_id[i].get("keep"))}


def outputs_view():
    st = S.st
    out = (st or {}).get("outputs") or {}
    return {"project": out.get("project", ""), "project_error": out.get("project_error", ""),
            "preview": media_url(out.get("preview")), "preview_file": out.get("preview", ""),
            "folder": out.get("folder", ""), "list": out.get("list", ""),
            "levels": (st or {}).get("levels", []), "mode": (st or {}).get("mode", ""),
            "snapshot_time": (st or {}).get("snapshot_time", ""),
            "overlay": out.get("overlay", ""), "lyrics": (st or {}).get("lyrics_text", ""),
            "source": (st or {}).get("project", ""), "seq_uid": (st or {}).get("seq_uid", ""),
            "video_out": out.get("video_out", ""), "video_source": (st or {}).get("video", ""),
            "spots": karaoke_spots(st), "astra": astra_view(st)}


def karaoke_spots(st):
    """How many places in the karaoke are worth a look on the fix-it page."""
    k = (st or {}).get("karaoke") or {}
    left = 0 if k.get("fixed") else len(k.get("left_out") or [])   # after her own fixes, the
    import ss_kedit as KE
    return len(k.get("extra") or []) + left + len(KE.long_lines(k)) + \
        sum(1 for l in k.get("lines") or [] if l.get("added"))        # lines out are her choice


# ---------------------------------------------------------------------------
# background jobs with progress and time left
# ---------------------------------------------------------------------------
class Job:
    def __init__(self, title, phases, then):
        self.title, self.then = title, then
        self.w = list(phases or [60.0])
        self.i, self.f, self.msg = 0, 0.0, "Starting…"
        self.t0 = self.pt0 = time.time()
        self.done = self.failed = False
        self.error, self.stop = "", False
        self.steps = []                 # finished step messages, for the list on screen

    def phase(self, i, seconds=None):
        self.i, self.f, self.pt0 = i, 0.0, time.time()
        if seconds is not None:
            self.w[i] = float(seconds)

    def progress(self, f, m):
        self.f = max(0.0, min(1.0, f))
        head = (m or "").split(":")[0].split("(")[0].rstrip("… .")
        if self.steps and self.steps[-1] != head and head:
            pass
        if head and (not self.steps or self.steps[-1] != head):
            self.steps.append(head)
            self.steps = self.steps[-8:]
        self.msg = m

    def overall(self):
        done = sum(self.w[:self.i]) + self.w[self.i] * self.f
        return done / max(1.0, sum(self.w))

    def left(self):
        spent = time.time() - self.pt0
        est = self.w[self.i] * (1 - self.f)
        if self.f > 0.08 and spent > 20:
            est = 0.3 * est + 0.7 * spent * (1 - self.f) / self.f
        return est + sum(self.w[self.i + 1:])

    def view(self):
        import storysound as E
        return {"title": self.title, "frac": self.overall(), "msg": self.msg,
                "left": E.nice_minutes(self.left()).capitalize() + " left",
                "steps": self.steps, "done": self.done, "failed": self.failed,
                "error": self.error, "then": self.then,
                "elapsed": int(time.time() - self.t0)}


def run_job(title, work, then, phases):
    if S.job and not S.job.done:
        raise StoryError("StoryStudio is already working on something.")
    job = Job(title, phases, then)
    S.job = job

    def show(msg):
        job.msg = msg

    def go():
        import ss_claude as C
        C.JOB[0] = {"show": show, "stopped": lambda: job.stop}   # a dropped connection is
        #                                                          waited out
        try:
            work(job.progress, lambda: job.stop, job.phase)
        except StoryError as ex:
            job.failed, job.error = True, str(ex)
            if str(ex) != "Stopped.":                # keep a note of what the user was told
                log("job stopped with a message:", title, "->", ex)
        except Exception:
            log_error("job " + title)
            job.failed = True
            job.error = ("Something went wrong. Details were saved to the log file in the "
                         "StoryStudio folder.")
        finally:
            C.JOB[0] = None
            job.done = True
            try:
                import storysound as E
                if S.st and S.st.get("stage") != "opened":   # nothing to keep from a
                    E.save(S.st)                             # project that was only opened
            except Exception:
                pass
    threading.Thread(target=go, daemon=True).start()
    return job.view()


# ---------------------------------------------------------------------------
# actions the window can ask for
# ---------------------------------------------------------------------------
def choices(opts=None):
    s = dict(S.settings)
    s.update({k: v for k, v in (opts or {}).items() if k in core.DEFAULTS or k in (
        "best_of", "hf_key", "add_music", "only_shots", "straight")})
    return s


def native_pick(title, types, initial=None):
    """A normal Windows file picker (the browser window can't give real file paths)."""
    import tkinter as tk
    from tkinter import filedialog
    if not PICK_LOCK.acquire(blocking=False):
        raise StoryError("A file window is already open. Choose a file there (it may be "
                         "behind this window), or close it, then try again.")
    try:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        root.lift()
        root.focus_force()
        try:
            f = filedialog.askopenfilename(title=title, filetypes=types,
                                           initialdir=initial or core.documents_dir())
        finally:
            root.destroy()
    finally:
        PICK_LOCK.release()
    return f


def native_folder(title, initial=None):
    """A normal Windows "choose a folder" window."""
    import tkinter as tk
    from tkinter import filedialog
    if not PICK_LOCK.acquire(blocking=False):
        raise StoryError("A file window is already open. Choose there (it may be behind this "
                         "window), or close it, then try again.")
    try:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        root.lift()
        root.focus_force()
        try:
            return filedialog.askdirectory(title=title, mustexist=True,
                                           initialdir=initial or core.documents_dir())
        finally:
            root.destroy()
    finally:
        PICK_LOCK.release()


def make_thumb(st):
    """A frame from the middle of the movie, for the project card."""
    try:
        import storysound as E
        import ss_premiere as P
        seq = E._sequence(st)
        segs = [s for s in P.picture_segments(seq) if s[2] is not None and
                Path(s[2]["file"]).suffix.lower() not in P.IMAGE_EXTS]
        if not segs:
            return ""
        a, b, it = segs[len(segs) // 3]
        t = it["src_in"] + (b - a) / 2 * it["speed"]
        out = Path(st["work"]) / "thumb.jpg"
        core.run([core.ffmpeg(), "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", it["file"],
                  "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "4", out])
        return str(out)
    except Exception:
        log_error("thumb")
        return ""


def api(name, a):
    import storysound as E
    if name == "hello":
        return {"settings": {k: S.settings.get(k) for k in (
                    "busy", "add_music", "use_local", "use_freesound", "best_of",
                    "sound_source", "fal_limit", "straight", "karaoke_rows", "karaoke_style", "karaoke_color",
                    "karaoke_highlight")},
                "has_fs_key": bool(S.settings.get("freesound_key")),
                "has_hf_key": bool(S.settings.get("hf_key")),
                "has_fal_key": bool(S.settings.get("fal_key")),
                "recent": [{"path": p, "name": Path(p).stem, "folder": Path(p).parent.name}
                           for p in S.settings.get("recent", []) if os.path.exists(p)],
                "project": project_view(), "cut_off": cut_off_view(), "ai": ai_view(), "needs": missing_tools(),
                "shotlists": shot_lists(),
                "job": S.job.view() if S.job and not S.job.done else None}
    if name == "setup_tools":
        def work(progress, cancel, phase):
            need = missing_tools()
            if "ffmpeg" in need:
                progress(0.0, "Downloading ffmpeg, the free tool that reads video…")
                core.download_ffmpeg(lambda f: progress(
                    0.2 * f, "Downloading ffmpeg, the free tool that reads video…"))
            if "speech" in need:
                import ss_media as M
                progress(0.2, "Downloading the speech model that hears the words…")
                M.download_speech_model(lambda f: progress(
                    0.2 + 0.8 * f, "Downloading the speech model that hears the words…"))
            progress(1.0, "StoryStudio is ready.")
        return {"job": run_job("Getting StoryStudio ready", work, "home", [240])}
    if name == "ai_status":
        import ss_gpt as G
        v = ai_view()
        v["chatgpt"] = G.status()
        try:                                     # a sign-in may change who can listen
            import ss_listen
            ss_listen.forget()
        except Exception:
            pass
        import ss_claude as C
        v["claude_state"] = C.status()
        v["chatgpt_models"] = G.models()         # asked from the ChatGPT program: always current
        v["model_name"] = ai_view()["model_name"]    # (now that the list has the names)
        return {"ai": v}
    if name == "ai_model":
        which = "chatgpt_model" if a.get("which") == "chatgpt" else "claude_model"
        m = str(a.get("model") or "").strip()
        if m and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,79}", m):
            raise StoryError("That doesn't look like a model's name. Use the name exactly as "
                             "Claude or ChatGPT writes it, for example claude-opus-5-5.")
        S.settings[which] = m
        core.save_settings(S.settings)
        return {"ai": ai_view()}
    if name == "ai_choose":
        S.settings["ai"] = a.get("choice", "auto")
        core.save_settings(S.settings)
        return {"ai": ai_view()}
    if name == "ai_install_chatgpt":
        import ss_gpt as G
        return {"job": run_job("Setting up ChatGPT", lambda p, c, ph: G.install(p), "home",
                               [90])}
    if name == "ai_sign_in_claude":
        import ss_claude as C
        C.open_sign_in()
        return {"ok": True}
    if name == "ai_sign_in_chatgpt":
        import ss_gpt as G
        G.open_sign_in()
        return {"ok": True}
    if name == "pick_project":
        f = native_pick("Choose your Premiere project", [("Premiere projects", "*.prproj")],
                        S.settings.get("last_folder"))
        if not f:
            return {"project": project_view()}
        a = {"path": f}
        name = "open_project"
    if name == "open_project":
        path = a["path"]
        S.settings["last_folder"] = str(Path(path).parent)
        S.st = E.open_project(path, a.get("seq_uid"),
                              a.get("snap") if a.get("seq_uid") and S.st else None)
        S.st["thumb"] = make_thumb(S.st)
        recent_add(str(Path(path).resolve()))
        return {"project": project_view()}
    if name == "pick_video":
        import ss_karaoke as K
        f = native_pick("Choose your video", [("Videos", K.VIDEO_FILES), ("All", "*.*")],
                        S.settings.get("last_video_folder") or S.settings.get("last_folder"))
        if not f:
            return {"video": None}
        a = {"path": f}
        name = "open_video"
    if name == "open_video":
        import ss_karaoke as K
        st = K.open_video(a["path"])
        S.settings["last_video_folder"] = str(Path(a["path"]).parent)
        core.save_settings(S.settings)
        S.st = st
        return {"video": {"name": Path(st["video"]).name, "path": st["video"],
                          "duration": fmt_time(st["duration"]),
                          "size": f"{st['width']}×{st['height']}",
                          "previous_karaoke": had_karaoke(st),
                          "thumb": media_url(st.get("thumb"))}}
    if name == "pick_story":
        f = native_pick("Choose your story or script",
                        [("Story or script", "*.docx *.txt *.md *.rtf *.pdf"), ("All", "*.*")],
                        str(Path(S.st["project"]).parent) if S.st else None)
        if f and S.st:
            S.st["story"] = f
        return {"project": project_view()}
    if name == "estimate":
        if not S.st:
            return {}
        e = E.estimate(S.st, choices(a), gpu_gb=a.get("gpu"))
        total = e["prepare"] + e["plan"] + e["sounds"] + e["finish"]
        return {"text": E.nice_minutes(total), "sounds": e["n"], "busy_gpu": e["busy_gpu"],
                "shots": e.get("shots"), "limit": e.get("limit"),
                "full_cost": round(e["full_cost"], 2) if e.get("full_cost") else None,
                "share": e.get("share"),
                "cost": round(e["cost"], 2) if "cost" in e else None}
    if name == "save_settings":
        for k in ("busy", "add_music", "use_local", "use_freesound", "best_of", "sound_source",
                  "straight"):
            if k in a:
                S.settings[k] = a[k]
        if "fal_limit" in a:
            try:
                S.settings["fal_limit"] = max(0.0, round(float(a["fal_limit"] or 0), 2))
            except (TypeError, ValueError):
                S.settings["fal_limit"] = 0.0
        fal = None
        if a.get("fal_key"):                       # cleaned up, and tried with Fal first
            import ss_fal
            key = ss_fal.clean_key(a["fal_key"])
            state, msg = ss_fal.check_key(key)
            fal = {"state": state, "message": msg}
            log("fal key check:", state)
            if state != "bad":
                S.settings["fal_key"] = key
        for k in ("freesound_key", "hf_key"):
            if a.get(k) is not None and a.get(k) != "":
                S.settings[k] = a[k].strip()
        core.save_settings(S.settings)
        try:                                       # really written to the settings file?
            if fal and fal["state"] != "bad" and \
                    core.load_settings().get("fal_key") != S.settings.get("fal_key"):
                fal = {"state": "bad", "message": "StoryStudio couldn't save the key on this "
                       "computer (its settings file couldn't be written)."}
        except Exception:
            pass
        return {"ok": True, "fal": fal}
    if name == "start_sounds":
        api("save_settings", a)
        st, s = S.st, choices(a)
        fresh_copy(st)
        est = E.estimate(st, s)

        def work(progress, cancel, phase):
            phase(0)
            E.analyze(st, s, progress, cancel)
            phase(1, E.estimate(st, s, n_cues=len(st["cues"]))["sounds"] + astra_time(st))

            def rest():
                E.make_sounds(st, s, progress, cancel)
                phase(2)                         # Astra hears it all together: the levels
                rest_of_run(st, s, progress, cancel, phase)
            safe_job(st, rest, True)()
        import ss_listen
        return {"job": run_job("Finding sounds for your movie", work, "review",
                               [est["prepare"] + est["plan"], est["sounds"] + astra_time(st),
                                60 * ss_listen.minutes(st), est["finish"]])}
    if name == "start_fix_audio":
        api("save_settings", {k: v for k, v in a.items() if not k.startswith("fix_")})
        if not a.get("fix_chosen"):
            a = dict(a, fix_clean=False, fix_recheck=False)
        st, s = S.st, choices(a)
        fresh_copy(st)
        e = E.estimate(st, s, n_cues=0)
        import ss_listen                         # the hearing model listens every time
        return {"job": run_job("Fixing the audio",
                               lambda p, c, ph: E.fix_audio(st, s, p, c), "done",
                               [e["prepare"] + e["finish"] + 60 + 60 * ss_listen.minutes(st)])}
    if name == "pick_lyrics":
        f = native_pick("Choose the lyrics", [("Lyrics", "*.txt *.docx *.md *.rtf *.pdf *.srt "
                                                          "*.lrc *.vtt"),
                                              ("All", "*.*")],
                        str(Path(S.st["project"]).parent) if S.st else None)
        return {"text": core.read_story(f) if f else ""}
    if name == "karaoke_sample":
        import base64
        import ss_karaoke as K
        st = S.st or {}
        s = dict(S.settings, **{k: a[k] for k in ("karaoke_rows", "karaoke_style",
                                                  "karaoke_color", "karaoke_highlight") if k in a})
        out = core.APP_DATA / "karaoke_sample.jpg"
        K.sample(st, s, out)
        return {"image": "data:image/jpeg;base64," + base64.b64encode(out.read_bytes()).decode()}
    if name == "start_karaoke":
        import ss_karaoke as K
        st, s = S.st, choices()
        if st and not st.get("video"):
            fresh_copy(st)
        text = a.get("lyrics", "")
        if not K.parse_lyrics(text):
            raise StoryError("Please paste the song's lyrics first.")
        st["lyrics_text"] = text
        for k in ("karaoke_rows", "karaoke_style", "karaoke_color",
                  "karaoke_highlight"):                       # remembered for next time
            if a.get(k) is not None:
                S.settings[k] = s[k] = a[k]
        core.save_settings(S.settings)
        est = 40 + st["duration"] * 0.6 + (0 if st.get("picture") else 30)
        return {"job": run_job("Making karaoke lyrics",
                               lambda p, c, ph: K.karaoke(st, s, text, p, c), "done", [est])}
    # --- the karaoke fix-it page: fix one line at a time, then make only the lyrics video
    if name == "kedit_open":
        import ss_kedit as KE
        st = S.st
        if st and not (st.get("karaoke") or {}).get("lines") and had_karaoke(st):
            prev = E.load(st["work"])                 # the karaoke made last time
            prev["thumb"] = st.get("thumb")
            S.st = st = prev
        KE._check(st)
        if not KE.ready(st):
            return {"job": run_job("Getting the lyrics ready to fix",
                                   lambda p, c, ph: KE.prepare(st, p, c), "kedit",
                                   [20 + st["duration"] * 0.15])}
        return {"kedit": KE.view(st, choices(), media_url)}
    if name == "kedit_line":
        import ss_kedit as KE
        words = a.get("words") or KE.words_of(a.get("text", ""))
        return {"words": KE.align_line(S.st, words, a.get("t0", 0), a.get("t1", 0))}
    if name == "kedit_span":                          # several lines, one after another
        import ss_kedit as KE
        return {"lines": KE.place_lines(S.st, a.get("texts") or [], a.get("t0", 0),
                                        a.get("t1", 0), a.get("rows"))}
    if name == "kedit_guess":                         # what seems to be sung in a stretch
        import ss_kedit as KE
        return {"guess": KE.guess(S.st, a.get("t0", 0), a.get("t1", 0))}
    if name == "kedit_save":
        import ss_kedit as KE
        st, s = S.st, choices()
        if S.job and not S.job.done:
            raise StoryError("StoryStudio is already working on something. Save when it has "
                             "finished.")
        KE.save(st, a.get("lines"), a.get("left"), a.get("extra"))
        fresh_copy(st)
        est = 20 + st["duration"] * 0.35
        return {"job": run_job("Making the lyrics video again",
                               lambda p, c, ph: KE.remake(st, s, p, c), "done", [est])}
    # --- script builder (no Premiere project needed) ---------------------------------
    if name == "guide":
        import ss_craft
        return {"lessons": [{"title": t, "text": x} for t, x in ss_craft.LESSONS]}
    if name == "sb_styles":
        import ss_script as SB
        import ss_makers as MK
        return {"styles": SB.styles()["styles"], "aspects": list(SB.ASPECTS),
                "recent": SB.recent(), "makers": MK.menu(),
                "maker": S.settings.get("video_maker") or MK.DEFAULT}
    if name == "sb_style_pics":
        f = Path(__file__).with_name("ss_style_pics.json")
        try:
            return {"pics": json.loads(f.read_text(encoding="utf8"))}
        except (OSError, ValueError):
            return {"pics": {}}
    if name == "sb_save_style":
        import ss_script as SB
        sid = SB.save_style(a.get("name"), a.get("style"), a.get("clean", ""))
        return {"id": sid, "styles": SB.styles()["styles"]}
    if name == "sb_delete_style":
        import ss_script as SB
        SB.delete_style(a.get("id", ""))
        return {"styles": SB.styles()["styles"]}
    if name == "sb_pick_text":
        story = a.get("kind") == "story"
        f = native_pick("Choose the story script" if story else "Choose the lyrics",
                        [("Scripts and lyrics", "*.docx *.txt *.md *.rtf *.pdf"),
                         ("All", "*.*")], S.settings.get("last_folder"))
        if not f:
            return {"text": ""}
        S.settings["last_folder"] = str(Path(f).parent)
        return {"text": core.read_story(f), "name": Path(f).stem}
    if name == "sb_pick_song":
        f = native_pick("Choose the song", [("Songs", "*.mp3 *.wav *.m4a *.aac *.flac *.ogg"),
                                            ("All", "*.*")], S.settings.get("last_folder"))
        if not f:
            return {"seconds": 0}
        S.settings["last_folder"] = str(Path(f).parent)
        return {"seconds": round(float(core.probe(f).get("duration") or 0), 1),
                "name": Path(f).stem}
    if name == "sb_brainstorm":
        import ss_script as SB
        return {"ideas": SB.brainstorm(a.get("text", ""), a.get("notes", ""),
                                       a.get("style_name", ""),
                                       onscreen=a.get("onscreen") or "auto")}
    if name == "sb_cast":
        import ss_script as SB
        return {"characters": SB.suggest_cast(a)}
    if name == "sb_talk":
        import ss_script as SB
        return SB.talk(a.get("spec") or {}, a.get("rounds") or [])
    if name == "sb_start":
        import math
        import ss_script as SB
        spec = dict(a)
        if spec.get("kind") == "story":
            secs = len((spec.get("text") or "").split()) / SB.WORDS_PER_SEC
            clip = 8
        elif spec.get("kind") == "cartoon":
            secs, clip = float(spec.get("cartoon_seconds") or 90), int(spec.get("clip") or 5)
        else:
            secs, clip = float(spec.get("song_seconds") or 0), int(spec.get("clip") or 8)
        shots = secs / clip * (1 + SB.EXTRA)
        est = 70 + 65 * math.ceil(max(1, shots) / 24)

        if spec.get("maker"):
            S.settings["video_maker"] = spec["maker"]
            core.save_settings(S.settings)

        def work(progress, cancel, phase):
            S.sb = SB.build(spec, progress, cancel)
        return {"job": run_job("Planning your shots", work, "script", [est])}
    if name == "sb_result":
        import ss_script as SB
        return {"result": S.sb, "shot_types": SB.type_menu()}
    if name == "sb_clips_pick":
        if not S.sb:
            raise StoryError("The shot list isn't open any more. Open it again, then try once "
                             "more.")
        f = native_folder("Choose the folder with your pictures and clips",
                          S.sb.get("clip_folder") or S.settings.get("last_clip_folder"))
        if f:
            S.settings["last_clip_folder"] = str(Path(f).parent)
            core.save_settings(S.settings)
        return {"folder": f or ""}
    if name == "sb_clips_check":
        import ss_clips as K
        if not S.sb:
            raise StoryError("The shot list isn't open any more. Open it again, then try once "
                             "more.")
        r, folder = S.sb, a.get("folder") or S.sb.get("clip_folder") or ""
        found, _, _ = K.find_files(r, folder)
        n = sum(len(v) for v in found.values())
        if not n:
            raise StoryError("StoryStudio didn't find any pictures or clips with a shot number "
                             "in their name in that folder. Name them like “shot 5.png” and "
                             "“shot 5.mp4”.")

        def work(progress, cancel, phase):
            K.check(r, folder, progress, cancel, again=bool(a.get("again")))
        return {"job": run_job("Looking at your pictures and clips", work, "script",
                               [20 + n * 1.2 + (n // 15 + 1) * 45])}
    if name == "place_folder":
        import ss_place as PL
        f = native_folder("Choose the folder with your clips",
                          S.settings.get("last_clip_folder"))
        if not f:
            return {"folder": ""}
        S.settings["last_clip_folder"] = str(Path(f).parent)
        core.save_settings(S.settings)
        return PL.folder_view(f)
    if name == "place_sound":
        f = native_pick("Choose the narration or the song",
                        [("Sound", "*.mp3 *.wav *.m4a *.aac *.flac *.ogg *.wma *.aif *.aiff"),
                         ("All", "*.*")], a.get("folder") or S.settings.get("last_folder"))
        return {"path": f or "", "name": Path(f).name if f else ""}
    if name == "place_voices":
        import ss_place as PL
        f = native_folder("Choose the folder with the voice files", a.get("folder") or
                          S.settings.get("last_clip_folder"))
        if not f:
            return {"path": ""}
        v = PL.voices_view(f)
        if not v["count"]:
            raise StoryError("There are no sound files in that folder.")
        return v
    if name == "place_start":
        import ss_place as PL
        spec = {k: a.get(k) or "" for k in ("folder", "script", "audio", "voices", "kind",
                                            "title")}
        found = PL.look(spec["folder"])[0] if spec["folder"] else []
        if not found:
            raise StoryError("StoryStudio didn't find any clips with a shot number in their "
                             "name in that folder. Name them like “Shot 5.mp4”.")
        n = len(found)
        sound = 0.0
        if spec["voices"]:
            sound = 60.0 * PL.voices_view(spec["voices"])["count"]      # a guess: long enough
        elif spec["audio"]:
            try:
                sound = float(core.probe(spec["audio"]).get("duration") or 0)
            except Exception:
                sound = 0.0

        def work(progress, cancel, phase):
            S.sb = PL.build(spec, progress, cancel)
        return {"job": run_job("Placing your clips", work, "script",
                               [15 + n * 0.6 + (90 + n * 2 if spec["script"] else 0)
                                + sound * 0.12])}
    if name == "sb_roughcut":
        import ss_roughcut as RC
        if not S.sb:
            raise StoryError("The shot list isn't open any more. Open it again, then try once "
                             "more.")
        res = RC.build(S.sb, a.get("folder") or S.sb.get("clip_folder") or "")
        return {"rough": res, "result": S.sb}
    if name == "reveal":
        p = a.get("path")
        if not p or not os.path.exists(p):
            raise StoryError("That file isn't there any more. It may have been moved, renamed "
                             "or still be syncing.")
        subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])
        return {"ok": True}
    if name == "sb_shot_type":
        import ss_script as SB
        if not S.sb:
            raise StoryError("The shot list isn't open any more. Open it again from the "
                             "script builder, then try once more.")
        return SB.set_type(S.sb, a.get("n", 0), a.get("code", ""))
    if name == "sb_redo":
        import ss_script as SB
        if not S.sb:
            raise StoryError("The shot list isn't open any more. Open it again from the "
                             "script builder, then try once more.")
        which, n, note = a.get("which", "picture"), a.get("n", 0), a.get("note", "")
        log("script builder: new version", which, n, repr(note)[:200])
        if which == "end":                         # a shot's end picture
            import ss_makers as MK
            return {"shot": MK.end_picture(S.sb, n, note)}
        if which == "character":                   # also updates every shot they're in
            r = S.sb
            c = r["characters"][int(n)]
            k = sum(1 for s in r["shots"] if c["name"] in s.get("characters", []))

            def work(progress, cancel, phase):
                progress(0.05, f"Writing a new look for {c['name']}…")
                SB.redo(r, n, which, note, progress)
            return {"job": run_job(f"Updating {c['name']}", work, "script",
                                   [25 + 25 * (1 + k // 12)])}
        out = SB.redo(S.sb, n, which, note)
        log("script builder: new version done", which, n)
        return out
    if name in ("sb_maker", "sb_ends", "sb_end", "sb_end_remove"):
        import ss_makers as MK
        if not S.sb:
            raise StoryError("The shot list isn't open any more. Open it again, then try once "
                             "more.")
        if name == "sb_maker":
            out = MK.set_maker(S.sb, a.get("maker", ""))
            S.settings["video_maker"] = out["maker"]
            core.save_settings(S.settings)
            return out
        if name == "sb_end":
            return MK.end_picture(S.sb, a.get("n", 0), a.get("note", ""))
        if name == "sb_end_remove":
            return MK.remove_end(S.sb, a.get("n", 0))
        r = S.sb
        n = sum(1 for x in r.get("shots", []) if not x.get("end_prompt"))

        def work(progress, cancel, phase):
            MK.end_pictures(r, progress, cancel)
        return {"job": run_job("Finding shots that need an end picture", work, "script",
                               [30 + 25 * (n // 30)])}
    if name == "yt_open":
        import ss_youtube as YT
        if a.get("from") == "project":
            if not S.st:
                raise StoryError("Open your Premiere project first.")
            fresh_copy(S.st)                         # as last saved in Premiere
            name_ = Path(S.st["project"]).stem
            src = YT.source_from_project(S.st)
            sl = YT.find_shotlist(src["title"]) or YT.find_shotlist(name_)
            if sl:
                src = YT.source_from_project(S.st, sl)
        else:
            if not S.sb:
                raise StoryError("The shot list isn't open any more. Open it again, then try "
                                 "once more.")
            src = YT.source_from_shotlist(S.sb)
        old = None if a.get("fresh") else YT.load(src["title"])
        if old:
            S.yt = old
            return {"youtube": old}

        def work(progress, cancel, phase):
            S.yt = YT.make(src, progress)
        return {"job": run_job("Writing your YouTube details", work, "youtube", [45])}
    if name == "yt_result":
        return {"youtube": S.yt}
    if name == "yt_ai_line":
        import ss_youtube as YT
        if not S.yt:
            raise StoryError("Open the YouTube helper again, then try once more.")
        return {"youtube": YT.set_ai_line(S.yt, bool(a.get("keep")))}
    if name == "yt_thumb_pick":
        f = native_pick("Choose your thumbnail picture",
                        [("Pictures", "*.jpg *.jpeg *.png *.webp"), ("All files", "*.*")],
                        S.settings.get("last_thumb_folder"))
        if f:
            S.settings["last_thumb_folder"] = str(Path(f).parent)
            core.save_settings(S.settings)
        return {"path": f or ""}
    if name == "yt_thumb":
        import ss_youtube as YT
        if not S.yt:
            raise StoryError("Open the YouTube helper again, then try once more.")
        if not a.get("path") or not os.path.exists(a["path"]):
            raise StoryError("That picture isn't there any more.")
        YT.check_thumbnail(S.yt, a["path"])
        return {"youtube": S.yt}
    if name == "sb_open":
        import ss_script as SB
        log("script builder: open", a.get("path", ""))
        try:
            S.sb = SB.load(a["path"])
        except (OSError, ValueError, KeyError):
            log_error("sb_open")
            raise StoryError("That shot list couldn't be opened. It may have been moved or "
                             "renamed.")
        return {"result": S.sb, "shot_types": SB.type_menu()}
    if name == "update_check":
        import ss_update
        info = ss_update.check(timeout=10, patient=True)
        here = ss_update.local_version()
        if not info and here != RUN_VERSION:     # installed by another launch: just restart
            info = {"version": here, "notes": "It's already downloaded: StoryStudio just needs "
                    "to start again."}
        busy = (S.job is not None and not S.job.done) or S.asking > 0
        return {"update": {"version": info["version"], "notes": info.get("notes", "")}
                if info else None, "current": RUN_VERSION, "error": ss_update.LAST.get("error", ""),
                "auto": bool(info) and here != RUN_VERSION and not busy}
    if name == "update_now":
        import ss_update
        if (S.job and not S.job.done) or S.asking > 0:
            raise StoryError("StoryStudio is busy. Update when it has finished.")
        info = ss_update.check(timeout=15, patient=True)
        installed = ss_update.local_version()
        if not info and ss_update.LAST.get("error"):
            raise StoryError("StoryStudio couldn't check for a new version: "
                             f"{ss_update.LAST['error']}. Try again in a little while.")
        if not info and installed == RUN_VERSION:
            return {"ok": False, "message": "You already have the newest version."}
        if not info:                             # a newer version is installed, not running
            info = {"version": installed}
        elif not ss_update.apply(info):
            raise StoryError("The update couldn't be downloaded. Check the internet and try "
                             "again; your StoryStudio still works as it is.")
        log("updated to", info["version"], "- restarting")
        try:                                  # so the new version reopens what was open
            st = S.st if S.st and not S.st.get("video") else {}
            (core.APP_DATA / "resume.json").write_text(json.dumps({
                "page": str(a.get("page") or ""), "at": time.time(),
                "project": st.get("project", ""), "seq_uid": st.get("seq_uid", ""),
                "shot_list": ((S.sb or {}).get("files") or {}).get("json", "")}),
                encoding="utf8")
        except Exception:
            log_error("resume note")
        S.restart = True
        return {"ok": True, "version": info["version"]}
    if name == "resume":
        # after "Update now": go back to the shot list, the sounds or the project that was
        # open (the note is used once, and only if it is fresh)
        f = core.APP_DATA / "resume.json"
        try:
            note = json.loads(f.read_text(encoding="utf8"))
            f.unlink()
        except (OSError, ValueError):
            return {"view": ""}
        if time.time() - float(note.get("at") or 0) > 900:
            return {"view": ""}
        page, proj, sl = note.get("page"), note.get("project") or "", note.get("shot_list") or ""
        try:
            if page == "script" and sl and os.path.exists(sl):
                import ss_script as SB
                S.sb = SB.load(sl)
                return {"view": "script", "result": S.sb, "shot_types": SB.type_menu()}
            if page in ("project", "review", "done", "feedback", "audit") and proj and \
                    os.path.exists(proj):
                S.st = E.open_project(proj, note.get("seq_uid") or None)
                S.st["thumb"] = make_thumb(S.st)
                view = project_view()
                if page == "audit":
                    prev = E.load(S.st["work"], "audit")
                    if (prev.get("audit") or {}).get("shots"):
                        prev["thumb"] = S.st.get("thumb")
                        S.st = prev
                        return {"view": "audit", "project": view, "audit": audit_view()}
                if page in ("review", "done") and view.get("previous"):
                    prev = E.load(S.st["work"], "cues")
                    prev["story"] = S.st.get("story") or prev.get("story")
                    prev["thumb"] = S.st.get("thumb")
                    S.st = prev
                    return {"view": "review", "project": view, "review": review_view()}
                return {"view": "project", "project": view}
        except StoryError as e:
            log("resume skipped:", e)
        except Exception:
            log_error("resume")
        return {"view": ""}
    if name == "client_error":
        log("window problem:", str(a.get("msg", ""))[:3000])
        return {"ok": True}
    if name == "start_feedback":
        import math
        import ss_feedback as F
        st, s = S.st, choices()
        kind = a.get("kind") or "auto"
        focus = "timing" if a.get("focus") == "timing" else "all"
        use_claude = bool(a.get("claude", True)) or focus == "timing"
        dur = st["duration"]
        est = 25 + dur * 0.12 + (0 if st.get("picture") or st.get("export") else dur * 0.35)
        n_shots = (st.get("info") or {}).get("shots") or max(4, round(dur / 5))
        if use_claude and focus != "timing":
            est += 20 + 75 * math.ceil(dur / (160 if dur <= 420 else 320))
        if use_claude:                              # the shot-by-shot timing look
            est += 20 + n_shots * 0.6 + math.ceil(math.ceil(n_shots / 6) / 3) * 45 + 30
        st["feedback_dirty"] = False
        fresh_copy(st)
        return {"job": run_job("Checking your timing and pacing" if focus == "timing"
                               else "Watching your edit",
                               lambda p, c, ph: F.feedback(st, s, p, c, kind, use_claude, focus),
                               "feedback", [est])}
    if name == "feedback":
        return {"feedback": feedback_view()}
    # --- story check -----------------------------------------------------------------
    if name == "start_audit":
        import math
        import ss_audit as A
        st = S.st
        if not st or st.get("video"):
            raise StoryError("Open your Premiere project first.")
        fresh_copy(st)
        dur = st["duration"]
        est = (40 + dur * 0.15 + (0 if st.get("picture") or st.get("export") else dur * 0.35)
               + 30 + 90 * math.ceil(math.ceil(dur / 120) / 3) + 150)
        return {"job": run_job("Checking your story",
                               lambda p, c, ph: A.audit(st, choices(), p, c), "audit", [est])}
    if name == "audit":
        return {"audit": audit_view()}
    if name == "audit_prepare":                # "Tell StoryStudio what to fix", no check yet
        import ss_audit as A
        st = S.st
        if not st or st.get("video"):
            raise StoryError("Open your Premiere project first.")

        fresh_copy(st)

        def work(progress, cancel, phase):
            A.prepare(st, progress, cancel)
            st["stage"] = "audit"
            E.save(st)
        return {"job": run_job("Getting your video ready", work, "audit",
                               [40 + st["duration"] * (0.1 if st.get("picture") or
                                                       st.get("export") else 0.5)])}
    if name == "where_sounds":                 # the project this movie's sounds were made for
        import ss_audit as A
        st = S.st
        if not st or st.get("video"):
            return {"project": ""}
        proj, _ = A.sound_home(dict(st, project=a.get("path") or st["project"]))
        return {"project": proj or ""}
    if name == "new_shots":                    # shots added since the sounds were made
        import storysound as E
        import ss_audit as A
        st = S.st
        if not st or st.get("video"):
            raise StoryError("Open your Premiere project first.")
        fresh_copy(st)
        shots = A.new_shots(st, E._sequence(st))
        if shots is None:
            return {"none_yet": True, "shots": []}
        return {"shots": [{"start": round(x["start"], 3), "end": round(x["end"], 3),
                           "name": x["name"], "time": fmt_time(x["start"]),
                           "length": round(x["end"] - x["start"], 1)} for x in shots]}
    if name == "sound_prompts":                # every sound's prompts, all runs
        import ss_change as CH
        st = S.st
        if not st or st.get("video"):
            raise StoryError("Open your Premiere project first.")
        rows = CH.prompt_list(st)
        if not rows:
            raise StoryError("StoryStudio hasn't made any sounds for this video yet.")
        return {"title": st["seq_name"], "rows": rows}
    if name == "save_prompts":
        import ss_change as CH
        path = CH.write_prompt_list(S.st)
        os.startfile(path)
        return {"path": path}
    if name == "sounds_at":                    # "change a sound I don't like"
        import ss_change as CH
        st = S.st
        if not st or st.get("video"):
            raise StoryError("Open your Premiere project first.")
        t = CH.parse_time(a.get("time"), st.get("fps") or 24, st.get("duration"))
        return {"t": t, "time": fmt_time(t), "sounds": CH.sounds_at(st, t)}
    if name == "change_sound":
        import ss_change as CH
        st = S.st
        if not st or st.get("video"):
            raise StoryError("Open your Premiere project first.")
        act, t = a.get("action"), a.get("t")
        args = (a.get("id"), act, t, str(a.get("note") or "").strip())
        kw = {"name": str(a.get("name") or ""), "start": a.get("start")}
        if act != "remake":
            return CH.change(st, *args, **kw)
        s = choices()
        def work(p, c, ph):
            st["last_change"] = CH.change(st, *args, settings=s, progress=p, cancel=c, **kw)
        st.pop("last_change", None)
        return {"job": run_job("Making a better sound", work, "change_sound", [150])}
    if name == "last_change":
        return (S.st or {}).get("last_change") or {}
    if name == "line_up_sounds":               # after moving shots in Premiere
        import ss_audit as A
        st = S.st
        if not st or st.get("video"):
            raise StoryError("Open your Premiere project first.")
        fresh_copy(st)
        res = A.line_up(st, restore=a.get("restore") or False)
        for m in res["missing"] + res["removed_list"]:
            m["time"] = fmt_time(m["at"])
        for m in res["moved_list"]:
            m["from_time"], m["to_time"] = fmt_time(m["from"]), fmt_time(m["to"])
        return res
    if name == "forget_missing":               # "I took those out myself": don't list them again
        import ss_change as CH
        for n in a.get("names") or []:
            CH.remember(S.st["seq_uid"], str(n), "", "taken out in Premiere")
        return {"ok": True}
    if name == "open_previous_audit":
        prev = E.load(S.st["work"], "audit")
        if not (prev.get("audit") or {}).get("shots"):
            raise StoryError("There's no story check from last time for this project.")
        prev["thumb"] = S.st.get("thumb")
        S.st = prev
        return {"audit": audit_view()}
    if name == "audit_ask":
        import ss_audit as A
        st = S.st
        if not st or st.get("video"):
            raise StoryError("Open your Premiere project first.")
        text, at = str(a.get("text") or "").strip(), a.get("at")
        if not text:
            raise StoryError("Type what you'd like better first.")
        ready = bool((st.get("audit") or {}).get("shots")) and \
            os.path.exists(st.get("picture") or "")
        est = 70 + (0 if ready else 30 + st["duration"] * 0.4)
        return {"job": run_job("Looking at what you said",
                               lambda p, c, ph: A.ask(st, text, at, p, c), "audit", [est])}
    if name == "audit_add_sound":
        import ss_audit as A
        res = A.add_sound(S.st, a.get("ref", ""), a.get("k", 0))
        return dict(res, audit=audit_view())
    if name == "audit_to_shotlist":
        import ss_audit as A
        res = A.to_shot_list(S.st, a.get("ref", ""), a.get("k", 0))
        S.sb = None                                # opened again fresh when she goes there
        return dict(res, audit=audit_view())
    if name == "open_previous_feedback":
        prev = E.load(S.st["work"], "feedback")
        if not prev.get("feedback"):
            raise StoryError("There's no feedback from last time for this project.")
        prev["thumb"] = S.st.get("thumb")
        S.st = prev
        return {"feedback": feedback_view()}
    if name == "fb_toggle":
        n = next(x for x in S.st["feedback"]["notes"] if x["id"] == a["id"])
        n["keep"] = bool(a.get("keep", not n.get("keep", True)))
        S.st["feedback_dirty"] = True
        E.save(S.st)
        return {"note": note_view(n), "dirty": True}
    if name == "fb_prompts":                    # full prompts for the clips to make again
        import math
        import ss_audit as A
        st = S.st
        if not (st or {}).get("feedback"):
            raise StoryError("Open the feedback first.")
        k = len(A.redo_notes(st["feedback"]))
        if not k:
            raise StoryError("There are no clips to make again in these notes.")
        est = 20 + 3 * k + 70 * math.ceil(math.ceil(k / 5) / 3)
        return {"job": run_job("Writing the prompts",
                               lambda p, c, ph: A.redo_prompts(st, p, c), "fb_prompts", [est])}
    if name == "fb_to_shotlist":
        import ss_audit as A
        res = A.to_shot_list(S.st, a.get("ref", ""), a.get("k", 0))
        S.sb = None
        return dict(res, feedback=feedback_view())
    if name == "fb_retime":
        import ss_feedback as F
        if (S.st.get("feedback") or {}).get("kind") != "cartoon":
            raise StoryError("StoryStudio only makes timing changes itself on silent cartoons, "
                             "where nothing has to stay in step with a song or narration.")
        res = F.retime(S.st)
        return {"project": res["project"], "changed": res["changed"],
                "shorter": res["shorter"], "skipped": res["skipped"],
                "feedback": feedback_view()}
    if name == "fb_save":
        import ss_feedback as F
        F.write_outputs(S.st)
        S.st["feedback_dirty"] = False
        E.save(S.st)
        return {"feedback": feedback_view()}
    if name == "open_previous":
        prev = E.load(S.st["work"], "cues")
        prev["story"] = S.st.get("story") or prev.get("story")
        prev["thumb"] = S.st.get("thumb")
        S.st = prev
        return {"review": review_view()}
    if name == "review":
        return {"review": review_view()}
    if name == "job":
        return {"job": S.job.view() if S.job else None}
    if name == "stop":
        if S.job:
            S.job.stop = True
        return {"ok": True}
    # --- review page actions on one sound ---------------------------------------------
    if name in ("toggle", "nudge", "louder", "watch", "remake", "change", "all"):
        st = S.st
        if name == "all":
            for c in st["cues"]:
                if a.get("kind") in (None, "", c["kind"]):
                    c["keep"] = bool(a["keep"])
                    E.her_choice(c)
            E.save(st)
            return {"review": review_view()}
        c = next(x for x in st["cues"] if x["id"] == a["id"])
        if name == "toggle":
            c["keep"] = bool(a.get("keep", not c.get("keep")))
            E.her_choice(c)
        elif name == "nudge" and c.get("file"):
            c["place_at"] = round(max(0.0, c["place_at"] + float(a["by"])), 3)
        elif name == "louder" and c.get("file"):
            E.cue_gain(c, float(a["db"]))
        elif name == "watch":
            return {"video": media_url(E.preview_moment(st, c)) + f"&v={time.time():.0f}"}
        elif name in ("remake", "change"):
            if name == "change":
                import ss_claude as C
                c.update(C.describe(a["words"], c))
            else:
                c["seed_salt"] = str(int(c.get("seed_salt") or 0) + 1)
            c["keep"] = True
            s = choices()
            sec = E.estimate(st, s, n_cues=1)["sounds"]
            return {"job": run_job("Making a new version of that sound",
                                   safe_job(st, lambda p, cc, ph: E.make_sounds(
                                       st, s, p, cc, ids=[c["id"]])),
                                   "review", [sec])}
        E.save(st)
        return {"cue": cue_view(c)}
    if name == "start_astra":                    # Astra hears every sound, then the whole mix
        import ss_listen as L
        st, s = S.st, choices()
        return {"job": run_job("Astra is checking your sounds",
                               safe_job(st, lambda p, c, ph: E.astra_later(st, s, p, c)),
                               "review",
                               [30 + 5 * len(E.unheard(st)) + 60 * L.minutes(st)])}
    if name == "start_listen":                   # ChatGPT's hearing model listens to the mix
        import ss_listen as L
        st, s = S.st, choices()
        return {"job": run_job("Listening to your movie's sound",
                               lambda p, c, ph: L.listen(st, s, p, c), "review",
                               [L.minutes(st) * 60])}
    if name == "listen_apply":
        import ss_listen as L
        n = L.apply(S.st, set(a.get("ids") or []))
        return {"review": review_view(), "changed": n}
    if name == "free_sounds":
        st, s = S.st, choices()
        if st.get("making"):
            raise StoryError("The sounds from the run that was cut off come first: press “Carry "
                             "on”. Any that are still missing after that can be free ones.")
        n = sum(1 for c in st["cues"] if c.get("keep", True) and not c.get("file"))
        return {"job": run_job("Getting free sound effects",
                               lambda p, c, ph: E.make_free(st, s, p, c), "review",
                               [60 + 4 * n])}
    if name == "add_voices":
        st, s = S.st, choices()
        n = len(st.get("shots") or [])
        return {"job": run_job("Adding the characters' own sounds",
                               safe_job(st, lambda p, c, ph: E.add_voices(st, s, p, c)),
                               "review",
                               [150 + 9 * n])}
    if name == "carry_on":
        return carry_on(bool(a.get("here")))
    if name == "cut_off_later":                  # "Not now": its project still offers it
        import ss_safe
        try:
            note = json.loads(_making_note().read_text(encoding="utf8"))
            ss_safe.write_text(_making_note(), json.dumps(dict(note, later=True)))
        except (OSError, ValueError):
            pass
        return {"ok": True}
    if name == "make_missing":
        if S.st.get("making"):                   # a run that was cut off: that is what's missing
            return carry_on(True)
        st, s = S.st, choices()
        ids = [c["id"] for c in st["cues"] if not c.get("file")]
        sec = E.estimate(st, s, n_cues=len(ids))["sounds"]
        return {"job": run_job("Making the missing sounds",
                               safe_job(st, lambda p, c, ph: E.make_sounds(st, s, p, c, ids=ids)),
                               "review", [sec])}
    if name == "finish":
        st, s = S.st, choices()
        if not any(c.get("keep") and c.get("file") for c in st["cues"]):
            raise StoryError("No sounds are switched on yet.")
        return {"job": run_job("Putting the sounds in your movie",
                               lambda p, c, ph: E.finish(st, s, p, c), "done",
                               [E.estimate(st, s, n_cues=0)["finish"]])}
    if name == "outputs":
        return {"outputs": outputs_view()}
    if name == "open":
        p = a.get("path")
        if not p or not os.path.exists(p):
            raise StoryError("That file isn't there any more. It may have been moved, renamed "
                             "or still be syncing.")
        exe = premiere_exe() if p.lower().endswith(".prproj") else None
        if exe:                                  # the Premiere she works in, not whichever
            subprocess.Popen([exe, p])           # one Windows opens .prproj files with
            log("opened in", Path(exe).parent.name, ":", Path(p).name)
        else:
            os.startfile(p)
        return {"ok": True}
    if name == "problem_report":
        path = core.problem_report()
        try:                                     # show it, selected, in its folder
            subprocess.Popen(["explorer", "/select,", path])
        except OSError:
            pass
        return {"path": path, "name": Path(path).name,
                "where": "your Desktop" if Path(path).parent != core.APP_DATA
                else "the StoryStudio folder"}
    if name == "gpu":
        return {"gpu": E.gpu_free_gb()}
    if name == "ping":
        return {"ok": True}
    raise StoryError("Unknown request.")


# ---------------------------------------------------------------------------
# HTTP plumbing
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="application/json", extra=None):
        data = body if isinstance(body, bytes) else body.encode("utf8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        try:
            self.end_headers()
            self.wfile.write(data)
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
            pass                                   # the window went away (closed or reloaded)

    def do_GET(self):
        S.last_ping = time.time()
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            html = UI_HTML.replace("__TOKEN__", TOKEN)
            return self._send(200, html, "text/html; charset=utf-8")
        if u.path == "/media":
            if q.get("t", [""])[0] != TOKEN:
                return self._send(403, "{}")
            p = q.get("p", [""])[0]
            if not p or not os.path.isfile(p) or not allowed_media(p):
                return self._send(404, "{}")
            return self._file(p)
        if u.path == "/icon.ico":
            ico = APP_DIR / "storysound.ico"
            return self._send(200, ico.read_bytes() if ico.exists() else b"", "image/x-icon")
        self._send(404, "{}")

    def _file(self, p):
        size = os.path.getsize(p)
        ctype = mimetypes.guess_type(p)[0] or "application/octet-stream"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        code = 200
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = min(size - 1, int(m.group(2)))
                code = 206
        length = end - start + 1
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with open(p, "rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(1 << 20, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                    return
                left -= len(chunk)

    def do_POST(self):
        S.last_ping = time.time()
        if self.headers.get("X-Token") != TOKEN:
            return self._send(403, json.dumps({"error": "not allowed"}))
        n = int(self.headers.get("Content-Length") or 0)
        try:
            a = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            a = {}
        name = urlparse(self.path).path.rsplit("/", 1)[-1]
        slow = name in SLOW_ASKS                  # AI questions that take a while: they
        if slow:                                  # don't hold up the rest of the window, and
            S.asking += 1                         # StoryStudio stays open until they finish
        import ss_claude as C
        C.HERE.direct = True                      # a question from the page, not part of a job
        try:
            free = slow or name in NO_LOCK
            with S.lock if not free else _nolock():
                res = api(name, a)
            self._send(200, json.dumps(res))
        except StoryError as ex:
            log("message shown:", name, "->", ex)
            self._send(200, json.dumps({"error": str(ex)}))
        except Exception:
            log_error("api " + name)
            self._send(200, json.dumps({"error": "Something went wrong. Details were saved "
                                                 "to the log file."}))
        finally:
            if slow:
                S.asking -= 1


class _nolock:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


# ---------------------------------------------------------------------------
# start: server + app window; quit when the window has been closed for a while
# ---------------------------------------------------------------------------
def find_edge():
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.exists(p):
            return p
    return None


def window_open(profile):
    """Is StoryStudio's window still open? It runs in Edge with StoryStudio's own profile, so
    any Edge process using that profile means yes (even when Edge has frozen the hidden
    window and it can't check in). None if this can't be told."""
    key = f"--user-data-dir={profile}".lower()
    try:
        import psutil
        for p in psutil.process_iter(["name"]):
            if (p.info.get("name") or "").lower() != "msedge.exe":
                continue
            try:
                if any(key in a.lower() for a in p.cmdline()):
                    return True
            except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
                continue
        return False
    except ImportError:
        pass
    except Exception:
        log_error("window check")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
                            "ForEach-Object { $_.CommandLine }"], capture_output=True,
                           text=True, timeout=30, **core.NOWIN)
        if r.returncode == 0:
            return key in (r.stdout or "").lower()
    except Exception:
        pass
    return None


RUNNING = APP_DATA / "running.json"     # which StoryStudio is open (only one at a time)


def already_running():
    """The address of a StoryStudio that is already open on this computer, or None. Two
    copies working on the same project would save over each other's work."""
    try:
        import urllib.request
        url = json.loads(RUNNING.read_text(encoding="utf8"))["url"]
        with urllib.request.urlopen(url, timeout=3) as r:
            if b"StoryStudio" in r.read(6000):
                return url
    except Exception:
        return None
    return None


def _not_running(url):
    """Forget this copy as the open one (only if it still is)."""
    try:
        if json.loads(RUNNING.read_text(encoding="utf8")).get("url") == url:
            RUNNING.unlink()
    except (OSError, ValueError, KeyError):
        pass


def open_window(url, profile, edge):
    if edge:
        return subprocess.Popen([edge, f"--app={url}", f"--user-data-dir={profile}",
                                 "--window-size=1320,880", "--no-first-run",
                                 "--no-default-browser-check",
                                 "--disable-features=Translate,IntensiveWakeUpThrottling",
                                 "--disable-background-timer-throttling",
                                 "--disable-renderer-backgrounding"], **core.NOWIN)
    import webbrowser
    webbrowser.open(url)
    return None


def main():
    edge = find_edge()
    profile = APP_DATA / "window"
    if not os.environ.get("STORYSTUDIO_NO_WINDOW"):
        there = already_running()
        if there:                            # one is open already (perhaps hidden behind
            log("StoryStudio is already open; showing its window")    # Premiere): show it
            open_window(there, profile, edge)
            return
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if os.environ.get("STORYSTUDIO_NO_WINDOW"):          # for testing in another browser
        (APP_DATA / "test_url.txt").write_text(url, encoding="utf8")
        while not S.restart:
            time.sleep(2)
        time.sleep(1.5)
        import ss_update
        ss_update.restart()
        srv.shutdown()
        return
    try:
        RUNNING.write_text(json.dumps({"url": url, "pid": os.getpid()}), encoding="utf8")
    except OSError:
        pass
    window = open_window(url, profile, edge)
    opened = time.time()
    log("StoryStudio window at", url)
    # When does StoryStudio close? When its window is really closed: the Edge window we
    # opened has exited, or (when Edge handed the window to one already running, or the
    # window has gone quiet) no Edge process is using StoryStudio's window profile any more.
    # Silence alone is not enough: Edge slows or freezes a hidden window (while working in
    # Premiere) for a long time, and closing then left the window open with nothing behind
    # its buttons. Only after many hours of silence with no way to tell does it give up.
    checked = 0.0
    tick = time.time()
    while True:
        time.sleep(5)
        if time.time() - tick > 60:            # the PC was asleep: the window hasn't had a
            S.last_ping = time.time()          # chance to check in yet, so start counting again
        tick = time.time()
        if S.restart:                          # updated: open the new version, close this one
            time.sleep(1.5)                    # let the window get its answer first
            _not_running(url)                  # so the new version doesn't think it's open
            import ss_update
            ss_update.restart()
            break
        busy = (S.job is not None and not S.job.done) or S.asking > 0
        quiet = time.time() - S.last_ping
        if window is not None and window.poll() is not None and time.time() - opened <= 20:
            window = None        # Edge handed the window to one already open: can't watch it
        closed = window is not None and window.poll() is not None
        if busy:
            continue
        if closed and quiet > 30:
            log("StoryStudio closing: window closed")
            break
        if quiet > 90 and time.time() - checked > 60:
            checked = time.time()
            open_now = window_open(profile) if edge else None
            if open_now is False:
                log("StoryStudio closing: window closed (no StoryStudio window in Edge)")
                break
            if open_now is None and quiet > 8 * 3600:
                log("StoryStudio closing: window silent for hours")
                break
    _not_running(url)
    srv.shutdown()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log_error("server main")
        raise
