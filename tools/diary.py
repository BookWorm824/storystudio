"""The project diary: a shared log so every Claude (any account, any computer) knows what the
others did on StoryStudio.

    python tools/diary.py check          what's new since this Claude account last looked
                                         (run by itself when a Claude session starts here)
    python tools/diary.py add "Title"    add an entry; the text comes from stdin (a file or a
                                         here-string), see CLAUDE.md for what to write
    python tools/diary.py name "Laptop, Max plan"
                                         what this Claude account is called in new entries
    python tools/diary.py last 5         show the last 5 entries again

DIARY.md is committed with the work, so other computers get it with `git pull`. It only ever
grows at the bottom (.gitattributes merges two people's additions instead of conflicting).
Which entries each Claude account has seen is kept on this computer only
(.claude/diary_seen/, not committed).
"""
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIARY = ROOT / "DIARY.md"
SEEN_DIR = ROOT / ".claude" / "diary_seen"
HEAD = re.compile(r"^## (?P<when>\d{4}-\d\d-\d\d \d\d:\d\d) · (?P<who>.*?) · (?P<title>.*?)"
                  r"\s*<!-- id:(?P<id>[\w-]+) -->\s*$")
SHOW_FULL = 8            # a Claude that has never looked sees the newest 8 in full


def _git(*args, timeout=20):
    try:
        r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf8", errors="replace", timeout=timeout)
        return r.returncode, (r.stdout + r.stderr).strip()
    except Exception as ex:
        return 1, str(ex)


def account_key():
    """A short code for the Claude account (from `claude auth status`), so two accounts on one
    computer each get their own "seen" list. No email is stored."""
    raw = ""
    try:
        r = subprocess.run(["claude", "auth", "status", "--json"], capture_output=True,
                           text=True, encoding="utf8", errors="replace", timeout=15)
        out = r.stdout or ""
        j = json.loads(out[out.index("{"):])
        raw = j.get("email") or j.get("orgId") or ""
    except Exception:
        pass
    raw = raw or os.environ.get("CLAUDE_CONFIG_DIR") or "default"
    return hashlib.sha1(f"{socket.gethostname()}|{raw}".encode()).hexdigest()[:8]


def _seen_file(key):
    return SEEN_DIR / f"{key}.json"


def _load_seen(key):
    try:
        return json.loads(_seen_file(key).read_text(encoding="utf8"))
    except Exception:
        return {"seen": [], "name": ""}


def _save_seen(key, data):
    SEEN_DIR.mkdir(parents=True, exist_ok=True)
    _seen_file(key).write_text(json.dumps(data, indent=1), encoding="utf8")


def entries():
    """[(id, header line, full text)] in file order."""
    if not DIARY.exists():
        return []
    out, cur = [], None
    for line in DIARY.read_text(encoding="utf8").splitlines():
        m = HEAD.match(line)
        if m:
            cur = [m.group("id"), line, [line]]
            out.append(cur)
        elif cur is not None:
            cur[2].append(line)
    return [(i, h, "\n".join(body).rstrip()) for i, h, body in out]


def open_todos():
    """The to-do list (TODO.md) without its Done section, for the start of a session."""
    try:
        text = (ROOT / "TODO.md").read_text(encoding="utf8")
    except OSError:
        return ""
    keep, on = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            on = line[3:].strip().lower() != "done"
        if on:
            keep.append(line)
    return "\n".join(keep).strip()


def check():
    try:
        _check()
    finally:
        todo = open_todos()
        if todo:
            print("\nTO-DO LIST (TODO.md, open items; keep it up to date on every message):\n"
                  + todo + "\n")


def _check():
    code, msg = _git("pull", "--ff-only", "-q", timeout=30)
    pulled = "" if code == 0 else ("(Couldn't get the latest from GitHub just now: "
                                   f"{msg.splitlines()[-1][:150] if msg else 'no reason given'}."
                                   " Run `git pull` before starting work.)\n")
    key = account_key()
    data = _load_seen(key)
    seen = set(data.get("seen", []))
    all_e = entries()
    new = [e for e in all_e if e[0] not in seen]
    if not new:
        print(f"Project diary (DIARY.md): nothing new since this Claude account last looked "
              f"({len(all_e)} entries in all).\n" + pulled)
        return
    first_time = not seen
    print("PROJECT DIARY: other Claude sessions worked on StoryStudio. Read these before "
          "starting; they may change what you do.\n" + pulled)
    if first_time and len(new) > SHOW_FULL:
        older = new[:-SHOW_FULL]
        print(f"({len(older)} older entries, titles only; full text in DIARY.md:)")
        for _, h, _ in older:
            print("  " + HEAD.match(h).group("when") + " · " + HEAD.match(h).group("title"))
        print()
        new = new[-SHOW_FULL:]
    for _, _, text in new:
        print(text + "\n")
    data["seen"] = [e[0] for e in all_e]
    _save_seen(key, data)


def add(title, body):
    title = " ".join(title.split()).replace("<!--", "")
    body = body.strip()
    if not title or not body:
        sys.exit("Give a title and the entry text (on stdin).")
    key = account_key()
    data = _load_seen(key)
    who = data.get("name") or f"{socket.gethostname()} (account {key[:4]})"
    try:
        ver = json.loads((ROOT / "version.json").read_text(encoding="utf8")).get("version", "")
    except Exception:
        ver = ""
    eid = time.strftime("%Y%m%d-%H%M%S") + "-" + key[:4] + os.urandom(2).hex()
    head = f"## {time.strftime('%Y-%m-%d %H:%M')} · {who} · {title}" + \
           (f" (v{ver})" if ver else "") + f" <!-- id:{eid} -->"
    if not DIARY.exists():
        DIARY.write_text(INTRO, encoding="utf8", newline="\n")
    text = DIARY.read_text(encoding="utf8")
    sep = "" if text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
    with open(DIARY, "a", encoding="utf8", newline="\n") as f:
        f.write(f"{sep}{head}\n{body}\n")
    data.setdefault("seen", []).append(eid)        # your own entry isn't news to you
    _save_seen(key, data)
    print(f"Added to DIARY.md: {title}. Commit DIARY.md with your work and push.")


def last(n):
    for _, _, text in entries()[-n:]:
        print(text + "\n")


INTRO = """# StoryStudio project diary

Every Claude session that changes StoryStudio adds an entry at the bottom (newest last), so
Claude sessions on other accounts and computers know what happened. Add entries with
`python tools/diary.py add "Title"` (see CLAUDE.md). Don't edit or reorder old entries.

"""


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8", errors="replace")
    args = sys.argv[1:] or ["check"]
    if args[0] == "check":
        check()
    elif args[0] == "add" and len(args) > 1:
        add(args[1], sys.stdin.read())
    elif args[0] == "name" and len(args) > 1:
        k = account_key()
        d = _load_seen(k)
        d["name"] = " ".join(args[1:])
        _save_seen(k, d)
        print("New entries from this Claude account will say:", d["name"])
    elif args[0] == "last":
        last(int(args[1]) if len(args) > 1 else 5)
    else:
        print(__doc__)
