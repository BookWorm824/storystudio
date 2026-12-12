"""Script builder: a story script or song lyrics -> a shot list with, for every shot, a
picture prompt (ChatGPT images / Nano Banana) and a MiniMax Hailuo 2.3/02 prompt.

    plan = build(spec, progress, cancel)

spec: {kind: "story"|"music", title, text, song_seconds, clip (5|8), style_id or custom style
       {name, style, clean}, aspect ("16:9"...)}

How it works:
1. The AI reads the whole script or lyrics: the title, how long the story will take to tell
   (stories) or what the music video is about (songs), the cast with one fixed look each, the
   places, and the scenes with their length.
2. Shots: one per clip (8 s for stories; 5 or 8 s for songs), plus about 20% extra shots
   (close-ups, cutaways, reactions) so there is always something to cut to.
3. Each shot gets a picture description (subject, action, place, framing, light: the Nano Banana
   formula) and a motion line for MiniMax with exactly one bracket camera command.
4. StoryStudio puts the prompts together itself, so the art style and every character's look are
   word-for-word the same in every shot.
Rules for MiniMax prompts: research/MiniMax Hailuo prompt rules.md.
"""
import json
import math
import re
import time
from pathlib import Path

from ss_core import APP_DIR, APP_DATA, StoryError, documents_dir, fmt_time, log, safe_name
import ss_craft as craft

CAMERA = ["Static shot", "Push in", "Pull out", "Pan left", "Pan right", "Truck left",
          "Truck right", "Tilt up", "Tilt down", "Pedestal up", "Pedestal down", "Zoom in",
          "Zoom out", "Tracking shot", "Shake"]
ASPECTS = {"16:9": "16:9 landscape", "9:16": "9:16 vertical portrait", "1:1": "1:1 square",
           "4:3": "4:3 landscape", "3:4": "3:4 portrait", "4:5": "4:5 portrait",
           "21:9": "21:9 ultra-wide cinematic"}
WORDS_PER_SEC = 2.2                        # a warm storytelling pace (about 130 words a minute)
EXTRA = 0.2                                # extra shots on top of what the timing needs
CUSTOM_FILE = APP_DATA / "my_styles.json"
TYPES_FILE = APP_DATA / "my_shottypes.json"


# ---------------------------------------------------------------------------
# shot types: ss_shottypes.json from the app folder, merged over by the user's own file
# ---------------------------------------------------------------------------
_TYPES = None


def _clean_type(t, where):
    """One shot type, tidied: a bad camera (not a MiniMax command) is dropped with a warning
    in the log, never a crash."""
    t = dict(t)
    t["code"] = str(t.get("code") or "").strip().upper()
    t["name"] = str(t.get("name") or t["code"]).strip()
    t["opening"] = str(t.get("opening") or "").strip()
    for k in ("purpose", "framing", "guidance"):
        t[k] = str(t.get(k) or "").strip()
    cams = [c for c in (t.get("cameras") or []) if isinstance(c, str)]
    bad = [c for c in cams if c not in CAMERA]
    if bad:
        log(f"shot type {t['code']} ({where}): not MiniMax camera commands, left out:", bad)
    t["cameras"] = [c for c in cams if c in CAMERA] or ["Static shot"]
    try:
        lo, hi = (float(x) for x in t.get("hold") or (2, 4))
        t["hold"] = [min(lo, hi), max(lo, hi)]
    except (TypeError, ValueError):
        t["hold"] = [2.0, 4.0]
    try:
        lo, hi = (int(x) for x in t.get("characters") or (0, 9))
        t["characters"] = [min(lo, hi), max(lo, hi)]
    except (TypeError, ValueError):
        t["characters"] = [0, 9]
    try:
        t["attempts"] = max(0.1, float(t.get("attempts") or 2))
    except (TypeError, ValueError):
        t["attempts"] = 2.0
    t["extra"] = t.get("extra") if t.get("extra") in (True, False) else None
    return t


def shot_type_data():
    """{"types": [...], "scene_unit": [...], "mix": "..."}: the bundled file merged with the
    user's my_shottypes.json by code (same code replaces, a new code is added). Read once."""
    global _TYPES
    if _TYPES is not None:
        return _TYPES
    try:
        base = json.loads((APP_DIR / "ss_shottypes.json").read_text(encoding="utf8"))
    except (OSError, ValueError) as ex:
        log("shot types file missing or broken:", ex)
        base = {}
    types = [_clean_type(t, "built in") for t in base.get("types") or []
             if isinstance(t, dict) and t.get("code")]
    mix, unit = base.get("mix") or {}, base.get("scene_unit") or []
    try:
        mine = json.loads(TYPES_FILE.read_text(encoding="utf8"))
        if isinstance(mine, dict):                 # the user's own mix and scene shape win
            if isinstance(mine.get("mix"), (dict, str)) and mine["mix"]:
                mix = mine["mix"]
            if isinstance(mine.get("scene_unit"), list) and mine["scene_unit"]:
                unit = mine["scene_unit"]
            mine = mine.get("types", [])
        for t in mine or []:
            if not (isinstance(t, dict) and t.get("code")):
                continue
            t = _clean_type(t, "my_shottypes.json")
            at = next((i for i, x in enumerate(types) if x["code"] == t["code"]), None)
            if at is None:
                types.append(t)
            else:
                types[at] = t
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as ex:
        log("my_shottypes.json skipped:", ex)
    types = [t for t in types if t["code"] and t["opening"]]
    _TYPES = {"types": types, "scene_unit": unit,
              "mix": mix if isinstance(mix, (dict, str)) else {}}
    return _TYPES


def shot_types():
    return shot_type_data()["types"]


def shot_type(code):
    """The type with this code, or None (old shot lists have no type)."""
    if not code:
        return None
    return next((t for t in shot_types() if t["code"] == code), None)


def type_menu():
    """The types for the window: what the dropdown and the chips need."""
    return [{k: t[k] for k in ("code", "name", "purpose", "attempts")} for t in shot_types()]


# ---------------------------------------------------------------------------
# art styles: the ones from the Master Drawing Style Prompts PDF, plus the user's own
# ---------------------------------------------------------------------------
def styles():
    try:
        base = json.loads((APP_DIR / "ss_styles.json").read_text(encoding="utf8"))
    except (OSError, ValueError):
        base = {"universal_clean": "", "styles": []}
    mine = []
    try:
        mine = json.loads(CUSTOM_FILE.read_text(encoding="utf8"))
    except (OSError, ValueError):
        pass
    for s in mine:
        s["group"] = "My styles"
        s["mine"] = True
    return {"universal_clean": base.get("universal_clean", ""), "styles": mine + base["styles"]}


def save_style(name, style, clean=""):
    name = (name or "").strip()
    style = (style or "").strip()
    if not name or not style:
        raise StoryError("Give your style a name and describe it.")
    try:
        mine = json.loads(CUSTOM_FILE.read_text(encoding="utf8"))
    except (OSError, ValueError):
        mine = []
    sid = "my-" + (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or str(int(time.time())))
    mine = [s for s in mine if s["id"] != sid]
    mine.insert(0, {"id": sid, "name": name, "style": style, "clean": (clean or "").strip()})
    CUSTOM_FILE.write_text(json.dumps(mine, indent=1, ensure_ascii=False), encoding="utf8")
    return sid


def remember_short(sid, short):
    """Keep the short version of one of the user's own styles, so it's only written once."""
    try:
        mine = json.loads(CUSTOM_FILE.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return
    for s in mine:
        if s["id"] == sid:
            s["style_short"] = short
    CUSTOM_FILE.write_text(json.dumps(mine, indent=1, ensure_ascii=False), encoding="utf8")


def delete_style(sid):
    try:
        mine = json.loads(CUSTOM_FILE.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return
    CUSTOM_FILE.write_text(json.dumps([s for s in mine if s["id"] != sid], indent=1,
                                      ensure_ascii=False), encoding="utf8")


def find_style(sid):
    for s in styles()["styles"]:
        if s["id"] == sid:
            return s
    raise StoryError("Please choose an art style.")


def improved(style):
    """True when the improved wording is used (the default) and this style has one."""
    return style.get("wording", "improved") != "original" and bool(style.get("style_opt"))


def style_text(style):
    """Just the look (no render standard), in the chosen wording."""
    return (style["style_opt"] if improved(style) else style["style"]).strip()


def style_block(style, aspect):
    """The style and its render standard, word for word, with the picture's shape swapped in.
    Improved wording (default): tighter and positively worded; original: the PDF's text."""
    shape = ASPECTS.get(aspect, aspect)
    if improved(style):
        block = f"{style['style_opt'].strip()} {style.get('clean_opt', '').strip()}".strip()
    else:
        text = style["style"].strip()
        clean = (style.get("clean") or "").strip()
        if not clean and "16:9" not in text:          # the standard isn't in the text already
            clean = styles()["universal_clean"].strip()
        block = text + ((" Clean Render Standard: " + clean) if clean else "")
    block = re.sub(r"16:9 landscape composition", f"{shape} composition", block)
    if aspect != "16:9" and shape not in block:
        block += f" {shape} composition."
    return block


def short_style(style):
    """The style in about 15 words, to end every shot prompt (like "cinematic realism, 16:9")."""
    s = (style.get("style_short") or "").strip().rstrip(".")
    if s:
        return s
    out = []                     # own styles without one: the first few phrases of the description
    for p in (p.strip() for p in re.split(r"[,;.]", style_text(style))):
        if not p:
            continue
        if out and len(" ".join(out + [p]).split()) > 18:
            break
        out.append(p)
    return ", ".join(out) or style.get("name", "")


def style_tag(style, aspect):
    return f"{short_style(style)}, {ASPECTS.get(aspect, aspect)} composition, no text or watermarks."


def shorten_style(style):
    """Ask the AI for a short version of one of the user's own styles (kept with the style)."""
    import ss_claude as C
    res = C.ask(f"""Write a SHORT style tag to end every text-to-image prompt for this art style: \
10-18 words, comma-separated phrases, starting with the style's name in plain words, then the 3-5 \
look words that make it recognisable (medium, rendering, line, colour, light). No picture shape \
and no rules. Put it in "text".

STYLE "{style.get('name', '')}": {style_text(style)}""",
                {"type": "object", "properties": {"text": {"type": "string"}},
                 "required": ["text"], "additionalProperties": False}, timeout=300)
    return res["text"].strip().rstrip(".")


# ---------------------------------------------------------------------------
# step 1: read the script
# ---------------------------------------------------------------------------
CHAR = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "look": {"type": "string", "description": "one fixed visual description used word for "
                 "word in every picture: species/age, build, face, hair (colour, length, style),"
                 " eyes, skin/fur, outfit with colours and materials, shoes, accessories. "
                 "Exactly ONE individual. Never mention or compare to another character (give "
                 "size in plain words like 'about one metre tall', never 'as tall as the "
                 "girl'), because the look is also used for a picture of this character alone. "
                 "Don't mention the art style or medium (3D, 2D, watercolor...); that is added "
                 "separately"},
        "short": {"type": "string", "description": "the same look in 12-20 words: the key "
                  "features that identify them at a glance (age or species, hair, skin, main "
                  "outfit colours), used word for word in every shot prompt"},
        "voice": {"type": "string", "description": "short note on personality, for posing"},
    },
    "required": ["name", "look", "short", "voice"],
    "additionalProperties": False,
}
SCENE = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "place": {"type": "string", "description": "the setting, described the same way every "
                  "time it returns (materials, colours, time of day, light)"},
        "text": {"type": "string", "description": "the exact part of the script or lyrics this "
                 "scene covers, copied word for word"},
        "seconds": {"type": "number", "description": "how long this part takes to tell or sing"},
        "mood": {"type": "string"},
        "section": {"type": "string", "description": "songs: Intro, Verse 1, Chorus, Bridge, "
                    "Outro...; stories: Opening, the part of the story (Problem, Journey...), "
                    "Ending"},
        "concept": {"type": "string", "description": "2-3 sentences: what this scene shows "
                    "and why it matters to the story"},
    },
    "required": ["title", "place", "text", "seconds", "mood", "section", "concept"],
    "additionalProperties": False,
}
PLAN = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "summary": {"type": "string", "description": "two sentences: what the video shows"},
        "seconds": {"type": "number", "description": "story: how long the narrated story will "
                    "take in seconds; song: the song length you were given"},
        "characters": {"type": "array", "items": CHAR},
        "scenes": {"type": "array", "items": SCENE},
        "visual_rules": {"type": "string", "description": "2-3 sentences that keep the whole "
                         "video looking like one world: the settings, colours, how the light "
                         "changes through the video, the overall feel"},
        "approach": {"type": "string", "description": "3-5 short sentences: the user's "
                     "direction turned into plain rules for every shot: what kind of video "
                     "this is, who is on screen (a main character, different people each time, "
                     "or no people), the mix of shots, and anything the user asked for or "
                     "against. Every shot will be written from these rules."},
    },
    "required": ["title", "summary", "seconds", "characters", "scenes", "visual_rules",
                 "approach"],
    "additionalProperties": False,
}
SYSTEM = """You are a storyboard artist and director for Safe Harbor Studio, a wholesome family \
YouTube channel that makes music videos and stories for children and families with AI. Pictures \
are made in ChatGPT and Nano Banana, then each picture is animated in MiniMax Hailuo 2.3 into one \
short clip. Plan shots that an image AI can draw well and a video AI can animate well: clear \
subjects, one clear action per shot, believable motion.

THE USER'S DIRECTION COMES FIRST. Follow it exactly and literally, even when it differs from \
your own idea of a good video. Words like "B-roll", "no main character", "visualizer" or \
"montage" mean there is NO recurring character: different people (or none) in different shots.

WHAT THIS STUDIO WANTS (from the owner's own corrections on past scripts):
- Variety. Mix wide shots, medium action shots, close-ups and details; never more than two \
close-ups or head shots in a row. Don't let one subject (one animal, object, place or activity) \
take over unless the song is about it. Never repeat a scene or shot idea.
- Warm, human and wholesome: inviting light, friendly faces, people doing things together and \
interacting. Never cold, distant, gloomy, empty or "expensive"-looking; no lifeless shots of \
objects alone or people just standing and staring.
- Match the words: each shot shows what its line is about, so a viewer can tell which line is \
being sung or read. Use all the words, in order. A sad or frightening line for young children is \
shown gently and hopefully, not literally.
- Choruses are the big moments: brighter, wider, more movement, and their look returns and grows.

STUDIO RULES (always, in every prompt you write):
- Never show religious symbols of any kind (crosses, halos, angels' wings as symbols, church \
icons, praying-hands icons, holy books with symbols, stained-glass religious scenes), and no \
churches or church buildings.
- Jesus is never shown as a person or a figure. When the story is about Jesus or God, show only \
a warm, gentle light (a soft glow, rays of light, light filling the room) and the people \
reacting to it; if the light needs a shape, it is the plain shape of a man, without a robe or \
long hair.
- No holiday imagery: nothing for Christmas, Halloween, Easter or St. Patrick's Day (no Christmas \
trees, Santa, stockings, pumpkins or jack-o'-lanterns, witches, ghosts, Easter bunnies or eggs, \
shamrocks, leprechauns). Choose neutral settings and seasons instead.
- No alcohol. Couples are always clearly a married man and wife. No musicians, instruments, \
microphones or stage performances unless the direction asks for them. No "good works" or \
"get saved" messages. Nothing scary or intense for young children.
- Bible-era scenes: historically accurate everyday clothing of the time, not storybook robes. A \
Bible is a plain King James Bible, never a picture book. A cross, if the user asks for one, is \
only a T-shaped (Tau) cross, in shadow or backlit, shown tastefully.
- A family is all one nationality."""
RULES_LINE = ("Absolutely no religious symbols or churches; Jesus or God only ever as a warm "
              "gentle light, never a person; no Christmas, Halloween, Easter or St. Patrick's "
              "Day imagery; no alcohol; couples are a married man and wife.")

# who is on screen (the "Who's in it" choice)
ON_MAIN = ("WHO IS ON SCREEN: main character(s). The video follows the cast, but not every shot "
           "needs them: mix in places, nature and details around them.")
ON_NONE = ("WHO IS ON SCREEN: NO MAIN CHARACTER (B-roll style). There are no recurring "
           "characters, so the characters list is EMPTY. Show a variety of different people of "
           "all ages (children, parents, grandparents, married couples, friends): a different "
           "person or group in each shot with people, each described inside that shot. Mix them "
           "about half and half with nature, places, animals and close details. The people do "
           "warm, real things together that fit the words.")
ON_NOPEOPLE = ("WHO IS ON SCREEN: NO PEOPLE. Only nature, animals, places and objects: no "
               "people or human figures anywhere, not even far away. The characters list is "
               "EMPTY unless the direction asks for a recurring animal character.")


# ---------------------------------------------------------------------------
# silent cartoons: wordless slapstick shorts, all picture, sound effects and music
# ---------------------------------------------------------------------------
KIND_NAME = {"story": "story", "music": "music video", "cartoon": "silent cartoon"}


def kind_name(k):
    return KIND_NAME.get(k, "music video")


def text_label(spec):
    """What the user's text is called in a request."""
    if spec.get("kind") == "cartoon":
        return "CARTOON SO FAR" if spec.get("started") else "CARTOON IDEA"
    return "STORY" if spec.get("kind") == "story" else "LYRICS"


CARTOON_RULES = craft.INTRO + craft.STORY + craft.ACTING + craft.STAGING + craft.SOUNDS
CARTOON_WORDS = ("the SOUND EFFECTS heard during this shot, in order, a few words each, for "
                 "example \"tiptoe plinks, slide whistle up, BONK, birds tweeting\"; never "
                 "speech or narration")


def cartoon_schema(schema):
    """The shot list schema for a silent cartoon: "words" holds the shot's sound effects."""
    item = schema["properties"]["shots"]["items"]
    props = dict(item["properties"])
    props["words"] = dict(props["words"], description=CARTOON_WORDS)
    return dict(schema, properties={"shots": dict(schema["properties"]["shots"],
                                                  items=dict(item, properties=props))})


def on_screen(spec):
    """The who-is-on-screen rule for this video."""
    on = spec.get("onscreen") or "auto"
    if on == "main":
        return ON_MAIN
    if on == "none":
        return ON_NONE
    if on == "nopeople":
        return ON_NOPEOPLE
    return ("WHO IS ON SCREEN: decide from the direction. If it says B-roll, no main character, "
            "visualizer, montage or anything like it, follow this rule: " + ON_NONE + " If it "
            "says no people (only nature or animals), follow this rule: " + ON_NOPEOPLE +
            " Otherwise: " + ON_MAIN)


def read_script(spec, progress=None):
    import ss_claude as C
    text = spec["text"].strip()
    words = len(text.split())
    direction = (spec.get("direction") or "").strip()
    nobody = spec.get("onscreen") in ("none", "nopeople")
    if spec["kind"] == "story":
        task = f"""This is a STORY script (about {words} words). It will be read aloud as \
narration over the pictures. Work out how long the finished narrated story will take: a warm, \
unhurried storytelling pace is about {WORDS_PER_SEC * 60:.0f} words a minute, plus short pauses \
between scenes and moments where the picture needs to breathe (an opening, big moments, the \
ending). Give that total in "seconds".
{f"THE USER'S NOTES FOR THE PICTURES (follow them exactly): {direction}" if direction else ""}"""
    elif spec["kind"] == "cartoon":
        secs, clip = float(spec["cartoon_seconds"]), int(spec.get("clip") or 5)
        if spec.get("started"):
            start = ("THE USER HAS ALREADY STARTED THIS CARTOON. The text at the end is what "
                     "they have so far: the idea, the character, gags or shots already made, "
                     "and where they are stuck. Keep everything they have made or decided, in "
                     "their order: never replace their gags with your own. Work out where the "
                     "cartoon stands, then fill the gaps, add the wind-ups and reactions that "
                     "are missing, and carry it on to a strong last gag and a warm ending.")
        else:
            start = ("The text at the end is the user's idea, however short. Invent the whole "
                     "cartoon from it.")
        task = (f"Write a SILENT CARTOON about {secs:.0f} seconds long (about "
                f"{round(secs / clip)} clips of {clip} seconds); use {secs:.0f} as "
                f"\"seconds\".\n{CARTOON_RULES}\n"
                f"THE USER'S NOTES (follow them exactly): {direction or '(none)'}\n{start}\n"
                "Split it into scenes: the opening, each stage of the trouble (each bigger "
                "than the last), the big finish, the ending. In each scene's \"text\" write "
                "what happens as gag beats in order, one short line per beat (what we SEE "
                "happen), about one beat for each clip the scene lasts. In "
                "\"visual_rules\" also say which side of the screen the hero keeps and which "
                "side the nuisance keeps for the whole cartoon.\n" + craft.CUTE)
    else:
        task = f"""These are SONG LYRICS for a music video. The song is \
{float(spec['song_seconds']):.0f} seconds long; use that as "seconds".
THE USER'S DIRECTION FOR THE VIDEO (the most important instruction: follow it exactly and \
literally; it decides what kind of video this is, who we see, where and what happens): \
{direction or "(none given: choose a warm, simple idea that fits the lyrics)"}
{on_screen(spec)}
Split the song into scenes that follow its sections (intro, verses, choruses, bridge, \
instrumental parts, outro). Spread the sections over the whole song length, including intro, \
instrumental breaks and outro where nothing is sung (give those scenes text "(instrumental)")."""
    given = parse_cast(spec.get("cast") or "")
    if given:
        cast_rule = ("- THE CAST IS GIVEN (below). Use these characters with these exact names "
                     "and copy each look word for word. Only add a character who is clearly in "
                     "the text but missing from the list.\n\nTHE CAST:\n" +
                     "\n".join(f"{c['name']}: {c['look']}" for c in given))
    elif nobody:
        cast_rule = "- There are no recurring characters: return an empty characters list."
    else:
        cast_rule = ("- List every recurring character who appears on screen with ONE fixed "
                     "look, detailed enough that an image AI draws the same character every time "
                     "(no changes between scenes unless the story says so). If the direction "
                     "means there is no main character, return an empty list.")
    cast_rule += ("\n- Each character is ONE individual. Groups and crowds (classmates, the "
                  "meadow animals, a choir) are not characters: describe them inside the shots. "
                  "A look never mentions another character, not even for size.")
    cartoon_intro = (" For a silent cartoon it is one or two clips: the place, then the character "
                     "happy and unaware of the trouble to come."
                     if spec["kind"] == "cartoon" else "")
    prompt = f"""{task}

Then:
{cast_rule}
- ALWAYS begin with an INTRO scene (section "Intro") of opening pictures before any words: \
establish the world and the place, and introduce the main character(s) if there are any. For a \
song it covers the instrumental intro (about 8-15 seconds if you can't tell). For a story it is \
about 16 seconds of opening pictures before the narration starts; include it in the total.{cartoon_intro}
- Write "approach": the direction turned into plain rules for every shot.
- Split it into scenes in order, each with its setting described the same way every time it \
returns, the exact text it covers, and how many seconds it lasts. The scene seconds must add up \
to the total.

The art style chosen for every picture is "{spec.get('style_name') or 'the chosen style'}" (it \
is added to each prompt automatically). Never describe a different medium or style (for \
example don't call it 3D if the style is pencil or watercolor), and keep the art style out of \
character looks.

Title given by the user (keep it if present): {spec.get('title') or '(none)'}

THE {text_label(spec)}:
{text[:60000]}"""
    if progress:
        progress(0.05, f"{C.ai_name()} is writing the cartoon's gags…" if spec["kind"] == "cartoon"
                 else f"{C.ai_name()} is reading the {'story' if spec['kind'] == 'story' else 'lyrics'}…")
    res = C.ask(prompt, PLAN, system=SYSTEM, timeout=900)
    if not res.get("scenes"):
        raise StoryError("The AI couldn't split that into scenes. Check the text and try again.")
    if nobody and not given:                     # "no main character" means none, whatever the AI says
        res["characters"] = []
    for c in res.get("characters", []):          # the user's own words always win
        for g in given:
            if g["name"].lower() == c["name"].strip().lower():
                c["name"], c["look"] = g["name"], g["look"]
    for g in given:
        if not any(g["name"].lower() == c["name"].lower() for c in res.get("characters", [])):
            res.setdefault("characters", []).append({"name": g["name"], "look": g["look"],
                                                     "short": short_look(g["look"]), "voice": ""})
    for c in res.get("characters", []):
        c["short"] = (c.get("short") or "").strip() or short_look(c["look"])
    if spec["kind"] == "music":
        res["seconds"] = float(spec["song_seconds"])
    elif spec["kind"] == "cartoon":
        res["seconds"] = float(spec["cartoon_seconds"])
    else:
        res["seconds"] = max(10.0, float(res.get("seconds") or words / WORDS_PER_SEC))
    first = res["scenes"][0]
    if not re.search(r"intro|opening", f"{first.get('section', '')} {first['title']}", re.I):
        intro = 2 * int(spec.get("clip") or 8)       # the AI forgot the intro: add one
        res["scenes"].insert(0, {
            "title": "Opening", "section": "Intro", "place": first["place"],
            "text": "(opening pictures before the words begin)", "seconds": intro,
            "mood": first.get("mood", ""),
            "concept": "Establish the world and the place, and introduce the main character "
                       "before the first words."})
        if spec["kind"] == "story":
            res["seconds"] += intro
    # scene lengths must fill the whole video
    total = sum(max(1.0, float(s["seconds"])) for s in res["scenes"])
    for s in res["scenes"]:
        s["seconds"] = max(1.0, float(s["seconds"])) * res["seconds"] / total
    return res


def short_look(look, words=20):
    """A character's look cut to its first ~20 words (when the AI didn't give a short one)."""
    w = (look or "").split()
    if len(w) <= words:
        return " ".join(w).rstrip(".")
    cut = " ".join(w[:words])
    return (cut.rsplit(",", 1)[0] if "," in cut else cut).rstrip(".,")


def parse_cast(text):
    """Characters typed by the user, one per line: "Name: what they look like" (also accepts
    "Name - look"). Lines without a name continue the character above."""
    cast = []
    for line in (text or "").splitlines():
        line = line.strip().lstrip("-*• ").strip()
        if not line:
            continue
        m = re.match(r"^([^:]{1,40}?)(?:\s*:\s*|\s+[-–]\s+)(.+)$", line)
        if m:
            cast.append({"name": m.group(1).strip(), "look": m.group(2).strip()})
        elif cast:
            cast[-1]["look"] += " " + line
    return cast


CAST = {"type": "object", "properties": {"characters": {"type": "array", "items": CHAR}},
        "required": ["characters"], "additionalProperties": False}


def suggest_cast(spec):
    """The AI describes every character for the user to check and edit before building."""
    import ss_claude as C
    text = (spec.get("text") or "").strip()
    if not text:
        raise StoryError("Describe your cartoon idea first." if spec.get("kind") == "cartoon"
                         else "Paste or load the " + (
                             "story script" if spec.get("kind") == "story" else "song lyrics")
                         + " first.")
    given = parse_cast(spec.get("cast") or "")
    if spec.get("onscreen") in ("none", "nopeople") and not given:
        return []                                # no recurring characters wanted
    kept = ""
    if given:
        kept = ("Characters the user already described (keep their words, fill in anything "
                "missing, then add the others):\n" +
                "\n".join(f"{c['name']}: {c['look']}" for c in given))
    style = f"Art style: {spec['style_name']}." if spec.get("style_name") else ""
    direction = (f"The user's direction (follow it): {spec['direction']}"
                 if spec.get("direction") else "")
    what = kind_name(spec.get("kind"))
    cute = ("This is a wordless slapstick cartoon. " + craft.CUTE + "\n"
            if spec.get("kind") == "cartoon" else "")
    res = C.ask(f"""Describe every recurring character who will appear on screen in this {what} \
(if the direction means there is no main character, return an empty list), so an \
image AI draws each one exactly the same in every picture. For each: name, and one fixed look in \
a single paragraph (species and age, build, face, eyes, skin or fur, hair colour/length/style, \
outfit with colours and materials, shoes, accessories). Keep looks simple and distinctive so they \
are easy to keep consistent, family-friendly, and fitting the art style, but don't write the art \
style itself into the look (it is added to every prompt separately). Each character is ONE \
individual: groups and crowds (classmates, the animals, a choir) are not characters. A look never \
mentions or compares to another character, not even for size (say "about one metre tall", not \
"as tall as the girl"), because each look is also used for a picture of that character alone.
{cute}{style}
{direction}
{kept}

{text_label(spec)}:
{text[:40000]}""", CAST, system=SYSTEM, timeout=600)
    return res.get("characters", [])


IDEAS = {
    "type": "object",
    "properties": {"ideas": {"type": "array", "items": {
        "type": "object",
        "properties": {"name": {"type": "string", "description": "2-5 words"},
                       "direction": {"type": "string", "description": "3-5 sentences: who we "
                                     "see, where, what happens from start to end, and the "
                                     "big visual moment for the chorus"}},
        "required": ["name", "direction"], "additionalProperties": False}}},
    "required": ["ideas"], "additionalProperties": False,
}


def brainstorm(lyrics, notes="", style_name="", progress=None, onscreen="auto"):
    """A few different directions for a music video, from the lyrics."""
    import ss_claude as C
    if not (lyrics or "").strip():
        raise StoryError("Paste the song lyrics first, then brainstorm.")
    if onscreen in ("none", "nopeople"):
        mix = ("Every idea has NO main character: " + (ON_NOPEOPLE if onscreen == "nopeople"
                                                       else ON_NONE) + " Make the 4 ideas "
               "clearly different in setting, journey and visual thread.")
    else:
        mix = ("Mix approaches: a little story with characters that follows the lyrics, a "
               "B-roll video with no main character (different people of all ages and nature "
               "that fit each line), a journey through changing places, and one surprising "
               "idea." + (" The video follows main characters." if onscreen == "main" else ""))
    res = C.ask(f"""Suggest 4 clearly different directions for a music video of this song. \
{mix} Keep every idea warm, wholesome, closely matched to what the lyrics are about, and easy \
for image and video AI to make (simple settings, clear actions). Each idea needs one visual \
thread that ties the video together and a big, memorable image for the chorus.
{f"Art style that will be used: {style_name}." if style_name else ""}
{f"What the user is thinking of so far (build on it): {notes}" if notes else ""}

LYRICS:
{lyrics[:20000]}""", IDEAS, system=SYSTEM, timeout=600)
    return res.get("ideas", [])[:6]


# ---------------------------------------------------------------------------
# talking the direction over before the whole shot list is written
# ---------------------------------------------------------------------------
TALK = {
    "type": "object",
    "properties": {
        "heard": {"type": "string", "description": "1-2 plain sentences: what you understand "
                  "the song or story to be about and the feeling it should leave"},
        "plan": {"type": "string", "description": "the direction for the video so far, 4-8 "
                 "short plain sentences: who we see (a main character, different people each "
                 "time, or no people), where, how it moves from start to end, what the chorus "
                 "or big moments look like, how it opens and ends, and anything to avoid"},
        "questions": {"type": "array", "items": {
            "type": "object",
            "properties": {"q": {"type": "string", "description": "one short, plain question"},
                           "options": {"type": "array", "items": {"type": "string"},
                                       "description": "2-4 concrete suggested answers that fit "
                                       "this song or story, each under 12 words"}},
            "required": ["q", "options"], "additionalProperties": False}},
    },
    "required": ["heard", "plan", "questions"],
    "additionalProperties": False,
}


def talk(spec, rounds=None):
    """One turn of talking the direction over: the AI's current plan, plus the questions that
    would change the video most. `rounds` is what was asked and answered so far."""
    import ss_claude as C
    text = (spec.get("text") or "").strip()
    cartoon = spec.get("kind") == "cartoon"
    music = spec.get("kind") not in ("story", "cartoon")
    if not text:
        raise StoryError("Describe your cartoon idea first." if cartoon else
                         "Paste or load the " + ("song lyrics" if music else "story script") +
                         " first.")
    rounds = rounds or []
    direction = (spec.get("direction") or "").strip()
    given = parse_cast(spec.get("cast") or "")
    facts = []
    if music:
        secs = float(spec.get("song_seconds") or 0)
        clip = int(spec.get("clip") or 8)
        if secs:
            facts.append(f"The song is {secs:.0f} seconds long, about {round(secs / clip)} "
                         f"clips of {clip} seconds.")
        facts.append(on_screen(spec))
    elif cartoon:
        secs, clip = float(spec.get("cartoon_seconds") or 90), int(spec.get("clip") or 5)
        facts.append(f"It will be about {secs:.0f} seconds long, about {round(secs / clip)} "
                     f"clips of {clip} seconds. " + CARTOON_RULES + "\nFor a silent cartoon, "
                     "good questions are about the character and what they want, the place, "
                     "the kinds of gags (and anything too rough), a running gag, and how it "
                     "ends. " + ("The user has already started it: ask about what is missing "
                                 "or where they are stuck, and keep what they have."
                                 if spec.get("started") else ""))
    else:
        facts.append("It is a story read aloud as narration over the pictures, in 8-second "
                     "clips. The story itself sets what happens; talk about how to show it.")
    if spec.get("style_name"):
        facts.append(f"Art style (already chosen): {spec['style_name']}.")
    if given:
        facts.append("Characters the user has set up:\n" +
                     "\n".join(f"{c['name']}: {c['look']}" for c in given))
    history = []
    for i, r in enumerate(rounds, 1):
        lines = []
        for q, a in zip(r.get("questions") or [], r.get("answers") or []):
            a = (a or "").strip()
            lines.append(f"Q: {q.get('q', '')}\nA: {a or '(skipped: your choice)'}")
        if (r.get("note") or "").strip():
            lines.append(f"The user also said: {r['note'].strip()}")
        if (r.get("plan") or "").strip():
            lines.append(f"The plan as the user last saw it{' (they edited it: keep their edits)' if r.get('edited') else ''}:\n{r['plan'].strip()}")
        history.append(f"ROUND {i}\n" + "\n".join(lines))
    if history:
        turn = ("Fold their answers and anything they said into the plan (their words win over "
                "your ideas; a skipped question is yours to decide). Then ask only follow-up "
                "questions that would still really change the video, at most 3; return no "
                "questions when the plan is clear enough to build.")
    else:
        turn = ("This is the start. Write a first plan from what you have, then ask the 3-5 "
                "questions whose answers would change the video most.")
    words = "cartoon idea" if cartoon else "lyrics" if music else "story"
    prompt = f"""You are talking with the studio owner about the direction of this \
{"silent cartoon" if cartoon else "music video" if music else "story video"} BEFORE you write the shot list, the way a director \
talks a video over with the client first. Be warm and brief.

{turn}

Good questions are about what the direction leaves open: the main idea or thread that ties the \
video together, who is on screen (only if it isn't already clear), the places and season, how \
literally to show the words, what the chorus or big moments look like, the feel and pace, how it \
opens and ends, and anything to avoid. Never ask about the art style, picture shape, song length \
or clip length (those are chosen with buttons), and never ask what is already answered. \
{"If the direction doesn't make clear who is on screen, make that your FIRST question, with these options: one main character (or a few) the video follows / no main character: different people of all ages in different shots, mixed with nature (B-roll) / no people, only nature and animals. Until it is answered, write the plan for the likeliest choice. " if music and (spec.get("onscreen") or "auto") == "auto" and not rounds else ""}Use \
plain everyday words, one idea per question, and give 2-4 concrete suggested answers that fit \
this {words} (the user clicks one or types their own).

The plan must follow the user's direction and answers exactly. If there is no recurring main \
character, say "No main character (B-roll)" or "No people" plainly in the plan.

THE USER'S DIRECTION SO FAR: {direction or "(none yet)"}
{chr(10).join(facts)}
Title: {spec.get('title') or '(none)'}

{chr(10).join(history) if history else ""}

THE {words.upper()}:
{text[:40000]}"""
    res = C.ask(prompt, TALK, system=SYSTEM, timeout=600)
    qs = [q for q in res.get("questions") or [] if (q.get("q") or "").strip()][:5]
    for q in qs:
        q["options"] = [o.strip() for o in q.get("options") or [] if o.strip()][:4]
    return {"heard": res.get("heard", "").strip(), "plan": res.get("plan", "").strip(),
            "questions": qs}


# ---------------------------------------------------------------------------
# step 2: the shots
# ---------------------------------------------------------------------------
PICTURE_RULES = ("the TEXT-TO-IMAGE prompt, SHORT: 1-3 sentences, about 25-50 words. Start "
                 "with the shot size and angle (wide shot, medium shot, close-up, overhead, "
                 "low angle...), then who or what is in it and what they are doing at the START "
                 "of the clip (a recurring character by their short look from the cast list, "
                 "word for word; anyone else by a few words of age, hair and clothing), then the "
                 "place and the light. Concrete and specific, no filler words. Image AIs don't "
                 "know names, so never use names. Describe what IS there; never write 'no ...'. "
                 "No words, signs or letters in the picture. Don't add the art style or the "
                 "picture shape; they are added automatically. " + RULES_LINE)
MOTION_RULES = ("the IMAGE-TO-VIDEO prompt for MiniMax Hailuo, SHORT: 1-2 sentences, about "
                "15-35 words. The subject first and one clear, visible action that fits the clip "
                "and the words, plus a touch of natural movement (hair, leaves, water, light), "
                "then the camera move in plain words. One continuous shot, only what is already "
                "in the picture, believable motion (children move like real children), never "
                "write 'no ...'. Video AIs drift into slow motion and vague movement, so: use a "
                "strong, specific verb (hops, turns, reaches, tumbles; never just 'moves'), say "
                "where the action starts and where it ENDS, and give its pace (quickly, briskly, "
                "at natural speed); leave out words that slow it down (dreamy, graceful, "
                "gently drifting, slowly) unless the moment is meant to be slow. Don't describe "
                "the picture again; spend the words on what moves. Say what stays still when it "
                "matters, and when the camera doesn't move say 'the camera stays perfectly "
                "still'. Anyone who isn't speaking keeps their mouth closed: say 'lips closed' "
                "or give the mouth something to do (a smile, a yawn).")
PICTURE_RULES_TYPED = PICTURE_RULES.replace(
    "Start with the shot size and angle (wide shot, medium shot, close-up, overhead, low "
    "angle...), then",
    "Start with the chosen shot type's opening words, word for word (for a CU: \"Close-up "
    "of\"), then the subject straight away (any angle, like low or from behind, goes after "
    "the subject), then")
SHOT = {
    "type": "object",
    "properties": {
        "scene": {"type": "integer", "description": "scene number, from 1"},
        "extra": {"type": "boolean", "description": "true for an extra shot (close-up, "
                  "cutaway, reaction, detail) that the timing doesn't strictly need"},
        "words": {"type": "string", "description": "the narration or lyrics heard during this "
                  "shot, word for word; for intro, instrumental or extra shots a short note "
                  "like \"Gentle musical opening\""},
        "characters": {"type": "array", "items": {"type": "string"},
                       "description": "names of the characters visible in the picture"},
        "title": {"type": "string", "description": "a short shot name, 2-6 words"},
        "purpose": {"type": "string", "description": "the shot description: one sentence on "
                    "what this shot is for in the story"},
        "picture": {"type": "string", "description": PICTURE_RULES},
        "motion": {"type": "string", "description": MOTION_RULES},
        "camera": {"type": "string", "enum": CAMERA,
                   "description": "the MiniMax camera command matching the camera move"},
        "camera2": {"type": "string", "enum": [""] + CAMERA,
                    "description": "optional second move at the same time, or empty"},
    },
    "required": ["scene", "extra", "title", "purpose", "words", "characters", "picture",
                 "motion", "camera", "camera2"],
    "additionalProperties": False,
}
SHOTS = {"type": "object", "properties": {"shots": {"type": "array", "items": SHOT}},
         "required": ["shots"], "additionalProperties": False}
TYPE_FIELD = "shot_type"


def with_type(schema, before):
    """A copy of an object schema with the shot type added (an enum of the codes) just before
    the field `before`, so the model picks the type before it writes that field."""
    codes = [t["code"] for t in shot_types()]
    field = {"type": "string", "enum": codes,
             "description": "the shot type's code, from the SHOT TYPES menu"}
    props = {}
    for k, v in schema["properties"].items():
        if k == before:
            props[TYPE_FIELD] = field
        props[k] = (dict(v, description=PICTURE_RULES_TYPED)
                    if k == "picture" and v.get("description") == PICTURE_RULES else v)
    req = []
    for k in schema["required"]:
        if k == before:
            req.append(TYPE_FIELD)
        req.append(k)
    return dict(schema, properties=props, required=req)


def shots_schema():
    """The shot list schema; with the shot types when the types file is there."""
    if not shot_types():
        return SHOTS
    return {"type": "object", "properties": {"shots": {"type": "array",
                                                        "items": with_type(SHOT, "picture")}},
            "required": ["shots"], "additionalProperties": False}


def mix_text(n=None):
    """The rough mix of types: shares, or for n shots how many of each."""
    mix = shot_type_data()["mix"]
    if isinstance(mix, str):
        return mix
    parts = []
    for key, share in mix.items():
        codes = " or ".join(c for c in key.split("+") if shot_type(c))
        if not codes:
            continue
        try:
            share = float(share)
        except (TypeError, ValueError):
            continue
        if n:
            k = share * n
            parts.append(f"{'about ' + str(round(k)) if k >= 0.75 else 'now and then one'} "
                         f"{codes}")
        else:
            parts.append(f"{codes} {round(share * 100)}%")
    return ", ".join(parts)


def type_rules(n_shots=None):
    """The SHOT TYPES menu and how to use it, for the request (n_shots: how many shots this
    request plans, for a concrete mix)."""
    d = shot_type_data()
    lines = []
    for t in d["types"]:
        lo, hi = t["characters"]
        who = (f"{lo}" if lo == hi else f"{lo} to {hi}") + " recurring character" + \
            ("" if hi == 1 else "s")
        lines.append(f"- {t['code']}, {t['name']}: {t['purpose']}. Framing: {t['framing']}. "
                     f"On screen: {who}. Cameras that suit it: "
                     f"{', '.join('[' + c + ']' for c in t['cameras'])}. "
                     f"Picture prompt starts: \"{t['opening']}\". {t['guidance']}.")
    unit = " -> ".join(d["scene_unit"]) or "EST -> WS or MS -> CU -> REACT -> INS or EMPTY"
    return f"""SHOT TYPES: every shot has exactly one, from this menu; put its code in \
"shot_type" before writing the prompts.
{chr(10).join(lines)}

HOW TO USE THEM: a scene usually goes {unit} (establishing, then wide or medium, then a \
close-up, then a reaction, then a detail or an empty frame). Vary the type from shot to shot, \
and never put two shots of the same type back to back on the same character. Whenever \
something happens, follow it with a reaction shot (REACT) of whoever saw it. A rough mix for a \
whole video: {mix_text() or 'mostly close-ups, then medium, wide and reaction shots, a few details'}\
{f'; for the {n_shots} shots asked for here that means roughly: ' + mix_text(n_shots) if n_shots and isinstance(d['mix'], dict) else ''}. \
Treat those numbers as targets: close-ups (CU or XCU) are the most common type, \
medium shots (MS) are only connectors between them, and an establishing shot (EST) is only for \
the first shot of a scene or a new place. Every clip is trimmed to its best few seconds in the \
edit, so choose the type for the story moment, never for the clip length: a close-up or a \
reaction works as a main shot too. \
"characters" lists exactly who is visible, so it must fit the type (a two-shot has two, an \
empty frame or point of view has none). The picture prompt starts with the type's opening \
words, word for word, and "camera" (and "camera2") must be one of the cameras that suit the \
type."""


def shot_counts(plan, clip):
    """Shots each scene needs (one per clip), and how many extras."""
    # main shots fill the length exactly (one per clip), shared out by each scene's length
    exact = [s["seconds"] / clip for s in plan["scenes"]]
    want = max(len(exact), math.ceil(plan["seconds"] / clip - 0.1))
    need = [max(1, int(x)) for x in exact]
    left = want - sum(need)
    for i in sorted(range(len(exact)), key=lambda i: -(exact[i] - int(exact[i])))[:max(0, left)]:
        need[i] += 1
    total = sum(need)
    extras = max(2, math.ceil(total * EXTRA))
    # extras go to the longest scenes first
    order = sorted(range(len(need)), key=lambda i: -plan["scenes"][i]["seconds"])
    add = [0] * len(need)
    for k in range(extras):
        add[order[k % len(order)]] += 1
    return need, add


OLD_VARIETY = """Plan exactly the number of main and extra shots asked for in each scene. Keep \
it varied: mix wide shots, medium action shots, close-ups, details and unusual angles (overhead, \
low, through a doorway or leaves), with never more than two close-ups or head shots in a row. \
Choose the camera move that suits each moment: calmer moves ([Static shot], [Push in], [Pan \
left/right]) in verses and quiet parts, livelier ones ([Tracking shot], [Truck left/right], \
[Pedestal up], [Pull out]) in choruses and big moments. Keep both prompts short."""


def make_shots(spec, plan, progress=None, cancel=None, per_request=24):
    import ss_claude as C
    clip = int(spec["clip"])
    schema = shots_schema()
    typed_rules = ""
    if schema is not SHOTS:
        typed_rules = ("{TYPES}" + "\n\nPlan exactly the number of main and extra shots "
                       "asked for in each scene, with unusual angles too (overhead, low, "
                       "through a doorway or leaves) where they fit the type. Choose the camera "
                       "move that suits each moment from the type's cameras: calmer in verses "
                       "and quiet parts, livelier in choruses and big moments. Keep both "
                       "prompts short.")
    need, add = shot_counts(plan, clip)
    cast = "\n".join(f"- {c['name']}: short look to use in prompts: \"{c['short']}\" "
                     f"(full look, for reference: {c['look']}; {c.get('voice', '')})"
                     for c in plan["characters"])
    direction = (spec.get("direction") or "").strip()
    rules = (f"THE USER'S DIRECTION (follow it exactly): {direction}\n" if direction else "") + \
        f"THE APPROACH FOR EVERY SHOT: {plan.get('approach', '')}\n" + \
        (on_screen(spec) if spec["kind"] == "music" else "") + \
        (CARTOON_RULES if spec["kind"] == "cartoon" else "")
    if spec["kind"] == "cartoon":
        schema = cartoon_schema(schema)
        coverage = (f"Each main shot is one {clip}-second clip. Main shots go in order and "
                    "together play out every beat of each scene's text, one beat per shot: the "
                    "setup, the wind-up, the gag, the reaction. Put each scene's extra shots "
                    "right after the main shot they would cut away from; extras are reaction "
                    "faces, details and cutaways, never a copy of another shot.")
    else:
        coverage = (f"Each main shot is one {clip}-second clip. Main shots go in order and "
                    "together cover all of each scene's text, split evenly so each shot's words "
                    f"fit about {clip} seconds, and each one shows what its words are about. "
                    "Put each scene's extra shots right after the main shot they would cut "
                    "away from; extras are different angles, details or moments, never a copy "
                    "of another shot.")
    # groups of scenes, about per_request shots each
    groups, cur, n = [], [], 0
    for i, s in enumerate(plan["scenes"]):
        k = need[i] + add[i]
        if cur and n + k > per_request:
            groups.append(cur)
            cur, n = [], 0
        cur.append(i)
        n += k
    if cur:
        groups.append(cur)
    shots = []
    for gi, grp in enumerate(groups):
        if cancel and cancel():
            raise StoryError("Stopped.")
        if progress:
            progress(0.15 + 0.8 * gi / len(groups),
                     f"{C.ai_name()} is planning shots for scene {grp[0] + 1}"
                     f"{f' to {grp[-1] + 1}' if len(grp) > 1 else ''} of {len(plan['scenes'])}…")
        scenes = "\n\n".join(
            f"SCENE {i + 1}: {plan['scenes'][i]['title']} ("
            f"{plan['scenes'][i].get('section', '')}, {plan['scenes'][i]['seconds']:.0f} s, "
            f"mood: {plan['scenes'][i]['mood']})\n"
            f"Concept: {plan['scenes'][i].get('concept', '')}\n"
            f"Setting: {plan['scenes'][i]['place']}\n"
            f"Needs {need[i]} main shot(s) of {clip} s each, plus {add[i]} extra shot(s).\n"
            f"Text: {plan['scenes'][i]['text']}" for i in grp)
        before = ""
        if shots:
            last = shots[-3:]
            before = ("\n\nShots already planned (never repeat these ideas; vary from them):\n" +
                      "; ".join(s.get("title", "") for s in shots[:-3]) +
                      "\nThe last shots just before these (continue smoothly):\n" +
                      "\n".join(f"- {s['picture']}" for s in last))
        prompt = f"""{kind_name(spec["kind"]).capitalize()}: \
"{plan['title']}". {plan['summary']}

{rules}

{coverage}

CAST (in the text-to-image prompt, describe a visible character by their short look, word for \
word):
{cast or "(no recurring characters)"}

LOOK OF THE WHOLE VIDEO: {plan.get('visual_rules', '')}
ART STYLE: "{spec.get('style_name', '')}" is added to every picture automatically; never write a \
different medium or style into the prompts (no "3D" unless the style is 3D).

{scenes}{before}

{typed_rules.replace('{TYPES}', type_rules(sum(need[i] + add[i] for i in grp))) if typed_rules else OLD_VARIETY}"""
        res = C.ask(prompt, schema, system=SYSTEM, timeout=1200)
        for s in res.get("shots", []):
            s["scene"] = min(max(1, int(s.get("scene") or grp[0] + 1)), len(plan["scenes"]))
            if TYPE_FIELD in s and not shot_type(s[TYPE_FIELD]):
                s.pop(TYPE_FIELD)                   # an unknown code: treat it as untyped
            shots.append(s)
    return shots


# ---------------------------------------------------------------------------
# putting the prompts together
# ---------------------------------------------------------------------------
# a shot size the model wrote at the front of a picture in its own words ("A close up shot
# of", "Wide view:"), replaced by the type's opening words
LEAD_SIZE = re.compile(
    r"^\s*(?:an?\s+)?(?:(?:extreme|very|tight|medium|wide|full[- ]body|full[- ]figure|"
    r"establishing|close|low[- ]angle|high[- ]angle|overhead|eye[- ]level|over[- ]the[- ]"
    r"shoulder|two|point[- ]of[- ]view|pov|reaction|tracking|detail|insert|aerial|empty|quiet|"
    r"side|cinematic)[\s,-]+)*(?:shot|close[- ]?up|view|frame|two[- ]shot)\b"
    r"(?:\s+(?:shot|view)\b)?"
    # an angle right after the size ("Close-up, eye level, of"): the type's words replace it
    r"(?:[\s,]+(?:at\s+|from\s+)?(?:an?\s+)?(?:eye[- ]level|low[- ]angle|high[- ]angle|low|high|"
    r"overhead|above|below|side[- ]on|from the side)\b)*"
    r"(?:[\s,]*(?:of|on|looking at|past|showing|through)\b)?\s*[,:\-\u2013\u2014]?\s*", re.I)


def opening_first(picture, t):
    """The picture text, starting with the type's opening words exactly as written in the
    types file: a paraphrase of them, or another type's opening, is replaced."""
    text = (picture or "").strip()
    op = t["opening"]
    stem = re.sub(r"\s+(?:of|looking at|past)$", "", op)
    m = re.match(re.escape(stem) + r"\s*,?\s+((?:from|at|seen from|in)\b[^,.]{0,40}?)\s*,?\s+"
                 r"(?:of|looking at|past)\s+", text, re.I)
    if m and not text.lower().startswith(op.lower() + " "):
        angle, rest = m.group(1).strip(), text[m.end():]
        k = rest.find(". ")                     # the angle goes after the first sentence's subject
        rest = rest[:k] + f", {angle}" + rest[k:] if k > 0 else rest.rstrip(".") + f", {angle}."
        text = op + " " + rest
    for o in sorted((x["opening"] for x in shot_types()), key=len, reverse=True):
        if o and text.lower().startswith(o.lower()):
            text = text[len(o):].lstrip(" ,:")
            break
    else:
        m = LEAD_SIZE.match(text)
        if m and m.end() < len(text):
            text = text[m.end():]
    first = text.split(" ", 1)[0]
    if first in ("A", "An", "The") or (len(text) > 1 and text[0].isupper() and text[1].islower()):
        text = text[0].lower() + text[1:]       # "Close-up of a girl", not "of A girl"
    return f"{op} {text}".strip()


def picture_prompt(shot, plan, style, aspect):
    """The picture description, then the art style: short (the usual) or the full style text.
    Shot lists made before 1.2 have no "length" and keep the full style. A shot with a type
    starts with the type's opening words (shot lists made before types are left as they were)."""
    t = shot_type(shot.get(TYPE_FIELD))
    pic = opening_first(shot["picture"], t) if t else shot["picture"]
    if style.get("length", "full") == "full":
        return f"{pic.strip()}\n\nArt style: {style_block(style, aspect)}"
    return f"{pic.strip().rstrip('.')}. {style_tag(style, aspect)}"


def fit_camera(shot):
    """A typed shot's camera must suit its type: one that doesn't is swapped for the type's
    first camera (the second, optional move is dropped instead). The model's own choice is
    kept in camera_asked, so a later type change can use it again if it fits."""
    t = shot_type(shot.get(TYPE_FIELD))
    if not t:
        return
    ok = t["cameras"]
    want = shot.setdefault("camera_asked", shot.get("camera", ""))
    want2 = shot.setdefault("camera2_asked", shot.get("camera2", ""))
    shot["camera"] = want if want in ok else ok[0]
    shot["camera2"] = want2 if (not want2 or want2 in ok) else ""
    if want not in ok or (want2 and want2 not in ok):
        log(f"shot {shot.get('n', '?')} ({t['code']}): camera {want!r}/{want2!r} -> "
            f"{shot['camera']!r}/{shot['camera2']!r}")


def minimax_prompt(shot, r=None):
    """The image-to-video prompt, for the video maker chosen on the shot list (Hailuo 2.3's
    bracket camera commands unless another one was chosen; see ss_makers)."""
    import ss_makers as M
    fit_camera(shot)
    return M.prompt(shot, r)


def _secs(x):
    return f"{x:g}"


def check_shots(r):
    """Hints on every shot that has a type (never errors, never blocking): characters that
    don't fit the type, an extra flag the type disagrees with, the same type and characters
    twice in a row, a camera that had to be changed, a slot much longer than the type holds.
    Also each shot's suggested trim: the middle of its type's hold, at most the clip.
    Shots without a type (shot lists made before types) get neither."""
    has_cast = bool(r.get("characters"))
    clip = float(r.get("clip") or 8)
    prev = None
    for s in r["shots"]:
        t = shot_type(s.get(TYPE_FIELD))
        if not t:
            s.pop("warnings", None)
            s.pop("trim", None)
            prev = None
            continue
        w, name = [], t["name"]
        chars = [c for c in s.get("characters") or [] if c]
        lo, hi = t["characters"]
        if has_cast and not lo <= len(chars) <= hi:
            want = f"{lo}" if lo == hi else f"{lo} to {hi}"
            w.append(f"{name}: usually {want} character{'' if hi == 1 else 's'} on screen, "
                     f"but this shot lists {len(chars)}"
                     f"{' (' + ', '.join(chars) + ')' if chars else ''}, so the picture may "
                     "fight its framing.")
        if t["extra"] is not None and bool(s.get("extra")) != t["extra"]:
            w.append(f"{name}: usually a main shot, but this one is marked as an extra."
                     if s.get("extra") else
                     f"{name}: usually an extra shot, but this one is a main shot.")
        key = (t["code"], sorted(c.lower() for c in chars))
        if prev == key:
            w.append("Same shot type and characters as the shot before: it may look like a "
                     "jump cut.")
        asked, asked2 = s.get("camera_asked"), s.get("camera2_asked")
        if asked and asked != s.get("camera"):
            w.append(f"The camera move was changed from [{asked}] to [{s.get('camera')}] to "
                     f"suit this shot type ({name}); check the video prompt's words still "
                     "match.")
        if asked2 and asked2 not in t["cameras"]:
            w.append(f"The second camera move [{asked2}] was left out: it doesn't suit this "
                     f"shot type ({name}).")
        slot = float(s.get("end", 0)) - float(s.get("start", 0))
        if slot > 2 * t["hold"][1]:
            w.append(f"{name}: plays best for about {_secs(t['hold'][0])} to "
                     f"{_secs(t['hold'][1])} seconds, and this slot is {_secs(slot)} seconds, "
                     "so trim it in the edit.")
        s["warnings"] = w
        s["trim"] = round(min(clip, sum(t["hold"]) / 2), 1)
        prev = key
    return r


def type_counts(r):
    """[(code, name, how many)] most to least, and the rough number of generations."""
    n, gens = {}, 0.0
    for s in r.get("shots") or []:
        t = shot_type(s.get(TYPE_FIELD))
        if t:
            n[t["code"]] = n.get(t["code"], 0) + 1
            gens += t["attempts"]
    order = sorted(n, key=lambda c: -n[c])
    return [(c, shot_type(c)["name"], n[c]) for c in order], gens


def shot_hints(r):
    """What the window needs after one shot changed: every typed shot's hints and trim
    (a change can add or clear a "same as the shot before" hint on its neighbour)."""
    return {str(s["n"]): {"warnings": s.get("warnings", []), "trim": s.get("trim")}
            for s in r["shots"] if s.get(TYPE_FIELD)}


def set_type(r, n, code):
    """The user picked another type for shot n: both prompts are put together again (the
    new opening words, a camera that suits it), with no AI call. Saves the shot list."""
    t = shot_type(code)
    if not t:
        raise StoryError("That shot type isn't in the list.")
    shot = next(s for s in r["shots"] if s["n"] == int(n))
    shot[TYPE_FIELD] = t["code"]
    style = r["style"] if r["style"].get("style") else find_style(r["style"]["id"])
    shot["picture_prompt"] = picture_prompt(shot, r, style, r["aspect"])
    shot["minimax_prompt"] = minimax_prompt(shot, r)
    if any(x.get("edit_from") for x in r["shots"]):
        same_place_prompts(r)
    check_shots(r)
    r["files"] = save(r)
    return {"shot": shot, "hints": shot_hints(r)}


def sheet_prompt(char, style, aspect):
    """The character prompt: one full-body reference picture to make first, then attach to
    every shot the character is in."""
    return (f"Full-body character reference image of {char['name']}: "
            f"{char['look'].rstrip('.')}."
            + f" {char['name']} is completely alone in the picture: one single character, with "
            "nobody and nothing else beside them. Standing upright in a relaxed three-quarter "
            "pose, both hands visible, feet fully visible, the complete character from head to "
            "toe. Plain warm ivory studio background, centered composition, a clean consistent "
            f"character design reference.\n\nArt style: {style_block(style, aspect)}")


KEEP_SAME = ("Use the attached picture of this character as the reference. Do not redesign "
             "the character: the same face, proportions, colours, markings and outfit, and the "
             "same art style.")


def expressions_prompt(char, cartoon=False):
    """Made from the character's reference picture: six faces to check the character stays
    the same when the feeling changes (and to attach for close-ups)."""
    moods = ("happy, sad, surprised, annoyed, sneaky, sleepy" if cartoon else
             "happy, sad, surprised, worried, determined, sleepy")
    return (f"{KEEP_SAME} Make an expression sheet of {char['name']}: six head-and-shoulders "
            f"views of the same character in a grid of three across and two down, on a plain "
            f"warm ivory background, one feeling each: {moods}. Big, clear expressions. Only "
            "the character, with nothing written anywhere.")


def turnaround_prompt(char):
    """Made from the reference picture: front, side and back, so shots from behind match."""
    return (f"{KEEP_SAME} Make a turnaround sheet of {char['name']}: the same character "
            "standing in the same relaxed pose, seen from the front, from the side and from "
            "the back, side by side, the whole body from head to toe each time, on a plain "
            "warm ivory background. Only the character, with nothing written anywhere.")


def character_extras(r):
    for c in r.get("characters") or []:
        c["expressions_prompt"] = expressions_prompt(c, r.get("kind") == "cartoon")
        c["turnaround_prompt"] = turnaround_prompt(c)


def same_place_prompts(r):
    """Sets drift from picture to picture. So every shot after the first one in a scene also
    gets an "edit" prompt: start from the scene's first picture and change only what the
    shot shows. (Point-of-view and insert shots of new things still work this way: the place
    and the light carry over.)"""
    first = {}
    for s in r["shots"]:
        s.pop("edit_from", None)
        s.pop("edit_prompt", None)
        anchor = first.get(s["scene"])
        if anchor is None:
            first[s["scene"]] = s
            continue
        t = shot_type(s.get(TYPE_FIELD))
        pic = (opening_first(s["picture"], t) if t else s["picture"]).strip()
        s["edit_from"] = anchor["n"]
        s["edit_prompt"] = (
            f"Start from the attached picture (shot {anchor['n']}). Keep the same place, the "
            "same time of day, light and colours, and the same art style, and keep every "
            "character looking exactly the same. Make a new picture of this moment in that "
            f"same place, changing only the view and what is happening: {pic}")


# ---------------------------------------------------------------------------
# all of it
# ---------------------------------------------------------------------------
def build(spec, progress=None, cancel=None):
    say = progress or (lambda f, m: None)
    spec = dict(spec)
    if spec.get("kind") not in ("story", "music", "cartoon"):
        raise StoryError("Choose Music video, Story or Silent cartoon first.")
    if not (spec.get("text") or "").strip():
        raise StoryError("Describe your cartoon idea first." if spec["kind"] == "cartoon" else
                         "Paste or load the " + ("story script." if spec["kind"] == "story"
                                                 else "song lyrics."))
    if spec["kind"] == "story":
        spec["clip"] = 8
    elif spec["kind"] == "cartoon":
        spec["clip"] = int(spec.get("clip") or 5)
        try:
            spec["cartoon_seconds"] = min(900.0, float(spec.get("cartoon_seconds") or 0))
        except (TypeError, ValueError):
            spec["cartoon_seconds"] = 0.0
        if spec["cartoon_seconds"] < 15:
            raise StoryError("Enter how long the cartoon should be (for example 1:30).")
        spec["started"] = bool(spec.get("started"))
    else:
        spec["clip"] = int(spec.get("clip") or 8)
        if not spec.get("song_seconds") or float(spec["song_seconds"]) < 5:
            raise StoryError("Enter how long the song is (for example 3:15).")
    style = dict(spec.get("style") or find_style(spec.get("style_id")))
    style["wording"] = "original" if spec.get("wording") == "original" else "improved"
    style["length"] = "full" if spec.get("style_len") == "full" else "short"
    aspect = spec.get("aspect") or "16:9"
    spec["style_name"] = style.get("name", "")
    import ss_makers as M
    spec["maker"] = spec.get("maker") if spec.get("maker") in M.MAKERS else M.DEFAULT
    agreed = (spec.get("agreed") or "").strip()
    if agreed:                                   # the plan talked over with the user
        mine = (spec.get("direction") or "").strip()
        spec["my_direction"] = mine
        spec["direction"] = (f"{mine}\n\n" if mine else "") + \
            "THE PLAN WE AGREED ON (talked over with the user): " + agreed
    if style["length"] == "short" and not style.get("style_short"):
        try:                                     # one of the user's own styles: shorten it once
            say(0.02, "Writing a short version of your art style…")
            style["style_short"] = shorten_style(style)
            remember_short(style.get("id", ""), style["style_short"])
        except Exception as ex:                  # the first few phrases will do instead
            log("short style skipped", ex)
    plan = read_script(spec, say)
    if cancel and cancel():
        raise StoryError("Stopped.")
    shots = make_shots(spec, plan, say, cancel)
    # times: main shots one clip each, in order; extras sit at the shot they cut away from
    t, n = 0.0, 0
    for s in shots:
        n += 1
        s["n"] = n
        if s.get("extra"):
            s["start"] = max(0.0, t - spec["clip"])
            s["end"] = t
        else:
            s["start"], s["end"] = t, t + spec["clip"]
            t += spec["clip"]
        s["picture_prompt"] = picture_prompt(s, plan, style, aspect)
        s["minimax_prompt"] = minimax_prompt(s, {"kind": spec["kind"], "style": style,
                                                 "maker": spec["maker"]})
    for c in plan["characters"]:
        c["sheet_prompt"] = sheet_prompt(c, style, aspect)
    main = [s for s in shots if not s.get("extra")]
    same_place_prompts({"shots": shots})
    character_extras({"characters": plan["characters"], "kind": spec["kind"]})
    for i, sc in enumerate(plan["scenes"]):                # each scene's place on the clock
        mine = [s for s in shots if s["scene"] == i + 1 and not s.get("extra")]
        sc["start"] = mine[0]["start"] if mine else 0.0
        sc["end"] = mine[-1]["end"] if mine else 0.0
        sc["clips"] = len(mine)
    result = {"kind": spec["kind"], "maker": spec["maker"], "title": plan["title"],
              "summary": plan["summary"],
              "seconds": plan["seconds"], "clip": spec["clip"], "aspect": aspect,
              "visual_rules": plan.get("visual_rules", ""), "approach": plan.get("approach", ""),
              "style": {k: style.get(k, "") for k in ("id", "name", "style", "clean",
                                                      "style_opt", "clean_opt", "style_short",
                                                      "wording", "length")},
              "characters": plan["characters"], "scenes": plan["scenes"], "shots": shots,
              "main_shots": len(main), "extra_shots": len(shots) - len(main),
              "covers": len(main) * spec["clip"], "made": time.strftime("%Y-%m-%d %H:%M"),
              "spec": {k: spec.get(k) for k in ("kind", "title", "song_seconds", "clip",
                                                 "style_id", "aspect", "direction", "cast",
                                                 "wording", "onscreen", "style_len",
                                                 "my_direction", "agreed", "cartoon_seconds",
                                                 "started", "maker")}}
    check_shots(result)
    add_extras(result, style, say)
    say(0.97, "Saving the shot list…")
    result["files"] = save(result)
    say(1.0, f"Done: {len(main)} shots plus {len(shots) - len(main)} extras.")
    return result


def out_dir():
    d = Path(documents_dir()) / "StoryStudio" / "Shot lists"
    d.mkdir(parents=True, exist_ok=True)
    return d


def save(r):
    """A shot list that was opened or saved before goes back into its own file. A new one gets
    a new file: an older list with the same title is never replaced ("Title 2" instead)."""
    f = r.get("files") or {}
    if f.get("json") and f.get("text"):
        js, txt = Path(f["json"]), Path(f["text"])
        d = js.parent
    else:
        d = out_dir()
        base = safe_name(r["title"])[:80]
        name, n = base, 2
        while (d / f"{name} - shot list.json").exists() or (d / f"{name} - shot list.txt").exists():
            name, n = f"{base} {n}", n + 1
        txt, js = d / f"{name} - shot list.txt", d / f"{name} - shot list.json"
    r["files"] = {"text": str(txt), "json": str(js), "folder": str(d)}
    js.write_text(json.dumps(r, indent=1, ensure_ascii=False), encoding="utf8")
    txt.write_text(as_text(r), encoding="utf8")
    return {"text": str(txt), "json": str(js), "folder": str(d)}


def mmss(sec):
    sec = int(round(float(sec)))
    return f"{sec // 60}:{sec % 60:02d}"


def placed_text(r):
    """The text file of a shot list made from clips that already existed."""
    kind = {"story": "Story", "cartoon": "Silent cartoon"}.get(r["kind"], "Music video")
    L = [f"{r['title']}  ({kind}, from your finished clips)", "=" * 60]
    if r.get("summary"):
        L.append(r["summary"])
    L += ["", "Your clips in order" + (", timed to your recording" if r.get("timed") else "")
          + ":", ""]
    for s in r["shots"]:
        L.append(f"Shot {s.get('label') or s['n']}  {mmss(s['start'])}-{mmss(s['end'])}"
                 + (f"  {s['title']}" if s.get("title") else "")
                 + ("  (NEW SHOT TO MAKE)" if s.get("added_by_story_check") else
                    "  (MAKE AGAIN)" if s.get("status") in ("redo clip", "redo picture") else ""))
        if s.get("words"):
            L.append("  Words: " + s["words"])
        if s.get("picture"):
            L.append("  On screen: " + s["picture"])
        if s.get("story_note"):
            L.append("  Why: " + s["story_note"])
        if s.get("picture_prompt") and (s.get("added_by_story_check") or
                                        s.get("status") == "redo picture"):
            L.append("  Text-to-image prompt: " + s["picture_prompt"])
        if s.get("minimax_prompt"):
            L.append(f"  Image-to-video prompt ({_maker_name(r)}): " + s["minimax_prompt"])
        if s.get("end_prompt"):
            via = _end_via(r)
            L.append("  End picture (attach this shot's picture and paste"
                     + (f"; make this shot in {via}" if via else "") + "): " + s["end_prompt"])
        L.append("")
    return chr(10).join(L)


def _maker_name(r):
    import ss_makers as M
    return M.MAKERS[M.maker_of(r)]["full"]


def _end_via(r):
    """The maker to use for shots with an end picture when the chosen one can't (Hailuo 2.3 ->
    Hailuo 02), or ""."""
    import ss_makers as M
    via = M.MAKERS[M.maker_of(r)].get("end_via")
    return M.MAKERS[via]["full"] if via else ""


def as_text(r):
    if r.get("placed"):
        return placed_text(r)
    kind = {"story": "Story", "cartoon": "Silent cartoon"}.get(r["kind"], "Music video")
    L = [f"{r['title']}  ({kind})", "=" * 60, r["summary"], ""]
    sp = r["spec"]
    if sp.get("agreed"):
        if sp.get("my_direction"):
            L += ["Direction: " + sp["my_direction"], ""]
        L += ["The plan we agreed on: " + sp["agreed"], ""]
    elif sp.get("direction"):
        L += ["Direction: " + sp["direction"], ""]
    on = {"main": "Main characters", "none": "No main character (B-roll)",
          "nopeople": "No people"}.get(r["spec"].get("onscreen") or "")
    if on:
        L += ["Who's in it: " + on, ""]
    L += [f"Length: about {mmss(r['seconds'])}   Clips: {r['clip']} seconds each   "
          f"Shape: {r['aspect']}   Art style: {r['style']['name']}",
          f"Shots: {r['main_shots']} main + {r['extra_shots']} extra "
          f"(the main shots cover {mmss(r['covers'])})", ""]
    counts, gens = type_counts(r)
    if counts:
        L += ["Shot types: " + ", ".join(f"{name} {k}" for _, name, k in counts),
              f"About {math.ceil(gens)} video generations to get every shot right (a rough "
              "guide from each type).", ""]
    if r.get("visual_rules"):
        L += ["Keeping it one world: " + r["visual_rules"], ""]
    if r.get("title_image"):
        L += ["TITLE IMAGE (transparent background)", "-" * 60,
              "Make it in ChatGPT and ask for a transparent background (PNG). Nano Banana can't "
              "make true transparency, so remove the background afterwards there.", "",
              r["title_image"]["prompt"], ""]
    if r.get("thumbnail"):
        L += ["YOUTUBE THUMBNAIL", "-" * 60, r["thumbnail"]["prompt"], ""]
    if r.get("suno"):
        L += ["BACKGROUND THEME MUSIC (Suno)", "-" * 60]
        for m in r["suno"]:
            L += [f"{m['name']}:", m["prompt"], ""]
    if r["characters"]:
        L += ["CHARACTERS", "-" * 60,
              "Make each character's picture first, then attach it to every shot they appear in "
              "(ChatGPT: upload it with the prompt; Nano Banana: add it as a reference image and "
              "say \"use this picture for the character's look\").", ""]
        for c in r["characters"]:
            L += [f"{c['name']}: {c['look']}", "", "Character prompt:", c["sheet_prompt"], ""]
            if c.get("expressions_prompt"):
                L += ["Expressions (attach the character's picture):", c["expressions_prompt"],
                      "", "Front, side and back (attach the character's picture):",
                      c["turnaround_prompt"], ""]
    scene = None
    L += ["SHOTS", "-" * 60]
    for s in r["shots"]:
        if s["scene"] != scene:
            scene = s["scene"]
            sc = r["scenes"][scene - 1]
            L += ["", f"SCENE {scene}: {sc['title'].upper()}",
                  f"{sc.get('section', '')} · {mmss(sc.get('start', 0))}-{mmss(sc.get('end', 0))}"
                  f" · {sc.get('clips', 0)} clips", f"Scene concept: {sc.get('concept', '')}", ""]
        tag = "EXTRA shot" if s.get("extra") else "Shot"
        L.append(f"{tag} {s['n']}: {s.get('title', '')}   {mmss(s['start'])}-{mmss(s['end'])}"
                 + (f"   ({', '.join(s['characters'])})" if s.get("characters") else ""))
        if s.get("words"):
            L.append(f"  {'Sounds' if r['kind'] == 'cartoon' else 'Words'}: {s['words']}")
        if s.get("purpose"):
            L.append(f"  What this shot is for: {s['purpose']}")
        t = shot_type(s.get(TYPE_FIELD))
        if t:
            L.append(f"  Shot type: {t['name']} ({t['code']})"
                     + (f"   Keep about {_secs(s['trim'])} s of the clip" if s.get("trim") else ""))
            for h in s.get("warnings") or []:
                L.append(f"  Note: {h}")
        L += ["", "  Text-to-image prompt (ChatGPT / Nano Banana):",
              "  " + s["picture_prompt"].replace("\n", "\n  "), ""]
        if s.get("edit_prompt"):
            L += [f"  Or, to keep the place the same, attach shot {s['edit_from']}'s picture "
                  "and paste:", "  " + s["edit_prompt"], ""]
        L += [
              f"  Image-to-video prompt ({_maker_name(r)}, {r['clip']}-second clip):",
              "  " + s["minimax_prompt"].replace("\n", "\n  "), ""]
        if s.get("end_prompt"):
            via = _end_via(r)
            L += [f"  End picture ({s.get('end_why') or 'where the clip must finish'}): attach "
                  "this shot's picture and paste, then give the result to "
                  + (f"{via} (same video prompt)" if via else "the video maker")
                  + " as the end (last) frame:", "  " + s["end_prompt"], ""]
    L += ["", "TIPS", "-" * 60,
          "- Attach each character's picture to every shot they're in, so they stay the same.",
          "- Each image-to-video prompt is one continuous clip: no cuts inside a clip.",
          "- Extra shots are close-ups and cutaways to use wherever an edit needs one.",
          "- The timing is a plan: line the cuts up with the real narration or song when "
          "editing (StoryStudio's Edit feedback can check the beat)."]
    return "\n".join(L)


# ---------------------------------------------------------------------------
# extras: Suno theme music, YouTube thumbnail, the title lettering
# ---------------------------------------------------------------------------
EXTRAS = {
    "type": "object",
    "properties": {
        "suno": {"type": "array", "description": "3 different background theme music prompts",
                 "items": {"type": "object", "properties": {
                     "name": {"type": "string", "description": "2-4 words, e.g. 'Gentle "
                              "wonder theme'"},
                     "prompt": {"type": "string", "description": "a Suno style prompt, under "
                                "200 characters: genre, instruments, tempo in bpm, feel, and "
                                "end with 'instrumental, no vocals'. Background music that sits "
                                "under narration: gentle, not busy."}},
                     "required": ["name", "prompt"], "additionalProperties": False}},
        "thumbnail": {"type": "string", "description": "the YouTube thumbnail picture, 3-5 "
                      "sentences: the single most eye-catching moment of the video (with no "
                      "main character, the most striking image instead: people or nature), any "
                      "main character described by their look with a big clear expression, a "
                      "simple bold composition readable at small size, bright contrasting "
                      "colours, and empty space on one side where the title will sit"},
        "lettering": {"type": "string", "description": "a few words on the title lettering "
                      "that fit the video's feel, e.g. 'bold rounded cheerful lettering' for a "
                      "fun kids' song, 'elegant warm serif lettering' for a tender song"},
        "title_look": {"type": "string", "description": "how the title lettering should look, "
                       "2-3 sentences: letter shapes, colours, materials or textures, and small "
                       "decorations taken from the story (e.g. leaves, stars), fitting the art "
                       "style and readable for children"},
    },
    "required": ["suno", "thumbnail", "lettering", "title_look"],
    "additionalProperties": False,
}


CARTOON_MUSIC = craft.MUSIC


def extras(r, progress=None):
    """Suno prompts (stories), a thumbnail prompt, and a title image prompt (stories)."""
    import ss_claude as C
    if progress:
        progress(0.94, "Writing the music, thumbnail and title prompts…")
    cast = "\n".join(f"- {c['name']}: {c['look']}" for c in r["characters"])
    scenes = "\n".join(f"- {s['title']}: {s.get('concept', '')} (mood: {s.get('mood', '')})"
                       for s in r["scenes"])
    res = C.ask(f"""For the {kind_name(r['kind'])} \
"{r['title']}": {r['summary']}
{f"The approach: {r['approach']}" if r.get('approach') else ""}
Scenes:
{scenes}
Cast:
{cast or '(none)'}
Art style: {r['style']['name']} (added to the picture prompts automatically; never describe a \
different medium or style)

Write: three Suno prompts for gentle instrumental background theme music that follows the feel \
of the story (each a different take: for example a warm main theme, a lighter playful version, \
a tender emotional version); the YouTube thumbnail picture; and how the title lettering should \
look.{CARTOON_MUSIC if r['kind'] == 'cartoon' else ''}""", EXTRAS, system=SYSTEM, timeout=600)
    return res


def thumbnail_prompt(desc, title, style, aspect="16:9", lettering=""):
    letters = (lettering or "large, clear lettering that fits the feel of the video").strip()
    return (f"{desc.strip()} Bold, eye-catching YouTube thumbnail composition with the title "
            f"\"{title}\" in {letters.rstrip('.')}, large in the empty space and easy to read at "
            f"a small size.\n\nArt style: {style_text(style)} 16:9 landscape composition, "
            "high-resolution, crisp faces and details, clean sharp edges.")


def title_prompt(look, title, style):
    return (f"The title \"{title}\" as standalone title lettering on a fully transparent "
            f"background (PNG with transparency). {look.strip()} Only the title lettering and "
            "its small decorations, centered, with clean crisp edges and nothing behind it."
            f"\n\nArt style: {style_text(style)}")


def add_extras(r, style, progress=None):
    try:
        x = extras(r, progress)
    except StoryError as ex:
        log("script extras skipped", ex)
        return
    r["thumbnail"] = {"desc": x["thumbnail"], "lettering": x.get("lettering", ""),
                      "prompt": thumbnail_prompt(x["thumbnail"], r["title"], style,
                                                 lettering=x.get("lettering", ""))}
    if r["kind"] in ("story", "cartoon"):
        r["suno"] = x["suno"][:3]
        r["title_image"] = {"look": x["title_look"],
                            "prompt": title_prompt(x["title_look"], r["title"], style)}


# ---------------------------------------------------------------------------
# a new version of one prompt
# ---------------------------------------------------------------------------
REDO = {"type": "object", "properties": {"text": {"type": "string"},
                                         "short": {"type": "string"},
                                         "camera": {"type": "string", "enum": CAMERA},
                                         "camera2": {"type": "string", "enum": [""] + CAMERA}},
        "required": ["text", "short", "camera", "camera2"], "additionalProperties": False}
NO_SHORT = ' Set "short" to "".'
REDO_SHOT = {"type": "object", "properties": {
    "title": {"type": "string"}, "picture": {"type": "string"}, "motion": {"type": "string"},
    "characters": {"type": "array", "items": {"type": "string"}},
    "camera": {"type": "string", "enum": CAMERA},
    "camera2": {"type": "string", "enum": [""] + CAMERA}},
    "required": ["title", "picture", "motion", "characters", "camera", "camera2"],
    "additionalProperties": False}


FIXED = {"type": "object", "properties": {"shots": {"type": "array", "items": {
    "type": "object", "properties": {"n": {"type": "integer"}, "picture": {"type": "string"}},
    "required": ["n", "picture"], "additionalProperties": False}}},
    "required": ["shots"], "additionalProperties": False}


def restyle_shots(r, c, old_look, style, progress=None, per_request=12):
    """After a character's look changes, rewrite the text-to-image prompt of every shot they
    are in so it describes the new look (nothing else changes)."""
    import ss_claude as C
    mine = [s for s in r["shots"] if any(x.lower() == c["name"].lower()
                                          for x in s.get("characters", []))]
    new_look = f"{c['short']} (in full: {c['look']})" if c.get("short") else c["look"]
    done = 0
    for k in range(0, len(mine), per_request):
        part = mine[k:k + per_request]
        if progress:
            progress(0.2 + 0.75 * k / max(1, len(mine)),
                     f"Updating {c['name']} in shots {part[0]['n']} to {part[-1]['n']}…")
        typed = all(shot_type(s.get(TYPE_FIELD)) for s in part)
        if typed:
            listing = "\n\n".join(
                f"SHOT {s['n']} (shot type {s[TYPE_FIELD]}, starts \"{shot_type(s[TYPE_FIELD])['opening']}\"): "
                f"{s['picture']}" for s in part)
            schema = {"type": "object", "properties": {"shots": {"type": "array", "items": {
                "type": "object", "properties": {
                    "n": {"type": "integer"},
                    TYPE_FIELD: {"type": "string", "enum": [t["code"] for t in shot_types()]},
                    "picture": {"type": "string"}},
                "required": ["n", TYPE_FIELD, "picture"], "additionalProperties": False}}},
                "required": ["shots"], "additionalProperties": False}
            keep = (" Keep each shot's type and its opening words exactly; return the type in "
                    "\"shot_type\".")
        else:
            listing = "\n\n".join(f"SHOT {s['n']}: {s['picture']}" for s in part)
            schema, keep = FIXED, ""
        res = C.ask(f"""The character {c['name']} has a NEW look. In each text-to-image prompt \
below, change only how {c['name']} is described so it matches the new look exactly (hair, eyes, \
age, outfit and colours). Keep everything else word for word: the framing, the action, the \
other characters, the setting, the light. Characters are described by their look, never by name. \
Use the new short look word for word, and keep each prompt as short as it is now.

OLD LOOK: {old_look}
NEW LOOK: {new_look}

{listing}

Return every shot with its number and the updated prompt in "picture".{keep}""", schema,
                    system=SYSTEM, timeout=600)
        new = {int(x["n"]): x["picture"].strip() for x in res.get("shots", [])}
        for s in part:
            if new.get(s["n"]):
                s["picture"] = new[s["n"]]
                s["picture_prompt"] = picture_prompt(s, r, style, r["aspect"])
                done += 1
    return done


def redo(r, n, which, note="", progress=None):
    """Write a new text-to-image ("picture") or image-to-video ("motion") prompt for shot n,
    or a new look for a character (which="character", n = index). Saves the shot list."""
    import ss_claude as C
    style = r["style"] if r["style"].get("style") else find_style(r["style"]["id"])
    about = (f"the {kind_name(r['kind'])} \"{r['title']}\": "
             f"{r['summary']}")
    spec = r.get("spec") or {}
    rules = ((f"THE USER'S DIRECTION (follow it exactly): {spec['direction']}\n"
              if spec.get("direction") else "") +
             (f"THE APPROACH FOR EVERY SHOT: {r['approach']}\n" if r.get("approach") else "") +
             (on_screen(spec) + "\n" if r["kind"] == "music" and spec.get("onscreen") else "") +
             (CARTOON_RULES + "\n" if r["kind"] == "cartoon" else ""))
    change = f"What the user wants changed: {note}" if note else "Make a fresh, better version."
    if which in ("suno", "thumbnail", "title"):
        if which == "suno":
            cur = r["suno"][int(n)]
            ask = (f"Write a new Suno style prompt for "
                   f"{'lively instrumental cartoon score' if r['kind'] == 'cartoon' else 'gentle instrumental background theme'} "
                   f"music for {about} Current one ({cur['name']}): {cur['prompt']}\n{change}\n"
                   "Under 200 characters: genre, instruments, tempo in bpm, feel, ending with "
                   "'instrumental, no vocals'.")
        elif which == "thumbnail":
            ask = (f"Write a new YouTube thumbnail picture description for {about} Current: "
                   f"{r['thumbnail']['desc']}\n{change}\nRules: "
                   f"{EXTRAS['properties']['thumbnail']['description']}")
        else:
            ask = (f"Describe a new look for the title lettering \"{r['title']}\" for {about} "
                   f"Current: {r['title_image']['look']}\n{change}\nRules: "
                   f"{EXTRAS['properties']['title_look']['description']}")
        res = C.ask(ask + '\nPut it in "text"; set camera to "Static shot" and camera2 to "".' +
                    NO_SHORT, REDO, system=SYSTEM, timeout=300)
        text = res["text"].strip()
        if which == "suno":
            r["suno"][int(n)]["prompt"] = text
            out = {"suno": r["suno"]}
        elif which == "thumbnail":
            lettering = r["thumbnail"].get("lettering", "")
            r["thumbnail"] = {"desc": text, "lettering": lettering,
                              "prompt": thumbnail_prompt(text, r["title"], style,
                                                         lettering=lettering)}
            out = {"thumbnail": r["thumbnail"]}
        else:
            r["title_image"] = {"look": text, "prompt": title_prompt(text, r["title"], style)}
            out = {"title_image": r["title_image"]}
        r["files"] = save(r)
        return out
    if which == "character":
        c = r["characters"][int(n)]
        res = C.ask(f"""Write a new fixed look for {c['name']} in this \
{'story' if r['kind'] == 'story' else 'music video'} ("{r['title']}"): one paragraph with \
species and age, build, face, eyes, skin or fur, hair colour/length/style, outfit with colours \
and materials, shoes, accessories. ONE individual only. Never mention or compare to another \
character, not even for size (say "about one metre tall", never "as tall as the girl"); don't \
mention the art style or medium. Current look: {c['look']}
{f"What to change: {note}" if note else "Make it a fresh, appealing take that still fits."}
Put the look in "text", and the same look in 12-20 words (the key features that identify them at \
a glance: age or species, hair, skin, main outfit colours) in "short"; set camera to \
"Static shot" and camera2 to "".""", REDO, system=SYSTEM, timeout=300)
        old = f"{c['short']} (in full: {c['look']})" if c.get("short") else c["look"]
        c["look"] = res["text"].strip()
        c["short"] = res.get("short", "").strip() or short_look(c["look"])
        c["sheet_prompt"] = sheet_prompt(c, style, r["aspect"])
        changed = restyle_shots(r, c, old, style, progress)
        r["files"] = save(r)
        return {"character": c, "shots_changed": changed}
    shot = next(s for s in r["shots"] if s["n"] == int(n))
    sc = r["scenes"][shot["scene"] - 1]
    cast = "\n".join(f"- {c['name']}: short look \"{c.get('short') or c['look']}\""
                     for c in r["characters"])
    idx = r["shots"].index(shot)
    near = "\n".join(f"- shot {s['n']}: {s['picture'][:200]}" for s in
                     r["shots"][max(0, idx - 2):idx + 3] if s is not shot)
    head = f"""{kind_name(r['kind']).capitalize()} "{r['title']}": {r['summary']}
{rules}
Scene {shot['scene']}: {sc['title']} ({sc.get('section', '')}). {sc.get('concept', '')}
Setting: {sc['place']}
Shot {shot['n']}: {shot.get('title', '')}. {shot.get('purpose', '')}
{'Sound effects heard' if r['kind'] == 'cartoon' else 'Words heard'}: {shot.get('words', '')}
Clip length: {r['clip']} seconds.
CAST (describe a visible character by their short look, word for word):
{cast or '(no recurring characters)'}
Shots next to it (don't repeat them):
{near or '(none)'}"""
    t = shot_type(shot.get(TYPE_FIELD))
    if which == "picture":                       # a whole new shot: the picture and its motion
        if t:                                    # keep the shot type (unless the user asks)
            schema = with_type(REDO_SHOT, "picture")
            pic_rules = PICTURE_RULES_TYPED
            type_note = (f"\n\n{type_rules()}\n\nThis shot is a {t['name']} ({t['code']}). "
                         "Keep that shot type, unless what the user wants needs a different "
                         "one; put the code in \"shot_type\".")
        else:
            schema, pic_rules, type_note = REDO_SHOT, PICTURE_RULES, ""
        res = C.ask(f"""{head}{type_note}

The user doesn't like this shot and wants a new one:
Picture: {shot['picture']}
Motion: {shot['motion']}
{f"What the user wants: {note}" if note else "Write a new, better shot for the same words: a different idea, framing or subject is welcome."}

Write the new shot: "picture" is {pic_rules} "motion" is {MOTION_RULES} Set "camera" (and \
"camera2", or "") to the MiniMax camera command matching the motion; "title" is a short shot \
name, 2-6 words; "characters" lists the names of recurring characters visible (or none).""",
                    schema, system=SYSTEM, timeout=300)
        if t:
            shot[TYPE_FIELD] = res.get(TYPE_FIELD) if shot_type(res.get(TYPE_FIELD)) \
                else t["code"]
        shot["picture"] = res["picture"].strip()
        shot["motion"] = res["motion"].strip()
        shot["title"] = res.get("title", "").strip() or shot.get("title", "")
        shot["characters"] = [x for x in res.get("characters", [])
                              if any(x.lower() == c["name"].lower() for c in r["characters"])]
        shot["camera"], shot["camera2"] = res["camera"], res.get("camera2", "")
        shot.pop("camera_asked", None)          # the new choice is the one to check
        shot.pop("camera2_asked", None)
        shot["picture_prompt"] = picture_prompt(shot, r, style, r["aspect"])
        shot["minimax_prompt"] = minimax_prompt(shot, r)
        if any(x.get("edit_from") for x in r["shots"]):
            same_place_prompts(r)
        check_shots(r)
        r["files"] = save(r)
        return {"shot": shot, "hints": shot_hints(r)}
    res = C.ask(f"""{head}
The text-to-image prompt (the motion must fit this picture): {shot['picture']}

CURRENT IMAGE-TO-VIDEO PROMPT (the user wants a new version): {shot['motion']}
{f"What the user wants changed: {note}" if note else "Write a fresh, better version for the same picture."}

Write the new prompt in "text", following this rule: {MOTION_RULES}
Set camera (and camera2, or "") to the MiniMax camera command that matches the camera move in \
your new text.""" + (f" This is a {t['name']} shot: use only cameras that suit it: "
                     + ", ".join(t["cameras"]) + "." if t else "") + NO_SHORT,
                REDO, system=SYSTEM, timeout=300)
    shot["motion"] = res["text"].strip()
    shot["camera"], shot["camera2"] = res["camera"], res.get("camera2", "")
    shot.pop("camera_asked", None)
    shot.pop("camera2_asked", None)
    shot["minimax_prompt"] = minimax_prompt(shot, r)
    check_shots(r)
    r["files"] = save(r)
    return {"shot": shot, "hints": shot_hints(r)}


def load(path):
    """Open a saved shot list; changes to it are saved back into this same file."""
    p = Path(path)
    r = json.loads(p.read_text(encoding="utf8"))
    txt = p.with_name(re.sub(r"\.json$", ".txt", p.name))
    r["files"] = {"json": str(p), "text": str(txt), "folder": str(p.parent)}
    check_shots(r)                    # only shots with a type; older lists are left as they are
    return r


def recent(limit=8):
    out = []
    for f in sorted(out_dir().glob("* - shot list.json"), key=lambda p: -p.stat().st_mtime)[:limit]:
        try:
            r = json.loads(f.read_text(encoding="utf8"))
            out.append({"path": str(f), "title": r.get("title", f.stem), "kind": r.get("kind"),
                        "made": r.get("made", ""), "shots": len(r.get("shots", []))})
        except (OSError, ValueError):
            continue
    return out
