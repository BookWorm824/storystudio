"""YouTube upload helper: everything to type into YouTube Studio for a finished video.

Titles to choose from, the description (with chapters, the lyrics for a song, and an honest AI
note), tags, and the two settings people get wrong: "Made for kids" and "Altered or synthetic
content". Plus a check of the thumbnail picture before it's uploaded.

It works from a shot list (scenes with their planned times) or from an open Premiere project
(its story script and length). Nothing is uploaded or changed anywhere: the answer is saved as
a text file in Documents\\StoryStudio\\YouTube and shown with copy buttons.

YouTube's rules used here (support.google.com/youtube answers 9884579, 14328491, 9528076):
- Chapters: the first at 0:00, at least three, each at least 10 seconds long.
- Altered or synthetic content: say Yes when something looks real but didn't happen
  (realistic people, places or events made or changed with AI). Clearly animated or
  unrealistic videos (cartoons, storybook art) don't need it.
- Made for kids: Yes when children are the main audience (it's the law in the US, COPPA).
- Description up to 5,000 characters; tags up to 500 characters in all.
- Thumbnails: 1280 x 720 (16:9) is best, at least 640 wide, under 2 MB, JPG or PNG.
"""
import json
import re
from pathlib import Path

from ss_core import StoryError, documents_dir, log, safe_name

CATEGORIES = ["Film & Animation", "Music", "Education", "Entertainment", "People & Blogs"]
SYSTEM = """You help a small family YouTube channel (Safe Harbor Studio: kids' songs, storybook \
stories and silent cartoons made with AI pictures and video) upload its videos. Write warm, \
clear, honest words a parent would trust: no clickbait, no ALL CAPS, no promises the video \
doesn't keep, no made-up facts. Wholesome only; no holiday or seasonal words, tags or hashtags; \
no religious symbols. God and Jesus (and He/Him for God) are always capitalized."""

PACK = {"type": "object", "properties": {
    "titles": {"type": "array", "items": {"type": "string"},
               "description": "3 title choices, each under 70 characters, the clearest first: "
                              "what the video is, in words people search for (for example "
                              "the song name and 'kids song', or the story name and 'bedtime "
                              "story')"},
    "description": {"type": "string",
                    "description": "the description WITHOUT chapters, lyrics, hashtags or an "
                                   "AI note (those are added separately): a first line under "
                                   "150 characters that says what the video is (it shows in "
                                   "search), then 1-3 short paragraphs about it for parents"},
    "tags": {"type": "array", "items": {"type": "string"},
             "description": "10-18 search tags, most important first, lower case"},
    "hashtags": {"type": "array", "items": {"type": "string"},
                 "description": "exactly 3 hashtags, without the # sign, no spaces"},
    "chapters": {"type": "array", "description": "chapters for a video over a minute long "
                 "with clear parts (empty for a short song or one with no parts). At least "
                 "3, the first one at the very start.", "items": {
        "type": "object", "properties": {
            "scene": {"type": "integer", "description": "the scene number this chapter "
                      "starts at, or 0 when no scenes are given"},
            "starts_with": {"type": "string", "description": "when no scenes are given: the "
                            "first 5-8 words of the script where this chapter starts, copied "
                            "exactly; otherwise empty"},
            "name": {"type": "string", "description": "a short chapter name, 2-5 words"}},
        "required": ["scene", "starts_with", "name"], "additionalProperties": False}},
    "made_for_kids": {"type": "object", "properties": {
        "answer": {"type": "string", "enum": ["yes", "no"]},
        "why": {"type": "string", "description": "one plain sentence"}},
        "required": ["answer", "why"], "additionalProperties": False},
    "altered": {"type": "object", "properties": {
        "answer": {"type": "string", "enum": ["yes", "no"],
                   "description": "YouTube's 'Altered or synthetic content' question: yes "
                                  "only if the video looks real (realistic people, places or "
                                  "events that didn't happen); no for clearly animated, "
                                  "painted or storybook-looking videos"},
        "why": {"type": "string", "description": "one plain sentence"}},
        "required": ["answer", "why"], "additionalProperties": False},
    "category": {"type": "string", "enum": CATEGORIES},
    "playlist": {"type": "string", "description": "a short playlist name it fits in"},
    "ai_line": {"type": "string", "description": "one short, honest, friendly line for the "
                "end of the description saying the pictures and animation were made with the "
                "help of AI tools and put together by hand"}},
    "required": ["titles", "description", "tags", "hashtags", "chapters", "made_for_kids",
                 "altered", "category", "playlist", "ai_line"],
    "additionalProperties": False}

THUMB = {"type": "object", "properties": {
    "verdict": {"type": "string", "enum": ["good", "fix"]},
    "good": {"type": "array", "items": {"type": "string"},
             "description": "what works, short plain points"},
    "fix": {"type": "array", "items": {"type": "string"},
            "description": "what to change, short plain points, most important first; empty "
                           "when it's good"},
    "prompt": {"type": "string", "description": "when it needs fixing: a new thumbnail "
               "picture prompt (ChatGPT / Nano Banana), 2-4 sentences, 16:9, that fixes it, "
               "describing only what IS in the picture (never 'no ...' or a list of things to "
               "leave out: image AIs add what they read) and characters by their look, never "
               "by name; otherwise empty"}},
    "required": ["verdict", "good", "fix", "prompt"], "additionalProperties": False}


def mmss(sec):
    sec = int(round(max(0.0, float(sec))))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def folder():
    d = Path(documents_dir()) / "StoryStudio" / "YouTube"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _files(title):
    base = safe_name(title or "My video")[:80] or "My video"
    d = folder()
    return d / f"{base} - YouTube.txt", d / f"{base} - YouTube.json"


def source_from_shotlist(r):
    import ss_makers as MK
    scenes = [{"n": i + 1, "title": sc.get("title", ""), "section": sc.get("section", ""),
               "start": float(sc.get("start") or 0), "text": sc.get("text", "")}
              for i, sc in enumerate(r.get("scenes") or [])]
    style = (r.get("style") or {}).get("name", "")
    return {"from": "shot list", "title": r.get("title", ""), "kind": r.get("kind", ""),
            "summary": r.get("summary", ""), "seconds": float(r.get("seconds") or 0),
            "style": style, "maker": MK.MAKERS[MK.maker_of(r)]["full"],
            "characters": [c.get("name", "") for c in r.get("characters") or []],
            "scenes": scenes, "text": "", "planned": True}


def source_from_project(st, shotlist=None):
    """An open project: its length and story script. A shot list with the same title adds its
    kind, style and scenes (their times are only the plan, so the project's own length is
    used to spread them)."""
    import ss_core as core
    name = Path(st["project"]).stem
    clean = re.sub(r"\s*\((with sound|audio fixed|retimed|karaoke|feedback|story check|"
                   r"linked|lyrics)\)", "", name, flags=re.I).strip()
    clean = re.sub(r"\s*-\s*rough cut$", "", clean, flags=re.I).strip()
    text = ""
    if st.get("story"):
        try:
            text = core.read_story(st["story"]) or ""
        except Exception:
            text = ""
    src = {"from": "project", "title": clean, "kind": "", "summary": "",
           "seconds": float(st.get("duration") or 0), "style": "", "maker": "",
           "characters": [], "scenes": [], "text": text.strip()[:20000], "planned": False}
    if shotlist:
        sl = source_from_shotlist(shotlist)
        plan = max(1.0, sl["seconds"] or 1.0)
        for sc in sl["scenes"]:                  # the plan's times, stretched to the real length
            sc["start"] = sc["start"] / plan * src["seconds"]
        src.update({k: sl[k] for k in ("kind", "summary", "style", "maker", "characters",
                                       "scenes")})
        src["planned"] = True
    return src


def find_shotlist(title):
    """The shot list made for this video, by its title (or None)."""
    import ss_script as SB
    want = re.sub(r"\W+", " ", title or "").strip().lower()
    if not want:
        return None
    for row in SB.recent(limit=60):
        if re.sub(r"\W+", " ", row.get("title", "")).strip().lower() == want:
            try:
                return SB.load(row["path"])
            except Exception:
                return None
    return None


def _chapter_times(src, chapters):
    """Real times for the chapters, and YouTube's rules: the first at 0:00, at least three,
    each at least 10 seconds long. Returns [] when they can't be kept."""
    secs = src.get("seconds") or 0
    if secs < 60:
        return []
    out = []
    words = re.findall(r"[a-z0-9']+", (src.get("text") or "").lower())
    for c in chapters:
        name = (c.get("name") or "").strip()
        if not name:
            continue
        t = None
        sc = int(c.get("scene") or 0)
        if sc and src.get("scenes") and 1 <= sc <= len(src["scenes"]):
            t = src["scenes"][sc - 1]["start"]
        elif c.get("starts_with") and words:
            key = re.findall(r"[a-z0-9']+", c["starts_with"].lower())[:6]
            if key:
                for i in range(len(words) - len(key) + 1):
                    if words[i:i + len(key)] == key:
                        t = i / len(words) * secs
                        break
        if t is not None:
            out.append([t, name])
    out.sort()
    if not out:
        return []
    out[0][0] = 0.0
    kept = [out[0]]
    for t, name in out[1:]:
        if t - kept[-1][0] >= 10 and secs - t >= 10:
            kept.append([t, name])
    return kept if len(kept) >= 3 else []


def _lyrics(src):
    if src.get("kind") != "music":
        return ""
    if src.get("scenes"):
        return "\n\n".join(sc["text"].strip() for sc in src["scenes"]     # not "(instrumental)"
                           if sc.get("text") and not re.fullmatch(r"\s*[(\[][^)\]]*[)\]]\s*",
                                                                  sc["text"]))
    return src.get("text") or ""


def assemble(pack, keep_ai_line=True):
    """The whole description, ready to paste."""
    head = [pack["description"].strip()]
    if pack.get("chapter_lines"):
        head.append("\n".join(f"{mmss(t)} {name}" for t, name in pack["chapter_lines"]))
    tail = []
    if keep_ai_line and pack.get("ai_line"):
        tail.append(pack["ai_line"].strip())
    if pack.get("hashtags"):
        tail.append(" ".join("#" + h for h in pack["hashtags"]))
    join = lambda parts: "\n\n".join(p for p in parts if p)
    lyrics = (pack.get("lyrics") or "").strip()
    if lyrics:                                  # the lyrics get whatever room is left
        room = 5000 - len(join(head + ["Lyrics:\n"] + tail)) - 4
        if room < 40:
            lyrics = ""
        elif len(lyrics) > room:
            lyrics = lyrics[:room - 1].rstrip() + "…"
    text = join(head + (["Lyrics:\n" + lyrics] if lyrics else []) + tail)
    if len(text) > 5000:                        # still too long: shorten the description itself
        keep = join(tail)
        text = join([join(head)[:max(0, 4996 - len(keep) - 3)].rstrip() + "…", keep])
    return text[:5000]


def _tags(tags):
    out, n = [], 0
    for t in tags:
        t = re.sub(r"[<>#]", "", t or "").strip()
        if not t or t.lower() in (x.lower() for x in out):
            continue
        size = len(t) + (2 if " " in t else 0)      # YouTube counts the quotes around "two words"
        if n + size + (1 if out else 0) > 500:
            break
        n += size + (1 if out else 0)
        out.append(t)
    return out


def as_text(pack):
    L = [f"YouTube upload helper: {pack['title']}", "=" * 60, "",
         "TITLE (choose one)"] + [f"- {t}" for t in pack["titles"]] + [
        "", "DESCRIPTION", pack["full_description"], "",
        "TAGS", ", ".join(pack["tags"]), "",
        "SETTINGS IN YOUTUBE STUDIO",
        f"- Audience: {'Yes, it is made for kids' if pack['made_for_kids']['answer'] == 'yes' else 'No, it is not made for kids'}. "
        f"{pack['made_for_kids']['why']}",
        f"- Altered or synthetic content: {pack['altered']['answer'].capitalize()}. "
        f"{pack['altered']['why']}",
        f"- Category: {pack['category']}",
        f"- Playlist: {pack['playlist']}"]
    if pack.get("chapter_note"):
        L += ["", pack["chapter_note"]]
    if pack.get("thumb"):
        th = pack["thumb"]
        L += ["", f"THUMBNAIL CHECK ({Path(th['path']).name}): "
              f"{'looks good' if th['verdict'] == 'good' else 'could be better'}"]
        L += [f"- {x}" for x in th.get("good", [])] + [f"- Fix: {x}" for x in th.get("fix", [])]
        if th.get("prompt"):
            L += ["New thumbnail prompt:", th["prompt"]]
    return "\n".join(L) + "\n"


def save(pack):
    txt, js = _files(pack["title"])
    js.write_text(json.dumps(pack, indent=1, ensure_ascii=False), encoding="utf8")
    txt.write_text(as_text(pack), encoding="utf8")
    pack["files"] = {"text": str(txt), "json": str(js), "folder": str(txt.parent)}
    js.write_text(json.dumps(pack, indent=1, ensure_ascii=False), encoding="utf8")
    return pack


def load(title):
    """The helper made for this title before, or None."""
    _, js = _files(title)
    try:
        return json.loads(js.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return None


def make(src, progress=None):
    import ss_claude as C
    say = progress or (lambda f, m: None)
    if not src.get("title"):
        raise StoryError("This video needs a name first.")
    say(0.1, f"{C.ai_name()} is writing your title, description and tags…")
    scenes = "\n".join(f"Scene {sc['n']} ({mmss(sc['start'])}, {sc['section']}): {sc['title']}"
                       for sc in src.get("scenes") or [])
    kind = {"music": "a kids' song / music video", "story": "a narrated storybook story",
            "cartoon": "a silent slapstick cartoon (no words)"}.get(src.get("kind"), "")
    text = src.get("text") or _lyrics(src)
    res = C.ask(f"""Write the YouTube upload details for this video.

Video: "{src['title']}"{f", {kind}" if kind else ""}, {mmss(src.get('seconds') or 0)} long.
{f"What it's about: {src['summary']}" if src.get('summary') else ""}
{f"Art style: {src['style']}" if src.get('style') else ""}
{f"Characters: {', '.join(c for c in src['characters'] if c)}" if src.get('characters') else ""}
Made with AI pictures and AI video clips (don't name the tools in titles, tags or hashtags).
{f"SCENES (chapters must start at one of these scene numbers):{chr(10)}{scenes}" if scenes else ""}
{f"THE SCRIPT / LYRICS:{chr(10)}{text[:12000]}" if text else ""}
{"" if scenes or text else "There is no script, so write from the title; leave chapters empty."}""",
                PACK, system=SYSTEM, timeout=600)
    pack = {"title": src["title"], "source": src["from"], "kind": src.get("kind", ""),
            "titles": [t.strip() for t in res.get("titles", []) if t.strip()][:3] or
            [src["title"]],
            "description": (res.get("description") or "").strip(),
            "tags": _tags(res.get("tags", [])),
            "hashtags": [re.sub(r"[#\s]", "", h) for h in res.get("hashtags", [])
                         if re.sub(r"[#\s]", "", h)][:3],
            "made_for_kids": res["made_for_kids"], "altered": res["altered"],
            "category": res.get("category") or CATEGORIES[0],
            "playlist": (res.get("playlist") or "").strip(),
            "ai_line": (res.get("ai_line") or "").strip(),
            "keep_ai_line": True, "lyrics": _lyrics(src).strip()}
    lines = _chapter_times(src, res.get("chapters") or [])
    pack["chapter_lines"] = lines
    if lines and src.get("planned"):
        pack["chapter_note"] = ("The chapter times come from the plan. Play the finished "
                                "video and change any time that's off before you publish.")
    elif lines:
        pack["chapter_note"] = ("The chapter times are worked out from where each part is in "
                                "the script. Play the finished video and change any time "
                                "that's off before you publish.")
    else:
        pack["chapter_note"] = ""
    pack["full_description"] = assemble(pack)
    say(0.95, "Saving…")
    log("youtube helper:", src["title"], len(lines), "chapters")
    return save(pack)


def set_ai_line(pack, keep):
    pack["keep_ai_line"] = bool(keep)
    pack["full_description"] = assemble(pack, pack["keep_ai_line"])
    return save(pack)


def check_thumbnail(pack, path):
    """Look at a thumbnail picture before it's uploaded: size and shape first (YouTube's
    limits), then the AI judges it for a family channel."""
    import ss_claude as C
    p = Path(path)
    notes = []
    try:
        from PIL import Image
        with Image.open(p) as im:
            w, h = im.size
        if w < 640:
            notes.append(f"It's {w} x {h} pixels: YouTube needs at least 640 wide, and "
                         "1280 x 720 looks best.")
        elif w < 1280:
            notes.append(f"It's {w} x {h} pixels: 1280 x 720 looks sharper on big screens.")
        if h and abs(w / h - 16 / 9) > 0.05:
            notes.append("It isn't the 16:9 shape, so YouTube will add bars or crop it. Make "
                         "it 1280 x 720.")
    except Exception:
        raise StoryError("That picture couldn't be opened. Choose a JPG or PNG.")
    if p.suffix.lower() not in (".jpg", ".jpeg", ".png", ".gif"):
        notes.append("YouTube takes thumbnails as JPG, PNG or GIF. Save it as a JPG first.")
    if p.stat().st_size > 2 * 1024 * 1024:
        notes.append(f"The file is {p.stat().st_size / 1048576:.1f} MB: YouTube takes "
                     "thumbnails up to 2 MB. Save it as a JPG to make it smaller.")
    res = C.ask(f"""This is the thumbnail picture for the YouTube video "{pack['title']}" \
({pack.get('kind') or 'a family video'}). {pack.get('description', '')[:600]}

Judge it the way a busy parent scrolling on a phone would see it, small. A good thumbnail for a \
family channel: one clear subject, big and close; a friendly, calm, happy face (kids' channels \
lose reach with shocked, scary or strange faces); bright colours with a clear difference \
between subject and background; readable at phone size; at most 3-4 big words of text, or \
none; it honestly shows what's in the video. Also look for AI mistakes (extra fingers, melted \
faces, garbled letters). Nothing scary, no religious symbols, no holiday imagery.""",
                THUMB, system=SYSTEM, images=[("The thumbnail:", str(p))], timeout=300)
    th = {"path": str(p), "verdict": res["verdict"] if not notes else "fix",
          "good": [x for x in res.get("good", []) if x.strip()],
          "fix": notes + [x for x in res.get("fix", []) if x.strip()],
          "prompt": (res.get("prompt") or "").strip()}
    pack["thumb"] = th
    save(pack)
    return th
