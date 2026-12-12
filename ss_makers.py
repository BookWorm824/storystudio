"""The video makers a shot list can write its image-to-video prompts for, and end pictures.

Every shot keeps the same plan underneath (its "motion" in plain words and the camera moves
from the MiniMax list); the prompt to paste is put together for the video maker chosen on the
shot list. Switching makers only rebuilds the prompts, so it's free, instant, and switching
back gives exactly what was there before.

What each maker wants (research/MiniMax Hailuo prompt rules.md and
research/AI movie making ideas (2026-12).md):
- Hailuo 2.3: camera commands in [brackets]; no end picture; 6 or 10 second clips.
- Hailuo 02: the same brackets; a start and an end picture.
- Hailuo 3 (H3): its own layout with fixed field names; camera moves in plain sentences;
  first and/or last picture; makes its own sound; 4 to 15 seconds.
- Kling 3: plain sentences (scene, action, camera, sound); start and end pictures; 3 to 15 s.
- Veo 3.1: plain sentences plus the sound you want; first and last picture; 4, 6 or 8 s.
"""
import re

from ss_core import StoryError, log

DEFAULT = "hailuo23"
MAKERS = {
    "hailuo23": {"name": "Hailuo 2.3", "full": "MiniMax Hailuo 2.3", "end": False,
                 "end_via": "hailuo02", "brackets": True, "sound": False, "lengths": [6, 10],
                 "limit": 2000,
                 "how": "Camera moves go in [brackets] at the end. It makes 6 or 10 second "
                        "clips. It can't use an end picture, so a shot with one is made in "
                        "Hailuo 02 instead, with the same prompt."},
    "hailuo02": {"name": "Hailuo 02", "full": "MiniMax Hailuo 02", "end": True,
                 "brackets": True, "sound": False, "lengths": [6, 10], "limit": 2000,
                 "how": "Camera moves go in [brackets] at the end. It makes 6 or 10 second "
                        "clips, and you can give it an end picture as well as the start "
                        "picture."},
    "h3": {"name": "Hailuo 3 (H3)", "full": "MiniMax Hailuo 3 (H3)", "end": True,
           "brackets": False, "sound": True, "lengths": list(range(4, 16)), "limit": 7000,
           "how": "Written in Hailuo 3's own layout (keep the field names exactly as they "
                  "are). Clips can be 4 to 15 seconds, it can use an end picture, and it "
                  "makes its own sound: switch the sound off, or mute the clip in Premiere, "
                  "if you'll use StoryStudio's sounds."},
    "kling3": {"name": "Kling 3", "full": "Kling 3", "end": True, "brackets": False,
               "sound": True, "lengths": list(range(3, 16)), "limit": 2500,
               "how": "Plain sentences, camera move included. Clips can be 3 to 15 seconds, "
                      "and it can use a start and an end picture. If you'll use "
                      "StoryStudio's sounds, switch Kling's own sound off."},
    "veo31": {"name": "Veo 3.1", "full": "Google Veo 3.1", "end": True, "brackets": False,
              "sound": True, "lengths": [4, 6, 8], "limit": 2000,
              "how": "Plain sentences plus the sound to make. Clips are 4, 6 or 8 seconds, "
                     "and it can use a first and a last picture. It always makes sound: mute "
                     "the clip in Premiere if you'll use StoryStudio's sounds."},
}
ORDER = ["hailuo23", "hailuo02", "h3", "kling3", "veo31"]

# the MiniMax camera commands in plain words, for makers that read sentences
CAMERA_WORDS = {
    "Static shot": "the camera stays perfectly still",
    "Push in": "the camera slowly pushes in",
    "Pull out": "the camera slowly pulls back",
    "Pan left": "the camera pans to the left",
    "Pan right": "the camera pans to the right",
    "Truck left": "the camera glides sideways to the left",
    "Truck right": "the camera glides sideways to the right",
    "Pedestal up": "the camera rises smoothly",
    "Pedestal down": "the camera lowers smoothly",
    "Tilt up": "the camera tilts up",
    "Tilt down": "the camera tilts down",
    "Zoom in": "the camera zooms in",
    "Zoom out": "the camera zooms out",
    "Shake": "the camera shakes slightly",
    "Tracking shot": "the camera follows alongside",
}
QUIET = "nobody speaks, lips stay closed"


def maker_of(r):
    m = (r or {}).get("maker") or DEFAULT
    return m if m in MAKERS else DEFAULT


def menu():
    return [dict(MAKERS[k], id=k) for k in ORDER]


def _cams(shot):
    cams = [shot.get("camera") or "Static shot"]
    if shot.get("camera2") and shot["camera2"] != cams[0]:
        cams.append(shot["camera2"])
    return cams


def _sentence(text):
    text = (text or "").strip()
    return text if not text or text[-1] in ".!?" else text + "."


def camera_sentence(shot):
    """The camera move in words, unless the motion already says what the camera does."""
    motion = (shot.get("motion") or "").lower()
    if "camera" in motion:
        return ""
    words = [CAMERA_WORDS.get(c, "") for c in _cams(shot)]
    words = [w for w in words if w]
    if not words:
        return ""
    s = " while ".join(words)
    return s[0].upper() + s[1:] + "."


def sounds_of(shot, r):
    """What the clip should sound like, for makers that make their own sound. Characters never
    talk and there's never music (StoryStudio and Suno do those)."""
    if (r or {}).get("kind") == "cartoon" and (shot.get("words") or "").strip():
        return _sentence(shot["words"].strip())
    return "Soft, natural sounds of the place, kept quiet."


def _style_label(r):
    st = (r or {}).get("style") or {}
    name = (st.get("name") or "").strip()
    return f"{name} style" if name else "Animated storybook style"


def prompt(shot, r=None, maker=None):
    """The image-to-video prompt for this shot, for the chosen video maker."""
    m = maker or maker_of(r)
    info = MAKERS.get(m, MAKERS[DEFAULT])
    if info["brackets"]:                     # exactly as StoryStudio always wrote them
        return f"{(shot.get('motion') or '').strip()} [{','.join(_cams(shot))}]"[:info["limit"]]
    motion = _sentence(shot.get("motion") or "")
    cam = camera_sentence(shot)
    action = " ".join(x for x in (motion, cam) if x)
    if m == "h3":
        return (f"For the target video, at 0.00 seconds into the target video, <Picture 1> "
                f"(from [Shot 1]) is fully referenced.\n\n"
                f"integrated_multimodal_description: [Shot 1] {_style_label(r)}. {action} "
                f"Everyone on screen keeps their lips closed; nobody speaks.\n"
                f"overall_soundscape: {sounds_of(shot, r)}\n"
                f"non_diegetic_music: N/A")[:info["limit"]]
    if m == "veo31":
        return (f"{action}\nAudio: {sounds_of(shot, r)} No dialogue, no music; "
                f"{QUIET}.")[:info["limit"]]
    # Kling 3
    return (f"{action}\nSound: {sounds_of(shot, r)} No dialogue and no music.")[:info["limit"]]


def length_note(r):
    """A plain warning when the shot list's clip length isn't one this maker makes."""
    info = MAKERS[maker_of(r)]
    clip = int((r or {}).get("clip") or 0)
    if not clip or clip in info["lengths"]:
        return ""
    ok = info["lengths"]
    span = f"{ok[0]} to {ok[-1]}" if len(ok) > 3 else ", ".join(str(x) for x in ok[:-1]) + \
        f" or {ok[-1]}"
    near = min(ok, key=lambda x: (abs(x - clip), -x))
    return (f"This shot list plans {clip}-second clips, and {info['name']} makes {span} "
            f"second clips. Choose {near} seconds there and trim the clip in Premiere.")


def set_maker(r, m):
    """Choose the video maker for a shot list: every video prompt is put together again for
    it. Nothing else changes, so switching back gives the old prompts."""
    import ss_script as SB
    if m not in MAKERS:
        raise StoryError("Choose one of the video makers in the list.")
    r["maker"] = m
    for s in r.get("shots", []):                 # shots that had no prompt (placed clips) stay so
        if s.get("minimax_prompt") and s.get("motion"):
            s["minimax_prompt"] = SB.minimax_prompt(s, r)
    r["files"] = SB.save(r)
    log("video maker:", m)
    return {"maker": m, "shots": {str(s["n"]): s.get("minimax_prompt", "")
                                  for s in r.get("shots", [])},
            "note": length_note(r)}


# ---------------------------------------------------------------------------
# end pictures: for shots that have to finish in an exact spot
# ---------------------------------------------------------------------------
END_RULES = (
    "An END PICTURE is a second still the video maker must land on at the end of the clip. It "
    "helps when the action has to finish in an exact place or pose that the video AI would "
    "otherwise get wrong: walking through a door, handing something over, arriving somewhere, "
    "something opening or changing, a character ending where the next shot starts. It is NOT "
    "needed when little changes (a smile, a slow camera move, leaves blowing), and most shots "
    "don't need one. The end picture must be reachable in the clip's seconds and look like the "
    "same moment a few seconds later: same place, same characters with the same looks, same "
    "light, same art style, and the same camera position (unless the camera moves, then where "
    "it ends up). Only the subject's position, pose or the thing that changed is different.\n"
    "Write it as an EDIT prompt for the shot's start picture, 1-3 short sentences: start with "
    "\"Edit the attached picture:\", say to keep the same place, characters, art style, light "
    "and framing, then describe exactly what is different at the end, in positive words. Never "
    "use names (image AIs don't know them); describe characters by their look. Rules for YOU "
    "that are never written into the prompt: never put \"no ...\" or a list of things to "
    "leave out in the prompt (image AIs add what they read); nothing in the end picture may "
    "add words or letters, religious symbols, churches or holiday things; Jesus or God only "
    "ever as a warm light.")

ENDS = {"type": "object", "properties": {"ends": {"type": "array", "items": {
    "type": "object", "properties": {
        "n": {"type": "integer", "description": "the shot number"},
        "why": {"type": "string", "description": "a few plain words on why this shot needs "
                "an end picture, e.g. \"so she ends inside the door\""},
        "end": {"type": "string", "description": "the end picture edit prompt"}},
    "required": ["n", "why", "end"], "additionalProperties": False}}},
    "required": ["ends"], "additionalProperties": False}
END_ONE = {"type": "object", "properties": {
    "why": {"type": "string", "description": "a few plain words on what the end picture "
            "pins down"},
    "end": {"type": "string", "description": "the end picture edit prompt"}},
    "required": ["why", "end"], "additionalProperties": False}


def _cast(r):
    return "\n".join(f"- {c['name']}: {c.get('short') or c.get('look', '')}"
                     for c in (r.get("characters") or []))


def _shot_line(s):
    return (f"Shot {s['n']}{' (extra)' if s.get('extra') else ''}: start picture: "
            f"{s.get('picture', '')} | what happens: {s.get('motion', '')} "
            f"[camera: {', '.join(_cams(s))}]")


def end_pictures(r, progress=None, cancel=None, per_request=30):
    """Ask the AI which shots need an end picture, and write those. Shots that already have
    one keep it (running this twice adds nothing new for them)."""
    import ss_claude as C
    import ss_script as SB
    if r.get("placed"):
        raise StoryError("This shot list was made from finished clips, so there's nothing to "
                         "make an end picture for.")
    shots = [s for s in r.get("shots", []) if s.get("picture") and s.get("motion")]
    todo = [s for s in shots if not s.get("end_prompt")]
    if not todo:
        return {"added": 0, "shots": {}}
    added = {}
    groups = [todo[i:i + per_request] for i in range(0, len(todo), per_request)]
    for gi, grp in enumerate(groups):
        if cancel and cancel():
            raise StoryError("Stopped.")
        if progress:
            progress(0.1 + 0.85 * gi / len(groups),
                     f"{C.ai_name()} is looking for shots that need an end picture"
                     f"{f' ({gi + 1} of {len(groups)})' if len(groups) > 1 else ''}…")
        res = C.ask(f"""A {SB.kind_name(r.get('kind'))} called "{r.get('title', '')}": \
{r.get('summary', '')}
Each shot is a {r.get('clip', 6)}-second clip made from a start picture.

{END_RULES}

CAST (describe them by these looks):
{_cast(r) or "(no recurring characters)"}

SHOTS:
{chr(10).join(_shot_line(s) for s in grp)}

List only the shots that really need an end picture (often none, rarely more than a third), \
each with its end picture prompt.""", ENDS, system=SB.SYSTEM, timeout=600)
        known = {s["n"]: s for s in grp}
        for e in res.get("ends", []):
            s = known.get(int(e.get("n") or 0))
            end = (e.get("end") or "").strip()
            if s and end and not s.get("end_prompt"):
                s["end_prompt"], s["end_why"] = end, (e.get("why") or "").strip()
                added[str(s["n"])] = {"end_prompt": s["end_prompt"], "end_why": s["end_why"]}
    r["ends_checked"] = True
    r["files"] = SB.save(r)
    log("end pictures added:", len(added))
    return {"added": len(added), "shots": added}


def end_picture(r, n, note=""):
    """Write (or write again) the end picture for one shot."""
    import ss_claude as C
    import ss_script as SB
    s = next((x for x in r.get("shots", []) if x["n"] == int(n)), None)
    if not s:
        raise StoryError("That shot isn't in the shot list any more.")
    old = s.get("end_prompt", "")
    res = C.ask(f"""A {SB.kind_name(r.get('kind'))} called "{r.get('title', '')}". Each shot \
is a {r.get('clip', 6)}-second clip.

{END_RULES}

CAST (describe them by these looks):
{_cast(r) or "(no recurring characters)"}

{_shot_line(s)}
{f"The current end picture prompt: {old}" if old else ""}
{f"What the user wants: {note}" if note else "Write the end picture for this shot."}""",
                END_ONE, system=SB.SYSTEM, timeout=300)
    s["end_prompt"] = (res.get("end") or "").strip()
    s["end_why"] = (res.get("why") or "").strip()
    r["files"] = SB.save(r)
    return {"n": s["n"], "end_prompt": s["end_prompt"], "end_why": s["end_why"]}


def remove_end(r, n):
    import ss_script as SB
    s = next((x for x in r.get("shots", []) if x["n"] == int(n)), None)
    if s:
        s.pop("end_prompt", None)
        s.pop("end_why", None)
        r["files"] = SB.save(r)
    return {"n": int(n)}
